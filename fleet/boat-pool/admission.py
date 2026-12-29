"""Contabilidad pura. Tiempo Unix UTC entero, segundos ponderados y microdólares."""
from dataclasses import dataclass, replace
from datetime import datetime, timezone
from decimal import Decimal
from fractions import Fraction
from hashlib import sha256
import json
import math
import re

import budget

MICRO = 1_000_000
CAP = int(budget.CAP) * MICRO
SOURCES = ('incluidos', 'factura', 'monedero')
PRODUCERS = {'altas', 'renovaciones', 'ci', 'alineacion', 'legado', 'otros'}
POLICY = dict(unidad='segundos_ponderados', moneda='microUSD', hora_s=3600,
              minimo_s=1, redondeo_s=1, cargos_fijos=0, paquetes=False,
              consumo='fuente-exclusiva', imputacion='mes-UTC', redondeo_usd='techo-micro',
              horas='decimales-a-segundos')
# Hechos contractuales de /limits: topes, ciclo, tarifa, plan, paquetes
# contratados y configuración del monedero. Cambiar uno entre cortes es Denied.
CONTRACT = (
    ('subscriptionCurrentPeriodStart',), ('subscriptionCurrentPeriodEnd',), ('subscriptionQuotaSeconds',),
    ('subscriptionStatus',), ('subscriptionCancelAtPeriodEnd',), ('hasSubscription',), ('billingStatus',),
    ('creditSecondsPerDollar',), ('overagePrices',), ('unlimited',),
    ('sandboxPlanDollars',), ('sandboxPlanKey',), ('activeSandboxPlanKey',), ('accountPlan',), ('plan',),
    ('planName',), ('scheduledPlanKey',), ('planIncluded', 'vmHours'), ('planIncluded', 'periodEnd'),
    ('creditPurchasedSeconds',),
    ('keepGoing', 'enabled'), ('keepGoing', 'mode'), ('keepGoing', 'capDollars'),
    ('maxActiveSandboxes',), ('maxCreationRequestsPerDay',), ('maxCreationRequestsPerMinute',),
    ('startLimits',), ('startLimitsWithWallet',), ('currentLimits',),
    ('starts', 'day', 'limit'), ('starts', 'hour', 'limit'), ('starts', 'minute', 'limit'), ('starts', 'unlimited'),
)
# Saldos prepagados que el pool nunca cuenta como disponibles: sólo pueden bajar.
# Su cargo ya es un movimiento `paquete` del operador.
PREPAID = (('packBalanceSeconds',), ('packBalanceHours',), ('packBalanceDollars',),
           ('creditBalanceSeconds',), ('creditBalanceHours',))
# Estados de Boat, en tres clases. Vivo y en transición facturan; detenido no.
# `error` y `cancelled` se cuentan como en transición: Boat no dice si facturan
# y contarlos sólo reserva de más. Un estado que no está aquí falla cerrado.
LIVE = frozenset({'ready', 'idle', 'running'})
TRANSIT = frozenset({'init', 'provisioning', 'provisioned', 'cloning', 'resuming', 'archiving', 'stopping',
                     'error', 'cancelled'})
OFF = frozenset({'archived', 'stopped'})
# Multiplicador de Boat (`billingMultiplier`): entero o float, como 0.5 o
# 5.555555555555555. Se toma el decimal más corto que lo representa (`repr`)
# y se redondea hacia arriba a millonésimas: nunca queda por debajo del
# racional que Boat cobra (5.555556 ≥ 50/9).
FACTOR_QUANTUM = 10 ** 6
MISSING = object()
# Una sesión dura como mucho esto. El generador parte en tramos más cortos la
# de una VM ajena encendida más tiempo (cobertura.live_row).
SESSION_MAX = 31 * 86400


def require(ok, reason=None):
    """Sin motivo explícito, el rechazo nombra la regla: función, línea, condición y valores."""
    if not ok:
        raise Denied(reason or budget.broken_rule())


class Denied(RuntimeError):
    cause = 'puerta'

    def __init__(self, reason):
        super().__init__(reason + '. Reintentar tras conciliar cobertura y cierre')


class Deficit(Denied):
    """Inventario conciliado que supera el margen de la autorización."""


