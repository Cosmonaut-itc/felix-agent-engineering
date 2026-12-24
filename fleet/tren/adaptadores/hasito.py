"""Frontera Hasito: argv sin shell y recibos tipados. No importa el tick."""
from contextlib import ExitStack
from dataclasses import dataclass, replace
import fcntl
import hashlib
import json
import math
import os
from pathlib import Path
import re
import shlex
import subprocess
import sys

from dominio import (Completo, Fallo, Incompleto, Intento, Repeticion,
                     UnidadRepetida, RechazoLanzador, clave)
from adaptadores.ejecucion_jale import escribir, guardar
from git_ops import FalloGit, sha
from ledger import directorio_estado
from operador import FalloSnapshot


ESPERA_BOAT_S = 180
SUITE_CANCELADA = 3
# Un caso que cae al arrancar marca milisegundos; repetirlo cuesta además levantar su entorno.
MINIMO_REPETICION_S = 60
# Leído al cargar: el tick lanza su versión aunque el checkout cambie mientras corre.
COORDINADOR = {n: Path(__file__).with_name(n).read_bytes() for n in ("ejecucion_hasito.py", "ejecucion_jale.py")}


@dataclass(frozen=True)
class ErrorResultado:
    codigo: str


class ResultadoInvalido(Exception):
    def __init__(self, codigo):
        super().__init__(codigo)
        self.resultado = ErrorResultado(codigo)


def exigir(condicion, codigo="resultado-malformado"):
    if not condicion:
        raise ResultadoInvalido(codigo)


def numero(valor):
    return type(valor) in (int, float) and math.isfinite(valor) and valor >= 0


def es_caso_pytest(unidad):
    archivo, _, caso = unidad.partition("::")
    return archivo.endswith(".py") and bool(caso)


def segundos_por_caso(check):
    """Lo que duró cada caso en el candidato; vacío si el check no mide sus casos."""
    casos = {}
    try:
        rondas = check["corridas"]["candidato"]["testigos"].values()
        for ronda in rondas:
            for unidad, medida in (ronda or {}).items():
                if len(medida) > 1 and numero(medida[1]):
                    casos[unidad] = max(casos.get(unidad, 0), medida[1])
    except (KeyError, TypeError, AttributeError):
        return {}
    return casos


def leer_json(ruta):
    try:
        return json.loads(Path(ruta).read_text(encoding="utf-8"))
    except (FileNotFoundError, ValueError, TypeError):
        raise ResultadoInvalido("resultado-ilegible") from None
    except OSError as exc:
        raise ResultadoInvalido("resultado-ilegible") from exc


def sobre(r, esquema, commit, base=None):
    exigir(isinstance(r, dict) and r.get("esquema") == esquema, "esquema-desconocido")
    exigir(r.get("sha") == commit and sha(commit), "sha-no-corresponde")
    if base is not None:
        exigir(r.get("base") == base, "base-no-corresponde")
    exigir(type(r.get("veredicto")) is int and r["veredicto"] in (0, 1, 75),
           "veredicto-no-utilizable")


