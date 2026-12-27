import json
import os
import subprocess
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener


class BoatError(RuntimeError):
    pass


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise BoatError('redirección de Boat rechazada')


def keychain(service):
    try:
        result = subprocess.run(
            ['/usr/bin/security', 'find-generic-password', '-s', service, '-w'],
            capture_output=True, text=True, timeout=10,
            env={'HOME': os.environ['HOME'], 'PATH': '/usr/bin:/bin', 'LC_ALL': 'C'},
        )
        secret = result.stdout.strip()
        if result.returncode == 0 and secret:
            return secret
    except (OSError, subprocess.SubprocessError, UnicodeError):
        pass
    raise BoatError('llavero no disponible')


def http(method, path, headers, body, timeout, *, parse_float=float):
    data = None if body is None else json.dumps(body).encode()
    request = Request('https://boat.dev/api/v1' + path, data=data, headers=headers, method=method)
    with build_opener(ProxyHandler({}), NoRedirect()).open(request, timeout=timeout) as response:
        raw = response.read(8 * 1024 * 1024 + 1)
        if len(raw) > 8 * 1024 * 1024:
            raise BoatError('respuesta de Boat demasiado grande')
        return json.loads(raw, parse_float=parse_float)


class Boat:
    def __init__(self, org, service, *, transport=http, key_reader=keychain):
        self.org = org
        self.service = service
        self._transport = transport
        self._key_reader = key_reader
        self._key = None

    def _request(self, method, path, body=None):
        if self._key is None:
            self._key = self._key_reader(self.service)
        headers = {
            'Authorization': 'Bearer ' + self._key,
            'X-Boat-Org': self.org,
            'Accept': 'application/json',
            'Content-Type': 'application/json',
        }
        try:
            value = self._transport(method, path, headers, body, 10)
        except HTTPError as error:
            raise BoatError(f'Boat devolvió HTTP {error.code}') from None
        except Exception:
            raise BoatError('petición a Boat no confirmada') from None
        if not isinstance(value, dict) or value.get('ok') is False:
            raise BoatError('respuesta de Boat inválida')
        return value

    def limits(self):
        return self._request('GET', '/limits')

    def find(self, name):
        response = self._request('GET', '/sandboxes?' + urlencode({'name': name, 'limit': 200}))
        sandboxes = response.get('sandboxes')
        page = response.get('pageInfo', {})
        if not isinstance(sandboxes, list) or not isinstance(page, dict) or page.get('hasMore'):
            raise BoatError('lista de Boat incompleta')
        return sandboxes

    def sandbox(self, identifier):
        return self._request('GET', '/sandboxes/' + identifier).get('sandbox')

    def usage(self, identifier, since, until):
        query = urlencode({'since': since, 'until': until})
        return self._request('GET', '/sandboxes/' + identifier + '/usage?' + query)

    def power(self, vm, action, *, ttl=None):
        if action == 'resume':
            body = {'noEnv': True, 'type': vm.tipo}
            if ttl is not None:
                body['ttlSeconds'] = ttl
            return self._request('POST', '/sandboxes/' + vm.id + '/resume', body)
        if action == 'stop':
            return self._request('POST', '/sandboxes/' + vm.id + '/stop')
        raise ValueError('acción de energía inválida')

    def renew_lifetime(self, vm, seconds):
        return self._request('PATCH', '/sandboxes/' + vm.id, {'ttlSeconds': seconds}).get('sandbox')

    def key_expiration(self):
        keys = self._request('GET', '/api-keys').get('apiKeys')
        if not isinstance(keys, list):
            raise BoatError('vencimiento de llave sin comprobar')
        matches = [
            item for item in keys
            if isinstance(item, dict)
            and item.get('keyLastFour') == self._key[-4:]
            and isinstance(item.get('keyPrefix'), str)
            and item['keyPrefix']
            and self._key.startswith(item['keyPrefix'])
        ]
        if len(matches) != 1 or 'expiresAt' not in matches[0]:
            raise BoatError('vencimiento de llave sin comprobar')
        return matches[0]['expiresAt']

    def org_machines(self, *, max_pages):
        """Las máquinas con su costo. `deletedCost` sólo se pide si hay varias páginas que cotejar."""
        inventory = (self._org_inventory(max_pages=max_pages, include='cost') or
                     self._org_inventory(max_pages=max_pages, paged=True))
        if inventory is None:
            raise BoatError('el inventario cambió entre páginas')
        return inventory[0]

    def org_inventory(self, *, max_pages=None):
        for _ in range(1 if max_pages else 2):
            inventory = self._org_inventory(max_pages=max_pages)
            if inventory is not None:
                return inventory
        if max_pages:
            raise BoatError('deletedCost cambió entre páginas')
        raise BoatError('deletedCost cambió entre páginas en dos lecturas')

    def _org_inventory(self, *, max_pages=None, verify=True, include='cost,deletedCost', paged=False):
        query = {'limit': 200, 'include': include}
        sandboxes = {}
        cursors = set()
        deleted = None
        while True:
            response = self._request('GET', '/sandboxes?' + urlencode(query))
            batch, page = response.get('sandboxes'), response.get('pageInfo')
            if not isinstance(batch, list) or not isinstance(page, dict) or type(page.get('hasMore')) is not bool:
                raise BoatError('inventario de la organización incompleto')
            if max_pages and (len(batch) > query['limit'] or
                              (page['hasMore'] and (not batch or len(cursors) + 1 >= max_pages))):
                raise BoatError('inventario fuera del límite de lectura')
            if page['hasMore'] and include == 'cost':
                return None
            if not cursors:
                deleted = response.get('deletedCost')
            elif response.get('deletedCost') != deleted:
                return None
            for sandbox in batch:
                identifier = sandbox.get('id') if isinstance(sandbox, dict) else None
                if not isinstance(identifier, str) or (max_pages and identifier in sandboxes):
                    raise BoatError('inventario de la organización inválido')
                sandboxes[identifier] = sandbox
            if not page['hasMore']:
                # Tenía varias páginas y ya cabe en una: cambió entre las dos lecturas.
                if paged and not cursors:
                    return None
                if max_pages and cursors and verify:
                    again = self._org_inventory(max_pages=max_pages, verify=False)
                    if again is None or again[1] != deleted or {
                            vm['id']: vm.get('cost') for vm in again[0]
                    } != {key: vm.get('cost') for key, vm in sandboxes.items()}:
                        raise BoatError('inventario paginado inestable')
                return sandboxes.values(), deleted
            cursor = page.get('nextCursor')
            if not isinstance(cursor, str) or not cursor or cursor in cursors:
                raise BoatError('paginación del inventario incompleta')
            cursors.add(cursor)
            query['cursor'] = cursor
