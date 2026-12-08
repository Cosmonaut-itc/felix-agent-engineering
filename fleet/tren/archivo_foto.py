"""Fotos compactas y versiones de las filas que salieron de cada carril."""

import json

from dominio import clave, datos


VENTANA_FOTO_S = 24 * 60 * 60
MARCA_ARCHIVO = "foto_compacta"


def recibo_entrada(entrada):
    entrega = entrada["entrega"]
    return clave("entrega", entrega["repo"], entrega["pr"], entrega["head"])


def separar_foto(estado, anterior, antigua, efectos_pendientes):
    """Separa las filas terminales que ya eran iguales antes del corte."""
    if anterior is None or antigua is None:
        return estado, {}

    referencias = {dato for efecto in efectos_pendientes for dato in efecto.datos}
    trenes = estado["trenes"]
    terminales = {t["id"] for t in trenes if t["fase"]["_tipo"] == "Terminal"}
    if (estado.get("pausa") or {}).get("motivo") == "escritor-externo":
        rearmado = next((t["id"] for t in reversed(trenes)
                         if t["fase"].get("resultado") == "REARMAR"), None)
        referencias.add(rearmado)

    def separar(campo, llave, es_retirada):
        previos = {llave(fila): fila for fila in anterior[campo]}
        antiguos = {llave(fila): fila for fila in antigua[campo]}
        vigentes = []
        for pos, fila in enumerate(estado[campo]):
            ident = llave(fila)
            if es_retirada(fila) and fila == previos.get(ident) == antiguos.get(ident):
                retirados[campo, ident] = (pos, json.dumps(fila, sort_keys=True))
            else:
                vigentes.append(fila)
        return vigentes

    retirados = {}
    retirables = terminales - referencias
    vigentes = separar("trenes", lambda t: t["id"], lambda t: t["id"] in retirables)
    protegidos = referencias | {r for t in vigentes for r in t["recibos"]}

    def entrada_retirada(entrada):
        return recibo_entrada(entrada) not in protegidos and (
            entrada["admision"]["_tipo"] == "Rechazado" or entrada.get("terminal")
            or entrada.get("tren") in terminales)

    entradas = separar("entradas", recibo_entrada, entrada_retirada)
    return dict(estado, trenes=vigentes, entradas=entradas), retirados


def ultima_foto(db, repo, tipo, *, corte=None, inclusivo=False):
    consulta = "SELECT seq, repo, tipo, payload FROM events WHERE repo=? AND tipo=?"
    args = (repo, tipo)
    if corte is not None:
        consulta += " AND instante<=?" if inclusivo else " AND instante<?"
        args += (corte,)
    fila = db.execute(consulta + " ORDER BY seq DESC LIMIT 1", args).fetchone()
    # Anotar un corte de cadena reutiliza Ledger sin configurar row_factory.
    return dict(zip(("seq", "repo", "tipo", "payload"), fila)) if fila is not None else None


def leer_archivo(db, fila, plan):
    if not plan.get(MARCA_ARCHIVO):
        return {}
    return {(campo, ident): (pos, payload) for campo, ident, pos, payload in db.execute(
        "SELECT campo, id, pos, payload FROM archivo_fotos "
        "WHERE repo=? AND tipo=? AND desde<=? AND (hasta IS NULL OR hasta>?)",
        (fila["repo"], fila["tipo"], fila["seq"], fila["seq"]))}


def estado_completo(estado, archivo):
    if not archivo:
        return estado
    completo = dict(estado)
    for campo in ("trenes", "entradas"):
        por_posicion = {pos: json.loads(payload) for (nombre, _), (pos, payload) in archivo.items()
                        if nombre == campo}
        vigentes = iter(estado[campo])
        completo[campo] = [por_posicion[i] if i in por_posicion else next(vigentes)
                           for i in range(len(estado[campo]) + len(por_posicion))]
    return completo


def leer_estado(db, fila):
    plan = json.loads(fila["payload"])
    return estado_completo(plan["estado"], leer_archivo(db, fila, plan))


def evento_completo(db, fila):
    evento = dict(fila)
    if fila["tipo"] in ("operativo", "sombra", "sombra-doble-camino"):
        plan = json.loads(fila["payload"])
        if plan.pop(MARCA_ARCHIVO, False):
            plan["estado"] = leer_estado(db, fila)
            evento["payload"] = json.dumps(plan, sort_keys=True)
    return evento


def guardar_foto(db, evento, estado, tipo, ahora, plan, efectos_pendientes=()):
    """Guarda la foto y el cambio de archivo en la transacción del llamador."""
    previo = ultima_foto(db, estado.repo, tipo)
    antigua = ultima_foto(db, estado.repo, tipo, corte=ahora - VENTANA_FOTO_S)
    plan_previo = json.loads(previo["payload"]) if previo is not None else {}
    archivo_previo = leer_archivo(db, previo, plan_previo)
    anterior = (estado_completo(plan_previo["estado"], archivo_previo)
                if previo is not None and antigua is not None else None)
    referencia = leer_estado(db, antigua) if antigua is not None else None
    compacto, retirados = separar_foto(datos(estado), anterior, referencia, efectos_pendientes)
    foto = dict(plan, estado=compacto)
    if retirados:
        foto[MARCA_ARCHIVO] = True
    evento(estado.repo, tipo, ahora, foto)
    if retirados == archivo_previo:
        return
    if not archivo_previo:
        db.execute("CREATE TABLE IF NOT EXISTS archivo_fotos ("
                   "repo TEXT NOT NULL, tipo TEXT NOT NULL, campo TEXT NOT NULL, id TEXT NOT NULL, "
                   "desde INTEGER NOT NULL, hasta INTEGER, pos INTEGER NOT NULL, payload TEXT NOT NULL, "
                   "PRIMARY KEY (repo, tipo, campo, id, desde)) WITHOUT ROWID")
        db.execute("CREATE UNIQUE INDEX IF NOT EXISTS archivo_fotos_vigente "
                   "ON archivo_fotos(repo, tipo, campo, id) WHERE hasta IS NULL")
    seq = ultima_foto(db, estado.repo, tipo)["seq"]
    lote = (estado.repo, tipo)
    db.executemany("UPDATE archivo_fotos SET hasta=? "
                   "WHERE repo=? AND tipo=? AND campo=? AND id=? AND hasta IS NULL",
                   ((seq, *lote, *llave) for llave, valor in archivo_previo.items()
                    if retirados.get(llave) != valor))
    db.executemany("INSERT INTO archivo_fotos VALUES (?, ?, ?, ?, ?, NULL, ?, ?)",
                   ((*lote, *llave, seq, *valor) for llave, valor in retirados.items()
                    if archivo_previo.get(llave) != valor))
