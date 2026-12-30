#!/bin/bash
# Limpieza automática de espacio regenerable. La ejecuta launchd cada hora
# (~/Library/LaunchAgents/com.cosmonaut.limpieza-disco.plist).
# Uso manual: limpieza-disco.sh [--dry-run]
#
# Modo emergencia: si al empezar quedan menos de 15 GB libres, los umbrales de
# antigüedad se acortan (entre paréntesis, el valor en emergencia).
# Sólo work tiene otra emergencia: <40 GB, ventana de 1 h (regla temporal hasta
# SEN-7602; antes 6 h) y freno en 60 GB.
# meta identifica la copia de una preparación durante 1 h. Un git-cache instalar
# vivo del dueño de remote-run protege la copia de su corrida a cualquier edad.
# Sin identidad, la preparación veta work durante 1 h (15 min en su emergencia).
# En emergencia, entre 15 min y 1 h, también veta si hay artefactos de git o
# EN_USO no descarta procesos en runs/<id>.
# Antes de borrar cada copia, comprueba el mirror de las corridas con mtime
# posterior a MARCA o ausentes del inventario. Un mirror ilegible veta la copia.
#
# Qué borra:
#   1. ~/remote-run/work/*   sólo las copias no ocultas que ~/bin/pao-inventario.py
#                            marca borrable (inactiva: 7 días sin uso, sin lock, o
#                            lock-huerfano: reserva abandonada, con la misma
#                            antigüedad; en ambos casos sin corridas vivas o
#                            dudosas ni bloqueo global), que sigan sin reserva
#                            viva en .remote-run.lock y sin procesos dentro
#                            según un lsof hecho justo antes de renombrar a
#                            STATE/borrando-* y borrar allí. Nunca
#                            toca entradas ocultas
#                            (.comprador-*, .borrando-*): ésas sólo las trata
#                            borrar_copias.py con autorización explícita.
#      Los espejos hermanos de remote-run (<base>-<hash>) son copias como las
#      demás. Un lock abandonado (reserva sin corrida publicada y vencida, o
#      con corrida terminal o runner muerto) clasifica lock-huerfano y se borra
#      con la misma antigüedad; una reserva viva o no verificable la conserva.
#      Justo antes del rename se toma el candado del espejo
#      (locks/<clave>.lock): si está tomado no se borra; y, bajo ese candado,
#      se revalida la reserva y se retiran el estado (espejos-estado/
#      <espejo>.deps), su .owner y los temporales de su reclamo. El .lock del
#      candado no se quita nunca. La regla 1b retira, con la misma antigüedad,
#      los estados y .owner cuyo espejo ya no existe, y los temporales viejos.
#   2. Temporales de pytest  /private/tmp/bt-*, /private/tmp/gold*, ~/pytest-bt-*
#                            y cualquier carpeta mía de /private/tmp con
#                            subcarpetas popen-gw* (--basetemp de xdist), más los
#                            /private/tmp/wt-* vacíos; con más de 12 h (3 h) sin
#                            tocar, que no sean --basetemp ni cwd de un proceso
#                            vivo ni tengan archivos abiertos.
#   3. ~/remote-run/runs/*   sólo las que el inventario clasifica terminal y
#                            borrable (más de 30 días), no ocultas, con exit y
#                            sin procesos dentro. Corre justo después de la 1.
#      Si el inventario falla, su salida no se valida, hay bloqueo global o no
#      puede descartarse, las reglas 1 y 3 no borran nada en esa pasada y el log
#      dice por qué. Borran desde el directorio padre fijado como cwd.
#      Ninguna otra regla entra en ~/remote-run.
#   4. Caché de Bun          bun pm cache rm, como mucho una vez por semana y sólo
#                            si pasa de 10 GB.
#   5. Worktrees de Codex    ~/.codex/worktrees/* sin tocar en 3 días (1 día), sin
#                            cambios locales, con HEAD ya en el remoto y sin
#                            procesos dentro (git worktree remove); también los
#                            vacíos.
#   6. Scratchpads de Claude /private/tmp/claude-UID/-proyecto/sesión sin ningún
#                            archivo modificado en 3 días (1 día) ni procesos dentro.
#   7. Cachés de Next.js     .next/cache y .next/dev bajo el home (Turbopack escribe
#                            ahí GB por sesión de next dev). Se borran si nadie los
#                            tiene abiertos, nada cambió en 30 min, ningún proceso
#                            tiene su app como cwd, y además pesan más de 1 GB o
#                            llevan 1 día sin tocarse (en emergencia, siempre).
#   8. Simuladores de Xcode  xcrun simctl delete unavailable, una vez por semana.
#   9. Temporales mktemp     directorios propios del home con modo 0700 y sufijo
#                            alfanumérico de 6 a 8 caracteres, con mayúscula y
#                            minúscula y sin forma de palabra capitalizada con
#                            dígitos opcionales. Exige 7 días (2 en emergencia)
#                            sin cambios de mtime ni ctime en todo el árbol.
#                            En STATE/borrando-* repite el recorrido y lsof.
#                            Devuelve el árbol al origen si hay actividad, uso
#                            o error. Se saltan árboles protegidos.
#                            La evidencia de mktemp -d en el home también
#                            caduca a los 7 días sin cambios.
#  10. Pruebas de móvil      ~/.maestro/tests/AAAA-MM-DD_HHMMSS, como mucho una vez
#                            al día y también igual en emergencia. Exige 3 días sin
#                            cambios de mtime ni ctime en todo su contenido, que
#                            ningún proceso la tenga abierta o en su comando y que
#                            no la cite un hilo abierto de T3 ni un encargo con
#                            cambios en los últimos 3 días. Si algo de eso no se
#                            puede leer, esa pasada no borra ninguna.

set -u
export PATH="$HOME/.bun/bin:/usr/local/bin:/opt/homebrew/bin:/usr/bin:/bin:/usr/sbin:/sbin"

DRY=0
[ "${1:-}" = "--dry-run" ] && DRY=1

RR="$HOME/remote-run"
STATE="$HOME/Library/Application Support/limpieza-disco"
LOCK="$STATE/lock"
log() { echo "$(date '+%F %T') $*"; }
# Canal de log separado: ni las sustituciones de comando ni INV_ERR ocultan
# un timeout. El hijo no hereda este descriptor ni los pipes del llamador.
exec 3>&1
RECORRIDO_SEGUNDOS=600
acotado() { # regla, ruta, comando...; descarta stdout de recorridos fallidos
  /usr/bin/python3 -B -c '
import datetime, os, signal, subprocess, sys, tempfile
regla, ruta, limite = sys.argv[1:4]
with tempfile.TemporaryFile() as salida, tempfile.TemporaryFile() as errores:
    try:
        p = subprocess.Popen(sys.argv[4:], stdout=salida, stderr=errores,
                             start_new_session=True, close_fds=True)
        try:
            rc = p.wait(timeout=float(limite))
        except subprocess.TimeoutExpired:
            try:
                os.killpg(p.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            # Un hijo en espera de E/S del kernel puede tardar en morir. No
            # esperamos sin límite ni dejamos que retenga un pipe de la pasada.
            try:
                p.wait(timeout=1)
            except subprocess.TimeoutExpired:
                pass
            os.write(3, (str(datetime.datetime.now().replace(microsecond=0)) +
                         " tope " + limite + " s: " + regla + " ruta " + ruta + "\n").encode())
            rc = 124
    except OSError as exc:
        print(str(exc), file=sys.stderr)
        sys.exit(125)
    # lsof usa 1 para ausencia de archivos. Conservar su stdout permite
    # rechazar una captura parcial incluso si devuelve ese código.
    if rc == 0 or (sys.argv[4] == "lsof" and rc == 1):
        salida.seek(0)
        while True:
            bloque = salida.read(65536)
            if not bloque: break
            sys.stdout.buffer.write(bloque)
    errores.seek(0)
    while True:
        bloque = errores.read(65536)
        if not bloque: break
        sys.stderr.buffer.write(bloque)
    sys.exit(rc if rc >= 0 else 128 - rc)
' "$1" "$2" "$RECORRIDO_SEGUNDOS" "${@:3}"
}
mkdir -p "$STATE" || { log "sin borrar: no pude crear STATE ($STATE)"; exit 1; }
libre_gb() { df -g /System/Volumes/Data | awk 'NR==2{print $4}'; }

borrar() { # $1 = ruta, $2 = motivo
  if [ "$DRY" = 1 ]; then
    log "[dry-run] borraría $1 ($2)"
  else
    rm -rf -- "$1" && log "borrado $1 ($2)"
  fi
}

renombrar_exclusivo() { # $3 opcional: ctime en ns del recorrido previo de la regla 9
  # $4 opcional: comprobar|retirar, con $5 = raíz de remote-run y $6 = inventario.
  # Con $4, el espejo se trata bajo el candado que remote-run toma para reclamarlo:
  # sin candado tomado ni reserva viva; retirar quita también su estado, su .owner y los
  # temporales de su reclamo, pero nunca su .lock.
  # RENAME_EXCL no copia entre volúmenes ni pisa un destino.
  /usr/bin/python3 -B - "$1" "$2" "${3:-}" "${4:-}" "${5:-}" "${6:-}" <<'PY'
import ctypes
import fcntl
import hashlib
import os
from pathlib import Path
import re
import runpy
import stat
import sys
import time

TEMPORAL = re.compile(r'[0-9]{8}-[0-9]{6}-[0-9a-f]{6}')
origen, destino, ctime_antes, modo, raiz, inventario = sys.argv[1:]


def veto(codigo, mensaje):
    print(mensaje, file=sys.stderr)
    sys.exit(codigo)


def candado_del_espejo():
    """El candado de reclamar(): mientras lo tengamos, nadie reclama este espejo a mitad."""
    carpeta = os.path.join(raiz, 'locks')
    try:
        if not stat.S_ISDIR(os.lstat(carpeta).st_mode):
            veto(5, 'locks no es un directorio regular')
    except FileNotFoundError:
        return None, None
    clave = hashlib.sha256(os.path.realpath(origen).encode()).hexdigest()
    abrir = os.O_RDWR | os.O_NOFOLLOW | (os.O_CREAT if modo == 'retirar' else 0)
    try:
        candado = os.open(os.path.join(carpeta, clave + '.lock'), abrir, 0o600)
    except FileNotFoundError:
        return clave, None
    try:
        fcntl.flock(candado, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        veto(3, 'candado del espejo tomado')
    return clave, candado


def sin_reserva_viva(clave):
    inv = runpy.run_path(inventario)
    marcadores = [os.path.join(origen, '.remote-run.lock')]
    if clave:
        marcadores.append(os.path.join(raiz, 'locks', clave + '.owner'))
    for marcador in marcadores:
        try:
            info = os.lstat(marcador)
        except FileNotFoundError:
            continue
        if not stat.S_ISREG(info.st_mode):
            veto(4, 'marcador no regular: ' + marcador)
        with open(marcador, encoding='utf-8', errors='replace') as archivo:
            dueno = archivo.read(256).strip()
        if marcador.endswith('.owner') and not dueno:
            continue
        if not inv['ID_CORRIDA'].fullmatch(dueno) or inv['reserva_viva'](raiz, dueno, Path(marcador), time.time()):
            veto(4, 'reserva viva o marcador no verificable: ' + marcador)


clave = candado = None
if modo:
    clave, candado = candado_del_espejo()
    sin_reserva_viva(clave)
    if modo == 'comprobar':
        sys.exit(0)
libc = ctypes.CDLL(None, use_errno=True)
rename = libc.renamex_np
rename.argtypes = [ctypes.c_char_p, ctypes.c_char_p, ctypes.c_uint]
rename.restype = ctypes.c_int
RENAME_EXCL = 0x00000004
origen_bytes = os.fsencode(origen)
destino_bytes = os.fsencode(destino)
if ctime_antes:
    try:
        if os.lstat(origen).st_ctime_ns != int(ctime_antes):
            sys.exit('el ctime del directorio cambió desde el recorrido')
    except OSError as error:
        sys.exit(f'falló lstat antes del rename: {error}')
if rename(origen_bytes, destino_bytes, RENAME_EXCL) != 0:
    codigo = ctypes.get_errno()
    sys.exit('rename exclusivo falló: ' + os.strerror(codigo))
if ctime_antes:
    try:
        print(os.lstat(destino).st_ctime_ns)
    except OSError as error:
        # El rename ya se hizo. Devuelve el motivo para que el llamante lo revierta.
        print(f'falló lstat tras el rename: {error}')
if modo:
    # Siguen bajo el candado: un reclamo nuevo del mismo nombre no hereda un recibo ajeno.
    # El .lock se conserva siempre: si se quitara mientras otro reclamante lo tiene abierto,
    # el siguiente crearía otro inodo en la misma ruta y habría dos dueños del espejo.
    nombre = os.path.basename(origen)
    sobrantes = [os.path.join(raiz, 'espejos-estado', nombre + sufijo) for sufijo in ('.deps', '.deps.tmp')]
    if clave:
        sobrantes.append(os.path.join(raiz, 'locks', clave + '.owner'))
        try:
            nombres = os.listdir(os.path.join(raiz, 'locks'))
        except OSError:
            nombres = []
        # Temporales del reclamo (<clave>.<id de corrida>): un reclamo a medias de este espejo.
        sobrantes += [os.path.join(raiz, 'locks', n) for n in nombres
                      if n.startswith(clave + '.') and TEMPORAL.fullmatch(n[len(clave) + 1:])]
    for sobrante in sobrantes:
        try:
            os.unlink(sobrante)
        except FileNotFoundError:
            continue
        except OSError as error:
            print(f'no pude retirar {sobrante}: {error}')
        else:
            print(f'retirado {sobrante} (estado del espejo)')
PY
}

# Retira (o sólo comprueba) un espejo de work/ bajo el candado de remote-run.
retirar_espejo() { # $1 = comprobar|retirar, $2 = padre, $3 = nombre, $4 = destino
  local salida estado linea
  salida=$(renombrar_exclusivo "./$3" "$4" "" "$1" "$RR" "$INVENTARIO" 2>&1); estado=$?
  case "$estado" in
    0) while IFS= read -r linea; do [ -z "$linea" ] || log "$linea"; done <<< "$salida" ;;
    3) log "no borro $2/$3: candado del espejo tomado" ;;
    5) log "no borro $2/$3: locks no es un directorio regular" ;;
    4) log "no borro $2/$3: apareció un lock con reserva viva o no verificable: ${salida%%$'\n'*}" ;;
    *) log "no borro $2/$3: falló el retiro hacia $4 (código $estado): ${salida##*$'\n'}" ;;
  esac
  return "$estado"
}

