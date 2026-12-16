"""Proyección de hechos por recibo y generación. Sólo escribe el dueño del carril."""
from dataclasses import replace
import json

from dominio import (Certificado, Efecto, EsperandoCI, Motivo, Promoviendo, Rechazado, Terminal,
                     admision_entrada, avanzar_ci_promocion, certificado_de, clave, efecto_promover,
                     lectura_ci, liberar_particiones, recibo_ci)


def instalar(db):
    db.execute("CREATE TABLE obligaciones (repo TEXT, tipo TEXT, identidad TEXT, "
               "payload TEXT NOT NULL, PRIMARY KEY(repo,tipo,identidad)) WITHOUT ROWID")
    # Una conexión anterior pudo haber leído user_version antes del cambio.
    # Impedir que confirme un efecto o un paso incluso sin volver a abrir.
    for tabla, accion in (("outbox", "UPDATE"), ("outbox", "INSERT"), ("trains", "INSERT"),
                          ("requests", "INSERT")):
        db.execute(f"CREATE TRIGGER compatible_{tabla}_{accion} BEFORE {accion} ON {tabla} "
                   "BEGIN SELECT escritor_tren(); END")
    db.execute("INSERT INTO obligaciones SELECT repo,'importar',id,'{}' FROM trains "
               "WHERE json_extract(payload,'$.fase._tipo')='Promoviendo'")


def pendientes(db, repo):
    return {(tipo, identidad): json.loads(payload) for tipo, identidad, payload in db.execute(
        "SELECT tipo,identidad,payload FROM obligaciones WHERE repo=?", (repo,))}


def guardar(ledger, repo, tipo, identidad, valor, ahora):
    ledger.db.execute("INSERT INTO obligaciones VALUES (?,?,?,?) ON CONFLICT(repo,tipo,identidad) "
                      "DO UPDATE SET payload=excluded.payload",
                      (repo, tipo, identidad, json.dumps(valor, sort_keys=True)))
    ledger.evento(repo, "obligacion", ahora, dict(tipo=tipo, identidad=identidad, **valor))


def retirar(ledger, repo, tipo, identidad):
    ledger.db.execute("DELETE FROM obligaciones WHERE repo=? AND tipo=? AND identidad=?",
                      (repo, tipo, identidad))


def consumir(ledger, estado, ahora):
    """Dentro del COMMIT de la foto y del ACK. Un éxito sólo explica sus miembros."""
    hechos = pendientes(ledger.db, estado.repo)
    if not hechos:
        return
    entradas = {e.entrega.recibo: e for e in estado.entradas}
    trenes = {t.id: t for t in estado.trenes}
    for (tipo, identidad), valor in hechos.items():
        if tipo == "rechazo":
            e = entradas.get(identidad)
            t = trenes.get(valor["promocion"])
            resuelto = (e and isinstance(e.admision, Rechazado) or
                        t and t.fase == Terminal("ATERRIZADO") and identidad in t.recibos)
        else:
            t = trenes.get(identidad)
            resuelto = t and isinstance(t.fase, Terminal)
            if t and not resuelto:
                if tipo == "envio":
                    resuelto = (isinstance(t.fase, Promoviendo) and
                                (t.fase.reintento_pendiente or t.fase.intentos != valor["intento"]))
                elif tipo == "rojo":
                    resuelto = isinstance(t.fase, EsperandoCI) and recibo_ci(t) != valor["solicitud"]
                elif tipo == "reloj":
                    cert = certificado_de(t.fase)
                    resuelto = cert and [cert.ci_pendiente_desde, cert.ci_ilegible_desde] == valor["plazos"]
        if resuelto:
            retirar(ledger, estado.repo, tipo, identidad)
            ledger.evento(estado.repo, "obligacion-resuelta", ahora, dict(tipo=tipo, identidad=identidad))


def exigir_cancelacion(db, registro, error="cancelacion-sin-confirmar"):
    """En la transacción que invalida la preparación, antes de llamar al gancho."""
    if registro.get("cancelacion_requerida") and registro.get("ultimo_error") == error:
        return
    registro.update(cancelacion_requerida=True, ultimo_error=error)
    db.execute("UPDATE pre_aterrizajes SET payload=? WHERE id=? AND pendiente=1",
               (json.dumps(registro, sort_keys=True), registro["solicitud"]["id"]))


def promocion_abierta(tren):
    return tren and isinstance(tren.fase, Promoviendo) and not tren.fase.reintento_pendiente


def identidad(estado, tren):
    por_recibo = {e.entrega.recibo: e for e in estado.entradas}
    c = certificado_de(tren.fase) or tren.fase.candidato
    return dict(solicitud=recibo_ci(tren), B=c.B, C=c.C, arbol=c.arbol,
                miembros=[[r, por_recibo[r].rearme_ci] for r in tren.recibos])