class Refresh(Denied):
    """El corte sigue íntegro, pero vencido o anterior a un efecto acotado. Pide otro corte, no bloquea."""


class Missing(Refresh):
    """Faltan en Boat sesiones que el corte da por vivas. `rows` dice cuáles, para el evento."""

    def __init__(self, rows):
        self.rows = rows
        ours = sum(row['pool'] is True for row in rows)
        unknown = sum(row['pool'] is None for row in rows)
        names = ', '.join(f'{row["nombre"]} ({row["id"]})' for row in rows)
        super().__init__(f'sesiones sin correspondencia física: faltan {len(rows)}, {ours} del pool y '
                         f'{unknown} de dueño desconocido: {names}')


class Moved(Refresh):
    """Otro corte entró o se está asentando a mitad de la operación. Repetirla con él basta."""


def canonical(data):
    return json.dumps(data, sort_keys=True, separators=(',', ':'), allow_nan=False)


def digest(data):
    return sha256(canonical(data).encode()).hexdigest()


def amount(value):
    return budget.seconds(value)


def quantity(value):
    """Cantidad no negativa de Boat: entero, float finito o texto decimal, como Decimal exacto."""
    if isinstance(value, float):
        budget.require(math.isfinite(value) and value >= 0)
        return Decimal(repr(value))
    budget.require(not isinstance(value, bool))
    return budget.money(value)


def hours(value):
    """Horas de Boat, enteras o con decimales, en segundos exactos y la resolución del dato.

    Boat informa horas redondeadas a centésimas (18 s) y el doble, truncadas a
    la hora. La resolución sale de los decimales del dato, nunca más fina que
    una centésima: un float largo (193200 / 3600) se compara a 36 s.
    """
    number = quantity(value)
    exponent = min(max(number.as_tuple().exponent, -2), 0)
    return number * 3600, 3600 * Decimal(10) ** exponent


def condition(state):
    """Clase de un estado de Boat: 'vivo', 'transicion' o 'detenido'. Desconocido: None."""
    if not isinstance(state, str):
        return None
    for name, states in (('vivo', LIVE), ('transicion', TRANSIT), ('detenido', OFF)):
        if state in states:
            return name
    return None


def billing(state):
    """La VM factura o puede facturar. Un estado desconocido cuenta como que factura."""
    return condition(state) != 'detenido'


def absence(vm, cutoff):
    """Prueba del cierre, en ese corte, de una VM de política que Boat ya no lista."""
    return f'boat-ausente-{vm}-{cutoff}'


def partition(vm, through):
    """Prueba del cierre de un tramo de más de 31 días de una VM que sigue encendida: otro empieza ahí."""
    return f'boat-tramo-{vm}-{through}'


def multiplier(value):
    """El multiplicador exacto de un dato de Boat o de la declaración, como Fraction."""
    if isinstance(value, float):
        budget.require(math.isfinite(value))
        exact = Decimal(repr(value))
    else:
        budget.require(type(value) is int)
        exact = Decimal(value)
    micro = math.ceil(exact * FACTOR_QUANTUM)
    budget.require(0 < micro <= 86400 * FACTOR_QUANTUM)
    return Fraction(micro, FACTOR_QUANTUM)


def weighted(duration, factor):
    """Segundos ponderados de `duration` segundos enteros a `factor`, redondeados hacia arriba."""
    return math.ceil(amount(duration) * multiplier(factor))


def same_factor(left, right):
    return multiplier(left) == multiplier(right)


def same_hours(value, seconds, reason):
    exact, step = hours(value)
    require(abs(exact - amount(seconds)) <= step, reason)


def usd(value):
    micros = budget.money(value) * MICRO
    require(micros == int(micros))
    return amount(int(micros))


def utc(t):
    return datetime.fromtimestamp(amount(t), timezone.utc)


def month(t):
    return utc(t).strftime('%Y-%m')


def next_month(t):
    d = utc(t)
    return int(datetime(d.year + (d.month == 12), d.month % 12 + 1, 1, tzinfo=timezone.utc).timestamp())


