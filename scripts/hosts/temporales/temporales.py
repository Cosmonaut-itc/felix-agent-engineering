#!/usr/bin/env python3
"""Borra de /private/tmp lo que lleva 24 h sin cambios y nadie usa. Sin el archivo `encendido` sólo ensaya. Ver README.md."""
import collections
import ctypes
import fnmatch
import glob
import hashlib
import json
import os
import re
import shutil
import sqlite3
import stat
import subprocess
import sys
import time

HORAS, HORAS_NOMBRADO = 24, 72
CARGA_MAXIMA = 20
PASADA_S = 60
HORAS_DE_AVISO = 6
CASA = os.path.expanduser('~')
RAIZ = '/private/tmp'
FIN = 0
ESTADO = CASA + '/.local/state/pao/temporales'
HILOS = CASA + '/.t3/userdata/statev2.sqlite'
ENCARGOS = [CASA + '/.claude/encargos', CASA + '/.claude/orchestrate']
CLONES = [CASA + p for p in ('/.t3/projects/*', '/.t3/projects/*/*', '/VSCODE/*', '/VSCODE/*/*', '/.local/share/personal-agent-orchestration')]
# La sesión de Claude y lo de macOS tienen su propia limpieza. Los nombres propios de la máquina van en protegidos.txt.
PROTEGIDOS = ['.*', 'claude-*', 'com.apple*']
# Sin mirar qué hay antes: en los hilos una ruta viene pegada a un salto de línea, a un color de terminal o a una opción.
NOMBRE = re.compile(rb'/tmp/+([A-Za-z0-9._@+-]+)')
# Raíces en cualquier parte del nombre; las palabras cortas o comunes, sólo entre separadores.
LLAVE = re.compile(r"""
    secret | passw | pgpass | contrase | creden[ct]ial | cookie | jwt | storage[-_.]?state | adminsdk | service[-_.]?account
    | netrc | npmrc | pypirc | kubeconfig | keystore | keychain | keyfile | dev\.vars | ^auth\.json$ | (^|[-_.])session.*\.(json|sqlite|db)$
    | (api|access|auth|refresh|account|id|private|public|ssh|deploy)[-_.]?(key|token|clave|llave) | (^|[-_.])(tokens?|claves?|llaves?|keys?|creds?)([-_.]|$)
    | ^\.env | ^id_(rsa|dsa|ecdsa|ed25519) | session\.(json|sqlite|db)$
    | (^|[-_.])env(rc)?([-_.]|$) | (^|[-_.])(rsa|dsa|ecdsa|ed25519)([-_.]|$) | \.(pem|p8|p12|pfx|ppk|gpg|kdbx|jks|mobileprovision)$
""", re.I | re.X)
NO_LLAVE = re.compile(r'\.(example|sample|template|plantilla)\b|\.(ts|tsx|js|mjs|cjs|py|go|rs|md|html|css|map|snap|svg|png)$', re.I)
HUELLA_MAXIMA = 10 * 2**20
LOTE = 2000


class SinLectura(Exception):
    """Falta una fuente que protege algo: la pasada termina sin borrar."""


class SinTiempo(SinLectura):
    """Se acabaron los segundos de esta pasada."""


def resta():
    segundos = FIN - time.monotonic()
    if segundos <= 0:
        raise SinTiempo(f'la pasada llegó a {PASADA_S} s')
    return segundos


def correr(argv, entrada=None, codigos=(0,), **entorno):
    try:
        r = subprocess.run(argv, input=entrada, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=resta(),
                           # launchd no trae las carpetas de pueue y de docker. Un clon parcial pediría a la red, uno
                           # por uno, los objetos que no tiene: sin red, cuentan como que Git no los tiene.
                           env={**os.environ, 'PATH': os.environ['PATH'] + ':/opt/homebrew/bin:/usr/local/bin',
                                'GIT_OPTIONAL_LOCKS': '0', 'GIT_NO_LAZY_FETCH': '1', **entorno})
    except subprocess.TimeoutExpired:
        raise SinTiempo(f'{argv[0]} no terminó en los {PASADA_S} s de la pasada')
    except OSError as error:
        raise SinLectura(f'{argv[0]}: {type(error).__name__}')
    if r.returncode not in codigos:
        raise SinLectura(f"{argv[0]} salió {r.returncode}: {' '.join(r.stderr.decode('utf-8', 'replace').split())[:200]}")
    return r.stdout.decode('utf-8', 'surrogateescape')


