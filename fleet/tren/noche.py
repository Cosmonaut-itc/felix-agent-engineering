"""Consulta histórica en modo de medición. Sólo el lector conserva el cursor."""
import base64
from collections import Counter
from datetime import date, datetime, time, timedelta
import hashlib
import json
import re
import sqlite3
from zoneinfo import ZoneInfo

from dominio import clave
from guardia import json_estricto
from inscripcion import inscritos
from ledger import EventosHistoria, lectura_medicion
from noche_historia import enriquecer, instante, pr_valido, proyectar


def intervalo(args):
    if args.noche is None:
        return args.desde, args.hasta
    if args.desde is not None or args.hasta is not None or not re.fullmatch(r"\d{4}-\d\d-\d\d", args.noche):
        raise ValueError
    dia = date.fromisoformat(args.noche)
    zona = ZoneInfo("America/Mexico_City")
    return (datetime.combine(dia, time(23), zona).timestamp(),
            datetime.combine(dia + timedelta(days=1), time(7), zona).timestamp())


def token(datos):
    bruto = json.dumps(datos, separators=(",", ":"), sort_keys=True).encode()
    texto = base64.urlsafe_b64encode(hashlib.sha256(bruto).digest()[:16] + bruto).decode()
    # argparse interpreta un guion inicial como opción. '+' representa los mismos seis bits.
    return "+" + texto[1:] if texto.startswith("-") else texto


def recuperar(texto):
    if len(texto) > 120000:
        raise ValueError
    if texto.startswith("-"):  # Cursor anterior pasado con --opcion=valor.
        texto = "+" + texto[1:]
    bruto = base64.b64decode(texto, altchars=b"-_", validate=True)
    datos = json_estricto(bruto[16:].decode())
    if not isinstance(datos, list) or token(datos) != texto:
        raise ValueError
    version, desde, fin, visto, filtros, pr, anclas, firmas = datos
    if (version != "n1" or not instante(visto) or not instante(desde) or desde >= visto
            or not isinstance(anclas, dict)
            or not isinstance(firmas, dict) or not isinstance(filtros, list)
            or any(not isinstance(r, str) for r in filtros)
            or any(not re.fullmatch("[0-9a-f]{24}", h) for h in firmas)
            or any(not re.fullmatch("(?:[0-9a-f]{24}){1,2}", h) for h in firmas.values())):
        raise ValueError
    return desde, fin, visto, filtros, pr, anclas, firmas


def prefijo(historia, anterior, anclas):
    """Valida la lectura anterior al pasar por su techo, incluso tras compactar."""
    repo = historia.repo
    tope, huella = anterior.get(repo, (0, None))
    if type(tope) is not int or not 0 <= tope <= historia.techo:
        raise ValueError
    digest = hashlib.sha256()
    verificado = not anterior or tope == 0 and huella == digest.hexdigest()
    ultimo = 0
    for fila in historia:
        ultimo = fila["seq"]
        digest.update(json.dumps([ultimo, fila["instante"], fila["tipo"]]).encode())
        bruto = fila["payload"]
        digest.update(hashlib.sha256(bruto.encode() if isinstance(bruto, str) else bruto).digest())
        if ultimo == tope:
            verificado = digest.hexdigest() == huella
        yield fila
    if not verificado or ultimo != historia.techo:
        raise ValueError
    anclas[repo] = [ultimo, digest.hexdigest()]


def union(tramos):
    fin = -float("inf")
    total = 0
    for inicio, cierre in sorted(tramos):
        total += max(0, cierre - max(inicio, fin))
        fin = max(cierre, fin)
    return total


def consultar(args, ahora):
    try:
        return 0, informe(args, ahora)
    except (ValueError, TypeError, KeyError, IndexError, AttributeError, OverflowError, RecursionError):
        return 2, {"error": "consulta, evidencia o cursor inválido. Repite la lectura inicial"}
    except (OSError, sqlite3.Error):
        return 2, {"error": "registro o ledger no disponible"}


def firma(c):
    return clave({k: v for k, v in c.items()
                  if k not in ("observado", "edad_s", "seguimiento_s", "retencion_s")})[:24]