def leer_suite(r, commit, base):
    sobre(r, "suite-resultado@1", commit, base)
    campos = ("solo_candidato", "tambien_base", "sospecha_arnes", "restantes", "partes")
    exigir(all(isinstance(r.get(k), list) for k in campos))
    exigir(all(isinstance(f, dict) for k in campos[:3] for f in r[k]))
    exigir(all(isinstance(f, (dict, str)) for f in r["restantes"]))
    if r["veredicto"] == 75:
        exigir(isinstance(r.get("reanudar"), str) and bool(r["reanudar"]))
        return Incompleto(75, r["reanudar"])
    # Un rojo de producto corta las demás partes (fail-fast): el motor publica 1 con la
    # interrupción en sospecha_arnes y la parte cortada en 75. Lo cortado no se acredita.
    exigir(not r["sospecha_arnes"] or r["veredicto"] == 1, "arnes-sin-75")
    exigir(bool(r["solo_candidato"]) == (r["veredicto"] == 1), "veredicto-incoherente")
    exigir(not r["restantes"] or r["veredicto"] == 1, "suite-incompleta")
    exigir(bool(r["partes"]), "suite-sin-partes")
    tiempos, casos = {}, {}
    for p in r["partes"]:
        exigir(isinstance(p, dict) and isinstance(p.get("etapas"), list))
        sobre(p, "suite-resultado@1", commit, base)
        exigir(p["veredicto"] in ((0, 1, 75) if r["veredicto"] == 1 else (0,)), "parte-incompleta")
        exigir(isinstance(p.get("origen"), str) and p["origen"])
        # Los fallos nombran la parte por `id_parte` (`mini-gate-repo`, `boat-1`); los resultados viejos no lo traen.
        id_parte = p.get("id_parte", p["origen"])
        exigir(isinstance(id_parte, str) and id_parte)
        for etapa in p["etapas"]:
            exigir(isinstance(etapa, dict) and isinstance(etapa.get("checks"), list))
            for check in etapa["checks"]:
                exigir(isinstance(check, dict) and numero(check.get("segundos")))
                exigir(isinstance(check.get("id"), str))
                tiempos[(id_parte, check["id"])] = check["segundos"]
                casos[(id_parte, check["id"])] = segundos_por_caso(check)
    # Una parte cortada sólo se lee si el corte quedó declarado como no acreditado.
    exigir(all(p["veredicto"] != 75 for p in r["partes"]) or r["sospecha_arnes"] or r["restantes"],
           "parte-incompleta")
    fallos = []
    for campo, clase in (("solo_candidato", "solo-candidato"), ("tambien_base", "también-base")):
        for f in r[campo]:
            exigir(all(isinstance(f.get(k), str) and f[k] for k in ("unidad", "check", "etapa", "parte")))
            firma = f.get("firma", f.get("detalle"))
            exigir(isinstance(firma, str))
            origen = (f["parte"], f["check"])
            duracion = tiempos.get(origen, 0)
            medida = casos.get(origen, {}).get(f["unidad"])
            # Hasito repite solo cada caso de pytest, lo haya medido o no. En bun y vitest repite
            # sola la unidad medida, salvo `solo-en-completa`, que corre el check entero.
            if es_caso_pytest(f["unidad"]) or (
                    medida is not None and f.get("motivo") != "solo-en-completa"):
                duracion = min(duracion, max(medida or 0, MINIMO_REPETICION_S))
            fallos.append(Fallo(f["unidad"], firma, clase, f["check"], f["etapa"],
                                f["parte"], duracion))
    exigir(len({(f.parte, f.check, f.unidad) for f in fallos}) == len(fallos))
    return Completo("verde-contra-base" if r["veredicto"] == 0 and fallos else
                    "verde" if r["veredicto"] == 0 else "rojo", tuple(fallos), sum(tiempos.values()),
                    tuple(f if isinstance(f, str) else json.dumps(f, sort_keys=True)
                          for f in r["restantes"] + r["sospecha_arnes"]))


