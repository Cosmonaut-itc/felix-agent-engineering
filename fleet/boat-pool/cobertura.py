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
from admission import POLICY, SESSION_MAX, Deficit, Denied, condition, digest, multiplier, same_factor, spent_row
from admission import weighted
from authority import COLA_MAX, FACTOR_MAX, HORIZON, INVALID, Pending, new_book, read
from boat_api import BoatError
from pool import TTL_MAX, Unavailable, atomic_json, lock, stamp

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


def valid_factor(value):
    """Multiplicador entero o float de Boat o del operador, convertible a exacto (admission.multiplier)."""
    try:
        multiplier(value)
    except INVALID:
        return False
    return True


def read_operator(auth):
    path = auth.config_dir / OPERATOR
    try:
        return read(path)
    except FileNotFoundError:
        raise Rejected('falta la declaración del operador en ' + str(path)) from None
    except INVALID:
        raise Rejected('declaración del operador ilegible') from None


def declaration_problems(auth, data, cutoff):
    """Cada campo de operador.json que falta o no cuadra, en orden. Vacía: la declaración sirve."""
    found = []

    def check(ok, reason):
        if not ok:
            found.append(reason)
        return ok
    if not check(isinstance(data, dict) and data.get('version') == 2 and data.get('org') == auth.org,
                 'declaración del operador de otra versión u organización'):
        return found
    until = data.get('vigente_hasta')
    if check(type(until) is int and until >= 0, 'declaración del operador sin vigente_hasta entero'):
        check(until > cutoff, 'declaración del operador vencida en ' + stamp(until))
    check(data.get('completa') is True and data.get('drenado') is True,
          'el operador no declara movimientos completos y productores drenados')
    sources = data.get('fuentes')
    check(isinstance(sources, dict) and sorted(sources) == ['derechos', 'drenaje', 'facturacion', 'garantia'],
          'fuentes del operador incompletas')
    for name in FIELDS + ('externos', 'garantias'):
        check(name in data, 'falta ' + name + ' en la declaración del operador')
    if not check(all(isinstance(data.get(name, {}), dict) for name in ('garantias', 'externos', 'politicas', 'cierres')),
                 'garantias, politicas, externos o cierres no son objetos'):
        return found
    for owner, policy in data.get('politicas', {}).items():
        if not check(owner in data.get('externos', {}) and isinstance(policy, dict),
                     'política de un productor sin cota: ' + str(owner)):
            continue
        try:
            policy['patron'] = re.compile(policy['nombre'])
        except (KeyError, TypeError, re.error):
            policy['patron'] = re.compile('(?!)')
            found.append('política de ' + owner + ' sin criterio de nombre válido')
        tope = policy.get('tope')
        check(type(tope) is int and tope >= 0, 'tope de la política de ' + owner + ' inválido')
        check(valid_factor(policy.get('factor')), 'multiplicador de la política de ' + owner + ' inválido')
        tail = policy.get('cola_s')
        check(type(tail) is int and tail >= 0, 'cola_s de la política de ' + owner + ' inválida')
        check(isinstance(policy.get('tipo', ''), str), 'tipo de la política de ' + owner + ' inválido')
        bound = data['externos'][owner]
        least = bound.get('minimo', 0) if isinstance(bound, dict) else 0
        check(type(least) is int and least >= 0, 'minimo de la cota de ' + owner + ' inválido')
    return found


def operator_data(auth, cutoff):
    data = read_operator(auth)
    problems = declaration_problems(auth, data, cutoff)
    need(not problems, problems[0] if problems else '')
    return data, data['vigente_hasta']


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
              if isinstance(name, str) and isinstance(policy, dict) and 'patron' in policy
              and policy['patron'].fullmatch(name)]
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
    return max([created, book['cutoff']] + closed)


def generation_of(identifier, vm, start):
    return 'boat-' + digest([identifier, vm.get('createdAt'), start])[:24]


