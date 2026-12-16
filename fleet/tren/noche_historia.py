"""Reconstrucción de apariciones a partir de un prefijo lógico del ledger."""
import json
import math

import guardia
from dominio import (Admitido, Estado, LIMITE_RELEGACIONES_SIN_ATRIBUCION, Motivo,
                     Pausa, Rechazado, Retenido, Terminal, clave, datos, desde_datos)
from git_ops import sha
from juicios import POLITICA, base_y_commit, politica, tren_pausado
from latencia import RETENIDOS_SESION
from ledger import firma_pausa
from preaterrizaje import autorizaciones


VENCIDA = "infraestructura:pre-aterrizaje:ventana-vencida"
PERMISO = (Motivo.PILOTO, Motivo.MERGE_READY)


def instante(t):
    return type(t) in (float, int) and math.isfinite(t) and abs(t) < 253402300800


def codigo(pausa):
    if pausa.motivo == "infraestructura" and pausa.detalle == "pre-aterrizaje:ventana-vencida":
        return VENCIDA
    # De una regla de prefijo sólo se publica la parte fija, nunca la unidad.
    patrones = [d for m, d in POLITICA if m == pausa.motivo and
                (d == pausa.detalle or d.endswith(":") and pausa.detalle.startswith(d))]
    if patrones:
        return (pausa.motivo + ":" + max(patrones, key=len)).rstrip(":")
    return pausa.motivo if any(m == pausa.motivo for m, _ in POLITICA) else "otra-causa"


def relegacion(plan, eventos, t, anteriores, trenes, entradas):
    """El reductor aparta un lote por paso, incluso sin guardar una pausa."""
    efectos = [e for e in plan.get("efectos", ()) if e["tipo"] == "lote-relegado"]
    if not efectos and not eventos:
        return None
    efecto, = efectos
    evento, = eventos
    lote, bruto = efecto["datos"]
    d = json.loads(bruto)
    tren, anterior = trenes[lote], anteriores[lote]
    base, commit = base_y_commit(anterior)
    miembros = [entradas[r] for r in tren.recibos]
    vivos = [e for e in miembros if not isinstance(e.admision, Rechazado)]
    if (evento != (t, d) or d["tren"] != lote or not base or d["B"] != base
            or d.get("C", commit) != commit or not isinstance(d["motivo"], str) or not d["motivo"]
            or isinstance(anterior.fase, Terminal) or tren.fase != Terminal("RELEGADO")
            or not miembros or tren.recibos != anterior.recibos or len(set(tren.recibos)) != len(miembros)
            or any(e.tren for e in miembros) or any(e.relegada_en_base != base for e in vivos)
            or not isinstance(d["prs"], list) or not all(map(pr_valido, d["prs"]))
            or sorted(d["prs"]) != sorted(e.entrega.pr for e in vivos)):
        raise ValueError
    return d


def vinculo_retencion(e, estado, trenes, entradas):
    if e is None:
        return False
    if not e.tren:
        return True
    tren = trenes.get(e.tren)
    if tren and e.entrega.recibo in tren.recibos:
        return True
    # juicios.resolver devuelve el head nuevo en el último lote relegado del PR.
    caso = dict(tren=None, recibos={e.entrega.recibo: e.entrega.pr})
    if not guardia.vinculos_completos(caso, estado):
        return False
    return next((t.id for t in reversed(estado.trenes) if t.fase == Terminal("RELEGADO")
                 and any(r in entradas and entradas[r].entrega.pr == e.entrega.pr for r in t.recibos)),
                None) == e.tren


