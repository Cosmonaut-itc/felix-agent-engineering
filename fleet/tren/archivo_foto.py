"""Fotos compactas y versiones de las filas que salieron de cada carril."""

import json

from almacenamiento_eventos import formato
from dominio import LIMITE_RELEGACIONES_SIN_ATRIBUCION, RESULTADOS_CUSTODIA, clave, datos


VENTANA_FOTO_S = 24 * 60 * 60
MARCA_ARCHIVO = "foto_compacta"
VERSION_FOTOS_COMPACTAS = 4
TIPOS_FOTO = ("operativo", "sombra", "sombra-doble-camino")
CAMPOS_FOTO = ("trenes", "entradas")


def recibo_entrada(entrada):
    entrega = entrada["entrega"]
    return clave("entrega", entrega["repo"], entrega["pr"], entrega["head"])


def separar_foto(estado, anterior, antigua, efectos_pendientes, referencias=()):
    """Separa las filas terminales que ya eran iguales antes del corte."""
    if anterior is None or antigua is None:
        return estado, {}

    referencias = set(referencias)
    referencias.update(dato for efecto in efectos_pendientes for dato in efecto.datos)
    referencias.add(estado.get("tren_pausa"))
    trenes = estado["trenes"]
    terminales = {t["id"] for t in trenes if t["fase"]["_tipo"] == "Terminal"}
    retenidas = {pr for pr, n in estado.get("relegaciones_sin_atribucion", ())
                 if n >= LIMITE_RELEGACIONES_SIN_ATRIBUCION}
    if retenidas:
        por_recibo = {recibo_entrada(e): e["entrega"]["pr"] for e in estado["entradas"]}
        for tren in reversed(trenes):
            if tren["fase"].get("resultado") == "RELEGADO":
                prs = {por_recibo.get(r) for r in tren["recibos"]}
                if prs & retenidas:
                    referencias.add(tren["id"])
                    retenidas -= prs
                    if not retenidas:
                        break
    if not estado.get("tren_pausa") and (estado.get("pausa") or {}).get("motivo") == "escritor-externo":
        rearmado = next((t["id"] for t in reversed(trenes)
                         if t["fase"].get("resultado") == "REARMAR"), None)
        referencias.add(estado["pausa"].get("tren_externo") or rearmado)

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
    referencias.update(t["id"] for t in trenes if t["fase"].get("resultado") in RESULTADOS_CUSTODIA)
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
    posiciones = {campo: {} for campo in CAMPOS_FOTO}
    for (campo, _), (pos, payload) in archivo.items():
        posiciones[campo][pos] = json.loads(payload)
    return intercalar_filas(estado, posiciones)


def intercalar_filas(estado, posiciones):
    completo = dict(estado)
    for campo, por_posicion in posiciones.items():
        completo[campo] = intercalar(estado[campo], por_posicion)
    return completo


def intercalar(filas, por_posicion):
    vigentes = iter(filas)
    return [por_posicion[i] if i in por_posicion else next(vigentes)
            for i in range(len(filas) + len(por_posicion))]


def leer_estado(db, fila):
    plan = json.loads(fila["payload"])
    return estado_completo(plan["estado"], leer_archivo(db, fila, plan))


def existe_archivo(db):
    return db.execute("SELECT 1 FROM sqlite_master WHERE name='archivo_fotos' "
                      "AND type='table'").fetchone() is not None


def cambios_archivo(db, repo, filas, tipos=TIPOS_FOTO):
    """Captura los cambios de cada carril entre la primera y la última fila."""
    if not filas or not existe_archivo(db):
        return ()
    primera, ultima = filas[0]["seq"], filas[-1]["seq"]
    marcas = ", ".join("?" for _ in tipos)
    # En un límite de intervalo salen las posiciones antiguas antes de entrar las nuevas.
    return db.execute(
        "SELECT tipo, CASE abre WHEN 0 THEN hasta ELSE desde END AS seq, campo, pos, "
        "CASE abre WHEN 1 THEN payload END, abre "
        "FROM archivo_fotos CROSS JOIN (SELECT 0 AS abre UNION ALL SELECT 1) "
        f"WHERE repo=? AND tipo IN ({marcas}) AND desde<=? AND (hasta IS NULL OR hasta>?) "
        "AND (abre=1 OR hasta<=?) ORDER BY seq, abre",
        (repo, *tipos, ultima, primera, ultima)).fetchall()


def limites_archivo(db, repo, tipos, piso, techo):
    marcas = ", ".join("?" for _ in tipos)
    args = (repo, *tipos, piso, techo)
    base = f" FROM archivo_fotos WHERE repo=? AND tipo IN ({marcas})"
    return db.execute(
        "SELECT tipo, hasta AS seq, campo, pos, NULL AS payload, 0 AS abre"
        + base + " AND hasta>? AND hasta<=? UNION ALL "
        "SELECT tipo, desde, campo, pos, payload, 1"
        + base + " AND desde>? AND desde<=? ORDER BY seq, abre", args + args).fetchall()


