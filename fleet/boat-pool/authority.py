"""Último candado del pool. Sólo transacciones locales, nunca transporte."""
from contextlib import contextmanager
from dataclasses import asdict, dataclass, replace
from fractions import Fraction
from hashlib import sha256
import json
import math
import os
from pathlib import Path
from uuid import uuid4

import budget
from admission import MICRO, Deficit, Denied, Moved, Refresh, Session, Settlement, amount, canonical, check_cut, digest
from admission import billing, month, multiplier, physical_inventory, project, quantity, require, same_factor
from admission import separate_external, utc, weighted
from pool import READY, STOPPED, TOKEN, TTL_MAX, Unavailable, atomic_json, epoch, lock, pid_alive, private_dir
from pool import remove

FILES = ('boat-pool', 'boat_api.py', 'budget.py', 'pool.py', 'admission.py', 'authority.py', 'cobertura.py')
INVALID = budget.INVALID + (AttributeError, IndexError)
VERSION = 2
# Plazo local entre reservar una expansión y enviarla. Se comprueba justo antes del envío.
EXPANSION_WINDOW = 60
# Lo liquidado, cerrado o soltado hace más de esto se resume en `pruned`.
RETENTION = 6 * 3600
# Cotas de la garantía de expansión. El peor caso de una petición es
# FACTOR_MAX × (TTL_MAX + COLA_MAX) segundos ponderados.
COLA_MAX = 600
FACTOR_MAX = 4
# Lo que Boat puede tardar en aplicar una petición ya enviada. Una reserva
# pendiente de un emisor muerto sigue contada este margen más su TTL y su cola.
APPLY_MARGIN = 600
# Lo más lejos que llega, desde el fin de un corte, el gasto de una expansión
# concedida bajo ese corte: plazo local de envío, margen de aplicación, TTL y
# cola. Una VM sin plazo se proyecta al menos hasta vigente_hasta + HORIZON,
# para que ninguna expansión cuente con crédito que esa VM ya gasta.
HORIZON = EXPANSION_WINDOW + APPLY_MARGIN + TTL_MAX + COLA_MAX


def roots():
    """Raíces de configuración y de estado: XDG si está definido, como el resto del pool."""
    home = Path.home()
    config = Path(os.environ.get('XDG_CONFIG_HOME') or home / '.config').resolve() / 'boat-pool'
    state = Path(os.environ.get('XDG_STATE_HOME') or home / '.local/state').resolve() / 'boat-authority'
    return config, state


def boat_end(vm, field):
    """Plazo o parada de Boat (`archiveAfter`, `stoppedAt`) en segundo entero, hacia arriba."""
    return budget.boat_second(vm[field], True)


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


def check_reading(cut, now):
    """Los instantes locales (ms) entre los que Boat contestó el saldo del corte. Sin ellos no hay cruce."""
    reading = cut.get('lectura')
    begin, end = (reading.get('desde_ms'), reading.get('hasta_ms')) if isinstance(reading, dict) else (None, None)
    require(type(begin) is int and type(end) is int and isinstance(reading.get('paradas'), dict),
            'corte sin los instantes de la lectura del saldo')
    require(0 < begin <= end, f'lectura del saldo invertida: empieza en {begin} ms y termina en {end} ms')
    # `corte` es el segundo truncado: la lectura puede caer dentro de él.
    require(end <= (amount(cut['corte']) + 1) * 1000,
            f'lectura del saldo posterior al corte: termina en {end} ms, corte {cut["corte"]}')
    require(end <= math.ceil(now * 1000), f'lectura del saldo en el futuro: termina en {end} ms, ahora {now}')


def closing(cut, item, session, previous):
    """Último instante (ms) en que consta que gastaba una sesión que este corte cierra. None: no se sabe.

    `through` redondea la parada hacia arriba para cobrar. Exigir ese redondeo pediría gasto que no existió.
    """
    require(item.session in cut['lectura']['paradas'], f'cierre de {item.session[:12]} sin el instante de su parada')
    stop = cut['lectura']['paradas'][item.session]
    if stop is None:
        # Boat ya no lista la VM: el cierre repite lo ya liquidado.
        require(item.through == (previous['through'] if previous else session.start),
                f'cierre de {item.session[:12]} sin parada conocida')
        return None
    require((item.through - 1) * 1000 < amount(stop) <= item.through * 1000,
            f'parada de {item.session[:12]} en {stop} ms distinta de su cierre {item.through}')
    return stop


