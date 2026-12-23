# Pruebas rápidas en Boat

Interruptor para mandar las pruebas rápidas a las VM de Boat cuando el desk y la
Mini no dan abasto. Está apagado por omisión. Python 3.9 y stdlib.

```sh
boat-rapidas estado
boat-rapidas encender            # hasito, jale y mitote; o nombra uno
boat-rapidas apagar hasito
```

Escribe `1` o `0` en `~/.config/<repo>-pruebas/boat`. Vale para el usuario y el
equipo donde se lanza la prueba. Al cambiarlo, cuenta desde la siguiente prueba:
las que ya corren siguen donde están. mitote lee ese archivo en su propio
lanzador. Hasito y Jale lo leen por los comandos de abajo.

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
  (`SEN_BOAT_ESPERAR` lo cambia). Si Boat no arranca la prueba, sigue una sola vez en
  el desk. Pasa lo mismo si la rama no conoce Boat o si hay cambios
  sin commit en archivos rastreados. Los archivos sin seguimiento no viajan a Boat.
- **Apagado**, o con otra etiqueta: va directo al desk. `--entorno boat` cuenta como
  `auto`, y `desk` y `mini` fijan ese host siempre. Para fijar Boat aunque esté apagado, llama a `run.sh --entorno boat`.
- **A la Mini, sólo con `--entorno mini`.** Aquí `auto` no la elige aunque el desk tenga
  fila o no responda, a diferencia del `auto` de `run.sh`.
- **Nunca corre dos veces.** Si Boat la arrancó, si queda una reserva por conciliar o
  si cortaste la espera, devuelve el código de `run.sh` y su carpeta, que dice cómo
  reanudar.
- **Un verde vacío no cuenta.** Si Boat termina con 0, el comando lee el registro y
  puede salir con 77. Lo explica «Qué verde cuenta».
- **Evidencia.** stdout trae sólo la carpeta de la corrida que vale. El intento
  rechazado queda en `<evidencia>/boat-rechazos/`.

**Tú decides si la prueba cabe en Boat.** El comando no revisa el guion. La VM es
Linux y recibe sólo los archivos rastreados del commit: instala las dependencias en
el guion. Tiene `bun`, `pytest-dirigida.sh` y Docker con PostgreSQL. No la uses si la
prueba necesita `.env`, `excels/`, la historia de Git, macOS o un servicio del desk,
ni si se omite sola cuando le falta algo. En esos casos llama a `run.sh`.

### Qué verde cuenta

Cuando la prueba termina con 0 en Boat, `boat-rapidas` suma los resúmenes de pytest,
unittest, bun, Vitest y Playwright que haya en `remoto.log`. Sale con 77, sin relanzar en
otro host, si:

- ningún resumen es legible;
- algún resumen dice cero ejecutadas, aunque otro sí haya corrido;
- un corredor arrancó y no dejó su resumen completo;
- hay salida de `node --test` o de TAP, que no se leen, aunque otro resumen sea bueno;
- hay más omitidas que las declaradas. Las `todo` son omitidas. Una prueba omitida en un
  paso y ejecutada en otro también cuenta como omitida.

El mensaje dice qué leyó y qué opción falta:

| Opción | Tras `verificar.py` o `rojo.py` | Declara |
|---|---|---|
| `--omitidas-esperadas N` | `BOAT_RAPIDAS_OMITIDAS_ESPERADAS=N` | el máximo de omitidas; sin ella es 0 |
| `--sin-pruebas` | `BOAT_RAPIDAS_SIN_PRUEBAS=1` | el comando no corre pruebas, como lint o tipos; si aparece un resumen, valen las demás reglas |

Pon la variable sólo en esa invocación, sin exportarla. Si la corrida sale al desk o a la
Mini, las dos se ignoran con un aviso. Si el guion no nombra un corredor conocido y falta
`--sin-pruebas`, el comando avisa antes de pedir lugar.

El conteo, lo declarado y el motivo quedan en `conteo.json`, junto a `recibo.json`, que no
cambia: dice lo que pasó en la VM. Un rojo o una espera cortada salen como siempre, sin
conteo. `verificar.py` clasifica el 77 como `infra`, nunca como verde; el motivo está en su
`lanzador.log`.

Con `-t`, Vitest cuenta como omitidas las que el filtro deja fuera. Se informan sin
rechazar sólo si el registro trae un único resumen de Vitest y el guion lo lanza una sola
vez, con `-t` o `--testNamePattern` en esa misma orden; ahí un `skip` real pasa. Un `-t`
detrás de `--` no vale: `pnpm test -- -t caso` se lo entrega a Vitest sin filtrar. Con npm
tampoco, porque puede quedarse con el `-t`. En cualquier otro caso cuentan todas y se
declaran con `--omitidas-esperadas N`. Las que pytest y bun dejan fuera por filtro no son
omitidas.

Lo que no detecta:

- Quien llama directo a `run.sh`, también con `--entorno boat` o `--reanudar`, no pasa por
  esta comprobación.
- Un guion que esconde sus fallos, o que anuncia casos sin correr con texto propio.
- Un paso cuyo corredor no dejó ni su arranque ni su resumen, si otro sí dejó el suyo.

Puede rechazar de más un unittest con `SkipTest` en `setUpClass` o en `subTest`: suman como
omitidas sin estar entre las que cuenta `Ran`.

## Lanzar una prueba rápida de Jale

Desde un worktree de Jale, o con `--worktree RUTA`:

```sh
SEN_RUN_OWNER=sesion-1 boat-rapidas jale /tmp/focal.log contract <sha40> <filtro>
```

Admite `api-unit`, `web-unit`, `contract` y `e2e` con al menos un filtro. El SHA va
completo.

- **Encendido.** Pide lugar con prioridad `otra`, detrás de `tren` y `suite`, y espera
  hasta 240 s (`SEN_BOAT_ESPERAR` lo cambia). Si vence la espera sin lugar, la lanza una
  sola vez en el desk y guarda el rechazo en `<log>.boat-rechazo`.
- **Apagado**, sin filtro, sin el SHA completo, con otro modo, con un lanzador atrasado o
  con ajustes que Boat no lleva (`REMOTE_RUN_*`, `E2E_WORKERS`…): va directo a
  `desktop`. No usa `auto`, que decide el host por su cuenta sin leer este interruptor.
- **Nunca corre dos veces.** Sólo baja al desk si el recibo dice `capacidad-agotada`. Si
  la corrida quedó pendiente por otra causa, sale con 75 e imprime el comando `recover`
  que la recoge. Cada lanzamiento es una corrida nueva: rechaza `SEN_RUN_ID` y un log ya
  usado, también con el interruptor apagado. Antes de lanzar reserva el log con
  `<log>.boat-rapidas`, que se queda; si no puede crearlo, sale con 2 sin lanzar nada.
- **Sin revisión del verde.** «Qué verde cuenta» no se aplica a Jale.
- **Otros rechazos.** Si Boat falla antes de arrancar la prueba, el lanzador de Jale la
  manda él mismo al desk, en el carril normal.

## Instalar

`./instalar.sh --seco`, `./instalar.sh` y `./instalar.sh --retirar`. Guarda las
versiones anteriores como `.bak-<fecha>`. Instalar no enciende nada.

Pruebas: `python3 -I -m unittest discover -s fleet/boat-rapidas/tests -v`.
