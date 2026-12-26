"""Último candado del pool. Sólo transacciones locales, nunca transporte."""
from contextlib import contextmanager, suppress
from copy import deepcopy
from dataclasses import asdict, dataclass, replace
from fractions import Fraction
from hashlib import sha256
import json
import math
import os
from pathlib import Path
import sys
from uuid import uuid4

import budget
from admission import MICRO, Deficit, Denied, Moved, Refresh, Session, Settlement, absence, amount, canonical
from admission import check_cut, condition, digest, partition
from admission import billing, boat_deadline, month, multiplier, physical_inventory, project, quantity, require
from admission import check_deadline, same_factor, separate_external, utc, weighted
from pool import READY, RESUME_TIMEOUT, STOPPED, TOKEN, TTL_MAX, Unavailable, atomic_json, epoch, lock, pid_alive
from pool import private_dir, remove

FILES = ('boat-pool', 'boat_api.py', 'budget.py', 'pool.py', 'admission.py', 'authority.py', 'cobertura.py')
INVALID = budget.INVALID + (AttributeError, IndexError)
VERSION = 2
# Plazo local entre reservar una expansión y enviarla. Se comprueba justo antes del envío.
EXPANSION_WINDOW = 60
# Lo liquidado, cerrado o soltado hace más de esto se resume en `pruned`.
RETENTION = 6 * 3600
# Cotas de la garantía de expansión. El peor caso de una petición es
# FACTOR_MAX × (RECOUNT + TTL_MAX + COLA_MAX) segundos ponderados.
COLA_MAX = 600
FACTOR_MAX = 4
# Lo que puede ocupar el divisor de un instante exacto del cruce. Con factores 0.5, 1 y 2 un mes de altas y bajas no
# llega a 200 bits. Python no pasa a texto un entero de más de 4,300 dígitos, unos 14,000 bits.
EXACT_BITS = 12_000
# Lo que Boat puede tardar en aplicar una petición ya enviada. Una reserva
# pendiente de un emisor muerto sigue contada este margen más su TTL y su cola.
APPLY_MARGIN = 600
# Lo más tarde, desde que se reserva un arranque, que se acepta que Boat vuelva a
# contar su TTL al dejar la VM lista. Se mide desde la reserva, nunca posterior
# al gasto: contarlo desde la respuesta admitiría más plazo que el reservado.
RECOUNT = EXPANSION_WINDOW + RESUME_TIMEOUT
# Lo más lejos que llega, desde el fin de un corte, el gasto de una expansión
# concedida bajo ese corte: plazo local de envío, margen de aplicación, segundo
# conteo de un arranque, TTL y cola. Una VM sin plazo se proyecta al menos hasta
# vigente_hasta + HORIZON, para que ninguna expansión cuente con crédito que esa
# VM ya gasta.
HORIZON = EXPANSION_WINDOW + APPLY_MARGIN + RECOUNT + TTL_MAX + COLA_MAX


def roots():
    """Raíces de configuración y de estado: XDG si está definido, como el resto del pool."""
    home = Path.home()
    config = Path(os.environ.get('XDG_CONFIG_HOME') or home / '.config').resolve() / 'boat-pool'
    state = Path(os.environ.get('XDG_STATE_HOME') or home / '.local/state').resolve() / 'boat-authority'
    return config, state


def stopped_at(vm):
    return budget.boat_second(vm['stoppedAt'], True)


def read(path):
    with path.open('rb') as stream:
        raw = stream.read(4 * 1024 * 1024 + 1)
    require(len(raw) <= 4 * 1024 * 1024)
    return json.loads(raw, object_pairs_hook=budget.unique_fields)


def release(directory):
    return {name: sha256((directory / name).read_bytes()).hexdigest() for name in FILES}


@dataclass(frozen=True)
class Request:
    key: str
    body: str

    @classmethod
    def of(cls, org, args, vms):
        names = args.candidatas or [vm.name for vm in vms if vm.repo == args.repo
                                    and (not args.vm or vm.name == args.vm)]
        return cls(digest([org, args.repo, args.corrida]),
                   digest([args.clase, args.vm, sorted(set(names)), args.prioridad, args.ttl]))


@dataclass(frozen=True)
class Effect:
    session: str
    action: str
    until: int
    state: str
    proof: str

    def checked(self, sessions):
        require(self.state in ('cubierto', 'incierto', 'cerrado'))
        require(amount(self.until) <= sessions[self.session].end)
        budget.identifier(self.proof)
        budget.identifier(self.action)
        return self


def check_reading(cut, now, book):
    """Los instantes locales (ms) entre los que Boat contestó el saldo del corte, posteriores a los del asentado."""
    reading = cut.get('lectura')
    begin, end = (reading.get('desde_ms'), reading.get('hasta_ms')) if isinstance(reading, dict) else (None, None)
    require(type(begin) is int and type(end) is int, 'corte sin los instantes de la lectura del saldo')
    require(0 < begin <= end, f'lectura del saldo invertida: empieza en {begin} ms y termina en {end} ms')
    # `corte` es el segundo truncado: la lectura puede caer dentro de él.
    require(end <= (amount(cut['corte']) + 1) * 1000,
            f'lectura del saldo posterior al corte: termina en {end} ms, corte {cut["corte"]}')
    require(end <= math.ceil(now * 1000), f'lectura del saldo en el futuro: termina en {end} ms, ahora {now}')
    # Una lectura repetida no mide lo gastado desde el corte asentado, y ese corte acaba después de la suya.
    last = ((book.get('cycle') or {}).get('lectura') or {}).get('hasta_ms', 0)
    require(begin >= book['cutoff'] * 1000 and begin > last,
            f'lectura del saldo anterior a la del corte previo: empieza en {begin} ms, corte {book["cutoff"]}, '
            f'lectura hasta {last} ms')


def pace(session):
    """El factor exacto: el de cobro redondea hacia arriba."""
    return Fraction(repr(session.factor))


def spent(sessions, spans):
    """Segundos ponderados exactos que gastó cada sesión de `spans` entre sus dos instantes (µs)."""
    return sum((max(0, end - begin) * pace(sessions[key]) for key, (begin, end) in spans.items()), Fraction(0)) / 10**6


def cross(old, current, demanded, begin, end):
    fall = old['saldo'] - current['saldo']
    require(demanded <= fall,
            f'cruce de saldo incompatible: el saldo bajó {fall} s (de {old["saldo"]} a {current["saldo"]}) y las '
            f'sesiones conocidas gastaron al menos {demanded} s entre {begin} y {end}; faltan {demanded - fall} s')


def covered(sessions, begins, fall, limit):
    """Hasta qué instante (µs) paga una baja de `fall` s lo que gasta cada sesión desde su origen, como mucho `limit`.

    Es exacto y uno para todas: repartirlo entre las sesiones, o redondearlo en alguna, perdona lo que falta cuando
    esa sesión deja de exigirse.
    """
    left, rate, until = Fraction(fall * 10**6), Fraction(0), None
    for key in sorted(begins, key=begins.get):
        ahead = (begins[key] - until) * rate if rate else 0
        if rate and ahead >= left:
            break
        left, rate, until = left - ahead, rate + pace(sessions[key]), begins[key]
    return min(limit, until + left / rate)


