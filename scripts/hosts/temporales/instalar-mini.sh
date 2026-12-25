#!/usr/bin/env bash
# Se corre en la Mini. No enciende el borrado: eso es crear `encendido` a mano.
set -euo pipefail
origen=$(cd "$(dirname "$0")" && pwd)
destino=$HOME/.local/share/pao/temporales
protegidos=$HOME/.local/state/pao/temporales/protegidos.txt
label=com.cosmonaut.temporales
plist=$HOME/Library/LaunchAgents/$label.plist
# Los bytes salen del commit, no del árbol: así la versión anotada los identifica.
sha=$(git -C "$origen" rev-parse HEAD)
git -C "$origen" fetch -q origin main
git -C "$origen" merge-base --is-ancestor "$sha" origin/main ||
  { echo "instalar-mini.sh: $sha no está en origin/main" >&2; exit 1; }
[ -f "$protegidos" ] || { echo "instalar-mini.sh: falta $protegidos" >&2; exit 1; }
mkdir -p "$destino" "${plist%/*}" "$HOME/Library/Logs"
git -C "$origen" show "$sha:./temporales.py" > "$destino/temporales.py.nuevo"
git -C "$origen" show "$sha:./$label.plist" | sed "s|@HOME@|$HOME|g" > "$plist.nuevo"
mv "$destino/temporales.py.nuevo" "$destino/temporales.py"
mv "$plist.nuevo" "$plist"
printf 'sha=%s\ninstalado=%s\n' "$sha" "$(date -u +%FT%TZ)" > "$destino/version.nuevo"
mv "$destino/version.nuevo" "$destino/version"
dominio=gui/$(id -u)
launchctl bootout "$dominio/$label" 2>/dev/null || true
# bootout vuelve antes de soltar el job, y bootstrap falla mientras siga cargado.
for _ in 1 2 3 4 5 6 7 8 9 10; do
  launchctl print "$dominio/$label" >/dev/null 2>&1 || break
  sleep 1
done
launchctl bootstrap "$dominio" "$plist"
echo "temporales: instalado $sha"
