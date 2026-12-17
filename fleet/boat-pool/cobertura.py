"""Genera, valida, publica y concilia el comprobante de cobertura (contrato privado v2).

Cada cifra sale de una lectura de Boat, del estado local de la autoridad o de
la declaración privada del operador. El candidato pasa por la misma
`Authority.validate` que usa `conciliar` antes de reemplazar el comprobante.
Si algo falta, vence o no cuadra, no se publica y el comprobante anterior vence.
"""
import copy
import json
import re
import sys
from datetime import datetime, timezone

import budget
from admission import POLICY, Deficit, Denied, digest
from authority import COLA_MAX, FACTOR_MAX, INVALID, new_book, read
from boat_api import BoatError
from pool import STOPPED, Unavailable, atomic_json, epoch, lock, stamp

OPERATOR = 'operador.json'
STATUS = 'cobertura-estado.json'
ATTEMPTS = 3
# Una pasada a menos de esto de la medianoche UTC espera y corta otra vez en 00:00.
ANCHOR = 240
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
    need(isinstance(data, dict) and data.get('version') == 2 and data.get('org') == auth.org,
         'declaración del operador de otra versión u organización')
    until = whole(data.get('vigente_hasta'), 'declaración del operador sin vigente_hasta entero')
    need(until > cutoff, 'declaración del operador vencida en ' + stamp(until))
    need(data.get('completa') is True and data.get('drenado') is True,
         'el operador no declara movimientos completos y productores drenados')
    sources = data.get('fuentes')
    need(isinstance(sources, dict) and sorted(sources) == ['derechos', 'drenaje', 'facturacion', 'garantia'],
         'fuentes del operador incompletas')
    for name in FIELDS + ('externos', 'garantias'):
        need(name in data, 'falta ' + name + ' en la declaración del operador')
    need(isinstance(data['garantias'], dict) and isinstance(data['externos'], dict)
         and isinstance(data.get('politicas', {}), dict) and isinstance(data.get('cierres', {}), dict),
         'garantias, politicas, externos o cierres no son objetos')
    for owner, policy in data.get('politicas', {}).items():
        need(owner in data['externos'] and isinstance(policy, dict), 'política de un productor sin cota: ' + str(owner))
        try:
            policy['patron'] = re.compile(policy['nombre'])
        except (KeyError, TypeError, re.error):
            raise Rejected('política de ' + owner + ' sin criterio de nombre válido') from None
        whole(policy.get('tope'), 'tope de la política de ' + owner + ' inválido')
        need(type(policy.get('factor')) is int and policy['factor'] > 0,
             'multiplicador de la política de ' + owner + ' inválido')
        whole(policy.get('cola_s'), 'cola_s de la política de ' + owner + ' inválida')
        need(isinstance(policy.get('tipo', ''), str), 'tipo de la política de ' + owner + ' inválido')
    return data, until


def cycle_plan(operator, limits):
    """El plan pagado declarado cubre el ciclo que informa Boat. Si no, el motivo dice qué editar."""
    end, begin = limits.get('subscriptionCurrentPeriodEnd'), limits.get('subscriptionCurrentPeriodStart')
    try:
        budget.instant(end)
    except INVALID:
        return  # Sin fin de ciclo legible: lo rechaza la lectura de límites, con su motivo.

    def covers(row):
        try:
            return (row['tipo'] == 'plan' and row['estado'] == 'pagado'
                    and budget.instant(row['hasta']) == budget.instant(end)
                    and (begin is None or budget.instant(row['desde']) == budget.instant(begin)))
        except INVALID:
            return False
    need(any(covers(row) for row in operator['movimientos'] if isinstance(row, dict)),
         f'la declaración no trae el plan pagado del ciclo que informa Boat (fin {end}); si Boat cambió de '
         'ciclo, añade a movimientos de operador.json el plan del ciclo nuevo (tipo plan, estado pagado, '
         'desde y hasta) y la pasada siguiente publica')


