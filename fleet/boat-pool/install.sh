#!/bin/sh
set -eu
umask 077

source_dir=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
lib="$HOME/.local/lib/boat-pool"
bin="$HOME/.local/bin"
agent="$HOME/Library/LaunchAgents/local.pao.boat-pool.plist"
domain="gui/$(id -u)"
job="$domain/local.pao.boat-pool"
state="${XDG_STATE_HOME:-$HOME/.local/state}/boat-pool"
config="${XDG_CONFIG_HOME:-$HOME/.config}/boat-pool"

mkdir -p "$lib" "$bin" "${agent%/*}" "$state" "$config"
release=$(mktemp -d "$lib/package.XXXXXXXX")
for module in boat-pool boat_api.py pool.py budget.py admission.py authority.py; do
  cp "$source_dir/$module" "$release/"
done
cp "$source_dir/launchagents/local.pao.boat-pool.plist" "$agent"
plutil -lint "$agent"

if [ ! -f "$config/pool.json" ]; then
  printf 'Configura %s antes de cargar el LaunchAgent.\n' "$config/pool.json" >&2
  exit 64
fi
descargar() {
  launchctl print "$job" >/dev/null 2>&1 || return 0
  launchctl bootout "$domain" "$agent"
  for _ in 1 2 3 4 5 6 7 8 9 10; do
    launchctl print "$job" >/dev/null 2>&1 || return 0
    sleep 1
  done
  echo 'boat-pool: launchd no soltó el job en 10 s' >&2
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
atomic_json(directory / 'release.json', dict(files=authority.release(directory),
            home=str(Path.home().resolve()), org=config['org'], generation=directory.name))
PY
descargar
python3 -IB - "$release" "$bin" <<'PY'
import os, sys
from pathlib import Path
directory, dest = map(Path, sys.argv[1:])
sys.path.insert(0, str(directory))
from authority import digest, read
from pool import atomic_json, lock, private_dir, sync_dir
root = private_dir(Path.home() / '.local/state/boat-authority')
with lock(root / 'org.lock'):
    link = dest / directory.name
    link.symlink_to(directory / 'boat-pool')
    atomic_json(root / 'active.json', digest(read(directory / 'release.json')))
    os.replace(link, dest / 'boat-pool')
    sync_dir(dest)
PY
launchctl bootstrap "$domain" "$agent"