def live_row(pool, operator, vm, book, open_sessions, cutoff, valid):
    """La fila de una VM que factura: identidad, plazo y sesión de Boat; garantía del operador o de su política."""
    identifier, name, state = vm.get('id'), vm.get('name'), vm.get('state')
    # Un estado que no se conoce falla cerrado: no se publica.
    need(condition(state) is not None, f'estado de Boat desconocido en {name} ({identifier}): {state}')
    # Una VM en arranque o en parada ya factura: entra como viva, con su garantía o su política.
    declared, owner = guarantee_of(pool, operator, vm)
    repo = declared.get('repo')
    need(isinstance(repo, str), f'repo de {name} ausente')
    kind = vm.get('type', declared.get('tipo'))
    need(declared.get('tipo', kind) == kind, f'tipo de {name} distinto del declarado')
    factor = vm.get('billingMultiplier', declared.get('factor'))
    need(valid_factor(factor) and ('factor' not in declared or (valid_factor(declared['factor'])
                                                               and same_factor(declared['factor'], factor))),
         f'multiplicador de {name} sin acreditar o distinto del declarado')
    need(declared.get('sin_pendientes') is True,
         f'{name} sin garantía de cierre sin aplicaciones pendientes')
    open_ended = (vm.get('archiveAfter') is None and declared.get('sin_plazo') is True
                  and owner is None and name not in pool.vms)
    try:
        # Fechas de Boat con milisegundos, redondeadas en contra del gasto:
        # el inicio hacia abajo y el plazo hacia arriba (budget.boat_second).
        created = budget.boat_second(vm['createdAt'], False)
        # Una VM ajena sin plazo en Boat, declarada así por su ID, se acredita
        # hasta el fin de este corte; el corte siguiente la vuelve a acreditar.
        deadline = valid if open_ended else budget.boat_second(vm['archiveAfter'], True)
    except (KeyError,) + INVALID:
        raise Rejected(f'{name} sin archiveAfter o createdAt de Boat legibles '
                       f'({vm.get("archiveAfter")!r}, {vm.get("createdAt")!r})') from None
    tail = whole(declared.get('cola_s'), f'cola_s de {name} inválida')
    # La sin plazo se proyecta hasta el horizonte de cualquier expansión que este corte conceda.
    end = deadline + (HORIZON if open_ended else 0) + tail
    ours = name in pool.vms
    rotated = None
    if identifier in open_sessions:
        # La misma sesión sigue viva: se conservan generación e inicio; renovar sólo alarga.
        key, session = open_sessions[identifier]
        generation = book['sessions'][key]['generation']
        start, end = session['start'], max(end, session['end'])
        if end - start > SESSION_MAX and not ours:
            # VM ajena encendida más de 31 días: el tramo vivo se cierra donde acaba lo ya
            # acreditado (el corte, o su fin si hubo un hueco) y el tramo nuevo empieza ahí.
            # Ni se cobra dos veces ni queda un segundo sin cobrar.
            start = min(cutoff, session['end'])
            rotated = key, start
            generation = generation_of(identifier, vm, start)
    else:
        start = first_start(book, identifier, declared, created)
        if not book and not ours:
            # Sin libro, lo anterior a la inauguración ya está en el saldo de Boat:
            # una VM ajena encendida hace más de 31 días entra con un tramo de 31 días.
            start = max(start, end - SESSION_MAX)
        generation = generation_of(identifier, vm, start)
    need(start <= cutoff, f'inicio de {name} posterior al corte')
    need(end - start <= SESSION_MAX,
         f'sesión de {name} ({identifier}) de {end - start} s, más que el máximo de {SESSION_MAX} s (31 días): '
         'una VM del pool no se parte en tramos; párala o renueva su sesión')
    row = dict(generacion=generation, nombre=name, repo=repo, creada=vm.get('createdAt'), tipo=kind,
               inicio=start, fin=end, servicio_hasta=deadline, cola_s=tail,
               factor=factor, fuente='incluidos', sin_pendientes=True, prueba=declared.get('prueba'))
    if open_ended:
        row['sin_plazo'] = True
    return identifier, row, owner, rotated