def objeto_json(campos):
    return "{" + ", ".join(f"{json.dumps(k)}: {v}" for k, v in sorted(campos.items())) + "}"


def serializar_foto(plan, posiciones):
    """El archivo ya guarda cada fila en el JSON canónico del evento."""
    estado = plan["estado"]
    campos = {k: json.dumps(v, sort_keys=True) for k, v in estado.items() if k not in posiciones}
    for campo, archivo in posiciones.items():
        vivas = [json.dumps(fila, sort_keys=True) for fila in estado[campo]]
        campos[campo] = "[" + ", ".join(intercalar(vivas, archivo)) + "]"
    return objeto_json({k: objeto_json(campos) if k == "estado" else json.dumps(v, sort_keys=True)
                        for k, v in plan.items()})


def eventos_completos(tramos):
    """Aplica cada límite una vez y conserva la proyección entre tramos."""
    posiciones = {}
    anteriores = {}

    def aplicar(cambio):
        carril, _, campo, pos, payload, _ = cambio
        if carril not in posiciones:
            posiciones[carril] = {campo: {} for campo in CAMPOS_FOTO}
        if payload is None:
            del posiciones[carril][campo][pos]
        else:
            posiciones[carril][campo][pos] = payload
        anteriores.pop(carril, None)

    for filas, cambios in tramos:
        limites = iter(cambios)
        cambio = next(limites, None)
        for fila in filas:
            evento = dict(fila)
            tipo, seq = evento["tipo"], evento["seq"]
            while cambio is not None and cambio[1] <= seq:
                aplicar(cambio)
                cambio = next(limites, None)

            if tipo in posiciones:
                # Los ticks idénticos comparten el JSON mientras el archivo no cambie.
                bruto = evento["payload"]
                anterior = anteriores.get(tipo)
                if anterior is not None and anterior[0] == bruto:
                    evento["payload"] = anterior[1]
                else:
                    plan = json.loads(bruto)
                    if plan.pop(MARCA_ARCHIVO, False):
                        evento["payload"] = serializar_foto(plan, posiciones[tipo])
                    anteriores[tipo] = (bruto, evento["payload"])
            yield evento
        if cambio is not None:
            aplicar(cambio)
            for cambio in limites:
                aplicar(cambio)


def guardar_foto(db, evento, estado, tipo, ahora, plan, efectos_pendientes=()):
    """Guarda la foto y el cambio de archivo en la transacción del llamador."""
    if formato(db.execute("PRAGMA user_version").fetchone()[0]) != VERSION_FOTOS_COMPACTAS:
        # El formato legado sigue escribiendo fotos enteras hasta que se convierta.
        if existe_archivo(db):
            raise ValueError("convierte el ledger con fotos compactas antes de guardar fotos")
        evento(estado.repo, tipo, ahora, dict(plan, estado=datos(estado)))
        return
    previo = ultima_foto(db, estado.repo, tipo)
    antigua = ultima_foto(db, estado.repo, tipo, corte=ahora - VENTANA_FOTO_S)
    plan_previo = json.loads(previo["payload"]) if previo is not None else {}
    archivo_previo = leer_archivo(db, previo, plan_previo)
    anterior = (estado_completo(plan_previo["estado"], archivo_previo)
                if previo is not None and antigua is not None else None)
    referencia = leer_estado(db, antigua) if antigua is not None else None
    referencias = set()
    if tipo == "operativo" and anterior is not None:
        referencias.update(json.loads(f[0]).get("tren") for f in db.execute(
            "SELECT payload FROM decisions WHERE repo=? AND estado='pendiente'", (estado.repo,)))
        if db.execute("SELECT 1 FROM sqlite_master WHERE name='pre_aterrizajes'").fetchone():
            referencias.update(json.loads(f[0])["solicitud"]["tren"] for f in db.execute(
                "SELECT payload FROM pre_aterrizajes WHERE repo=? AND pendiente=1", (estado.repo,)))
    compacto, retirados = separar_foto(datos(estado), anterior, referencia, efectos_pendientes, referencias)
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
        db.execute("CREATE INDEX IF NOT EXISTS archivo_fotos_desde "
                   "ON archivo_fotos(repo, tipo, desde)")
        db.execute("CREATE INDEX IF NOT EXISTS archivo_fotos_hasta "
                   "ON archivo_fotos(repo, tipo, hasta) WHERE hasta IS NOT NULL")
    seq = ultima_foto(db, estado.repo, tipo)["seq"]
    lote = (estado.repo, tipo)
    db.executemany("UPDATE archivo_fotos SET hasta=? "
                   "WHERE repo=? AND tipo=? AND campo=? AND id=? AND hasta IS NULL",
                   ((seq, *lote, *llave) for llave, valor in archivo_previo.items()
                    if retirados.get(llave) != valor))
    db.executemany("INSERT INTO archivo_fotos VALUES (?, ?, ?, ?, ?, NULL, ?, ?)",
                   ((*lote, *llave, seq, *valor) for llave, valor in retirados.items()
                    if archivo_previo.get(llave) != valor))
