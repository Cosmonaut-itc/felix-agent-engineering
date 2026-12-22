"""Interruptor de las pruebas rápidas en Boat y lanzador de las dirigidas de Hasito y Jale."""
import argparse
from collections import Counter, namedtuple
from contextlib import nullcontext
import json
import os
from pathlib import Path
import re
import signal
import subprocess
import sys
import time

REPOS = ('hasito', 'jale', 'mitote')
SENALES = (signal.SIGTERM, signal.SIGHUP, signal.SIGINT)
RAPIDAS = ('dirigida-', 'repro-', 'diag-')
ESPERA_S = '240'
# Un verde de Boat que no cuenta. Distinto de los códigos de run.sh (2, 64, 75, 79, 124 y 130).
NO_CUENTA = 77
# Error del recibo cuando alguien cortó sólo a run.py con SIGINT.
INTERRUMPIDA = 'espera Boat interrumpida'
JALE_MODOS = ('api-unit', 'web-unit', 'contract', 'e2e')
# Ajustes que sólo entiende el desk de Jale: Boat no los lleva a la VM.
JALE_SOLO_DESK = ('REMOTE_RUN_', 'SIMULACION_AZAR_', 'E2E_WORKERS', 'CONTRACT_FAILURE_POLICY', 'CONTRACT_SHARDS')
# Causa que el lanzador de Jale escribe sólo cuando venció la espera sin despachar nada.
JALE_SIN_LUGAR = 'capacidad-agotada: '
USO = '''Uso:
  boat-rapidas encender|apagar|estado [hasito|jale|mitote]
  boat-rapidas --worktree RUTA --etiqueta dirigida-… [opciones de scripts/mini/run.sh]
               [--omitidas-esperadas N] [--sin-pruebas]
  boat-rapidas jale [--worktree RUTA] LOG api-unit|web-unit|contract|e2e SHA FILTRO…'''


def archivo(repo):
    base = os.environ.get('XDG_CONFIG_HOME') or Path.home() / '.config'
    return Path(base) / f'{repo}-pruebas' / 'boat'


def encendido(repo):
    try:
        return archivo(repo).read_text().strip() == '1'
    except (OSError, UnicodeError):
        return False


def cambiar(repo, valor):
    destino = archivo(repo)
    destino.parent.mkdir(parents=True, exist_ok=True)
    temporal = destino.with_name(f'.boat.{os.getpid()}')
    temporal.write_text(valor + '\n')
    os.replace(temporal, destino)


def interruptor(accion, repos):
    for repo in repos:
        if accion != 'estado':
            cambiar(repo, '1' if accion == 'encender' else '0')
        print(f'{repo}\t{"encendido" if encendido(repo) else "apagado"}')
    return 0


Resumen = namedtuple('Resumen', 'corredor ejecutadas omitidas')
ANSI = re.compile(r'\x1b\[[0-?]*[ -/]*[@-~]')
# `pnpm -r` y turbo anteponen a cada línea el paquete y la tarea.
PREFIJO = re.compile(r'^@?[\w./-]+(?:[:#]| )test[\w:.-]*: ?', re.M)
_PARTES = r'\d+ [a-z][a-z ]*(?:, \d+ [a-z][a-z ]*)*'
# No empieza tras una coma: sería otra parte del mismo resumen, y probar cada una frena una línea larga.
PYTEST = re.compile(rf'(?:^|(?<=[^,] ))(?P<p>no tests ran|{_PARTES}) in [\d.]+s(?: \([\d:]+\))?(?= =|\s*$)', re.M)
PYTEST_ALGO = re.compile(r'\d+ (?:passed|failed|skipped|deselected|xfailed|xpassed|errors?)\b')
PYTEST_AVISOS = re.compile(r'(?:=+ )?\d+ warnings? in ')
UNITTEST = re.compile(r'^Ran (\d+) tests? in [\d.]+s\n+(?:OK|FAILED|NO TESTS RAN)(?: \((.*)\))?$', re.M)
# Lo que unittest muestra de cada prueba que corrió: `.` o `x` en la última línea antes del resumen, o su línea con `-v`.
UNITTEST_CORRIO = re.compile(r'^[.sx]+(?=\n-+\n\Z)|^test\w* \(.*\) \.\.\. (?:ok|expected failure)$', re.M)
VITEST = re.compile(r'^ *Tests  (?:no tests|(\d+ [a-z][\w |]*) \((\d+)\))$|^No test files found', re.M)
NODE = re.compile(r'^[ℹ#] tests (\d+)\n(?:[ℹ#] suites \d+\n)?[ℹ#] pass \d+\n[ℹ#] fail \d+\n[ℹ#] cancelled \d+\n'
                  r'[ℹ#] skipped (\d+)\n[ℹ#] todo (\d+)$', re.M)