def live_rows(pool, operator, observed, book, cutoff, valid, problems=None):
    """Una fila por VM que factura. Con `problems`, anota cada rechazo y sigue con las demás."""
    rows, sessions, owners, rotated = {}, {}, {}, {}
    open_sessions = {}
    if book:
        for key, session in book['sessions'].items():
            if not book['settled'].get(key, {}).get('closed'):
                open_sessions[session['vm']] = (key, session)
    for vm in observed:
        if condition(vm.get('state')) == 'detenido':
            continue
        try:
            identifier, row, owner, closing = live_row(pool, operator, vm, book, open_sessions, cutoff, valid)
        except Rejected as error:
            if problems is None:
                raise
            problems.append(error.reason)
            continue
        rows[identifier] = row
        if closing:
            rotated[closing[0]] = closing[1]
        key = digest([identifier, row['generacion']])
        sessions[key] = (identifier, row)
        if owner:
            owners[key] = owner
    for owner, policy in operator.get('politicas', {}).items():
        count = sum(1 for item in owners.values() if item == owner)
        reason = f'{count} VM vivas de {owner}, por encima de su tope de {policy.get("tope")}'
        if problems is None:
            need(count <= policy['tope'], reason)
        elif type(policy.get('tope')) is int and count > policy['tope']:
            problems.append(reason)
    return rows, sessions, owners, rotated


def settlements(book, operator, observed, live, cutoff, limits_proof, rotated=None, own=frozenset()):
    """Prefijo hasta el corte de cada sesión viva y cierre de las que salieron o se partieron (`rotated`).

    Una VM del pool (`own`) que paró después de su fin acreditado se cobra hasta su parada: la
    autoridad comprueba esa parada en Boat antes de alargar la sesión.
    """
    rotated = rotated or {}
    stopped = {vm.get('id'): vm for vm in observed if condition(vm.get('state')) == 'detenido'}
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
            need(key not in operator.get('cierres', {}),
                 f'cierre declarado de la sesión viva {key[:12]} de {session["vm"]}: sólo se declara el cierre de '
                 'una sesión que ya no está viva; una VM ajena encendida más de 31 días se parte sola en tramos. '
                 'Quita ese cierre de operador.json')
            if start < cutoff:
                rows.append(dict(id=f'prefijo-{key[:24]}-{cutoff}', session=key, through=cutoff,
                                 seconds=weighted(cutoff - start, factor), closed=False, proof=limits_proof))
            continue
        closure = operator.get('cierres', {}).get(key)
        vm = stopped.get(session['vm'])
        name = book['inventory'].get(key, {}).get('nombre') if book else None
        limit = min(session['end'], cutoff)
        if key in rotated:
            # Tramo de más de 31 días partido en este corte: se cierra donde empieza el siguiente.
            through = rotated[key]
            proof = f'boat-tramo-{session["vm"]}-{through}'
        elif closure is not None:
            need(isinstance(closure, dict), 'cierre declarado inválido')
            through, proof = closure.get('through'), closure.get('prueba')
        elif vm is not None and vm.get('stoppedAt'):
            try:
                # Parada redondeada hacia arriba: nunca se cobra de menos.
                through = budget.boat_second(vm['stoppedAt'], True)
            except INVALID:
                raise Rejected(f'stoppedAt de {session["vm"]} ilegible: {vm.get("stoppedAt")!r}') from None
            if through > cutoff:
                raise Rejected(f'{session["vm"]} paró en el segundo del corte ({vm["stoppedAt"]}); '
                               'la pasada siguiente la cierra', 'la siguiente pasada reintenta sola')
            proof = f'boat-parada-{session["vm"]}-{through}'
            if name in own:
                limit = cutoff
        elif session['vm'] not in listed and policy_of(operator, name):
            # VM de una política que Boat ya no lista: su coste real sale del
            # saldo vivo. El cierre declara sólo lo ya liquidado.
            through = previous['through'] if previous else start
            proof = f'boat-ausente-{session["vm"]}-{cutoff}'
        else:
            raise Rejected(f'sesión {key[:12]} de {session["vm"]} sin cierre: ni parada en Boat ni cierre declarado')
        whole(through, f'cierre de {key[:12]} sin through entero')
        need(start <= through <= limit,
             f'cierre de {key[:12]} fuera de la sesión acreditada')
        rows.append(dict(id=f'cierre-{key[:24]}-{through}', session=key, through=through,
                         seconds=weighted(through - start, factor), closed=True, proof=proof))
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
        factor = row.get('factor')
        need(valid_factor(factor), f'factor de {name} inválido')
        tail = whole(row.get('cola_s'), f'cola_s de {name} inválida')
        need(multiplier(factor) <= FACTOR_MAX, f'factor de {name} por encima de {FACTOR_MAX}')
        need(tail <= COLA_MAX, f'cola_s de {name} por encima de {COLA_MAX} s')
        result[name] = dict(id=identifier, tipo=vm.tipo, factor=factor, cola_s=tail)
    return result