class Caso:
    def __init__(self, fila, estado, entrada=None, apartado=None):
        self.repo = estado.repo
        self.origen = fila["seq"]
        self.inicio = self.ultimo = fila["instante"]
        self.origen_guardia, self.desde_guardia = self.origen, self.inicio
        self.liberado = self.resuelto = self.retorno = self.avance = None
        self.actuacion = self.aviso = self.decision = self.id_decision = None
        self.proxima = self.detectado = self.ultimo_aviso = None
        self.intentos = dict(agente=None, juicio=None)
        self.episodio = None
        self.reintento = False
        self.sin_arranque = False
        self.fallos_aviso = 0
        self.permiso = self.vence = None
        self.cronologia = []
        self.anotar(fila, "inicio")
        self.incompleto = False
        self.tren = self.base = self.firma = None
        if apartado:
            self.tipo = "seguimiento"
            self.tren = apartado.id
            self.causa = "lote-relegado"
            self.guardia = None
            self.id = clave(self.tipo, self.repo, self.tren, self.origen)[:24]
            self.recibos = {e.entrega.recibo: e.entrega.pr for e in estado.entradas
                            if e.entrega.recibo in apartado.recibos}
            self.liberar(fila, True)
        elif entrada:
            self.tipo = "retencion"
            recibo = entrada.entrega.recibo
            self.recibos = {recibo: entrada.entrega.pr}
            self.causa = entrada.admision.motivo.value
            self.llave = "retencion:" + self.causa
            self.guardia = None
            self.id = clave(self.tipo, self.repo, recibo, self.causa, self.origen)[:24]
            self.recurrente = guardia.retenida(entrada, estado)
            self.ambigua = False
        else:
            self.tipo = "pausa"
            self.firma = firma_pausa(estado)
            pausa, self.tren = self.firma
            tren = tren_pausado(estado)
            self.base = base_y_commit(tren)[0] if tren else None
            self.recibos = {e.entrega.recibo: e.entrega.pr for e in estado.entradas
                            if tren and e.entrega.recibo in tren.recibos}
            self.causa = codigo(pausa)
            self.llave = guardia.llave_pausa(pausa)
            self.guardia = clave("pausa", self.repo, self.origen)
            self.id = self.guardia[:24]
            self.automatica = bool(tren and pausa.relegable and politica(pausa).get("automatica"))
            self.proxima = estado.pausa.hasta
        self.prs = sorted(set(self.recibos.values()))
        if self.firma and self.firma[0].pr and self.firma[0].pr not in self.prs:
            self.prs.append(self.firma[0].pr)

    def anotar(self, fila, hecho, avance=False):
        t = fila["instante"]
        self.cronologia.append(dict(seq=fila["seq"], instante=t, hecho=hecho))
        if avance:
            self.avance = t

    def liberar(self, fila, relegado):
        if relegado:
            self.retorno = dict(tren=self.tren, pendientes=list(self.recibos), regresos={}, terminales={})
        self.liberado = fila["instante"]
        self.proxima = None
        self.anotar(fila, "liberado", True)

    def autorizar(self, fila, d):
        if self.causa not in (*PERMISO, VENCIDA) or self.liberado is not None:
            return
        pr, head = d.get("pr"), d.get("head")
        if (not pr_valido(pr) or not sha(head) or len(self.recibos) != 1
                or self.recibos.get(clave("entrega", self.repo, pr, head)) != pr):
            return
        t = fila["instante"]
        if fila["tipo"] == "ventana-dada":
            if type(d["apto_doble"]) is not bool or not sha(d["main"]):
                raise ValueError
            entrada = dict(head=head, ventana=dict(inicio=d["inicio"], fin=d["fin"]))
            ventana = autorizaciones({"heads_autorizados": [entrada]})[head]
            if ventana.inicio != math.floor(t):
                raise ValueError
            self.vence = ventana.fin
        else:
            if type(d.get("con_ventana")) is not bool or not isinstance(d.get("apto"), str) or not d["apto"]:
                raise ValueError
            if d["con_ventana"]:
                # El fin sólo consta en la ventana-dada de la misma escritura.
                self.permiso = "sin-fechas"
                return
            self.vence = None
        self.permiso = "registrada"
        self.anotar(fila, "autorizacion-registrada", True)

    def actuar(self, fila, d):
        tipo = fila["tipo"]
        if d.get("repo", self.repo) != self.repo:
            return
        if tipo in ("ventana-dada", "autorizado-apto-doble"):
            self.autorizar(fila, d)
        elif tipo == "juicio-registrado":
            if self.liberado is not None or d.get("repo") != self.repo or not d.get("id"):
                return
            if self.firma:
                if (d.get("pausa_id") != self.guardia or d.get("tren") != self.tren
                        or d.get("decision") not in politica(self.firma[0])
                        or d.get("decision") == "automatica"):
                    return
            elif not self.recurrente or d.get("tren") or d.get("pr") not in self.prs:
                return
            self.id_decision = d["id"]
            self.decision = "registrada"
            self.anotar(fila, self.decision, True)
        elif tipo == "juicio-resuelto" and self.id_decision and d.get("id") == self.id_decision:
            if d.get("resultado") in ("aplicada", "rechazada"):
                self.decision = d["resultado"]
                self.anotar(fila, self.decision, self.decision == "aplicada")
        elif tipo in ("guardia-escalo", "guardia-actuo"):
            self.evento_guardia(fila, d)

    def evento_guardia(self, fila, d):
        resultado = d.get("resultado")
        if (not self.guardia or d.get("clave") != self.guardia or d.get("causa") != self.llave
                or resultado == "tope-diario"):
            return
        if "origen" in d and (type(d["origen"]) is not int or d["origen"] != self.origen_guardia):
            return
        if not self.firma and self.ambigua and "origen" not in d:
            raise ValueError
        detectado = d.get("detectado")
        if detectado is not None:
            if not instante(detectado) or not self.inicio <= detectado <= fila["instante"]:
                raise ValueError
            self.detectado = detectado
        actuacion = fila["tipo"] == "guardia-actuo"
        aviso = not actuacion and d.get("aviso") in guardia.AVISO_TERMINAL + ("fallido",)
        self.contar_agente(fila, d, actuacion, aviso)
        if actuacion and resultado in ("juicio-ejecutado", "juicio-aplicado"):
            self.actuacion = resultado
            self.anotar(fila, resultado)
        if aviso:
            self.aviso = "incierto" if d["aviso"] == "reservado" else d["aviso"]
            self.ultimo_aviso = fila["instante"]
            if self.aviso == "fallido":
                self.fallos_aviso += 1
            self.anotar(fila, "aviso-" + self.aviso)

    def contar_agente(self, fila, d, actuacion, aviso):
        # Tras una respuesta se puede repetir el juicio o el aviso, nunca el agente.
        if self.intentos["agente"] and not self.reintento:
            return
        resultado = d.get("resultado")
        codigo = d.get("codigo")
        if (not actuacion and resultado == "lanzamiento-agente" and d.get("fase") == "lanzamiento"
                and "codigo" in d and codigo is None and d.get("reintento") is True and "aviso" not in d):
            self.sin_arranque = True
            return
        plazo = resultado == "plazo-agente" and d.get("fase") == "plazo" and "codigo" in d and codigo is None
        if not plazo and type(codigo) is not int:
            return
        fallo = (not actuacion and d.get("fase") == "proceso" and
                 (resultado == "salida-agente" and codigo != 0 or
                  resultado == "respuesta-invalida" and codigo == 0))
        if "reintento" in d:
            if not fallo or self.reintento or d["reintento"] is not True or "aviso" in d:
                return
        elif fallo or plazo:
            if not aviso or fallo and not (self.reintento or self.sin_arranque):
                return
        elif d.get("fase") != "respuesta" or codigo != 0:
            return
        elif actuacion:
            if resultado not in ("juicio-ejecutado", "juicio-aplicado"):
                return
        elif resultado != "episodio-cambio" and (not aviso or resultado not in (
                "escalo", "fuera-de-lista", "juicio-rechazado", "juicio-sin-candado",
                "juicio-rechazado-por-tick", "juicio-sin-registro", "juicio-sin-aplicar",
                "tick-detenido", "episodio-no-vigente", "decision-ajena")):
            return
        self.intentos["agente"] = 2 if self.reintento else 1
        self.reintento = "reintento" in d
        self.anotar(fila, "intento-agente")

    def contrastar(self, fila, estado, apartado, entradas, trenes):
        t = fila["instante"]
        if (self.firma and not self.retorno and estado.pausa and estado.pausa.motivo in ("manual", "etapa-1")
                and self.causa not in ("manual", "etapa-1")):
            return
        self.incompleto = False
        if self.tipo == "retencion":
            e = entradas.get(next(iter(self.recibos)))
            if not vinculo_retencion(e, estado, trenes, entradas):
                self.incompleto = True
                return
            if not e.terminal and e.caducada is None and isinstance(e.admision, Retenido):
                if e.admision.motivo in (Motivo.CUSTODIA, Motivo.INCIERTO):
                    self.incompleto = True
                    return
                if e.admision.motivo.value == self.causa:
                    self.ultimo = t
                    self.recurrente = guardia.retenida(e, estado)
                    if self.permiso and (self.avance is None or t > self.avance):
                        self.permiso = self.vence = None
                    return
        elif not guardia.vinculos_completos(dict(tren=self.tren, recibos=self.recibos), estado):
            self.incompleto = True
            return
        elif not self.retorno:
            if self.firma == firma_pausa(estado):
                self.ultimo = t
                if estado.pausa.motivo == "manual":
                    self.proxima = estado.pausa.hasta
                return
            relegado = self.tren and trenes[self.tren].fase == Terminal("RELEGADO")
            if relegado and (not apartado or apartado["tren"] != self.tren or apartado["B"] != self.base
                             or apartado["motivo"] != self.firma[0].detalle):
                self.incompleto = True
                return
            self.liberar(fila, relegado)
        self.ultimo = t
        if self.retorno:
            if guardia.comprobar_regresos(self.retorno, estado, fila):
                for grupo, hecho in (("regresos", "regreso"), ("terminales", "terminal")):
                    for recibo, dato in self.retorno[grupo].items():
                        if dato["seq"] == fila["seq"]:
                            self.anotar(fila, hecho, True)
                            self.cronologia[-1]["pr"] = self.recibos[recibo]
            if self.retorno["pendientes"]:
                return
        self.resuelto = t
        self.anotar(fila, "resuelto", True)

    def orientar(self, hasta):
        if self.resuelto is not None:
            return "resuelto", None, None, None
        if self.incompleto or self.permiso == "sin-fechas":
            estado = "autorizacion" if self.causa in PERMISO else "retenido"
            return estado, "operador", "verificar-evidencia", "foto-completa"
        if self.retorno:
            return "retenido", "operador", "seguir-recibos", "nuevo-tren-o-terminal"
        if self.decision in ("registrada", "aplicada"):
            return "retenido", "operador", "confirmar-decision", "siguiente-tick"
        atendido = self.aviso in guardia.AVISO_TERMINAL
        if self.actuacion and self.decision is None and not atendido:
            return "retenido", "guardia", "verificar-juicio", "registro-de-decision"
        vencida = self.vence is not None and self.vence <= hasta
        if self.causa == VENCIDA:
            if self.permiso and not vencida:
                return "retenido", "operador", "reanudar", "reanudacion"
            return "autorizacion", "operador", "renovar-autorizacion-head-y-reanudar", "ventana-vigente"
        if self.causa in PERMISO:
            if vencida:
                return "autorizacion", "responsable-del-repo", "renovar-autorizacion-head", "ventana-vigente"
            if self.permiso:
                return "retenido", "operador", "confirmar-admision", "siguiente-tick"
            return "autorizacion", "responsable-del-repo", "autorizar-head", "autorizacion-del-head"
        if self.causa == "etapa-1":
            return "autorizacion", "responsable-del-repo", "revisar-pausa", "reanudacion"
        if self.causa == "manual":
            return "retenido", "responsable-del-repo", "revisar-pausa", "levantar-o-vencer"
        if self.firma:
            if self.automatica:
                return "retenido", "operador", "comprobar-relegacion", "siguiente-tick"
            if politica(self.firma[0]):
                responsable = "guardia" if not atendido and guardia.permitidas(self.llave) else "sesion"
                return "retenido", responsable, "revisar-juicio", "decision-admisible"
        if self.causa in RETENIDOS_SESION:
            return "retenido", "sesion", "revisar-pr", "nueva-admision"
        if not self.firma and self.recurrente:
            return "retenido", "sesion" if atendido else "guardia", "revisar-reincidencia", "juicio-de-retencion"
        return "retenido", "operador", "verificar-estado", "siguiente-tick"

    def publicar(self, desde, hasta):
        estado, responsable, accion, condicion = self.orientar(hasta)
        fin = self.resuelto if self.resuelto is not None else hasta
        c = dict(id=self.id, repo=self.repo, tipo=self.tipo, prs=self.prs, causa=self.causa,
                 inicio=self.inicio, edad_s=fin-self.inicio, avance=self.avance, observado=self.ultimo,
                 estado=estado, intentos=self.intentos, aviso=self.aviso, decision=self.decision,
                 responsable=responsable, accion=accion, condicion=condicion, detectado=self.detectado,
                 proxima=self.proxima if accion and self.aviso not in guardia.AVISO_TERMINAL else None,
                 resuelto=self.resuelto,
                 incompleto=self.incompleto or self.permiso == "sin-fechas", actuacion=self.actuacion)
        if self.tipo != "retencion":
            c.update(liberado=self.liberado, lote=clave("lote", self.tren)[:16] if self.tren else None)
        else:
            c.update(retencion_s=fin-max(desde, self.inicio))
        if self.retorno:
            c["seguimiento_s"] = fin - max(desde, self.liberado)
            for k in ("pendientes", "regresos", "terminales"):
                c[k] = sorted(self.recibos[r] for r in self.retorno[k])
        return c