# node --test da por pasada, con su ruta por nombre y sin sangría, la prueba de un archivo que no registra ninguna. Son las
# rutas que Node busca, y `.spec`. Delante de ✔ puede ir pegado lo que imprimió el archivo.
NODE_VACIO = re.compile(r'(?:(?<! )✔|^ok \d+ -) (?:(?:.*/)?(?:test/.*|test(?:-[^/\n]*)?)|.*[._-](?:test|spec))\.[cm]?[jt]sx?'
                        r'(?: \([\d.]+ms\))?$', re.M)
# Node marca así toda prueba o grupo omitido o por hacer. Los grupos no suman en `skipped` ni en `todo`.
NODE_OMITIDA = re.compile(r'[✔﹣⚠] .* \([\d.]+ms\) # |^ *(?:not )?ok \d+ - .*(?<!\\)# (?:SKIP|TODO)\b', re.M)
BUN = re.compile(r'((?:^(?: *\d+ (?:pass|fail|skip|todo|filtered out|expect\(\)|errors?|snapshots?)|snapshots: )[^\n]*\n){1,12})'
                 r'^Ran \d+ tests? across|^error: regex .* matched 0 tests|^The following filters did not match any test files', re.M)
PLAYWRIGHT = re.compile(r'(?:^  \d+ (?:failed|interrupted|flaky|skipped|did not run|passed \([\d.]+m?[smh]\))$\n?(?:^    .*\n|^\n)*)+'
                        r'|^Error: No tests found', re.M)
TAP = re.compile(r'^TAP version 1[34]$', re.M)
TAP_PRUEBA = re.compile(r'^ *(?:not )?ok \d+\b.*$', re.M)
TAP_PLAN = re.compile(r'^ *1\.\.(\d+)', re.M)
# Lo que cada corredor imprime al arrancar o al empezar su resumen. TAP se revisa aparte, por tramos.
ARRANQUES = {
    'pytest': re.compile(r'^=+ test session starts =+$', re.M),
    'unittest': re.compile(r'^Ran \d+ tests? in ', re.M),
    'vitest': re.compile(r'^ *(?:RUN|DEV)  v\d', re.M),
    'node': re.compile(r'^[ℹ#] tests \d+$', re.M),
    'bun': re.compile(r'^bun test v\d', re.M),
    'playwright': re.compile(r'^Running \d+ tests? using \d+ workers?', re.M),
}
BUN_CIERRE = re.compile(r'^Ran \d+ tests? across', re.M)


def cuantas(texto, nombres):
    return sum(int(n) for n in re.findall(rf'(\d+) (?:{nombres})\b', texto or ''))