def discounted(owner, policy, bound, sessions, spent):
    """La cota de un productor con política: lo declarado desde `desde` menos lo que el libro ya le vio gastar.

    El saldo vivo ya bajó por ese gasto. Nunca baja del mínimo: el declarado en `minimo` o, si falta, el peor
    caso de `tope` VM a la vez con el plazo más largo visto. Tampoco de lo proyectado en `incluye` ni de lo
    que `tope` VM gastan mientras vale un corte. Sólo un `minimo` declarado sube la cota sobre lo declarado.
    """
    declared = whole(bound.get('incluidos'), f'incluidos de la cota de {owner} inválido')
    tail = policy['cola_s']

    def worst(seconds):
        return policy['tope'] * weighted(seconds, policy['factor'])
    longest = max([TTL_MAX + tail, spent['plazo']] + [row['fin'] - row['inicio'] for row in sessions])
    floor = max(worst(int(budget.FRESHNESS.total_seconds()) + tail), sum(row['segundos'] for row in bound['incluye']))
    least = max(bound.get('minimo', min(declared, worst(longest))), min(declared, floor))
    return dict(declarado=declared, consumido=spent['segundos'], minimo=least,
                incluidos=max(least, declared - spent['segundos']))


def externals(operator, live, owners, cutoff, book, cycle_end):
    result = {}
    for owner, bound in operator['externos'].items():
        need(isinstance(bound, dict), 'cota externa inválida: ' + str(owner))
        bound = copy.deepcopy(bound)
        included = bound.pop('incluye', None)
        need(included is None or isinstance(included, list), 'incluye de ' + owner + ' no es una lista')
        if included is not None or owner in operator.get('politicas', {}):
            included = included or []
            bound['incluye'] = [dict(session=key, desde=cutoff, hasta=row['fin'],
                                     segundos=weighted(row['fin'] - cutoff, row['factor']))
                                for key, (identifier, row) in live.items()
                                if key in included or identifier in included or owners.get(key) == owner]
        policy = operator.get('politicas', {}).get(owner)
        if policy:
            bound.update(discounted(owner, policy, bound, [row for key, (_, row) in live.items()
                                                           if owners.get(key) == owner],
                                    spent_row(book, owner, bound.get('desde'), cycle_end)))
        result[owner] = bound
    return result


def current_book(auth, initial):
    if not auth.file.exists():
        need(initial, 'autoridad sin inaugurar: ejecuta una vez `boat-pool cobertura --inicio`')
        return None
    need(not initial, 'autoridad ya inaugurada: usa `boat-pool cobertura` sin --inicio')
    with lock(auth.root / 'org.lock'):
        return auth.load()


