#!/usr/bin/env bash
# Se corre en el desk, desde un checkout.
set -euo pipefail
origen=$(cd "$(dirname "$0")" && pwd)
bin=$HOME/.local/bin
unidades=$HOME/.config/systemd/user
estado=$HOME/.local/state/pao/limpieza-desk
guiones=(limpieza-remote-run.sh limpieza-docker.sh temporales-android.sh temporales-android.ps1)
units=(limpieza-remote-run.service limpieza-remote-run.timer limpieza-docker.service limpieza-docker.timer)
# Los bytes salen del commit, no del árbol: así la versión anotada los identifica.
sha=$(git -C "$origen" rev-parse HEAD)
git -C "$origen" fetch -q origin main
git -C "$origen" merge-base --is-ancestor "$sha" origin/main ||
  { echo "instalar.sh: $sha no está en origin/main" >&2; exit 1; }
anterior=$estado/anterior-$(date -u +%Y%m%dT%H%M%SZ)
mkdir -p "$bin" "$unidades" "$anterior" "$HOME/.local/state/limpieza-docker"
for f in "${guiones[@]}"; do git -C "$origen" show "$sha:./$f" > "$bin/$f.nuevo"; done
for f in "${units[@]}"; do git -C "$origen" show "$sha:./$f" > "$unidades/$f.nuevo"; done
chmod 755 "$bin"/{limpieza-remote-run,limpieza-docker,temporales-android}.sh.nuevo
poner() {
  [ ! -e "$1" ] || cp -p "$1" "$anterior/"
  mv "$1.nuevo" "$1"
}
for f in "${guiones[@]}"; do poner "$bin/$f"; done
for f in "${units[@]}"; do poner "$unidades/$f"; done
printf 'sha=%s\ninstalado=%s\n' "$sha" "$(date -u +%FT%TZ)" > "$estado/version"
systemctl --user daemon-reload
systemctl --user enable limpieza-remote-run.timer limpieza-docker.timer
# restart: un timer que ya estaba activo no toma el horario nuevo con enable.
systemctl --user restart limpieza-remote-run.timer limpieza-docker.timer
echo "limpieza-desk: instalado $sha; lo anterior quedó en $anterior"
