"""Genera, valida, publica y concilia el comprobante de cobertura (contrato privado v2).

Cada cifra sale de una lectura de Boat, del estado local de la autoridad o de
la declaración privada del operador. El candidato pasa por la misma
`Authority.validate` que usa `conciliar` antes de reemplazar el comprobante.
Si algo falta, vence o no cuadra, no se publica y el comprobante anterior vence.
"""
import copy
import json
import sys
from datetime import datetime, timezone

import budget
from admission import POLICY, Deficit, Denied, digest
from authority import INVALID, new_book, read
from boat_api import BoatError
from pool import READY, STOPPED, Unavailable, atomic_json, epoch, lock, stamp

OPERATOR = 'operador.json'
STATUS = 'cobertura-estado.json'
ATTEMPTS = 3
FIELDS = ('saldo_inicial', 'movimientos', 'futuros', 'autorizado')


class Rejected(Exception):
    def __init__(self, reason, retry='corrige la fuente indicada; la siguiente pasada reintenta sola'):
        super().__init__(reason)
        self.reason = reason
        self.retry = retry


def need(ok, reason):
    if not ok:
        raise Rejected(reason)


def whole(value, reason):
    need(type(value) is int and value >= 0, reason)
    return value


def operator_data(auth, cutoff):
    path = auth.config_dir / OPERATOR
    try:
        data = read(path)
    except FileNotFoundError:
        raise Rejected('falta la declaración del operador en ' + str(path)) from None
    except INVALID:
        raise Rejected('declaración del operador ilegible') from None
    need(isinstance(data, dict) and data.get('version') == 1 and data.get('org') == auth.org,
         'declaración del operador de otra versión u organización')
    until = whole(data.get('vigente_hasta'), 'declaración del operador sin vigente_hasta entero')
    need(until > cutoff, 'declaración del operador vencida en ' + stamp(until))
    need(data.get('completa') is True and data.get('drenado') is True,
         'el operador no declara movimientos completos y productores drenados')
    sources = data.get('fuentes')
    need(isinstance(sources, dict) and sorted(sources) == ['derechos', 'drenaje', 'facturacion', 'garantia'],
         'fuentes del operador incompletas')
    for name in FIELDS + ('externos', 'sesiones'):
        need(name in data, 'falta ' + name + ' en la declaración del operador')
    need(isinstance(data['sesiones'], dict) and isinstance(data['externos'], dict)
         and isinstance(data.get('cierres', {}), dict), 'sesiones, externos o cierres no son objetos')
    return data, until


def live_rows(pool, operator, observed):
    """Una fila por VM viva. Identidad y plazo de Boat; garantía del operador."""
    rows, sessions = {}, {}
    names = {vm.name: vm for vm in pool.vms.values()}
    for vm in observed:
        identifier, name, state = vm.get('id'), vm.get('name'), vm.get('state')
        if state in STOPPED:
            continue
        need(state in READY, f'{name} ({identifier}) en estado {state}; reintenta cuando sea estable')
        declared = operator['sesiones'].get(identifier)
        need(isinstance(declared, dict), f'VM viva sin garantía declarada: {name} ({identifier})')
        own = names.get(name)
        repo = own.repo if own else declared.get('repo')
        need(isinstance(repo, str) and declared.get('repo', repo) == repo,
             f'repo de {name} ausente o distinto del pool')
        kind = vm.get('type', own.tipo if own else declared.get('tipo'))
        factor = vm.get('billingMultiplier', declared.get('factor'))
        need(type(factor) is int and declared.get('factor', factor) == factor,
             f'multiplicador de {name} sin acreditar o distinto del declarado')
        need(declared.get('sin_pendientes') is True,
             f'{name} sin garantía de cierre sin aplicaciones pendientes')
        try:
            deadline = epoch(vm['archiveAfter'])
        except (KeyError, TypeError, ValueError, OverflowError):
            raise Rejected(f'{name} sin archiveAfter de Boat') from None
        need(deadline == int(deadline), f'archiveAfter de {name} no es un segundo entero')
        tail = whole(declared.get('cola_s'), f'cola_s de {name} inválida')
        row = dict(generacion=declared.get('generacion'), nombre=name, repo=repo,
                   creada=vm.get('createdAt'), tipo=kind, inicio=declared.get('inicio'),
                   fin=int(deadline) + tail, servicio_hasta=int(deadline), cola_s=tail,
                   factor=factor, fuente='incluidos', sin_pendientes=True, prueba=declared.get('prueba'))
        whole(row['inicio'], f'inicio de {name} inválido')
        rows[identifier] = row
        sessions[digest([identifier, row['generacion']])] = (identifier, row)
    return rows, sessions


