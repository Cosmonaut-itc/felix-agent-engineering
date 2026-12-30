# Ejecución remota: host, colas y esperas

Detalle operativo que el entrypoint global (`~/.claude/CLAUDE.md`,
`~/.codex/AGENTS.md`) deja fuera para no cargarlo en cada sesión. Léelo antes
de lanzar una corrida: gates, pruebas, builds, contenedores, bases de datos o
servidores. La regla de no borrar en la MacBook se queda en el entrypoint.

La MacBook de Felix edita código, sirve Metro y comprueba tipos y lint. Gates
completos, pruebas, builds, contenedores, bases de datos y servidores corren en
Felix DESKTOP o en la Mac Mini, como diga el `AGENTS.md` del repositorio. Si no
lo dice, el destino es el desk. La Mini recibe lo que exige macOS o nunca ha
pasado en Linux, que se fija a mano, y el desborde que decide `auto`.

En la MacBook, tipos y lint van con `pao-ligero COMANDO`, por ejemplo
`pao-ligero pnpm run typecheck`. Corre uno a la vez, por orden de llegada, y
devuelve el código del comando. El 75 dice que no hubo turno en
`PAO_LIGERO_ESPERA` segundos (600) y que el comando no corrió. En Claude Code,
`laptop-guard` detiene `tsc`, `eslint`, `oxlint` y los scripts `lint` y
`typecheck` que no lo lleven delante, también si los corre un guion de shell.
En ese caso, pon `pao-ligero` delante del guion. Dentro de otro `pao-ligero`, el
comando usa el turno que ya tiene. Como toda corrida, sólo acredita un head con
el árbol limpio.

`auto`, en `remote-run` y en los lanzadores de Hasito, manda la corrida al
desk y desborda a la Mini sólo con el desk atorado (no responde, su grupo está
en pausa o su fila es vieja) y la Mini libre. Imprime el host que eligió y el
motivo. Si el desk no responde y la Mini no admite, sale sin lanzar con «no
hay host que tome la corrida» y el motivo de cada host; el lanzador de Hasito
añade cómo fijar un host. Sin host declarado, `remote-run start` y la prueba
dirigida de Hasito van a la Mini: en ellas declara siempre `auto` o un host.
Los umbrales están en la sección «`REMOTE_RUN_HOST=auto`» de
`scripts/mini/README.md` de Hasito, de donde se instala `remote-run`.

El comando depende de si el repositorio tiene grupo propio en el Pueue del
desk:

- **Con grupo propio (Hasito, Jale y caja).** Usa el lanzador del
  repositorio, que conoce su grupo.

  En Hasito, la prueba dirigida, corta o larga, va con `--entorno auto` en
  `scripts/mini/verificar.py`, `rojo.py` o `run.sh`, y `--entorno mini` fija
  la Mini. La suite completa va con `scripts/mini/run.sh --suite <SHA>`, que
  reparte sola entre hosts.

  Para desahogar los hosts, `boat-rapidas encender hasito` deja que las
  dirigidas vayan a Boat y `boat-rapidas apagar hasito` lo quita, para todas
  las sesiones de ese usuario en ese equipo; `boat-rapidas estado` dice cómo
  está. Lanza con `boat-rapidas` en lugar de `run.sh`, o añade
  `--lanzador ~/.local/bin/boat-rapidas` a `verificar.py` y `rojo.py`, siempre
  con `--entorno auto` y una etiqueta `dirigida-`, `repro-` o `diag-`. Si Boat
  rechaza la corrida sin arrancarla, sigue sola en el desk o la Mini. Si
  devuelve 75 con una orden para reanudar, usa esa orden: relanzar puede correr
  la prueba dos veces.

  Boat sólo recibe los archivos del commit. Usa `run.sh` si la prueba necesita
  `.env`, `excels/`, la historia de Git, macOS o un servicio del desk, y también
  si se omite sola cuando le falta algo: en Boat saldría verde sin haber
  corrido. Detalles en `fleet/boat-rapidas/README.md` de PAO.

  En Jale, el host y el comando de cada modo los fija «Run a suite» de su
  `docs/agents/test-hosts.md`. Su `run-remote.sh auto` tiene selector propio.

  Para caja, lanza la suite según su `AGENTS.md` con
  `REMOTE_RUN_PROYECTO=caja REMOTE_RUN_HOST=desk remote-run start ... --script scripts/suite.sh`.
  Si el desk no responde, usa la Mini.
