# Pruebas rápidas en Boat

Interruptor para mandar las pruebas rápidas a las VM de Boat cuando el desk y la
Mini no dan abasto. Está apagado por omisión. Python 3.9 y stdlib.

```sh
boat-rapidas estado
boat-rapidas encender            # hasito y mitote; o nombra uno
boat-rapidas apagar hasito
```

Escribe `1` o `0` en `~/.config/<repo>-pruebas/boat`. Vale para el usuario y el
equipo donde se lanza la prueba. Al cambiarlo, cuenta desde la siguiente prueba:
las que ya corren siguen donde están. mitote lee ese archivo en su propio
lanzador. Hasito lo lee por el comando de abajo. Jale todavía no lo lee.

## Lanzar una dirigida de Hasito

Usa las opciones de siempre de `scripts/mini/run.sh`, con `boat-rapidas` en su lugar:

```sh
boat-rapidas --entorno auto --worktree "$PWD" --owner sesion-1 \
  --etiqueta dirigida-focal --script /tmp/prueba.sh --evidencia /tmp/evidencia
```

`verificar.py` y `rojo.py` lo aceptan con
`--entorno auto --lanzador ~/.local/bin/boat-rapidas`. Sin `--entorno auto` usan la Mini.

- **Encendido.** Con `--entorno auto`, que es el valor por omisión, las etiquetas
  `dirigida-`, `repro-` y `diag-` esperan hasta 240 s un lugar en Boat
  (`SEN_BOAT_ESPERAR` lo cambia). Si Boat no arranca la prueba, sigue una sola vez con
  `auto` en el desk o la Mini. Pasa lo mismo si la rama no conoce Boat o si hay cambios
  sin commit en archivos rastreados. Los archivos sin seguimiento no viajan a Boat.
- **Apagado**, o con otra etiqueta: va directo a `auto`. `--entorno boat` cuenta como
  `auto`, y `desk` y `mini` fijan ese host siempre. Para fijar Boat aunque esté apagado, llama a `run.sh --entorno boat`.
- **Nunca corre dos veces.** Si Boat la arrancó, si queda una reserva por conciliar o
  si cortaste la espera, devuelve el código de `run.sh` y su carpeta, que dice cómo
  reanudar.
- **Evidencia.** stdout trae sólo la carpeta de la corrida que vale. El intento
  rechazado queda en `<evidencia>/boat-rechazos/`.

**Tú decides si la prueba cabe en Boat.** El comando no revisa el guion. La VM es
Linux y recibe sólo los archivos rastreados del commit: instala las dependencias en
el guion. Tiene `bun`, `pytest-dirigida.sh` y Docker con PostgreSQL. No la uses si la
prueba necesita `.env`, `excels/`, la historia de Git, macOS o un servicio del desk,
ni si se omite sola cuando le falta algo: saldría verde sin haber corrido. En esos
casos llama a `run.sh`.

## Instalar

`./instalar.sh --seco`, `./instalar.sh` y `./instalar.sh --retirar`. Guarda las
versiones anteriores como `.bak-<fecha>`. Instalar no enciende nada.

Pruebas: `python3 -I -m unittest discover -s fleet/boat-rapidas/tests -v`.