def leer_resumenes(texto):
    """Lee el registro completo. Devuelve (resúmenes, corredores que arrancaron y no dejaron el suyo).

    Omitida es también la prueba por hacer (`todo`); las que un filtro deja fuera de pytest o bun, no.
    """
    texto = PREFIJO.sub('', ANSI.sub('', texto).replace('\r\n', '\n'))
    resumenes = []

    def anotar(corredor, ejecutadas, omitidas=0):
        resumenes.append(Resumen(corredor, max(ejecutadas, 0), omitidas))

    for m in PYTEST.finditer(texto):
        inicio = texto.rfind('\n', 0, m.start()) + 1
        if m['p'] == 'no tests ran' or PYTEST_ALGO.search(m['p']) or PYTEST_AVISOS.match(texto, inicio):
            anotar('pytest', cuantas(m['p'], 'passed|failed|xfailed|xpassed'), cuantas(m['p'], 'skipped|subtests skipped'))
    desde = 0
    for m in UNITTEST.finditer(texto):
        omitidas = sum(map(int, re.findall(r'skipped=(\d+)', m[2] or '')))
        # Un `SkipTest` en `setUpClass` o en `subTest` suma en skipped y no en Ran: la resta puede quedarse corta.
        corrieron = sum(1 if v[0] == 't' else len(v) - v.count('s') for v in UNITTEST_CORRIO.findall(texto, desde, m.start()))
        anotar('unittest', max(int(m[1]) - omitidas, corrieron), omitidas)
        desde = m.end()
    for m in VITEST.finditer(texto):
        ejecutadas = cuantas(m[1], 'passed|failed|expected fail')
        anotar('vitest', ejecutadas, int(m[2] or 0) - ejecutadas)
    desde = 0
    for m in NODE.finditer(texto):
        omitidas = int(m[2]) + int(m[3])
        marcadas = len(NODE_OMITIDA.findall(texto, desde, m.start()))
        anotar('node', int(m[1]) - omitidas - len(NODE_VACIO.findall(texto, desde, m.start())), max(omitidas, marcadas))
        desde = m.end()
    for m in BUN.finditer(texto):
        anotar('bun', cuantas(m[1], 'pass|fail'), cuantas(m[1], 'skip|todo'))
    for m in PLAYWRIGHT.finditer(texto):
        # Sólo las líneas del resumen: debajo van sangrados los títulos de las pruebas.
        bloque = '\n'.join(re.findall(r'^  \d.*', m[0], re.M))
        anotar('playwright', cuantas(bloque, 'passed|failed|flaky|interrupted'), cuantas(bloque, 'skipped|did not run'))
    dejaron = Counter(r.corredor for r in resumenes)
    cortados = [c for c, arranque in ARRANQUES.items() if len(arranque.findall(texto)) > dejaron[c]]
    bloques_bun = sum(m[1] is not None for m in BUN.finditer(texto))
    if 'bun' not in cortados and len(BUN_CIERRE.findall(texto)) > bloques_bun:
        cortados.append('bun')
    for tramo in TAP.split(texto)[1:]:
        if re.search(r'^# tests \d+$', tramo, re.M):
            continue  # Pie de node --test: ya se contó, o quedó cortado, arriba.
        lineas, planes = TAP_PRUEBA.findall(tramo), TAP_PLAN.findall(tramo)
        if not planes or len(lineas) != sum(map(int, planes)) or re.search(r'^ *Bail out!', tramo, re.M):
            cortados.append('tap')
            continue
        pruebas = [linea for linea in lineas if not linea.endswith('{')]
        omitidas = sum(bool(re.search(r'(?i)(?<!\\)# (?:skip|todo)\b', linea)) for linea in pruebas)
        anotar('tap', len(pruebas) - omitidas, omitidas)
    return resumenes, cortados


# Para avisar antes basta con que el guion nombre un corredor en cualquier parte.
NOMBRA_CORREDOR = re.compile(r'\b(?:pytest|unittest|vitest|playwright)\b|\btest_\w+\.py\b|--test\b|'
                             r'\b(?:bun|npm|pnpm|yarn|turbo)\b.*\btest\b')


# `vitest` como orden, no como parte de un archivo, o una tarea `test` del paquete. `bun test` es otro corredor.
LANZA_VITEST = re.compile(r'(?<![\w.-])vitest(?![\w.-])|'
                          r'\b(?:npm|pnpm|yarn|turbo|bun[^;|&\n]* run)\b[^;|&\n]*\stest(?::[\w:-]+)?(?![^\s\'")])')
# Tras ` -- ` Vitest ya no lee opciones, y tras `#` no hay orden.
FILTRO_VITEST = re.compile(r'(?:(?!\s--\s)[^;|&\n#])*\s(?:-t|--testNamePattern)(?![\w-])')


