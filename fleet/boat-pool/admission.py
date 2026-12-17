"""Contabilidad pura. Tiempo Unix UTC entero, segundos ponderados y microdólares."""
from dataclasses import dataclass, replace
from datetime import datetime, timezone
from hashlib import sha256
import json

import budget

MICRO = 1_000_000
CAP = int(budget.CAP) * MICRO
SOURCES = ('incluidos', 'factura', 'monedero')
PRODUCERS = {'altas', 'renovaciones', 'ci', 'alineacion', 'legado', 'otros'}
POLICY = dict(unidad='segundos_ponderados', moneda='microUSD', hora_s=3600,
              minimo_s=1, redondeo_s=1, cargos_fijos=0, paquetes=False,
              consumo='fuente-exclusiva', imputacion='mes-UTC', redondeo_usd='techo-micro',
              horas='enteras-truncadas')


def require(ok, reason='evidencia incoherente'):
    if not ok:
        raise Denied(reason)


class Denied(RuntimeError):
    cause = 'puerta'

    def __init__(self, reason):
        super().__init__(reason + '. Reintentar tras conciliar cobertura y cierre')


class Deficit(Denied):
    """Inventario conciliado que supera el margen de la autorización."""


class Refresh(Denied):
    """El corte sigue íntegro, pero vencido o anterior a un efecto acotado. Pide otro corte, no bloquea."""


def canonical(data):
    return json.dumps(data, sort_keys=True, separators=(',', ':'), allow_nan=False)


def digest(data):
    return sha256(canonical(data).encode()).hexdigest()