def git(carpeta, *args, **kw):
    return correr(['git', '-C', carpeta, '-c', 'core.fsmonitor=false', '-c', 'core.hooksPath=/dev/null', *args], **kw)


def medir(ruta, limite=None):
    """Tamaño, entradas, último cambio, copias de Git y posibles llaves. None si algo cambió después de `limite`.

    Cuenta el ctime: lo que se extrae de un paquete conserva un mtime viejo.
    """
    total = entradas = 0
    ultimo, copias, llaves = 0, [], []
    dispositivo = os.lstat(os.path.dirname(ruta)).st_dev
    pila = [(os.path.dirname(ruta), [os.path.basename(ruta)], False)]
    while pila:
        resta()
        carpeta, nombres, ajeno = pila.pop()
        if nombres is None:
            nombres = os.listdir(carpeta)
            if '.git' in nombres or {'HEAD', 'objects', 'refs'} <= set(nombres):
                copias.append(carpeta)
        for nombre in nombres:
            hijo = os.path.join(carpeta, nombre)
            s = os.lstat(hijo)
            if s.st_dev != dispositivo:
                raise OSError('otro volumen montado dentro: ' + hijo)
            cambio = max(s.st_mtime, s.st_ctime)
            if limite and cambio > limite:
                return None
            entradas += 1
            total += s.st_blocks * 512
            ultimo = max(ultimo, cambio)
            if stat.S_ISDIR(s.st_mode):
                # Dentro de .git y de dependencias no hay copias ni llaves del usuario, pero sí tamaño y cambios.
                interno = ajeno or nombre in ('.git', 'node_modules', 'site-packages')
                pila.append((hijo, os.listdir(hijo) if interno else None, interno))
            elif not ajeno and s.st_size and LLAVE.search(nombre) and not NO_LLAVE.search(nombre):
                llaves.append(hijo)
    return dict(bytes=total, entradas=entradas, ultimo=ultimo, copias=copias, llaves=llaves)


def uso():
    """Rutas abiertas, con sus carpetas de arriba, y las órdenes de los procesos vivos."""
    # lsof sale con 1 cuando no pudo ver algún proceso ajeno.
    abiertas = {linea[1:] for linea in correr(['lsof', '-nP', '-w', '-Fn'], codigos=(0, 1)).split('\n') if linea.startswith('n/')}
    creible = len(abiertas) >= 100
    abiertas |= montajes()
    ordenes = correr(['ps', '-axwwo', 'command='])
    if not creible or 'temporales' not in ordenes:
        raise SinLectura('lsof o ps no dieron una lectura creíble')
    con_padres = set()
    for ruta in abiertas:
        # lsof da la ruta de un socket como la escribió el proceso: por /tmp o por cualquier otro enlace.
        ruta = os.path.join(os.path.realpath(os.path.dirname(ruta)), os.path.basename(ruta))
        while ruta not in con_padres and ruta != '/':
            con_padres.add(ruta)
            ruta = os.path.dirname(ruta)
    return con_padres, {n.decode() for n in NOMBRE.findall(os.fsencode(ordenes))}


def montajes():
    """Lo que monta un contenedor en marcha, que no sale en lsof."""
    try:
        contenedores = correr(['docker', 'ps', '-q']).split()
    except SinLectura as error:
        # Con Docker apagado no hay ninguno. Cualquier otro fallo sí frena la pasada.
        if not re.search('salió 1: (failed to|cannot) connect to the docker ', str(error), re.I):
            raise
        return set()
    if not contenedores:
        return set()
    salida = correr(['docker', 'inspect', '--format', '{{range .Mounts}}{{println .Source}}{{end}}', *contenedores])
    # Docker da la ruta como se escribió al montar: con /tmp o con cualquier otro enlace.
    rutas = {os.path.realpath(ruta) for ruta in salida.split('\n') if ruta.startswith('/')}
    for ruta in rutas:
        if (RAIZ + '/').startswith(ruta.rstrip('/') + '/'):
            raise SinLectura(f'un contenedor monta {ruta} entero')
    return rutas


def canonica(ruta):
    return '/private' + ruta if ruta.startswith('/tmp/') else ruta