- **Pool de Boat (Jale).** La `contract` o la `e2e` completa de Jale es la
  excepción, salvo las que su `docs/agents/test-hosts.md` deja en otro host
  (la del tren y la base e2e de main de una e2e del desk). Va al pool con
  `run-remote.sh boat`, lanzado en una sesión abierta en la Mini, donde está
  el pool, y no por SSH. Lanzado desde la MacBook no llega a Boat: la corrida
  va al desk y el log trae `HOST=desktop fallback=pool-no-instalado`. Un
  fragmento de `e2e` no baja al desk y queda pendiente con 75.

  En la Mini, si el pool no tiene una VM apta, el lanzador manda la corrida al
  desk. Si las VMs están ocupadas, espera lugar y, si no lo consigue, sale con
  75 sin ir al desk. Un 75 de `boat` sin `RESULT` canónico se reintenta con la
  misma invocación, sin cambiar de host; con él, es una corrida roja.
- **Sin grupo propio (los demás).** Todo va con
  `REMOTE_RUN_HOST=auto remote-run start`, y `REMOTE_RUN_HOST=mini` fija la
  Mini. La prueba dirigida de menos de 10 min lleva `--carril rapido`; el
  resto se encola en el grupo `otros` del desk o, si desborda, en `suites` de
  la Mini.

Si un lanzador del repositorio falla en segundos con un código de política o de
admisión (64, o 75 sin haber esperado turno) y su mensaje no es un rechazo de
`auto`, la rama puede ser anterior al último cambio de la infraestructura de
pruebas. Actualízala con `origin/main` antes de reintentar o de cambiar de
host.

Hacia la Mini, `remote-run start` y `scripts/mini/run.sh` encolan la corrida
en Pueue (grupo `suites`) y `remote-run wait ID` espera su turno y devuelve su
código. El carril rápido (`--carril rapido` o `REMOTE_RUN_CARRIL=rapido`)
encola en el grupo `rapidas` del host y corta la corrida a los 10 min.
No reserves la Mini a mano ni esperes en un bucle. Mira la fila con
`ssh mini pueue status` y, en el desk, con
`ssh desk '~/.local/bin/pueue status'`. Si la corrida usa algo que no admite
dos usuarios a la vez, decláralo en `REMOTE_RUN_RECURSOS` (p. ej.
`postgres:5434`).

Una espera en segundo plano lleva el plazo máximo de tu herramienta. Lo que
pasa si el plazo la corta depende del lanzador:

- **`remote-run wait`, y `run.sh`, `verificar.py` y `rojo.py` de Hasito en el
  desk o la Mini.** Con TERM o HUP, la espera sale con 79 y la corrida conserva
  su lugar, esté en fila o corriendo. No la relances: retómala con el comando
  que imprime la espera al cortarse. Si murió sin ese aviso, mira
  `remote-run status ID` en el mismo host antes de relanzar: un corte antes de
  que empiece la espera sí cancela la corrida. Si ya no te sirve, quítala con
  `REMOTE_RUN_HOST=desk remote-run stop ID`, o con `REMOTE_RUN_HOST=mini` si
  está en la Mini, porque soltar la espera no la retira. Ctrl-C pide
  cancelarla. Los guiones de un repositorio que traen su propia copia de
  `remote-run` siguen la versión de tu rama: con una anterior, cortar la espera
  de una corrida en fila todavía la cancela.
- **`run.sh --suite` de Hasito.** Las partes siguen en los hosts, también tras
  Ctrl-C. Repite la misma orden para retomarla y usa
  `run.sh --cancelar-suite <SHA>` para detenerla.
- **Una dirigida de Hasito en Boat.** TERM o HUP antes de que la corrida se
  despache la cancela. Después, la corrida sigue: retómala con la orden que
  imprime el lanzador.
- **`run-remote.sh` de Jale.** TERM puede cancelar la corrida. Sigue las reglas
  de su `docs/agents/test-hosts.md`.

Una sesión que corre en Felix DESKTOP llega a la Mini con `ssh mini`, desde
Windows y desde WSL. Lanza `remote-run` desde un clon en WSL: el checkout de
Windows sale con CRLF y Git Bash no trae `rsync`. El desk guarda además una
copia local de `icg-test` en `127.0.0.1:14330`; los docs de cada repositorio
que usa `icg-test` dicen para qué sirve.