@dataclass(frozen=True)
class Session:
    vm: str
    generation: str
    start: int
    end: int
    factor: object  # int o float tal como lo informa Boat; se opera con multiplier().
    source: str = 'incluidos'
    starts: int = 0
    quantum: int = 1
    minimum: int = 1

    def __post_init__(self):
        budget.identifier(self.vm)
        budget.identifier(self.generation)
        start, end = amount(self.start), amount(self.end)
        require(start < end, f'sesión de {self.vm}: fin {end} no posterior al inicio {start}')
        require(end - start <= SESSION_MAX,
                f'sesión de {self.vm}: dura {end - start} s, más que el máximo de {SESSION_MAX} s '
                f'(31 días; inicio {start}, fin {end})')
        require(self.source in SOURCES, f'sesión de {self.vm}: fuente {self.source!r} desconocida')
        require(amount(self.starts) <= 1, f'sesión de {self.vm}: {self.starts} arranques, máximo 1')
        try:
            multiplier(self.factor)
        except budget.INVALID:
            raise Denied(f'sesión de {self.vm}: multiplicador {self.factor!r} inválido') from None
        for name, value in (('quantum', self.quantum), ('minimum', self.minimum)):
            require(0 < amount(value) <= 86400, f'sesión de {self.vm}: {name} {value} fuera de 1..86400 s')

    @property
    def key(self):
        return digest([self.vm, self.generation])

    def extend(self, end, factor):
        # Ante una transición incierta se cobra el mayor tamaño en toda la unión.
        require(amount(end) > self.start)
        larger = factor if multiplier(factor) > multiplier(self.factor) else self.factor
        return replace(self, end=max(self.end, amount(end)), factor=larger)

    def seconds(self, changes=()):
        # En el modelo, los cambios acreditados fijan el precio desde el
        # instante de transición. El redondeo sólo se aplica al final físico.
        # Cada tramo redondea hacia arriba: la suma nunca queda por debajo del exacto.
        duration = max(self.end - self.start, self.minimum)
        end = self.start + ((duration + self.quantum - 1) // self.quantum) * self.quantum
        cursor, factor, total = self.start, self.factor, 0
        for at, size in changes:
            require(cursor < amount(at) < self.end)
            multiplier(size)
            total += weighted(at - cursor, factor)
            cursor, factor = at, size
        return total + weighted(end - cursor, factor)

    def split(self, cycles):
        cursor = self.start
        while cursor < self.end:
            cycle = next((c for c in cycles if c['desde'] <= cursor < c['hasta']), None)
            require(cycle is not None, 'ciclo sin cobertura')
            end = min(self.end, cycle['hasta'], next_month(cursor))
            # La tarifa acreditada imputa el mínimo y redondeo al último tramo. Los
            # tramos son diferencias de lo acumulado: suman el total sin redondear dos veces.
            extra = self.seconds() - weighted(self.end - self.start, self.factor) if end == self.end else 0
            part = weighted(end - self.start, self.factor) - weighted(cursor - self.start, self.factor)
            yield month(cursor), cycle['desde'], part + extra
            cursor = end


@dataclass(frozen=True)
class Settlement:
    id: str
    session: str
    through: int
    seconds: int
    closed: bool
    proof: str

    def check(self, session, cutoff):
        budget.identifier(self.id)
        budget.identifier(self.proof)
        require(type(self.closed) is bool and session.key == self.session)
        require(session.start <= amount(self.through) <= min(session.end, cutoff))
        require(amount(self.seconds) == weighted(self.through - session.start, session.factor))
        require(self.closed or self.through < session.end, 'falta acreditar cierre')


def obligations(previous, rows, cutoff):
    """Un solo cargo por ID. Un pago sustituye indivisiblemente al pendiente."""
    result = previous.copy()
    for item in rows:
        key = budget.identifier(item['id'])
        kind, state = item['tipo'], item['estado']
        require(kind in ('plan', 'paquete', 'otro', 'monedero') and state in ('pagado', 'pendiente'))
        date = int(budget.instant(item['fecha']).timestamp())
        require(state == 'pendiente' or date <= cutoff)
        row = dict(kind=kind, state=state, date=date, micro=usd(item['usd']))
        old = result.get(key)
        if old:
            require((kind, row['micro']) == (old['kind'], old['micro']))
            if old['state'] == state:
                require(old == row)
            elif state == 'pendiente':
                require(date <= old['date'] and any(r['id'] == key and r['estado'] == 'pagado'
                                                    for r in rows))
                continue
            else:
                require(date >= old['date'])
        result[key] = row
    return result


def project(cycles, bills, wallet, floor, authorized, starts, rate, sessions, settled,
            *, reserved_starts=0, external_debits=0):
    """Proyección completa, sin restar dos veces un prefijo ya incorporado."""
    credit = {}
    previous_end = 0
    for c in cycles:
        begin = amount(c['desde'])
        require(previous_end <= begin < amount(c['hasta']))
        previous_end = c['hasta']
        credit[begin] = amount(c['saldo']) - amount(c['piso']) - amount(c['externo'])
    free = {m: CAP - amount(cost) for m, cost in bills.items()}
    cash = amount(wallet) - max(10 * MICRO, amount(floor)) - amount(external_debits)
    debit = amount(authorized) - external_debits
    remaining = amount(starts) - amount(reserved_starts)
    require(amount(rate) > 0)
    allocations = {}
    require(set(settled) <= sessions.keys())
    for key, s in sessions.items():
        require(key == s.key)
        paid = settled.get(key)
        if paid:
            paid.check(s, s.end)
            require(s.source == 'incluidos' and s.quantum == s.minimum == 1)
            if paid.closed:
                continue
            s = replace(s, start=paid.through)
        remaining -= s.starts
        parts = allocations[key] = []
        for m, cycle, seconds in s.split(cycles):
            require(m in free, 'mes sin cobertura')
            charge = (seconds * MICRO + rate - 1) // rate
            if s.source == 'incluidos':
                credit[cycle] -= seconds
                charge = 0
            elif s.source == 'monedero':
                cash -= charge
                debit -= charge
                free[m] -= charge
            else:
                free[m] -= charge
            parts.append(dict(month=m, cycle=cycle, source=s.source, seconds=seconds, micro=charge))
    require(credit and free)
    for balance, reason in ((min(credit.values()), 'crédito insuficiente'),
                            (min(free.values()), 'tope mensual'),
                            (min(cash, debit), 'monedero sin margen autorizado'),
                            (remaining, 'reserva de arranques')):
        if balance < 0:
            raise Deficit(reason)
    return dict(months=free, cycles={str(k): v for k, v in credit.items()},
                wallet=cash, starts=remaining, allocations=allocations)


def check_deadline(vm, row, limit):
    """Entre cortes, sólo el servicio publicado o un alargue pagado."""
    after = boat_deadline(vm)
    if after is None:
        raise Refresh('sin archiveAfter legible en Boat')
    if row is None:
        if after <= limit:
            return after
    else:
        previous = amount(row['servicio_hasta'])
        if after == previous or previous < after <= limit:
            return after
    raise Refresh('plazo fuera de la expansión del libro')


def physical_inventory(data, observed, covered=None, *, now=None, ours=frozenset()):
    """Una fila por VM viva del corte, antes de elegir un destino. Sólo incluidos.

    Al publicar, toda VM que factura está en el corte, en cualquier estado que
    no sea de parada. Entre cortes (con `now`), un hecho físico que el corte no
    explica pide otro corte (Refresh) y nunca bloquea el libro: una VM nueva,
    una ajena que cambió o un arranque con más plazo que su expansión. Una VM
    nueva que reclama una política con plaza se cuenta dentro de su cota (`claim`). La única excepción es una VM del pool
    (`ours`) que no cuadra con el corte, como un alargue sin expansión: sigue
    siendo Denied. `covered` da, por VM, el mayor archiveAfter que explica una
    expansión con reserva abierta.
    """
    covered = covered or {}
    between = now is not None
    sessions = {}
    newcomers = []
    for vm in observed:
        kind = condition(vm['state'])
        if kind is None:
            # Falla cerrado: al publicar no hay corte; entre cortes, otro corte, sin bloquear ni apagar.
            if between:
                raise Refresh('estado de Boat desconocido')
            raise Denied('estado de Boat desconocido')
        if kind == 'detenido':
            continue
        key = vm['id']
        if key not in data['sesiones']:
            if between and key in covered:
                # La autoridad ya comprobó el plazo o retuvo el arranque íntegro sin fecha.
                continue
            require(between, 'falta sesión viva')
            newcomers.append(vm)
            continue
        row = data['sesiones'][key]
        budget.identifier(row['prueba'])
        budget.identifier(row['repo'])
        budget.identifier(row['tipo'])
        budget.identifier(row['nombre'])
        require(row.get('fuente') == 'incluidos', f'fuente física de {key} incompatible: {row.get("fuente")!r}')
        s = Session(key, row['generacion'], row['inicio'], row['fin'], row['factor'], row['fuente'])
        mismatch = physical_mismatch(data, row, vm, s, covered.get(key))
        if mismatch:
            if between and key not in ours:
                raise Refresh(f'VM ajena cambió desde el corte: {key} ({row["nombre"]}), {mismatch}')
            raise Denied(f'inventario físico incompatible: {key} ({row["nombre"]}), {mismatch}')
        require(s.key not in sessions, 'sesión duplicada')
        sessions[s.key] = s
    if newcomers:
        claim(data, newcomers, observed)
    missing = absent(data, {s.vm for s in sessions.values()}, ours)
    # Entre cortes, una VM ajena que ya no está viva sólo reduce gasto: el libro la sigue
    # contando al máximo hasta el corte siguiente. Una del pool, o de dueño dudoso, pide otro corte,
    # y también la ajena de la que no consta que parara dentro de su fin.
    if missing and not (between and all(row['pool'] is False for row in missing)):
        raise Missing(missing)
    stopped = {vm.get('id'): vm.get('stoppedAt') for vm in observed if condition(vm['state']) == 'detenido'}
    for row in missing:
        key = row['id']
        end = amount(data['sesiones'][key]['fin'])
        # De la que Boat ya no lista no se sabe cuándo paró: sólo consta mientras no llegue su fin.
        if not (stopped_within(stopped[key], end) if key in stopped else now <= end):
            raise Refresh(f'VM ajena sin parada dentro de su fin acreditado: {key} ({row["nombre"]}), fin {end}, '
                          + (f'stoppedAt {stopped[key]!r}' if key in stopped else 'Boat no la lista'))
    return sessions


def stopped_within(stop, end):
    try:
        return budget.boat_second(stop, True) <= amount(end)
    except budget.INVALID:
        return False


def absent(data, present, ours):
    """Las sesiones del corte sin VM viva en Boat. `pool`: si es nuestra, o None si la fila no deja saberlo."""
    rows = []
    for key, row in data['sesiones'].items():
        if key in present:
            continue
        try:
            owned = key in ours
            budget.identifier(row['nombre'])
            budget.identifier(row['repo'])
        except budget.INVALID:
            owned = owned or None
        rows.append(dict(id=key, nombre=row.get('nombre'), repo=row.get('repo'), pool=owned))
    return rows


def boat_deadline(vm):
    """archiveAfter de Boat en segundo entero hacia arriba; None si no trae uno legible."""
    try:
        return budget.boat_second(vm['archiveAfter'], True)
    except (KeyError,) + budget.INVALID:
        return None


def physical_mismatch(data, row, vm, s, covered):
    """La primera regla que la VM observada incumple frente a su fila del corte, con sus valores. None: cuadra.

    En arranque o en parada, la misma sesión conserva identidad y plazo.
    Parar y volver a arrancar cambia archiveAfter: no cuadra con el corte.
    """
    deadline = amount(row['servicio_hasta'])
    after = boat_deadline(vm)
    if row.get('sin_plazo') is True:
        # VM ajena sin plazo en Boat: acreditada hasta el fin del corte, mientras siga sin plazo.
        if vm.get('archiveAfter') is not None:
            return f'sin_plazo y Boat informa archiveAfter {vm.get("archiveAfter")}'
        if deadline != data.get('vigente_hasta'):
            return f'sin_plazo con servicio_hasta {deadline} distinto de vigente_hasta {data.get("vigente_hasta")}'
    elif after is None:
        return f'sin archiveAfter legible en Boat ({vm.get("archiveAfter")!r})'
    elif not (after == deadline or deadline < after <= (deadline if covered is None else covered)):
        return f'archiveAfter {after} distinto de servicio_hasta {deadline} sin expansión que lo cubra'
    try:
        created = budget.boat_second(vm['createdAt'], False)
    except (KeyError,) + budget.INVALID:
        return f'createdAt ilegible ({vm.get("createdAt")!r})'
    checks = (
        (row['nombre'] == vm.get('name'), f'nombre {vm.get("name")!r} distinto de {row["nombre"]!r}'),
        (row['creada'] == vm['createdAt'], f'createdAt {vm["createdAt"]} distinto de {row["creada"]}'),
        (created <= s.start, f'inicio {s.start} anterior a createdAt {created}'),
        (s.start <= data['corte'], f'inicio {s.start} posterior al corte {data["corte"]}'),
        (data['corte'] < deadline, f'servicio_hasta {deadline} no posterior al corte {data["corte"]}'),
        (deadline + amount(row['cola_s']) <= s.end,
         f'servicio_hasta {deadline} + cola_s {row["cola_s"]} pasa del fin {s.end}'),
        (row['tipo'] == vm.get('type', row['tipo']), f'tipo {vm.get("type")!r} distinto de {row["tipo"]!r}'),
        (same_factor(vm.get('billingMultiplier', s.factor), s.factor),
         f'multiplicador {vm.get("billingMultiplier")!r} distinto de {s.factor!r}'),
        (row['sin_pendientes'] is True, 'sin garantía sin_pendientes'),
    )
    return next((reason for ok, reason in checks if not ok), None)


def claim(data, newcomers, observed):
    """VM nuevas entre cortes: cada una dentro de la cota de la política que la reclama, o Refresh.

    La cota es la del corte: como mucho `tope` VM vivas del productor y, en
    segundos ponderados, lo ya incluido más el peor caso de cada nueva
    (archiveAfter + cola) dentro de `externos.<productor>.incluidos`, que la
    proyección ya resta del crédito libre.
    """
    policies = data.get('politicas', {})
    live = {vm['id'] for vm in observed if billing(vm['state'])}
    ids = {digest([vm, row['generacion']]): vm for vm, row in data['sesiones'].items()}
    count, seconds = {}, {}
    for owner, bound in data['externos'].items():
        rows = bound.get('incluye', [])
        count[owner] = sum(1 for row in rows if ids.get(row['session']) in live)
        seconds[owner] = sum(amount(row['segundos']) for row in rows)
    cutoff = amount(data['corte'])
    for vm in newcomers:
        name = vm.get('name')
        owners = [owner for owner, policy in sorted(policies.items())
                  if isinstance(name, str) and re.fullmatch(policy['nombre'], name)]
        if len(owners) != 1:
            raise Refresh('VM viva sin sesión en el corte ni política que la reclame')
        owner, = owners
        policy = policies[owner]
        after = boat_deadline(vm)
        if after is None:
            raise Refresh(f'VM nueva sin plazo de Boat: {vm.get("id")} ({name})')
        factor = vm.get('billingMultiplier', policy['factor'])
        try:
            fits = same_factor(factor, policy['factor'])
        except budget.INVALID:
            fits = False
        if not fits or vm.get('type', policy.get('tipo')) != policy.get('tipo', vm.get('type')):
            raise Refresh('VM nueva distinta de su política')
        count[owner] = count.get(owner, 0) + 1
        seconds[owner] = seconds.get(owner, 0) + weighted(max(after, cutoff) + policy['cola_s'] - cutoff, factor)
        bound = data['externos'].get(owner, {}).get('incluidos', 0)
        if count[owner] > policy['tope'] or seconds[owner] > amount(bound):
            raise Refresh('VM nueva por encima de la cota de su política')


def check_policies(data):
    """Política por productor publicada en el corte: criterio de nombre, tope, multiplicador y cola."""
    policies = data.get('politicas', {})
    require(isinstance(policies, dict) and set(policies) <= PRODUCERS, 'política incompatible')
    for policy in policies.values():
        require(isinstance(policy['nombre'], str) and isinstance(policy.get('tipo', ''), str),
                'política incompatible')
        try:
            re.compile(policy['nombre'])
        except re.error:
            raise Denied('política incompatible') from None
        for field in ('tope', 'cola_s'):
            amount(policy[field])
        multiplier(policy['factor'])


def separate_external(data, live, current):
    """El máximo externo es disjunto salvo tramos identificados exactamente."""
    assigned = {}
    for owner, bound in data['externos'].items():
        total = 0
        for row in bound.get('incluye', []):
            key = row['session']
            require(key in live and key not in assigned, 'asignación externa ambigua')
            session = live[key]
            seconds = weighted(session.end - data['corte'], session.factor)
            require(amount(row['desde']) == data['corte'] and amount(row['hasta']) == session.end
                    and amount(row['segundos']) == seconds, 'tramo externo incompatible')
            assigned[key] = dict(owner=owner, seconds=seconds, proof=bound['prueba'])
            total += seconds
        require(total <= bound['incluidos'], 'cota externa insuficiente')
        current['externo'] -= total
    return assigned


def at(data, path):
    for key in path:
        if not isinstance(data, dict) or key not in data:
            return MISSING
        data = data[key]
    return data


def same(old, new):
    return (old is MISSING) == (new is MISSING) and (old is MISSING or canonical(old) == canonical(new))


def drop(old, new, reason, *, bound=None):
    """Un saldo que sólo baja; con `bound` (saldos en dólares), a lo sumo esos microdólares."""
    if old is MISSING and new is MISSING:
        return
    require(old is not MISSING and new is not MISSING, reason)
    fall = quantity(old) - quantity(new)
    require(fall >= 0 and (bound is None or fall * MICRO <= bound), reason)


def check_limits(data, limits, now, reserved):
    """Límites vivos frente a los del corte, campo a campo según su clase.

    Contractuales (CONTRACT): iguales al corte o Denied. Dinero que se mueve por
    consumo: el saldo incluido sólo baja, y a lo sumo lo que las sesiones del
    corte, las cotas externas y las reservas abiertas ya cubren; las horas del
    plan cuadran con ese saldo; el monedero baja a lo sumo los débitos externos
    autorizados; los saldos prepagados (PREPAID) sólo bajan; lo gastado con
    keepGoing sube a lo sumo la factura externa. Todo lo demás es volátil y no
    bloquea: contadores de arranques, ocupación y cualquier campo que Boat añada.
    """
    cut = data['limites']
    for path in CONTRACT:
        require(same(at(cut, path), at(limits, path)), 'límites cambiaron fuera del consumo')
    before, after = amount(cut['subscriptionRemainingSeconds']), amount(limits['subscriptionRemainingSeconds'])
    cutoff = amount(data['corte'])
    seconds = sum(weighted(max(0, min(int(now), amount(row['fin'])) - cutoff), row['factor'])
                  for row in data['sesiones'].values())
    seconds += sum(amount(bound['incluidos']) for bound in data['externos'].values())
    require(after <= before <= after + seconds + amount(reserved),
            'saldo incluido sin explicar por consumo')
    for side, remaining in ((cut, before), (limits, after)):
        same_hours(side['planIncluded']['vmHoursRemaining'], remaining,
                   'horas del plan incompatibles con el saldo incluido')
    external = data['externos'].values()
    drop(at(cut, ('wallet', 'balanceDollars')), at(limits, ('wallet', 'balanceDollars')),
         'saldo del monedero sin explicar por consumo', bound=sum(amount(b['debito']) for b in external))
    for path in PREPAID:
        drop(at(cut, path), at(limits, path), 'saldo prepagado sin explicar por consumo')
    # keepGoing.usedDollars sube con el gasto: se comprueba como un saldo al revés.
    drop(at(limits, ('keepGoing', 'usedDollars')), at(cut, ('keepGoing', 'usedDollars')),
         'gasto de keepGoing sin explicar por consumo', bound=sum(amount(b['factura']) for b in external))


def plan_cycle(data, cycle):
    """Inicio del ciclo: el de Boat si lo informa; si no, el del plan pagado declarado con el mismo fin."""
    if cycle['desde'] is None:
        starts = {budget.instant(row['desde']) for row in data['movimientos']
                  if row.get('tipo') == 'plan' and row.get('estado') == 'pagado'
                  and budget.instant(row['hasta']) == cycle['hasta']}
        require(len(starts) == 1, 'ciclo de Boat sin plan pagado declarado')
        cycle['desde'], = starts
    return cycle


def check_cut(data, org, limits, thresholds, now, previous, reserved=0):
    require(data['version'] == 2 and type(data['version']) is int and data['org'] == org)
    require(canonical(data['politica']) == canonical(POLICY), 'tarifa no admitida')
    cutoff = amount(data['corte'])
    valid = amount(data['vigente_hasta'])
    require(cutoff <= now and cutoff < valid <= cutoff + budget.FRESHNESS.total_seconds()
            and utc(cutoff).date() == utc(valid - 1).date() and data['moneda'] == 'USD', 'corte incoherente')
    if not (now < valid and utc(cutoff).date() == utc(int(now)).date()):
        raise Refresh('corte vencido')
    require(data['completa'] is True and data['drenado'] is True)
    require(isinstance(data['sesiones'], dict) and isinstance(data['liquidaciones'], list))
    for name in ('facturacion', 'garantia', 'derechos', 'drenaje'):
        budget.identifier(data['fuentes'][name])
    # Lo contractual primero: si cambió, ése es el motivo y no un ciclo sin plan.
    check_limits(data, limits, now, reserved)
    budget.limits(limits, utc(cutoff))
    cycle = plan_cycle(data, budget.limits(data['limites'], utc(cutoff))[0])
    begin = int(cycle['desde'].timestamp())
    end = int(cycle['hasta'].timestamp())
    require(begin <= cutoff <= now < end and end - begin <= 31 * 86400)
    require(cycle['desde'].microsecond == cycle['hasta'].microsecond == 0)
    check_policies(data)
    start_month = utc(cutoff).replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    budget.charges(data, start_month, utc(cutoff), cycle)
    charges = obligations(previous, data['movimientos'] + data['futuros'], cutoff)
    for row in data['futuros']:
        require(row['estado'] == 'pendiente' and budget.instant(row['fecha']) > utc(cutoff))
        require(budget.money(row['monedero']) == 0)
    following = next_month(cutoff)
    if end < following:
        renewal = charges[data['renovacion']]
        require(renewal['kind'] == 'plan' and renewal['date'] == end
                and renewal['micro'] == usd(cycle['plan_usd']))
    total = sum(r['micro'] for r in charges.values() if month(r['date']) == month(cutoff))
    external = data['externos']
    require(set(external) == PRODUCERS, 'faltan cotas externas')
    seconds = debits = starts = 0
    for bound in external.values():
        budget.identifier(bound['prueba'])
        require(isinstance(bound.get('incluye', []), list))
        require(amount(bound['desde']) <= cutoff and amount(bound['hasta']) >= max(end, following))
        # Un débito autorizado también debe caber en la factura externa.
        require(amount(bound['debito']) <= amount(bound['factura']), 'débito sin factura')
        total += amount(bound['factura'])
        seconds += amount(bound['incluidos'])
        debits += amount(bound['debito'])
        starts += amount(bound['arranques'])
    bills = {month(cutoff): total}
    if end > following:
        until = next_month(following)
        key = data.get('renovacion')
        renewal = charges.get(key) if isinstance(key, str) else None
        renewed = (renewal and renewal['kind'] == 'plan' and renewal['date'] == end
                   and renewal['micro'] == usd(cycle['plan_usd']))
        if (end >= until or renewed) and all(b['hasta'] >= max(end, until) for b in external.values()):
            # La factura externa completa limita lo que puede costar cada mes.
            total = sum(r['micro'] for r in charges.values() if following <= r['date'] < until)
            bills[month(following)] = total + sum(b['factura'] for b in external.values())
    floor = budget.money(thresholds['horas_plan']) * 3600
    require(int(floor) == floor and int(floor) % 3600 == 0)
    rights = [dict(desde=begin, hasta=end, saldo=cycle['restantes_s'], usados=cycle['usados_s'],
                   piso=int(floor), externo=seconds)]
    # Validar cantidades brutas aquí. Sólo la proyección del inventario
    # conciliado puede distinguir un déficit de un corte incompatible.
    return charges, dict(cycles=rights, bills=bills,
                         wallet=usd(cycle['monedero_usd']), floor=usd(thresholds['monedero_usd']),
                         authorized=amount(data['autorizado']), external_debits=debits,
                         starts=amount(limits['starts']['day']['remaining']),
                         reserved_starts=amount(thresholds['reserva_arranques']) + starts,
                         rate=cycle['segundos_por_usd'])