def published_policies(operator):
    """Lo que la autoridad necesita para contar entre cortes una VM nueva de un productor."""
    return {owner: dict({key: policy[key] for key in ('nombre', 'tope', 'factor', 'cola_s')},
                        **({'tipo': policy['tipo']} if 'tipo' in policy else {}))
            for owner, policy in operator.get('politicas', {}).items()}


def policy_of(operator, name):
    """El productor cuya política reclama una VM por su nombre. Ambigüedad: ninguno."""
    owners = [owner for owner, policy in sorted(operator.get('politicas', {}).items())
              if isinstance(name, str) and policy['patron'].fullmatch(name)]
    need(len(owners) <= 1, f'{name} casa con más de una política: {", ".join(owners)}')
    return owners[0] if owners else None


def guarantee_of(pool, operator, vm):
    """Garantía de una VM viva: la del pool por nombre, la ajena por ID o la de su política."""
    identifier, name = vm.get('id'), vm.get('name')
    own = pool.vms.get(name)
    if own is not None:
        try:
            registered = own.registration(int(pool.now()))[0]
        except (Unavailable, OSError, KeyError, TypeError, ValueError, OverflowError):
            registered = None
        need(registered == identifier, f'{name} ({identifier}) no es la VM registrada en el pool')
        declared = operator['garantias'].get(name)
        need(isinstance(declared, dict), f'VM del pool sin garantía declarada: {name}')
        need(declared.get('repo', own.repo) == own.repo, f'repo de {name} distinto del pool')
        return dict(declared, repo=own.repo, tipo=own.tipo), None
    declared = operator['garantias'].get(identifier)
    if declared is not None:
        need(isinstance(declared, dict), f'garantía de {name} inválida')
        return declared, None
    owner = policy_of(operator, name)
    need(owner is not None, f'VM viva sin garantía declarada: {name} ({identifier}), ni política que la reclame')
    return operator['politicas'][owner], owner


def first_start(book, vm, declared, created):
    """Inicio conservador de una sesión que el libro aún no conoce.

    Todo corte asentado incluye cada VM viva. Si el libro no tiene sesión
    abierta de esta VM, en el último corte no estaba viva: arrancó después.
    Una sesión anterior cerrada también acota por su parada (stoppedAt).
    """
    if not book:
        start = declared.get('inicio', created)
        need(type(start) is int and start >= created, 'inicio declarado anterior a createdAt')
        return start
    closed = [row['through'] for key, row in book['settled'].items()
              if row['closed'] and book['sessions'][key]['vm'] == vm]
    closed.append(book['pruned']['cerradas'].get(vm, 0))
    return max([int(created), book['cutoff']] + closed)