# Un marcador de reserva abandonado (remote-run ya no lo sostiene) no impide borrar la copia.
marcador_abandonado() { # $1 = ruta del marcador .remote-run.lock
  /usr/bin/python3 -B - "$RR" "$1" "$INVENTARIO" <<'PY'
import os
from pathlib import Path
import runpy
import stat
import sys
import time

raiz, marcador, inventario = sys.argv[1:]
try:
    if not stat.S_ISREG(os.lstat(marcador).st_mode):
        sys.exit(1)
    with open(marcador, encoding='utf-8', errors='replace') as archivo:
        dueno = archivo.read(256).strip()
    inv = runpy.run_path(inventario)
    if not inv['ID_CORRIDA'].fullmatch(dueno) or inv['reserva_viva'](raiz, dueno, Path(marcador), time.time()):
        sys.exit(1)
except OSError:
    sys.exit(1)
PY
}

corrida_nueva() {
  local motivo estado
  if [ ! -f "$MARCA" ] || [ -L "$MARCA" ]; then
    log "reglas 1 y 3 sin borrar: MARCA no existe o no es regular"; return 2
  fi
  if [ ! -d "$RR/runs" ] || [ -L "$RR/runs" ]; then
    log "reglas 1 y 3 sin borrar: runs/ no es un directorio regular"; return 2
  fi
  if ! acotado "reglas 1 y 3: corridas nuevas" "$RR/runs" find "$RR/runs" -mindepth 1 -maxdepth 1 -newer "$MARCA" -print0 > "$RUNS_NUEVAS" 2> "$INV_ERR"; then
    log "reglas 1 y 3 sin borrar: falló find de corridas nuevas en runs/"; return 2
  fi
  if [ ! -f "$MARCA" ] || [ -L "$MARCA" ]; then
    log "reglas 1 y 3 sin borrar: MARCA desapareció durante find"; return 2
  fi
  if [ ! -d "$RR/runs" ] || [ -L "$RR/runs" ]; then
    log "reglas 1 y 3 sin borrar: runs/ cambió durante find"; return 2
  fi
  # Reutiliza lector y formato del inventario, incluido cmd multilínea.
  motivo=$(acotado "reglas 1 y 3: corridas fuera del inventario y meta" "$RR/runs" \
    /usr/bin/python3 -B - "$INVENTARIO" "$RUNS_NUEVAS" "$1" "${INV_JSON:-}" "$RR/runs" 2>&1 <<'PY'
from pathlib import Path
import json
import os
import runpy
import sys

try:
    inventario = runpy.run_path(sys.argv[1])
    with open(sys.argv[2], 'rb') as archivo:
        listado = archivo.read()
    if listado and not listado.endswith(b'\0'):
        raise ValueError('listado de corridas nuevas incompleto')
except Exception as exc:
    print('no pude comprobar el listado de runs/ o cargar el inventario: ' + str(exc), file=sys.stderr)
    sys.exit(2)

nuevas = {Path(os.fsdecode(entrada)): 'mtime' for entrada in listado.split(b'\0')[:-1]}
try:
    with open(sys.argv[4], encoding='utf-8') as archivo:
        corridas = json.load(archivo)['corridas']
    if not isinstance(corridas, list):
        raise ValueError('lista de corridas no válida')
    inventariadas = {Path(corrida['ruta']).name for corrida in corridas}
except (OSError, ValueError, KeyError, TypeError):
    # Si la captura ya no se puede leer, conserva la comprobación por mtime.
    inventariadas = None

if inventariadas is not None:
    try:
        for ruta in inventario['listar'](Path(sys.argv[5])):
            if ruta.name not in inventariadas:
                # Si pasa ambos filtros, conserva el motivo mtime.
                nuevas.setdefault(ruta, 'fuera del inventario')
    except (OSError, ValueError) as exc:
        print('no pude listar runs/ para comparar con el inventario: ' + str(exc), file=sys.stderr)
        sys.exit(2)

for ruta, origen in nuevas.items():
    motivo = f'{ruta} ({origen})'
    try:
        mirror = inventario['espejo'](ruta / 'meta')
    except (OSError, ValueError, UnicodeError) as exc:
        sys.exit(f'lectura o formato de meta no válido en {motivo}: {exc}')
    if mirror is None:
        sys.exit('corrida nueva sin meta en ' + motivo)
    if mirror.casefold() == sys.argv[3].casefold():
        sys.exit('corrida nueva asociada a la copia en ' + motivo)
PY
  )
  estado=$?
  if [ "$estado" = 2 ] || [ "$estado" = 124 ] || [ "$estado" = 125 ]; then
    motivo=${motivo:-falló la recomprobación de runs/}
    log "reglas 1 y 3 sin borrar: ${motivo%%$'\n'*}"; return 2
  fi
  if [ "$estado" != 0 ]; then
    log "no borro $RR/work/$1: comprobación de meta falló o vetó la copia: ${motivo%%$'\n'*}"
    return 0
  fi
  return 1
}