def written(instant, what):
    """Un instante exacto para el libro: entero, o «numerador/denominador» si no cae en un microsegundo."""
    size = instant.denominator.bit_length()
    require(size <= EXACT_BITS, f'cruce de saldo sin publicar: el instante exacto de {what} ocupa {size} bits y el '
                                f'máximo es {EXACT_BITS}; no se redondea')
    return int(instant) if instant.denominator == 1 else str(instant)


def settle_reading(book, current, reading, sessions, known, since, billed, running):
    """Cruza la baja del saldo con lo gastado entre las dos lecturas. Devuelve desde cuándo (µs) exigir a las vivas.

    Sólo se exige a las sesiones del inventario anterior que ahora están vivas: Boat sigue listando una VM que se
    apaga cuando ya no la descuenta, y su `stoppedAt` puede ser posterior al último descuento.

    Límite: el saldo es uno para todas, así que lo que gastó una VM no exigida (recién encendida, en tránsito o
    apagada) puede tapar lo que Boat no descontó de una viva. Si A sigue viva y gastó 200, B se apaga tras gastar 300
    y el saldo baja 300, pueden faltar 200 de A, o Boat pudo dejar de contar a B antes de su parada: los datos son los
    mismos. Lo tapado nunca pasa de lo que gastaron las no exigidas, tampoco sumando cortes, y queda en `tapado`,
    en segundos enteros: lo que no llega a uno en ese corte no se dice.
    """
    old, end = book['cycle'], reading['desde_ms'] * 1000
    last = Fraction(old['lectura']['cuenta_us'])
    due = {key: (begin, end) for key, begin in since.items() if key in running}
    owed, fall = spent(sessions, due), old['saldo'] - current['saldo']
    first = float(min((begin for begin, _ in due.values()), default=last))
    cross(old, current, math.floor(owed), first / 10**6, end / 10**6)
    # Boat midió el saldo en algún punto de la lectura, y no después de donde la baja deja de cubrir a las exigidas.
    # Exigirles siempre desde el final perdonaría ese rato en cada corte. Si a la baja le faltó una fracción de
    # segundo, el instante queda antes de la lectura y el corte siguiente la exige.
    limit = reading['hasta_ms'] * 1000
    until = covered(sessions, {key: begin for key, (begin, _) in due.items()}, fall, limit) if due else limit
    asked = min(fall, spent(sessions, {key: (begin, limit) for key, (begin, _) in due.items()}))
    # Las no exigidas cuentan hasta ese mismo instante, pero no antes de la lectura: la fracción es de las exigidas.
    mark = reading['cuenta_us'] = max(until, end)
    off = {key: (max(sessions[key].start * 10**6, since.get(key, since.get(following, last))), min(through, mark))
           for key, (through, following) in billed.items() if key not in due and following not in due}
    extra = spent(sessions, off)
    missing = math.floor(asked + extra) - fall
    if missing > 0:
        reading['tapado'] = dict(faltan=missing, tope=math.floor(extra), vms=[
            dict(id=sessions[key].vm, nombre=book['inventory'][key]['nombre'], nueva=key not in known)
            for key, (begin, through) in sorted(off.items()) if through > begin])
    return {key: max(begin, until) for key, (begin, _) in due.items()}


def reconcile(book, cut, budget_args, live, seen, now):
    """Asienta el corte en el libro. `seen` son las VM que la autoridad vio vivas al leer Boat, antes de `now` (s)."""
    sessions = {k: Session(**v) for k, v in book['sessions'].items()}
    known = set(sessions)
    for key, session in live.items():
        # Renovar sólo alarga el fin de la misma generación. Nunca lo acorta.
        old = sessions.setdefault(key, session)
        require(old == session or (replace(old, end=session.end) == session and session.end > old.end),
                'generación modificada')
        sessions[key] = session
        row = cut['sesiones'][session.vm]
        identity = {k: row[k] for k in ('nombre', 'repo', 'tipo', 'creada')}
        require(book['inventory'].setdefault(key, identity) == identity, 'identidad física cambió')
    book['sessions'] = {k: asdict(v) for k, v in sessions.items()}
    settlements = {}
    current, = budget_args['cycles']
    reading = {name: cut['lectura'][name] for name in ('desde_ms', 'hasta_ms')}
    old = book.get('cycle')
    before = (old or {}).get('lectura', {})
    # Desde qué instante (µs) exigir gasto a cada sesión del inventario anterior, si ahora está viva.
    since = {key: Fraction(begin) for key, begin in before.get('vivas_us', {}).items()}
    # Dónde empieza cada sesión, y hasta qué instante (µs) cuenta el libro lo que gastó y en cuál sigue.
    starts, billed = {(s.vm, s.start): key for key, s in sessions.items()}, {}
    total, unread, incorporated = Fraction(0), Fraction(0), 0
    for row in cut['liquidaciones']:
        item = Settlement(**row)
        session = sessions[item.session]
        item.check(session, cut['corte'])
        require(item.session not in settlements)
        previous = book['settled'].get(item.session)
        if previous:
            require(row == previous or (not previous['closed'] and item.through >= previous['through']))
        # El prefijo es acumulado desde el encendido. Sólo su intersección
        # con el ciclo figura en el consumo de los límites actuales, y sólo
        # hasta la lectura del saldo, que es anterior al corte.
        start = max(session.start, current['desde'])
        begin, through = start * 1000, item.through * 1000
        total += max(0, min(through, reading['desde_ms']) - begin) * pace(session) / 1000
        # Lo gastado después de esa lectura no está en el saldo. La que Boat deja de listar en este corte se
        # cierra con lo ya liquidado, y pudo gastar hasta el corte.
        spent_until = cut['corte'] * 1000 if item.proof == absence(session.vm, cut['corte']) else through
        unread += max(0, spent_until - max(begin, reading['desde_ms'])) * multiplier(session.factor) / 1000
        following = starts.get((session.vm, item.through)) if item.closed else None
        if following == item.session:
            following = None
        billed[item.session] = spent_until * 1000, following
        if previous:
            start = max(start, previous['through'])
        # Una sesión nueva tiene inicio conservador: su prefijo sólo cuenta en
        # el máximo. El cruce de saldo exige el consumo de las ya asentadas.
        if item.session in known:
            incorporated += weighted(max(0, item.through - start), session.factor)
        require(book['receipts'].setdefault(item.id, row) == row)
        settlements[item.session] = item
        if item.closed:
            require(item.session not in live, 'cierre incompatible con inventario')
            if item.session in since and (following or item.proof == partition(session.vm, item.through)):
                # Una VM viva cuya sesión sigue en otra que empieza justo donde acaba: no paró, y se exige entera.
                require(following and same_factor(sessions[following].factor, session.factor)
                        and book['inventory'][following] == book['inventory'][item.session],
                        f'tramo de {session.vm} partido sin otro contiguo de la misma identidad y factor')
                since[following] = since.pop(item.session)
            for op in book['operations'].values():
                if op['session'] == item.session:
                    require(op['state'] == 'released' or epoch(op['lease']['vence']) <= cut['corte'])
            for effect in book['effects'].values():
                if effect['session'] == item.session:
                    effect.update(state='cerrado', proof=item.proof)
    require(set(book['settled']) <= settlements.keys(), 'falta conciliación previa')
    pruned = book['pruned']
    if pruned['ciclo'] == current['desde']:
        total += pruned['segundos']
    counted = math.floor(total)
    require(counted <= current['usados'],
            f'liquidaciones superiores al consumo del ciclo: suman {counted} s entre {current["desde"]} y '
            f'{reading["desde_ms"] / 1000} y Boat informa {current["usados"]} s usados; '
            f'faltan {counted - current["usados"]} s')
    # Una en tránsito no entra: Boat puede listarla sin descontarla.
    running = {key for key, session in live.items() if session.vm in seen}
    mark = reading['cuenta_us'] = reading['hasta_ms'] * 1000
    origins = {key: max(begin, mark) for key, begin in since.items() if key in running}
    if old and old['desde'] == current['desde']:
        require(old['hasta'] == current['hasta'],
                f'cruce de saldo incompatible: el ciclo terminaba en {old["hasta"]} y ahora en {current["hasta"]}')
        if 'vivas_us' in before:
            origins = settle_reading(book, current, reading, sessions, known, since, billed, running)
        else:
            # Libro de una versión que no anotaba las vivas: sólo se pueden comparar los cortes.
            begin = max((row['through'] for row in book['settled'].values()), default=current['desde'])
            cross(old, current, incorporated, begin, cut['corte'])
    elif old:
        require(old['hasta'] <= current['desde'], 'ciclos solapados')
    # Dentro de `cycle`, que cada corte reemplaza entero: una versión anterior no deja instantes viejos en el libro.
    # La que no venía en el inventario anterior sólo consta desde que la autoridad la vio.
    mark = reading['cuenta_us']
    begins = {key: origins[key] if key in origins else max(since[key], mark) if key in since
              else math.ceil(now * 10**6) for key in live}
    reading['cuenta_us'] = written(Fraction(mark), 'lo contado')
    reading['vivas_us'] = {key: written(Fraction(begin), sessions[key].vm) for key, begin in begins.items()}
    current['lectura'] = reading
    book['cycle'] = current
    book['settled'] = {k: asdict(v) for k, v in settlements.items()}
    for key, session in sessions.items():
        prefix = settlements.get(key)
        if prefix and prefix.closed:
            require(all(new.vm != session.vm or prefix.through <= new.start
                        for new in live.values()), 'generaciones solapadas')
            continue
        require(key in live and session.end > cut['corte'], 'sesión sin cierre')
        if session.start < cut['corte']:
            require(prefix and prefix.through == cut['corte'], 'falta cruce de consumo')
    require(all(new.start >= pruned['cerradas'].get(new.vm, new.start) for new in live.values()),
            'generaciones solapadas')
    book['external'] = separate_external(cut, live, current)
    current['externo'] += math.ceil(unread)
    book['projection'] = project(**budget_args, sessions=sessions, settled=settlements)


