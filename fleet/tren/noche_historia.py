"""Reconstrucción de apariciones a partir de un prefijo lógico del ledger."""
import json
import math

import guardia
from dominio import (Admitido, Estado, Motivo, Pausa, Rechazado, Retenido, Terminal,
                     clave, datos, desde_datos)
from juicios import POLITICA, base_y_commit, politica, tren_pausado
from latencia import RETENIDOS_SESION
from ledger import firma_pausa


def instante(t):
    return type(t) in (float, int) and math.isfinite(t) and abs(t) < 253402300800


def codigo(pausa):
    # De una regla de prefijo sólo se publica la parte fija, nunca la unidad.
    patrones = [d for m, d in POLITICA if m == pausa.motivo and
                (d == pausa.detalle or d.endswith(":") and pausa.detalle.startswith(d))]
    if patrones:
        return (pausa.motivo + ":" + max(patrones, key=len)).rstrip(":")
    return pausa.motivo if any(m == pausa.motivo for m, _ in POLITICA) else "otra-causa"


def acreditar_relegacion(caso, estado, plan, eventos, t):
    miembros = [e for e in estado.entradas if e.entrega.recibo in caso.recibos]
    vivos = [e for e in miembros if not isinstance(e.admision, Rechazado)]
    if (not caso.base or not miembros or any(e.tren for e in miembros)
            or any(e.relegada_en_base != caso.base for e in vivos)):
        return False
    for efecto in plan.get("efectos", ()):
        if efecto["tipo"] != "lote-relegado" or efecto["datos"][0] != caso.tren:
            continue
        d = json.loads(efecto["datos"][1])
        if ((t, d) in eventos and d.get("tren") == caso.tren and d.get("B") == caso.base
                and d.get("motivo") and d["motivo"] == caso.firma[0].detalle
                and sorted(d["prs"]) == sorted(e.entrega.pr for e in vivos)):
            return True
    return False