borrar_en() {
  local estado
  # El cwd fija el padre aunque después sustituyan su ruta por un symlink.
  (
    cd -P -- "$1" 2>/dev/null || { log "no borro $1/$2: falló cd -P del padre"; exit 1; }
    padre=$(pwd -P) || { log "no borro $1/$2: falló pwd -P del padre"; exit 1; }
    [ "$padre" = "$1" ] && [ -d "./$2" ] && [ ! -L "./$2" ] || {
      log "no borro $1/$2: el padre no es $1 o la entrada cambió"; exit 1;
    }
    if [ "${4:-}" = copia ]; then
      actividad_find=("${COPIA_FIND[@]}")
      if [ "$WORK_EMERG" = 1 ]; then
        # -path interpreta globs aunque su argumento vaya entre comillas.
        # El nombre de la copia es literal; sólo *.lock es un patrón.
        patron_copia=${2//\\/\\\\}
        patron_copia=${patron_copia//\*/\\*}
        patron_copia=${patron_copia//\?/\\?}
        patron_copia=${patron_copia//\[/\\[}
        actividad_find+=(! \( -type d -path "./$patron_copia/.git" \)
          ! \( -type f \( -path "./$patron_copia/.git/index"
            -o -path "./$patron_copia/.git/FETCH_HEAD" -o -path "./$patron_copia/.git/ORIG_HEAD"
            -o \( -path "./$patron_copia/.git/*.lock" ! -path "./$patron_copia/.git/*/*" \) \) \))
      fi
      reciente=$(acotado "regla 1: actividad" "$1/$2" find "./$2" "${actividad_find[@]}" -print -quit 2> "$INV_ERR") || {
        log "no borro $1/$2: falló find de actividad de la copia"; exit 1;
      }
      [ -z "$reciente" ] || { log "no borro $1/$2: algo cambió en los últimos $COPIA_VENTANA"; exit 1; }
      if [ "$WORK_EMERG" = 1 ]; then
        cwd_work_libre "$1/$2" || { log "no borro $1/$2: cwd visible dentro o consulta no verificable"; exit 1; }
      fi
      corrida_nueva "$2"; estado_corridas=$?
      [ "$estado_corridas" = 2 ] && exit 2
      [ "$estado_corridas" = 1 ] || exit 1
      dev_rr=$(stat -f %d "$RR") && dev_state=$(stat -f %d "$STATE") || {
        log "no borro $1/$2: falló stat del filesystem de remote-run o STATE"; exit 1;
      }
      [[ "$dev_rr" =~ ^[0-9]+$ ]] && [ "$dev_rr" = "$dev_state" ] || {
        log "no borro $1/$2: remote-run y STATE no acreditan el mismo filesystem"; exit 1;
      }
      aleatorio=$(openssl rand -hex 8) && [[ "$aleatorio" =~ ^[0-9a-f]{16}$ ]] || {
        log "no borro $1/$2: no pude generar el aleatorio del rename"; exit 1;
      }
      utc=$(date -u +%Y%m%dT%H%M%SZ) && [ -n "$utc" ] || {
        log "no borro $1/$2: no pude fechar el rename en UTC"; exit 1;
      }
      destino="$STATE/borrando-$2-$utc-$aleatorio"
    fi
    en_uso "$1/$2" && { log "no borro $1/$2: aparece en EN_USO o no pudo consultarse"; exit 1; }
    libre_ahora "./$2" || exit 1
    if [ "${4:-}" = copia ]; then
      # No hay recorridos entre estas comprobaciones finales y el rename.
      if [ -e "./$2/.remote-run.lock" ] || [ -L "./$2/.remote-run.lock" ]; then
        marcador_abandonado "./$2/.remote-run.lock" || { log "no borro $1/$2: apareció un lock"; exit 1; }
      fi
      mtime=$(stat -f %m "./$2") && ahora=$(date +%s) || {
        log "no borro $1/$2: falló stat del mtime directo o date"; exit 1;
      }
      [[ "$mtime" =~ ^[0-9]+$ ]] && [[ "$ahora" =~ ^[0-9]+$ ]] || {
        log "no borro $1/$2: mtime directo o fecha no válidos"; exit 1;
      }
      (( ahora - mtime >= COPIA_MIN * 60 )) || {
        log "no borro $1/$2: el mtime directo tiene menos de $COPIA_VENTANA"; exit 1;
      }
      if [ "$DRY" = 1 ]; then
        retirar_espejo comprobar "$1" "$2" "$destino" || exit 1
        log "[dry-run] borraría $1/$2 ($3; rename previo a $destino)"; exit 0
      fi
      retirar_espejo retirar "$1" "$2" "$destino" || exit 1
      log "renombrada $1/$2 a $destino"
      if rm -rf -- "$destino"; then
        log "borrado $destino ($3)"
      else
        log "falló rm de $destino: queda en STATE; requiere autorización explícita"; exit 1
      fi
    else
      [ -e "./$2/exit" ] || { log "no borro $1/$2: ya no tiene exit"; exit 1; }
      if [ "$DRY" = 1 ]; then
        log "[dry-run] borraría $1/$2 ($3)"
      elif rm -rf -- "./$2"; then
        log "borrado $1/$2 ($3)"
      else
        log "no pude borrar $1/$2 ($3)"; exit 1
      fi
    fi
  )
  estado=$?
  [ "$estado" = 2 ] && INV_OK=0
  return "$estado"
}

# Al soltar basta el pid propio; la recuperación sí verifica inicio y comando.
soltar_lock() {
  /usr/bin/python3 -B - "$LOCK" "$$" <<'PY_UNLOCK'
import datetime
import fcntl
import os
import stat
import sys
import time

lock, propio = sys.argv[1:]
try:
    guard = os.open(lock + '.guard', os.O_RDWR | os.O_NOFOLLOW)
    plazo = time.monotonic() + 10
    while True:
        try:
            fcntl.flock(guard, fcntl.LOCK_EX | fcntl.LOCK_NB)
            break
        except BlockingIOError:
            restante = plazo - time.monotonic()
            if restante <= 0:
                raise TimeoutError('guard ocupado durante 10 s')
            time.sleep(min(0.1, restante))
    if not stat.S_ISREG(os.lstat(lock + '/owner').st_mode):
        raise ValueError('dueño no regular')
    with open(lock + '/owner') as archivo:
        pid, inicio, comando = archivo.read(16384).splitlines()
    if pid != propio:
        raise ValueError('pid de otra pasada')
    os.unlink(lock + '/owner')
    os.rmdir(lock)
except (OSError, ValueError) as exc:
    print(str(datetime.datetime.now().replace(microsecond=0)) + ' no suelto lock: ' + str(exc),
          flush=True)
PY_UNLOCK
}
# flock sólo serializa adquirir/recuperar y publicar owner; se libera incluso
# si el recuperador muere. El mkdir sigue siendo compatible con instalar.sh.
/usr/bin/python3 -B - "$LOCK" "$$" <<'PY_LOCK'
import datetime
import fcntl
import os
import stat
import subprocess
import sys
import time

lock, propio = sys.argv[1:]
adquirido = False


def log(mensaje):
    print(str(datetime.datetime.now().replace(microsecond=0)) + ' ' + mensaje, flush=True)


def ps(pid, campo):
    return subprocess.check_output(['ps', '-p', str(pid), '-o', campo + '='],
                                   env=dict(os.environ, LC_ALL='C', TZ='UTC0'),
                                   stderr=subprocess.PIPE, text=True, timeout=5).rstrip('\n')


def dueno_vivo():
    try:
        if not stat.S_ISREG(os.lstat(lock + '/owner').st_mode):
            raise ValueError('dueño no regular')
        with open(lock + '/owner') as archivo:
            pid, inicio, comando = archivo.read(16384).splitlines()
        if not pid.isdigit() or int(pid) <= 0 or not inicio or not comando:
            raise ValueError('dueño incompleto')
    except (OSError, ValueError):
        # El lock legado no tiene dueño. Nunca robar una limpieza anterior.
        captura = subprocess.check_output(['ps', '-axww', '-o', 'pid=,command='],
                                          stderr=subprocess.PIPE, text=True, timeout=5)
        return any(len(c) == 2 and c[0] != propio and 'limpieza-disco.sh' in c[1]
                   for c in (linea.split(None, 1) for linea in captura.splitlines()))
    try:
        os.kill(int(pid), 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        pass  # EPERM no acredita identidad: comprobar inicio y comando por ps.
    # Una consulta fallida sube al cierre conservador de abajo.
    return (ps(pid, 'lstart') == inicio and ps(pid, 'command') == comando
            and 'limpieza-disco.sh' in comando)


try:
    guard = os.open(lock + '.guard', os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    try:
        fcntl.flock(guard, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        log('otra adquisición de lock en curso; salgo sin borrar')
        sys.exit(10)
    try:
        os.mkdir(lock)
    except FileExistsError:
        info = os.lstat(lock)
        if not stat.S_ISDIR(info.st_mode):
            raise ValueError('lock no es un directorio regular')
        if time.time() - info.st_mtime <= 7200:
            log('otra limpieza en curso; salgo')
            sys.exit(10)
        if dueno_vivo():
            log('lock de más de 120 min con dueño vivo o no descartable; salgo sin borrar')
            sys.exit(10)
        try:
            os.unlink(lock + '/owner')
        except FileNotFoundError:
            pass
        os.rmdir(lock)
        os.mkdir(lock)
        log('recuperado lock de más de 120 min sin dueño vivo')
    adquirido = True
    inicio, comando = ps(propio, 'lstart'), ps(propio, 'command')
    if not inicio or not comando:
        raise ValueError('identidad de la limpieza no verificable')
    with open(lock + '/owner', 'x') as archivo:
        archivo.write(propio + '\n' + inicio + '\n' + comando + '\n')
except (OSError, ValueError, subprocess.SubprocessError) as exc:
    log('sin borrar: no pude verificar/adquirir el lock de limpieza: ' + str(exc))
    if adquirido:
        try:
            os.unlink(lock + '/owner')
        except FileNotFoundError:
            pass
        os.rmdir(lock)
    sys.exit(1)
PY_LOCK
estado_lock=$?
[ "$estado_lock" = 10 ] && exit 0
[ "$estado_lock" = 0 ] || exit "$estado_lock"
trap soltar_lock EXIT

# Regla temporal hasta SEN-7602. Imprime las copias de work/ que nombran las
# tareas no terminales de Pueue. Sale con 2 si no puede leer la fila y con 3 si
# alguna tarea no se puede comprobar, pero imprime las que sí identificó. Otro
# código, incluido el 1 de una excepción, deja la lista incompleta.
PY_EXCLUIR_PUEUE=$(cat <<'PY'
import json
import os
from pathlib import Path
import runpy
import sys
from unicodedata import normalize


def clave_copia(copia):
    return normalize('NFD', copia).casefold()


espejo = runpy.run_path(sys.argv[1])['espejo']
try:
    tareas = json.load(sys.stdin.buffer)['tasks'].items()
except (AttributeError, KeyError, TypeError, ValueError):
    sys.exit(2)
protegidas = set()
completa = True
for numero, tarea in tareas:
    try:
        estado = tarea['status']
        if (next(iter(estado)) if isinstance(estado, dict) else estado) == 'Done':
            continue
        ruta = tarea.get('path')
        if not isinstance(ruta, str) or not os.path.isabs(ruta):
            raise ValueError('sin ruta verificable')
        if '/remote-run/runs/' not in ruta + '/':
            continue
        copia = espejo(Path(ruta) / 'meta')
        if copia is None:
            raise ValueError('corrida sin meta')
        protegidas.add(clave_copia(copia))
    except (AttributeError, KeyError, OSError, StopIteration, TypeError, ValueError) as exc:
        completa = False
        print('tarea ' + numero + ' de Pueue no verificable: ' + str(exc), file=sys.stderr)
# El disco no distingue mayúsculas: se imprime el nombre real del directorio.
for nombre in os.listdir(sys.argv[2]):
    if clave_copia(nombre) in protegidas:
        sys.stdout.buffer.write(os.fsencode(nombre) + b'\n')
sys.exit(0 if completa else 3)
PY
)
# Instalado junto a este script; desde un temporal permite una pasada en seco previa.
inventario_dir=$(cd -P -- "$(dirname "$0")" && pwd -P) || inventario_dir=
INVENTARIO="$inventario_dir/pao-inventario.py"
antes=$(libre_gb)
[[ "$antes" =~ ^[0-9]+$ ]] || { log "sin borrar: espacio libre no verificable"; exit 1; }
WORK_EMERG=0 FILA_CONSULTADA=0 COPIA_MIN=10080 COPIA_VENTANA="7 días"
PREPARACION_NORMAL_SEGUNDOS=3600 PREPARACION_VENTANA="1 h"
PREPARACION_SEGUNDOS=$PREPARACION_NORMAL_SEGUNDOS
COPIA_FIND=(-maxdepth 2 -mtime -7)
INV_ARGS=(--copia-minutos "$COPIA_MIN")
if [ "$antes" -lt 40 ]; then
  WORK_EMERG=1 COPIA_MIN=60 COPIA_VENTANA="60 minutos"
  PREPARACION_SEGUNDOS=900 PREPARACION_VENTANA="15 min"
  # git status puede refrescar index mediante rename y con ello el mtime de
  # .git. No son uso. Sí recorremos sus otros hijos y todo el árbol de trabajo.
  # Los patrones relativos no excluyen archivos homónimos fuera de .git.
  COPIA_FIND=(-mmin -60)
  INV_ARGS=(--copia-minutos "$COPIA_MIN")
  log "EMERGENCIA work: libre ${antes} GB, sin cambios 1 h (regla temporal hasta SEN-7602), objetivo 60 GB$([ "$DRY" = 1 ] && echo ', dry-run')"
  # Regla temporal: las copias de tareas Pueue no terminales no se borran.
  # Si la fila no se puede comprobar completa, vuelve a la regla de 7 días y
  # conserva la protección de las copias que sí identificó.
  EXCLUIR_PUEUE="$STATE/excluir-pueue.txt" FILA_CONSULTADA=1
  rm -f -- "$EXCLUIR_PUEUE"
  pueue status --json 2>/dev/null \
    | /usr/bin/python3 -I -B -c "$PY_EXCLUIR_PUEUE" "$INVENTARIO" "$RR/work" > "$EXCLUIR_PUEUE"
  estados_fila=("${PIPESTATUS[@]}")
  case "${estados_fila[1]}" in 0|2|3) ;; *) FILA_CONSULTADA=incompleta ;; esac
  if [ "${estados_fila[*]}" != "0 0" ]; then
    log "EMERGENCIA work sin ventana de 1 h: no pude comprobar toda la fila de Pueue (estados ${estados_fila[*]}); sigo con la regla de 7 días"
    WORK_EMERG=0 COPIA_MIN=10080 COPIA_VENTANA="7 días"
    PREPARACION_SEGUNDOS=$PREPARACION_NORMAL_SEGUNDOS PREPARACION_VENTANA="1 h"
    # Recorre el árbol completo, como la emergencia que sustituye.
    COPIA_FIND=(-mmin -"$COPIA_MIN")
    INV_ARGS=(--copia-minutos "$COPIA_MIN")
  fi
  [ "$FILA_CONSULTADA" = incompleta ] || log "EMERGENCIA work: $(wc -l < "$EXCLUIR_PUEUE" | tr -d ' ') copias de tareas no terminales excluidas"
fi

# Umbrales en minutos: normales y en emergencia (<15 GB libres).
if [ "$antes" -lt 15 ]; then
  EMERG=1; PYTEST_MIN=180; CODEX_MIN=1440; CLAUDE_MIN=1440
else
  EMERG=0; PYTEST_MIN=720; CODEX_MIN=4320; CLAUDE_MIN=4320
fi
log "inicio (libre: ${antes} GB$([ "$EMERG" = 1 ] && echo ", EMERGENCIA")$([ "$DRY" = 1 ] && echo ", dry-run"))"

# Reglas 1 y 3: el inventario decide qué es borrable en ~/remote-run.
MARCA= INV_JSON= INV_LISTA= INV_ERR= EN_USO= USO_CWD= USO_ABIERTOS= USO_PS= USO_BASETEMP= RUNS_NUEVAS= CWD_WORK= AUX_LOG=
INV_OK=1 USO_OK=1 INV_MOTIVO=
sin_uso() {
  log "reglas 1, 2, 3, 5, 6, 7 y 9 sin borrar: $1"
  INV_OK=0; USO_OK=0
}
limpiar_temporales() {
  soltar_lock
  for temporal in "$MARCA" "$INV_JSON" "$INV_LISTA" "$INV_ERR" "$EN_USO" \
      "$USO_CWD" "$USO_ABIERTOS" "$USO_PS" "$USO_BASETEMP" "$RUNS_NUEVAS" "$CWD_WORK" "$AUX_LOG"; do
    [ -z "$temporal" ] || rm -f -- "$temporal"
  done
}
trap limpiar_temporales EXIT
for variable in MARCA INV_JSON INV_LISTA INV_ERR EN_USO USO_CWD USO_ABIERTOS USO_PS USO_BASETEMP RUNS_NUEVAS; do
  temporal=$(mktemp "$STATE/$variable.XXXXXX") && [ -f "$temporal" ] && [ ! -L "$temporal" ] || {
    case "$variable" in
      INV_ERR|EN_USO|USO_*) sin_uso "falló mktemp o no existe el temporal $variable" ;;
      *) log "reglas 1 y 3 sin borrar: falló mktemp o no existe el temporal $variable"; INV_OK=0 ;;
    esac
    continue
  }
  printf -v "$variable" '%s' "$temporal"
done
restos=$(acotado "reglas 1 y 3: restos" "$STATE" find "$STATE" -mindepth 1 -maxdepth 1 -name 'borrando-*' -print 2> "${INV_ERR:-/dev/null}") || {
  log "reglas 1 y 3 sin borrar: falló find de restos borrando-* en STATE"; INV_OK=0;
}
if [ -n "$restos" ]; then
  while IFS= read -r resto; do
    log "conservo resto previo $resto: requiere autorización explícita"
  done <<< "$restos"
fi
# MARCA precede al inventario: perderla impide descartar corridas nuevas.
if [ "$INV_OK" != 1 ]; then
  :
elif [ -z "$inventario_dir" ]; then
  INV_MOTIVO="falló cd -P o pwd -P al localizar el inventario"
elif [ ! -f "$MARCA" ] || [ -L "$MARCA" ]; then
  INV_MOTIVO="MARCA no existe o no es regular"
elif [ ! -d "$RR" ]; then
  INV_MOTIVO="no existe $RR"
elif ! acotado "reglas 1 y 3: inventario" "$RR" /usr/bin/python3 -B "$INVENTARIO" --raiz "$RR" "${INV_ARGS[@]}" > "$INV_JSON" 2> "$INV_ERR"; then
  INV_MOTIVO="el inventario falló: $(tr '\n' ' ' < "$INV_ERR" | cut -c1-300)"
fi

validar_inventario() {
  /usr/bin/python3 -B - "$INV_JSON" "$RR" "$WORK_EMERG" "$COPIA_MIN" \
    "$PREPARACION_SEGUNDOS" "$PREPARACION_NORMAL_SEGUNDOS" "$INVENTARIO" "$USO_PS" \
    > "$INV_LISTA" 2> "$INV_ERR" <<'PY'
from datetime import datetime, timezone
import json
import math
import os
from pathlib import Path
import re
import runpy
import stat
import sys
from unicodedata import normalize

datos = json.load(open(sys.argv[1]))
raiz = os.path.abspath(sys.argv[2])
if datos.get('schema') != 'remote-run-inventario@1' or os.path.abspath(datos.get('raiz', '')) != raiz:
    sys.exit('esquema o raíz inesperados')
emergencia = sys.argv[3] == '1'
preparacion_segundos = int(sys.argv[5])
preparacion_normal_segundos = int(sys.argv[6])
if datos['reglas']['copiaDias'] * 1440 != int(sys.argv[4]):
    sys.exit('umbral de copias inesperado')
if datos['proteccionCopias']['bloqueoGlobal']:
    sys.exit('bloqueo global del inventario: ' + repr(datos['proteccionCopias']['bloqueoGlobal']))
work, runs = os.path.join(raiz, 'work'), os.path.join(raiz, 'runs')
bloqueos = [c['motivo'] for c in datos['copias']
            if c['motivo'].startswith('ejecución no descartable; corridas de dueño desconocido')]
bloqueos += [c['motivo'] for c in datos['corridas'] if os.path.abspath(c['ruta']) == runs]
bloqueos += [c['motivo'] for c in datos['copias'] if os.path.abspath(c['ruta']) == work]
if bloqueos:
    sys.exit('bloqueo global del inventario: ' + bloqueos[0])
# El inventario sólo clasifica una copia como inactiva, reciente o lock-huerfano
# cuando no halló corridas de dueño desconocido; sin una así, el bloqueo no se descarta.
if not any(c['clase'] in ('inactiva', 'reciente', 'lock-huerfano') for c in datos['copias']):
    sys.exit('sin prueba de ausencia de bloqueo global: ninguna copia llegó a clasificarse')


def nombre(ruta, padre):
    base = os.path.basename(ruta)
    if (os.path.dirname(os.path.abspath(ruta)) != padre or not base
            or any(ord(ch) < 32 or ord(ch) == 127 for ch in base)):
        sys.exit('ruta inesperada en el inventario: ' + ruta)
    return base


def visible(c):
    return not os.path.basename(c['ruta']).startswith('.')


def clave_copia(copia):
    return normalize('NFD', copia).casefold()


preparaciones = [(datos['ts'] - (c['ultimoUso'] or 0), c['ruta'])
                 for c in datos['corridas'] if c['clase'] == 'preparacion-abortada']
protegidas = set()
if preparaciones:
    # remote-run pasa rutas relativas sin espacios al instalador. Sólo sus
    # argumentos finales contienen juntos el id y el espejo de la corrida.
    # El lanzador /usr/bin/python3 de macOS puede aparecer como Python.
    instalador = re.compile(
        r'(?:\S*/)?(?:[Pp]ython3(?:\.\d+)?|Python) -c .* instalar '
        r'remote-run/git-cache/[0-9a-f]{64}\.git '
        r'remote-run/runs/([0-9]{8}-[0-9]{6}-[0-9a-f]{6}) '
        r'remote-run/work/([A-Za-z0-9._-]+-[0-9a-f]{8}) (?:[0-9a-f]{40}|[0-9a-f]{64})')
    por_corrida = {}
    try:
        uid_raiz = str(os.stat(raiz).st_uid)
        with open(sys.argv[8], encoding='utf-8', errors='replace') as captura:
            for linea in captura:
                campos = linea.split(maxsplit=1)
                if len(campos) != 2 or campos[0] != uid_raiz:
                    continue
                coincidencia = instalador.fullmatch(campos[1].rstrip('\n'))
                if coincidencia:
                    corrida, copia = coincidencia.groups()
                    por_corrida.setdefault(corrida, set()).add((copia, 'argumentos de git-cache instalar'))
    except OSError:
        por_corrida.clear()  # Una captura parcial no aporta identidad.

    elegibles = [(edad, nombre(ruta, runs)) for edad, ruta in preparaciones
                 if edad < preparacion_normal_segundos or os.path.basename(ruta) in por_corrida]
    if elegibles:
        espejo = runpy.run_path(sys.argv[7])['espejo']
    for edad, corrida in elegibles:
        ruta = Path(runs) / corrida
        try:
            if not stat.S_ISDIR(ruta.lstat().st_mode):
                raise ValueError('corrida no regular')
            senales = por_corrida.get(corrida, set())
            if edad < preparacion_normal_segundos:
                copia = espejo(ruta / 'meta')
                if copia is not None:
                    senales.add((copia, 'mirror de meta'))
            for copia, _ in senales:
                if (any(ord(ch) < 32 or ord(ch) == 127 for ch in copia)
                        or (Path(work) / copia).is_symlink()):
                    raise ValueError('ruta de copia no verificable')
            if senales:
                for copia, origen in sorted(senales):
                    protegidas.add(clave_copia(copia))
                    print('preparacion-copia\t' + '\t'.join((corrida, copia, origen)))
            elif edad < preparacion_segundos:
                print('sin-copias\t' + corrida)
            elif emergencia:
                fila = 'preparacion-por-uso\t' + corrida
                # El respaldo con bundle completo puede correr sólo en el cliente.
                if {'git-input', 'git-preparado'}.intersection(os.listdir(ruta)):
                    fila += '\tgit'
                print(fila)
        except (OSError, ValueError):
            print('sin-copias\t' + corrida + '\tlectura')

copias = datos['copias']
if emergencia:
    copias = sorted(copias, key=lambda c: (c['ultimoUso'] or 0, c['ruta']))
for c in copias:
    if c['borrable'] is True and c['clase'] in ('inactiva', 'lock-huerfano') and visible(c):
        copia = nombre(c['ruta'], work)
        fila = ('work' if c['clase'] == 'inactiva' else 'work-abandonada') + '\t' + copia
        if emergencia:
            ultimo = c['ultimoUso']
            if not math.isfinite(ultimo):
                sys.exit('último uso de copia no verificable')
            fila += '\t' + datetime.fromtimestamp(ultimo, timezone.utc).isoformat()
        if clave_copia(copia) not in protegidas:
            print(fila)
for c in datos['corridas']:
    if c['borrable'] is True and c['clase'] == 'terminal' and visible(c):
        print('runs\t' + nombre(c['ruta'], runs))
PY
}
if [ -n "$INV_MOTIVO" ]; then
  INV_OK=0
  log "reglas 1 y 3 sin borrar: $INV_MOTIVO"
fi

# Rutas en uso: cwd de todos mis procesos, cualquier --basetemp en línea de
# comandos y todos los archivos que tengo abiertos.
# Una captura parcial no prueba ausencia de uso: veta todas las reglas que la consultan.
if ! uid=$(id -u); then
  sin_uso "falló id para EN_USO"; uid=-1
fi
if ! acotado "captura cwd" "$HOME" lsof -a -u "$uid" -d cwd -Fn > "$USO_CWD" 2> "${INV_ERR:-/dev/null}" || [ -s "$INV_ERR" ]; then
  sin_uso "falló lsof de cwd para EN_USO o emitió diagnósticos"
fi
if ! ps -axww -o uid=,command= > "$USO_PS" 2> "${INV_ERR:-/dev/null}" || [ -s "$INV_ERR" ]; then
  sin_uso "falló ps para EN_USO o emitió diagnósticos"
fi
if ! acotado "captura abiertos" "$HOME" lsof -u "$uid" -Fn > "$USO_ABIERTOS" 2> "${INV_ERR:-/dev/null}" || [ -s "$INV_ERR" ]; then
  sin_uso "falló lsof de archivos para EN_USO o emitió diagnósticos"
fi
if ! { grep -o -- '--basetemp[= ][^ ]*' "$USO_PS"; e=$?; [ "$e" -le 1 ]; } > "$USO_BASETEMP"; then
  sin_uso "falló extracción o escritura de basetemp para EN_USO"
fi
filtrar_uso() {
  local fuente="$1" expresion="$2" archivo="$3"
  local estados
  sed -n "$expresion" "$archivo" | sed 's#^/tmp/#/private/tmp/#' | sort -u >> "$EN_USO"
  estados=("${PIPESTATUS[@]}")
  [ "${estados[0]}" = 0 ] || sin_uso "falló sed de $fuente para EN_USO"
  [ "${estados[1]}" = 0 ] || sin_uso "falló sed de normalización de $fuente para EN_USO"
  [ "${estados[2]}" = 0 ] || sin_uso "falló sort o escritura de EN_USO al filtrar $fuente"
}
filtrar_uso cwd 's/^n//p' "$USO_CWD"
filtrar_uso basetemp 's/^--basetemp[= ]//; s/"//g; p' "$USO_BASETEMP"
filtrar_uso 'archivos abiertos' 's/^n\(\/.*\)/\1/p' "$USO_ABIERTOS"

if [ "$INV_OK" = 1 ] && ! validar_inventario; then
  INV_OK=0
  log "reglas 1 y 3 sin borrar: salida del inventario no válida: $(tr '\n' ' ' < "$INV_ERR" | cut -c1-300)"
fi

en_uso() { # Un error al leer la captura también conserva la candidata.
  local estado
  [ "$USO_OK" = 1 ] || return 0
  grep -qF -- "$1" "$EN_USO"; estado=$?
  [ "$estado" = 1 ] && return 1
  [ "$estado" = 0 ] || log "no borro $1: falló lectura de EN_USO (estado $estado)"
  return 0
}

libre_ahora() { # sin reserva viva y sin procesos dentro, con un lsof hecho justo antes de borrar
  if [ -e "$1/.remote-run.lock" ] || [ -L "$1/.remote-run.lock" ]; then
    marcador_abandonado "$1/.remote-run.lock" || { log "no borro $1: tiene lock"; return 1; }
  fi
  lsof_sin_uso "$1" "reglas 1 y 3: lsof previo"
}

lsof_sin_uso() {
  local salida estado
  salida=$(acotado "$2" "$1" lsof -nP +D "$1" 2>&1); estado=$?
  [ "$estado" = 1 ] && [ -z "$salida" ] && return 0
  log "no borro $1: lsof salió $estado: $(printf '%s\n' "$salida" | head -1 | cut -c1-200)"
  return 1
}

# Captura adicional sólo para work en emergencia: cobertura del propio uid.
# Validar toda la estructura y cobertura antes de la primera candidata.
# No cambia EN_USO ni las reglas restantes. Cualquier fallo veta toda la regla 1.
WORK_CWD_OK=0
if [ "$WORK_EMERG" = 1 ]; then
  if CWD_WORK=$(mktemp "$STATE/CWD_WORK.XXXXXX") && [ -f "$CWD_WORK" ] && [ ! -L "$CWD_WORK" ]; then
    if motivo_cwd=$(acotado "regla 1: captura cwd completa" "$RR" /usr/bin/python3 -B - "$CWD_WORK" "$RR" "$uid" 2>&1 <<'PY_CWD'
import json
import os
import re
import stat
import subprocess
import sys


def consultar(args):
    r = subprocess.run(args, capture_output=True, text=True, encoding='utf-8', timeout=30)
    if r.returncode != 0 or r.stderr:
        raise ValueError('falló consulta ' + args[0] + ' o emitió diagnósticos')
    return r.stdout


def pids_propios(uid):
    # Por uid efectivo: ps -U/-u también listan procesos de root con uid real
    # propio (login -pf de Terminal.app), cuyo cwd lsof no puede leer, y la
    # cobertura quedaba incompleta mientras hubiera una pestaña abierta.
    salida = consultar(['ps', '-ax', '-o', 'pid=,uid=,stat='])
    pids = set()
    vistos = set()
    for linea in salida.splitlines():
        campos = linea.split()
        if (len(campos) != 3 or not re.fullmatch(r'[1-9][0-9]*', campos[0])
                or not re.fullmatch(r'-?[0-9]+', campos[1])
                or not re.fullmatch(r'[A-Z?][A-Za-z0-9+<>-]*', campos[2])):
            raise ValueError('captura ps no verificable')
        if int(campos[1]) != uid:
            continue
        pid = int(campos[0])
        if pid in vistos:
            raise ValueError('pid repetido en captura ps')
        vistos.add(pid)
        # Un zombie ya no tiene cwd; no es un proceso vivo que use una copia.
        if not campos[2].startswith('Z'):
            pids.add(pid)
    if not vistos:
        raise ValueError('captura ps vacía')
    return pids


try:
    uid = int(sys.argv[3])
    if uid < 0:
        raise ValueError('uid no verificable')
    for ruta in (sys.argv[2], os.path.join(sys.argv[2], 'work')):
        info = os.lstat(ruta)
        if not stat.S_ISDIR(info.st_mode) or info.st_mode & 0o055:
            raise ValueError('permisos no privados (lectura/ejecución de group u other) o directorio no regular: ' + ruta)
    # Antes de lsof: los procesos nacidos durante/después no son omisiones
    # de esta captura. Los que terminan durante ella se vuelven a comprobar.
    esperados = pids_propios(uid)
    captura = consultar(['lsof', '-a', '-d', 'cwd', '-Fn']).splitlines()
    if not captura or len(captura) % 3:
        raise ValueError('captura de cwd incompleta o vacía')
    pids = set()
    rutas = []
    for i in range(0, len(captura), 3):
        proceso, descriptor, nombre = captura[i:i + 3]
        if (not re.fullmatch(r'p[1-9][0-9]*', proceso)
                or descriptor != 'fcwd' or not nombre.startswith('n/')):
            raise ValueError('captura de cwd con registro incompleto o campos sueltos')
        pid = int(proceso[1:])
        ruta = nombre[1:]
        # lsof escapa caracteres no imprimibles; no adivinar esas rutas.
        if (pid in pids or '\\' in ruta or ruta.endswith(' (deleted)')
                or any(ord(c) < 32 or ord(c) == 127 for c in ruta)):
            raise ValueError('captura de cwd con pid repetido o ruta no verificable')
        pids.add(pid)
        rutas.append(os.path.realpath(ruta))
    ausentes = esperados - pids
    if ausentes:
        vivos_ausentes = ausentes & pids_propios(uid)
        if vivos_ausentes:
            raise ValueError('cobertura de cwd incompleta para uid {}: pids vivos ausentes {}'.format(
                uid, ','.join(map(str, sorted(vivos_ausentes)))))
    # Sólo se publica una captura normalizada después de validar el conjunto.
    with open(sys.argv[1], 'w', encoding='utf-8') as archivo:
        json.dump(rutas, archivo)
except (OSError, ValueError, UnicodeError, subprocess.SubprocessError) as exc:
    sys.exit(str(exc))
PY_CWD
    ); then
      WORK_CWD_OK=1
    else
      log "EMERGENCIA work sin borrar: ${motivo_cwd%%$'\n'*}"
    fi
  else
    log "EMERGENCIA work sin borrar: falló temporal para captura de cwd"
  fi
fi
cwd_work_libre() {
  [ "$WORK_CWD_OK" = 1 ] || return 1
  /usr/bin/python3 -B - "$CWD_WORK" "$1" <<'PY'
import json
import os
import sys

try:
    copia = os.path.realpath(sys.argv[2])
    with open(sys.argv[1], encoding='utf-8') as captura:
        rutas = json.load(captura)
    if not isinstance(rutas, list) or not rutas or any(not isinstance(r, str) or not r.startswith('/') for r in rutas):
        raise ValueError('captura de cwd normalizada no verificable')
    sys.exit(1 if any(r == copia or r.startswith(copia + os.sep) for r in rutas) else 0)
except (OSError, ValueError, UnicodeError):
    sys.exit(2)
PY
}

freno_work() {
  if [ "$work_libre" -ge 60 ]; then
    log "EMERGENCIA work: freno en ${work_libre} GB (df)"; return 0
  fi
  return 1
}

# 1. remote-run/work: copias no ocultas que el inventario marca borrables
work_bytes=0 work_cantidad=0 work_libre=$antes
if [ "$INV_OK" = 1 ] && { [ ! -f "$MARCA" ] || [ -L "$MARCA" ]; }; then
  INV_OK=0
  log "reglas 1 y 3 sin borrar: MARCA no existe o no es regular"
fi
if [ "$INV_OK" = 1 ]; then
  preparacion=$(grep -m1 '^sin-copias' "$INV_LISTA"); estado_preparacion=$?
  preparacion_viva=
  preparacion_git=
  if [ "$estado_preparacion" -le 1 ]; then
    while IFS=$'\t' read -r tipo n copia origen; do
      case "$tipo" in
        preparacion-copia)
          log "regla 1 conservo work/$copia: $origen de la preparación en runs/$n" ;;
        preparacion-por-uso)
          if [ "$estado_preparacion" = 1 ] && [ -z "$preparacion_viva" ]; then
            if en_uso "$RR/runs/$n"; then
              preparacion_viva=$n
            elif [ "$copia" = git ] && [ -z "$preparacion_git" ]; then
              preparacion_git=$n
            fi
          fi ;;
      esac
    done < "$INV_LISTA"
  fi
  if [ "$estado_preparacion" -gt 1 ]; then
    INV_OK=0
    log "reglas 1 y 3 sin borrar: falló lectura de la lista del inventario"
  elif [ "$estado_preparacion" = 0 ]; then
    IFS=$'\t' read -r tipo n causa <<< "$preparacion"
    case "$causa" in
      lectura) log "regla 1 sin borrar: no pude verificar la copia de la preparación en runs/$n" ;;
      *) log "regla 1 sin borrar: preparación de menos de $PREPARACION_VENTANA en runs/$n (copia desconocida)" ;;
    esac
  elif [ -n "$preparacion_viva" ]; then
    log "regla 1 sin borrar: preparación con procesos vivos en runs/$preparacion_viva (copia desconocida)"
  elif [ -n "$preparacion_git" ]; then
    log "regla 1 sin borrar: preparación con artefactos de git en runs/$preparacion_git (copia desconocida)"
  elif [ "$FILA_CONSULTADA" = incompleta ]; then
    log "regla 1 sin borrar: la lista de copias de la fila quedó incompleta"
  else
    while IFS=$'\t' read -r tipo n ultimo; do
      case "$tipo" in work|work-abandonada) ;; *) continue ;; esac
      case "$n" in ""|.*|*/*) continue ;; esac
      if [ "$FILA_CONSULTADA" = 1 ]; then
        grep -qxF -- "$n" "$EXCLUIR_PUEUE"; estado_fila=$?
        [ "$estado_fila" != 0 ] || { log "no borro $RR/work/$n: copia de una tarea no terminal (regla temporal)"; continue; }
        # Sólo el estado 1 acredita que la copia no está en la lista.
        [ "$estado_fila" = 1 ] || { log "regla 1 sin borrar: falló lectura de las copias de la fila (estado $estado_fila)"; break; }
      fi
      motivo="inventario: inactiva y borrable"
      [ "$tipo" = work-abandonada ] && motivo="inventario: lock-huerfano (reserva abandonada) y borrable"
      if [ "$WORK_EMERG" = 1 ]; then
        [ "$WORK_CWD_OK" = 1 ] || break
        work_libre=$(libre_gb)
        [[ "$work_libre" =~ ^[0-9]+$ ]] || { log "EMERGENCIA work sin borrar: espacio libre no verificable"; break; }
        freno_work && break
        # Medir sólo esta copia: --tamanos en el inventario también recorrería
        # runs/ y podría alterar la clasificación de la regla 3 ante un error.
        tamano=$(acotado "regla 1: tamaño" "$RR/work/$n" /usr/bin/python3 -B - "$INVENTARIO" "$RR/work/$n" 2> "$INV_ERR" <<'PY'
from pathlib import Path
import runpy
import sys

print(runpy.run_path(sys.argv[1])['tamano'](Path(sys.argv[2])))
PY
        ) && [[ "$tamano" =~ ^[0-9]+$ ]] && [ ! -s "$INV_ERR" ] || {
          log "no borro $RR/work/$n: tamaño no verificable"; continue;
        }
        motivo="EMERGENCIA work; tamaño $tamano bytes; último uso $ultimo"
      fi
      if borrar_en "$RR/work" "$n" "$motivo" copia && [ "$WORK_EMERG" = 1 ]; then
        work_bytes=$((work_bytes + tamano)); work_cantidad=$((work_cantidad + 1))
        # Medir tras cada borrado, incluso el último. Los bloques de clones
        # APFS no predicen espacio recuperado: sólo df decide el objetivo.
        work_libre=$(libre_gb)
        [[ "$work_libre" =~ ^[0-9]+$ ]] || { log "EMERGENCIA work: paro, espacio libre no verificable"; break; }
        freno_work && break
      fi
      [ "$INV_OK" = 1 ] || break
    done < "$INV_LISTA"
  fi
fi
if [ "$WORK_EMERG" = 1 ]; then
  work_gb=$(awk -v bytes="$work_bytes" 'BEGIN {printf "%.3f", bytes / 1073741824}')
  if [ "$DRY" = 1 ]; then
    log "EMERGENCIA work: $work_cantidad copias; total $work_bytes bytes (${work_gb} GB) de copias candidatas, dry-run; recuperación real no predecible; df ${work_libre} GB (antes ${antes} GB)"
  else
    log "EMERGENCIA work: $work_cantidad copias; total $work_bytes bytes (${work_gb} GB) de copias borradas; libre ${work_libre} GB (antes ${antes} GB)"
    if [[ "$work_libre" =~ ^[0-9]+$ ]]; then
      log "EMERGENCIA work: total liberado observado $((work_libre - antes)) GB (df, resolución 1 GB; incluye actividad concurrente)"
    fi
  fi
fi

# 1b. Estados de dependencias (espejos-estado/), anotaciones .owner y temporales del
# reclamo (locks/) sin espejo en work/: los que el inventario marca borrables. Los de un
# espejo retirado ya se quitaron con él. Nunca se retira un locks/<clave>.lock: pesa 0
# bytes y quitarlo mientras otro reclamante lo tiene abierto deja dos dueños del espejo.
# Cada retiro se anota en AUX_LOG a medida que ocurre, para que quede en el log aunque
# acotado descarte la salida del hijo (tope vencido o fallo a mitad del recorrido).
if [ "$INV_OK" = 1 ]; then
  AUX_LOG=$(mktemp "$STATE/AUX_LOG.XXXXXX") && [ -f "$AUX_LOG" ] && [ ! -L "$AUX_LOG" ] || {
    AUX_LOG=; log "regla 1: estados y candados huérfanos sin limpiar (falló mktemp del rastro)"
  }
  [ -z "$AUX_LOG" ] || acotado "regla 1: estados y candados huérfanos" "$RR" /usr/bin/python3 -B - "$RR" "$INVENTARIO" "$COPIA_MIN" "$DRY" "$AUX_LOG" <<'PY' ||
from datetime import datetime
import fcntl
import os
from pathlib import Path
import runpy
import sys
import time

raiz, inventario, minutos, seco, rastro = sys.argv[1:]
raiz, seco, ventana = Path(raiz), seco == '1', int(minutos) * 60
inv = runpy.run_path(inventario)
trabajo = raiz / 'work'
vigentes = {}
salida = open(rastro, 'a', encoding='utf-8', buffering=1)


def log(mensaje):
    salida.write(datetime.now().strftime('%F %T') + ' ' + mensaje + '\n')
    salida.flush()


def espejos():
    """Nombres y claves de candado de work/; se rehacen si work/ cambió desde la última vez."""
    marca = os.stat(trabajo).st_mtime_ns
    if vigentes.get('marca') != marca:
        entradas = inv['listar'](trabajo)
        vigentes.update(marca=marca, nombres={p.name for p in entradas},
                        claves={inv['clave_candado'](p) for p in entradas})
    return vigentes['nombres'], vigentes['claves']


def retirar(ruta, motivo, antiguedad):
    try:
        if time.time() - ruta.lstat().st_mtime < antiguedad:
            return
        if seco:
            log('[dry-run] retiraría ' + str(ruta) + ' (' + motivo + ')')
        else:
            os.unlink(ruta)
            log('retirado ' + str(ruta) + ' (' + motivo + ')')
    except FileNotFoundError:
        pass
    except OSError as error:
        log('no pude retirar ' + str(ruta) + ': ' + str(error))


try:
    estados, candados = inv['auxiliares'](raiz, time.time(), inv['listar'](trabajo), ventana // 60)
except (OSError, ValueError) as error:
    sys.exit('no pude listar work/: ' + str(error))
for item in estados:
    ruta = Path(item['ruta'])
    if item['borrable'] and inv['ESTADO_ESPEJO'].fullmatch(ruta.name).group(1) not in espejos()[0]:
        retirar(ruta, 'estado huérfano; ' + item['motivo'], ventana)
for item in candados:
    ruta = Path(item['ruta'])
    if not item['borrable']:
        continue
    clave = inv['CANDADO_ESPEJO'].fullmatch(ruta.name).group(1)
    if item['clase'] == 'temporal':
        # De un espejo vivo no se toca; el de uno retirado ya se quitó con él.
        if clave not in espejos()[1]:
            retirar(ruta, item['motivo'], inv['VENTANA_PREPARACION'])
        continue
    if ruta.name.endswith('.lock'):
        continue  # el inventario ya no los marca borrables; nunca se quita un candado
    # Una anotación .owner huérfana, bajo el candado de reclamar(): un espejo que reaparece
    # o un reclamo en curso la conservan. Sólo se abre el candado; no se crea ni se quita.
    candado = None
    try:
        candado = os.open(raiz / 'locks' / (clave + '.lock'), os.O_RDWR | os.O_NOFOLLOW)
        fcntl.flock(candado, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except FileNotFoundError:
        pass
    except BlockingIOError:
        log('conservo ' + str(ruta) + ': candado tomado')
        os.close(candado)
        continue
    except OSError as error:
        log('conservo ' + str(ruta) + ': ' + str(error))
        continue
    try:
        if clave not in espejos()[1]:
            retirar(ruta, 'anotación huérfana; ' + item['motivo'], ventana)
    finally:
        if candado is not None:
            os.close(candado)
PY
    log "regla 1: estados y candados huérfanos sin limpiar (falló o venció el tope)"
  [ -z "$AUX_LOG" ] || [ ! -s "$AUX_LOG" ] || cat -- "$AUX_LOG"
fi

# 3. remote-run/runs: terminales que el inventario marca borrables (más de 30 días).
# Va justo tras la 1 para usar el mismo inventario recién tomado.
if [ "$INV_OK" = 1 ] && { [ ! -f "$MARCA" ] || [ -L "$MARCA" ]; }; then
  INV_OK=0
  log "reglas 1 y 3 sin borrar: MARCA no existe o no es regular"
fi
if [ "$INV_OK" = 1 ]; then
  while IFS=$'\t' read -r tipo n; do
    [ "$tipo" = runs ] || continue
    case "$n" in ""|.*|*/*) continue ;; esac
    r="$RR/runs/$n"
    [ -d "$r" ] && [ ! -L "$r" ] && [ -e "$r/exit" ] || continue
    borrar_en "$RR/runs" "$n" "inventario: run terminal >30 d"
  done < "$INV_LISTA"