def foto(plan, repo):
    bruto = plan["estado"]
    if not all(k in bruto for k in ("entradas", "trenes", "pausa")):
        raise ValueError
    estado = desde_datos(bruto)
    if not isinstance(estado, Estado) or estado.repo != repo:
        raise ValueError
    pausa = estado.pausa
    if pausa is not None and (not isinstance(pausa, Pausa) or not isinstance(pausa.motivo, str)
                              or not isinstance(pausa.detalle, str) or
                              pausa.hasta is not None and not instante(pausa.hasta) or
                              pausa.pr is not None and not pr_valido(pausa.pr)):
        raise ValueError
    entradas = {e.entrega.recibo: e for e in estado.entradas}
    trenes = {t.id: t for t in estado.trenes}
    if len(entradas) != len(estado.entradas) or len(trenes) != len(estado.trenes):
        raise ValueError
    if any(not pr_valido(pr) or type(n) is not int or n < 0
           for pr, n in estado.relegaciones_sin_atribucion):
        raise ValueError
    for e in estado.entradas:
        if (e.entrega.repo != repo or not pr_valido(e.entrega.pr)
                or not isinstance(e.admision, (Admitido, Retenido, Rechazado))
                or e.terminal is not None and not isinstance(e.terminal, Terminal)
                or e.caducada is not None and not instante(e.caducada)):
            raise ValueError
    tren = tren_pausado(estado)
    if tren and (not set(tren.recibos) <= entradas.keys() or len(set(tren.recibos)) != len(tren.recibos)):
        raise ValueError
    return estado, entradas, trenes