def prune(book, cutoff, observed):
    """Resume lo que ya no puede cambiar. Va en el mismo commit que la conciliación."""
    horizon = cutoff - RETENTION
    pruned = book['pruned']
    cycle = book['cycle']['desde']
    if pruned['ciclo'] != cycle:
        pruned.update(ciclo=cycle, segundos=0)
    gone = set()
    for key, row in book['settled'].items():
        if row['closed'] and row['through'] <= horizon:
            session = book['sessions'][key]
            gone.add(key)
            vm = session['vm']
            pruned['cerradas'][vm] = max(pruned['cerradas'].get(vm, 0), row['through'])
            start = max(session['start'], cycle)
            pruned['segundos'] += weighted(max(0, row['through'] - start), session['factor'])
    seen = {vm.get('id') for vm in observed}
    # Una VM que Boat ya no lista no puede volver con el mismo ID.
    pruned['cerradas'] = {vm: t for vm, t in pruned['cerradas'].items() if vm in seen}
    stale = {key for key, op in book['operations'].items()
             if op['session'] in gone or epoch(op['lease']['vence']) <= horizon}
    for key in stale:
        del book['operations'][key]
    book['requests'] = {key: binding for key, binding in book['requests'].items()
                        if binding['session'] not in gone and key not in stale}
    for name in ('sessions', 'settled', 'inventory'):
        book[name] = {key: value for key, value in book[name].items() if key not in gone}
    book['effects'] = {
        key: effect for key, effect in book['effects'].items()
        if effect['session'] not in gone and (
            effect['state'] == 'incierto' or (effect['until'] > horizon and not (
                effect['action'].startswith('pedir:') and effect['action'][6:] not in book['requests'])))}
    current = {row['id'] for row in book['settled'].values()}
    dropped = sorted(key for key, row in book['receipts'].items()
                     if key not in current and row['through'] <= horizon)
    if dropped:
        pruned['recibos'] += len(dropped)
        pruned['huella'] = digest([pruned['huella'], dropped])
        for key in dropped:
            del book['receipts'][key]
    this_month = month(cutoff)
    book['charges'] = {key: row for key, row in book['charges'].items()
                       if row['state'] == 'pendiente' or month(row['date']) >= this_month}


def check_guarantees(data, vms):
    """Garantía de expansión por VM del pool, declarada una vez por el operador."""
    guarantees = data['garantias']
    require(isinstance(guarantees, dict))
    for name, row in guarantees.items():
        vm = vms.get(name)
        require(vm is not None and row['tipo'] == vm.tipo and multiplier(row['factor']) <= FACTOR_MAX
                and amount(row['cola_s']) <= COLA_MAX, 'garantía de expansión incompatible')
        budget.identifier(row['id'])


def new_book(org):
    return dict(version=VERSION, org=org, revision=0, sessions={}, operations={}, effects={}, receipts={},
                settled={}, charges={}, cutoff=0, inventory={}, requests={}, expansions={},
                pruned=dict(ciclo=None, segundos=0, cerradas={}, recibos=0, huella=''))


@dataclass(frozen=True)
class Account:
    limit: int
    seconds: int
    micro: int
    starts: int
    total_seconds: int
    total_micro: int


def account(item, row):
    """Plazo pagado y coste aún fuera del corte, con los términos de la reserva original."""
    created, ttl = item['creada'], item['ttl']
    tail, recount = item['cola_s'], item.get('conteo_s', 0)
    pending = item['state'] == 'pendiente'
    limit = item['hasta'] or 0
    if recount or (pending and item['action'] == 'resume'):
        limit = max(limit, created + ttl + recount)
    end = limit + tail
    span, reserved = max(0, end - created), ttl + tail + recount
    # Una fecha por debajo del TTL pedido no abarata lo reservado hasta que el corte la proyecte.
    duration = max(span, reserved)
    projected = 0 if row is None else max(0, min(end, row['fin']) - max(created, row['inicio']))
    remaining = duration - projected
    if pending:
        # Aún puede aplicarse, aunque no autorice un plazo nuevo.
        remaining = max(remaining, reserved)
    elif projected == span:
        remaining = 0

    def cost(span):
        seconds = weighted(span, item['factor'])
        return seconds, (seconds * MICRO + item['rate'] - 1) // item['rate']

    starts = item['starts'] if pending or row is None else 0
    return Account(limit, *cost(remaining), starts, *cost(duration))


def renewed(item, after, now):
    """Si una renovación sin fecha pudo dejar ese plazo: cambió, y se aplicó tras reservarse y dentro de su margen."""
    return (item['action'] == 'renew' and not item['hasta'] and item.get('anterior') not in (None, after)
            and plausible(item, after, now))


def plausible(item, after, now):
    applied = after - item['ttl']
    return (item['creada'] <= applied <= math.ceil(now)
            and ('muerto' not in item or applied <= item['muerto'] + APPLY_MARGIN))


