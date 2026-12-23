#!/usr/bin/python3 -IB
"""Corta lo que enciende VM de Boat cuando el saldo llega a un piso. Uso y vuelta atrás en README.md."""
import argparse
from contextlib import contextmanager, suppress
from dataclasses import dataclass
from datetime import datetime, timezone
import fcntl
import json
import math
import os
from pathlib import Path
import re
import signal
import stat
import subprocess
import sys
import tempfile
import time

HORA = 3600
PAUSA_S = 5
SIN_LECTURA_S = 30 * 60
PLAZO_S = 30
# `boat-pool pausar` espera a que Boat confirme el apagado de una VM ociosa.
PLAZO_POOL_S = 180
OSASCRIPT = '/usr/bin/osascript'
# Los demás avisos son de un episodio de corte y se olvidan al rearmar.
AVISOS_GENERALES = ('arranque', 'lectura', 'previo')
NOMBRE = r'[A-Za-z0-9][A-Za-z0-9_.-]*'
TOPE = re.compile(r'("tope"\s*:\s*)\d+')
# Ejecuta un gestor (fuente y configuración propuesta por stdin). No lee la llave ni llama a nadie.
COMPROBAR = '''
import json, pathlib, sys, types
fuente, config = json.load(sys.stdin)
gestor = sys.modules['gestor'] = types.ModuleType('gestor')
gestor.__file__ = '/gestor.py'
exec(compile(fuente, 'gestor.py', 'exec'), gestor.__dict__)
class Archivos(gestor.Archivos):
    def leer_config(self, ruta): return json.loads(config)
    def leer_llave(self, ruta): return 'sin-llave'
sys.exit(any(repo.tope != 0 for repo in gestor.configuracion(pathlib.Path('/'), Archivos()).repos))
'''


class Fallo(Exception):
    pass


def raiz(variable, omision):
    return Path(os.environ.get(variable) or Path.home() / omision)


def leer_privado(ruta):
    """Lee un archivo regular, propio y 0600, sin seguir enlaces."""
    try:
        fd = os.open(ruta, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, encoding='utf-8', newline='') as archivo:
            info = os.fstat(archivo.fileno())
            if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid()
                    or stat.S_IMODE(info.st_mode) != 0o600):
                raise Fallo(f'{ruta} debe ser un archivo regular, propio y 0600')
            return archivo.read()
    except (OSError, UnicodeError) as error:
        raise Fallo(f'no se pudo leer {ruta} ({type(error).__name__})') from None


def escribir(ruta, texto):
    """Reemplazo atómico; mkstemp crea el archivo en 0600."""
    fd, nuevo = tempfile.mkstemp(dir=ruta.parent, prefix=f'.{ruta.name}.')
    try:
        with os.fdopen(fd, 'w', encoding='utf-8', newline='') as archivo:
            archivo.write(texto)
            archivo.flush()
            os.fsync(archivo.fileno())
        os.replace(nuevo, ruta)
    except BaseException:
        os.unlink(nuevo)
        raise
    carpeta = os.open(ruta.parent, os.O_RDONLY)
    try:
        os.fsync(carpeta)
    finally:
        os.close(carpeta)


def orden(argv, plazo=PLAZO_S, entrada=''):
    """Corre una orden externa y devuelve su salida. Al vencer el plazo termina también a sus hijos."""
    nombre = Path(argv[0]).name
    try:
        proceso = subprocess.Popen(argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                   encoding='utf-8', errors='replace', start_new_session=True)
    except OSError as error:
        raise Fallo(f'no se pudo ejecutar {nombre} ({type(error).__name__})') from None
    with proceso:
        try:
            salida, error = proceso.communicate(entrada, timeout=plazo)
        except BaseException as causa:
            with suppress(ProcessLookupError, PermissionError):
                os.killpg(proceso.pid, signal.SIGKILL)
            if isinstance(causa, subprocess.TimeoutExpired):
                raise Fallo(f'{nombre} no terminó en {plazo} s') from None
            raise
    if proceso.returncode:
        detalle = (error.strip().splitlines() or ['sin detalle'])[-1][:200]
        raise Fallo(f'{nombre} salió con {proceso.returncode}: {detalle}')
    return salida