def cambio(caso, previa, actual, techo, visto):
    if not previa:
        return "alta"
    # El prefijo puede incluir hechos aún fuera del corte de una ventana móvil.
    # A la inversa, un aviso tardío puede tener la misma hora que el anterior.
    nuevo = False
    for h in caso.cronologia:
        if h["seq"] > techo or h["instante"] >= visto:
            if h["hecho"] == "resuelto":
                return "resolucion"
            nuevo = True
    # Los primeros cursores n1 sólo guardaban la firma de la vista publicada.
    if nuevo or previa not in (actual, actual[-24:]):
        return "actualizacion"
    return None


def informe(args, ahora):
    evidencia = args.evidencia is not None
    if evidencia != (args.lectura is not None) or evidencia and (
            args.cambios_desde is not None or not re.fullmatch("[0-9a-f]{24}", args.evidencia)):
        raise ValueError
    cursor = args.lectura if evidencia else args.cambios_desde
    anterior, previas = {}, {}
    if cursor is None:
        desde, fin = intervalo(args)
        filtros, pr = args.repo or [], args.pr
    else:
        if any(arg is not None for arg in (args.noche, args.desde, args.hasta, args.repo, args.pr)):
            raise ValueError
        desde, fin, visto, filtros, pr, anterior, previas = recuperar(cursor)
        if visto > ahora:
            raise ValueError
        if evidencia:
            ahora = visto
    if not instante(desde) or fin is not None and not instante(fin):
        raise ValueError
    hasta = min(fin, ahora) if fin is not None else ahora
    if desde >= hasta or pr is not None and (len(filtros) != 1 or not pr_valido(pr)):
        raise ValueError

    registro = dict(inscritos())
    nombres = filtros or sorted(registro)
    if not nombres or len(set(nombres)) != len(nombres) or not set(nombres) <= registro.keys():
        raise ValueError
    if any(len(r) > 200 or registro[r] not in ("activo", "sombra", "ambiguo") for r in nombres):
        raise ValueError
    repos = {r: dict(modo=registro[r]) for r in nombres}
    activos = [r for r in nombres if registro[r] == "activo"]
    if cursor is not None and set(activos) != anterior.keys():
        raise ValueError
    with lectura_medicion() as db:
        historias = [EventosHistoria(db, r, None, carriles=("operativo",)) for r in activos]
    anclas, firmas, casos, intervalos = {}, {}, [], []
    causas = Counter()
    expediente = None
    for historia in historias:
        repo = historia.repo
        if evidencia:
            techo = anterior[repo][0]
            if techo > historia.techo:
                raise ValueError
            historia.techo = techo
        salud, apariciones = proyectar(prefijo(historia, anterior, anclas), repo, desde, hasta)
        tramos = []
        for caso in apariciones:
            if pr is not None and pr not in caso.prs:
                continue
            c = caso.publicar(desde, hasta)
            if caso.firma:
                fin_pausa = caso.liberado if caso.liberado is not None else hasta
                if fin_pausa > desde:
                    tramos.append((max(desde, caso.inicio), fin_pausa))
            causas[caso.causa] += 1
            if evidencia and caso.id == args.evidencia:
                expediente = dict(id=caso.id, repo=repo, causa=caso.causa, prs=caso.prs,
                                  cronologia=caso.cronologia)
            # Compara siempre el ledger. Si falta la copia de guardia, conserva
            # sólo la huella de la última vista compatible del mismo historial.
            previa = previas.get(caso.id, "")
            actual = firma(c)
            if caso.episodio:
                fallos = enriquecer(caso)
                c = caso.publicar(desde, hasta)
                vista = firma(c)
                if fallos is not None:
                    vista = clave(vista, fallos)[:24]
                if vista != actual:
                    actual += vista
            elif previa[:24] == actual:
                actual = previa
            firmas[caso.id] = actual
            if cursor is None:
                casos.append(c)
            elif not evidencia:
                novedad = cambio(caso, previa, actual, anterior[repo][0], visto)
                if novedad:
                    casos.append(dict(c, cambio=novedad))
        intervalos.extend(tramos)
        repos[repo].update(salud, carril_s=union(tramos))
    if evidencia:
        if expediente is None or args.evidencia not in previas:
            raise ValueError
        return expediente
    nuevo = token(["n1", desde, fin, ahora, filtros, pr, anclas, firmas])
    if len(nuevo) > 120000:
        raise ValueError("demasiados casos")
    return dict(version=1, desde=desde, hasta=hasta, solicitado=fin, lectura=ahora, repos=repos,
                carril_s=sum(r.get("carril_s", 0) for r in repos.values()),
                reloj_s=union(intervalos), causas=causas, casos=casos, cursor=nuevo)