def leer_repeticion(r, commit, origen, origen_sha, base, fallo):
    sobre(r, "suite-repeticion@1", commit)
    exigir(isinstance(r.get("origen"), dict))
    o = r["origen"]
    exigir((o.get("sha"), o.get("base"), o.get("sha256")) ==
           (origen_sha, base, hashlib.sha256(Path(origen).read_bytes()).hexdigest()),
           "origen-no-corresponde")
    exigir(o.get("ruta") == str(Path(origen)), "ruta-origen-no-corresponde")
    exigir(type(r.get("completa")) is bool and type(r.get("veces")) is int and r["veces"] == 2)
    exigir(isinstance(r.get("unidades"), list))
    if r["veredicto"] == 75:
        exigir(not r["completa"] and isinstance(r.get("reanudar"), str) and r["reanudar"])
        intentos = [i for u in r["unidades"] if isinstance(u, dict) for i in u.get("intentos") or ()]
        exigir(all(isinstance(i, dict) and numero(i.get("duracion_s")) for i in intentos))
        # Hasito conserva los intentos observados y los trae otra vez al reanudar: se cobran allí.
        return Incompleto(75, r["reanudar"], sum(i["duracion_s"] for i in intentos
                                                 if i.get("veredicto") == "sin-observacion"))
    exigir(r["completa"], "repeticion-incompleta")
    unidades = []
    for u in r["unidades"]:
        exigir(isinstance(u, dict) and isinstance(u.get("cobertura"), dict))
        c = u["cobertura"]
        exigir(c.get("completa") is True and c.get("pedidos") == 2 and c.get("observados") == 2)
        exigir(isinstance(c.get("testigo"), str) and bool(c["testigo"]))
        exigir(all(isinstance(u.get(k), str) and u[k] for k in ("check", "unidad", "parte", "definicion")))
        exigir(isinstance(u.get("intentos"), list) and len(u["intentos"]) == 2)
        testigo_caso = (c.get("protocolo") == "pytest-fases" and c["testigo"] == "junit"
                        and es_caso_pytest(u["unidad"]))
        intentos = []
        for i in u["intentos"]:
            exigir(isinstance(i, dict) and type(i.get("n")) is int and i["n"] in (1, 2))
            exigir(i.get("veredicto") in ("pasa", "falla", "omitida", "ausente"), "intento-sin-evidencia")
            exigir(isinstance(i.get("firma"), str) and numero(i.get("duracion_s")))
            exigir(all(isinstance(i.get(k), str) and i[k] for k in
                        ("parte", "destino", "huella_entorno", "ensayo")))
            exigir(i["parte"] == u["parte"])
            intentos.append(Intento(i["n"], i["veredicto"], i["firma"], i["duracion_s"], i["ensayo"],
                                    caso_ejecutado=testigo_caso and i["veredicto"] == "pasa"))
        exigir({i.n for i in intentos} == {1, 2}, "intentos-duplicados")
        unidades.append(UnidadRepetida(u["check"], u["unidad"], u["parte"], u["definicion"],
                                       tuple(sorted(intentos, key=lambda i: i.n))))
    exigir(len(unidades) == 1 and (unidades[0].parte, unidades[0].check, unidades[0].unidad) ==
           (fallo.parte, fallo.check, fallo.unidad), "seleccion-no-corresponde")
    exigir(any(i.veredicto == "falla" for u in unidades for i in u.intentos) == (r["veredicto"] == 1))
    return Repeticion(commit, origen_sha, base, o["sha256"], tuple(unidades))