def leer_saldo(org):
    """Segundos totales, plan y monedero."""
    try:
        datos = json.loads(orden(['boat', '--org', org, 'limits', '--json', '--no-update']))
        saldo = datos['creditBalanceSeconds']
        if type(saldo) not in (int, float) or not math.isfinite(saldo) or saldo < 0:
            raise ValueError
    except (ValueError, KeyError, TypeError, OverflowError, RecursionError):
        raise Fallo('Boat no devolvió un saldo válido') from None
    return saldo


class Gestor:
    """Un archivo de configuración del gestor de VM de la CI.

    `en_main` nombra los repos cuya CI lee este mismo archivo con el gestor de su `main`. Una versión que no
    acepta 0 rechaza el archivo entero aunque el 0 sea de otro repo, y sus trabajos fallarían en vez de quedar
    en cola. Por eso basta un `main` atrasado para no tocar ninguno de sus topes.
    """

    def __init__(self, ruta, programa=None, en_main=()):
        self.ruta, self.programa, self.en_main = Path(ruta), programa, dict(en_main)

    def _leer(self):
        texto = leer_privado(self.ruta)
        return texto, {repo['repo']: repo['tope'] for repo in json.loads(texto)['repos']}

    @staticmethod
    def _con_topes(texto, topes):
        """Cambia sólo los números de `tope`: el resto del archivo queda igual, byte por byte."""
        datos = json.loads(texto)
        for repo in datos['repos']:
            repo['tope'] = topes.get(repo['repo'], repo['tope'])
        valores = [repo['tope'] for repo in datos['repos']]
        if len(TOPE.findall(texto)) == len(valores):
            pendientes = iter(valores)
            nuevo = TOPE.sub(lambda hallado: hallado[1] + str(next(pendientes)), texto)
            if json.loads(nuevo) == datos:
                return nuevo
        raise Fallo('configuración del gestor con un formato inesperado')

    def encendido(self):
        return {repo: tope for repo, tope in self._leer()[1].items() if tope != 0} or None

    def probar(self):
        texto, topes = self._leer()
        propuesta = self._con_topes(texto, dict.fromkeys(topes, 0))
        try:
            fuentes = {'el gestor instalado': Path(self.programa).read_text(encoding='utf-8')}
        except (OSError, UnicodeError):
            raise Fallo('no se pudo leer el gestor instalado') from None
        for repo, ruta in self.en_main.items():
            fuentes[f'main de {repo}'] = orden(['gh', 'api', '-H', 'Accept: application/vnd.github.raw+json',
                                               f'repos/{repo}/contents/{ruta}?ref=main'])
        for origen, fuente in fuentes.items():
            try:
                orden([sys.executable, '-IB', '-c', COMPROBAR], entrada=json.dumps([fuente, propuesta]))
            except Fallo as error:
                raise Fallo(f'{origen} no acepta tope 0 ({error})') from None
        if not os.access(self.ruta.parent, os.W_OK):
            raise Fallo(f'sin permiso para escribir en {self.ruta.parent}')

    def apagar(self, valor):
        texto, topes = self._leer()
        if {repo: tope for repo, tope in topes.items() if tope != 0} != valor:
            raise Fallo('la configuración cambió durante el corte; se reintenta en la siguiente pasada')
        escribir(self.ruta, self._con_topes(texto, dict.fromkeys(topes, 0)))

    def marca(self):
        return None

    def encender(self, valor, marca):
        texto, topes = self._leer()
        propios = {repo: tope for repo, tope in valor.items() if topes.get(repo) == 0}
        if propios:
            escribir(self.ruta, self._con_topes(texto, propios))
        return [f'{repo}: alguien cambió su tope a {topes.get(repo)}; no se toca'
                for repo, tope in valor.items() if topes.get(repo) not in (0, tope)]


