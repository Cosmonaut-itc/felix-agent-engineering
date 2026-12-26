#!/bin/bash
# Limpieza horaria de ~/remote-run/work en el desk (SEN-6836, 2026-11-17).
# Misma regla que el agente limpieza-disco de la Mini: borra copias con más de 6 h sin uso.
# Protege: copias de tareas de Pueue pendientes, de corridas de los últimos 3 días sin exit,
# y las que son cwd de un proceso vivo. MODO=ensayo sólo cuenta.
set -u
MODO="${MODO:-borrar}"
TANDA="${TANDA:-500}"
PAUSA="${PAUSA:-0.2}"
LOG="$HOME/.local/state/limpieza-remote-run.log"
exec 9>"$HOME/.local/state/limpieza-remote-run.lock"
flock -n 9 || { echo "$(date -u +%FT%TZ) otra limpieza en curso" >> "$LOG"; exit 0; }
cd / || exit 1
W="$HOME/remote-run/work"
R="$HOME/remote-run/runs"
[ -d "$W" ] || exit 0
P=$(mktemp "$HOME/remote-run/.protegidos.XXXXXX") || exit 1
trap 'rm -f -- "$P"' EXIT
J=$("$HOME/.local/bin/pueue" status --json 2>/dev/null) && [ -n "$J" ] || { echo "$(date -u +%FT%TZ) pueue no respondió; no borro" >> "$LOG"; exit 1; }
rutas=$(printf '%s' "$J" | python3 -c '
import json,sys
d=json.load(sys.stdin)
for t in d["tasks"].values():
    st=t["status"]; s=list(st.keys())[0] if isinstance(st,dict) else st
    if s in ("Queued","Running","Paused","Stashed","Locked"): print(t.get("path") or "")
') || { echo "$(date -u +%FT%TZ) no pude leer la cola de pueue; no borro" >> "$LOG"; exit 1; }
unset J
while read -r r; do [ -n "$r" ] && [ -f "$r/meta" ] && sed -n 's/^mirror=remote-run\/work\///p' "$r/meta"; done <<< "$rutas" >> "$P"
corte=$(date -u -d '-3 days' +%Y%m%d)
for l in "$W"/*/.remote-run.lock; do
  [ -f "$l" ] || continue
  id=$(cat "$l"); dia=${id%%-*}
  [[ "$dia" =~ ^[0-9]{8}$ ]] || { basename "$(dirname "$l")" >> "$P"; continue; }
  if [ "$dia" -ge "$corte" ] && [ ! -f "$R/$id/exit" ]; then basename "$(dirname "$l")" >> "$P"; fi
done
for c in /proc/[0-9]*/cwd; do readlink "$c" 2>/dev/null; done | sed -n "s#^$HOME/remote-run/work/\([^/]*\).*#\1#p" >> "$P"
sort -u -o "$P" "$P"
# Borrar 100 mil archivos de golpe subió de 2 a 100-340 ms cada fsync de las suites que corren
# al lado; en tandas quedó en 5 ms. fwalk entra por descriptor: si alguien cambia una carpeta
# por un enlace a mitad de la pasada, no lo sigue, como tampoco lo sigue rm -rf.
borrar_en_tandas() {
  python3 -I - "$1" "$TANDA" "$PAUSA" <<'PY'
import os, sys, time
raiz, tanda, pausa = sys.argv[1], int(sys.argv[2]), float(sys.argv[3])
n = 0
for _, carpetas, archivos, fd in os.fwalk(raiz, topdown=False):
    for nombres, quitar in ((archivos, os.unlink), (carpetas, os.rmdir)):
        for nombre in nombres:
            try:
                quitar(nombre, dir_fd=fd)
            except OSError:
                pass
            n += 1
            if n % tanda == 0:
                time.sleep(pausa)
PY
}
TS=$(date -u +%Y%m%dT%H%M%SZ)
B="$HOME/remote-run/.borrando-$TS"
n=0; k=0
for d in "$W"/*/; do
  [ -d "$d" ] || continue
  d=${d%/}; name=${d##*/}
  [[ "$d" == "$HOME"/remote-run/work/?* && "$name" != */* && "$name" != . && "$name" != .. ]] || { echo "$(date -u +%FT%TZ) ruta rara: $d" >> "$LOG"; exit 1; }
  if grep -qxF -- "$name" "$P"; then k=$((k+1)); continue; fi
  if [ -n "$(find "$d" -maxdepth 2 -newermt '-6 hours' -print -quit 2>/dev/null)" ]; then k=$((k+1)); continue; fi
  n=$((n+1))
  if [ "$MODO" = borrar ]; then
    mkdir -p "$B" || exit 1
    # Un directorio ajeno (p. ej. vacío y de root, dejado por un montaje de Docker) no se
    # puede mover a otro padre; si está vacío, rmdir sí lo quita. Si no, se salta y la
    # pasada sigue: antes un solo fallo dejaba sin borrar todo work (2026-11-18 a 11-24).
    if ! mv -- "$d" "$B/$name" 2>/dev/null; then
      if rmdir -- "$d" 2>/dev/null; then
        echo "$(date -u +%FT%TZ) rmdir de copia vacía ajena: $d" >> "$LOG"
      else
        echo "$(date -u +%FT%TZ) mv falló, la salto: $d" >> "$LOG"
        n=$((n-1)); k=$((k+1))
      fi
    fi
  fi
done
antes=$(df -BG --output=used / | tail -1 | tr -d ' ')
if [ "$MODO" = borrar ]; then
  # Incluye restos de pasadas que murieron entre el mv y el rm.
  for v in "$HOME"/remote-run/.borrando-2*; do
    [ -d "$v" ] || continue
    [[ "$v" == "$HOME"/remote-run/.borrando-2* ]] || exit 1
    borrar_en_tandas "$v"
    rm -rf -- "$v" 2>/dev/null
    [ -e "$v" ] && echo "$(date -u +%FT%TZ) rm incompleto: $v" >> "$LOG"
  done
fi
despues=$(df -BG --output=used / | tail -1 | tr -d ' ')
echo "$(date -u +%FT%TZ) modo=$MODO borradas=$n conservadas=$k usado=$antes->$despues" >> "$LOG"