def settlements(book, operator, observed, live, cutoff, limits_proof):
    """Prefijo hasta el corte de cada sesión viva y cierre de las que salieron."""
    stopped = {vm.get('id'): vm for vm in observed if vm.get('state') in STOPPED}
    settled = book['settled'] if book else {}
    known = dict(book['sessions']) if book else {}
    rows = []
    for key, (identifier, row) in live.items():
        known.setdefault(key, dict(vm=identifier, start=row['inicio'], factor=row['factor'], end=row['fin']))
    for key, session in sorted(known.items()):
        previous = settled.get(key)
        if previous and previous['closed']:
            rows.append(previous)
            continue
        start, factor = session['start'], session['factor']
        if key in live:
            if start < cutoff:
                rows.append(dict(id=f'prefijo-{key[:24]}-{cutoff}', session=key, through=cutoff,
                                 seconds=(cutoff - start) * factor, closed=False, proof=limits_proof))
            continue
        closure = operator.get('cierres', {}).get(key)
        if closure is not None:
            need(isinstance(closure, dict), 'cierre declarado inválido')
            through, proof = closure.get('through'), closure.get('prueba')
        else:
            vm = stopped.get(session['vm'])
            need(vm is not None and vm.get('stoppedAt'),
                 f'sesión {key[:12]} de {session["vm"]} sin cierre: ni parada en Boat ni cierre declarado')
            through = epoch(vm['stoppedAt'])
            need(through == int(through), 'stoppedAt no es un segundo entero')
            through = int(through)
            proof = f'boat-parada-{session["vm"]}-{through}'
        whole(through, f'cierre de {key[:12]} sin through entero')
        need(start <= through <= min(session['end'], cutoff),
             f'cierre de {key[:12]} fuera de la sesión acreditada')
        rows.append(dict(id=f'cierre-{key[:24]}-{through}', session=key, through=through,
                         seconds=(through - start) * factor, closed=True, proof=proof))
    return rows


def guarantees(pool, operator, cutoff):
    """Garantía de expansión por VM del pool: multiplicador y cola, declarados una vez."""
    declared = operator.get('garantias', {})
    need(isinstance(declared, dict), 'garantias no es un objeto')
    result = {}
    for name, row in sorted(declared.items()):
        vm = pool.vms.get(name)
        need(vm is not None and isinstance(row, dict), f'garantía de {name} fuera del pool')
        try:
            identifier, _, _ = vm.registration(cutoff)
        except (Unavailable, OSError, KeyError, TypeError, ValueError, OverflowError):
            raise Rejected(f'{name} sin registro en el pool') from None
        result[name] = dict(id=identifier, tipo=vm.tipo, factor=whole(row.get('factor'), f'factor de {name} inválido'),
                            cola_s=whole(row.get('cola_s'), f'cola_s de {name} inválida'))
    return result


def externals(operator, live, cutoff):
    result = {}
    for owner, bound in operator['externos'].items():
        need(isinstance(bound, dict), 'cota externa inválida: ' + str(owner))
        bound = copy.deepcopy(bound)
        included = bound.pop('incluye', None)
        if included is not None:
            need(isinstance(included, list), 'incluye de ' + owner + ' no es una lista')
            rows = []
            for key, (identifier, row) in live.items():
                if key in included or identifier in included:
                    rows.append(dict(session=key, desde=cutoff, hasta=row['fin'],
                                     segundos=(row['fin'] - cutoff) * row['factor']))
            bound['incluye'] = rows
        result[owner] = bound
    return result


def current_book(auth, initial):
    if not auth.file.exists():
        need(initial, 'autoridad sin inaugurar: ejecuta una vez `boat-pool cobertura --inicio`')
        return None
    need(not initial, 'autoridad ya inaugurada: usa `boat-pool cobertura` sin --inicio')
    with lock(auth.root / 'org.lock'):
        return auth.load()


def build(pool, initial):
    auth = pool.authority
    book = current_book(auth, initial)
    generation = auth.installation()
    limits = pool.boat.limits()
    observed = list(pool.boat.org_inventory(max_pages=10)[0])
    cutoff = int(pool.now())
    need(not book or cutoff > book['cutoff'], 'corte no posterior al asentado; reintenta')
    operator, operator_until = operator_data(auth, cutoff)
    try:
        cycle_end = epoch(limits['subscriptionCurrentPeriodEnd'])
    except (KeyError, TypeError, ValueError, OverflowError):
        raise Rejected('Boat no informa el fin del ciclo') from None
    day = datetime.fromtimestamp(cutoff, timezone.utc).date()
    midnight = int(datetime(day.year, day.month, day.day, tzinfo=timezone.utc).timestamp() + 86400)
    valid = min(cutoff + int(budget.FRESHNESS.total_seconds()), operator_until, int(cycle_end), midnight)
    need(valid > cutoff, 'el ciclo de Boat vence en el corte')
    rows, live = live_rows(pool, operator, observed)
    for key, (identifier, row) in live.items():
        # Una renovación alarga la sesión asentada; el fin nunca retrocede.
        if book and key in book['sessions']:
            row['fin'] = max(row['fin'], book['sessions'][key]['end'])
    data = dict(version=2, org=auth.org, moneda='USD', revision=book['revision'] if book else 0,
                instalacion=generation, config=auth.config, corte=cutoff, vigente_hasta=valid,
                completa=True, drenado=True, fuentes=operator['fuentes'], politica=dict(POLICY),
                limites=limits, externos=externals(operator, live, cutoff), sesiones=rows,
                garantias=guarantees(pool, operator, cutoff),
                liquidaciones=settlements(book, operator, observed, live, cutoff,
                                          'boat-limites-' + digest(limits)),
                **{name: operator[name] for name in FIELDS})
    if 'renovacion' in operator:
        data['renovacion'] = operator['renovacion']
    return data, book, (limits, observed)