class Pool:
    """Una VM de `boat-pool`. La marca de pausa se lee del archivo que consulta `VM.paused`: `estado` llama a Boat."""

    def __init__(self, vm, repo=None):
        self.vm, self.repo = vm, repo
        self.carpeta = raiz('XDG_STATE_HOME', '.local/state') / 'boat-pool/vms' / vm

    def marca(self):
        try:
            return json.loads((self.carpeta / 'pausa.json').read_text(encoding='utf-8'))
        except FileNotFoundError:
            return None

    def encendido(self):
        # Sin registro el pool no la usa, y no cuenta como apagada: si la registran, la siguiente pasada la pausa.
        if not (self.carpeta / 'registro.json').exists():
            return {}
        # Igual que el pool, no abre la marca: una ilegible también es una pausa.
        return None if (self.carpeta / 'pausa.json').exists() else {'pausa': False}

    def enferma(self):
        return (self.carpeta / 'enferma.json').exists()

    def probar(self):
        orden(['boat-pool', 'pausar', '--help'])

    def apagar(self, valor):
        try:
            orden(['boat-pool', 'pausar', self.vm], PLAZO_POOL_S)
        except Fallo:
            # Con la marca puesta ya no entra trabajo; si falló el apagado, lo reintenta el vigía del pool.
            if self.marca() is None:
                raise
        if self.marca() is None:
            raise Fallo('boat-pool no dejó la VM en pausa')

    def encender(self, valor, marca):
        actual = self.marca()
        if actual is None:
            return []
        if marca is not None and actual != marca:
            return ['otra persona la puso en pausa después; no se toca']
        orden(['boat-pool', 'reanudar', self.vm], PLAZO_POOL_S)
        return []


class Workflow:
    def __init__(self, objetivo):
        self.repo, archivo = objetivo.rsplit('/', 1)
        self.ruta = f'repos/{self.repo}/actions/workflows/{archivo}'

    def _estado(self):
        estado = orden(['gh', 'api', self.ruta, '--jq', '.state']).strip()
        if not re.fullmatch(r'active|deleted|disabled_[a-z]+', estado):
            raise Fallo('GitHub devolvió un estado desconocido')
        return estado

    def encendido(self):
        return {'state': 'active'} if self._estado() == 'active' else None

    def probar(self):
        if orden(['gh', 'api', f'repos/{self.repo}', '--jq', '.permissions.push']).strip() == 'false':
            raise Fallo('la sesión de gh no puede escribir en el repositorio')

    def apagar(self, valor):
        orden(['gh', 'api', '-X', 'PUT', self.ruta + '/disable'])

    def marca(self):
        return None

    def encender(self, valor, marca):
        estado = self._estado()
        if estado == 'disabled_manually':
            orden(['gh', 'api', '-X', 'PUT', self.ruta + '/enable'])
        elif estado != 'active':
            return [f'alguien lo dejó en {estado}; no se toca']
        return []


class Rota:
    """Lo que no se pudo leer. Falla como pieza y deja cortar las demás."""

    def __init__(self, motivo):
        self.motivo = motivo

    def encendido(self):
        raise Fallo(self.motivo)


@dataclass
class Config:
    piso: float
    previo: float
    org: str
    piezas: dict

    def distancia(self, saldo):
        return (f'saldo {saldo / HORA:.1f} h; faltan {max(0, saldo - self.previo) / HORA:.1f} h para el aviso '
                f'({self.previo / HORA:g} h) y {max(0, saldo - self.piso) / HORA:.1f} h para el corte '
                f'({self.piso / HORA:g} h)')


CLASES = {'gestor': Gestor, 'pool': Pool, 'workflow': Workflow}


def piezas_pool():
    """Todas las VM que el pool declara hoy, para que ninguna olvidada lo deje abierto y lleno."""
    ruta = raiz('XDG_CONFIG_HOME', '.config') / 'boat-pool/pool.json'
    try:
        piezas = {}
        for vm in json.loads(leer_privado(ruta))['vms']:
            if not re.fullmatch(NOMBRE, vm['nombre']) or not re.fullmatch(f'{NOMBRE}/{NOMBRE}', vm['repo']):
                raise ValueError
            piezas['pool:' + vm['nombre']] = Pool(vm['nombre'], vm['repo'])
        return piezas
    except Fallo as error:
        motivo = str(error)
    except (ValueError, KeyError, TypeError):
        motivo = f'{ruta} no declara VM legibles'
    return {'pool:pool.json': Rota(motivo)}