def live_rows(pool, operator, observed, book, cutoff):
    """Una fila por VM viva. Identidad, plazo y sesión de Boat; garantía del operador o de su política."""
    rows, sessions, owners = {}, {}, {}
    open_sessions = {}
    if book:
        for key, session in book['sessions'].items():
            if not book['settled'].get(key, {}).get('closed'):
                open_sessions[session['vm']] = (key, session)
    for vm in observed:
        identifier, name, state = vm.get('id'), vm.get('name'), vm.get('state')
        if state in STOPPED:
            continue
        # Una VM en arranque o en parada ya factura: entra como viva, con su garantía o su política.
        declared, owner = guarantee_of(pool, operator, vm)
        repo = declared.get('repo')
        need(isinstance(repo, str), f'repo de {name} ausente')
        kind = vm.get('type', declared.get('tipo'))
        need(declared.get('tipo', kind) == kind, f'tipo de {name} distinto del declarado')
        factor = vm.get('billingMultiplier', declared.get('factor'))
        need(type(factor) is int and declared.get('factor', factor) == factor,
             f'multiplicador de {name} sin acreditar o distinto del declarado')
        need(declared.get('sin_pendientes') is True,
             f'{name} sin garantía de cierre sin aplicaciones pendientes')
        try:
            deadline = epoch(vm['archiveAfter'])
            created = epoch(vm['createdAt'])
        except (KeyError, TypeError, ValueError, OverflowError):
            raise Rejected(f'{name} sin archiveAfter o createdAt de Boat') from None
        need(deadline == int(deadline), f'archiveAfter de {name} no es un segundo entero')
        tail = whole(declared.get('cola_s'), f'cola_s de {name} inválida')
        end = int(deadline) + tail
        if identifier in open_sessions:
            # La misma sesión sigue viva: se conservan generación e inicio; renovar sólo alarga.
            key, session = open_sessions[identifier]
            generation = book['sessions'][key]['generation']
            start, end = session['start'], max(end, session['end'])
        else:
            start = first_start(book, identifier, declared, int(created))
            generation = 'boat-' + digest([identifier, vm.get('createdAt'), start])[:24]
        need(start <= cutoff, f'inicio de {name} posterior al corte')
        row = dict(generacion=generation, nombre=name, repo=repo, creada=vm.get('createdAt'), tipo=kind,
                   inicio=start, fin=end, servicio_hasta=int(deadline), cola_s=tail,
                   factor=factor, fuente='incluidos', sin_pendientes=True, prueba=declared.get('prueba'))
        rows[identifier] = row
        key = digest([identifier, generation])
        sessions[key] = (identifier, row)
        if owner:
            owners[key] = owner
    for owner, policy in operator.get('politicas', {}).items():
        count = sum(1 for item in owners.values() if item == owner)
        need(count <= policy['tope'], f'{count} VM vivas de {owner}, por encima de su tope de {policy["tope"]}')
    return rows, sessions, owners


def settlements(book, operator, observed, live, cutoff, limits_proof):
    """Prefijo hasta el corte de cada sesión viva y cierre de las que salieron."""
    stopped = {vm.get('id'): vm for vm in observed if vm.get('state') in STOPPED}
    listed = {vm.get('id') for vm in observed}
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
        vm = stopped.get(session['vm'])
        name = book['inventory'].get(key, {}).get('nombre') if book else None
        if closure is not None:
            need(isinstance(closure, dict), 'cierre declarado inválido')
            through, proof = closure.get('through'), closure.get('prueba')
        elif vm is not None and vm.get('stoppedAt'):
            through = epoch(vm['stoppedAt'])
            need(through == int(through), 'stoppedAt no es un segundo entero')
            through = int(through)
            proof = f'boat-parada-{session["vm"]}-{through}'
        elif session['vm'] not in listed and policy_of(operator, name):
            # VM de una política que Boat ya no lista: su coste real sale del
            # saldo vivo. El cierre declara sólo lo ya liquidado.
            through = previous['through'] if previous else start
            proof = f'boat-ausente-{session["vm"]}-{cutoff}'
        else:
            raise Rejected(f'sesión {key[:12]} de {session["vm"]} sin cierre: ni parada en Boat ni cierre declarado')
        whole(through, f'cierre de {key[:12]} sin through entero')
        need(start <= through <= min(session['end'], cutoff),
             f'cierre de {key[:12]} fuera de la sesión acreditada')
        rows.append(dict(id=f'cierre-{key[:24]}-{through}', session=key, through=through,
                         seconds=(through - start) * factor, closed=True, proof=proof))
    return rows


def guarantees(pool, operator, cutoff):
    """Garantía de expansión de cada VM del pool declarada: multiplicador y cola, una sola vez."""
    result = {}
    for name, row in sorted(operator['garantias'].items()):
        vm = pool.vms.get(name)
        if vm is None:
            continue
        need(isinstance(row, dict), f'garantía de {name} inválida')
        try:
            identifier, _, _ = vm.registration(cutoff)
        except (Unavailable, OSError, KeyError, TypeError, ValueError, OverflowError):
            raise Rejected(f'{name} sin registro en el pool') from None
        factor = whole(row.get('factor'), f'factor de {name} inválido')
        tail = whole(row.get('cola_s'), f'cola_s de {name} inválida')
        need(0 < factor <= FACTOR_MAX, f'factor de {name} fuera de 1..{FACTOR_MAX}')
        need(tail <= COLA_MAX, f'cola_s de {name} por encima de {COLA_MAX} s')
        result[name] = dict(id=identifier, tipo=vm.tipo, factor=factor, cola_s=tail)
    return result