def spent(sessions, known, closed, before, reading):
    """Segundos ponderados que las sesiones conocidas gastaron con seguridad entre dos lecturas del saldo.

    Va desde que terminó la lectura anterior hasta que empezó la nueva. Lo que cae entre una lectura y su
    corte queda para el cruce siguiente. `closed` da la parada de cada sesión cerrada en este corte.
    """
    total = Fraction(0)
    for key in known:
        since = max(before['hasta_ms'], sessions[key].start * 1000, before['nuevas'].get(key, 0))
        until = reading['desde_ms']
        if key in closed:
            stop = closed[key]
            if stop is None:
                continue
            until = min(until, stop)
        # El factor exacto: el de cobro redondea hacia arriba.
        total += max(0, until - since) * Fraction(repr(sessions[key].factor))
    return math.floor(total / 1000)


def cross(old, current, demanded, begin, end):
    fall = old['saldo'] - current['saldo']
    require(demanded <= fall,
            f'cruce de saldo incompatible: el saldo bajó {fall} s (de {old["saldo"]} a {current["saldo"]}) y las '
            f'sesiones conocidas gastaron al menos {demanded} s entre {begin} y {end}; faltan {demanded - fall} s')


def reconcile(book, cut, budget_args, live):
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
    reading = cut['lectura']
    old = book.get('cycle')
    before = old.get('lectura') if old else None
    # Cerradas en el corte anterior: les queda por exigir lo gastado entre aquella lectura y su parada.
    closed = {key: None for key, row in book['settled'].items() if row['closed']}
    closed.update(before['paradas'] if before else {})
    stops = {}
    total, incorporated = Fraction(0), 0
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
        through = item.through * 1000
        if item.closed and not (previous and previous['closed']):
            stops[item.session] = closing(cut, item, session, previous)
            through = stops[item.session] or through
        total += Fraction(max(0, min(through, reading['desde_ms']) - start * 1000), 1000) * Fraction(
            repr(session.factor))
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
    if old and old['desde'] == current['desde']:
        require(old['hasta'] == current['hasta'],
                f'cruce de saldo incompatible: el ciclo terminaba en {old["hasta"]} y ahora en {current["hasta"]}')
        if before:
            begin, end = before['hasta_ms'], reading['desde_ms']
            require(begin <= end, f'lectura del saldo anterior a la del corte previo: {end} ms y {begin} ms')
            cross(old, current, spent(sessions, known, {**closed, **stops}, before, reading),
                  begin / 1000, end / 1000)
        else:
            # Libro de una versión sin instantes de lectura: sólo se pueden comparar los cortes.
            begin = max((row['through'] for row in book['settled'].values()), default=current['desde'])
            cross(old, current, incorporated, begin, cut['corte'])
    elif old:
        require(old['hasta'] <= current['desde'], 'ciclos solapados')
    # Dentro de `cycle`, que cada corte reemplaza entero: una versión anterior no deja instantes viejos en el libro.
    # De una sesión nueva sólo consta que vivía al cortar, y `corte` trunca el segundo.
    current['lectura'] = dict(desde_ms=reading['desde_ms'], hasta_ms=reading['hasta_ms'], paradas=stops,
                              nuevas={key: (cut['corte'] + 1) * 1000 for key in live if key not in known})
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
                yield book
        except INVALID as exc:
            raise Denied('libro o comprobante no disponible') from exc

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

    def validate(self, book, sample, *, publish=False):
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
        self.settle_expansions(book, observed)
        reserved = sum(e['seconds'] for e in self.unabsorbed(book, data))
        charges, args = check_cut(data, self.org, limits, self.pool.thresholds, now, book['charges'], reserved)
        check_guarantees(data, self.pool.vms)
        ours = {row['id'] for row in data['garantias'].values()}
        ours |= {key for key, row in data['sesiones'].items() if row.get('nombre') in self.pool.vms}
        live = physical_inventory(data, observed, None if publish else self.covered(book),
                                  between=not publish, ours=ours)
        for key, row in data['sesiones'].items():
            # Una VM sin plazo se proyecta hasta donde puede llegar una expansión de este corte.
            if row.get('sin_plazo') is True:
                need = amount(data['vigente_hasta']) + HORIZON + amount(row['cola_s'])
                require(amount(row['fin']) >= need,
                        f'VM sin plazo {key} ({row["nombre"]}) proyectada hasta {row["fin"]}, antes del horizonte '
                        f'de expansión {need} (vigente_hasta + HORIZON {HORIZON} s + cola_s)')
        if publish:
            check_reading(data, now)
            self.apply_releases(book)
            book.update(charges=charges, cutoff=data['corte'], generation=generation,
                        proof=digest(data), policy=digest(data['politica']), blocked=False)
            self.check_renewals(book, data)
            reconcile(book, data, args, live)
            prune(book, data['corte'], observed)
        return data['sesiones'].keys() - {s.vm for s in live.values()}

    def check_renewals(self, book, data):
        """Una VM del pool alarga su sesión sólo con una expansión del libro que lo explique."""
        pool_vms = {item['id'] for item in data['garantias'].values()}
        covered = self.covered(book)
        for key, row in data['sesiones'].items():
            old = book['sessions'].get(digest([key, row['generacion']]))
            ours = key in pool_vms or row.get('nombre') in self.pool.vms
            if ours and old and row['fin'] > old['end']:
                require(covered.get(key, 0) >= row['servicio_hasta'], 'plazo alargado sin expansión del libro')

    @staticmethod
    def unabsorbed(book, data):
        """Reservas abiertas cuyo efecto el corte todavía no proyecta.

        Una respondida cuyo plazo ya está dentro de la sesión del corte sigue
        abierta en el libro, pero su coste ya cuenta en la proyección: restarla
        otra vez sería cobrar dos veces el mismo tramo.
        """
        return [item for item in book['expansions'].values()
                if item['state'] == 'pendiente' or item['vm'] not in data['sesiones']
                or data['sesiones'][item['vm']]['servicio_hasta'] < item['hasta']]

    @staticmethod
    def covered(book):
        """Por VM, el mayor archiveAfter que puede explicar una expansión abierta."""
        result = {}
        for item in book['expansions'].values():
            end = math.inf if item['state'] == 'pendiente' else item['hasta']
            result[item['vm']] = max(result.get(item['vm'], 0), end)
        return result

    def settle_expansions(self, book, observed):
        """Libera una reserva sólo con hechos de Boat: efecto terminado o peor caso que ya no puede ocurrir.

        Una pendiente pasa a respondida cuando Boat muestra su efecto. Si no lo
        muestra, no basta con que su emisor haya muerto: sigue contada hasta que
        pasa el peor caso de una petición enviada, a más tardar, cuando se vio
        muerto el proceso (`muerto`): APPLY_MARGIN para que Boat la aplique, su
        TTL y la cola de su garantía. Un emisor vivo, o de otro host, la
        mantiene abierta. Una VM que Boat ya no lista no puede recibirla.
        """
        vms = {vm.get('id'): vm for vm in observed}
        now = int(self.pool.now())
        expansions = book['expansions']
        for key, item in list(expansions.items()):
            vm = vms.get(item['vm'])
            live = vm is not None and billing(vm.get('state'))
            if item['state'] == 'pendiente':
                if item['host'] != self.pool.host or pid_alive(item['pid']):
                    continue
                after = boat_end(vm, 'archiveAfter') if live and vm.get('archiveAfter') else None
                shown = live and (item['action'] == 'resume' or
                                  (after is not None and after >= item['creada'] + item['ttl']))
                if not shown:
                    dead = item.setdefault('muerto', now)
                    if vm is None or now >= dead + APPLY_MARGIN + item['ttl'] + item.get('cola_s', 86400):
                        del expansions[key]
                    continue
                item.update(state='respondida', respondida=now, hasta=after if after else now + item['ttl'])
            if vm is None or (not live and vm.get('stoppedAt')
                              and boat_end(vm, 'stoppedAt') >= item['respondida']):
                del expansions[key]
        for key, item in list(expansions.items()):
            vm = vms.get(item['vm'])
            if item['state'] != 'respondida' or not vm or vm.get('state') not in READY or not vm.get('archiveAfter'):
                continue
            after = boat_end(vm, 'archiveAfter')
            if any(other['vm'] == item['vm'] and other['state'] == 'respondida'
                   and other['creada'] >= item['respondida'] and other['hasta'] == after
                   for name, other in expansions.items() if name != key):
                del expansions[key]

    def expansion(self, vm, action, ttl):
        """Reserva el peor caso de un POST/PATCH con TTL relativo antes de enviarlo."""
        if type(ttl) is not int or not 0 < ttl <= TTL_MAX:
            raise Denied(f'TTL {ttl} por encima del máximo de {TTL_MAX} s')
        require(action in ('resume', 'renew'))
        sample = self.sample()
        with self.transaction() as book:
            require(not book.get('blocked'), 'conciliación pendiente')
            self.validate(book, sample)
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
            seconds = weighted(ttl + tail, guarantee['factor'])
            rate = budget.seconds(limits['creditSecondsPerDollar'])
            micro = (seconds * MICRO + rate - 1) // rate
            starts = int(action == 'resume')
            if starts:
                # Los arranques son volátiles entre cortes: el de este POST se mide con lo vivo.
                require(quantity(limits.get('nextStartDollars', 0)) == 0, 'arranque con coste en Boat')
            now = int(self.pool.now())
            # Ninguna expansión pasa del fin acreditado de una VM sin plazo: después
            # de él, el gasto de esa VM no está en la proyección (defensa del horizonte).
            reach = now + EXPANSION_WINDOW + APPLY_MARGIN + ttl + tail
            for key, row in data['sesiones'].items():
                if row.get('sin_plazo') is True:
                    require(reach <= row['fin'],
                            f'expansión de {vm.name} hasta {reach} pasa del fin acreditado {row["fin"]} '
                            f'de la VM sin plazo {key} ({row["nombre"]})')
            open_ = self.unabsorbed(book, data)
            projection = book['projection']
            free = min(int(v) for v in projection['cycles'].values()) - sum(e['seconds'] for e in open_)
            cap = min(projection['months'].values()) - sum(e['micro'] for e in open_)
            live_starts = amount(limits['starts']['day']['remaining']) - amount(self.pool.thresholds['reserva_arranques'])
            launches = min(projection['starts'], live_starts) - sum(e['starts'] for e in open_)
            require(free >= seconds, 'reserva insuficiente: crédito incluido')
            require(cap >= micro, 'reserva insuficiente: tope mensual')
            require(launches >= starts, 'reserva insuficiente: arranques')
            key = uuid4().hex
            book['expansions'][key] = dict(
                vm=vm.id, name=vm.name, action=action, ttl=ttl, cola_s=tail, seconds=seconds, micro=micro,
                starts=starts,
                creada=now, plazo=now + EXPANSION_WINDOW, host=self.pool.host, pid=os.getpid(),
                state='pendiente', respondida=None, hasta=None)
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
            now = int(self.pool.now())
            try:
                after = boat_end(sandbox, 'archiveAfter')
            except (KeyError,) + INVALID:
                after = now + item['ttl']
            item.update(state='respondida', respondida=now, hasta=after)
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
            if initial:
                atomic_json(self.marker, dict(org=self.org))
            if deficit:
                raise deficit
            # Repetir el inicio puede completar la marca, nunca abrir saldo.
            require(not book['blocked'], 'conciliación pendiente')
            return dict(revision=book['revision'], **book['projection'])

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
            covered = self.covered(book)
            live = physical_inventory(dict(corte=data['corte'], sesiones={vm.id: row}, externos={}), [info],
                                      covered, between=True, ours={vm.id})
            require(row['repo'] == vm.repo and row['tipo'] == vm.tipo
                    and self.pool.now() < max(row['servicio_hasta'], covered.get(vm.id, 0)),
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
                gone = self.validate(book, sample)
                data = sample[0]
                covered = self.covered(book)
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
                after = boat_end(info, 'archiveAfter')
                require(bound['tipo'] == vm.tipo == info.get('type', vm.tipo)
                        and same_factor(info.get('billingMultiplier', s.factor), s.factor)
                        and bound['nombre'] == vm.name
                        and bound['creada'] == info['createdAt'] and bound['repo'] == vm.repo
                        and s.start <= self.pool.now() and deadline <= s.end
                        and (after == deadline or deadline < after <= covered.get(vm.id, deadline))
                        and info['state'] in ('ready', 'idle', 'running')
                        and bound['sin_pendientes'] is True, 'sesión sin garantía')
                require(amount(bound['cola_s']) + deadline <= s.end)
                proof = budget.identifier(bound['prueba'])
                overdue = {raw['vm'] for key, raw in book['sessions'].items()
                           if raw['end'] <= self.pool.now() and not book['settled'].get(key, {}).get('closed')}
                # Una ajena que terminó dentro de su plazo ya está contada entera; la cierra el corte siguiente.
                overdue -= gone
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
                if book['generation'] == self.installation() and not book.get('blocked'):
                    book['blocked'] = True
                    self.commit(book)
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