def leer_config():
    """Umbrales en segundos, organización y piezas en orden de corte."""
    ruta = raiz('XDG_CONFIG_HOME', '.config') / 'boat-freno/freno.json'

    def texto(valor, patron):
        if not isinstance(valor, str) or not re.fullmatch(patron, valor):
            raise ValueError
        return valor

    def absoluta(valor):
        camino = Path(valor).expanduser()
        if not camino.is_absolute():
            raise ValueError
        return str(camino)

    datos = leer_privado(ruta)
    try:
        datos = json.loads(datos)
        if set(datos) != {'piso_horas', 'aviso_horas', 'org', 'gestor', 'workflows'}:
            raise ValueError
        piso, previo = datos['piso_horas'], datos['aviso_horas']
        if not {type(piso), type(previo)} <= {int, float} or not 0 < piso < previo < math.inf:
            raise ValueError
        programa = absoluta(datos['gestor']['programa'])
        piezas = {}
        for entrada in datos['gestor']['configuraciones']:
            if set(entrada) != {'archivo', 'guiones_en_main'}:
                raise ValueError
            camino = absoluta(entrada['archivo'])
            piezas['gestor:' + camino] = Gestor(camino, programa, {
                texto(repo, f'{NOMBRE}/{NOMBRE}'): texto(guion, f'{NOMBRE}(/{NOMBRE})*')
                for repo, guion in entrada['guiones_en_main'].items()})
        piezas.update(piezas_pool())
        for flujo in datos['workflows']:
            objetivo = texto(flujo['repo'], f'{NOMBRE}/{NOMBRE}') + '/' + texto(flujo['archivo'], NOMBRE + r'\.ya?ml')
            piezas['workflow:' + objetivo] = Workflow(objetivo)
        return Config(piso * HORA, previo * HORA, texto(datos['org'], NOMBRE), piezas)
    except (ValueError, KeyError, TypeError, AttributeError, OverflowError, RecursionError, RuntimeError):
        raise Fallo(f'{ruta} no es una configuración válida') from None