def filtra_vitest(guion):
    """¿Consta que el único paso de Vitest del guion lleva `-t`? Ante la duda, no: sus omitidas cuentan."""
    # verificar.py anuncia cada orden en un echo antes de correrla.
    guion = re.sub(r'^echo "VERIFICAR_CHECK_INICIO .*\n', '', guion.replace('\\\n', ' '), flags=re.M)
    lanzados = list(LANZA_VITEST.finditer(guion))
    if len(lanzados) != 1 or not FILTRO_VITEST.match(guion, lanzados[0].end()):
        return False
    antes = guion[:lanzados[0].start()].rpartition('\n')[2]
    return not re.search(r'#|\b(?:echo|printf)\b', antes)


def juzgar(texto, guion='', omitidas=None, sin_pruebas=False):
    """¿El registro de una corrida que salió con 0 vale como verde? `motivo` vacío: sí."""
    resumenes, cortados = leer_resumenes(texto)
    # Vitest cuenta como omitidas las que `-t` deja fuera.
    de_vitest = [r.omitidas for r in resumenes if r.corredor == 'vitest']
    fuera = de_vitest[0] if len(de_vitest) == 1 and filtra_vitest(guion) else 0
    ejecutadas = sum(r.ejecutadas for r in resumenes)
    cuentan = sum(r.omitidas for r in resumenes) - fuera
    vacios = [r.corredor for r in resumenes if not r.ejecutadas]
    maximo = omitidas or 0
    leido = f'{ejecutadas} ejecutadas y {cuentan} omitidas (resúmenes: {len(resumenes)})'
    motivo = ''
    if cortados:
        motivo = f'arrancó y no dejó un resumen completo: {", ".join(cortados)}; busca en el registro dónde se cortó'
    elif not resumenes and not sin_pruebas:
        motivo = 'ningún resumen de pruebas legible; si el comando no corre pruebas, añade --sin-pruebas (tras verificar.py, BOAT_RAPIDAS_SIN_PRUEBAS=1)'
    elif vacios:
        motivo = f'un resumen de {vacios[0]} dice 0 pruebas ejecutadas; revisa sus archivos, su filtro o por qué se omiten'
    elif cuentan > maximo:
        motivo = (f'el máximo de omitidas era {maximo}; si son las previstas, añade --omitidas-esperadas {cuentan} '
                  f'(tras verificar.py, BOAT_RAPIDAS_OMITIDAS_ESPERADAS={cuentan})')
    return dict(cuenta=not motivo, motivo=motivo, leido=leido, ejecutadas=ejecutadas, omitidas=cuentan, omitidas_por_filtro=fuera,
                omitidas_esperadas=omitidas, sin_pruebas=sin_pruebas, resumenes=[list(r) for r in resumenes])