def assemble(pool, book, generation, limits, observed, cutoff, operator, operator_until, problems=None):
    """El candidato del corte. Con `problems`, anota cada rechazo y devuelve None si hubo alguno."""
    auth = pool.authority
    try:
        try:
            cycle_plan(operator, limits)
        except Rejected as error:
            if problems is None:
                raise
            problems.append(error.reason)
        try:
            # Fin de ciclo hacia abajo: el comprobante vence antes, nunca después.
            cycle_end = budget.boat_second(limits['subscriptionCurrentPeriodEnd'], False)
        except (KeyError,) + INVALID:
            raise Rejected('Boat no informa el fin del ciclo') from None
        day = datetime.fromtimestamp(cutoff, timezone.utc).date()
        midnight = int(datetime(day.year, day.month, day.day, tzinfo=timezone.utc).timestamp() + 86400)
        valid = min(cutoff + int(budget.FRESHNESS.total_seconds()), operator_until, cycle_end, midnight)
        need(valid > cutoff, 'el ciclo de Boat vence en el corte')
        rows, live, owners, rotated = live_rows(pool, operator, observed, book, cutoff, valid, problems)
        if problems:
            return None
        data = dict(version=2, org=auth.org, moneda='USD', revision=book['revision'] if book else 0,
                    instalacion=generation, config=auth.config, corte=cutoff, vigente_hasta=valid,
                    completa=True, drenado=True, fuentes=operator['fuentes'], politica=dict(POLICY),
                    limites=limits, externos=externals(operator, live, owners, cutoff, book, cycle_end),
                    sesiones=rows,
                    garantias=guarantees(pool, operator, cutoff),
                    liquidaciones=settlements(book, operator, observed, live, cutoff,
                                              'boat-limites-' + digest(limits), rotated, pool.vms.keys()),
                    **{name: operator[name] for name in FIELDS})
    except Rejected as error:
        if problems is None:
            raise
        problems.append(error.reason)
        return None
    if 'renovacion' in operator:
        data['renovacion'] = operator['renovacion']
    if operator.get('politicas'):
        data['politicas'] = published_policies(operator)
    return data


def build(pool, initial):
    auth = pool.authority
    book = current_book(auth, initial)
    generation = auth.installation()
    limits = pool.boat.limits()
    observed = list(pool.boat.org_inventory(max_pages=10)[0])
    cutoff = int(pool.now())
    need(not book or cutoff > book['cutoff'], 'corte no posterior al asentado; reintenta')
    operator, operator_until = operator_data(auth, cutoff)
    data = assemble(pool, book, generation, limits, observed, cutoff, operator, operator_until)
    return data, book, (limits, observed)


def rehearse(pool, data, book, sample, *, dry=False):
    """La misma validación de `conciliar`, sobre una copia del libro y un candidato aparte.

    En seco (`dry`) el candidato no se escribe: la copia de la autoridad lo lee
    de memoria, y la instalación divergente ya anotada no impide validar el resto.
    """
    auth = pool.authority
    shadow = copy.copy(auth)
    if dry:
        shadow.stored = lambda: data
        shadow.installation = lambda: data['instalacion']
    else:
        shadow.proof = pool.state / 'cobertura-candidato.json'
        atomic_json(shadow.proof, data)
    try:
        shadow.validate(copy.deepcopy(book) if book else new_book(auth.org), (data, *sample), publish=True)
    except Deficit as error:
        return error
    except (Denied,) + INVALID as error:
        raise Rejected('el candidato no pasa la autoridad: ' + (str(error) or type(error).__name__)) from None
    return None