fi

# 2. Temporales de pytest
for d in /private/tmp/* "$HOME"/pytest-bt-*; do
  [ -d "$d" ] && [ ! -L "$d" ] && [ -O "$d" ] || continue
  case "$d" in
    /private/tmp/bt-*|/private/tmp/gold*|"$HOME"/pytest-bt-*) motivo="temporal de pytest" ;;
    *)
      if ! popen=$(acotado "regla 2: basetemp" "$d" find "$d" -mindepth 1 -maxdepth 1 -type d -name 'popen-gw*' -print -quit 2>/dev/null); then
        continue
      elif [ -n "$popen" ]; then
        motivo="basetemp de pytest-xdist"
      elif [[ "$d" == /private/tmp/wt-* ]] && [ -z "$(ls -A "$d" 2>/dev/null | grep -vx '.DS_Store')" ]; then
        motivo="carpeta wt-* vacía"
      else
        continue
      fi ;;
  esac
  reciente=$(acotado "regla 2: actividad" "$d" find "$d" -maxdepth 3 -mmin -"$PYTEST_MIN" -print -quit 2>/dev/null) || continue
  [ -n "$reciente" ] && continue
  en_uso "$d" && continue
  borrar "$d" "$motivo"
done

# 4. Caché de Bun: semanal y sólo si pasa de 10 GB
BUN_CACHE="$HOME/.bun/install/cache"
STAMP="$STATE/bun-cache-stamp"
if [ -d "$BUN_CACHE" ] && { [ ! -e "$STAMP" ] || [ -n "$(acotado "regla 4: sello" "$STAMP" find "$STAMP" -mtime +6)" ]; }; then
  medida=$(acotado "regla 4: tamaño" "$BUN_CACHE" du -skx "$BUN_CACHE" 2>/dev/null) || medida=
  kb=${medida%%$'\t'*}
  if [ "${kb:-0}" -gt $((10 * 1024 * 1024)) ]; then
    if [ "$DRY" = 1 ]; then
      log "[dry-run] vaciaría la caché de Bun ($((kb / 1048576)) GB)"
    else
      bun pm cache rm >/dev/null 2>&1 && log "caché de Bun vaciada ($((kb / 1048576)) GB)"
      touch "$STAMP"
    fi
  fi
fi

# 5. Worktrees de Codex con más de 3 días, limpios, con HEAD en el remoto y sin procesos dentro
for wt in "$HOME"/.codex/worktrees/*/; do
  wt=${wt%/}
  reciente=$(acotado "regla 5: actividad" "$wt" find "$wt" -maxdepth 0 -mmin -"$CODEX_MIN") || continue
  [ -n "$reciente" ] && continue
  en_uso "$wt" && continue
  repo=$(ls -d "$wt"/*/.git 2>/dev/null | head -1); repo=${repo%/.git}
  if [ -z "$repo" ]; then
    [ -z "$(ls -A "$wt" | grep -vx '.DS_Store')" ] && borrar "$wt" "worktree de Codex vacío"
    continue
  fi
  [ -z "$(git -C "$repo" status --porcelain 2>/dev/null | grep -v '^?? .codex-artifacts/')" ] || continue
  [ -n "$(git -C "$repo" branch -r --contains HEAD 2>/dev/null)" ] || continue
  if [ "$DRY" = 1 ]; then
    log "[dry-run] quitaría el worktree de Codex $wt"
  else
    if git -C "$repo" worktree remove --force "$repo"; then
      rm -f "$wt/.DS_Store"; rmdir "$wt" 2>/dev/null
      log "quitado el worktree de Codex $wt"
    else
      log "no pude quitar el worktree de Codex $wt"
    fi
  fi
done

# 6. Scratchpads de sesiones de Claude sin actividad en 3 días
for s in /private/tmp/claude-"$(id -u)"/-*/*/; do
  s=${s%/}
  [ -d "$s" ] && [ -O "$s" ] || continue
  reciente=$(acotado "regla 6: actividad" "$s" find "$s" -mmin -"$CLAUDE_MIN" -print -quit 2>/dev/null) || continue
  [ -n "$reciente" ] && continue
  en_uso "$s" && continue
  borrar "$s" "scratchpad de Claude inactivo"
done

# 7. Cachés de Next.js (.next/cache y .next/dev) de apps sin servidor vivo
dev_home=$(stat -f %d "$HOME" 2>/dev/null) || dev_home=
if [[ "$dev_home" =~ ^[0-9]+$ ]]; then
# Glob de primer nivel, incluidas ocultas: ninguna raíz bloquea a las demás.
for raiz in "$HOME"/* "$HOME"/.[!.]* "$HOME"/..?*; do
  [ ! -L "$raiz" ] && [ -d "$raiz" ] || continue
  case "$raiz" in
    "$HOME/Documents"|"$HOME/Desktop"|"$HOME/Downloads"|"$HOME/Movies"|"$HOME/Music"|"$HOME/Pictures"|\
    "$HOME/OrbStack"|"$HOME/Library"|"$HOME/.Trash"|\
    "$HOME/.cache"|"$HOME/.bun"|"$HOME/.rustup"|"$HOME/.android"|"$HOME/.cargo"|"$HOME/remote-run") continue ;;
  esac
  dev_raiz=$(stat -f %d "$raiz" 2>/dev/null) || dev_raiz=
  if ! [[ "$dev_raiz" =~ ^[0-9]+$ ]]; then
    log "regla 7: salto raíz $raiz: falló stat del dispositivo"; continue
  elif [ "$dev_raiz" != "$dev_home" ]; then
    log "regla 7: salto raíz $raiz: dispositivo distinto del home"; continue
  fi
  # Listar xattrs también puede bloquear: el mismo tope y fallo cerrado que find.
  atributos=$(acotado "regla 7: xattr" "$raiz" xattr "$raiz" 2>/dev/null) || {
    log "regla 7: salto raíz $raiz: falló xattr"; continue;
  }
  atributos=$(printf '%s\n' "$atributos" | sed 's/#.*//')
  case $'\n'"$atributos"$'\n' in
    *$'\ncom.apple.macl\n'*) log "regla 7: salto raíz $raiz: com.apple.macl"; continue ;;
    *$'\ncom.apple.file-provider-domain-id\n'*) log "regla 7: salto raíz $raiz: com.apple.file-provider-domain-id"; continue ;;
  esac
  acotado "regla 7: candidatas" "$raiz" find "$raiz" -xdev \( -name node_modules -o -name .git \
      -o -path "$HOME/.local/state" \) -prune -o -type d -name .next -print -prune 2>/dev/null |