class Caso:
    def __init__(self, fila, estado, entrada=None):
        self.repo = estado.repo
        self.origen = fila["seq"]
        self.inicio = self.ultimo = fila["instante"]
        self.liberado = self.resuelto = self.retorno = self.avance = None
        self.actuacion = self.aviso = self.decision = self.id_decision = None
        self.proxima = self.detectado = None
        self.intentos = dict(agente=None, juicio=None)
        self.cronologia = []
        self.anotar(fila, "inicio")
        self.incompleto = False
        self.tren = self.base = self.firma = None
        if entrada:
            self.tipo = "retencion"
            recibo = entrada.entrega.recibo
            self.recibos = {recibo: entrada.entrega.pr}
            self.causa = entrada.admision.motivo.value
            self.llave = "retencion:" + self.causa
            self.guardia = f"retencion:{recibo}:{int(self.inicio)}"
            self.id = clave(self.tipo, self.repo, recibo, self.causa, self.origen)[:24]
            self.recurrente = guardia.retenida(entrada, estado)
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

    def actuar(self, fila, d):
        tipo = fila["tipo"]
        if tipo == "juicio-registrado":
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
        elif (d.get("clave") == self.guardia and d.get("causa") == self.llave
              and (self.firma or d.get("origen") == self.origen)):
            if d.get("aviso") in guardia.AVISO_TERMINAL + ("fallido",):
                self.aviso = "incierto" if d["aviso"] == "reservado" else d["aviso"]
                self.anotar(fila, "aviso-" + self.aviso)
            elif tipo == "guardia-actuo" and d.get("resultado") in ("juicio-ejecutado", "juicio-aplicado"):
                self.actuacion = d["resultado"]
                self.anotar(fila, self.actuacion)

    def contrastar(self, fila, estado, plan, eventos, entradas, trenes):
        t = fila["instante"]
        if (estado.pausa and estado.pausa.motivo in ("manual", "etapa-1")
                and self.causa not in ("manual", "etapa-1")):
            return
        if not self.firma:
            e = entradas.get(next(iter(self.recibos)))
            if e is None or e.tren and (e.tren not in trenes or e.entrega.recibo not in trenes[e.tren].recibos):
                self.incompleto = True
                return
            if not e.terminal and e.caducada is None and isinstance(e.admision, Retenido):
                if e.admision.motivo in (Motivo.CUSTODIA, Motivo.INCIERTO):
                    self.incompleto = True
                    return
                if e.admision.motivo.value == self.causa:
                    self.ultimo = t
                    self.recurrente = guardia.retenida(e, estado)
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
            if self.tren and trenes[self.tren].fase == Terminal("RELEGADO"):
                if not acreditar_relegacion(self, estado, plan, eventos, t):
                    self.incompleto = True
                    return
                self.retorno = dict(tren=self.tren, pendientes=list(self.recibos),
                                    regresos={}, terminales={})
            self.liberado = t
            self.proxima = None
            self.anotar(fila, "liberado", True)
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

    def orientar(self):
        if self.resuelto is not None:
            return "resuelto", None, None, None
        if self.incompleto:
            estado = "autorizacion" if self.causa in (Motivo.PILOTO, Motivo.MERGE_READY) else "retenido"
            return estado, "operador", "verificar-evidencia", "foto-completa"
        if self.retorno:
            return "retenido", "operador", "seguir-recibos", "nuevo-tren-o-terminal"
        if self.decision in ("registrada", "aplicada"):
            return "retenido", "operador", "confirmar-decision", "siguiente-tick"
        if self.actuacion and self.decision is None:
            return "retenido", "guardia", "verificar-juicio", "registro-de-decision"
        if self.causa in (Motivo.PILOTO, Motivo.MERGE_READY):
            return "autorizacion", "responsable-del-repo", "autorizar-head", "autorizacion-del-head"
        if self.causa == "etapa-1":
            return "autorizacion", "responsable-del-repo", "revisar-pausa", "reanudacion"
        if self.causa == "manual":
            return "retenido", "responsable-del-repo", "revisar-pausa", "levantar-o-vencer"
        if self.firma:
            if self.automatica:
                return "retenido", "operador", "comprobar-relegacion", "siguiente-tick"
            if politica(self.firma[0]):
                responsable = "guardia" if guardia.permitidas(self.llave) else "sesion"
                return "retenido", responsable, "revisar-juicio", "decision-admisible"
        if self.causa in RETENIDOS_SESION:
            return "retenido", "sesion", "revisar-pr", "nueva-admision"
        if not self.firma and self.recurrente:
            return "retenido", "guardia", "revisar-reincidencia", "juicio-de-retencion"
        return "retenido", "operador", "verificar-estado", "siguiente-tick"

    def publicar(self, desde, hasta):
        estado, responsable, accion, condicion = self.orientar()
        fin = self.resuelto if self.resuelto is not None else hasta
        c = dict(id=self.id, repo=self.repo, tipo=self.tipo, prs=self.prs, causa=self.causa,
                 inicio=self.inicio, edad_s=fin-self.inicio, avance=self.avance, observado=self.ultimo,
                 estado=estado, intentos=self.intentos, aviso=self.aviso, decision=self.decision,
                 responsable=responsable, accion=accion, condicion=condicion, detectado=self.detectado,
                 proxima=self.proxima if accion else None, resuelto=self.resuelto,
                 incompleto=self.incompleto, actuacion=self.actuacion)
        if self.firma:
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


