#!/bin/sh
set -eu
umask 077

source_dir=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
lib="$HOME/.local/lib/boat-pool"
bin="$HOME/.local/bin"
agents="$HOME/Library/LaunchAgents"
domain="gui/$(id -u)"
state="${XDG_STATE_HOME:-$HOME/.local/state}/boat-pool"
config="${XDG_CONFIG_HOME:-$HOME/.config}/boat-pool"

mkdir -p "$lib" "$bin" "$agents" "$state" "$config"
release=$(mktemp -d "$lib/package.XXXXXXXX")
for module in boat-pool boat_api.py pool.py budget.py admission.py authority.py cobertura.py; do
  cp "$source_dir/$module" "$release/"
done
# vigilar reduce la exposición; cobertura renueva el comprobante antes de que venza.
for label in boat-pool boat-cobertura; do
  cp "$source_dir/launchagents/local.pao.$label.plist" "$agents/local.pao.$label.plist"
  plutil -lint "$agents/local.pao.$label.plist"
done

if [ ! -f "$config/pool.json" ]; then
  printf 'Configura %s antes de cargar el LaunchAgent.\n' "$config/pool.json" >&2
  exit 64
fi
descargar() {
  job="$domain/local.pao.$1"
  agent="$agents/local.pao.$1.plist"
  launchctl print "$job" >/dev/null 2>&1 || return 0
  launchctl bootout "$domain" "$agent"
  for _ in 1 2 3 4 5 6 7 8 9 10; do
    launchctl print "$job" >/dev/null 2>&1 || return 0
    sleep 1
  done
  echo "boat-pool: launchd no soltó $1 en 10 s" >&2
  exit 1
}
python3 -IB - "$release" "$config" <<'PY'
import sys
from pathlib import Path
directory = Path(sys.argv[1])
sys.path.insert(0, str(directory))
import authority
from pool import atomic_json
config = authority.read(Path(sys.argv[2]) / 'pool.json')
# Las raíces XDG de esta instalación: la autoridad sólo reconoce el paquete con ellas.
config_dir, root = authority.roots()
atomic_json(directory / 'release.json', dict(files=authority.release(directory),
            home=str(Path.home().resolve()), org=config['org'], generation=directory.name,
            raices=dict(config=str(config_dir), estado=str(root))))
PY
descargar boat-cobertura
descargar boat-pool
python3 -IB - "$release" "$bin" <<'PY'
import os, sys
from pathlib import Path
directory, dest = map(Path, sys.argv[1:])
sys.path.insert(0, str(directory))
from authority import digest, read, roots
from pool import atomic_json, lock, private_dir, sync_dir
root = private_dir(roots()[1])
with lock(root / 'org.lock'):
    link = dest / directory.name
    link.symlink_to(directory / 'boat-pool')
    atomic_json(root / 'active.json', digest(read(directory / 'release.json')))
    os.replace(link, dest / 'boat-pool')
    sync_dir(dest)
PY
launchctl bootstrap "$domain" "$agents/local.pao.boat-pool.plist"
launchctl bootstrap "$domain" "$agents/local.pao.boat-cobertura.plist"
