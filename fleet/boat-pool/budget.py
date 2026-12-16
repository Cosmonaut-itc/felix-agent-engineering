"""Lectura independiente del estado y de las puertas de admisión del pool."""

from datetime import datetime, timedelta, timezone
from decimal import Decimal, Inexact, localcontext
from functools import partial
import json
import re

from boat_api import Boat, BoatError, http


CAP = Decimal(250)
FRESHNESS = timedelta(minutes=15)
INVALID = (BoatError, OSError, ValueError, TypeError, KeyError, ArithmeticError, RecursionError)


def require(condition):
    if not condition:
        raise ValueError


def identifier(value):
    require(isinstance(value, str) and value and value == value.strip() and value.isprintable())
    return value


def instant(value):
    require(isinstance(value, str) and re.fullmatch(
        r'\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d{1,6})?(?:Z|\+00:00)', value))
    return datetime.fromisoformat(value.replace('Z', '+00:00'))


def seconds(value):
    require(type(value) is int and 0 <= value < 10**18)
    return value


def money(value, signed=False):
    require(re.fullmatch(r'-?\d{1,15}(?:\.\d{1,12})?', str(value)))
    result = Decimal(str(value))
    require(signed or result >= 0)
    return result


def limits(data, now):
    end = instant(data['subscriptionCurrentPeriodEnd'])
    quota = seconds(data['subscriptionQuotaSeconds'])
    remaining = seconds(data['subscriptionRemainingSeconds'])
    rate = seconds(data['creditSecondsPerDollar'])
    require(now < end <= now + timedelta(days=31) and remaining <= quota and rate > 0)
    day = seconds(data['last24hUsageSeconds'])
    start = instant(data['subscriptionCurrentPeriodStart']) if 'subscriptionCurrentPeriodStart' in data else None
    cycle = dict(desde=start, hasta=end, plan_usd=money(data['sandboxPlanDollars']),
                 incluidos_s=quota, restantes_s=remaining, usados_s=quota - remaining,
                 segundos_por_usd=rate, valor_incluido_usd=Decimal(quota) / rate,
                 paquetes_disponibles_usd=money(data['packBalanceDollars']),
                 monedero_usd=money(data['wallet']['balanceDollars']))
    window = dict(desde=now - timedelta(days=1), hasta=now, uso_s=day)
    scenarios = {}
    duration = (end - now) // timedelta(microseconds=1)
    for name, factor in [('normal', 1), ('alta', 2)]:
        demand = day * factor * duration // 86_400_000_000
        scenarios[name] = dict(desde=now, hasta=end, factor_24h=factor, demanda_futura_s=demand,
                               exceso_incluido_s=max(0, demand - remaining))
    return cycle, window, scenarios


def inventory(boat, month):
    machines, deleted = boat.org_inventory(max_pages=10)
    sources = {'eliminadas': deleted}
    for vm in machines:
        key = identifier(vm['id'])
        require(key not in sources and key != 'externo')
        sources[key] = vm['cost']
    buckets = {}
    for key, cost in sources.items():
        require(instant(cost['since']) == month)
        money(cost['dollars'])
        buckets[key] = seconds(cost['seconds'])
    total = sum(buckets.values())
    return dict(total_s=total, por_origen_s=buckets, desconocido_s=total, proyectos=None)


def monthly_total(row, month, cutoff):
    require(row['unidad'] == 'segundos_ponderados')
    require(instant(row['desde']) == month and instant(row['hasta']) == cutoff)
    return dict(fuente=identifier(row['fuente']), unidad=row['unidad'], desde=month,
                hasta=cutoff, segundos=seconds(row['segundos']))


def check_windows(total, window, cycle):
    month, amount = total['desde'], total['segundos']
    if month == total['hasta']:
        require(amount == 0)
    if cycle['desde'] >= window['desde']:
        require(cycle['usados_s'] <= window['uso_s'])
    if total['hasta'] != window['hasta']:
        return
    if month <= window['desde']:
        require(amount >= window['uso_s'])
    if month >= window['desde']:
        require(amount <= window['uso_s'])
    # Solo el consumo incluido del ciclo está medido, no todo su consumo.
    if cycle['desde'] >= month:
        require(cycle['usados_s'] <= amount)
    if cycle['desde'] == total['hasta']:
        require(cycle['usados_s'] == 0)


