"""Presupuesto de lectura por repositorio. El trabajo sigue en la foto y el outbox."""
from dominio import Rechazado, Terminal, base_vieja


ESPERAS = (120, 240, 480)
PERMANENTES = frozenset((
    "identidad-discordante", "main-ausente", "main-invalido", "api-main-ausente",
    "api-main-invalido", "lectura-remota-invalida", "base-invalida", "base-no-coincide",
    "almacen-ocupado", "almacen-no-disponible", "config-local-no-permitida",
    "atributos-locales-no-permitidos", "repositorio-del-tren-debe-ser-bare"))
CAMPOS = ("origen", "identidad", "causa", "tren", "apertura", "recibos", "nuevos")


def necesidades(registro):
    if not registro:
        return ()
    # La primera sigue visible para lectores anteriores. Antes sólo se conservaba
    # una necesidad subyacente cuando fallaba la API.
    primera = {k: registro[k] for k in CAMPOS if k in registro}
    otras = registro.get("otras", ())
    if registro.get("pendiente"):
        otras = (registro["pendiente"],)
    return (primera, *otras)


def proyectar(registro, pendientes, ahora):
    cuota = registro.get("cuota_hasta", 0)
    if not pendientes:
        if cuota <= ahora:
            return None
        repo = registro.get("repo", registro["identidad"])
        return dict(origen="api", identidad=repo, causa="cuota", repo=repo,
                    desde=registro["desde"], relecturas=0, proxima=cuota,
                    cuotas=registro.get("cuotas", {registro["recurso"]: cuota}),
                    cuota_hasta=cuota, recurso=registro["recurso"], retenida=False,
                    salida="releer main")
    nuevo = {k: v for k, v in registro.items() if k not in (*CAMPOS, "otras", "pendiente")}
    nuevo.update(pendientes[0])
    if len(pendientes) > 1:
        nuevo["otras"] = list(pendientes[1:])
    causas = {n["causa"] for n in pendientes}
    if nuevo["relecturas"] >= len(ESPERAS) or (causas & PERMANENTES and registro.get("retenida")):
        # Releer no arregla un bare sin procedencia: hay que apartarlo antes.
        salida = ("reparar la identidad" if "identidad-discordante" in causas else
                  "apartar el bare sin procedencia y solicitar releer-main"
                  if "almacen-ocupado" in causas else
                  "verificar main y solicitar releer-main")
        nuevo.update(retenida=True, salida=salida, proxima=None)
    else:
        proxima = nuevo["proxima"] if nuevo["proxima"] is not None else ahora
        nuevo.update(proxima=max(proxima, cuota), retenida=False, salida="releer main")
    return nuevo


def reservar(registro, ahora):
    numero = registro["relecturas"] + 1
    proxima = ahora + ESPERAS[numero] if numero < len(ESPERAS) else None
    return proyectar(dict(registro, relecturas=numero, proxima=proxima),
                     necesidades(registro), ahora)


def agregar(registro, ahora, origen, causa, identidad, **contexto):
    necesidad = dict(origen=origen, identidad=identidad, causa=causa, **contexto)
    otras = []
    for n in necesidades(registro):
        if n["causa"] == "cuota":
            continue
        if (origen, identidad) == (n["origen"], n["identidad"]):
            necesidad = {**n, **necesidad}
        else:
            otras.append(n)
    if not registro:
        registro = dict(desde=ahora, relecturas=0, proxima=ahora + ESPERAS[0],
                        retenida=False, salida="releer main")
    if causa in PERMANENTES:
        registro = dict(registro, retenida=True)
    return proyectar(registro, [necesidad, *otras], ahora)


def consumidores(estado):
    terminales = {t.id for t in estado.trenes if isinstance(t.fase, Terminal)}
    return [e.entrega.recibo for e in estado.entradas if e.tren not in terminales
            and not isinstance(e.admision, Rechazado) and not e.terminal]


def liquidar(registro, ahora, *, estado=None, base=None, leidas=(), fallo=None, acreditadas=(),
             cerradas=(), aperturas=None):
    """Una prueba específica o el retiro de su último consumidor extingue cada lectura."""
    if not registro:
        return None
    retirados = {t.id for t in estado.trenes if isinstance(t.fase, Terminal)} if estado else set()
    vivos = None
    pendientes = []
    continua = False
    for n in necesidades(registro):
        origen, identidad = n["origen"], n["identidad"]
        if (origen, identidad) in acreditadas:
            continue
        if origen == "api" and (base or n["causa"] == "cuota" and registro.get("cuota_hasta", 0) <= ahora):
            continue
        relevo = False
        if origen in ("almacen", "base"):
            # La consulta de la referencia precede a las vistas de PR y no
            # puede invalidar la descarga fallida después de esa consulta.
            posterior = fallo and (origen, identidad) == (fallo.origen, fallo.identidad)
            if not posterior and (identidad in leidas or (base and identidad != base)):
                continue
            if estado:
                if vivos is None:
                    vivos = consumidores(estado)
                anteriores = set(n.get("recibos", vivos))
                nuevos = set(n.get("nuevos", ()))
                recibos = [r for r in vivos if r in anteriores or r in nuevos]
                if not recibos:
                    continue
                relevo = not anteriores.intersection(recibos)
                n = dict(n, recibos=recibos)
                n.pop("nuevos", None)
        if origen in ("armado", "operador", "referencia", "promocion"):
            if n.get("tren") in retirados or identidad in cerradas:
                continue
        if origen == "limpieza" and aperturas is not None and identidad in aperturas:
            if aperturas[identidad] != n.get("apertura", 0):
                continue
        pendientes.append(n)
        continua |= not relevo
    if pendientes and not continua:
        # La misma B puede haber fallado para otra entrega en este paso.
        registro = dict(registro, desde=ahora, relecturas=0, proxima=ahora + ESPERAS[0])
    return proyectar(registro, pendientes, ahora)


def vigente(efecto, tren, observacion, recuperar):
    """Apagada la opción, como main: armar con base vieja sí corre."""
    if tren is None or isinstance(tren.fase, Terminal):
        return False
    tipos = ("armar-candidato", "solicitar-ci", "iniciar-suite") if recuperar else (
        "solicitar-ci", "iniciar-suite")
    return efecto.tipo not in tipos or not base_vieja(tren.fase, observacion)
