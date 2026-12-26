#!/bin/sh
# Instala una copia nueva y conserva las anteriores. Sólo --activar pone en marcha el LaunchAgent.
set -eu
umask 077
modo=${1:-instalar}
origen=$(CDPATH='' cd -- "$(dirname -- "$0")" && pwd)
lib="$HOME/.local/lib/boat-freno"
bin="$HOME/.local/bin/boat-freno"
etiqueta=local.pao.boat-freno
agente="$HOME/Library/LaunchAgents/$etiqueta.plist"
dominio="gui/$(id -u)"
fecha=$(date +%Y%m%d-%H%M%S)-$$

descargar() {
  launchctl print "$dominio/$etiqueta" >/dev/null 2>&1 || return 0
  launchctl bootout "$dominio/$etiqueta"
  for _ in 1 2 3 4 5 6 7 8 9 10; do
    launchctl print "$dominio/$etiqueta" >/dev/null 2>&1 || return 0
    sleep 1
  done
  echo 'boat-freno: launchd no soltó el LaunchAgent en 10 s' >&2
  exit 1
}

case "$modo" in
  instalar)
    version="$lib/$fecha"
    mkdir -p "$version" "${bin%/*}"
    cp "$origen/boat_freno.py" "$origen/$etiqueta.plist" "$version/"
    chmod 700 "$version/boat_freno.py"
    if launchctl print "$dominio/$etiqueta" >/dev/null 2>&1 && ! "$version/boat_freno.py" revisar --seco; then
      echo 'boat-freno: el LaunchAgent está cargado y el código nuevo no pasa --seco; no cambió el enlace' >&2
      exit 1
    fi
    if [ -L "$bin" ]; then
      printf 'Anterior: %s\n' "$(readlink "$bin")"
    elif [ -e "$bin" ]; then
      mv "$bin" "$bin.bak-$fecha"
    fi
    ln -sfn "$version/boat_freno.py" "$bin"
    printf 'Instalado: %s\nEl LaunchAgent no cambió; se activa con --activar.\n' "$version" ;;
  --activar)
    # Con el plist en LaunchAgents, macOS lo arrancaría en el siguiente inicio de sesión: por eso no se copia al instalar.
    "$bin" revisar --seco
    mkdir -p "${agente%/*}"
    descargar
    cp "$(dirname "$(readlink "$bin")")/$etiqueta.plist" "$agente"
    plutil -lint "$agente"
    launchctl bootstrap "$dominio" "$agente" ;;
  --desactivar)
    descargar
    if [ -e "$agente" ]; then mv "$agente" "$lib/$etiqueta.plist.retirado-$fecha"; fi ;;
  *)
    echo 'Uso: instalar.sh [--activar|--desactivar]' >&2
    exit 2 ;;
esac
