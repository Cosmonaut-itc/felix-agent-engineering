"""Último candado del pool. Sólo transacciones locales, nunca transporte."""
from contextlib import contextmanager
from dataclasses import asdict, dataclass
from hashlib import sha256
import json
import os
from pathlib import Path

import budget
from admission import Deficit, Denied, Session, Settlement, amount, canonical, check_cut, digest, project, require
from admission import physical_inventory, separate_external, utc
from pool import STOPPED, TOKEN, Unavailable, atomic_json, epoch, lock, private_dir, remove

FILES = ('boat-pool', 'boat_api.py', 'budget.py', 'pool.py', 'admission.py', 'authority.py')
INVALID = budget.INVALID + (AttributeError, IndexError)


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


def reconcile(book, cut, budget_args, live):
    sessions = {k: Session(**v) for k, v in book['sessions'].items()}
    for key, session in live.items():
        require(sessions.setdefault(key, session) == session, 'generación modificada')
        row = cut['sesiones'][session.vm]
        identity = {k: row[k] for k in ('nombre', 'repo', 'tipo', 'creada', 'servicio_hasta')}
        require(book['inventory'].setdefault(key, identity) == identity, 'identidad física cambió')
    book['sessions'] = {k: asdict(v) for k, v in sessions.items()}
    settlements = {}
    current, = budget_args['cycles']
    total = incorporated = 0
    for row in cut['liquidaciones']:
        item = Settlement(**row)
        session = sessions[item.session]
        item.check(session, cut['corte'])
        require(item.session not in settlements)
        previous = book['settled'].get(item.session)
        if previous:
            require(row == previous or (not previous['closed'] and item.through >= previous['through']))
        # El prefijo es acumulado desde el encendido. Sólo su intersección
        # con el ciclo figura en el consumo de los límites actuales.
        start = max(session.start, current['desde'])
        total += max(0, item.through - start) * session.factor
        if previous:
            start = max(start, previous['through'])
        incorporated += max(0, item.through - start) * session.factor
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
    require(total <= current['usados'], 'liquidaciones superiores al consumo del ciclo')
    old = book.get('cycle')
    if old and old['desde'] == current['desde']:
        require(old['hasta'] == current['hasta']
                and current['saldo'] + incorporated <= old['saldo'], 'cruce de saldo incompatible')
    elif old:
        require(old['hasta'] <= current['desde'], 'ciclos solapados')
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
    book['external'] = separate_external(cut, live, current)
    book['projection'] = project(**budget_args, sessions=sessions, settled=settlements)


