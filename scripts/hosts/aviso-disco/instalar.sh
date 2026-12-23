#!/usr/bin/env bash
# Instala el aviso de disco en este Mac. Copia desde su propia carpeta: córrelo desde un worktree aparte.
set -euo pipefail
origen=$(cd "$(dirname "$0")" && pwd)
label=com.cosmonaut.pao-aviso-disco
lib="$HOME/.local/lib/pao-aviso-disco"
plist="$HOME/Library/LaunchAgents/$label.plist"
dominio="gui/$(id -u)"
case "${1:-}" in
  '') accion=instalar ;;
  --retirar) accion=retirar ;;
  *) echo 'uso: instalar.sh [--retirar]' >&2; exit 2 ;;
esac
if [ "$accion" = instalar ] && [ ! -f "$HOME/.config/pao/aviso-disco.json" ]; then
  echo 'aviso-disco: falta ~/.config/pao/aviso-disco.json con {"hilos_t3": ["<hilo>"]}' >&2
  exit 2
fi
if launchctl print "$dominio/$label" >/dev/null 2>&1; then
  launchctl bootout "$dominio/$label"
  for _ in 1 2 3 4 5 6 7 8 9 10; do
    launchctl print "$dominio/$label" >/dev/null 2>&1 || break
    sleep 1
  done
fi
if [ "$accion" = retirar ]; then
  rm -f "$plist" "$lib/aviso_disco.py" "$lib/aviso_t3.py"
  exit
fi
mkdir -p "$lib" "$HOME/Library/LaunchAgents" "$HOME/Library/Logs"
install -m 644 "$origen/aviso_disco.py" "$origen/../../../fleet/tren/aviso_t3.py" "$lib/"
/usr/bin/python3 -I - "$plist" "$label" "$lib/aviso_disco.py" "$HOME/Library/Logs/pao-aviso-disco.log" <<'PY'
import plistlib
import sys
ruta, label, programa, log = sys.argv[1:]
with open(ruta, 'wb') as salida:
    plistlib.dump(dict(Label=label, ProgramArguments=['/usr/bin/python3', '-IB', programa],
                       StartInterval=60, RunAtLoad=True, StandardOutPath=log, StandardErrorPath=log), salida)
PY
launchctl bootstrap "$dominio" "$plist"
