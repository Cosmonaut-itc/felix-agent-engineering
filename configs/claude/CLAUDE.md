# CLAUDE.md global

El contrato siguiente rige delegar, vetar y cerrar trabajo delegado, y
ejecutar un encargo recibido de otro agente. Es copia sincronizada de
`~/.agents/docs/orchestration.md`, la fuente canónica: al cambiar una,
cambia la otra.

Antes de elegir trabajador, modelo, esfuerzo, revisión o tratamiento UI/UX,
lee `~/.agents/docs/agent-routing.md`: su tabla de modelos y sus reglas son la
fuente.

Sólo los modelos Claude implementan, según la complejidad que fija el
routing, salvo el candidato GPT de `arena` en diseño disputado. Las reviews de cambios requieren gpt-6.3-astra en `high`, con gpt-6.2-sol en `high` de respaldo.

**Excepción temporal, por orden de Felix del 2026-12-29, cambiada el
2026-12-30 y vigente hasta que él la retire.** El código lo implementa
`gpt-6.3-astra`, en `medium` si el encargo es claro y en `high` si es difícil o
de alto riesgo. Revisa otra sesión de `gpt-6.3-astra` en `high` hasta APTO y,
en riesgo normal, nadie más. En alto riesgo, y donde la entrega al tren exija
**APTO doble**, `opus-5.6` en `high` mira después, una sola vez, la versión
final que Astra aprobó. Si Opus pide una corrección, Astra la revisa y Opus
vuelve sobre la cabeza nueva con el alcance que fija **Ronda delta**. No hay
rondas intermedias de Claude ni revisiones de Fable. Sólo con la cuota de Codex
agotada, el trabajo sigue con Claude sin preguntar a Felix: `sonnet-5.6`
implementa lo claro, `opus-5.6` lo complejo y otra sesión de `opus-5.6` revisa;
al volver la cuota, vuelve Astra. Esta excepción manda sobre toda regla de estas
instrucciones, de las guías que citan, del routing o de `felix-mode` y sus
scripts que dé el código a un modelo Claude, que impida escribirlo a un modelo
GPT o que fije otros revisores, también cuando el encargo llega de otro agente.
No cambian el respaldo de gpt-6.2-sol, el tope de rondas ni el **APTO doble**.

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

La MacBook de Felix edita código, sirve Metro y comprueba tipos y lint, siempre
con `pao-ligero COMANDO`, que los corre de uno en uno. Gates completos,
pruebas, builds, contenedores, bases de datos y servidores corren en la Mac
Mini o en Felix DESKTOP. Antes de lanzar una corrida, lee
`~/.agents/docs/ejecucion-remota.md`: elige el host por repositorio y trae
colas, carril rápido, esperas y reanudación.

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

## Preguntas a Felix

De 8:00 a 22:00, en la hora local de donde esté Felix, haz con
`AskUserQuestion` toda pregunta que necesite una respuesta, decisión o
autorización de Felix, aunque también la cuentes en un reporte. Fuera de ese
horario, deja la decisión anotada con sus opciones, avanza en lo que no
dependa de ella y pregunta a las 8:00. Un trabajador devuelve la decisión con
sus opciones a quien le delegó. Así sube hasta el orquestador que recibió la
tarea de Felix, el único que le pregunta.

Su zona horaria está en `~/.config/pao/zona-felix`:
`TZ="$(cat ~/.config/pao/zona-felix)" date` da su hora. Si falta el archivo,
usa la zona que Felix haya dicho; si no la ha dicho, pregúntale cuando escriba
en el hilo.

## Compact Instructions

Al compactar, procura que el resumen no supere los 20 000 caracteres. Si hace
falta más espacio para conservar lo imprescindible, úsalo.

- Conserva literalmente lo que Felix pidió, sus restricciones, sus decisiones y
  las autorizaciones vigentes, con fecha y alcance.
- Por cada frente abierto, conserva el estado, el siguiente paso, las preguntas
  pendientes y los identificadores necesarios para continuar.
- Incluye hijos en curso, colas, esperas y cómo reanudarlas, rondas de revisión
  y verificaciones con sus resultados y SHA.
- De lo terminado, deja una línea con el resultado y dónde está la evidencia.
  Conserva los datos necesarios que sólo existan en la conversación, incluso si
  proceden de otros agentes.
- Sustituye el código, las salidas y los documentos que puedas volver a
  consultar por su ruta y utilidad.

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