def pr_valido(pr):
    return type(pr) is int and 0 < pr < 2**63


def leer_guardia(repo, hasta):
    try:
        g = guardia.json_estricto(guardia.ruta_estado(repo).read_text(encoding="utf-8"))
        if (type(g["version"]) is int and g["version"] == 1 and isinstance(g["episodios"], dict)
                and instante(g["ultima_pasada"]) and g["ultima_pasada"] < hasta):
            return g["ultima_pasada"], g["episodios"]
    except (OSError, ValueError, KeyError, TypeError, RecursionError):
        pass
    return None, {}


def vincular_episodio(caso, ep, pasada, seq, t):
    # Una pasada posterior podría haber mutado los contadores sin cambiar la clave.
    if not isinstance(ep, dict) or ep.get("observacion") != dict(seq=seq, instante=t):
        return
    inicio = caso.inicio
    if (ep.get("tipo") != caso.tipo or ep.get("causa") != caso.llave
            or ep.get("desde") != caso.desde_guardia or type(ep.get("origen")) is not int
            or ep["origen"] != caso.origen_guardia
            or ep.get("recibos") != caso.recibos
            or ep.get("tren") != caso.tren or not instante(ep.get("detectado"))
            or not instante(ep.get("visto")) or not inicio <= ep["detectado"] <= ep["visto"] <= pasada
            or t > pasada or any(not instante(ep[k]) or not ep["detectado"] <= ep[k] <= pasada
                                 for k in ("avance", "reservado_en", "avisado_en", "liberado_en")
                                 if ep.get(k) is not None)):
        return
    if caso.firma and ep.get("huella") != clave("firma-pausa", caso.repo, datos(caso.firma[0]), caso.tren or ""):
        return
    if (ep.get("reservado_en") is not None and ep.get("avisado_en") is not None
            and ep["avisado_en"] < ep["reservado_en"]):
        return
    caso.episodio = ep