while IFS= read -r nx; do
  app=$(dirname "$nx")
  # Un proceso con cwd en la app (p. ej. next dev) la protege entera.
  grep -qxF -- "$app" "$EN_USO" && continue
  for c in "$nx/cache" "$nx/dev"; do
    [ -d "$c" ] || continue
    en_uso "$c" && continue
    reciente=$(acotado "regla 7: actividad 30 min" "$c" find "$c" -mmin -30 -print -quit 2>/dev/null) || continue
    [ -n "$reciente" ] && continue
    medida=$(acotado "regla 7: tamaño" "$c" du -skx "$c" 2>/dev/null) || continue
    kb=${medida%%$'\t'*}
    [[ "$kb" =~ ^[0-9]+$ ]] || continue
    if [ "$EMERG" = 0 ] && [ "$kb" -le $((1024 * 1024)) ]; then
      reciente=$(acotado "regla 7: actividad 1 día" "$c" find "$c" -mmin -1440 -print -quit 2>/dev/null) || continue
      [ -n "$reciente" ] && continue
    fi
    borrar "$c" "caché de Next.js, $((kb / 1024)) MB"
  done
done
done
else
  log "regla 7: salto regla: falló stat del dispositivo del home"
fi

# 8. Simuladores de Xcode no disponibles: semanal
STAMP_SIM="$STATE/simctl-stamp"
if command -v xcrun >/dev/null && { [ ! -e "$STAMP_SIM" ] || [ -n "$(acotado "regla 8: sello" "$STAMP_SIM" find "$STAMP_SIM" -mtime +6)" ]; }; then
  if [ "$DRY" = 1 ]; then
    log "[dry-run] ejecutaría xcrun simctl delete unavailable"
  else
    xcrun simctl delete unavailable >/dev/null 2>&1 && log "simuladores no disponibles borrados"
    touch "$STAMP_SIM"
  fi