def attribute(rows, buckets, month, cutoff, total, window):
    require(isinstance(rows, list))
    seen = set()
    ranges = {}
    projects = {}
    allocation = {}
    residual = buckets.copy()
    residual['externo'] = total - sum(buckets.values())
    require(residual['externo'] >= 0)
    for row in rows:
        key = identifier(row['id'])
        source, kind = identifier(row['origen']), row['tipo']
        require(source != 'externo' or kind == 'ci')
        start, end = instant(row['desde']), instant(row['hasta'])
        require(key not in seen and kind in ('ci', 'pool', 'otro') and month <= start < end <= cutoff)
        seen.add(key)
        ranges.setdefault(source, []).append((start, end))
        amount = seconds(row['segundos'])
        residual[source] -= amount
        require(residual[source] >= 0)
        name = identifier(row['proyecto'])
        allocation[key] = dict(origen=source, proyecto=name, tipo=kind, desde=start, hasta=end, segundos=amount)
        project = projects.setdefault(name, {})
        project[kind] = project.get(kind, 0) + amount
    if window and window['hasta'] == cutoff:
        inside = sum(u['segundos'] for u in allocation.values() if u['desde'] >= window['desde'])
        outside = sum(u['segundos'] for u in allocation.values() if u['hasta'] <= window['desde'])
        require(inside <= window['uso_s'])
        if month <= window['desde']:
            require(outside <= total - window['uso_s'])
    for intervals in ranges.values():
        previous = month
        for start, end in sorted(intervals):
            require(start >= previous)
            previous = end
    return dict(proyectos=projects, usos=allocation, desconocido_s=sum(residual.values()), residual_s=residual)


def charges(data, month, cutoff, cycle):
    require(isinstance(data['movimientos'], list))
    entries = {}
    for row in data['movimientos']:
        key = identifier(row['id'])
        kind, status = row['tipo'], row['estado']
        require(kind in ('plan', 'paquete', 'otro', 'monedero') and status in ('pagado', 'pendiente'))
        date = instant(row['fecha'])
        amount, delta = money(row['usd']), money(row['monedero'], signed=True)
        if kind == 'plan' and status == 'pagado':
            require(instant(row['desde']) == cycle['desde'] and instant(row['hasta']) == cycle['hasta'])
        else:
            require(month <= date)
        require(date <= cutoff and (status == 'pagado' or delta == 0))
        require(kind != 'monedero' or amount == 0)
        states = entries.setdefault(key, {})
        entry = (kind, amount, date, delta)
        require(status not in states or states[status] == entry)
        states[status] = entry

    paid = dict(plan=Decimal(0), paquete=Decimal(0), otro=Decimal(0), monedero=Decimal(0))
    pending = delta = Decimal(0)
    plans = []
    for states in entries.values():
        if 'pagado' not in states:
            pending += states['pendiente'][1]
            continue
        kind, amount, date, change = states['pagado']
        if 'pendiente' in states:
            before = states['pendiente']
            require(before[:2] == (kind, amount) and before[2] <= date)
        if kind == 'plan':
            plans.append(amount)
        if date >= month:
            paid[kind] += amount
            delta += change
    opening = money(data['saldo_inicial'])
    require(plans == [cycle['plan_usd']] and opening + delta == cycle['monedero_usd'])
    return dict(plan_usd=paid['plan'], paquetes_usd=paid['paquete'], otros_usd=paid['otro'],
                pagado_usd=sum(paid.values()), compromisos_usd=pending,
                saldo_inicial_usd=opening, variacion_monedero_usd=delta)


def unique_fields(pairs):
    result = dict(pairs)
    require(len(result) == len(pairs))
    return result


def read_private(path, org, month, now):
    with path.open('rb') as stream:
        raw = stream.read(2**20 + 1)
    require(len(raw) <= 2**20)
    data = json.loads(raw, parse_float=Decimal, object_pairs_hook=unique_fields)
    require(data['org'] == org and data['moneda'] == 'USD' and instant(data['desde']) == month)
    cutoff = instant(data['hasta'])
    require(data['completa'] is True and now - FRESHNESS <= cutoff <= now)
    return data, cutoff