def enriquecer(caso):
    """Incorpora la copia y devuelve el contador si acredita fallos sin registro."""
    ep = caso.episodio
    caso.detectado = ep["detectado"]
    for tipo, d in (("agente", ep), ("juicio", ep.get("juicio"))):
        n = d.get("intentos") if isinstance(d, dict) else None
        if type(n) is not int or not 0 < n <= 100:
            continue
        # El contador de la copia se reserva antes de crear el proceso.
        if tipo == "agente":
            if ep.get("resultado") == "lanzamiento-agente":
                continue
            if caso.sin_arranque:
                n -= 1
        if n:
            caso.intentos[tipo] = max(n, caso.intentos[tipo] or 0)
    aviso = ep.get("aviso")
    # La guardia persiste el resultado antes de intentar escribir en el ledger.
    # Sólo una reserva posterior puede superar el último fallo registrado.
    posterior = (caso.aviso == "fallido" and aviso in guardia.AVISO_TERMINAL
                 and instante(ep.get("reservado_en")) and ep["reservado_en"] > caso.ultimo_aviso
                 and (aviso != "entregado" or instante(ep.get("avisado_en"))))
    if posterior or caso.aviso is None and aviso in guardia.AVISO_TERMINAL + ("fallido", "omitido"):
        caso.aviso = "incierto" if aviso == "reservado" else aviso
    if instante(ep.get("proxima")) and ep["proxima"] >= ep["detectado"]:
        caso.proxima = ep["proxima"]
    # Un fallo adicional puede constar sólo en la copia, incluso a la misma hora.
    fallos = ep.get("aviso_intentos")
    if (aviso == caso.aviso == "fallido" and type(fallos) is int
            and caso.fallos_aviso < fallos < guardia.AVISOS_FALLIDOS
            and instante(ep.get("reservado_en"))
            and (caso.ultimo_aviso is None or ep["reservado_en"] >= caso.ultimo_aviso)):
        return fallos
    return None


