#!/bin/bash
# Instala el vigilante como LaunchAgent del usuario. Repetirlo sin cambios no reinicia nada.
set -euo pipefail

etiqueta=local.pao.git-memoria
origen=$(cd "$(dirname "$0")" && pwd)/vigilante.py
programa="$HOME/.local/lib/pao-git-memoria/vigilante.py"
plist="$HOME/Library/LaunchAgents/$etiqueta.plist"
registro="$HOME/.local/state/pao/git-memoria"
dominio="gui/$(id -u)"

uso() {
    echo 'Uso: instalar.sh [--umbral-gb N] [--intervalo S] [--seco] | --desinstalar' >&2
    exit 2
}

cargado() { launchctl print "$dominio/$etiqueta" >/dev/null 2>&1; }

descargar() {
    cargado || return 0
    launchctl bootout "$dominio/$etiqueta"
    # bootout puede volver antes de que launchd suelte la etiqueta.
    for _ in $(seq 50); do
        cargado || return 0
        sleep 0.1
    done
    echo "launchd no descargó $etiqueta" >&2
    return 1
}

# launchd puede rechazar la carga justo después de soltar la etiqueta.
cargar() {
    launchctl bootstrap "$dominio" "$plist" && return
    sleep 1
    launchctl bootstrap "$dominio" "$plist"
}

[ "$(uname)" = Darwin ] || { echo 'Sólo macOS' >&2; exit 1; }

if [ "${1:-}" = --desinstalar ]; then
    [ $# = 1 ] || uso
    descargar
    rm -f "$plist" "$programa"
    if [ -d "$(dirname "$programa")" ]; then rmdir "$(dirname "$programa")" 2>/dev/null || true; fi
    echo "Desinstalado. El registro queda en $registro"
    exit
fi

for opcion in "$@"; do
    case "$opcion" in --una-vez|-h|--help) uso ;; esac
done
# Valida las opciones y las lecturas del sistema antes de escribir nada.
/usr/bin/python3 -I "$origen" "$@" --una-vez --seco >/dev/null

mkdir -p "$(dirname "$programa")" "$(dirname "$plist")" "$registro"
# El registro lleva argumentos de comandos.
chmod 700 "$registro"
temporal=$(mktemp -d)
nuevo="$temporal/nuevo.plist"
trap 'rm -rf "$temporal"' EXIT
/usr/bin/python3 -I - "$nuevo" "$etiqueta" "$registro" /usr/bin/python3 -I "$programa" "$@" <<'PY'
import plistlib
import sys

destino, etiqueta, registro, *argumentos = sys.argv[1:]
with open(destino, 'wb') as salida:
    plistlib.dump({
        'Label': etiqueta,
        'ProgramArguments': argumentos,
        'RunAtLoad': True,
        'KeepAlive': True,
        # Sin esto macOS puede retrasar los ciclos justo cuando falta memoria.
        'ProcessType': 'Interactive',
        'StandardOutPath': registro + '/cierres.log',
        'StandardErrorPath': registro + '/errores.log',
    }, salida)
PY
chmod 644 "$nuevo"

if cmp -s "$origen" "$programa" && cmp -s "$nuevo" "$plist" && cargado; then
    echo 'Sin cambios: ya estaba instalado y cargado'
    exit
fi
# Las copias van antes de descargar: si fallan, el servicio actual sigue en marcha.
cp "$origen" "$temporal/nuevo.py"
anterior=
if cargado && [ -f "$programa" ] && [ -f "$plist" ]; then
    cp -p "$programa" "$temporal/anterior.py"
    cp -p "$plist" "$temporal/anterior.plist"
    anterior=1
fi
descargar
mv "$temporal/nuevo.py" "$programa"
mv "$nuevo" "$plist"
if ! cargar; then
    if [ -n "$anterior" ]; then
        mv "$temporal/anterior.py" "$programa"
        mv "$temporal/anterior.plist" "$plist"
        if cargar; then
            echo 'launchd no cargó la versión nueva: sigue la versión anterior' >&2
            exit 1
        fi
    fi
    echo 'launchd no cargó el servicio: el equipo queda sin vigilante. Repite la instalación' >&2
    exit 1
fi
echo "Instalado. Registro: $registro/cierres.log"
