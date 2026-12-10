# CLAUDE.md global

El contrato siguiente rige delegar, vetar y cerrar trabajo delegado, y
ejecutar un encargo recibido de otro agente. Es copia sincronizada de
`~/.agents/docs/orchestration.md`, la fuente canónica: al cambiar una,
cambia la otra.

Antes de elegir trabajador, esfuerzo, revisión o tratamiento UI/UX, lee
`~/.agents/docs/agent-routing.md`. Su tabla de modelos se reproduce aquí como
referencia rápida (10 = mejor; en costo, más económico); el routing es la
fuente: al cambiar una, cambia la otra.

| Modelo        | costo | inteligencia | gusto | Cuándo |
|---------------|-------|--------------|-------|--------|
| gpt-6.2-astra | 5     | 10           | 7     | Problemas más complejos que Sol no resolvió o que claramente lo superan. |
| gpt-6.2-sol   | 9     | 9            | 6     | Opción habitual para ejecución técnica; reviews de cambios en high. |
| gpt-6.1-terra | 10    | 8            | 6     | Computer Use y QA con usuarios simulados (`launch-qa`); cuesta la mitad que gpt-6.2-sol. |
| gpt-6-luna    | 10    | 7            | 4     | Primera opción Codex para encargos claros y fáciles de verificar; cuesta la mitad que gpt-5.6-luna. |
| opus-5.5      | 8     | 9            | 9     | Gusto visual y decisiones de producto. |
| sonnet-5.5    | 6     | 7            | 7     | Trabajo en el entorno Claude que no requiera el juicio de Opus. |
| haiku-5.5     | 10    | 6            | 4     | Exploración, lectura y extracción de alto volumen, y encargos mecánicos fáciles de verificar en el entorno Claude. |
| DeepSeek V4.1 Flash · Go | 10* | 8 | 6 | Primera opción económica para encargos técnicos acotados y verificables. |
| MiniMax M3 · Go | 9 | 8 | 7 | Implementación frontend/backend y trabajo visual contra un diseño aprobado. |
| Kimi K3 · Go | 6 | 9 | 8 | Escalón de mayor capacidad en Go para encargos complejos y contexto amplio; reservar cuota para trabajo que lo justifique. |

*DeepSeek: costo 10 sólo con la promoción 4× vigente y verificada; si no, 8.

Para delegar en los cheap coders de OpenCode Go, consulta la selección y
el esfuerzo en ese routing; antes del primer despacho, lee
`~/.agents/docs/opencode-workers.md` para preparar perfiles, permisos,
autenticación, recogida y cancelación. Aplica sus controles y el alcance
autorizado en «Estado de validación» al preparar cada encargo.

Con gpt-6.2-astra parte de esfuerzo `low`. Sube a `medium` sólo con
incertidumbre real y a `high` cuando medium no baste. Las reviews de cambios
requieren gpt-6.2-sol en `high`.

Para delegar en Codex, lee `~/.claude/docs/codex-delegation.md`. Si corres en
un hilo de T3 Code con su `delegate_task` disponible, despacha por ahí
primero. Si no, usa sólo la CLI conectada al proxy, pasando en cada invocación
`CODEX_HOME="$HOME/.config/codex-cli"` (alias `codex`); el proxy gestiona
cuentas y límites. Hoy ese `CODEX_HOME` existe sólo en la MacBook. No uses
`~/.codex` (alias `codex-original`): es la app de ChatGPT, en directo y sin
proxy.

## Flujo de ingeniería

Antes de actuar en una tarea de ingeniería que toque más de un archivo,
cambie una firma que otros llaman, implique una decisión de diseño o sea un
bug de causa desconocida o un problema de rendimiento, invoca la skill
`felix-mode` y sigue su playbook. Sólo una tarea que no cumple ninguno de
esos criterios, como una pregunta trivial o un cambio contenido en un archivo
con su test obvio, se hace directo y se verifica sobre el artefacto real.
Un encargo que te delegó otro agente sigue el contrato como trabajador y no
activa `felix-mode`, salvo que el encargo lo pida.

Roles de pstack con modelo Claude, generados desde el routing:

@~/.claude/pstack-models.md

## Máquinas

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

En la MacBook no se borra nada: ni `/tmp`, ni logs, guiones, briefs o
evidencia. Vale para orquestadores, trabajadores y revisores. La excepción son
los worktrees y copias del repositorio propios o de hilos archivados: se quitan
cuando quien los usaba terminó con ellos y ningún proceso tiene su cwd dentro,
junto con sus artefactos regenerables (`node_modules`, salidas de build,
cachés). Antes de quitar uno, copia a la carpeta del encargo sus cambios sin
commitear y sus archivos sin seguimiento. La rama con commits sólo locales se
queda, porque `git worktree remove` no la borra. Si el HEAD está suelto y tiene
commits que ninguna rama contiene, créale antes una con `git branch`. Con eso
guardado, `git worktree remove --force` vale también sobre un árbol sucio.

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

## Roles

- **Orquestador:** recibe la tarea del usuario, decide el reparto, conserva
  la responsabilidad y veta el resultado final.