def snapshot(org, boat, path, clock):
    now = datetime.fromtimestamp(clock(), timezone.utc).replace(microsecond=0)
    month = now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    issues = []
    result = dict(org=org, moneda='USD', lectura=now, mes_desde=month, tope_usd=CAP,
                  fuentes=dict(ciclo='Boat /limits', inventario='Boat /sandboxes',
                               cargos_y_proyectos='comprobantes privados'),
                  ciclo=None, ventana_24h=None, escenarios=None, inventario=None,
                  total=None, comprobantes_hasta=None, cargos=None, margen_usd=None, admision=None,
                  contabilidad_al_corte=None, incertidumbre=issues)
    try:
        result['ciclo'], result['ventana_24h'], result['escenarios'] = limits(boat.limits(), now)
    except INVALID:
        issues.append('límites sin confirmar')
    try:
        result['inventario'] = inventory(boat, month)
    except INVALID:
        issues.append('inventario mensual sin confirmar')
    cycle, usage = result['ciclo'], result['inventario']
    windows_valid = False
    try:
        require(path is not None)
        data, cutoff = read_private(path, org, month, now)
        result['comprobantes_hasta'] = cutoff
    except INVALID:
        issues.append('comprobantes privados ausentes, incompletos, vencidos o inválidos')
    else:
        aligned = cutoff == now
        if not aligned:
            issues.append('cortes distintos de comprobantes y lectura, sin conciliación actual ni atribución')
        if cycle:
            try:
                start = instant(data['inicio_ciclo'])
                require(start <= cutoff and cycle['hasta'] - start <= timedelta(days=31))
                require(cycle['desde'] in (None, start))
                cycle['desde'] = start
                result['cargos'] = charges(data, month, cutoff, cycle)
            except INVALID:
                issues.append('ciclo, cargos o monedero sin conciliar')
        try:
            result['total'] = monthly_total(data['total'], month, cutoff)
            if cycle and cycle['desde']:
                check_windows(result['total'], result['ventana_24h'], cycle)
                windows_valid = True
        except INVALID:
            issues.append('total mensual o ventanas de consumo sin conciliar')
        if aligned and usage and result['total']:
            try:
                usage.update(attribute(data['usos'], usage['por_origen_s'], month, cutoff,
                                       result['total']['segundos'], result['ventana_24h']))
            except INVALID:
                issues.append('atribución privada incompleta o contradictoria')
    finish = datetime.fromtimestamp(clock(), timezone.utc)
    if (finish.month != now.month or not now <= finish <= (result['comprobantes_hasta'] or now) + FRESHNESS
            or (cycle and finish >= cycle['hasta'])):
        issues.append('cambio de periodo o lectura vencida')
    elif windows_valid and result['cargos'] and (not aligned or not issues):
        bill = result['cargos']
        margin = CAP - bill['pagado_usd'] - bill['compromisos_usd']
        result['contabilidad_al_corte'] = dict(
            hasta=cutoff, margen_contable_usd=margin,
            alcance='solo cargos y compromisos privados al corte, no autoriza gasto')
        if not issues:
            result['margen_usd'] = margin
    return result


def display(value):
    return value.isoformat().replace('+00:00', 'Z') if isinstance(value, datetime) else format(value, 'f')


def human(data, indent=''):
    for key, value in data.items():
        name = indent + key
        if isinstance(value, dict):
            print(name)
            human(value, indent + '  ')
        elif isinstance(value, list):
            print(name, ', '.join(value) or 'ninguna')
        else:
            print(name, value if value is not None else 'desconocido', sep='  ')


def report(args, org, service, factory, clock):
    boat = factory(org, service) if factory else Boat(org, service, transport=partial(http, parse_float=Decimal))
    with localcontext() as context:
        context.prec = 40
        context.traps[Inexact] = True
        data = snapshot(org, boat, args.datos, clock)
    if args.json:
        print(json.dumps(data, default=display, ensure_ascii=False))
    else:
        print('Boat · USD · segundos · UTC · solo informativo')
        print('Demanda hasta renovar al ritmo de las últimas 24 h y al doble, sin compras.')
        human(json.loads(json.dumps(data, default=display)))
    return 0