fi

# 9. Temporales de mktemp en el primer nivel del home.
recorrer_mktemp() {
  acotado "regla 9: actividad" "$1" /usr/bin/python3 -B - "$@" <<'PY_MKTEMP'
import ctypes
import os
import stat
import sys
import time

raiz, dias, dispositivo_state = sys.argv[1:4]
ctime_antes, ctime_rename = map(int, sys.argv[4:]) if len(sys.argv) > 4 else (None, None)
dispositivo = int(dispositivo_state)
ahora = time.time_ns()
limite = ahora - int(dias) * 86400 * 10**9
protegidos = {b'com.apple.macl', b'com.apple.file-provider-domain-id'}

libc = ctypes.CDLL(None, use_errno=True)
listxattr = libc.listxattr
listxattr.argtypes = [ctypes.c_char_p, ctypes.c_void_p, ctypes.c_size_t, ctypes.c_int]
listxattr.restype = ctypes.c_ssize_t
XATTR_NOFOLLOW = 0x0001


def revisar(ruta, datos):
    if datos.st_dev != dispositivo:
        sys.exit(f'dispositivo distinto de STATE en {ruta}')
    ctime = datos.st_ctime_ns
    if ruta == raiz:
        if not stat.S_ISDIR(datos.st_mode):
            sys.exit('la entrada dejó de ser un directorio')
        if stat.S_IMODE(datos.st_mode) != 0o700:
            sys.exit('modo distinto de 0700')
        # Nuestro rename puede actualizar el ctime de la raíz. Usa el ctime
        # previo sólo si sigue coincidiendo con el observado tras el rename.
        if ctime_rename is not None:
            if ctime != ctime_rename:
                sys.exit(f'actividad en cuarentena: cambió el ctime de la raíz: {ruta}')
            ctime = ctime_antes
    if max(datos.st_mtime_ns, ctime) > limite:
        sys.exit(f'algo cambió en los últimos {dias} días: {ruta}')
    if not stat.S_ISDIR(datos.st_mode):
        return False
    ruta_bytes = os.fsencode(ruta)
    tamano = listxattr(ruta_bytes, None, 0, XATTR_NOFOLLOW)
    if tamano < 0:
        sys.exit(f'falló listxattr en {ruta}: {os.strerror(ctypes.get_errno())}')
    if tamano:
        atributos = ctypes.create_string_buffer(tamano)
        leidos = listxattr(ruta_bytes, atributos, tamano, XATTR_NOFOLLOW)
        if leidos < 0:
            sys.exit(f'falló listxattr en {ruta}: {os.strerror(ctypes.get_errno())}')
        for atributo in atributos.raw[:leidos].split(b'\0'):
            nombre = atributo.split(b'#', 1)[0]
            if nombre in protegidos:
                sys.exit(f'{nombre.decode()} en {ruta}')
    return True


try:
    datos_raiz = os.lstat(raiz)
    revisar(raiz, datos_raiz)
    directorios = [raiz]
    while directorios:
        with os.scandir(directorios.pop()) as entradas:
            for entrada in entradas:
                if revisar(entrada.path, os.lstat(entrada.path)):
                    directorios.append(entrada.path)
    if ctime_rename is None:
        print(datos_raiz.st_ctime_ns)
except OSError as error:
    sys.exit(f'falló el recorrido: {error}')
PY_MKTEMP
}