@dataclass
class Accounts:
    limits: dict
    seconds: int = 0
    micro: int = 0
    starts: int = 0
    # Las VM del corte que Boat ya no muestra vivas.
    gone: frozenset = frozenset()

    def add(self, item, row):
        """Suma lo que falta por pagar y devuelve la fila alargada hasta donde esta expansión ya paga."""
        a = account(item, row)
        item.update(seconds=a.total_seconds, micro=a.total_micro)
        self.seconds += a.seconds
        self.micro += a.micro
        self.starts += a.starts
        self.limits[item['vm']] = max(self.limits.get(item['vm'], 0), a.limit)
        if row and item['state'] == 'respondida' and item['creada'] <= row['fin']:
            row = dict(row, fin=max(row['fin'], a.limit + item['cola_s']))
        return row


@dataclass(frozen=True)
class Expansion:
    """Un POST de arranque o un PATCH de TTL con su peor caso ya reservado en el libro."""
    authority: object
    key: str
    deadline: int

    def send(self, call):
        auth = self.authority
        if auth.pool.now() >= self.deadline:
            auth.forget(self.key)
            raise Denied('plazo local de la expansión vencido; no se envió')
        result = call()
        auth.answered(self.key, result)
        return result


class Pending(Denied):
    """Paquete sin instalar: faltan release.json, active.json o el enlace. Para la puerta es Denied.

    El motivo dice qué falta, sin la cola de Denied: conciliar no lo arregla, instalar sí.
    """

    def __init__(self, reason):
        RuntimeError.__init__(self, reason)


