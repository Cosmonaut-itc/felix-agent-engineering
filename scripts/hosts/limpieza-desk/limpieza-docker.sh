#!/usr/bin/env bash
# Borra contenedores detenidos (Exited/Created) con más de 2 h. No toca contenedores que corren.
# 388 detenidos hacían que containerd saltara a 1,5–3 núcleos cada ~10 s (2026-11-26).
set -u
log=~/.local/state/limpieza-docker/limpieza.log
exec 9>~/.local/state/limpieza-docker/candado
flock -n 9 || { echo "$(date -u +%FT%TZ) otra limpieza sigue corriendo" >> "$log"; exit 0; }
antes=$(timeout 60 docker ps -a -q --filter status=exited --filter status=created | wc -l) || { echo "$(date -u +%FT%TZ) docker no respondió" >> "$log"; exit 0; }
salida=$(timeout 900 docker container prune -f --filter until=2h 2>&1); rc=$?
despues=$(timeout 60 docker ps -a -q --filter status=exited --filter status=created | wc -l)
echo "$(date -u +%FT%TZ) rc=$rc detenidos_antes=$antes detenidos_despues=$despues $(echo "$salida" | tail -1)" >> "$log"