class Authority:
    def __init__(self, pool, config):
        self.pool = pool
        self.org = config['org']
        self.config = digest(config)
        self.home = Path.home().resolve()
        self.root = self.home / '.local/state/boat-authority'
        self.directory = Path(__file__).resolve().parent
        self.file = self.root / 'book.json'
        self.head = self.root / 'head.json'
        self.intent = self.root / 'intent.json'
        self.config_dir = self.home / '.config/boat-pool'
        self.marker = self.config_dir / 'activated.json'
        self.proof = self.config_dir / 'cobertura.json'

    def installation(self):
        entry = self.home / '.local/bin/boat-pool'
        manifest = read(self.directory / 'release.json')
        require(entry.resolve(strict=True) == self.directory / 'boat-pool'
                and read(self.root / 'active.json') == digest(manifest)
                and manifest['files'] == release(self.directory)
                and manifest['home'] == str(self.home)
                and manifest['org'] == self.org
                and self.pool.state.resolve() == self.home / '.local/state/boat-pool'
                and Path(os.environ.get('XDG_CONFIG_HOME') or self.home / '.config').resolve()
                == self.config_dir.parent
                and self.root.resolve() == self.root
                and digest(read(self.config_dir / 'pool.json')) == self.config,
                'instalación o raíz divergente')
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
        require(canonical(head) == canonical(current) and amount(book['version']) == 1 and book['org'] == self.org,
                'libro incoherente')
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
                        book = dict(version=1, org=self.org, revision=0, sessions={}, operations={},
                                    effects={}, receipts={}, settled={}, charges={}, cutoff=0,
                                    inventory={}, requests={})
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

    def validate(self, book, sample, *, publish=False):
        data, limits, observed = sample
        now = self.pool.now()
        generation = self.installation()
        require(digest(read(self.proof)) == digest(data), 'cambió el corte')
        require(data['instalacion'] == generation and data['config'] == self.config)
        if publish:
            require(amount(data['revision']) == book['revision'], 'recalcular sobre revisión actual')
            require(amount(data['corte']) > book['cutoff'], 'corte regresivo')
        else:
            require(book['generation'] == generation
                    and book['proof'] == digest(data), 'conciliación pendiente')
        charges, args = check_cut(data, self.org, limits, self.pool.thresholds, now, book['charges'])
        live = physical_inventory(data, observed)
        if publish:
            self.apply_releases(book)
            book.update(charges=charges, cutoff=data['corte'], generation=generation,
                        proof=digest(data), policy=digest(data['politica']), blocked=False)
            reconcile(book, data, args, live)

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
            live = physical_inventory(dict(corte=data['corte'], sesiones={vm.id: row}), [info])
            require(row['repo'] == vm.repo and row['tipo'] == vm.tipo and self.pool.now() < row['servicio_hasta'],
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
                self.validate(book, sample)
                data = sample[0]
                if action == 'vigilar' and info['state'] in STOPPED:
                    require(vm.id not in data['sesiones'], 'estado de archivo contradictorio')
                    return False
                bound = data['sesiones'][vm.id]
                s = Session(vm.id, bound['generacion'], bound['inicio'], bound['fin'], bound['factor'])
                deadline = amount(bound['servicio_hasta'])
                require(bound['tipo'] == vm.tipo == info.get('type', vm.tipo)
                        and amount(info.get('billingMultiplier', s.factor)) == s.factor
                        and bound['nombre'] == vm.name
                        and bound['creada'] == info['createdAt'] and bound['repo'] == vm.repo
                        and s.start <= self.pool.now() and deadline <= s.end
                        and epoch(info['archiveAfter']) == deadline and info['state'] in ('ready', 'idle', 'running')
                        and bound['sin_pendientes'] is True, 'sesión sin garantía')
                require(amount(bound['cola_s']) + deadline <= s.end)
                proof = budget.identifier(bound['prueba'])
                require(not any(raw['end'] <= self.pool.now() and
                                not book['settled'].get(key, {}).get('closed')
                                for key, raw in book['sessions'].items()), 'cierre pendiente')
                require(not book['settled'].get(s.key, {}).get('closed'))
                require(book['sessions'][s.key] == asdict(s))
                pending = vm.read_power_operation()
                require(not pending or pending['accion'] != 'stop', 'apagado sin confirmar')
            except (Denied,) + INVALID:
                if book['generation'] == self.installation() and not book.get('blocked'):
                    book['blocked'] = True
                    self.commit(book)
                raise
            require(self.pool.now() + duration < deadline, 'plazo sin cubrir')
            self.require_no_stop(book, vm.id)
            if request:
                self.bind(book, request, s.key)
            effect = Effect(s.key, action, deadline, 'cubierto', proof)
            book['effects'][digest([s.key, action])] = asdict(effect)
            self.commit(book)
            return s.key, deadline, book['proof']

    @staticmethod
    def bind(book, req, session):
        binding = dict(body=req.body, session=session)
        current = book['requests'].setdefault(req.key, binding)
        if current.get('discarded') and current['body'] == req.body and req.key not in book['operations']:
            require(current['session'] == session or
                    book['sessions'][current['session']]['vm'] != book['sessions'][session]['vm'],
                    'generación distinta')
            book['requests'][req.key] = binding
            return
        require(current == binding,
                'corrida con cuerpo o generación distintos')

    def discard_probe(self, args):
        req = self.request(args)
        with self.transaction() as book:
            require(self.installation() == book['generation'] and req.key not in book['operations'])
            binding = book['requests'][req.key]
            require(binding == dict(body=req.body, session=args.funding[0]))
            binding['discarded'] = True
            self.commit(book)

    def check_generation(self, book, op):
        require(self.installation() == book['generation'])
        data = read(self.proof)
        row = data['sesiones'][op['id']]
        require(digest(data) == book['proof'] and op['session'] == digest([op['id'], row['generacion']])
                and not book['settled'].get(op['session'], {}).get('closed'), 'generación sin acreditar')
        self.require_no_stop(book, op['id'])

    def request(self, args):
        return Request.of(self.org, args, self.pool.vms.values())

    @staticmethod
    def expansion():
        # El proveedor no admite vencimiento absoluto de aplicación.
        raise Denied('POST/PATCH sin vencimiento vinculante')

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
            require(utc(int(self.pool.now())).date() == utc(book['cutoff']).date())
            require(req.key not in book['operations'], 'recuperar corrida existente')
            require(book['generation'] == self.installation() and not book['blocked'])
            data = read(self.proof)
            require(proof == book['proof'] == digest(data) and
                    data['corte'] <= self.pool.now() < min(data['vigente_hasta'], book['cycle']['hasta']))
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