def nombres_en(trozos):
    vistos, cola = set(), b''
    for trozo in trozos:
        bloque = cola + trozo
        # Buscar antes el literal hace la lectura cinco veces más rápida.
        if b'/tmp/' in bloque:
            vistos.update(NOMBRE.findall(bloque))
        cola = trozo[-300:]
    return sorted({n.decode().rstrip('.') for n in vistos})


def leer_por_trozos(ruta):
    with open(ruta, 'rb') as f:
        yield from iter(lambda: f.read(1 << 20), b'')


def fuentes(ilegibles):
    """Cada hilo abierto y cada archivo de encargo, con una firma que cambia cuando cambia su texto."""
    base = sqlite3.connect(f'file:{HILOS}?mode=ro', uri=True, timeout=30)
    abiertos = base.execute(
        "select thread_id, coalesce(json_extract(payload_json,'$.updatedAt'),'') from orchestration_v2_projection_threads"
        " where json_extract(payload_json,'$.archivedAt') is null and json_extract(payload_json,'$.deletedAt') is null").fetchall()
    if not abiertos:
        raise SinLectura('ningún hilo abierto')

    def textos(hilo):
        for tabla in ('messages', 'turn_items'):
            for (texto,) in base.execute(f"select payload_json from orchestration_v2_projection_{tabla}"
                                         " where thread_id=? and instr(payload_json,'/tmp/')", (hilo,)):
                # El espacio evita que el solape entre trozos junte dos mensajes en un solo nombre.
                yield texto.encode('utf-8', 'replace') + b' ' * 300
    for hilo, firma in abiertos:
        yield 'hilo ' + hilo, firma, lambda hilo=hilo: textos(hilo)
    for raiz in ENCARGOS:
        def fallo(error, raiz=raiz):
            # Una carpeta suelta sin permiso no frena la regla para siempre: se salta y se cuenta. La raíz sí la frena.
            if not isinstance(error, PermissionError) or error.filename == raiz:
                raise error
            ilegibles.append(error.filename)
        for carpeta, hijas, archivos in os.walk(raiz, onerror=fallo):
            hijas[:] = [h for h in hijas if h not in ('node_modules', '.git')]
            # os.walk pone los enlaces a carpetas entre las hijas.
            for archivo in archivos + [h for h in hijas if os.path.islink(os.path.join(carpeta, h))]:
                ruta = os.path.join(carpeta, archivo)
                s = os.lstat(ruta)
                if stat.S_ISLNK(s.st_mode):
                    destino = os.path.normpath(os.path.join(carpeta, os.readlink(ruta)))
                    yield ruta, destino, lambda destino=destino: [os.fsencode(destino)]
                elif stat.S_ISREG(s.st_mode):
                    yield ruta, f'{s.st_mtime_ns} {s.st_size}', lambda ruta=ruta: leer_por_trozos(ruta)


def nombrados():
    """Nombres de /tmp que cita un hilo abierto o un encargo, y lo que no se dejó leer. Relee sólo lo que cambió."""
    archivo = ESTADO + '/menciones.json'
    antes, ahora, leidas, ilegibles = leer_json(archivo), {}, 0, []
    try:
        for fuente, firma, trozos in fuentes(ilegibles):
            previa = antes.get(fuente)
            if previa and previa[0] == firma:
                ahora[fuente] = previa
                continue
            resta()
            try:
                ahora[fuente] = [firma, nombres_en(trozos())]
            except FileNotFoundError:
                continue
            except PermissionError:
                ilegibles.append(fuente)
                continue
            leidas += 1
    except (OSError, sqlite3.Error, SinLectura) as error:
        guardar_json(archivo, {**antes, **ahora})
        raise SinLectura(f'hilos o encargos: {error}; {leidas} fuentes nuevas leídas')
    guardar_json(archivo, ahora)
    return {nombre for _, nombres in ahora.values() for nombre in nombres}, ilegibles


def clones():
    encontrados = [c for patron in CLONES for c in sorted(glob.glob(patron)) if os.path.isdir(c + '/.git')]
    if not encontrados:
        raise SinLectura('ningún clon con el que comparar el código')
    rutas = set()
    for c in encontrados:
        rutas.update(git(c, 'ls-files', '-z').split('\0'))
    return encontrados, rutas