def dry_run(pool):
    """`cobertura --seco`: la pasada completa sin escribir nada ni tomar candados.

    Lee Boat, el libro y operador.json como una pasada normal, arma el candidato
    y lo valida con la misma `Authority.validate` sobre una copia del libro. No
    escribe comprobante, libro, estado ni avisos.

    Imprime en stdout un JSON con dos veredictos separados:
    - `resultado`: `publicaria` si el candidato pasa la autoridad, o
      `bloqueado` con cada motivo en `motivos`.
    - `instalacion`: `conforme`, `pendiente` (falta release.json, active.json
      o el enlace: el paquete aún no está instalado) o `divergente` (instalado
      pero no cuadra), con su motivo en `instalacion_motivo`. No cambia el
      veredicto del candidato.
    rc 0: publicaría y la instalación es conforme o pendiente; 75 si no.
    """
    problems, notes, data, installed = [], [], None, {}
    try:
        data = dry_pass(pool, problems, notes, installed)
    except (Denied, Unavailable, BoatError) + INVALID as error:
        problems.append(f'pasada en seco interrumpida: {type(error).__name__} {error}')
    result = dict(resultado='bloqueado' if problems else 'publicaria', motivos=problems, notas=notes,
                  **installed)
    if data:
        result.update(corte=data['corte'], vigente_hasta=data['vigente_hasta'], sesiones=sorted(
            row['nombre'] for row in data['sesiones'].values()), externos={
                owner: dict(declarado=bound.get('declarado', bound.get('incluidos')),
                            consumido=bound.get('consumido', 0),
                            minimo=bound['minimo'] if 'declarado' in bound else None,
                            publicado=bound.get('incluidos')) for owner, bound in data['externos'].items()})
    print(json.dumps(result, ensure_ascii=False))
    for reason in problems:
        print('boat-pool: seco: ' + reason, file=sys.stderr)
    if installed['instalacion'] != 'conforme':
        print(f'boat-pool: seco: instalación {installed["instalacion"]}: {installed["instalacion_motivo"]}',
              file=sys.stderr)
    return 75 if problems or installed['instalacion'] == 'divergente' else 0


def dry_pass(pool, problems, notes, installed):
    """El candidato validado en seco. La instalación se informa aparte en `installed` y no lo bloquea."""
    auth = pool.authority
    generation = '-'
    try:
        generation = auth.installation()
        installed['instalacion'] = 'conforme'
    except (Denied,) + INVALID as error:
        installed.update(instalacion='pendiente' if isinstance(error, Pending) else 'divergente',
                         instalacion_motivo=str(error) or type(error).__name__)
    return checked_candidate(pool, problems, notes, generation)


def checked_candidate(pool, problems, notes, generation):
    auth = pool.authority
    book = None
    if auth.file.exists():
        # Sin candado: el libro sólo se reemplaza de forma atómica.
        try:
            book = read(auth.file)
        except INVALID:
            problems.append('libro de la autoridad ilegible')
        if auth.intent.exists():
            notes.append('libro con una transacción a medias; la pasada siguiente la recupera')
    else:
        notes.append('autoridad sin inaugurar: se valida como la primera publicación (`cobertura --inicio`)')
    try:
        limits = pool.boat.limits()
        observed = list(pool.boat.org_inventory(max_pages=10)[0])
    except (BoatError, Unavailable) + INVALID as error:
        problems.append(f'fuente no disponible: {type(error).__name__} {error}')
        return None
    cutoff = int(pool.now())
    if book and not cutoff > book.get('cutoff', 0):
        problems.append('corte no posterior al asentado')
    try:
        operator = read_operator(auth)
    except Rejected as error:
        problems.append(error.reason)
        return None
    problems.extend(declaration_problems(auth, operator, cutoff))
    if not (isinstance(operator, dict) and isinstance(operator.get('garantias'), dict)
            and isinstance(operator.get('externos'), dict) and isinstance(operator.get('politicas', {}), dict)):
        return None
    until = operator.get('vigente_hasta')
    if type(until) is not int or until <= cutoff:
        until = cutoff + int(budget.FRESHNESS.total_seconds())
    known = len(problems)
    data = assemble(pool, book, generation, limits, observed, cutoff, operator, until, problems)
    if data is None or len(problems) > known:
        return None
    if problems:
        # La declaración ya falla: el candidato sólo sirve para listar el resto.
        return data
    try:
        deficit = rehearse(pool, data, book, (limits, observed), dry=True)
    except Rejected as error:
        problems.append(error.reason)
        return data
    if deficit is not None:
        problems.append('déficit: ' + str(deficit))
    return data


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