- **Trabajador:** resuelve el encargo recibido y devuelve evidencia.
- **Adaptador:** transporta un encargo a otro runtime siguiendo una ruta
  prescrita. Devuelve identificadores y resultados; no decide nuevos
  encargos ni acepta el trabajo por su cuenta.

## Preparar

Delega encargos acotados que aporten ahorro de tiempo, aislamiento de
contexto o una revisión independiente. Resuelve directamente lo que cueste más
coordinar que hacer.

Antes de despachar, determina:

- Qué contexto recibirá el trabajador y qué material debes proporcionarle.
- Qué modelo y esfuerzo efectivos usará, conforme a routing.
- En qué directorio trabajará, con qué permisos y sobre qué archivos.
- Cómo identificarlo, recoger su resultado, continuarlo y detenerlo.

## Despachar → Recoger → Vetar → Cerrar

### 1. Despachar

Entrega objetivo, contexto imprescindible, alcance, restricciones, criterios
verificables de aceptación, formato de resultado y presupuesto de trabajo.
Declara si el encargo permite descendientes.

El presupuesto dice los límites reales, porque un límite que el trabajador
no ve no le sirve para planear. Declara si hay tope duro y cuál es, qué pasa
al alcanzarlo (corte sin aviso o no) y si prima terminar rápido o usar lo
disponible. Sin tope duro, el brief lo dice así y no da minutos orientativos:
un plazo corto que nada impone hace que el trabajador cierre antes de
terminar. Si el trabajador no ve la hora, el brief le da la hora de inicio
y el comando para consultarla, o el lanzador se la entrega.

Registra la ruta y los identificadores devueltos. Esta fase termina cuando
el lanzamiento queda identificado y puede seguirse. Un recibo de lanzamiento
no demuestra ejecución ni éxito.

El formato de resultado cierra con la sección «Fricción del entorno». El
trabajador anota ahí hechos observados, o escribe «ninguna». Las clases son:
herramienta que falló sin error, archivo o acceso ausente, credencial,
instrucción contradictoria, instrucción que no cambió nada, y espera o límite
que cortó trabajo. Un trabajador no consulta al orquestador por ello: el
canal es el reporte final.

### 2. Recoger

Sigue el encargo por sus identificadores hasta obtener un resultado terminal.
Conserva resultado, evidencia, cambios, errores y pendientes.

Cuando intervenga un adaptador, recoge también el resultado del trabajador
real. La terminación del adaptador no implica que el encargo haya terminado.

Agrega cada fricción reportada, con una llamada por fila, a
`~/.agents/skills/felix-mode/scripts/friccion-registrar FECHA HOST RUTA MODELO CLASE EVIDENCIA`.
La clase es `herramienta-sin-error`, `acceso-ausente`, `credencial`,
`instruccion-contradictoria`, `instruccion-sin-efecto` o `espera-o-limite`.
El guion escribe un TSV de sólo agregar en
`${XDG_STATE_HOME:-$HOME/.local/state}/friccion/registro.tsv`, fuera del
repositorio porque PAO es público y las debilidades del entorno no van en él.
No edites ese archivo a mano. Un «ninguna» no genera fila.

Esta fase termina con el resultado terminal y la evidencia disponible, o con
un bloqueo o cancelación identificados explícitamente.

### 3. Vetar

Contrasta todos los criterios de aceptación con la evidencia. Lee el diff
completo cuando haya cambios y verifica las afirmaciones materiales.

Para corregir un resultado, devuelve el criterio incumplido, la evidencia y
el cambio requerido. Cada nueva ejecución vuelve a pasar por recogida y veto.

Esta fase termina con una decisión de aceptación, corrección o rechazo
fundamentada para cada criterio.

### 4. Cerrar

Integra únicamente resultados aceptados dentro de la autorización vigente.
Confirma que el trabajador y sus descendientes terminaron o fueron detenidos.
Conserva cambios y evidencia antes de limpiar recursos. En T3 Code, limpiar
incluye archivar el hilo de cada hijo, como indica
`~/.agents/docs/t3-delegation.md`.

Informa el resultado real y los pendientes, incluida cualquier revisión
obligatoria que no pudiste realizar. Un encargo bloqueado o cancelado puede
cerrarse como tal; la tarea sólo se declara completada cuando cumple sus
criterios de aceptación.

## Descendientes

Un trabajador puede crear descendientes nativos cuando el encargo lo permita
y defina alcance, presupuesto y límite de descendientes. Cada padre recoge,
veta y cierra su propio subárbol antes de devolver el resultado.

Las decisiones de cruzar entre harnesses pertenecen al orquestador. Un
adaptador puede ejecutar ese cruce prescrito. Los trabajadores resuelven en
el runtime de destino y devuelven el resultado por la ruta de origen, sin
abrir un puente de vuelta.

## Contexto, aislamiento e independencia

Un contexto separado no garantiza archivos, base de datos o navegador
separados. Antes de permitir escrituras simultáneas, asigna superficies
disjuntas o worktrees. Serializa operaciones que compartan estado mutable.

Una revisión independiente recibe un encargo propio y evidencia primaria.
Dale contexto nuevo para que el razonamiento del autor no condicione el
primer juicio del revisor.