def vincular_guardia(abiertos, fila, estado, rachas, claves):
    # Guardia fecha la racha por PR. Un recibo nuevo puede empezar más tarde.
    t = fila["instante"]
    rachas = {pr: rachas.get(pr, (fila["seq"], t)) for pr, n in estado.relegaciones_sin_atribucion
              if n >= LIMITE_RELEGACIONES_SIN_ATRIBUCION}
    # Sólo se puede repetir la clave durante la racha o en el mismo segundo.
    segundos = {int(inicio) for _, inicio in rachas.values()}
    segundos.add(int(t))
    claves = {k: v for k, v in claves.items() if v[1] in segundos}
    for caso in abiertos:
        if caso.tipo != "retencion" or not caso.recurrente or caso.prs[0] not in rachas:
            continue
        racha = rachas[caso.prs[0]]
        caso.origen_guardia, caso.desde_guardia = racha
        segundo = int(caso.desde_guardia)
        caso.guardia = f"retencion:{next(iter(caso.recibos))}:{segundo}"
        origen, _ = claves.setdefault(caso.guardia, (caso.origen, segundo))
        caso.ambigua = origen != caso.origen
    return rachas, claves


def proyectar(filas, repo, desde, hasta):
    pasada, episodios = leer_guardia(repo, hasta)
    primero = ultimo = None
    parcial = False
    sin_latido = 0
    abiertos, cerrados, eventos = [], [], []
    cerrados_guardia = {}
    anteriores, rachas, claves = {}, {}, {}
    incierto = False
    for fila in filas:
        t, tipo = fila["instante"], fila["tipo"]
        if not instante(t):
            parcial = True
            continue
        if t >= hasta:
            continue
        if tipo not in ("operativo", "lote-relegado", "juicio-registrado", "juicio-resuelto",
                        "guardia-actuo", "guardia-escalo", "ventana-dada", "autorizado-apto-doble"):
            continue
        try:
            plan = json.loads(fila["payload"])
            if not isinstance(plan, dict):
                raise ValueError
            if tipo == "lote-relegado":
                eventos.append((t, plan))
                continue
            if tipo != "operativo":
                destinos = abiertos
                if tipo in ("guardia-actuo", "guardia-escalo"):
                    # La guardia verifica juicios y reintenta sus avisos aun tras la admisión.
                    llave = plan.get("clave")
                    destinos = [c for c in abiertos if c.guardia == llave]
                    destinos.extend(cerrados_guardia.get(llave, ()))
                    if "origen" in plan:
                        destinos = [c for c in destinos if c.origen_guardia == plan["origen"]]
                    if len(destinos) > 1:
                        raise ValueError
                for caso in destinos:
                    if t >= caso.cronologia[-1]["instante"] and t >= caso.ultimo:
                        caso.actuar(fila, plan)
                continue
            if ultimo is not None and t < ultimo:
                raise ValueError
            estado, entradas, trenes = foto(plan, repo)
        except (ValueError, KeyError, TypeError, AttributeError, RecursionError):
            parcial = True
            if tipo == "operativo":
                eventos.clear()
                anteriores = {}
            continue
        if ultimo is None:
            primero = t
        else:
            sin_latido += max(0, t - max(desde, ultimo + guardia.TICK_PARADO_S))
        parcial |= incierto and t > desde
        ultimo = t
        incierto = False
        try:
            apartado = relegacion(plan, eventos, t, anteriores, trenes, entradas)
        except (ValueError, KeyError, TypeError, AttributeError, RecursionError):
            apartado = None
            parcial = True
        if not apartado and any(tren.fase == Terminal("RELEGADO") and lote in anteriores
                                and not isinstance(anteriores[lote].fase, Terminal)
                                for lote, tren in trenes.items()):
            parcial = True
        anteriores = trenes
        if apartado and not any(c.tren == apartado["tren"] for c in abiertos):
            abiertos.append(Caso(fila, estado, apartado=trenes[apartado["tren"]]))
        vigentes = []
        for caso in abiertos:
            caso.contrastar(fila, estado, apartado, entradas, trenes)
            parcial |= caso.incompleto and t >= desde
            if caso.resuelto is None:
                vigentes.append(caso)
            elif caso.resuelto >= desde:
                cerrados.append(caso)
                if caso.guardia:
                    cerrados_guardia.setdefault(caso.guardia, []).append(caso)
                    if caso.guardia in episodios:
                        vincular_episodio(caso, episodios[caso.guardia], pasada, fila["seq"], t)
        abiertos = vigentes
        eventos.clear()
        if estado.pausa and not any(c.firma == firma_pausa(estado) and not c.retorno for c in abiertos):
            abiertos.append(Caso(fila, estado))
        retenidos = {(next(iter(c.recibos)), c.causa) for c in abiertos if c.tipo == "retencion"}
        for r, e in entradas.items():
            if not e.terminal and e.caducada is None and e.admision == Retenido(Motivo.INCIERTO):
                incierto = True
            if (isinstance(e.admision, Retenido) and not e.terminal and e.caducada is None
                    and e.admision.motivo not in (Motivo.CUSTODIA, Motivo.INCIERTO)
                    and (r, e.admision.motivo.value) not in retenidos):
                abiertos.append(Caso(fila, estado, e))
        rachas, claves = vincular_guardia(abiertos, fila, estado, rachas, claves)
        for caso in abiertos:
            if caso.guardia in episodios:
                vincular_episodio(caso, episodios[caso.guardia], pasada, fila["seq"], t)
    parcial |= incierto or bool(eventos) or any(c.incompleto or c.permiso == "sin-fechas" for c in abiertos)
    operador = "desconocido"
    if ultimo is not None:
        operador = "vencido" if hasta-ultimo > guardia.TICK_PARADO_S else "vigente"
        sin_latido += max(0, hasta - max(desde, ultimo + guardia.TICK_PARADO_S))
    salud = dict(operador=operador, ultimo_tick=ultimo, ultima_pasada=pasada,
                 parcial=parcial or primero is None or primero > desde or bool(sin_latido),
                 sin_latido_s=sin_latido if ultimo is not None else None)
    return salud, sorted(cerrados + abiertos, key=lambda c: c.origen)