def copia_sin_guardar(copia):
    """Por qué una copia de Git no se puede borrar, o ''. Un worktree lo quita su dueño con `git worktree remove`."""
    if not os.path.isdir(copia + '/.git') and '.git' in os.listdir(copia):
        return 'worktree de otro repositorio'
    if git(copia, 'worktree', 'list', '--porcelain').count('worktree ') > 1:
        return 'otras copias dependen de ella'
    if git(copia, 'rev-parse', '--is-bare-repository').strip() == 'false' and git(copia, 'status', '--porcelain', '--untracked-files=normal'):
        return 'cambios sin guardar'
    for linea in git(copia, 'config', '--get-regexp', r'^remote\..*\.url$', codigos=(0, 1)).splitlines():
        origen = linea.split(' ', 1)[-1].replace('file://', '')
        if ':' not in origen:
            origen = canonica(os.path.normpath(os.path.join(copia, origen)))
            if origen.startswith(RAIZ + '/'):
                return 'su origen también es temporal'
            if not os.path.exists(origen):
                return 'su origen ya no existe'
    if git(copia, 'rev-list', '--max-count=1', '--all', '--reflog', '--not', '--remotes'):
        return 'commits que su origen no tiene'
    return ''


def huella(ruta):
    """El nombre que Git le da al contenido de un archivo. Uno muy grande no se lee: lleva el nombre nulo, que ningún clon tiene."""
    resta()
    if os.path.getsize(ruta) > HUELLA_MAXIMA:
        return '0' * 40
    with open(ruta, 'rb') as f:
        datos = f.read()
    return hashlib.sha1(b'blob %d\0' % len(datos) + datos).hexdigest()


def en_git(huellas, repos):
    """Cuáles de esos contenidos tiene algún clon. Una sola consulta: los demás clones entran como almacenes alternos."""
    if not huellas:
        return set()
    salida = git(repos[0], 'cat-file', '--batch-check=%(objectname) %(objecttype)', entrada='\n'.join(huellas).encode() + b'\n',
                 GIT_ALTERNATE_OBJECT_DIRECTORIES=':'.join(repo + '/.git/objects' for repo in repos))
    return {linea.split()[0] for linea in salida.split('\n') if linea.endswith(' blob')}


def algo_sin_guardar(ruta, repos, rutas):
    """Un archivo de una copia nuestra cuyo contenido no está en ningún clon, o ''.

    Es copia nuestra si trae un archivo con la ruta de uno nuestro o con el mismo contenido. Un contenido muy corto lo
    tiene cualquiera. No intenta distinguir código de salidas: una lista de extensiones siempre deja fuera alguna.
    """
    archivos, nuestra, suelto = [], False, ''
    for carpeta, hijas, nombres in os.walk(ruta):
        resta()
        hijas[:] = [h for h in hijas if h not in ('node_modules', '.git', '__pycache__')]
        for nombre in nombres:
            hijo = os.path.join(carpeta, nombre)
            if os.path.isfile(hijo) and not os.path.islink(hijo) and os.path.getsize(hijo):
                partes = os.path.relpath(hijo, RAIZ).split('/')
                nuestra |= any('/'.join(partes[i:]) in rutas for i in range(len(partes) - 1))
                archivos.append(hijo)
    # Por lotes: en una copia nuestra suele bastar el primero, y las hay con decenas de miles de archivos.
    for i in range(0, len(archivos), LOTE):
        lote = {huella(hijo): hijo for hijo in archivos[i:i + LOTE]}
        guardados = en_git(lote, repos)
        nuestra = nuestra or any(os.path.getsize(lote[h]) > 200 for h in guardados)
        suelto = suelto or next((hijo for h, hijo in lote.items() if h not in guardados), '')
        if nuestra and suelto:
            return suelto
    return ''


def juzgar(nombre, medida, citados, en_uso, protegidos, repos, rutas):
    """Por qué se queda, o '' si se puede borrar."""
    ruta = os.path.join(RAIZ, nombre)
    abiertas, en_ordenes = en_uso
    if any(fnmatch.fnmatch(nombre, p) for p in protegidos):
        return 'protegido'
    if not NOMBRE.fullmatch(b'/tmp/' + os.fsencode(nombre)) or nombre.endswith('.'):
        return 'nombre que la regla no sabe buscar en hilos, encargos y procesos'
    if ruta in abiertas or nombre in en_ordenes:
        return 'en uso'
    if nombre in citados and time.time() - medida['ultimo'] < HORAS_NOMBRADO * 3600:
        return 'lo nombra un hilo abierto o un encargo'
    llaves = {huella(llave): llave for llave in medida['llaves']}
    for solo_aqui in llaves.keys() - en_git(llaves, repos):
        return 'posible llave: ' + os.path.relpath(llaves[solo_aqui], RAIZ)
    for copia in medida['copias']:
        motivo = copia_sin_guardar(copia)
        if motivo:
            return 'Git: ' + motivo
    if os.path.isdir(ruta):
        suelto = algo_sin_guardar(ruta, repos, rutas)
        if suelto:
            return 'copia nuestra con algo que Git no tiene: ' + os.path.relpath(suelto, RAIZ)
    # Se queda igual. Va aparte y al final para saber cuánto se borraría de más si esto dejara de protegerla.
    for llave in llaves.values():
        return 'posible llave que Git ya tiene: ' + os.path.relpath(llave, RAIZ)
    return ''


