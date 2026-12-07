#!/bin/bash
# Instala un paquete del tren: SHA40 ya publicado, en un hueco sin coordinadores de Jale.
# Uso: instalar-paquete.sh <SHA40> [--esperar-ci <PR>] [--repo R ...]
# Salidas: 0 instalado, 75 sin hueco (o candado ocupado) al vencer el plazo, 1 CI rojo,
# 2 comprobación previa o uso (nada cambió), 3 instalación a medias. No reinstala el pool de Boat: eso es de su propio paquete.
# Rutas y herramientas se sustituyen por variables de entorno, para probarlo sin tocar producción.
set -euo pipefail

aqui="$(cd "$(dirname "$0")" && pwd)"
checkout="${PAO_TREN_CHECKOUT:-$HOME/.local/share/personal-agent-orchestration}"
estado="${XDG_STATE_HOME:-$HOME/.local/state}/pao-tren"
espera_pool="${PAO_TREN_ESPERA_POOL:-$HOME/.local/state/boat-pool/espera}"
repo_pao="${PAO_TREN_REPO_PAO:-Cosmonaut-itc/felix-agent-engineering}"
plazo_hueco="${PAO_TREN_PLAZO_HUECO_S:-5400}"
plazo_ci="${PAO_TREN_PLAZO_CI_S:-3600}"
sondeo="${PAO_TREN_SONDEO_S:-5}"
ps_bin="${PAO_TREN_PS:-ps}"

uso() { echo "uso: $0 <SHA40> [--esperar-ci <PR>] [--repo R ...]" >&2; exit 2; }
[ $# -ge 1 ] || uso
sha="$1"; shift
[[ "$sha" =~ ^[0-9a-f]{40}$ ]] || { echo "SHA debe ser SHA40 hexadecimal minúsculo" >&2; exit 2; }
pr_ci=""
repos=()
while [ $# -gt 0 ]; do
  case "$1" in
    --esperar-ci) [ $# -ge 2 ] || uso; pr_ci="$2"; shift 2 ;;
    --repo) [ $# -ge 2 ] || uso; repos+=("$2"); shift 2 ;;
    *) uso ;;
  esac
done

activos="$(python3 -I "$aqui/inscripcion.py" | awk '$2 == "activo" { print $1 }')"
if [ "${#repos[@]}" -eq 0 ]; then
  while IFS= read -r r; do [ -n "$r" ] && repos+=("$r"); done <<< "$activos"
else
  for r in "${repos[@]}"; do
    grep -qxF "$r" <<< "$activos" || { echo "repo sin inscripción activa: $r" >&2; exit 2; }
  done
fi
[ "${#repos[@]}" -gt 0 ] || { echo "ningún repo activo en el registro" >&2; exit 2; }

# Se repite dentro del candado: otro paquete pudo instalarse mientras este esperaba.
comprobar() {
  test -z "$(git -C "$1" status --porcelain)" || { echo "checkout instalado sucio" >&2; return 2; }
  git -C "$1" cat-file -e "$2^{commit}" 2>/dev/null || { echo "el checkout no tiene $2" >&2; return 2; }
  git -C "$1" merge-base --is-ancestor HEAD "$2" || { echo "HEAD del checkout no es ancestro de $2" >&2; return 2; }
}
comprobar "$checkout" "$sha" || exit 2

if [ -n "$pr_ci" ]; then
  fin_ci=$(( $(date +%s) + plazo_ci ))
  while :; do
    cabeza="$(gh pr view "$pr_ci" --repo "$repo_pao" --json headRefOid --jq .headRefOid)"
    [ "$cabeza" = "$sha" ] || { echo "el PR $pr_ci ya no está en $sha (head $cabeza)" >&2; exit 1; }
    set +e; gh pr checks "$pr_ci" --repo "$repo_pao" >/dev/null; rc=$?; set -e
    [ "$rc" -eq 0 ] && break
    # gh pr checks: 8 pendiente, 1 fallo.
    [ "$rc" -eq 8 ] || { echo "CI rojo en el PR $pr_ci (gh rc=$rc)" >&2; exit 1; }
    [ "$(date +%s)" -ge "$fin_ci" ] && { echo "CI sin terminar tras ${plazo_ci}s" >&2; exit 75; }
    sleep "$sondeo"
  done
fi

libre() {
  local vivos
  vivos="$(LC_ALL=C "$ps_bin" -axo pid=,command= | LC_ALL=C grep -a 'ejecucion_jale\.py' | LC_ALL=C grep -av grep || true)"
  [ -z "$vivos" ] && [ -z "$(ls -A "$espera_pool" 2>/dev/null)" ]
}

# Dentro del candado se repiten el hueco y las comprobaciones previas; el primer repo lleva --resumen.
# Un fallo después del checkout sale con 3: instalación a medias, con el SHA anterior y lo que faltó.
dentro() {
  set -euo pipefail
  checkout="$1"; sha="$2"; estado="$3"; shift 3
  libre || { echo OCUPADO; exit 75; }
  comprobar "$checkout" "$sha" || exit 2
  antes="$(git -C "$checkout" rev-parse HEAD)"
  echo "ANTES tren=$antes"
  if [ -f "$estado/config.json" ]; then
    cp -p "$estado/config.json" "$estado/config.json.bak-$(date -u +%Y%m%dT%H%M%SZ)-${sha:0:7}"
  fi
  git -C "$checkout" checkout -q --detach "$sha" && test "$(git -C "$checkout" rev-parse HEAD)" = "$sha" ||
    { echo "A_MEDIAS tren=$sha antes=$antes paso=checkout faltan=$*" >&2; exit 3; }
  extra=(--resumen)
  faltan=("$@")
  for r in "$@"; do
    python3 -I "$checkout/fleet/tren/instalar.py" --repo "$r" --activo --vigia ${extra[@]+"${extra[@]}"} --cargar ||
      { echo "A_MEDIAS tren=$sha antes=$antes paso=instalar faltan=${faltan[*]}" >&2; exit 3; }
    extra=()
    faltan=("${faltan[@]:1}")
  done
  python3 -I "$checkout/fleet/tren/instalar.py" --archivables --cargar ||
    { echo "A_MEDIAS tren=$sha antes=$antes paso=archivables faltan=archivables" >&2; exit 3; }
  printf 'INSTALADO tren=%s antes=%s a %s\n' "$sha" "$antes" "$(date -u +%FT%TZ)"
}
export -f dentro libre comprobar
export espera_pool ps_bin

fin=$(( $(date +%s) + plazo_hueco ))
while :; do
  if libre; then
    set +e
    salida="$("$checkout/fleet/tren/pao-tren" candado -- bash -c 'dentro "$@"' dentro "$checkout" "$sha" "$estado" "${repos[@]}")"
    rc=$?
    set -e
    # La línea INSTALADO va al final, después del JSON del candado.
    printf '%s\n' "$salida" | grep -v '^INSTALADO ' || true
    if [ "$rc" -eq 0 ]; then printf '%s\n' "$salida" | grep '^INSTALADO '; exit 0; fi
    [ "$rc" -ne 75 ] && { echo "FALLO rc=$rc" >&2; exit "$rc"; }
  fi
  [ "$(date +%s)" -ge "$fin" ] && { echo "SIN_HUECO tras ${plazo_hueco}s" >&2; exit 75; }
  sleep "$sondeo"
done