def enriquecer(caso, ep, pasada, seq, t):
    # Una pasada posterior podría haber mutado los contadores sin cambiar la clave.
    if not isinstance(ep, dict) or ep.get("observacion") != dict(seq=seq, instante=t):
        return
    inicio = caso.inicio
    if (ep.get("tipo") != caso.tipo or ep.get("causa") != caso.llave or ep.get("desde") != inicio
            or ep.get("origen") != caso.origen or ep.get("recibos") != caso.recibos
            or ep.get("tren") != caso.tren or not instante(ep.get("detectado"))
            or not instante(ep.get("visto")) or not inicio <= ep["detectado"] <= ep["visto"] <= pasada
            or t > pasada or any(not instante(ep[k]) or not ep["detectado"] <= ep[k] <= pasada
                                 for k in ("avance", "reservado_en", "avisado_en", "liberado_en")
                                 if ep.get(k) is not None)):
        return
    if caso.firma and ep.get("huella") != clave("firma-pausa", caso.repo, datos(caso.firma[0]), caso.tren or ""):
        return
    if not caso.firma and not caso.recurrente:
        return
    if (ep.get("reservado_en") is not None and ep.get("avisado_en") is not None
            and ep["avisado_en"] < ep["reservado_en"]):
        return
    caso.detectado = ep["detectado"]
    for tipo, d in (("agente", ep), ("juicio", ep.get("juicio"))):
        n = d.get("intentos") if isinstance(d, dict) else None
        if type(n) is int and 0 < n <= 100:
            caso.intentos[tipo] = n
    if ep.get("aviso") in guardia.AVISO_TERMINAL + ("fallido", "omitido"):
        caso.aviso = "incierto" if ep["aviso"] == "reservado" else ep["aviso"]
    if instante(ep.get("proxima")) and ep["proxima"] >= ep["detectado"]:
        caso.proxima = ep["proxima"]


def proyectar(filas, repo, desde, hasta):
    pasada, episodios = leer_guardia(repo, hasta)
    primero = ultimo = None
    parcial = False
    sin_latido = 0
    abiertos, cerrados, eventos = [], [], []
    for fila in filas:
        t, tipo = fila["instante"], fila["tipo"]
        if not instante(t):
            parcial = True
            continue
        if t >= hasta:
            continue
        if tipo not in ("operativo", "lote-relegado", "juicio-registrado", "juicio-resuelto",
                        "guardia-actuo", "guardia-escalo"):
            continue
        try:
            plan = json.loads(fila["payload"])
            if not isinstance(plan, dict):
                raise ValueError
            if tipo == "lote-relegado":
                eventos.append((t, plan))
                continue
            if tipo != "operativo":
                for caso in abiertos:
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
            continue
        if ultimo is None:
            primero = t
        else:
            sin_latido += max(0, t - max(desde, ultimo + guardia.TICK_PARADO_S))
        ultimo = t
        vigentes = []
        for caso in abiertos:
            if caso.guardia in episodios:
                enriquecer(caso, episodios[caso.guardia], pasada, fila["seq"], t)
            caso.contrastar(fila, estado, plan, eventos, entradas, trenes)
            parcial |= caso.incompleto
            if caso.resuelto is None:
                vigentes.append(caso)
            elif caso.resuelto >= desde:
                cerrados.append(caso)
        abiertos = vigentes
        eventos.clear()
        previos = len(abiertos)
        if estado.pausa and not any(c.firma == firma_pausa(estado) and not c.retorno for c in abiertos):
            abiertos.append(Caso(fila, estado))
        retenidos = {(next(iter(c.recibos)), c.causa) for c in abiertos if not c.firma}
        for r, e in entradas.items():
            if (isinstance(e.admision, Retenido) and not e.terminal and e.caducada is None
                    and e.admision.motivo not in (Motivo.CUSTODIA, Motivo.INCIERTO)
                    and (r, e.admision.motivo.value) not in retenidos):
                abiertos.append(Caso(fila, estado, e))
        for caso in abiertos[previos:]:
            if caso.guardia in episodios:
                enriquecer(caso, episodios[caso.guardia], pasada, fila["seq"], t)
    operador = "desconocido"
    if ultimo is not None:
        operador = "vencido" if hasta-ultimo > guardia.TICK_PARADO_S else "vigente"
        sin_latido += max(0, hasta - max(desde, ultimo + guardia.TICK_PARADO_S))
    salud = dict(operador=operador, ultimo_tick=ultimo, ultima_pasada=pasada,
                 parcial=parcial or primero is None or primero > desde or bool(sin_latido),
                 sin_latido_s=sin_latido if ultimo is not None else None)
    return salud, sorted(cerrados + abiertos, key=lambda c: c.origen)