def leer_json(ruta):
    try:
        with open(ruta) as f:
            return json.load(f)
    except (FileNotFoundError, ValueError):
        return {}


def guardar_json(ruta, dato):
    with open(ruta + '.nuevo', 'w') as f:
        json.dump(dato, f)
    os.replace(ruta + '.nuevo', ruta)


def anotar(accion, medida=None, nombre='', motivo=''):
    linea = '\t'.join([time.strftime('%FT%TZ', time.gmtime()), accion, f"{medida['bytes'] / 2**30:.4f}" if medida else '', nombre, motivo])
    with open(ESTADO + '/registro.tsv', 'a', errors='surrogateescape') as f:
        f.write(linea + '\n')


def lista_de_protegidos():
    try:
        with open(ESTADO + '/protegidos.txt') as f:
            return PROTEGIDOS + [linea.strip() for linea in f if linea.strip() and not linea.startswith('#')]
    except OSError as error:
        raise SinLectura(f'protegidos.txt: {error}')


def borrar(ruta):
    """Lo que falló, o ''. Una carpeta puede quedar a medias, por ejemplo si trae otra sin permiso de escritura."""
    try:
        if os.path.isdir(ruta):
            shutil.rmtree(ruta)
        else:
            os.unlink(ruta)
    except OSError as error:
        return f'{type(error).__name__}: {error.filename}'
    return ''


def tren_ocupado():
    """Si hay que cederle la vuelta. Las partes del tren corren en el grupo `suites`, junto con pruebas de iPhone que tampoco conviene estorbar."""
    try:
        tareas = json.loads(correr(['pueue', 'status', '--json', '--group', 'suites']))['tasks'].values()
        # El estado es un texto (`Queued`) o un objeto con su nombre como única llave (`{"Running": …}`).
        return any(t['group'] == 'suites' and {'Running', 'Queued'} & set([t['status']] if isinstance(t['status'], str) else t['status'])
                   for t in tareas)
    except (ValueError, KeyError, TypeError, AttributeError) as error:
        raise SinLectura(f'pueue: {type(error).__name__}')


def por_turno():
    """Las entradas de RAIZ, empezando después de la que cortó la pasada anterior: así una muy lenta no tapa a las demás."""
    corte = leer_json(ESTADO + '/corte.json').get('nombre', '')
    return sorted(os.scandir(RAIZ), key=lambda e: (e.name <= corte, e.name))