limpiar_mktemp_home() (
  local LC_ALL=C patron='^[A-Za-z0-9_-]+\.[A-Za-z0-9]{6,8}$' palabra='^[A-Z][a-z]+[0-9]*$'
  local formato='%d:%i:%m:%u:%p'
  local dias=7 d nombre sufijo dev_state identidad identidad_cuarentena motivo aleatorio destino error
  local ctime_antes ctime_rename
  [ "$EMERG" = 0 ] || dias=2
  if ! cd -P -- "$HOME" || [ "$PWD" != "$HOME" ]; then
    log "regla 9: salto regla: no pude fijar el home físico"; return
  fi
  dev_state=$(stat -f %d "$STATE" 2>/dev/null) || dev_state=
  [[ "$dev_state" =~ ^[0-9]+$ ]] || {
    log "regla 9: salto regla: dispositivo de STATE no verificable"; return;
  }
  for d in "$HOME"/*.*; do
    nombre=${d##*/} sufijo=${d##*.}
    [[ "$nombre" =~ $patron && "$sufijo" == *[A-Z]* && "$sufijo" == *[a-z]* ]] || continue
    [[ "$sufijo" =~ $palabra ]] && continue
    if [ -L "./$nombre" ] || [ ! -d "./$nombre" ] || [ ! -O "./$nombre" ]; then
      log "regla 9: no borro $d: no es un directorio propio sin enlace"; continue
    fi
    if en_uso "$d"; then
      log "regla 9: no borro $d: aparece en EN_USO o no pudo consultarse"; continue
    fi
    identidad=$(stat -f "$formato" "./$nombre" 2>/dev/null) || identidad=
    if [[ "$identidad" != "$dev_state:"* ]]; then
      log "regla 9: no borro $d: mismo filesystem que STATE no verificable"; continue
    fi
    if ! ctime_antes=$(recorrer_mktemp "./$nombre" "$dias" "$dev_state" 2>&1); then
      log "regla 9: no borro $d: ${ctime_antes:-actividad no descartada}"; continue
    fi
    if ! [[ "$ctime_antes" =~ ^-?[0-9]+$ ]]; then
      log "regla 9: no borro $d: ctime previo no verificable"; continue
    fi
    lsof_sin_uso "$d" "regla 9: lsof previo" || continue
    if [ -L "./$nombre" ] || [ ! -d "./$nombre" ] || [ ! -O "./$nombre" ] ||
        [ "$(stat -f "$formato" "./$nombre" 2>/dev/null)" != "$identidad" ]; then
      log "regla 9: no borro $d: el directorio cambió desde el recorrido"; continue
    fi
    if [ "$DRY" = 1 ]; then
      log "[dry-run] borraría $d (regla 9: temporal mktemp sin cambios en $dias días)"
      continue
    fi
    aleatorio=$(openssl rand -hex 8) && [[ "$aleatorio" =~ ^[0-9a-f]{16}$ ]] || {
      log "regla 9: no borro $d: no pude generar el aleatorio del rename"; continue;
    }
    destino="$STATE/borrando-mktemp-$aleatorio"
    if ! ctime_rename=$(renombrar_exclusivo "./$nombre" "$destino" "$ctime_antes" 2>&1); then
      log "regla 9: no borro $d: falló el rename exclusivo a $destino ($ctime_rename)"; continue
    fi
    identidad_cuarentena=$(stat -f "$formato" "$destino" 2>/dev/null) || identidad_cuarentena=
    log "regla 9: renombrada $d a $destino"
    motivo=
    if ! [[ "$ctime_rename" =~ ^-?[0-9]+$ ]]; then
      motivo=${ctime_rename:-ctime en cuarentena no verificable}
    elif [ "$identidad_cuarentena" != "$identidad" ]; then
      motivo="el directorio cambió durante el rename o falló stat"
    elif ! motivo=$(recorrer_mktemp "$destino" "$dias" "$dev_state" \
        "$ctime_antes" "$ctime_rename" 2>&1); then
      motivo=${motivo:-actividad no descartada}
    elif ! lsof_sin_uso "$destino" "regla 9: lsof en cuarentena"; then
      motivo="uso no descartado en cuarentena"
    fi
    if [ -n "$motivo" ]; then
      log "regla 9: no borro $destino: $motivo"
      if error=$(renombrar_exclusivo "$destino" "./$nombre" 2>&1); then
        log "regla 9: devuelta $d a su ruta original"
      else
        log "regla 9: falló la vuelta de $destino a $d: queda en STATE; requiere autorización explícita ($error)"
      fi
      continue
    fi
    if rm -rf -- "$destino"; then
      log "borrado $d (regla 9: temporal mktemp sin cambios en $dias días)"
    else
      log "regla 9: falló rm de $destino: queda en STATE; requiere autorización explícita"
    fi
  done
)
limpiar_mktemp_home

