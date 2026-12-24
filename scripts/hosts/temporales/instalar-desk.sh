#!/usr/bin/env bash
# Se corre en el desk, desde un checkout.
set -euo pipefail
origen=$(cd "$(dirname "$0")" && pwd)
destino=$HOME/.local/share/pao/imagenes
unidades=$HOME/.config/systemd/user
# Los bytes salen del commit, no del árbol: así la versión anotada los identifica.
sha=$(git -C "$origen" rev-parse HEAD)
git -C "$origen" fetch -q origin main
git -C "$origen" merge-base --is-ancestor "$sha" origin/main ||
  { echo "instalar-desk.sh: $sha no está en origin/main" >&2; exit 1; }
mkdir -p "$destino" "$unidades"
git -C "$origen" show "$sha:./imagenes.py" > "$destino/imagenes.py.nuevo"
for unidad in imagenes-viejas.service imagenes-viejas.timer; do
  git -C "$origen" show "$sha:./$unidad" > "$unidades/$unidad.nuevo"
done
mv "$destino/imagenes.py.nuevo" "$destino/imagenes.py"
for unidad in imagenes-viejas.service imagenes-viejas.timer; do
  mv "$unidades/$unidad.nuevo" "$unidades/$unidad"
done
printf 'sha=%s\ninstalado=%s\n' "$sha" "$(date -u +%FT%TZ)" > "$destino/version.nuevo"
mv "$destino/version.nuevo" "$destino/version"
systemctl --user daemon-reload
systemctl --user enable --now imagenes-viejas.timer
echo "imagenes-viejas: instalado $sha"