class Authority:
    def __init__(self, pool, config):
        self.pool = pool
        self.org = config['org']
        self.config = digest(config)
        self.home = Path.home().resolve()
        # Las mismas raíces XDG que pool.json y el estado del pool: una corrida
        # con raíces aparte no lee ni escribe las reales.
        self.config_dir, self.root = roots()
        self.directory = Path(__file__).resolve().parent
        self.file = self.root / 'book.json'
        self.head = self.root / 'head.json'
        self.intent = self.root / 'intent.json'
        self.marker = self.config_dir / 'activated.json'
        self.proof = self.config_dir / 'cobertura.json'

    def installation(self):
        """La generación instalada. Sin release.json, active.json o enlace: Pending; si no cuadra: Denied."""
        entry = self.home / '.local/bin/boat-pool'
        missing = [str(path) for path in (self.directory / 'release.json', self.root / 'active.json', entry)
                   if not path.exists()]
        if missing:
            raise Pending('faltan ' + ', '.join(missing))
        manifest = read(self.directory / 'release.json')
        checks = (
            (entry.resolve(strict=True) == self.directory / 'boat-pool', 'el enlace no apunta a este paquete'),
            (read(self.root / 'active.json') == digest(manifest), 'active.json es de otra generación'),
            (manifest['files'] == release(self.directory), 'módulos distintos de release.json'),
            (manifest['home'] == str(self.home), 'HOME distinto del instalado'),
            (manifest['org'] == self.org, 'organización distinta de la instalada'),
            (manifest.get('raices') == dict(config=str(self.config_dir), estado=str(self.root)),
             'raíces XDG distintas de las instaladas'),
            (self.pool.state.resolve() == (self.root.parent / 'boat-pool').resolve(),
             'estado del pool fuera de la raíz de estado'),
            (self.root.resolve() == self.root, 'raíz de estado con enlaces o relativa'),
            (digest(read(self.config_dir / 'pool.json')) == self.config, 'pool.json cambió desde la carga'),
        )
        for ok, reason in checks:
            require(ok, 'instalación o raíz divergente: ' + reason)
        return digest(manifest)

    def commit(self, book):
        book['revision'] += 1
        require(len(json.dumps(book)) < 4 * 1024 * 1024, 'libro lleno')
        head = [book['revision'], digest(book)]
        atomic_json(self.intent, dict(before=read(self.head) if self.head.exists() else None, after=head))
        atomic_json(self.file, book)
        atomic_json(self.head, head)
        remove(self.intent)

    def load(self):
        book = read(self.file)
        head = read(self.head) if self.head.exists() else None
        current = [amount(book['revision']), digest(book)]
        if self.intent.exists():
            change = read(self.intent)
            require(head in (change['before'], change['after']))
            if current == change['after']:
                atomic_json(self.head, current)
                head = current
            else:
                require(head == current == change['before'])
            remove(self.intent)
        require(canonical(head) == canonical(current) and amount(book['version']) == VERSION
                and book['org'] == self.org, 'libro incoherente')
        sessions = {k: Session(**v) for k, v in book['sessions'].items()}
        require(all(s.key == key for key, s in sessions.items()))
        if 'inventory' in book:
            require(book['inventory'].keys() == sessions.keys())
            for binding in book['requests'].values():
                require(binding['session'] in sessions and len(binding['body']) == 64)
        for key, effect in book['effects'].items():
            budget.identifier(key)
            Effect(**effect).checked(sessions)
        tokens = set()
        for key, op in book['operations'].items():
            lease = op['lease']
            token = lease['arriendo']
            require(key == digest([self.org, lease['repo'], lease['corrida']]))
            require(book['requests'][key] == dict(body=op['body'], session=op['session']))
            require(TOKEN.fullmatch(token) and token not in tokens)
            tokens.add(token)
            require(op['session'] in book['sessions'] and op['state'] in ('granted', 'released'))
            session = sessions[op['session']]
            require(op['id'] == session.vm and epoch(lease['vence']) <= amount(op['limit']) <= session.end)
        for key, item in book['expansions'].items():
            require(TOKEN.fullmatch(key) and item['action'] in ('resume', 'renew')
                    and item['state'] in ('pendiente', 'respondida')
                    and 0 < amount(item['ttl']) <= TTL_MAX and amount(item['seconds']) > 0
                    and amount(item['micro']) > 0 and amount(item['starts']) <= 1
                    and amount(item['creada']) < amount(item['plazo']))
            budget.identifier(item['vm'])
        pruned = book['pruned']
        require(amount(pruned['segundos']) >= 0 and amount(pruned['recibos']) >= 0
                and all(amount(t) >= 0 for t in pruned['cerradas'].values()))
        return book

    @contextmanager
    def transaction(self, *, initial=False, publishing=False):
        try:
            provisional = dict(org=self.org, initializing=True)
            active = dict(org=self.org)
            if initial:
                private_dir(self.root)
            require(self.root.is_dir(), 'falta autoridad')
            with lock(self.root / 'org.lock'):
                if initial:
                    if self.file.exists():
                        book = self.load()
                        require(book['revision'] == 1 and canonical(read(self.marker)) in
                                (canonical(active), canonical(provisional)),
                                'autoridad ya inicializada')
                    else:
                        require(not self.head.exists() and (not self.marker.exists() or
                                canonical(read(self.marker)) == canonical(provisional))
                                and (not self.intent.exists() or read(self.intent)['before'] is None),
                                'restaurar autoridad anterior')
                        book = new_book(self.org)
                else:
                    book = self.load()
                    marker = read(self.marker)
                    require(marker == active or
                            (publishing and book['revision'] == 1 and
                             canonical(marker) == canonical(provisional)),
                            'completar inicialización')
                before, revision, denied = deepcopy(book['expansions']), book['revision'], None
                try:
                    yield book
                except (Denied,) + INVALID as exc:
                    denied = exc
                # Salir sin asentar no vuelve a abrir el primer exceso ya observado. Publicar lo asienta o nada.
                # `commit` sube la revisión antes de escribir: a medias, manda su recuperación.
                if not publishing and book['revision'] == revision and book['expansions'] != before:
                    self.keep(book)
                if denied:
                    raise denied
        except INVALID as exc:
            raise Denied('libro o comprobante no disponible') from exc

    def keep(self, book, block=False):
        """Guarda lo que Boat mostró de las expansiones ya asentadas: ni añade, ni borra, ni toca lo demás."""
        stored = self.load()
        seen = {key: book['expansions'].get(key, item) for key, item in stored['expansions'].items()}
        block = block and not stored.get('blocked')
        if block or seen != stored['expansions']:
            stored['expansions'] = seen
            if block:
                stored['blocked'] = True
            self.commit(stored)

    def sample(self):
        try:
            data = read(self.proof)
            limits = self.pool.boat.limits()
            observed, _ = self.pool.boat.org_inventory(max_pages=10)
            return data, limits, list(observed)
        except INVALID as exc:
            raise Denied('faltan límites o comprobante') from exc

    def stored(self):
        return read(self.proof)

    def validate(self, book, sample, *, publish=False, info=None):
        data, limits, observed = sample
        now = self.pool.now()
        generation = self.installation()
        # Una publicación en curso cambia el comprobante antes que el libro. Para
        # quien lee es otro corte, no una inconsistencia: se niega sin bloquear.
        if digest(self.stored()) != digest(data):
            raise Moved('cambió el corte')
        require(data['instalacion'] == generation and data['config'] == self.config)
        if publish:
            require(amount(data['revision']) == book['revision'], 'recalcular sobre revisión actual')
            require(amount(data['corte']) > book['cutoff'], 'corte regresivo')
        else:
            require(book['generation'] == generation, 'conciliación pendiente')
            if book['proof'] != digest(data):
                raise Moved('corte sin asentar')
        # Conciliar suelta expansiones de una VM parada: se apuntan antes, para acreditar esa parada.
        opened = list(book['expansions'].values())
        check_guarantees(data, self.pool.vms)
        accounts = self.settle_expansions(book, data, observed, publish=publish)
        if info and info['id'] in accounts.limits and billing(info['state']):
            check_deadline(info, data['sesiones'].get(info['id']), accounts.limits[info['id']])
        charges, args = check_cut(data, self.org, limits, self.pool.thresholds, now, book['charges'], accounts.seconds)
        ours = {row['id'] for row in data['garantias'].values()}
        ours |= {key for key, row in data['sesiones'].items() if row.get('nombre') in self.pool.vms}
        live = physical_inventory(data, observed, None if publish else accounts.limits,
                                  now=None if publish else now, ours=ours)
        for key, row in data['sesiones'].items():
            # Una VM sin plazo se proyecta hasta donde puede llegar una expansión de este corte.
            if row.get('sin_plazo') is True:
                need = amount(data['vigente_hasta']) + HORIZON + amount(row['cola_s'])
                require(amount(row['fin']) >= need,
                        f'VM sin plazo {key} ({row["nombre"]}) proyectada hasta {row["fin"]}, antes del horizonte '
                        f'de expansión {need} (vigente_hasta + HORIZON {HORIZON} s + cola_s)')
        if publish:
            check_reading(data, now, book)
            self.apply_releases(book)
            book.update(charges=charges, cutoff=data['corte'], generation=generation,
                        proof=digest(data), policy=digest(data['politica']), blocked=False)
            self.check_renewals(book, data, accounts.limits)
            self.extend_late_stops(book, data, observed, opened)
            seen = {vm['id'] for vm in observed if condition(vm['state']) == 'vivo'}
            reconcile(book, data, args, live, seen, now)
            prune(book, data['corte'], observed)
        accounts.gone = data['sesiones'].keys() - {s.vm for s in live.values()}
        return accounts

    def check_renewals(self, book, data, covered):
        """Una VM del pool alarga su sesión sólo con una expansión del libro que lo explique.

        El primer corte de un arranque tampoco acredita más plazo que el de su expansión.
        """
        pool_vms = {item['id'] for item in data['garantias'].values()}
        for key, row in data['sesiones'].items():
            old = book['sessions'].get(digest([key, row['generacion']]))
            ours = key in pool_vms or row.get('nombre') in self.pool.vms
            if ours and (row['fin'] > old['end'] if old else key in covered):
                require(covered.get(key, 0) >= row['servicio_hasta'], 'plazo alargado sin expansión del libro')

    def extend_late_stops(self, book, data, observed, opened):
        """Alarga hasta su parada la sesión de una VM del pool que Boat apagó después de su fin acreditado.

        Es gasto ya hecho, no un plazo nuevo. Exige la parada que Boat muestra ahora, la identidad de la sesión
        y un `archiveAfter` nulo o acreditado: el fin de la sesión menos su cola, el de una expansión respondida,
        o uno que una pendiente explique, con la parada dentro de él y su cola. Una renovación aplicada tarde puede
        haber gastado más que su reserva, pero Boat ya lo cobró: el corte lo asienta entero, y rechazarlo dejaría
        el pool sin cortes. Ni confirma la pendiente ni suelta su reserva.
        """
        def explains(item, after, through):
            if item['state'] == 'respondida':
                return item['hasta'] == after
            return through <= after + item['cola_s'] and (
                item['hasta'] == after or renewed(item, after, through) or item['action'] == 'resume'
                and plausible(item, after, through) and after <= account(item, None).limit)

        vms = {vm.get('id'): vm for vm in observed}
        for row in data['liquidaciones']:
            session = book['sessions'].get(row['session'])
            if not session or row['closed'] is not True or amount(row['through']) <= session['end']:
                continue
            identity, vm = book['inventory'][row['session']], vms.get(session['vm'], {})
            name = identity['nombre']
            subject = f'{name} ({session["vm"]}) paró después de su fin acreditado y '
            require(name in self.pool.vms, subject + 'no es del pool')
            guarantee = data['garantias'].get(name)
            require(guarantee, subject + 'está sin garantía declarada: falta la cola que acredita su plazo')
            after = boat_deadline(vm)
            try:
                factor = same_factor(vm.get('billingMultiplier', session['factor']), session['factor'])
            except INVALID:
                factor = False
            checks = (
                (not billing(vm.get('state')), 'estado'),
                (vm.get('stoppedAt') and stopped_at(vm) == row['through'], 'stoppedAt'),
                (vm.get('name') == name, 'nombre'),
                (vm.get('createdAt') == identity['creada'], 'createdAt'),
                (vm.get('type', identity['tipo']) == identity['tipo'], 'tipo'),
                (factor, 'multiplicador'),
                (vm.get('archiveAfter') is None or after == session['end'] - amount(guarantee['cola_s'])
                 or after is not None and any(i['vm'] == session['vm'] and explains(i, after, row['through'])
                                              for i in opened), 'archiveAfter'),
            )
            for ok, field in checks:
                require(ok, f'{subject}no cuadra: {field}')
            session['end'] = row['through']

    @staticmethod
    def terms(item, data):
        """Completa los términos ausentes en los libros v2 anteriores, sólo si explican su importe."""
        guarantee = data['garantias'].get(item['name'])
        require(guarantee and guarantee['id'] == item['vm']
                and guarantee['cola_s'] == item.get('cola_s'), 'garantía de expansión incompatible')
        if 'factor' not in item or 'rate' not in item:
            terms = dict(factor=guarantee['factor'], rate=amount(data['limites']['creditSecondsPerDollar']))
            a = account(dict(item, **terms), None)
            require(a.total_seconds >= item['seconds'] and a.total_micro >= item['micro'],
                    'importe de expansión sin acreditar')
            item.update(terms)
        require(same_factor(guarantee['factor'], item['factor']), 'factor de expansión incompatible')
        return guarantee

    @staticmethod
    def observe(items, after, first, now):
        """Atribuye un efecto a lo sumo a una petición. El reloj nunca renueva su autorización."""
        # Una respuesta ya identificada prima sobre la inferencia. Para
        # reenvíos, preferir el arranque más reciente que ya pague ese plazo.
        ordered = sorted(items, key=lambda i: i['creada'], reverse=True)
        matches = [i for i in ordered if i['hasta'] == after]
        if any(i['state'] == 'respondida' for i in matches):
            return
        if not matches:
            renewals = [i for i in ordered if renewed(i, after, now)]
            # La que Boat ya contestó sin fecha va antes que el crecimiento de un arranque.
            matches = [i for i in renewals if i['respondida'] is not None]
        if not matches:
            matches = [i for i in ordered if i['action'] == 'resume' and after <= account(i, None).limit]
        if not matches:
            matches = renewals
            if first and not matches:
                # Un solo exceso tardío antes de la primera sesión. Una
                # respuesta inicial no desplaza el límite ordinario.
                matches = [i for i in ordered if i['action'] == 'resume' and plausible(i, after, now)
                           and ('conteo_s' not in i or (i['hasta'] or 0) <= i['creada'] + i['ttl'] + i['conteo_s'])]
                if matches:
                    matches[0].setdefault('conteo_s', 0)
        if not matches:
            return
        item = matches[0]
        if len(matches) > 1 and not item['respondida']:
            # Sin atribución única siguen pendientes. Si ninguno paga el
            # plazo, el inventario pedirá otro corte.
            return
        item['hasta'] = max(item['hasta'] or 0, after)
        if item['respondida'] is not None or 'muerto' in item:
            item.update(state='respondida', respondida=item['respondida'] or int(now))

    def settle_expansions(self, book, data, observed, *, publish=False, only=None):
        """Concilia cada VM antes de sumar sus obligaciones independientes y tomar su mayor plazo."""
        now = self.pool.now()
        vms = {vm.get('id'): vm for vm in observed}
        expansions = book['expansions']
        groups = {}
        for key, item in list(expansions.items()):
            identifier = item['vm']
            if only is not None and identifier != only:
                continue
            vm = vms.get(identifier)
            if item['state'] == 'pendiente':
                if item['host'] == self.pool.host and not pid_alive(item['pid']):
                    dead = item.setdefault('muerto', int(now))
                    expires = dead + APPLY_MARGIN + item['ttl'] + item.get('cola_s', 86400)
                    if publish and (vm is None or (now >= expires and
                            (vm.get('state') in STOPPED or identifier in data['sesiones'] and not item['hasta']))):
                        del expansions[key]
                        continue
            elif publish and (vm is None or (vm.get('state') in STOPPED and vm.get('stoppedAt')
                    and item['respondida'] <= stopped_at(vm) <= data['corte'])):
                # Entre cortes ni una parada ni una desaparición ha entrado aún en el saldo.
                del expansions[key]
                continue
            guarantee = self.terms(item, data)
            if vm:
                require(vm.get('name') == item['name'] and vm.get('type', guarantee['tipo']) == guarantee['tipo']
                        and same_factor(vm.get('billingMultiplier', item['factor']), item['factor']),
                        'identidad de expansión incompatible')
            groups.setdefault(identifier, {})[key] = item

        require(len(vms) == len(observed), 'VM duplicada en el inventario')
        result = Accounts({})
        for identifier, group in groups.items():
            vm, row = vms.get(identifier), data['sesiones'].get(identifier)
            items = group.values()
            old = [s for key, s in book['sessions'].items() if s['vm'] == identifier
                   and not book['settled'].get(key, {}).get('closed')]
            if row:
                own = self.pool.vms[row['nombre']]
                require((not old and publish or len(old) == 1 and old[0]['generation'] == row['generacion']
                         and old[0]['start'] == row['inicio'])
                        and own.repo == row['repo'] and own.tipo == row['tipo']
                        and all(i['name'] == row['nombre'] and same_factor(i['factor'], row['factor'])
                                and i['cola_s'] == row['cola_s'] for i in items),
                        'sesión de expansión incompatible')
            live = vm and billing(vm.get('state'))
            after = boat_deadline(vm) if live else None
            if after is not None:
                self.observe(items, after, not old, now)
            # Un plazo que ninguna paga no prueba que al arranque le sobre margen.
            explained = after is not None and any(after <= account(i, None).limit for i in items)
            # Las respondidas de una sesión comparten plazo: cada una paga sólo lo que excede a las anteriores.
            paid = row
            for key, item in sorted(group.items(), key=lambda pair: pair[1]['creada']):
                if after is not None and vm['state'] in READY and item['state'] == 'respondida':
                    if explained and item.get('conteo_s') and int(now) > item['creada'] + item['conteo_s']:
                        item['conteo_s'] = 0
                    # Un PATCH posterior no paga el prefijo, el arranque ni el margen de esta expansión.
                    if (row and account(item, row).seconds == 0
                            and any(other['state'] == 'respondida' and other['creada'] > item['creada']
                                    and other['creada'] >= item['respondida'] and other['hasta'] == after
                                    for other in items)):
                        del expansions[key]
                        continue
                paid = result.add(item, paid)
            if live and not publish:
                # Mientras arranca sin fila ni fecha conserva íntegra la reserva.
                # La propia VM seguirá necesitando un corte para recibir servicio.
                if after is None and not row and any(
                        i['action'] == 'resume' and int(now) <= i['creada'] + RECOUNT for i in items):
                    continue
                check_deadline(vm, row, result.limits[identifier])
        return result

    def expansion(self, vm, action, ttl):
        """Reserva el peor caso de un POST/PATCH con TTL relativo antes de enviarlo."""
        if type(ttl) is not int or not 0 < ttl <= TTL_MAX:
            raise Denied(f'TTL {ttl} por encima del máximo de {TTL_MAX} s')
        require(action in ('resume', 'renew'))
        sample = self.sample()
        with self.transaction() as book:
            require(not book.get('blocked'), 'conciliación pendiente')
            open_ = self.validate(book, sample)
            data, limits, observed = sample
            info, = [item for item in observed if item.get('id') == vm.id and item.get('name') == vm.name]
            guarantee = data['garantias'].get(vm.name)
            require(isinstance(guarantee, dict) and guarantee['id'] == vm.id and guarantee['tipo'] == vm.tipo
                    and info.get('type', vm.tipo) == vm.tipo
                    and same_factor(info.get('billingMultiplier', guarantee['factor']), guarantee['factor']),
                    'VM sin garantía de expansión')
            require(info.get('state') in (READY if action == 'renew' else STOPPED), 'estado sin expansión')
            self.require_no_stop(book, vm.id)
            tail = amount(guarantee['cola_s'])
            recount = RECOUNT if action == 'resume' else 0
            rate = budget.seconds(limits['creditSecondsPerDollar'])
            starts = int(action == 'resume')
            if starts:
                # Los arranques son volátiles entre cortes: el de este POST se mide con lo vivo.
                require(quantity(limits.get('nextStartDollars', 0)) == 0, 'arranque con coste en Boat')
            now = int(self.pool.now())
            # Ninguna expansión pasa del fin acreditado de una VM sin plazo: después
            # de él, el gasto de esa VM no está en la proyección (defensa del horizonte).
            reach = now + EXPANSION_WINDOW + APPLY_MARGIN + recount + ttl + tail
            for key, row in data['sesiones'].items():
                if row.get('sin_plazo') is True:
                    require(reach <= row['fin'],
                            f'expansión de {vm.name} hasta {reach} pasa del fin acreditado {row["fin"]} '
                            f'de la VM sin plazo {key} ({row["nombre"]})')
            item = dict(vm=vm.id, name=vm.name, action=action, ttl=ttl, cola_s=tail, factor=guarantee['factor'],
                        rate=rate, starts=starts, conteo_s=recount, creada=now, plazo=now + EXPANSION_WINDOW,
                        host=self.pool.host, pid=os.getpid(), state='pendiente', respondida=None, hasta=None)
            if action == 'renew':
                item['anterior'] = check_deadline(info, data['sesiones'].get(vm.id), open_.limits.get(vm.id, 0))
            candidate = account(item, None)
            projection = book['projection']
            free = min(map(int, projection['cycles'].values())) - open_.seconds
            cap = min(projection['months'].values()) - open_.micro
            live_starts = amount(limits['starts']['day']['remaining']) - amount(self.pool.thresholds['reserva_arranques'])
            launches = min(projection['starts'], live_starts) - open_.starts
            for available, need, reason in ((free, candidate.seconds, 'crédito incluido'),
                                            (cap, candidate.micro, 'tope mensual'),
                                            (launches, candidate.starts, 'arranques')):
                if available < need:
                    raise Denied('reserva insuficiente: ' + reason)
            key = uuid4().hex
            book['expansions'][key] = dict(item, seconds=candidate.total_seconds, micro=candidate.total_micro)
            self.commit(book)
            return Expansion(self, key, now + EXPANSION_WINDOW)

    def forget(self, key):
        with self.transaction() as book:
            if book['expansions'].pop(key, None):
                self.commit(book)

    def answered(self, key, result):
        sandbox = result.get('sandbox', result) if isinstance(result, dict) else {}
        with self.transaction() as book:
            item = book['expansions'].get(key)
            if not item or item['state'] != 'pendiente':
                return
            item['respondida'] = int(self.pool.now())
            after = boat_deadline(sandbox)
            if after is not None:
                if 'factor' not in item or 'rate' not in item:
                    self.terms(item, read(self.proof))
                item.update(state='respondida', hasta=max(item['hasta'] or 0, after))
                a = account(item, None)
                item.update(seconds=a.total_seconds, micro=a.total_micro)
            self.commit(book)

    def publish(self, initial):
        sample = self.sample()
        with self.transaction(initial=initial, publishing=True) as book:
            deficit = None
            if initial and book['revision']:
                self.validate(book, sample)
            else:
                try:
                    self.validate(book, sample, publish=True)
                except Deficit as error:
                    # También en el primer corte la sesión ya cuesta. Antes
                    # de devolver 75, publicar la deuda con las mismas marcas.
                    book.update(blocked=True, projection=None)
                    deficit = error
                if initial:
                    atomic_json(self.marker, dict(org=self.org, initializing=True))
                elif read(self.marker).get('initializing'):
                    # La revisión 1 ya está íntegra. Si cae antes del commit
                    # siguiente, queda la vía ordinaria sobre esa revisión.
                    atomic_json(self.marker, dict(org=self.org))
                self.commit(book)
                self.record_covered(book)
            if initial:
                atomic_json(self.marker, dict(org=self.org))
            if deficit:
                raise deficit
            # Repetir el inicio puede completar la marca, nunca abrir saldo.
            require(not book['blocked'], 'conciliación pendiente')
            return dict(revision=book['revision'], **book['projection'])

    def record_covered(self, book):
        """Deja en el diario del pool lo que unas VM no exigidas pudieron tapar en el corte ya asentado."""
        covered = book['cycle']['lectura'].get('tapado')
        if covered:
            try:
                self.pool.record('baja_tapada', corte=book['cutoff'], **covered)
            except INVALID as error:
                message = f'corte {book["cutoff"]} publicado sin su evento baja_tapada {covered}: {error}'
                print('boat-pool: ' + message, file=sys.stderr)
                with suppress(*INVALID):
                    self.pool.deliver_notice(message)

    def released(self, op):
        marker = self.pool.state / 'vms' / op['vm'] / 'sueltos' / (op['lease']['arriendo'] + '.json')
        return (op['state'] == 'released' or marker.exists()
                or (self.root / 'released' / marker.name).exists())

    def release_unknown(self, token):
        # Sin ninguna proyección no se conoce ni la VM. No confirmar una
        # liberación que podría deshacerse al restituir el libro.
        if self.marker.exists():
            require(self.root.is_dir(), 'restaurar autoridad')
            atomic_json(private_dir(self.root / 'released') / (token + '.json'), True)

    def apply_releases(self, book):
        for op in book['operations'].values():
            if self.released(op):
                op['state'] = 'released'

    def occupancy(self, vm):
        if not self.marker.exists() and not self.file.exists():
            require(not self.head.exists() and not self.intent.exists(), 'falta libro')
            return {}
        with self.transaction() as book:
            self.installation()
            return {op['lease']['arriendo']: op['lease'] for op in book['operations'].values()
                    if (op['vm'] == vm.name or op['id'] == vm.id) and not self.released(op)
                    and epoch(op['lease']['vence']) > self.pool.now()}

    def before_stop(self, vm, operation):
        if not self.marker.exists() and not self.file.exists():
            require(not self.root.exists(), 'conciliar ocupación antes del apagado')
            return
        info = self.pool.sandbox_info(vm)
        with self.transaction() as book:
            self.installation()
            data = read(self.proof)
            require(digest(data) == book['proof'] and data['config'] == self.config,
                    'identidad de apagado sin acreditar')
            row = data['sesiones'][vm.id]
            covered = self.settle_expansions(book, data, [info], only=vm.id).limits
            live = physical_inventory(dict(corte=data['corte'], sesiones={vm.id: row}, externos={}), [info],
                                      covered, now=self.pool.now(), ours={vm.id})
            after = boat_deadline(info)
            require(row['repo'] == vm.repo and row['tipo'] == vm.tipo
                    and after is not None and self.pool.now() < after,
                    'registro de apagado incompatible')
            for op in book['operations'].values():
                if op['vm'] == vm.name or op['id'] == vm.id:
                    require(self.released(op) or epoch(op['lease']['vence']) <= self.pool.now(),
                            'arriendo vivo')
            self.require_no_stop(book, vm.id)
            for key, session in book['sessions'].items():
                if session['vm'] == vm.id and not book['settled'].get(key, {}).get('closed'):
                    require(key in live and asdict(live[key]) == session, 'generación de apagado incompatible')
                    effect = Effect(key, 'stop', session['end'], 'incierto', operation['id'])
                    book['effects'][operation['id']] = asdict(effect)
                    self.commit(book)
                    return
            raise Denied('conciliar sesión antes del apagado')

    @staticmethod
    def require_no_stop(book, identifier):
        require(not any(e['state'] == 'incierto' and e['action'] == 'stop'
                        and book['sessions'][e['session']]['vm'] == identifier
                        for e in book['effects'].values()), 'apagado pendiente de cierre')

    def repair_shadows(self, vm):
        # Sólo bajo el candado de VM. El libro confirma también latidos no proyectados.
        confirmed = self.occupancy(vm)
        shadows = {}
        vm.include_grant(shadows)
        vm.finish_lease_change()
        for token, lease in confirmed.items():
            path = vm.lease_path(token)
            if not path.exists():
                if token in shadows:
                    vm.change_lease('concedido', epoch(lease['desde']), lease)
                else:
                    atomic_json(path, lease)
            elif read(path) != lease:
                atomic_json(path, lease)
        for shadow in shadows.values():
            vm.clear_grant(shadow)
        for token, lease in vm.lease_files():
            if ((vm.path / 'sueltos' / (token + '.json')).exists()
                    or (self.root / 'released' / (token + '.json')).exists()):
                vm.change_lease('soltado', self.pool.now(), lease)

    def reserve(self, vm, info, action, duration=0, request=None):
        sample = self.sample()
        with self.transaction() as book:
            try:
                require(not book.get('blocked'), 'conciliación pendiente')
                accounts = self.validate(book, sample, info=info)
                covered = accounts.limits
                data = sample[0]
                if action == 'vigilar' and info['state'] in STOPPED:
                    require(vm.id not in data['sesiones'], 'estado de archivo contradictorio')
                    return False
                if vm.id not in data['sesiones'] and vm.id in covered:
                    raise Refresh('VM encendida por una expansión posterior al corte')
                if info['state'] not in READY:
                    raise Refresh('VM en transición')
                bound = data['sesiones'][vm.id]
                s = Session(vm.id, bound['generacion'], bound['inicio'], bound['fin'], bound['factor'])
                deadline = amount(bound['servicio_hasta'])
                after = check_deadline(info, bound, covered.get(vm.id, 0))
                require(bound['tipo'] == vm.tipo == info.get('type', vm.tipo)
                        and same_factor(info.get('billingMultiplier', s.factor), s.factor)
                        and bound['nombre'] == vm.name
                        and bound['creada'] == info['createdAt'] and bound['repo'] == vm.repo
                        and s.start <= self.pool.now() and deadline <= s.end
                        and info['state'] in ('ready', 'idle', 'running')
                        and bound['sin_pendientes'] is True, 'sesión sin garantía')
                require(amount(bound['cola_s']) + deadline <= s.end)
                proof = budget.identifier(bound['prueba'])
                overdue = {raw['vm'] for key, raw in book['sessions'].items()
                           if raw['end'] <= self.pool.now() and not book['settled'].get(key, {}).get('closed')}
                # Una ajena que terminó dentro de su plazo ya está contada entera; la cierra el corte siguiente.
                overdue -= accounts.gone
                if overdue and overdue <= covered.keys():
                    raise Refresh('sesión renovada después del corte')
                require(not overdue, 'cierre pendiente')
                require(not book['settled'].get(s.key, {}).get('closed'))
                require(book['sessions'][s.key] == asdict(s))
                pending = vm.read_power_operation()
                require(not pending or pending['accion'] != 'stop', 'apagado sin confirmar')
            except Refresh:
                raise
            except (Denied,) + INVALID:
                self.keep(book, block=book['generation'] == self.installation())
                raise
            if self.pool.now() + duration >= deadline:
                if after > deadline:
                    raise Refresh('plazo renovado después del corte')
                raise Denied('plazo sin cubrir')
            self.require_no_stop(book, vm.id)
            if request:
                self.bind(book, request, s.key)
            effect = Effect(s.key, action, deadline, 'cubierto', proof)
            book['effects'][digest([s.key, action])] = asdict(effect)
            self.commit(book)
            return s.key, deadline, book['proof']

    @staticmethod
    def bind(book, req, session):
        """Financiar fija el cuerpo de la corrida. La sesión sólo la fija una concesión.

        Hasta entonces `session` es la última financiada, y otra VM puede sustituirla: el pedido
        que cede su plaza no queda atado a ella ni descubre el rechazo tras encender la siguiente.
        """
        require(req.key not in book['operations'], 'recuperar corrida existente')
        current = book['requests'].get(req.key)
        require(current is None or current['body'] == req.body, 'corrida con cuerpo distinto')
        book['requests'][req.key] = dict(body=req.body, session=session)

    def check_generation(self, book, op):
        require(self.installation() == book['generation'])
        data = read(self.proof)
        if digest(data) != book['proof']:
            raise Moved('corte sin asentar')
        row = data['sesiones'][op['id']]
        require(op['session'] == digest([op['id'], row['generacion']])
                and not book['settled'].get(op['session'], {}).get('closed'), 'generación sin acreditar')
        self.require_no_stop(book, op['id'])

    def request(self, args):
        return Request.of(self.org, args, self.pool.vms.values())

    def recover(self, args):
        if not self.root.exists():
            return None
        req = self.request(args)
        with self.transaction() as book:
            binding = book['requests'].get(req.key)
            if binding:
                require(binding['body'] == req.body, 'corrida con cuerpo distinto')
            op = book['operations'].get(req.key)
            if not op:
                return None
            if self.released(op):
                raise Unavailable('sin_lugar', 'arriendo soltado. Esperar otra corrida acreditada')
            self.check_generation(book, op)
            require(req.body == op['body'], 'corrida con cuerpo distinto')
            require(op['state'] == 'granted' and epoch(op['lease']['vence']) > self.pool.now(),
                    'arriendo cerrado. Acreditar otra corrida')
            return op

    def grant(self, vm, args, lease, funding):
        key, limit, proof = funding
        req = self.request(args)
        with self.transaction() as book:
            self.bind(book, req, key)
            self.require_no_stop(book, vm.id)
            require(book['generation'] == self.installation() and not book['blocked'])
            data = read(self.proof)
            if not proof == book['proof'] == digest(data):
                raise Moved('cambió el corte')
            require(utc(int(self.pool.now())).date() == utc(book['cutoff']).date())
            require(data['corte'] <= self.pool.now() < min(data['vigente_hasta'], book['cycle']['hasta']))
            require(self.pool.now() < epoch(lease['vence']) <= limit, 'plazo sin cubrir')
            book['operations'][req.key] = dict(body=req.body, session=key, lease=lease,
                                                vm=vm.name, id=vm.id, state='granted', limit=limit)
            # La sombra ocupa lugar incluso si se pierde el libro antes de la proyección.
            vm.shadow(lease)
            self.commit(book)

    def update(self, vm, lease, release):
        key = digest([self.org, lease['repo'], lease['corrida']])
        with self.transaction() as book:
            op = book['operations'].get(key)
            if not op or op['lease']['arriendo'] != lease['arriendo']:
                return False
            require(book['generation'] == self.installation())
            if release:
                op['state'] = 'released'
            else:
                self.check_generation(book, op)
                require(not self.released(op), 'arriendo soltado')
                if (op['id'] != vm.id or op['state'] != 'granted'
                        or epoch(op['lease']['vence']) <= self.pool.now()
                        or epoch(lease['vence']) > op['limit']):
                    return False
                op['lease'] = lease
                vm.shadow(lease)
            self.commit(book)
            return True