class Freno:
    def __init__(self, seco=False):
        self.seco = seco
        self.carpeta = raiz('XDG_STATE_HOME', '.local/state') / 'boat-freno'
        self.diario = {'soltado': False, 'piezas': {}}
        try:
            self.estado = json.loads(leer_privado(self.carpeta / 'estado.json'))
            self.estado = {'ultima_buena': float(self.estado['ultima_buena']), 'avisos': dict(self.estado['avisos'])}
        except (Fallo, ValueError, KeyError, TypeError):
            # Sólo guarda avisos ya dados y la hora de la última lectura: perderlo repite un aviso.
            self.estado = {'ultima_buena': time.time(), 'avisos': {}}

    @contextmanager
    def candado(self):
        self.carpeta.mkdir(mode=0o700, parents=True, exist_ok=True)
        with (self.carpeta / 'candado').open('a') as archivo:
            try:
                fcntl.flock(archivo, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                raise Fallo('hay otra pasada en curso; reintenta al terminar') from None
            yield

    def leer_diario(self):
        ruta = self.carpeta / 'diario.json'
        if not os.path.lexists(ruta):
            return
        try:
            diario = json.loads(leer_privado(ruta))
            if type(diario['soltado']) is not bool or any(
                    registro['estado'] not in ('cortando', 'cortada', 'suelta', 'ajena')
                    or registro['estado'] != 'ajena' and not registro['valor']
                    or nombre.split(':', 1)[0] not in CLASES for nombre, registro in diario['piezas'].items()):
                raise ValueError
        except (ValueError, KeyError, TypeError, AttributeError):
            raise Fallo(f'{ruta} está dañado; no se corta nada sin saber qué valores había') from None
        self.diario = diario

    def guardar(self, nombre, valor):
        escribir(self.carpeta / nombre, json.dumps(valor, ensure_ascii=False, indent=1) + '\n')

    def guardar_estado(self):
        # Perder un aviso ya dado no debe impedir un corte.
        if not self.seco:
            try:
                self.guardar('estado.json', self.estado)
            except OSError as error:
                print(f'boat-freno: no se guardó estado.json ({type(error).__name__})', file=sys.stderr)

    def anotar(self, nombre, **campos):
        self.diario['piezas'].setdefault(nombre, {}).update(campos)
        self.guardar('diario.json', self.diario)

    def avisar(self, clave, mensaje, por_clave=False):
        """Una notificación por hecho; devuelve si se entregó. Si no, la siguiente pasada la reintenta.
        Un texto nuevo es otro hecho, salvo `por_clave`: el detalle de un error puede variar en cada intento."""
        print(f'{datetime.now(timezone.utc):%FT%TZ} boat-freno: {mensaje}', file=sys.stderr)
        if self.seco:
            return True
        anterior, entregado = self.estado['avisos'].get(clave, (None, False))
        if not entregado or anterior != mensaje and not por_clave:
            guion = 'on run argv\ndisplay notification (item 1 of argv) with title "Boat freno"\nend run'
            try:
                orden([OSASCRIPT, '-e', guion, mensaje], 10)
                entregado = True
            except Fallo:
                entregado = False
        self.estado['avisos'][clave] = [mensaje, entregado]
        self.guardar_estado()
        return entregado

    def olvidar(self, clave):
        if self.estado['avisos'].pop(clave, None):
            self.guardar_estado()

    def cortar(self, nombre, pieza):
        """Primero el diario, después la acción. `cortando` es un corte sin terminar; `ajena`, lo que ya estaba
        apagado. Lo que alguien enciende durante el episodio se respeta y se avisa, salvo lo que soltó el freno."""
        registro = self.diario['piezas'].get(nombre)
        if registro and registro['estado'] == 'suelta':
            return 'suelta'
        valor = pieza.encendido()
        if registro and registro['estado'] != 'cortando':
            for cosa in valor or ():
                detalle = f' ({cosa})' if isinstance(pieza, Gestor) else ''
                self.avisar(f'encendida:{nombre}:{cosa}', f'Sigue encendido y no se corta: {nombre}{detalle}')
            return registro['estado']
        if not valor and registro is None:
            if valor is None and not self.seco:
                self.anotar(nombre, estado='ajena')
            return 'ya estaba apagada'
        if valor:
            pieza.probar()
            if self.seco:
                return f'se cortaría; hoy vale {json.dumps(valor)}'
            self.anotar(nombre, estado='cortando', valor={**(registro or {}).get('valor', {}), **valor})
            pieza.apagar(valor)
        if not self.seco:
            self.anotar(nombre, estado='cortada', marca=pieza.marca())
        return 'cortada'

    def pausar_proyecto(self, repo, piezas):
        """Pausa a la vez todas las VM del proyecto. Una por una, la última quedaría abierta y llena varios
        minutos, y un pedido recibiría `sin_lugar` en vez de irse a otro host. `cortar` confirma cada VM."""
        grupo = {nombre: pieza for nombre, pieza in piezas.items()
                 if isinstance(pieza, Pool) and pieza.repo == repo}
        abiertas = {nombre: valor for nombre, pieza in grupo.items() if (valor := pieza.encendido())}
        # Una abierta que ya está en el diario se respeta o se reintenta sola.
        if self.seco or any(nombre in self.diario['piezas'] for nombre in abiertas):
            return
        for nombre, valor in abiertas.items():
            self.anotar(nombre, estado='cortando', valor=valor)
        if abiertas:
            with suppress(Fallo):
                orden(['boat-pool', 'pausar', repo], PLAZO_POOL_S)

    def respuesta_del_pool(self, piezas):
        """Lo que recibiría un pedido de cada proyecto con el freno puesto, leído de los archivos del pool."""
        proyectos = {}
        for nombre, pieza in piezas.items():
            if isinstance(pieza, Pool):
                proyectos.setdefault(pieza.repo, {})[nombre] = pieza
        for repo, grupo in proyectos.items():
            # Una VM que alguien abrió a mano se respeta, y deja abierto el proyecto.
            abiertas = [nombre for nombre, pieza in grupo.items() if pieza.encendido()
                        and self.diario['piezas'].get(nombre, {}).get('estado') in ('cortada', 'suelta', 'ajena')]
            if abiertas:
                causa = 'un lugar o sin_lugar: sigue abierta ' + ', '.join(abiertas)
            else:
                causa = 'enferma' if any(pieza.enferma() for pieza in grupo.values()) else 'sin_vm'
            print(f'{repo}\t{len(grupo)} VM\tun pedido recibiría {causa}')

    def saldo_confirmado(self, config):
        """1 si dos lecturas seguidas están sobre el piso, -1 si las dos están en él o debajo, 0 si difieren."""
        saldo, piso = leer_saldo(config.org), config.piso
        print(config.distancia(saldo))
        if saldo > config.previo:
            self.olvidar('previo')
        elif saldo > piso:
            self.avisar('previo', f'Quedan menos de {config.previo / HORA:g} h de Boat. A las {piso / HORA:g} h se corta '
                                  'lo que enciende VM')
        episodio = self.diario['piezas'] or any(clave not in AVISOS_GENERALES for clave in self.estado['avisos'])
        if saldo <= piso or episodio:
            time.sleep(PAUSA_S)
            if (leer_saldo(config.org) <= piso) != (saldo <= piso):
                return 0
        return -1 if saldo <= piso else 1

    def rearmar(self):
        """Con saldo otra vez sobre el piso termina el episodio: todo lo encendido vuelve a poder cortarse, y del
        diario sólo queda lo que el freno mantiene apagado."""
        if self.seco:
            return
        piezas = {}
        for nombre, registro in self.diario['piezas'].items():
            if registro['estado'] in ('suelta', 'ajena'):
                continue
            clase, destino = nombre.split(':', 1)
            try:
                encendido = CLASES[clase](destino).encendido()
            except Exception as error:  # Sin saberlo se conserva; la siguiente pasada lo vuelve a mirar.
                print(f'boat-freno: no se pudo comprobar {nombre}: {error}', file=sys.stderr)
                encendido = None
            if encendido:
                # Encendida en parte: el próximo corte suma lo encendido a lo que sigue apagado.
                registro = {'estado': 'cortando', 'valor': {
                    cosa: valor for cosa, valor in registro['valor'].items() if cosa not in encendido}}
            if registro['valor']:
                piezas[nombre] = registro
        # Antes que el diario: si esto se interrumpe entre los dos, el corte siguiente no debe quedar sin aviso.
        self.estado['avisos'] = {clave: aviso for clave, aviso in self.estado['avisos'].items()
                                 if clave in AVISOS_GENERALES}
        self.guardar_estado()
        if self.diario['soltado'] or piezas != self.diario['piezas']:
            self.diario = {'soltado': False, 'piezas': piezas}
            self.guardar('diario.json', self.diario)

    def revisar(self):
        try:
            config = leer_config()
            self.leer_diario()
        except Fallo as error:
            self.avisar('arranque', f'No se corta nada: {error}')
            return 2
        self.olvidar('arranque')
        codigo = 0
        try:
            nivel = self.saldo_confirmado(config)
        except Fallo as error:
            nivel, codigo = 0, 1
            print(f'{datetime.now(timezone.utc):%FT%TZ} boat-freno: sin lectura buena: {error}', file=sys.stderr)
            self.guardar_estado()
            if time.time() - self.estado['ultima_buena'] >= SIN_LECTURA_S:
                self.avisar('lectura', 'Más de 30 min sin poder leer el saldo de Boat')
        else:
            self.estado['ultima_buena'] = time.time()
            self.estado['avisos'].pop('lectura', None)
            self.guardar_estado()
        if nivel > 0:
            self.rearmar()
        if self.seco:
            print('ahora ' + ('cortaría' if nivel < 0 and not self.diario['soltado'] else 'no cortaría'))
        elif nivel >= 0 or self.diario['soltado']:
            return codigo
        piezas = config.piezas
        for nombre, pieza in piezas.items():
            try:
                if isinstance(pieza, Pool):
                    self.pausar_proyecto(pieza.repo, piezas)
                print(f'{nombre}\t{self.cortar(nombre, pieza)}')
                for accion in ('cortar', 'comprobar'):
                    self.olvidar(f'{accion}:{nombre}')
            except Exception as error:  # Una pieza rota no frena a las demás.
                codigo = 1
                detalle = error if isinstance(error, Fallo) else type(error).__name__
                cortada = self.diario['piezas'].get(nombre, {}).get('estado') in ('cortada', 'ajena')
                accion = 'comprobar' if cortada else 'cortar'
                self.avisar(f'{accion}:{nombre}', f'No se pudo {accion} {nombre}: {detalle}', por_clave=True)
        if self.seco:
            self.respuesta_del_pool(piezas)
            return codigo
        nuevas = [nombre for nombre, registro in self.diario['piezas'].items()
                  if registro['estado'] == 'cortada' and not registro.get('avisada')]
        if nuevas and self.avisar('corte', 'Saldo en el piso. Cortado: ' + ', '.join(nuevas)):
            for nombre in nuevas:
                self.anotar(nombre, avisada=True)
        return codigo

    def soltar(self, objetivo):
        self.leer_diario()
        if self.diario['piezas'].get(objetivo, {}).get('estado') == 'ajena':
            print(f'{objetivo} ya estaba apagada antes del corte; no se toca')
            return 0
        cortadas = [nombre for nombre, registro in self.diario['piezas'].items()
                    if registro['estado'] not in ('suelta', 'ajena') and objetivo in (None, nombre)]
        if objetivo is None and cortadas and not self.diario['soltado']:
            self.diario['soltado'] = True
            self.guardar('diario.json', self.diario)
        if not cortadas:
            print('nada que soltar' if objetivo is None else f'{objetivo} no está cortada; mira `boat-freno estado`')
            return 0 if objetivo is None else 64
        codigo = 0
        for nombre in cortadas:
            clase, destino = nombre.split(':', 1)
            registro = self.diario['piezas'][nombre]
            try:
                # Deja de estar a medias antes de restaurar: si esto se interrumpe, `revisar` no la vuelve a cortar.
                self.anotar(nombre, estado='cortada')
                notas = CLASES[clase](destino).encender(registro['valor'], registro.get('marca'))
                self.anotar(nombre, estado='suelta')
                print(f'{nombre}\tsuelta')
                for nota in notas:
                    print(f'\t{nota}')
            except Exception as error:  # Igual que al cortar.
                codigo = 1
                print(f'{nombre}\tsigue cortada: {error}', file=sys.stderr)
        return codigo

    def mostrar(self):
        self.leer_diario()
        registros = self.diario['piezas']
        codigo, piezas = 0, {}
        try:
            config = leer_config()
            piezas = config.piezas
            print(config.distancia(leer_saldo(config.org)))
        except Fallo as error:
            codigo = 1
            print(f'sin comprobar\t{error}')
        cortadas = sum(registro['estado'] in ('cortando', 'cortada') for registro in registros.values())
        print(f"cortado\t{'sí' if cortadas else 'no'}, {cortadas} piezas"
              + ('; soltado a mano hasta que el saldo supere el piso' if self.diario['soltado'] else ''))
        for nombre in dict.fromkeys([*piezas, *registros]):
            clase, destino = nombre.split(':', 1)
            registro = registros.get(nombre, {})
            try:
                actual = 'encendida' if (piezas.get(nombre) or CLASES[clase](destino)).encendido() else 'apagada'
            except Exception as error:
                codigo, actual = 1, f'sin comprobar ({error})'
            antes = f"\tantes {json.dumps(registro['valor'])}" if 'valor' in registro else ''
            print(f"{nombre}\t{registro.get('estado', 'sin cortar')}\tahora {actual}{antes}")
        for mensaje, _ in self.estado['avisos'].values():
            print(f'aviso\t{mensaje}')
        return codigo


def main(argv=None):
    analizador = argparse.ArgumentParser(prog='boat-freno', description=__doc__)
    ordenes = analizador.add_subparsers(dest='orden', required=True)
    ordenes.add_parser('revisar').add_argument('--seco', action='store_true')
    ordenes.add_parser('estado')
    ordenes.add_parser('soltar').add_argument('pieza', nargs='?')
    args = analizador.parse_args(argv)
    os.umask(0o077)
    try:
        if args.orden == 'estado':
            return Freno().mostrar()
        if args.orden == 'revisar' and args.seco:
            return Freno(seco=True).revisar()
        freno = Freno()
        with freno.candado():
            # Otra pasada pudo escribir entre la creación y el candado.
            freno = Freno()
            return freno.revisar() if args.orden == 'revisar' else freno.soltar(args.pieza)
    except (Fallo, OSError) as error:
        print(f'boat-freno: {error}', file=sys.stderr)
        return 75


if __name__ == '__main__':
    sys.exit(main())