def rehearse(pool, data, book, sample):
    """La misma validación de `conciliar`, sobre una copia del libro y un candidato aparte."""
    auth = pool.authority
    shadow = copy.copy(auth)
    shadow.proof = pool.state / 'cobertura-candidato.json'
    atomic_json(shadow.proof, data)
    try:
        shadow.validate(copy.deepcopy(book) if book else new_book(auth.org), (data, *sample), publish=True)
    except Deficit as error:
        return error
    except (Denied,) + INVALID as error:
        raise Rejected('el candidato no pasa la autoridad: ' + str(error)) from None
    return None


def restore(auth, previous, data):
    # Bajo el candado ninguna conciliación lee el archivo a medias. Sólo se
    # devuelve el anterior si sigue siendo el asentado y nadie lo sustituyó.
    if previous is None:
        return
    with lock(auth.root / 'org.lock'):
        if auth.file.exists() and read(auth.file).get('proof') == digest(previous) \
                and digest(read(auth.proof)) == digest(data):
            atomic_json(auth.proof, previous)


def publish(pool, data, initial):
    auth = pool.authority
    try:
        previous = read(auth.proof)
    except FileNotFoundError:
        previous = None
    except INVALID:
        previous = None
    atomic_json(auth.proof, data)
    try:
        return auth.publish(initial)
    except Deficit:
        raise
    except (Denied,) + INVALID:
        restore(auth, previous, data)
        raise


def record(pool, result, reason, retry, data=None, attempts=0):
    path = pool.state / STATUS
    try:
        before = read(path)
    except (FileNotFoundError,) + INVALID:
        before = {}
    status = dict(en=stamp(pool.now()), resultado=result, motivo=reason, reintento=retry, intentos=attempts,
                  corte=data and data['corte'], vigente_hasta=data and data['vigente_hasta'],
                  revision=data and data['revision'])
    message = None if result == 'publicado' else f'Cobertura de Boat sin renovar: {reason}. {retry}'
    if message and before.get('aviso') != message:
        pool.deliver_notice(message)
    status['aviso'] = message
    atomic_json(path, status)
    return status


def attempt(pool, initial):
    for number in range(1, ATTEMPTS + 1):
        try:
            data, book, sample = build(pool, initial)
            deficit = rehearse(pool, data, book, sample)
        except Rejected as error:
            return 75, record(pool, 'rechazado', error.reason, error.retry, attempts=number)
        except (Denied, Unavailable, BoatError) + INVALID as error:
            return 75, record(pool, 'rechazado', f'fuente no disponible: {type(error).__name__} {error}',
                              'la siguiente pasada reintenta sola', attempts=number)
        try:
            result = publish(pool, data, initial)
        except Deficit as error:
            return 75, record(pool, 'deficit', str(error),
                              'cierra sesiones o amplía cotas; la siguiente pasada reintenta', data, number)
        except (Denied,) + INVALID as error:
            if number < ATTEMPTS:
                continue
            return 75, record(pool, 'rechazado', 'la conciliación rechazó el corte: ' + str(error),
                              'la siguiente pasada reintenta sola', data, number)
        if deficit is not None:
            return 75, record(pool, 'deficit', str(deficit), 'revisa la proyección', data, number)
        status = record(pool, 'publicado', None, None, data, number)
        return 0, dict(status, proyeccion=result)


def run(pool, initial):
    with lock(pool.state / 'cobertura.lock', wait=False) as held:
        if not held:
            print('boat-pool: puerta: otro generador o conciliación en curso. Reintentar al terminar',
                  file=sys.stderr)
            return 75
        code, status = attempt(pool, initial)
        print(json.dumps(status, ensure_ascii=False))
        if code:
            print(f'boat-pool: puerta: {status["motivo"]}. {status["reintento"]}', file=sys.stderr)
        return code