def pasada():
    encendido = os.path.exists(ESTADO + '/encendido')
    freno = 'carga alta' if os.getloadavg()[0] > CARGA_MAXIMA else 'el grupo suites tiene trabajo' if tren_ocupado() else ''
    if freno:
        anotar('sin-pasada', motivo=freno)
        return freno
    (citados, ilegibles), protegidos, (repos, rutas) = nombrados(), lista_de_protegidos(), clones()
    en_uso = uso()
    ensayo, sigue, juicios = leer_json(ESTADO + '/ensayo.json'), {}, []
    limite = time.time() - HORAS * 3600
    entradas, corte, faltan = por_turno(), {}, 0
    for i, entrada in enumerate(entradas):
        nombre, ruta = entrada.name, entrada.path
        try:
            s = entrada.stat(follow_symlinks=False)
            if s.st_uid != os.getuid() or not (stat.S_ISDIR(s.st_mode) or stat.S_ISREG(s.st_mode)):
                continue
            quien = [s.st_dev, s.st_ino]
            propuesta = ensayo.get(nombre)
            medida = medir(ruta, limite)
            if propuesta and propuesta['quien'] == quien and (medida is None or ruta in en_uso[0]):
                anotar('usada-después', motivo=f"la propuse el {propuesta['cuando']}", nombre=nombre)
            if medida is None:
                continue
            motivo = juzgar(nombre, medida, citados, en_uso, protegidos, repos, rutas)
            if not motivo and encendido:
                # Poner otra entrada en su lugar también cambia la medida: moverla le renueva el ctime.
                igual, en_uso = medir(ruta) == medida, uso()
                if os.path.exists(ESTADO + '/apagado'):
                    break
                if not igual or ruta in en_uso[0] or nombre in en_uso[1]:
                    motivo = 'cambió durante la pasada'
                else:
                    fallo = borrar(ruta)
                    if fallo:
                        motivo = 'borrada a medias: ' + fallo
                        anotar('borrada-a-medias', medida, nombre, fallo)
        except FileNotFoundError:
            continue
        except SinTiempo:
            corte, faltan = dict(nombre=nombre), len(entradas) - i
            sigue.update((e.name, ensayo[e.name]) for e in entradas[i:] if e.name in ensayo)
            break
        except (OSError, SinLectura) as error:
            medida, motivo = dict(bytes=0), f'no se pudo comprobar: {error}'
        juicios.append((motivo or ('borrada' if encendido else 'borraría'), medida['bytes'], nombre))
        if motivo:
            continue
        if encendido:
            anotar('borrada', medida, nombre)
        else:
            if not propuesta or propuesta['quien'] != quien:
                propuesta = dict(quien=quien, cuando=time.strftime('%FT%TZ', time.gmtime()))
                anotar('borraría', medida, nombre)
            sigue[nombre] = propuesta
    guardar_json(ESTADO + '/ensayo.json', sigue)
    guardar_json(ESTADO + '/corte.json', corte)
    with open(ESTADO + '/ultima.tsv', 'w', errors='surrogateescape') as f:
        f.writelines(f'{motivo}\t{tamano / 2**30:.4f}\t{nombre}\n' for motivo, tamano, nombre in sorted(juicios, key=lambda j: -j[1]))
    cuenta, bytes_de = collections.Counter(), collections.Counter()
    for motivo, tamano, _ in juicios:
        cuenta[motivo.split(':')[0]] += 1
        bytes_de[motivo.split(':')[0]] += tamano
    resumen = [f'{n} {m} ({bytes_de[m] / 2**30:.2f} GiB)' for m, n in cuenta.most_common()] + [f'{len(ilegibles)} encargos ilegibles'] * bool(ilegibles)
    resumen += [f'cortada a los {PASADA_S} s, faltan {faltan}'] * bool(faltan)
    anotar('pasada', motivo='; '.join(['encendido' if encendido else 'ensayo'] + resumen))
    return ''


def contar_salto(motivo):
    """Avisa cada HORAS_DE_AVISO mientras no haya pasada, por el motivo que sea. Avisar no cambia los frenos."""
    archivo, ahora = ESTADO + '/saltos.json', time.time()
    salto = (leer_json(archivo) or dict(desde=ahora, aviso=ahora)) if motivo else {}
    if motivo and ahora - salto['aviso'] >= HORAS_DE_AVISO * 3600:
        texto = f"{(ahora - salto['desde']) / 3600:.0f} h sin limpiar temporales: {motivo}"
        script = 'on run argv\ndisplay notification (item 1 of argv) with title "Temporales"\nend run'
        try:
            subprocess.run(['osascript', '-e', script, texto], check=True, timeout=10, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            salto['aviso'] = ahora
            anotar('aviso', motivo=texto)
        except (OSError, subprocess.SubprocessError) as error:
            anotar('aviso-sin-entregar', motivo=f'{texto} ({type(error).__name__})')
    guardar_json(archivo, salto)


def main():
    global FIN
    FIN = time.monotonic() + PASADA_S
    os.nice(15)
    # Disco en el nivel más bajo (IOPOL_THROTTLE) también cuando se corre a mano, sin el plist. Lo heredan git y lsof.
    ctypes.CDLL(None).setiopolicy_np(0, 0, 3)
    os.makedirs(ESTADO, exist_ok=True)
    if os.path.exists(ESTADO + '/apagado'):
        return 0
    try:
        motivo, codigo = pasada(), 0
    except SinLectura as error:
        motivo, codigo = str(error), 3
        anotar('sin-lectura', motivo=motivo)
    contar_salto(motivo)
    return codigo


if __name__ == '__main__':
    sys.exit(main())
