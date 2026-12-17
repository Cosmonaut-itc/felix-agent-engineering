"""Gancho privado por repo; nunca conserva una autorización de push entre ticks."""
from copy import deepcopy
from datetime import datetime, timezone
import json
import math
import os
from pathlib import Path
import re
import signal
import subprocess
import time
from uuid import uuid4

from dominio import (Admitido, Aterrizado, BloqueoPrevia, EnBase, EscritorExterno,
                     EsperaPrevia, Incierto, NoLlegado, Terminal, VentanaAutorizada,
                     admision_entrada, clave)
from git_ops import FalloGit, LecturaMain, entorno, rechazo_push, sha, verificar_publicado
from operador import FalloSnapshot
import obligaciones


PRESUPUESTO_IO_S = 60
ESPERA_MAX_S = 1800


def autorizaciones(config):
    """Lista histórica de SHA o entradas con ventana UTC ligada al head exacto."""
    resultado = {}
    entradas = config.get("heads_autorizados", [])
    if not isinstance(entradas, list):
        raise ValueError("autorizaciones invalidas")
    for entrada in entradas:
        head, ventana = entrada, None
        if isinstance(entrada, dict):
            if set(entrada) - {"head", "ventana"}:
                raise ValueError("autorizacion invalida")
            head = entrada.get("head")
            valor = entrada.get("ventana")
            if valor is not None:
                if not isinstance(valor, dict) or set(valor) != {"inicio", "fin"}:
                    raise ValueError("ventana invalida")
                fechas = []
                for nombre in ("inicio", "fin"):
                    texto = valor[nombre]
                    if not isinstance(texto, str) or not re.fullmatch(
                            r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ", texto):
                        raise ValueError("ventana debe usar UTC con Z")
                    fechas.append(datetime.strptime(texto, "%Y-%m-%dT%H:%M:%SZ")
                                  .replace(tzinfo=timezone.utc).timestamp())
                if fechas[0] >= fechas[1]:
                    raise ValueError("ventana vacia")
                ventana = VentanaAutorizada(*fechas)
        if not sha(head) or head in resultado:
            raise ValueError("head autorizado invalido o duplicado")
        resultado[head] = ventana
    return resultado


# Un push a main de estos repos despliega a producción: sin gancho no hay push.
EXIGEN_GANCHO = frozenset({"jale"})


def exige_gancho(config):
    return config.get("adaptador") in EXIGEN_GANCHO


def gancho(config):
    valor = config.get("pre_aterrizaje")
    if valor is None:
        return None
    if (not isinstance(valor, dict) or not {"comando", "plazo_s"} <= set(valor) or
            set(valor) - {"comando", "plazo_s", "espera_max_s"}):
        raise ValueError("gancho invalido")
    comando, plazo = valor["comando"], valor["plazo_s"]
    if (not isinstance(comando, list) or not comando or
            not all(isinstance(s, str) and s and "\0" not in s for s in comando) or
            not Path(comando[0]).is_absolute() or type(plazo) not in (int, float) or
            not math.isfinite(plazo) or not 0 < plazo <= 60):
        raise ValueError("comando o plazo del gancho invalido")
    espera = valor.get("espera_max_s", ESPERA_MAX_S)
    if type(espera) not in (int, float) or not math.isfinite(espera) or espera <= 0:
        raise ValueError("plazo total de espera invalido")
    return valor


def objeto_sin_duplicados(pares):
    objeto = {}
    for nombre, valor in pares:
        if nombre in objeto:
            raise ValueError("campo duplicado")
        objeto[nombre] = valor
    return objeto


def invocar(config, solicitud, accion):
    """Sin shell ni salida privada en eventos. Mata el grupo al agotar el plazo."""
    env = entorno()
    if config.get("snapshot"):
        env["PYTHONDONTWRITEBYTECODE"] = "1"
    try:
        with subprocess.Popen(config["comando"], stdin=subprocess.PIPE,
                stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True,
                env=env, start_new_session=True) as proceso:
            try:
                salida, _ = proceso.communicate(json.dumps(dict(solicitud, accion=accion)),
                                                timeout=config["plazo_s"])
            except subprocess.TimeoutExpired:
                os.killpg(proceso.pid, signal.SIGKILL)
                proceso.communicate()
                return "timeout"
            if proceso.returncode != 0:
                return "error"
        if len(salida) > 16384:
            return "salida-invalida"
        valor = json.loads(salida, object_pairs_hook=objeto_sin_duplicados)
        permitidos = ("seguir", "esperar", "pausar") if accion == "verificar" else ("cancelado",)
        if (not isinstance(valor, dict) or set(valor) != {"version", "id", "resultado"} or
                type(valor["version"]) is not int or valor["version"] != 1 or
                valor["id"] != solicitud["id"] or valor["resultado"] not in permitidos):
            return "salida-invalida"
        return valor["resultado"]
    except (OSError, ValueError, TypeError, subprocess.SubprocessError):
        return "error"


def resumen_cancelaciones(ledger, repo):
    """Lectura sin crear tablas ni exponer argv o evidencia privada."""
    if not ledger.db.execute("SELECT 1 FROM sqlite_master WHERE type='table' "
                             "AND name='pre_aterrizajes'").fetchone():
        return []
    registros = (json.loads(r[0]) for r in ledger.db.execute(
        "SELECT payload FROM pre_aterrizajes WHERE repo=? AND pendiente=1 ORDER BY rowid",
        (repo,)))
    return [dict(id=r["solicitud"]["id"], tren=r["solicitud"]["tren"],
                 B=r["solicitud"]["B"], C=r["solicitud"]["C"],
                 ultimo_error=r.get("ultimo_error", "cancelacion-sin-confirmar"))
            for r in registros if r.get("cancelacion_requerida")]


class Envio:
    """La oportunidad es efímera. Sólo el posible IO sobrevive al intento."""
    def __init__(self, previo, tren, efecto, obs):
        self.previo, self.tren, self.efecto, self.obs = previo, tren, efecto, obs
        self.descriptor = previo.ledger.fd_candado
        self.local = os.path.isabs(previo.git.remoto)
        self.gancho = deepcopy(previo.config.get("pre_aterrizaje"))
        self.autorizados = deepcopy(previo.config.get("heads_autorizados"))
        self.operacion = uuid4().hex

    def vigente(self):
        p = self.previo
        fila = p.ledger.db.execute("SELECT payload FROM obligaciones WHERE repo=? AND tipo='envio' "
                                   "AND identidad=?", (p.repo, self.tren.id)).fetchone()
        actual = json.loads(fila[0]) if fila else None
        esperada = p.envios.get(self.tren.id)
        # El paso que emite el siguiente intento consume la marca anterior
        # y puede drenar el efecto nuevo en este mismo tick.
        if esperada and esperada["intento"] != self.tren.fase.intentos:
            esperada = None
        if esperada and esperada["estado"] == "local-finalizado":
            esperada = dict(esperada, estado="posible")
        if actual != esperada:
            if actual:
                p.envios[self.tren.id] = actual
            return False
        return p.ledger.db.execute("SELECT 1 FROM outbox WHERE clave=? AND estado='ejecutando'",
                                   (self.efecto.clave,)).fetchone() is not None

    def marcar(self, estado):
        p = self.previo
        cert = self.tren.fase.certificado
        marca = dict(clave=self.efecto.clave, operacion=self.operacion,
                     intento=self.tren.fase.intentos, estado=estado,
                     B=cert.B, C=cert.C, local=self.local)
        with p.ledger.transaccion():
            if not self.vigente():
                return False
            if estado in ("omitido", "rechazado", "incierto"):
                obligaciones.invalidar(p.ledger.db, p.repo, self.tren.id)
            obligaciones.guardar(p.ledger, p.repo, "envio", self.tren.id, marca, self.obs.ahora)
        p.envios[self.tren.id] = marca
        return True

    def abrir(self):
        if self.descriptor is None:
            raise ValueError("transporte sin exclusión")
        self.previo.frontera("antes-envio", self.efecto)
        cert = self.tren.fase.certificado
        if not self.marcar("posible"):
            return Incierto(cert.B, cert.C, "operacion-distinta")
        self.previo.frontera("envio-guardado", self.efecto)
        if not self.vigente():
            return Incierto(cert.B, cert.C, "operacion-distinta")
        # Puede haber vencido esperando el escritor de SQLite.
        motivo = "seguir"
        if (self.gancho != self.previo.config.get("pre_aterrizaje") or
                self.autorizados != self.previo.config.get("heads_autorizados")):
            motivo = "configuracion-distinta"
        if self.gancho:
            registro = self.previo.verificada
            if not registro or not obligaciones.vigente(self.previo.ledger.db, registro):
                motivo = "preparacion-distinta"
            elif self.previo.reloj() >= registro["vence_espera"]:
                motivo = "gancho-espera-vencida"
        if motivo == "seguir":
            motivo = self.previo.ventana(self.tren, self.obs)
        if motivo != "seguir":
            self.marcar("omitido")
            return (EsperaPrevia(cert.B, cert.C) if motivo == "esperar" else
                    BloqueoPrevia(cert.B, cert.C, motivo))

    def retornar(self, resultado):
        # Sólo una respuesta porcelain de la ref exacta prueba el rechazo.
        estado = "incierto"
        if resultado is not None and resultado.returncode == 0:
            estado = "aceptado"
        elif rechazo_push(resultado, self.tren.fase.certificado.C):
            estado = "rechazado"
        self.marcar(estado)
        self.previo.frontera("envio-terminado", self.efecto)


def procesos():
    """(pid, argv) de todos los procesos visibles; OSError si no puede leerse completo."""
    ps = "/bin/ps" if os.path.exists("/bin/ps") else "ps"
    try:
        salida = subprocess.run([ps, "-A", "-ww", "-o", "pid=", "-o", "args="], capture_output=True,
                                text=True, timeout=30, check=True, env=entorno()).stdout
    except (subprocess.SubprocessError, UnicodeError) as exc:
        raise OSError("procesos-ilegibles") from exc
    lista = []
    for linea in salida.splitlines():
        pid, _, args = linea.strip().partition(" ")
        if pid.isdigit():
            lista.append((int(pid), args.strip()))
    # Una lista que no se ve a sí misma no acredita la ausencia de nadie.
    if os.getpid() not in {pid for pid, _ in lista}:
        raise OSError("procesos-incompletos")
    return lista


def resumen_envios(ledger, repo):
    """Envíos a main sin cierre, con el motivo que impide otro intento."""
    if not ledger.db.execute("SELECT 1 FROM sqlite_master WHERE name='obligaciones'").fetchone():
        return []
    resumen = []
    for tren, payload in ledger.db.execute("SELECT identidad, payload FROM obligaciones "
                                           "WHERE repo=? AND tipo='envio' ORDER BY identidad", (repo,)):
        m = json.loads(payload)
        if m.get("estado") not in ("posible", "incierto", "no-llegado"):
            continue
        motivo = m.get("motivo") or ("emisor-previo-sin-acreditar" if m.get("origen") == obligaciones.ORIGEN_PREVIO
                                     else "transporte-sin-respuesta")
        resumen.append(dict(tren=tren, clave=m.get("clave"), intento=m.get("intento"),
                            estado=m["estado"], B=m.get("B"), C=m.get("C"),
                            origen=m.get("origen", "tick"), motivo=motivo))
    return resumen


def punta_sin_verificar(lectura):
    return isinstance(lectura, Incierto) and lectura.motivo in (
        "ascendencia-incierta", "movimiento-no-verificado")


class Previo:
    def __init__(self, ledger, git, config, frontera, operador=None):
        self.ledger, self.git, self.config = ledger, git, config
        self.operador = operador
        self.fallo_snapshot = None
        self.repo = ""
        self.frontera = frontera
        self.reloj = time.time
        self.reloj_io = time.monotonic
        self.io_s = 0.0
        self.cancelaciones = set()
        self.envios = {}
        self.hechos = {}
        self.verificada = None
        # Recuperación de main (escritor v3): descargas del objeto inmutable
        # compartidas en el tick y avisos a las lecturas reservadas.
        self.descargas_base = None
        self.candidato = None
        self.rama_candidato = None
        self.transporte_restante = None
        self.al_reconciliar = None
        self.al_fallar = None
        # Con recuperar_main, guarda la cuota antes de cancelar: la limpieza
        # puede morir y el reinicio de la cuota debe quedar durable.
        self.al_cuota = None
        self.apertura = None
        self.procesos = procesos
        self.ahora = None

    def recuperar_envios(self, repo, filas, ahora=None):
        self.repo = repo
        self.ahora = ahora if ahora is not None else self.ahora
        self.hechos = filas
        self.envios = {ident: v for (tipo, ident), v in filas.items() if tipo == "envio"}
        for marca in self.envios.values():
            # Reabrir bajo el mismo flock acredita que ya no vive ningún
            # escritor local que heredó el descriptor del carril.
            if marca["estado"] == "posible" and marca["local"] and self.ledger.fd_candado is not None:
                marca["estado"] = "local-finalizado"

    def incierto(self, B, C):
        return any(m["estado"] in ("posible", "incierto") and (m["B"], m["C"]) == (B, C)
                   for m in self.envios.values())

    def no_llegado(self, B, C):
        """El emisor previo terminó y C no llegó: ese intento no se repite."""
        return any(m["estado"] == "no-llegado" and (m["B"], m["C"]) == (B, C)
                   for m in self.envios.values())

    def heredado(self, B, C):
        return any(m.get("origen") == obligaciones.ORIGEN_PREVIO and m["estado"] == "incierto"
                   and (m["B"], m["C"]) == (B, C) for m in self.envios.values())

    def retenido(self, B, C):
        return self.incierto(B, C) or self.no_llegado(B, C)

    def emisor_previo(self, marca):
        """None si se acredita que el envío heredado ya no puede llegar; si no, el motivo.

        El escritor previo tenía el flock del carril durante todo su tick y
        esperaba a git sin entregárselo. Tenerlo ahora acredita que ese tick
        soltó el carril, pero no que acabaran git ni sus descendientes. Por eso
        también se exige que ningún proceso nombre el almacén con push, el
        remoto o C.
        """
        if self.ledger.fd_candado is None:
            return "emisor-previo-sin-candado"
        try:
            lista = self.procesos()
        except OSError:
            return "emisor-previo-no-verificable"
        almacen = "--git-dir=" + str(self.git.ruta)
        remotos = {str(self.git.remoto)}
        if os.path.isabs(self.git.remoto):
            remotos.add(os.path.realpath(self.git.remoto))
        propio = os.getpid()
        for pid, args in lista:
            if pid == propio:
                continue
            if ((almacen in args and "push" in args.split()) or marca["C"] in args
                    or any(r in args for r in remotos)):
                return "emisor-previo-activo"
        return None

    def acreditar_fin_previo(self, B, C, main):
        """Bajo el flock del tick, con main sin C: cierra o explica el intento heredado."""
        if not self.heredado(B, C):
            return
        tren, marca = next((t, m) for t, m in self.envios.items()
                           if m.get("origen") == obligaciones.ORIGEN_PREVIO
                           and m["estado"] == "incierto" and (m["B"], m["C"]) == (B, C))
        motivo = self.emisor_previo(marca)
        if motivo is None:
            nueva = dict(marca, estado="no-llegado", motivo="envio-previo-no-llegado", main=main)
        elif marca.get("motivo") != motivo:
            nueva = dict(marca, motivo=motivo)
        else:
            return
        ahora = self.ahora if self.ahora is not None else self.reloj()
        with self.ledger.transaccion():
            fila = self.ledger.db.execute("SELECT payload FROM obligaciones WHERE repo=? AND tipo='envio' "
                                          "AND identidad=?", (self.repo, tren)).fetchone()
            if not fila or json.loads(fila[0]) != marca:
                return
            obligaciones.guardar(self.ledger, self.repo, "envio", tren, nueva, ahora)
            if motivo is None:
                # El aviso sale una vez: la marca deja de estar incierta en este COMMIT.
                self.ledger.evento(self.repo, "envio-previo-no-llegado", ahora, dict(
                    tren=tren, clave=marca["clave"], intento=marca["intento"], B=B, C=C, main=main))
        self.envios[tren] = nueva
        self.hechos["envio", tren] = nueva

    def llamar(self, registro, accion):
        restante = PRESUPUESTO_IO_S - self.io_s
        if restante <= 0:
            return "timeout"
        config = registro["gancho"]
        snapshot = bool(registro.get("snapshot"))
        if snapshot and self.operador is not None:
            self.operador.validar_guardado(*config["comando"])
        inicio = self.reloj_io()
        try:
            return invocar(dict(config, plazo_s=min(config["plazo_s"], restante), snapshot=snapshot),
                           registro["solicitud"], accion)
        finally:
            self.io_s += max(0, self.reloj_io() - inicio)

    def ventana(self, tren, observacion):
        vistas = {v.recibo or str(v.pr): v for v in observacion.prs}
        ahora = self.reloj()
        for recibo in tren.recibos:
            vista = vistas.get(recibo)
            if vista is None:
                vista = next((v for v in observacion.prs if
                    clave("entrega", self.repo, v.pr, v.head) == recibo), None)
            if vista is None:
                # Las observaciones inyectadas antiguas pueden estar ligadas al PR.
                continue
            v = vista.ventana
            if v is not None:
                if len(tren.recibos) != 1:
                    return "lote-con-ventana"
                if ahora >= v.fin:
                    return "ventana-vencida"
                if ahora < v.inicio:
                    return "esperar"
        return "seguir"

    def necesario(self, tren, observacion):
        return ("pre_aterrizaje" in self.config or exige_gancho(self.config) or
                any(v.ventana is not None for v in observacion.prs))

    def terminar(self, registro):
        with self.ledger.transaccion():
            if not obligaciones.vigente(self.ledger.db, registro):
                return False
            self.ledger.db.execute("UPDATE pre_aterrizajes SET pendiente=0 WHERE id=?",
                                   (registro["solicitud"]["id"],))
            return True

    def guardar_cancelacion(self, registro, error):
        # La obligación precede al IO y no depende de que la pausa siga viva.
        with self.ledger.transaccion():
            return obligaciones.exigir_cancelacion(self.ledger.db, registro, error)

    def recuperacion(self, B, C, arbol, heads):
        if self.candidato == (B, C, arbol, tuple(heads)):
            return {"recuperacion": (self.rama_candidato, self.descargas_base, self.transporte_restante)}
        return {}

    def reconciliar(self, B, C, arbol, heads, lectura=None):
        opciones = self.recuperacion(B, C, arbol, heads)
        lectura = lectura or self.git.reconciliar(B, C, arbol, heads, **opciones)
        if ((lectura.B, lectura.C) != (B, C) or
                isinstance(lectura, Aterrizado) and lectura.arbol != arbol):
            return Incierto(B, C, "identidad-discordante")
        if self.incierto(B, C) and isinstance(lectura, EnBase):
            self.acreditar_fin_previo(B, C, B)
        if self.incierto(B, C) and isinstance(lectura, EnBase):
            return Incierto(B, C, "transporte-pendiente")
        if self.no_llegado(B, C) and isinstance(lectura, EnBase):
            return NoLlegado(B, C)
        if isinstance(lectura, EnBase) and any(
                m["estado"] == "aceptado" and (m["B"], m["C"]) == (B, C)
                for m in self.envios.values()):
            return EscritorExterno(B, C, B)
        if isinstance(lectura, EnBase):
            for (tipo, _), m in self.hechos.items():
                if tipo == "movimiento" and (m["B"], m["C"]) == (B, C):
                    try:
                        if self.git.traer(m["punta"]) == m["punta"]:
                            return EscritorExterno(B, C, m["punta"])
                    except FalloGit:
                        pass
                    return Incierto(B, C, "movimiento-no-verificado")
        if isinstance(lectura, EscritorExterno):
            try:
                verificar_publicado(self.git, B, C, arbol, heads, lectura.main, **opciones)
                if not sha(lectura.main):
                    return Incierto(B, C, "ascendencia-incierta")
                # Sólo la descarga del objeto inmutable se comparte en este
                # tick. Cada cotejo vuelve a probar referencia y ascendencia.
                descargas = self.descargas_base if self.descargas_base is not None else {}
                if lectura.main not in descargas:
                    descargas[lectura.main] = False
                    descargas[lectura.main] = self.git.traer(lectura.main) == lectura.main
                if not descargas[lectura.main]:
                    return Incierto(B, C, "ascendencia-incierta")
                contiene = self.git.git("merge-base", "--is-ancestor", C, lectura.main,
                                        aislado=True).returncode
                if contiene == 0:
                    return Aterrizado(B, C, arbol)
                # Un límite superficial puede ocultar el camino de main a C,
                # incluso cuando el servidor rechazó nuestro propio envío.
                if (contiene == 1 and (not self.incierto(B, C) or self.heredado(B, C)) and
                        self.git.texto("rev-parse", "--is-shallow-repository") == "false"):
                    if self.incierto(B, C):
                        self.acreditar_fin_previo(B, C, lectura.main)
                    if not self.incierto(B, C):
                        return lectura
            except (FalloGit, UnicodeError):
                pass
            return Incierto(B, C, "ascendencia-incierta")
        return lectura

    def cancelar(self, registro, lectura=None):
        solicitud = registro["solicitud"]
        if lectura is not None and ((lectura.B, lectura.C) != (solicitud["B"], solicitud["C"]) or
                isinstance(lectura, Aterrizado) and lectura.arbol != registro["arbol"]):
            return False
        if not self.guardar_cancelacion(registro, registro.get("ultimo_error", "cancelacion-sin-confirmar")):
            return False
        if solicitud["id"] in self.cancelaciones:
            if isinstance(lectura, Aterrizado):
                return self.terminar(registro)
            return False
        self.cancelaciones.add(solicitud["id"])
        B, C = solicitud["B"], solicitud["C"]
        lectura = self.reconciliar(B, C, registro["arbol"], registro["heads"], lectura)
        if self.al_reconciliar and isinstance(lectura, (EnBase, NoLlegado, EscritorExterno, Aterrizado)):
            self.al_reconciliar(solicitud["id"], registro.get("apertura", 0))
        if isinstance(lectura, Aterrizado):
            return self.terminar(registro)
        if not isinstance(lectura, (EnBase, NoLlegado, EscritorExterno)):
            self.guardar_cancelacion(registro, "reconciliacion-incierta")
            if (self.config.get("recuperar_main") and isinstance(lectura, Incierto)
                    and lectura.motivo != "transporte-pendiente"):
                raise LecturaMain("limpieza", lectura.motivo, solicitud["id"], registro.get("apertura", 0))
            return False  # Nunca deshacer un efecto cuyo push pudo aterrizar.
        try:
            resultado = self.llamar(registro, "cancelar")
        except FalloSnapshot as exc:
            self.fallo_snapshot = exc
            self.guardar_cancelacion(registro, "checkout-operador:" + str(exc))
            return False
        if resultado != "cancelado":
            self.guardar_cancelacion(registro, "cancelar-" + resultado)
            return False
        return self.terminar(registro)

    def pendientes(self, repo):
        return [json.loads(r[0]) for r in self.ledger.db.execute(
            "SELECT payload FROM pre_aterrizajes WHERE repo=? AND pendiente=1", (repo,))]

    def bloqueado(self, repo):
        return any(r.get("cancelacion_requerida") for r in self.pendientes(repo))

    def limpiar(self, estado, observacion=None, *, diferir=False):
        """Cancela al pausar, abortar, caducar, cambiar base/config o salir de ventana."""
        self.repo = estado.repo
        vistas = {v.recibo or str(v.pr): v for v in observacion.prs} if observacion else {}
        limpio = True
        fallo = None
        for registro in self.pendientes(estado.repo):
            s = registro["solicitud"]
            tren = next((t for t in estado.trenes if t.id == s["tren"]), None)
            cancelar = (registro.get("cancelacion_requerida") or
                estado.pausa is not None or tren is None or
                isinstance(tren.fase, Terminal) or
                self.config.get("pre_aterrizaje") != registro.get("gancho_original", registro["gancho"]))
            if not cancelar and observacion:
                cancelar = (observacion.base != s["B"] or
                    self.ventana(tren, observacion) != "seguir" or
                    any(not isinstance(admision_entrada(e, vistas, observacion), Admitido)
                        for e in estado.entradas if e.entrega.recibo in tren.recibos))
            if cancelar and diferir:
                # Sin lectura de main: sólo la obligación, sin IO.
                if not registro.get("cancelacion_requerida"):
                    self.guardar_cancelacion(registro, "cancelacion-sin-confirmar")
                limpio = False
            elif cancelar:
                try:
                    if not self.cancelar(registro):
                        limpio = False
                except LecturaMain as exc:
                    if self.al_fallar:
                        self.al_fallar(exc)
                    fallo = exc
                    limpio = False
        if fallo:
            raise fallo
        return limpio

    def verificar(self, estado, tren, observacion, efecto):
        self.repo = estado.repo
        cert = tren.fase.certificado
        B, C = cert.B, cert.C
        if self.bloqueado(estado.repo):
            return EsperaPrevia(B, C)
        ventana = self.ventana(tren, observacion)
        if ventana != "seguir":
            return (EsperaPrevia(B, C) if ventana == "esperar" else
                    BloqueoPrevia(B, C, ventana))
        try:
            config = gancho(self.config)
        except ValueError:
            return BloqueoPrevia(B, C, "configuracion-invalida")
        if config is None and exige_gancho(self.config):
            return BloqueoPrevia(B, C, "configuracion-ausente")
        registro = None
        if config is not None:
            miembros = {e.entrega.recibo: e.entrega for e in estado.entradas}
            solicitud = {"version": 1, "id": clave("pre-aterrizaje", estado.repo, tren.id, B, C),
                "repo": estado.repo, "tren": tren.id, "B": B, "C": C,
                "almacen_git": str(self.git.ruta.resolve()),
                "prs": [{"pr": miembros[r].pr, "head": miembros[r].head}
                        for r in tren.recibos]}
            anterior = self.ledger.db.execute(
                "SELECT payload FROM pre_aterrizajes WHERE id=? AND pendiente=1",
                (solicitud["id"],)).fetchone()
            if anterior:
                # Una reconsulta o recuperación conserva el argv y su plazo.
                registro = json.loads(anterior[0])
                if registro.get("cancelacion_requerida"):
                    return EsperaPrevia(B, C)
                if (registro["solicitud"] != solicitud or registro["arbol"] != cert.arbol
                        or registro["heads"] != [p["head"] for p in solicitud["prs"]]
                        or registro.get("gancho_original", registro["gancho"]) != config
                        or "vence_espera" not in registro):
                    self.cancelar(registro)
                    return EsperaPrevia(B, C)
            else:
                registro = {"gancho": config, "solicitud": solicitud, "arbol": cert.arbol,
                            "apertura": uuid4().hex, "efecto": efecto.clave,
                            "heads": [p["head"] for p in solicitud["prs"]],
                            "vence_espera": self.reloj() + config.get("espera_max_s", ESPERA_MAX_S)}
                if self.operador is not None and self.operador.checkout is not None:
                    # El EnBase previo al CAS certificó main == B.
                    registro["gancho"], registro["snapshot"] = self.operador.gancho(config, B)
                    registro["gancho_original"] = config
                with self.ledger.transaccion():
                    self.ledger.db.execute("INSERT INTO pre_aterrizajes VALUES (?, ?, ?, 1) "
                        "ON CONFLICT(id) DO UPDATE SET payload=excluded.payload, pendiente=1 WHERE pendiente=0",
                        (solicitud["id"], estado.repo, json.dumps(registro, sort_keys=True)))
            if registro.get("efecto", efecto.clave) != efecto.clave or not obligaciones.vigente(self.ledger.db, registro):
                self.cancelar(registro)
                return EsperaPrevia(B, C)
            self.verificada = deepcopy(registro)
            self.apertura = (solicitud["id"], registro.get("apertura", 0))
            self.frontera("antes-pre-aterrizaje", efecto)
            resultado = ("espera-vencida" if self.reloj() >= registro["vence_espera"] else
                         self.llamar(registro, "verificar"))
            if self.reloj() >= registro["vence_espera"]:
                resultado = "espera-vencida"
        else:
            resultado = "seguir"
        # Una espera de IO invalida la hora y la base leídas al abrir el tick.
        por_recibo = {e.entrega.recibo: e.entrega.head for e in estado.entradas}
        heads = tuple(por_recibo[r] for r in tren.recibos)
        lectura = self.reconciliar(B, C, cert.arbol, heads)
        if not isinstance(lectura, EnBase):
            if registro:
                self.cancelar(registro, lectura)
            return lectura
        ventana = self.ventana(tren, observacion)
        impedimento = None
        if resultado not in ("seguir", "esperar"):
            impedimento = BloqueoPrevia(B, C, "gancho-" + resultado)
        elif ventana != "seguir":
            impedimento = (EsperaPrevia(B, C) if ventana == "esperar" else
                           BloqueoPrevia(B, C, ventana))
        elif resultado == "esperar":
            return EsperaPrevia(B, C)
        if impedimento is not None:
            if registro:
                self.cancelar(registro, lectura)
            return impedimento
        self.frontera("pre-aterrizaje-verificado", efecto)
        # Última lectura local antes de devolver el control al push. El CAS
        # protege B, pero no impone un límite horario en el servidor remoto.
        ventana = self.ventana(tren, observacion)
        if ventana != "seguir":
            if registro:
                self.cancelar(registro, lectura)
            return (EsperaPrevia(B, C) if ventana == "esperar" else
                    BloqueoPrevia(B, C, ventana))
        return None

    def coherente(self, estado, tren):
        cert = tren.fase.certificado
        ident = clave("pre-aterrizaje", estado.repo, tren.id, cert.B, cert.C)
        miembros = {e.entrega.recibo: e.entrega for e in estado.entradas}
        for registro in self.pendientes(estado.repo):
            s = registro["solicitud"]
            if s["tren"] != tren.id and s["id"] != ident:
                continue
            prs = [{"pr": miembros[r].pr, "head": miembros[r].head} for r in tren.recibos]
            if ((s["repo"], s["tren"], s["id"], s["B"], s["C"], registro["arbol"]) !=
                    (estado.repo, tren.id, ident, cert.B, cert.C, cert.arbol)
                    or s["prs"] != prs or registro["heads"] != [pr["head"] for pr in prs]):
                return False
            self.apertura = (s["id"], registro.get("apertura", 0))
        return True

    def resolver(self, estado, tren, lectura):
        # Después del CAS, cancelar sólo con una lectura que pruebe no aterrizaje.
        if isinstance(lectura, EsperaPrevia):
            return lectura
        for registro in self.pendientes(estado.repo):
            if registro["solicitud"]["tren"] == tren.id:
                # Una lectura previa a la reapertura no confirma la nueva deuda.
                if lectura is not None and self.apertura is not None and self.apertura != (
                        registro["solicitud"]["id"], registro.get("apertura", 0)):
                    continue
                # El diario bloquea nuevos pushes hasta resolver la obligación;
                # no sustituir la lectura ni su recuperación por una pausa.
                self.cancelar(registro, lectura)
        return lectura
