#!/usr/bin/env bash
# Sólo el workflow permitido de cada repositorio, desde main, puede ejecutar trabajos aquí.
set -euo pipefail
# Salir con 1 no basta: el runner marca el trabajo como fallido y sigue con los
# pasos `if: always()`. El rechazo termina al proceso del trabajo, y con él todos sus pasos.
rechazar() {
  printf 'gha-runner: %s no aceptado: %s\n' "$1" "$2" >&2
  pid=$PPID
  for _ in 1 2 3 4 5 6; do
    case "$(ps -o comm= -p "$pid" 2>/dev/null)" in
      *Runner.Worker)
        # Da tiempo a que la línea llegue al log. KILL: con TERM o INT el runner cancela y corre `always()`.
        sleep 2
        kill -KILL "$pid"
        exit 1 ;;
    esac
    pid=$(ps -o ppid= -p "$pid" 2>/dev/null | tr -d ' ') || break
    [ "${pid:-0}" -gt 1 ] || break
  done
  echo 'gha-runner: no se encontró el proceso del trabajo; no se pudo detener' >&2
  exit 1
}
case "${GITHUB_REPOSITORY:-}" in
  SEN-HASO/Hasito) workflow=gate-noche.yml ;;
  SEN-HASO/sen-plataforma) workflow=salud.yml ;;
  *) rechazar GITHUB_REPOSITORY "${GITHUB_REPOSITORY-<ausente>}" ;;
esac
[ "${GITHUB_WORKFLOW_REF:-}" = "$GITHUB_REPOSITORY/.github/workflows/$workflow@refs/heads/main" ] \
  || rechazar GITHUB_WORKFLOW_REF "${GITHUB_WORKFLOW_REF-<ausente>}"
case "${GITHUB_EVENT_NAME:-}" in
  schedule|workflow_dispatch) ;;
  *) rechazar GITHUB_EVENT_NAME "${GITHUB_EVENT_NAME-<ausente>}" ;;
esac