def amount(value):
    return budget.seconds(value)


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
    factor: int
    source: str = 'incluidos'
    starts: int = 0
    quantum: int = 1
    minimum: int = 1

    def __post_init__(self):
        budget.identifier(self.vm)
        budget.identifier(self.generation)
        require(amount(self.start) < amount(self.end) <= self.start + 31 * 86400)
        require(self.source in SOURCES and amount(self.starts) <= 1)
        for value in (self.factor, self.quantum, self.minimum):
            require(0 < amount(value) <= 86400)

    @property
    def key(self):
        return digest([self.vm, self.generation])

    def extend(self, end, factor):
        # Ante una transición incierta se cobra el mayor tamaño en toda la unión.
        require(amount(factor) > 0 and amount(end) > self.start)
        return replace(self, end=max(self.end, amount(end)), factor=max(self.factor, amount(factor)))

    def seconds(self, changes=()):
        # En el modelo, los cambios acreditados fijan el precio desde el
        # instante de transición. El redondeo sólo se aplica al final físico.
        duration = max(self.end - self.start, self.minimum)
        end = self.start + ((duration + self.quantum - 1) // self.quantum) * self.quantum
        cursor, factor, total = self.start, self.factor, 0
        for at, size in changes:
            require(cursor < amount(at) < self.end and 0 < amount(size) <= 86400)
            total += (at - cursor) * factor
            cursor, factor = at, size
        return total + (end - cursor) * factor

    def split(self, cycles):
        cursor = self.start
        while cursor < self.end:
            cycle = next((c for c in cycles if c['desde'] <= cursor < c['hasta']), None)
            require(cycle is not None, 'ciclo sin cobertura')
            end = min(self.end, cycle['hasta'], next_month(cursor))
            # La tarifa acreditada imputa el mínimo y redondeo al último tramo.
            extra = self.seconds() - (self.end - self.start) * self.factor if end == self.end else 0
            yield month(cursor), cycle['desde'], (end - cursor) * self.factor + extra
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
        require(amount(self.seconds) == (self.through - session.start) * session.factor)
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


def physical_inventory(data, observed, covered=None):
    """Una fila por VM viva, antes de elegir un destino. Sólo incluidos.

    `covered` da, por VM, el mayor archiveAfter que explica una expansión con
    reserva abierta. Esa VM puede ir por delante del corte hasta el siguiente.
    """
    covered = covered or {}
    sessions = {}
    for vm in observed:
        if vm['state'] in ('archived', 'stopped'):
            continue
        require(vm['state'] in ('ready', 'idle', 'running'), 'estado físico sin acreditar')
        key = vm['id']
        if key not in data['sesiones'] and key in covered:
            continue
        require(key in data['sesiones'], 'falta sesión viva')
        row = data['sesiones'][key]
        budget.identifier(row['prueba'])
        budget.identifier(row['repo'])
        budget.identifier(row['tipo'])
        budget.identifier(row['nombre'])
        require(row.get('fuente') == 'incluidos', 'fuente física incompatible')
        s = Session(key, row['generacion'], row['inicio'], row['fin'], row['factor'], row['fuente'])
        deadline = amount(row['servicio_hasta'])
        after = budget.instant(vm['archiveAfter']).timestamp()
        require(row['nombre'] == vm['name'] and row['creada'] == vm['createdAt']
                and budget.instant(vm['createdAt']).timestamp() <= s.start <= data['corte'] < deadline
                and (after == deadline or deadline < after <= covered.get(key, deadline))
                and deadline + amount(row['cola_s']) <= s.end
                and row['tipo'] == vm.get('type', row['tipo'])
                and amount(vm.get('billingMultiplier', s.factor)) == s.factor
                and row['sin_pendientes'] is True, 'inventario físico incompatible')
        require(s.key not in sessions, 'sesión duplicada')
        sessions[s.key] = s
    if len(sessions) != len(data['sesiones']):
        # Una VM del corte que ya no está viva sólo reduce gasto.
        raise Refresh('sesiones sin correspondencia física')
    return sessions


def separate_external(data, live, current):
    """El máximo externo es disjunto salvo tramos identificados exactamente."""
    assigned = {}
    for owner, bound in data['externos'].items():
        total = 0
        for row in bound.get('incluye', []):
            key = row['session']
            require(key in live and key not in assigned, 'asignación externa ambigua')
            session = live[key]
            seconds = (session.end - data['corte']) * session.factor
            require(amount(row['desde']) == data['corte'] and amount(row['hasta']) == session.end
                    and amount(row['segundos']) == seconds, 'tramo externo incompatible')
            assigned[key] = dict(owner=owner, seconds=seconds, proof=bound['prueba'])
            total += seconds
        require(total <= bound['incluidos'], 'cota externa insuficiente')
        current['externo'] -= total
    return assigned


def moved(cut, live, path):
    for key in path[:-1]:
        cut, live = cut[key], live[key]
    return amount(cut.pop(path[-1])), amount(live.pop(path[-1]))


def check_limits(data, limits, now, reserved):
    """Límites vivos frente a los del corte: sólo pueden moverse en el sentido del consumo.

    Todo lo que no está en MOVING debe seguir igual: topes, ciclo, tarifa,
    plan, paquetes y monedero. El saldo incluido y los arranques sólo bajan, y
    a lo sumo lo que el propio corte y las reservas abiertas ya cubren.
    """
    cut, live = json.loads(canonical(data['limites'])), json.loads(canonical(limits))
    remaining = moved(cut, live, ('subscriptionRemainingSeconds',))
    starts = moved(cut, live, ('starts', 'day', 'remaining'))
    for path in (('planIncluded', 'vmHoursRemaining'), ('last24hUsageSeconds',)):
        moved(cut, live, path)
    require(canonical(cut) == canonical(live), 'límites cambiaron fuera del consumo')
    cutoff = amount(data['corte'])
    seconds = sum(amount(row['factor']) * max(0, min(int(now), amount(row['fin'])) - cutoff)
                  for row in data['sesiones'].values())
    seconds += sum(amount(bound['incluidos']) for bound in data['externos'].values())
    require(remaining[1] <= remaining[0] <= remaining[1] + seconds + amount(reserved[0]),
            'saldo incluido sin explicar por consumo')
    launches = sum(amount(bound['arranques']) for bound in data['externos'].values())
    require(starts[1] <= starts[0] <= starts[1] + launches + amount(reserved[1]),
            'arranques sin explicar por consumo')


def check_cut(data, org, limits, thresholds, now, previous, reserved=(0, 0)):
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
    cycle, _, _ = budget.limits(limits, utc(cutoff))
    begin = int(cycle['desde'].timestamp())
    end = int(cycle['hasta'].timestamp())
    require(begin <= cutoff <= now < end and end - begin <= 31 * 86400)
    require(cycle['desde'].microsecond == cycle['hasta'].microsecond == 0)
    require(cycle['paquetes_disponibles_usd'] == 0, 'paquetes sin equivalencia')
    check_limits(data, limits, now, (amount(reserved[0]), amount(reserved[1]) + amount(thresholds['reserva_arranques'])))
    require(amount(limits['planIncluded']['vmHoursRemaining']) == cycle['restantes_s'] // 3600)
    start_month = utc(cutoff).replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    budget.charges(data, start_month, utc(cutoff), cycle)
    charges = obligations(previous, data['movimientos'] + data['futuros'], cutoff)
    for row in data['futuros']:
        require(row['estado'] == 'pendiente' and budget.instant(row['fecha']) > utc(cutoff))
        require(budget.money(row['monedero']) == 0)
    if end < next_month(cutoff):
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
        require(amount(bound['desde']) <= cutoff and amount(bound['hasta']) >= max(end, next_month(cutoff)))
        # Un débito autorizado también debe caber en la factura externa.
        require(amount(bound['debito']) <= amount(bound['factura']), 'débito sin factura')
        total += amount(bound['factura'])
        seconds += amount(bound['incluidos'])
        debits += amount(bound['debito'])
        starts += amount(bound['arranques'])
    floor = budget.money(thresholds['horas_plan']) * 3600
    require(int(floor) == floor and int(floor) % 3600 == 0)
    rights = [dict(desde=begin, hasta=end, saldo=cycle['restantes_s'], usados=cycle['usados_s'],
                   piso=int(floor), externo=seconds)]
    # Validar cantidades brutas aquí. Sólo la proyección del inventario
    # conciliado puede distinguir un déficit de un corte incompatible.
    return charges, dict(cycles=rights, bills={month(cutoff): total},
                         wallet=usd(cycle['monedero_usd']), floor=usd(thresholds['monedero_usd']),
                         authorized=amount(data['autorizado']), external_debits=debits,
                         starts=amount(limits['starts']['day']['remaining']),
                         reserved_starts=amount(thresholds['reserva_arranques']) + starts,
                         rate=cycle['segundos_por_usd'])