def contar(registro, destino, guion='', omitidas=None, sin_pruebas=False):
    """Revisa un verde de Boat, deja el conteo en `destino` y devuelve 0 o NO_CUENTA.

    Hoy sólo la usa Hasito. Para Jale basta esta línea antes de devolver su código en `lanzar_jale`:
    `codigo = codigo or contar(log, Path(f'{log}.conteo.json'))`
    """
    try:
        conteo = juzgar(registro.read_text(encoding='utf-8', errors='replace'), guion, omitidas, sin_pruebas)
    except OSError as error:
        conteo = dict(cuenta=False, leido=f'no pude leer {registro} ({error.strerror})', omitidas_esperadas=omitidas,
                      sin_pruebas=sin_pruebas, motivo='sin registro no consta qué corrió; relanza la prueba')
    codigo = conteo['codigo'] = 0 if conteo['cuenta'] else NO_CUENTA
    declarado = [f'--omitidas-esperadas {omitidas}'] * (omitidas is not None) + ['--sin-pruebas'] * sin_pruebas
    detalle = conteo['leido'] + (f'; {conteo["omitidas_por_filtro"]} más fuera del filtro' if conteo.get('omitidas_por_filtro') else '')
    detalle += f' (declarado: {" ".join(declarado)})' if declarado else ''
    if codigo:
        print(f'boat-rapidas: el verde no cuenta: {detalle}; {conteo["motivo"]}', file=sys.stderr, flush=True)
    else:
        print(f'boat-rapidas: verde: {detalle}', file=sys.stderr, flush=True)
    try:
        destino.write_text(json.dumps(conteo, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    except OSError as error:
        print(f'boat-rapidas: no pude guardar {destino} ({error.strerror})', file=sys.stderr, flush=True)
    return codigo


def leer_guion(ruta):
    try:
        return Path(ruta).read_text(encoding='utf-8', errors='replace')
    except OSError:
        return ''


def natural(texto):
    if not re.fullmatch(r'[0-9]+', texto):
        raise argparse.ArgumentTypeError('debe ser un entero desde 0')
    return int(texto)


def opciones(argumentos):
    """Separa lo que decide el lanzador; el resto pasa intacto a run.sh."""
    parser = argparse.ArgumentParser(prog='boat-rapidas', usage=USO, allow_abbrev=False)
    fijas = ('worktree', 'etiqueta', 'evidencia')
    for opcion in fijas:
        parser.add_argument('--' + opcion, required=True)
    parser.add_argument('--entorno', choices=('auto', 'boat', 'desk', 'mini'), default='auto')
    # verificar.py y rojo.py no pasan opciones al lanzador, pero sí su entorno.
    parser.add_argument('--omitidas-esperadas', type=natural, default=os.environ.get('BOAT_RAPIDAS_OMITIDAS_ESPERADAS') or None)
    parser.add_argument('--sin-pruebas', action='store_true', default=os.environ.get('BOAT_RAPIDAS_SIN_PRUEBAS') == '1')
    propias, resto = parser.parse_known_args(argumentos)
    for palabra in resto:
        # run.sh sí admite abreviaturas: una llegaría después y cambiaría el host elegido aquí.
        nombre = palabra.split('=')[0]
        if len(nombre) > 2 and any(('--' + opcion).startswith(nombre)
                                 for opcion in (*fijas, 'entorno', 'omitidas-esperadas', 'sin-pruebas')):
            parser.error(f'escribe completa la opción {nombre}')
    return propias, resto + [f'--{opcion}={getattr(propias, opcion)}' for opcion in fijas]


def guion_pedido(resto):
    parser = argparse.ArgumentParser(add_help=False)
    parser.add_argument('--script', default='')
    return leer_guion(parser.parse_known_args(resto)[0].script)


def intentar(orden, entorno, capturar=True):
    """Corre el intento en Boat. Devuelve (código, líneas de stdout si se captura, si llegó una señal)."""
    recibida = []
    proceso = None

    def reenviar(numero, _marco):
        recibida.append(numero)
        if proceso is not None and proceso.poll() is None:
            proceso.send_signal(numero)

    anteriores = {n: signal.signal(n, reenviar) for n in SENALES}
    try:
        proceso = subprocess.Popen(orden, env=entorno, stdout=subprocess.PIPE if capturar else None, text=True)
        if recibida:
            proceso.send_signal(recibida[0])
        lineas = []
        with proceso.stdout or nullcontext(()) as salida:
            for linea in salida:
                # La carpeta se anuncia ya, por si alguien corta la espera y debe reanudar.
                print(linea, end='', file=sys.stderr, flush=True)
                lineas.append(linea)
        codigo = proceso.wait()
    finally:
        # Con las señales retenidas no hay hueco: o quedó anotada, o la recibe el manejador anterior.
        signal.pthread_sigmask(signal.SIG_BLOCK, SENALES)
        for numero, anterior in anteriores.items():
            signal.signal(numero, anterior)
        cortada = bool(recibida)
        signal.pthread_sigmask(signal.SIG_UNBLOCK, SENALES)
    return codigo, lineas, cortada


def rechazada(codigo, lineas):
    """¿Consta que Boat no arrancó nada? Devuelve (sí o no, carpeta, motivo).

    run.sh imprime la carpeta antes de pedir lugar: sin carpeta no hubo intento. Con ella, un
    rechazo limpio sale con 75 y un recibo sin ID ni orden para reanudar. Lo demás es ambiguo.
    """
    if not lineas:
        return codigo in (2, 75), None, 'el lanzador de esta rama no admite Boat'
    carpeta = Path(lineas[0].rstrip('\n'))
    try:
        recibo = json.loads((carpeta / 'recibo.json').read_text())
        limpio = (codigo == 75 and recibo['run_id'] is None and recibo['evidencia_completa'] is False
                  and 'resume_command' not in recibo and recibo.get('error') != INTERRUMPIDA)
        return limpio, carpeta, recibo.get('error') or 'sin motivo'
    except (OSError, ValueError, KeyError, TypeError):
        return False, carpeta, 'recibo ilegible'


def completa(carpeta):
    try:
        return json.loads((carpeta / 'recibo.json').read_text())['evidencia_completa'] is True
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return False


def lanzar(argumentos):
    propias, resto = opciones(argumentos)
    run = ['bash', str(Path(propias.worktree) / 'scripts/mini/run.sh')]
    respaldo = 'auto' if propias.entorno == 'boat' else propias.entorno
    entorno = dict(os.environ)
    if entorno.get('REMOTE_RUN_HOST') == 'boat':
        del entorno['REMOTE_RUN_HOST']
    if propias.entorno in ('auto', 'boat') and encendido('hasito') and propias.etiqueta.startswith(RAPIDAS):
        en_boat = {k: v for k, v in entorno.items() if k != 'REMOTE_RUN_HOST'}
        en_boat.setdefault('SEN_BOAT_ESPERAR', ESPERA_S)
        if not propias.sin_pruebas and not NOMBRA_CORREDOR.search(guion_pedido(resto)):
            print('boat-rapidas: el guion no nombra ningún corredor de pruebas conocido; si no corre pruebas, añade '
                  f'--sin-pruebas o su verde saldrá con {NO_CUENTA}', file=sys.stderr, flush=True)
        codigo, lineas, cortada = intentar([*run, '--entorno', 'boat', *resto], en_boat)
        limpia, carpeta, motivo = rechazada(codigo, lineas)
        if cortada or not limpia:
            sys.stdout.writelines(lineas)
            if codigo == 0 and not cortada and completa(carpeta):
                return contar(carpeta / 'remoto.log', carpeta / 'conteo.json', leer_guion(carpeta / 'script.sh'),
                              propias.omitidas_esperadas, propias.sin_pruebas)
            return codigo if codigo >= 0 else 128 - codigo
        if carpeta is not None:
            # verificar.py lee <evidencia>/*/recibo.json y espera uno solo.
            aparte = carpeta.parent / 'boat-rechazos'
            aparte.mkdir(exist_ok=True)
            carpeta.rename(aparte / carpeta.name)
        print(f'boat-rapidas: Boat no la tomó ({motivo}); sigue en {respaldo}', file=sys.stderr, flush=True)
    if propias.sin_pruebas or propias.omitidas_esperadas is not None:
        print('boat-rapidas: fuera de Boat se ignoran --omitidas-esperadas y --sin-pruebas', file=sys.stderr, flush=True)
    orden = [*run, '--entorno', respaldo, *resto]
    sys.stdout.flush()
    os.execvpe(orden[0], orden, entorno)


def jale_solo_desk(run, pedido, entorno):
    """Por qué esta corrida no va a Boat; vacío si cabe. No usa la red de Boat ni reserva nada."""
    _log, modo, sha, *filtros = pedido
    if not encendido('jale'):
        return 'interruptor apagado'
    if modo not in JALE_MODOS or not filtros:
        return 'sólo van a Boat api-unit, web-unit, contract y e2e con filtro'
    if not re.fullmatch('[0-9a-f]{40}', sha):
        return 'Boat pide el SHA completo'
    if entorno.get('SEN_RUN_OWNER') == 'pao-tren':
        return 'el tren usa su propio camino'
    fijados = sorted(k for k, v in entorno.items() if v and k.startswith(JALE_SOLO_DESK))
    if fijados:
        return 'Boat no lleva ' + ', '.join(fijados)
    if subprocess.run([*run, '--comprobar-lanzador'], env=entorno, stdout=sys.stderr).returncode:
        return 'el lanzador de Jale está atrasado'
    return ''


def reservar(ruta):
    """Crea la marca del log o falla si ya existe. Vuelve cuando está en disco."""
    for abrir in ((ruta, os.O_CREAT | os.O_EXCL | os.O_WRONLY), (ruta.parent, os.O_RDONLY)):
        descriptor = os.open(*abrir, 0o600)
        try:
            os.fsync(descriptor)
        finally:
            os.close(descriptor)


def lanzar_jale(argumentos):
    parser = argparse.ArgumentParser(prog='boat-rapidas jale', usage=USO, allow_abbrev=False)
    parser.add_argument('--worktree', default='.')
    parser.add_argument('pedido', nargs=argparse.REMAINDER)
    propias = parser.parse_args(argumentos)
    pedido = propias.pedido
    if len(pedido) < 3:
        parser.error('faltan LOG, MODO o SHA')
    log = Path(pedido[0])
    pendiente = Path(pedido[0] + '.boat-pendiente')
    rechazo = Path(pedido[0] + '.boat-rechazo')
    # Va antes de elegir host: el desk vacía el log, y una corrida pendiente puede seguir en Boat.
    if any(ruta.exists() for ruta in (log, pendiente, rechazo)):
        print(f'boat-rapidas: {log} ya tiene una corrida; usa otro log', file=sys.stderr)
        return 2
    # Con un ID repetido, Boat admitiría otra vez la corrida que ya bajó al desk.
    if os.environ.get('SEN_RUN_ID'):
        print('boat-rapidas: quita SEN_RUN_ID; cada lanzamiento es una corrida nueva', file=sys.stderr)
        return 2
    # Queda aunque Jale no logre escribir su recibo: sin ella, un reintento correría la prueba dos veces.
    try:
        reservar(Path(pedido[0] + '.boat-rapidas'))
    except OSError as error:
        print(f'boat-rapidas: no pude reservar {log} ({error.strerror}); usa otro log', file=sys.stderr)
        return 2
    run = ['bash', str(Path(propias.worktree) / 'scripts/test-hosts/run-remote.sh')]
    entorno = dict(os.environ)
    en_boat = {**entorno, 'SEN_BOAT_PRIORIDAD': 'otra'}
    en_boat.setdefault('SEN_RUN_OWNER', 'boat-rapidas')
    en_boat.setdefault('SEN_BOAT_ESPERAR', ESPERA_S)
    # Sin un ID propio, Jale devolvería el resultado anterior de la misma solicitud.
    en_boat['SEN_RUN_ID'] = f'rapidas-{time.strftime("%Y%m%dT%H%M%SZ", time.gmtime())}-{os.getpid()}'
    motivo = jale_solo_desk(run, pedido, en_boat)
    if not motivo:
        codigo, _, cortada = intentar([*run, 'boat', *pedido], en_boat, capturar=False)
        try:
            recibo = json.loads(pendiente.read_text())
            causa, corrida = str(recibo['cause']), recibo['run_id']
        except (OSError, ValueError, KeyError, TypeError):
            causa = corrida = ''
        if cortada or codigo != 75 or log.exists() or not causa.startswith(JALE_SIN_LUGAR):
            if codigo == 75 and corrida and not log.exists():
                print('boat-rapidas: puede seguir en Boat; no la relances. Recupérala con: python3 -I -B '
                      f'{run[1].replace("run-remote.sh", "boat-pilot.py")} recover {corrida} {log}', file=sys.stderr)
            return codigo if codigo >= 0 else 128 - codigo
        pendiente.rename(rechazo)
        motivo = causa + '; no la reintentes, ya sigue ahí'
    # Con `auto`, Jale puede volver a elegir Boat; `desktop` respeta el interruptor.
    print(f'boat-rapidas: va al desk ({motivo})', file=sys.stderr, flush=True)
    orden = [*run, 'desktop', *pedido]
    os.execvpe(orden[0], orden, entorno)


def main(argumentos):
    if argumentos[:1] and argumentos[0] in ('encender', 'apagar', 'estado'):
        repos = argumentos[1:] or REPOS
        if len(repos) <= len(REPOS) and set(repos) <= set(REPOS):
            return interruptor(argumentos[0], repos)
    elif argumentos[:1] == ['jale']:
        return lanzar_jale(argumentos[1:])
    elif argumentos[:1] and argumentos[0].startswith('--') and argumentos[0] != '--help':
        return lanzar(argumentos)
    print(USO, file=sys.stderr)
    return 0 if argumentos == ['--help'] else 2


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))