def externals(operator, live, owners, cutoff):
    result = {}
    for owner, bound in operator['externos'].items():
        need(isinstance(bound, dict), 'cota externa inválida: ' + str(owner))
        bound = copy.deepcopy(bound)
        included = bound.pop('incluye', None)
        need(included is None or isinstance(included, list), 'incluye de ' + owner + ' no es una lista')
        if included is not None or owner in operator.get('politicas', {}):
            included = included or []
            bound['incluye'] = [dict(session=key, desde=cutoff, hasta=row['fin'],
                                     segundos=(row['fin'] - cutoff) * row['factor'])
                                for key, (identifier, row) in live.items()
                                if key in included or identifier in included or owners.get(key) == owner]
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
    cycle_plan(operator, limits)
    try:
        cycle_end = epoch(limits['subscriptionCurrentPeriodEnd'])
    except (KeyError, TypeError, ValueError, OverflowError):
        raise Rejected('Boat no informa el fin del ciclo') from None
    day = datetime.fromtimestamp(cutoff, timezone.utc).date()
    midnight = int(datetime(day.year, day.month, day.day, tzinfo=timezone.utc).timestamp() + 86400)
    valid = min(cutoff + int(budget.FRESHNESS.total_seconds()), operator_until, int(cycle_end), midnight)
    need(valid > cutoff, 'el ciclo de Boat vence en el corte')
    rows, live, owners = live_rows(pool, operator, observed, book, cutoff)
    data = dict(version=2, org=auth.org, moneda='USD', revision=book['revision'] if book else 0,
                instalacion=generation, config=auth.config, corte=cutoff, vigente_hasta=valid,
                completa=True, drenado=True, fuentes=operator['fuentes'], politica=dict(POLICY),
                limites=limits, externos=externals(operator, live, owners, cutoff), sesiones=rows,
                garantias=guarantees(pool, operator, cutoff),
                liquidaciones=settlements(book, operator, observed, live, cutoff,
                                          'boat-limites-' + digest(limits)),
                **{name: operator[name] for name in FIELDS})
    if 'renovacion' in operator:
        data['renovacion'] = operator['renovacion']
    if operator.get('politicas'):
        data['politicas'] = published_policies(operator)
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
        raise Rejected('el candidato no pasa la autoridad: ' + (str(error) or type(error).__name__)) from None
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


def locked_attempt(pool, initial):
    with lock(pool.state / 'cobertura.lock', wait=False) as held:
        if not held:
            return None, None
        return attempt(pool, initial)


def run(pool, initial):
    code, status = locked_attempt(pool, initial)
    if code is None:
        print('boat-pool: puerta: otro generador o conciliación en curso. Reintentar al terminar', file=sys.stderr)
        return 75
    boundary = status.get('vigente_hasta')
    if code == 0 and boundary and boundary % 86400 == 0 and boundary - pool.now() <= ANCHOR:
        # Pasada anclada al cambio de día UTC: sin el candado mientras espera,
        # para que `pedir` pueda renovar por su cuenta; al llegar, otro corte.
        pool.sleep(boundary - pool.now() + 1)
        code, again = locked_attempt(pool, False)
        if code is None:
            code = 0
        else:
            status = again
    print(json.dumps(status, ensure_ascii=False))
    if code:
        print(f'boat-pool: puerta: {status["motivo"]}. {status["reintento"]}', file=sys.stderr)
    return code