# 10. Pruebas de móvil terminadas: diaria. Primero juzga todas y después borra.
MAESTRO="$HOME/.maestro/tests"
STAMP_MAESTRO="$STATE/maestro-stamp"
limpiar_maestro() {
  acotado "regla 10: pruebas de móvil" "$MAESTRO" /usr/bin/python3 -B - "$HOME" "$DRY" <<'PY_MAESTRO'
import datetime
import os
import re
import shutil
import sqlite3
import stat
import subprocess
import sys
import time

CASA, ENSAYO = os.path.realpath(sys.argv[1]), sys.argv[2] == '1'
RAIZ = CASA + '/.maestro/tests'
HILOS = CASA + '/.t3/userdata/statev2.sqlite'
ENCARGOS = [CASA + '/.claude/encargos', CASA + '/.claude/orchestrate']
NOMBRE = re.compile(rb'\d{4}-\d{2}-\d{2}_\d{6}')
LARGO = 17
INICIO_NS = time.time_ns()
LIMITE_NS = INICIO_NS - 3 * 86400 * 10**9
# Menor que el tope de acotado, para que un corte propio llegue al log y no parta un borrado.
FIN = time.monotonic() + 450


class SinLectura(Exception):
    pass


def log(texto):
    print(datetime.datetime.now().strftime('%F %T'), texto, flush=True)


def a_tiempo():
    if time.monotonic() > FIN:
        raise SinLectura('se acabó el tiempo de lectura')


def cambio(datos):
    return max(datos.st_mtime_ns, datos.st_ctime_ns)


def fijar_raiz():
    """Entra en la carpeta de pruebas. Desde aquí todo va por nombre, así que cambiar la ruta no cambia lo que se borra."""
    antes = os.lstat(RAIZ)
    os.chdir(RAIZ)
    ahora = os.stat('.')
    if os.path.realpath(RAIZ) != RAIZ or (antes.st_dev, antes.st_ino) != (ahora.st_dev, ahora.st_ino):
        raise SinLectura('la carpeta de pruebas es un enlace')


def es_prueba(nombre):
    if not NOMBRE.fullmatch(os.fsencode(nombre)):
        return False
    try:
        datetime.datetime.strptime(nombre, '%Y-%m-%d_%H%M%S')
    except ValueError:
        return False
    datos = os.lstat(nombre)
    return stat.S_ISDIR(datos.st_mode) and datos.st_uid == os.getuid()


def contenido(ruta, puede_faltar=False):
    """La entrada y todo lo que tiene dentro, sin seguir enlaces."""
    a_tiempo()
    try:
        datos = os.lstat(ruta)
        hijos = os.listdir(ruta) if stat.S_ISDIR(datos.st_mode) else ()
    except FileNotFoundError:
        if puede_faltar:
            return
        raise
    yield ruta, datos
    for nombre in hijos:
        yield from contenido(ruta + '/' + nombre, puede_faltar)


def bytes_si_quieta(ruta):
    """Lo que ocupa, o None si algo cambió hace menos de 3 días o cambia mientras se mira."""
    try:
        total = 0
        for _, datos in contenido(ruta):
            if cambio(datos) > LIMITE_NS:
                return None
            total += datos.st_blocks * 512
        return total
    except FileNotFoundError:
        return None


def citadas_en_hilos():
    forma = '*' + '-'.join(['[0-9]' * 4, '[0-9]' * 2, '[0-9]' * 2]) + '_' + '[0-9]' * 6 + '*'
    base = sqlite3.connect(f'file:{HILOS}?mode=ro', uri=True, timeout=30)
    base.set_progress_handler(lambda: time.monotonic() > FIN, 100000)
    abiertos = ("select thread_id from orchestration_v2_projection_threads"
                " where json_extract(payload_json,'$.archivedAt') is null and json_extract(payload_json,'$.deletedAt') is null")
    if base.execute(abiertos + ' limit 1').fetchone() is None:
        raise SinLectura('ningún hilo abierto')
    for tabla in ('messages', 'turn_items'):
        for (texto,) in base.execute(f"select payload_json from orchestration_v2_projection_{tabla}"
                                     f" where thread_id in ({abiertos}) and payload_json glob ?", (forma,)):
            yield from NOMBRE.findall(texto.encode('utf-8', 'replace'))


def citadas_en_encargos(fechas, desde_ns):
    """En el contenido, el nombre o el destino de enlace de lo que cambió desde esa hora, en encargos activos."""
    for raiz in ENCARGOS:
        for encargo in os.listdir(raiz):
            entradas = list(contenido(os.path.realpath(raiz + '/' + encargo), puede_faltar=True))
            cambios = [c for c in (cambio(datos) for _, datos in entradas) if c > LIMITE_NS]
            if not cambios:
                continue
            # Si antes de esa hora estaba parado, no se ha leído nunca: se lee entero.
            desde = desde_ns if min(cambios) <= desde_ns else 0
            for ruta, datos in entradas:
                if stat.S_ISLNK(datos.st_mode):
                    yield from NOMBRE.findall(destino_de(ruta))
                    if os.path.isfile(ruta):
                        yield from nombres_en(ruta, fechas)
                elif cambio(datos) <= desde:
                    continue
                # En menos de 17 bytes no cabe un nombre.
                elif stat.S_ISREG(datos.st_mode) and datos.st_size >= LARGO:
                    yield from nombres_en(ruta, fechas)
                yield from NOMBRE.findall(os.fsencode(ruta))


def destino_de(enlace):
    try:
        return os.fsencode(os.readlink(enlace))
    except FileNotFoundError:
        return b''


def citadas(fechas, desde_ns):
    return {os.fsdecode(n) for n in (*citadas_en_encargos(fechas, desde_ns), *citadas_en_hilos())}


def nombres_en(ruta, fechas):
    try:
        with open(ruta, 'rb') as archivo:
            cola = b''
            while bloque := archivo.read(1 << 20):
                a_tiempo()
                bloque = cola + bloque
                cola = bloque[1 - LARGO:]
                if any(fecha in bloque for fecha in fechas):
                    yield from NOMBRE.findall(bloque)
    except FileNotFoundError:
        pass


def en_comandos():
    comandos = subprocess.run(['ps', '-axww', '-o', 'command='], capture_output=True, timeout=60)
    if comandos.returncode or not comandos.stdout.strip():
        raise SinLectura('ps no dio los comandos')
    return {os.fsdecode(n) for n in NOMBRE.findall(comandos.stdout)}


def abiertas():
    """Nombres en archivos abiertos y carpetas de trabajo. Falla si lsof no ve la que abre aquí."""
    propio = os.open('.', os.O_RDONLY)
    try:
        captura = subprocess.run(['lsof', '-nP', '-w', '-Fn'], capture_output=True, timeout=60)
    finally:
        os.close(propio)
    if captura.returncode or b'n' + os.fsencode(RAIZ) not in captura.stdout.splitlines():
        raise SinLectura('lsof no dio una captura completa')
    return {os.fsdecode(n) for n in NOMBRE.findall(captura.stdout)}


def quietas(nombres):
    return {n: ocupa for n in nombres for ocupa in [bytes_si_quieta(n)] if ocupa is not None}


def pasada():
    fijar_raiz()
    viejas = quietas(n for n in sorted(os.listdir('.')) if es_prueba(n))
    if not viejas:
        return log('regla 10: ninguna prueba con 3 días sin cambios')
    fechas = {os.fsencode(n[:LARGO - 6]) for n in viejas}
    con_cita = citadas(fechas, 0)
    # Leer todas las citas tarda minutos: antes de borrar se vuelve a mirar todo, y lo abierto al final.
    con_uso = en_comandos()
    con_cita |= citadas(fechas, INICIO_NS)
    libres = quietas(n for n in viejas if n not in con_cita and es_prueba(n))
    con_uso |= abiertas()
    libres = {n: ocupa for n, ocupa in libres.items() if n not in con_uso}
    log(f'regla 10: {len(viejas)} pruebas con 3 días sin cambios; conservo {len(con_cita & viejas.keys())} citadas'
        f' y {len(con_uso & viejas.keys())} en uso')
    for nombre in libres:
        if not ENSAYO:
            shutil.rmtree(nombre)
        log(f"{'[dry-run] borraría' if ENSAYO else 'borrado'} {RAIZ}/{nombre} (regla 10: prueba sin cambios en 3 días)")
    if libres:
        log(f'regla 10: {len(libres)} pruebas, de {min(libres)[:10]} a {max(libres)[:10]}, {sum(libres.values()) / 2**20:.0f} MB')


try:
    pasada()
except (OSError, sqlite3.Error, subprocess.SubprocessError, SinLectura) as error:
    log(f'regla 10: no sigo borrando: {type(error).__name__}: {error}')
PY_MAESTRO
}
if [ -e "$MAESTRO" ] && { [ "$DRY" = 1 ] || [ ! -e "$STAMP_MAESTRO" ] ||
    [ -n "$(acotado "regla 10: sello" "$STAMP_MAESTRO" find "$STAMP_MAESTRO" -mmin +1440)" ]; }; then
  # El sello va antes: una pasada que no pudo leer algo tampoco repite el recorrido cada hora.
  [ "$DRY" = 1 ] || touch "$STAMP_MAESTRO"
  limpiar_maestro
fi

log "fin (libre: $(libre_gb) GB, antes: ${antes} GB)"