class Hasito:
    firma_distingue_fallo = False

    def __init__(self, lanzador, git, runner=None, estado=None, *, resolver_lanzador=True,
                 prelanzar=False, reserva_boat=False, boat_esperar_s=ESPERA_BOAT_S,
                 suite_cancelable=True):
        if type(prelanzar) is not bool:
            raise ValueError("prelanzar-invalido")
        if type(reserva_boat) is not bool:
            raise ValueError("reserva-boat-invalida")
        if reserva_boat and (type(boat_esperar_s) is not int or not 0 <= boat_esperar_s <= 600):
            raise ValueError("boat-esperar-invalido")
        self.lanzador = str(Path(lanzador).resolve()) if resolver_lanzador else str(lanzador)
        self.lanzador_configurado = str(lanzador)
        self._operador = None
        self.git = git
        self.runner = runner or subprocess.run
        self.estado = (Path(estado) if estado is not None else
                       directorio_estado() / "hasito").expanduser().resolve()
        self.prelanzar_habilitado = prelanzar
        self.clases_boat = ("suite-linux",) if reserva_boat else ()
        self.boat_esperar_s = boat_esperar_s
        self.suite_cancelable = suite_cancelable
        self.procesos = []

    @property
    def operador(self):
        return self._operador

    @operador.setter
    def operador(self, operador):
        # El tick inyecta un snapshot incluso si ya no quedan lotes vivos.
        self._operador = operador
        self.reintentar_cancelaciones()

    def argv_suite(self, candidato, worktree, evidencia, nombre, adelantar=None):
        argv = ("bash", self.lanzador, "--suite", candidato.C, "--perfil", "final",
                "--base", candidato.B, "--worktree", str(worktree),
                "--evidencia", str(evidencia), "--nombre", nombre)
        if adelantar is None:
            adelantar = self.prelanzar_habilitado
        return (*argv, "--adelantar") if adelantar else argv

    def raiz_adelantos(self):
        repo = self.operador.repo if self.operador is not None else ""
        return self.estado / "adelantos" / clave("repo", repo)

    def adelantos(self, tren_id):
        return self.raiz_adelantos() / clave("suite", tren_id)

    def opciones_lanzador(self, pila, argv, registro, *, suite=False):
        env = self.operador.entorno_lanzador(argv[1]) if self.operador is not None else None
        opciones = {}
        if env is not None:
            candado = pila.enter_context((registro / "candado").open("a"))
            # El lanzador conserva el flock aunque muera este tick.
            fcntl.flock(candado, fcntl.LOCK_SH)
            opciones.update(env=env, pass_fds=(candado.fileno(),))
        if suite and self.clases_boat:
            opciones["env"] = dict(os.environ if env is None else env,
                                   SEN_BOAT_PRIORIDAD="tren",
                                   SEN_BOAT_ESPERAR=str(self.boat_esperar_s))
        return opciones

    def fijar_lanzador(self, argv, tren_id, recibo):
        if self.operador is not None and self.operador.checkout is not None:
            lanzador = self.operador.lanzador(self.lanzador_configurado, tren_id, recibo)
            return (argv[0], lanzador, *argv[2:])
        return argv

    def proceso_duradero(self, pila, argv, opciones, candado, log):
        salida = pila.enter_context(log.open("ab"))
        descriptores = (*opciones.pop("pass_fds", ()), candado.fileno())
        self.procesos.append(subprocess.Popen(
            argv, stdin=subprocess.DEVNULL, stdout=salida, stderr=salida,
            start_new_session=True, pass_fds=descriptores, **opciones))

    def prelanzar(self, candidato, tren_id):
        if not self.prelanzar_habilitado:
            return
        self.reintentar_cancelaciones()
        registro = self.adelantos(tren_id) / clave(candidato.B, candidato.C)
        self.pedir_cancelaciones(self.adelantos(tren_id), excepto=registro)
        registro.mkdir(parents=True, exist_ok=True, mode=0o700)
        with ExitStack() as pila:
            vivo = pila.enter_context((registro / "prelanzando").open("a"))
            try:
                fcntl.flock(vivo, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                return
            if (registro / "cancelar.json").exists():
                return
            solicitud = registro / "solicitud.json"
            if solicitud.exists():
                argv = leer_json(solicitud)["argv"]
                if self.operador is not None:
                    self.operador.validar_guardado(argv[1])
            else:
                try:
                    wt = self.git.worktree(candidato.C)
                except FalloGit as exc:
                    raise ResultadoInvalido(str(exc)) from None
                evidencia = self.estado / clave("suite", tren_id) / "evidencia"
                argv = self.argv_suite(candidato, wt, evidencia, "suite-" + tren_id)
                argv = self.fijar_lanzador(argv, tren_id, registro / "cancelacion.json")
                guardar(solicitud, {"tren": tren_id, "B": candidato.B, "C": candidato.C,
                                    "argv": list(argv)})
            opciones = self.opciones_lanzador(pila, argv, registro, suite=True)
            self.proceso_duradero(pila, argv, opciones, vivo, registro / "lanzador.log")

    def pedir_cancelaciones(self, raiz, excepto=None):
        for solicitud in raiz.glob("*/solicitud.json"):
            registro = solicitud.parent
            if registro != excepto and not (registro / "cancelar.json").exists():
                try:
                    guardar(registro / "cancelar.json", True)
                    self.cancelar_adelanto(registro)
                except (OSError, ResultadoInvalido, FalloSnapshot, subprocess.SubprocessError):
                    continue

    def sin_adelantos_pendientes(self, tren, intentos=None, origen=None):
        """origen: en una continuación, el lote que corrió la suite (SEN-9726 U4).

        Los adelantos y la suite son del origen. Aunque no haya adelantos, la
        suite del origen debe terminar en el rojo que la continuación
        diagnostica. Su diario no trae la selección de esa suite: vale el
        último intento, y la cadena exige que los anteriores dieran 75.
        """
        from operador import lanzamiento_activo
        continuacion = getattr(tren.fase, "continua", None) is not None
        if continuacion != (origen is not None):
            return False
        origen = origen or tren.id
        raiz = self.adelantos(origen)
        candidato = tren.fase.candidato
        suite = self.estado / clave("suite", origen)
        if continuacion:
            if (self.adelantos(tren.id).exists() or (self.estado / clave("suite", tren.id)).exists()
                    or not (suite / "intento-0" / "solicitud.json").is_file()):
                return False
            orden = leer_json(suite / "intento-0" / "solicitud.json")
            adelantar = isinstance(orden, list) and "--adelantar" in orden
            if not self.argv_suite_valido(orden, candidato, suite, origen, adelantar):
                return False
            pasos = [r.name[8:] for r in suite.glob("intento-*")]
            if not all(p.isdecimal() for p in pasos):
                return False
            intento = max(int(p) for p in pasos)
            if not self.suite_terminada(suite, intento, orden, tren.fase.suite):
                return False
        for registro in raiz.iterdir() if raiz.exists() else ():
            solicitud = leer_json(registro / "solicitud.json")
            if (not isinstance(solicitud, dict) or solicitud.get("tren") != origen
                    or (solicitud.get("B"), solicitud.get("C")) != (candidato.B, candidato.C)
                    or registro.name != clave(candidato.B, candidato.C)
                    or (registro / "cancelar.json").exists()
                    or any(lanzamiento_activo(registro / c)
                           for c in ("prelanzando", "cancelando", "candado"))):
                return False
            argv = solicitud.get("argv")
            if not self.argv_suite_valido(argv, candidato, suite, origen, True):
                return False
            if not continuacion:
                intento, _ = (intentos or {}).get("suite", (0, 0))
            if not self.suite_terminada(suite, intento, argv, tren.fase.suite):
                return False
        return True

    def argv_suite_valido(self, argv, candidato, suite, tren_id, adelantar):
        return (isinstance(argv, list) and len(argv) >= 10 and argv[0] == "bash"
                and isinstance(argv[1], str) and Path(argv[1]).is_absolute()
                and isinstance(argv[9], str) and Path(argv[9]).name == candidato.C
                and (not adelantar or "--adelantar" in argv)
                and tuple(argv[2:]) == self.argv_suite(candidato, argv[9], suite / "evidencia",
                                                       "suite-" + tren_id, adelantar=adelantar)[2:])

    def suite_terminada(self, suite, intento, argv, ruta):
        """Los intentos 0..intento de la suite: empiezan por argv, reanudan con 75 y acaban en el rojo ruta."""
        from operador import lanzamiento_activo
        if any(not r.name[8:].isdecimal() or int(r.name[8:]) > intento
               for r in suite.glob("intento-*")):
            return False
        for paso in range(intento + 1):
            carpeta = suite / f"intento-{paso}"
            if lanzamiento_activo(carpeta / "candado"):
                return False
            recibo = leer_json(carpeta / "recibo.json")
            orden = leer_json(carpeta / "solicitud.json")
            if (not isinstance(orden, list) or not all(isinstance(a, str) for a in orden)
                    or not isinstance(recibo, dict) or recibo.get("argv") != orden
                    or type(recibo.get("codigo")) is not int):
                return False
            if paso == 0 and orden != argv:
                return False
            if paso:
                self.reanudacion(shlex.join(orden), argv, argv)
            if paso < intento and recibo["codigo"] != 75:
                return False
        return recibo["codigo"] == 1 and recibo.get("ruta") == ruta

    def cancelar_corridas(self, terminales, confirmadas):
        # La clave sólo decide si nacen adelantos: los que ya existen se cancelan aunque se apague.
        self.reintentar_cancelaciones()
        for tren in terminales:
            self.pedir_cancelaciones(self.adelantos(tren.id))
        return ()

    def reintentar_cancelaciones(self):
        self.procesos[:] = [p for p in self.procesos if p.poll() is None]
        for pedido in self.raiz_adelantos().glob("*/*/cancelar.json"):
            try:
                self.cancelar_adelanto(pedido.parent)
            except (OSError, ResultadoInvalido, FalloSnapshot, subprocess.SubprocessError):
                continue

    def cancelar_adelanto(self, registro):
        if (registro / "cancelacion.json").exists():
            return
        argv = leer_json(registro / "solicitud.json")["argv"]
        if self.operador is not None:
            # El proceso puede salir con 75 antes de que el tick limpie snapshots.
            self.operador.retener_lanzador(argv[1])
        with ExitStack() as pila:
            vivo = pila.enter_context((registro / "cancelando").open("a"))
            try:
                fcntl.flock(vivo, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                return
            # El coordinador anterior puede haber confirmado antes de soltar el candado.
            if (registro / "cancelacion.json").exists():
                return
            if self.operador is not None:
                self.operador.validar_guardado(argv[1])
            opciones = self.opciones_lanzador(pila, argv, registro)
            for nombre, texto in COORDINADOR.items():
                escribir(registro / nombre, texto)
            descriptores = (*opciones.get("pass_fds", ()), vivo.fileno())
            cancelar = (sys.executable, "-B", str(registro / "ejecucion_hasito.py"), str(registro),
                        ",".join(map(str, descriptores)),
                        *argv[:2], "--cancelar-suite", *argv[3:])
            self.proceso_duradero(pila, cancelar, opciones, vivo, registro / "cancelar.log")

    def argv_repetir(self, origen, commit, worktree, evidencia, nombre, fallo):
        return ("bash", self.lanzador, "--repetir", str(origen), "--sha", commit,
                "--worktree", str(worktree), "--veces", "2", "--unidad",
                fallo.check + "=" + fallo.unidad, "--evidencia", str(evidencia), "--nombre", nombre)

    def reanudacion(self, comando, anterior, actual=None):
        """Valida los argumentos del 75 y admite el traslado documentado a mini."""
        try:
            nuevo = tuple(shlex.split(comando))
        except ValueError:
            raise ResultadoInvalido("reanudar-invalido") from None
        def normalizar(argv):
            exigir(isinstance(argv, (list, tuple)) and len(argv) >= 4 and
                   all(isinstance(a, str) for a in argv) and Path(argv[1]).is_absolute(),
                   "reanudar-invalido")
            salida = []
            adelantar = False
            indice = 2
            while indice < len(argv):
                a = argv[indice]
                if a == "--hosts":
                    exigir(indice + 1 < len(argv) and argv[indice + 1] in ("auto", "mini"), "reanudar-invalido")
                    indice += 2
                elif a == "--espera-ci":
                    # El lanzador añade su plazo de crédito al comando de reanudación de un adelanto.
                    exigir(indice + 1 < len(argv) and argv[indice + 1].isdecimal(), "reanudar-invalido")
                    indice += 2
                elif a == "--reanudar":
                    indice += 1
                elif a == "--adelantar":
                    exigir(not adelantar, "reanudar-invalido")
                    adelantar = True
                    indice += 1
                else:
                    salida.append(a)
                    indice += 1
            # El lanzador ordena --perfil y --base de otra forma.
            exigir(len(salida) >= 2 and len(salida) % 2 == 0, "reanudar-invalido")
            pares = list(zip(salida[2::2], salida[3::2]))
            exigir(len({k for k, _ in pares}) == len(pares), "reanudar-invalido")
            return argv[0], salida[:2], sorted(pares), adelantar
        argumentos = normalizar(nuevo)
        exigir(nuevo.count("--reanudar") == 1 and argumentos == normalizar(anterior) and
               (actual is None or argumentos == normalizar(actual)), "reanudar-no-corresponde")
        return (nuevo[0], (actual if actual is not None else anterior)[1], *nuevo[2:])

    def argv_anterior_75(self, registro):
        intento = int(registro.name.removeprefix("intento-"))
        for previo in range(intento - 1, -1, -1):
            recibo = registro.with_name("intento-" + str(previo)) / "recibo.json"
            if recibo.is_file():
                guardado = leer_json(recibo)
                # Un rechazo 64 o una cancelación puede intercalarse sin cambiar el comando del 75.
                if isinstance(guardado, dict) and guardado.get("codigo") == 75:
                    return guardado.get("argv")
        raise ResultadoInvalido("reanudar-no-corresponde")

    def correr(self, argv, registro, tren_id, reanudar="", repeticion=False, permitir_lanzar=True,
               adelanto=None):
        """Una clave de efecto conserva su recibo; un crash se reengancha al lanzador."""
        registro.mkdir(parents=True, exist_ok=True, mode=0o700)
        recibo = registro / "recibo.json"
        solicitud = registro / "solicitud.json"
        rechazos = (SUITE_CANCELADA, 64) if self.suite_cancelable and not repeticion else (64,)
        guardado = leer_json(recibo) if recibo.exists() else None
        argv_guardado = guardado.get("argv") if isinstance(guardado, dict) else None
        if solicitud.exists():
            solicitado = leer_json(solicitud)
            exigir(guardado is None or solicitado == argv_guardado, "recibo-no-corresponde")
            argv_guardado = solicitado
        anterior = argv_guardado
        if reanudar and anterior is None:
            anterior = self.argv_anterior_75(registro)
        if not repeticion and isinstance(anterior, list):
            # Cambiar la clave afecta al trabajo nuevo. Conserva el modo guardado.
            argv = tuple(a for a in argv if a != "--adelantar")
            if "--adelantar" in anterior:
                argv += ("--adelantar",)
        if reanudar:
            argv = self.reanudacion(reanudar, anterior, argv)
        if solicitud.exists() or recibo.exists():
            exigir(isinstance(argv_guardado, list) and len(argv_guardado) == len(argv) and
                   argv_guardado[0] == argv[0] and isinstance(argv_guardado[1], str) and
                   Path(argv_guardado[1]).is_absolute() and argv_guardado[2:] == list(argv[2:]),
                   "recibo-no-corresponde")
            argv = tuple(argv_guardado)
        if recibo.exists():
            exigir(isinstance(guardado, dict) and isinstance(guardado.get("ruta"), str) and
                   type(guardado.get("codigo")) is int and guardado["codigo"] in (0, 1, 75, *rechazos),
                   "recibo-invalido")
            return Path(guardado["ruta"]), guardado["codigo"], argv
        # Recuperar evidencia ya producida no requiere permiso para trabajo nuevo.
        if not permitir_lanzar:
            return None
        if solicitud.exists():
            if self.operador is not None:
                self.operador.validar_guardado(argv[1])
        else:
            if adelanto is not None:
                lanzador_adelantado = leer_json(adelanto / "solicitud.json")["argv"][1]
                if self.operador is not None:
                    self.operador.validar_guardado(lanzador_adelantado)
                argv = (argv[0], lanzador_adelantado, *argv[2:])
            else:
                argv = self.fijar_lanzador(argv, tren_id, recibo)
            guardar(solicitud, list(argv))
        opciones = {"capture_output": True, "text": True, "check": False}
        try:
            with ExitStack() as pila:
                # La repetición no desborda al desk: pide Boat igual que la suite.
                opciones.update(self.opciones_lanzador(pila, argv, adelanto or registro,
                                                       suite=True))
                resultado = self.runner(list(argv), **opciones)
        except (OSError, subprocess.SubprocessError):
            raise ResultadoInvalido("lanzador-no-disponible") from None
        if resultado.returncode in rechazos:
            # El rechazo no trae resultado de producto; conserva stdout/stderr
            # y un recibo durable para que otro tick no vuelva a lanzarlo.
            log = registro / "lanzador.log"
            log.write_text(resultado.stdout + resultado.stderr, encoding="utf-8")
            guardar(recibo, {"argv": list(argv), "ruta": str(log), "codigo": resultado.returncode})
            return log, resultado.returncode, argv
        exigir(resultado.returncode in (0, 1, 75), "salida-no-utilizable")
        etiqueta = "REPETICION" if repeticion else "SUITE"
        campo = "repeticion" if repeticion else "resultado"
        patron = r"^" + etiqueta + r" veredicto=(0|1|75) " + campo + r"=(.+)$"
        lineas = [re.fullmatch(patron, linea) for linea in resultado.stdout.splitlines()]
        encontrados = [m for m in lineas if m]
        if resultado.returncode == 75 and not encontrados and not repeticion:
            # El lanzador no arranca nada mientras el despacho anterior no confirme su parada. No hay
            # resultado de suite: queda lo que explicó y el siguiente tick repite el comando guardado.
            (registro / "lanzador.log").write_text(resultado.stdout + resultado.stderr, encoding="utf-8")
            raise ResultadoInvalido("despacho-aplazado")
        exigir(len(encontrados) == 1 and int(encontrados[0][1]) == resultado.returncode, "salida-sin-recibo")
        ruta = Path(encontrados[0][2])
        exigir(ruta.is_absolute() and ruta.is_file(), "resultado-ilegible")
        guardar(recibo, {"argv": list(argv), "ruta": str(ruta), "codigo": resultado.returncode})
        return ruta, resultado.returncode, argv

    def suite(self, candidato, tren_id, intento=0, reanudar="", permitir_lanzar=True, *,
              solo_recibos=False):
        try:
            raiz = self.estado / clave("suite", tren_id)
            registro = raiz / ("intento-" + str(intento))
            if solo_recibos and not (registro / "recibo.json").exists():
                return None
            wt = self.git.worktree(candidato.C)
            adelanto = None
            if permitir_lanzar and not solo_recibos:
                self.reintentar_cancelaciones()
                propuesto = self.adelantos(tren_id) / clave(candidato.B, candidato.C)
                self.pedir_cancelaciones(propuesto.parent, excepto=propuesto)
                if (intento == 0 and (propuesto / "solicitud.json").exists()
                        and not (propuesto / "cancelar.json").exists()):
                    adelanto = propuesto
            # Un adelanto vivo se confirma con su mismo modo aunque la clave se haya apagado después.
            argv = self.argv_suite(candidato, wt, raiz / "evidencia", "suite-" + tren_id,
                                   adelantar=True if adelanto is not None else None)
            recibo = self.correr(argv, registro, tren_id, reanudar,
                                 permitir_lanzar=permitir_lanzar and not solo_recibos,
                                 adelanto=adelanto)
            if recibo is None:
                return None
            ruta, codigo, _ = recibo
            if codigo == 64:
                return str(ruta), RechazoLanzador(str(ruta))
            if codigo == SUITE_CANCELADA:
                return str(ruta), RechazoLanzador(str(ruta), "suite-cancelada")
            r = leer_json(ruta)
            exigir(isinstance(r, dict) and r.get("veredicto") == codigo, "salida-no-corresponde")
            return str(ruta), leer_suite(r, candidato.C, candidato.B)
        except FalloGit as exc:
            if solo_recibos:
                raise
            raise ResultadoInvalido(str(exc)) from None

    def repetir(self, candidato, suite, solicitud, commit, tren_id, intento=0, reanudar="",
                permitir_lanzar=True, *, solo_recibos=False):
        try:
            if permitir_lanzar and not solo_recibos:
                self.reintentar_cancelaciones()
            raiz = self.estado / clave("repetir", tren_id, solicitud.id)
            registro = raiz / ("intento-" + str(intento))
            if solo_recibos and not (registro / "recibo.json").exists():
                return None
            wt = self.git.worktree(commit)
            prefijo = "diag-" if commit == candidato.C else "repro-"
            argv = self.argv_repetir(suite, commit, wt, raiz / "evidencia",
                                    prefijo + solicitud.id, solicitud.fallo)
            recibo = self.correr(argv, registro, tren_id, reanudar, repeticion=True,
                                 permitir_lanzar=permitir_lanzar and not solo_recibos)
            if recibo is None:
                return None
            ruta, codigo, argv = recibo
            if codigo == 64:
                return RechazoLanzador(str(ruta))
            r = leer_json(ruta)
            exigir(isinstance(r, dict) and r.get("veredicto") == codigo, "salida-no-corresponde")
            resultado = leer_repeticion(r, commit, suite, candidato.C, candidato.B, solicitud.fallo)
            if isinstance(resultado, Repeticion):
                resultado = replace(resultado, comando=tuple(a for a in argv if a != "--reanudar"))
            return resultado
        except (FalloGit, OSError) as exc:
            if solo_recibos:
                raise
            raise ResultadoInvalido(str(exc) if isinstance(exc, FalloGit) else "origen-ilegible") from None
