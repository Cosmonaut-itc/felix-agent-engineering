# Ejecución remota: host, colas y esperas

Detalle operativo que el entrypoint global (`~/.claude/CLAUDE.md`,
`~/.codex/AGENTS.md`) deja fuera para no cargarlo en cada sesión. Léelo antes
de lanzar una corrida: gates, pruebas, builds, contenedores, bases de datos o
servidores. La regla de no borrar en la MacBook se queda en el entrypoint.

La MacBook de Felix sólo edita código y sirve Metro. Gates, pruebas, builds,
contenedores, bases de datos y servidores corren en la Mac Mini o en Felix
DESKTOP, como diga el `AGENTS.md` del repositorio. Si no lo dice, depende de
si el repositorio tiene grupo propio en el Pueue del desk. En ambos casos
corre en la Mini lo que exige macOS o nunca ha pasado en Linux.

- **Con grupo propio (Hasito, Jale y caja).** En Hasito y Jale, una suite
  completa o una corrida de 15 minutos o más va al desk por el lanzador con
  admisión del repositorio (`scripts/mini/run.sh --entorno desk` en Hasito,
  `run-remote.sh desktop` en Jale). Si la admisión sale con 75, va a la Mac
  Mini. Lo demás corre en la Mini.

  Para caja, lanza la suite según su `AGENTS.md` con
  `REMOTE_RUN_PROYECTO=caja REMOTE_RUN_HOST=desk remote-run start ... --script scripts/suite.sh`.
  Si el desk no responde, usa la Mini.
- **Pool de Boat (Jale).** La `contract` o la `e2e` completa de Jale es la
  excepción, salvo las que su `docs/agents/test-hosts.md` deja en otro host
  (la del tren y la base e2e de main de una e2e del desk). Va al pool con
  `run-remote.sh boat`, lanzado desde la MacBook. Si el pool no da lugar, el
  mismo lanzador la manda al desk. Un 75 de `boat` sin `RESULT` canónico se
  reintenta con la misma invocación, sin cambiar de host; con él, es una
  corrida roja.
- **Sin grupo propio (los demás).** Todo va al desk con
  `REMOTE_RUN_HOST=desk remote-run start`. La prueba dirigida de menos de
  10 min lleva `--carril rapido`; el resto se encola en el grupo `otros`.
  Mientras el desk no responda, va a la Mini.

Si un lanzador del repositorio falla en segundos con un código de política o de
admisión (64, o 75 sin haber esperado turno), la rama puede ser anterior al
último cambio de la infraestructura de pruebas. Actualízala con `origin/main`
antes de reintentar o de cambiar de host.

Hacia la Mini, `remote-run start` y `scripts/mini/run.sh` encolan la corrida
en Pueue (grupo `suites`) y `remote-run wait ID` espera su turno y devuelve su
código. El carril rápido (`--carril rapido` o `REMOTE_RUN_CARRIL=rapido`)
encola en el grupo `rapidas` del host y corta la corrida a los 10 min.
No reserves la Mini a mano ni esperes en un bucle. Mira la fila con
`ssh mini pueue status` y, en el desk, con
`ssh desk '~/.local/bin/pueue status'`. Si la corrida usa algo que no admite
dos usuarios a la vez, decláralo en `REMOTE_RUN_RECURSOS` (p. ej.
`postgres:5434`).

Una espera en segundo plano lleva el plazo máximo de tu herramienta. Si el
plazo la corta con la corrida todavía en fila, la corrida se cancela. Si ya
corría, la espera sale con 79 y la corrida sigue en el host: retómala con el
comando que imprime la espera al cortarse, que conserva el host
(`REMOTE_RUN_HOST=desk remote-run wait ID` en el desk, `remote-run wait ID` en
la Mini).

Una sesión que corre en Felix DESKTOP llega a la Mini con `ssh mini`, desde
Windows y desde WSL. Lanza `remote-run` desde un clon en WSL: el checkout de
Windows sale con CRLF y Git Bash no trae `rsync`. El desk guarda además una
copia local de `icg-test` en `127.0.0.1:14330`; los docs de cada repositorio
que usa `icg-test` dicen para qué sirve.