class Hechos:
    def __init__(self, ledger, repo, frontera):
        self.ledger, self.repo, self.frontera = ledger, repo, frontera
        self.filas = pendientes(ledger.db, repo)

    def registrar(self, estado, tren, obs, *, orden=None, final=False, historico=None):
        nuevos = {}
        vistas = {v.recibo: v for v in obs.prs}
        vinculada = promocion_abierta(tren)
        rechazos = dict(historico or ())
        for e in estado.entradas:
            recibo = e.entrega.recibo
            vista = vistas.get(recibo)
            if (vista and vista.pr == e.entrega.pr and not isinstance(e.admision, Rechazado)
                    and not e.terminal):
                decision = admision_entrada(e, vistas, obs)
                if isinstance(decision, Rechazado):
                    rechazos.setdefault(recibo, decision)
            if recibo in rechazos and ("rechazo", recibo) not in self.filas:
                promocion = tren.id if vinculada and e.tren == tren.id and recibo in tren.recibos else None
                nuevos["rechazo", recibo] = dict(motivo=rechazos[recibo].motivo.value,
                    promocion=promocion, origen="diario" if historico is not None else
                    "refresco" if final else "observacion")
        if vinculada:
            cert = tren.fase.certificado
            if obs.base and obs.base not in (cert.B, cert.C) and ("movimiento", tren.id) not in self.filas:
                # Una pausa puede impedir consultar Git ahora. Recordar la
                # punta para detectar también un retorno a B antes de levantar.
                nuevos["movimiento", tren.id] = dict(B=cert.B, C=cert.C, punta=obs.base)
        if tren and isinstance(tren.fase, (EsperandoCI, Certificado, Promoviendo)):
            lectura = lectura_ci(tren, obs)
            if lectura == "rojo" and ("rojo", tren.id) not in self.filas:
                nuevos["rojo", tren.id] = dict(identidad(estado, tren), nombres=list(obs.ci_rojos),
                                                orden=orden.id if orden else None)
            elif (final and vinculada and lectura in ("pendiente", "ilegible", "infraestructura")
                  and obs.ci_recibo == recibo_ci(tren) and obs.tren_id == tren.id):
                actualizado, _, _ = avanzar_ci_promocion(estado, tren, obs)
                c = next(t.fase.certificado for t in actualizado.trenes if t.id == tren.id)
                if c != tren.fase.certificado:
                    nuevos["reloj", tren.id] = dict(solicitud=recibo_ci(tren),
                        plazos=[c.ci_pendiente_desde, c.ci_ilegible_desde])
        nuevos = {k: v for k, v in nuevos.items() if self.filas.get(k) != v}
        importar = tren and ("importar", tren.id) in self.filas
        if importar and vinculada:
            # Una versión anterior no entregaba su flock al transporte. Un
            # resultado viejo en una fila reiniciada carece de autoridad.
            efecto = efecto_promover(tren.id, tren.fase.intentos)
            fila = next((f for f in self.ledger.outbox(self.repo) if f["clave"] == efecto.clave), None)
            if fila and fila["estado"] == "ejecutando":
                nuevos["envio", tren.id] = dict(clave=efecto.clave, intento=tren.fase.intentos,
                    estado="incierto", B=cert.B, C=cert.C, local=False)
        if not nuevos and not importar:
            return
        efecto = efecto_promover(tren.id, tren.fase.intentos) if vinculada else None
        self.frontera("antes-evidencia", efecto)
        with self.ledger.transaccion():
            if vinculada and (("rojo", tren.id) in nuevos or ("reloj", tren.id) in nuevos or
                              any(("rechazo", r) in nuevos for r in tren.recibos)):
                for fila, in self.ledger.db.execute(
                        "SELECT payload FROM pre_aterrizajes WHERE repo=? AND pendiente=1", (self.repo,)):
                    registro = json.loads(fila)
                    if registro["solicitud"]["tren"] == tren.id and not registro.get("cancelacion_requerida"):
                        exigir_cancelacion(self.ledger.db, registro)
            if importar:
                retirar(self.ledger, self.repo, "importar", tren.id)
                self.filas.pop(("importar", tren.id))
            for (tipo, identificador), valor in nuevos.items():
                guardar(self.ledger, self.repo, tipo, identificador, valor, obs.ahora)
        self.filas.update(nuevos)
        self.frontera("evidencia-guardada", efecto)

    def rechazos(self, promocion=None):
        return {k: Rechazado(Motivo(v["motivo"])) for (tipo, k), v in self.filas.items()
                if tipo == "rechazo" and v["promocion"] == promocion}

    def resolver_al_cerrar(self, estado, efectos):
        """Un cierre temprano (llegada, juicio, rojo) puede omitir la readmisión."""
        cerrados = {t.id: t for t in estado.trenes if isinstance(t.fase, Terminal)}
        resolver = self.rechazos()
        for (tipo, recibo), valor in self.filas.items():
            if tipo != "rechazo":
                continue
            t = cerrados.get(valor["promocion"])
            if t and t.fase != Terminal("ATERRIZADO") and recibo in t.recibos:
                resolver[recibo] = Rechazado(Motivo(valor["motivo"]))
        if not resolver:
            return estado, efectos
        rechazadas, entradas = [], []
        for e in estado.entradas:
            r = e.entrega.recibo
            if r in resolver and not isinstance(e.admision, Rechazado):
                e = replace(e, admision=resolver[r], ci_ref_nueva=False)
                rechazadas.append(e)
                efectos += (Efecto(clave("caduca", r), "avisar-caducidad", (r,)),)
            entradas.append(e)
        return liberar_particiones(replace(estado, entradas=tuple(entradas)), rechazadas), efectos

    def aplicar(self, estado, tren, obs):
        obs = replace(obs, rechazos=tuple(self.rechazos().items()))
        if not tren:
            return obs
        rojo = self.filas.get(("rojo", tren.id))
        if rojo:
            if any(rojo[k] != v for k, v in identidad(estado, tren).items()):
                raise ValueError("obligación de CI incompatible con la generación")
            obs = replace(obs, tren_id=tren.id, ci_recibo=rojo["solicitud"],
                          ci_candidato="rojo", ci_rojos=tuple(rojo["nombres"]))
        return obs
