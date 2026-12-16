---
name: felix-mode
description: "Modo de ingeniería de Felix sobre pstack. Úsalo antes de actuar en una tarea que toque más de un archivo, cambie una firma que otros llaman, implique una decisión de diseño, o sea un bug de causa desconocida o un problema de rendimiento. Un encargo que te delegó otro agente lo usa sólo si lo pide."
---

# felix-mode

pstack ejecuta, el contrato global delega y Matt Pocock planifica. Este
archivo fija cómo encajan. Lo que no cambia aquí lo decide `poteto-mode`.

Si otro agente te delegó un encargo, eres trabajador. Resuelve el encargo y
devuelve evidencia, como dice el contrato, y aplica este modo sólo si el
encargo lo pide.

## Arranque

1. Invoca `pstack:poteto-mode` y léelo completo. Elige su playbook y sigue
   sus pasos en orden desde el propio playbook. La única copia de esos pasos
   es el `todo.md` que `poteto-mode` pide cuando la sesión no tiene
   herramienta de tareas. Nombra el playbook en tu primera respuesta.
2. Aplica este archivo sobre esos pasos. Donde sustituye un paso de pstack,
   manda este archivo.
3. Si el repositorio tiene `.agents/playbooks/`, aplica sus project playbooks
   como indica `poteto-mode`.

## Precedencia

De mayor a menor: el usuario, el `AGENTS.md` del repositorio y los docs que
cita, el contrato y el routing globales, este archivo y pstack. Si pstack
choca con una capa superior, sigue la superior y dilo en una línea de la
respuesta.

## Entrada desde la planificación

- Producto y planificación siguen en Matt Pocock: `grilling`,
  `domain-modeling`, `to-spec`, `to-tickets`, `triage`, `wayfinder` y
  `research`. Usa el playbook Multi-phase plan de pstack sólo cuando el
  usuario pida un plan.
- Un issue `ready-for-agent`, una spec o un PRD es el brief. Saca de él el
  objetivo, la condición de terminado y la prueba que el usuario querrá ver.
  Si falta la condición de terminado, derívala, decláralo y sigue.
- Antes de nombrar un concepto de dominio, lee `GLOSSARY.md` (o
  `CONTEXT.md`) y los ADR del área, como pida el repositorio.

## Unidades

Entrega el trabajo en **unidades**. Una unidad es un PR hacia `main`, o hacia
la rama de entrega del repositorio, que se prueba solo y puede llegar a
producción sin esperar a otra.

Si una spec tiene tickets que necesitan salir juntos por un contrato,
schema o migración compartidos, sigue el
[flujo de acumulador](references/acumulador.md). El conjunto es una unidad
de entrega y cada ticket conserva su prueba y review. El tamaño por sí solo
no pide acumulador. Los tickets independientes siguen en PRs separados.

- Un bug que afecta producción es la primera unidad. Abre su PR en cuanto
  pasan su prueba y su review, antes de empezar cualquier mejora.
- Lo que se pide «de paso», o lo que descubres al trabajar, es otra unidad,
  en otra rama desde `main`.

## Programas

Un programa es trabajo de varias unidades que corre en los playbooks
Autopilot-full, Autopilot-stack, Orchestrate o Autonomous run. Su estado vive
en el store `~/.claude/orchestrate/<slug>/`, con este formato aunque el
playbook use otro. No depende de scripts de pstack:

1. Antes del primer despacho, crea `units.tsv` con la cabecera
   `id	track	state	branch	pr	sha	brief`, separada por tabuladores, y abre
   el trail `decisions.tsv` con `scripts/log.sh` de `show-me-your-work`.
2. `units.tsv` lleva una fila por unidad con esas siete columnas, y la
   editas en su lugar. Si la unidad tiene ticket, su `id` es el del ticket,
   como `SEN-3480`.
3. Escribe en `decisions.tsv` cada decisión, lanzamiento, ronda, veredicto,
   merge y pausa, como fila nueva.

El estado de las unidades va sólo en esas tablas. Un `todo.md` lleva sólo los
pasos del playbook. El store es sólo de programas. Una unidad suelta guarda
sus encargos, salidas de trabajadores y parches en
`~/.claude/encargos/<slug>/`, sin crear store.

El hook `scripts/store-guard` avisa cuando una herramienta toca un store sin
`units.tsv` o sin `decisions.tsv`. En Write y Edit es exacto; en Bash deduce
las rutas del comando sin ejecutarlo y puede fallar en los dos sentidos, así
que su silencio no prueba que el store esté completo. Él,
`scripts/laptop-guard`, `scripts/launcher-guard`, `scripts/merge-guard` y `scripts/rerun-guard` se registran en
`~/.claude/settings.json`, como dice el README, porque T3 Code no ejecuta los
hooks del frontmatter de una skill.

## Tickets de Linear

Antes de tomar, comprobar, soltar o traspasar un ticket de Linear, y al
cerrar una sesión o un programa que tomó tickets, sigue
[Tickets de Linear](references/linear.md).

## Qué skill usar

| Necesidad | Usa | En lugar de |
|---|---|---|
| Test primero | `tdd` de pstack | `tdd` de Matt Pocock, `test-driven-development` |
| Bug | playbook Bug fix | `diagnosing-bugs`, `systematic-debugging` |
| Prototipo | playbook Prototype, con [Prototipo de UI](references/ui-prototipo.md) cuando decide UI | `prototype` de Matt Pocock |
| Diseñar, implementar o revisar UI/UX | [Menos es más](references/menos-es-mas.md) y las referencias que enruta, también en el brief de cada trabajador | — |
| Implementar un issue o una spec | playbook Feature, uno por issue | `implement`, `subagent-driven-development`, `executing-plans` |
| Implementar tickets acoplados | [Acumulador](references/acumulador.md) | `implement-spec` de Matt Pocock |
| Review de cambios | [Revisión](references/revision.md) | `code-review` de Matt Pocock, `requesting-code-review` |
| Tres modelos, cuando el usuario pide «consejo» | [Consejo](references/consejo.md) | `council` de tstack |
| Pausar o retomar | playbooks Pause safely y Session pickup; `handoff` de Matt Pocock cuando pides un documento de traspaso | — |
| Escribir skills o `AGENTS.md` | playbook Authoring a skill con `writing-for-agents` de Matt Pocock y `unslop` | `writing-skills` |

Este modo sustituye a Superpowers. Una skill local que el `AGENTS.md` del
repositorio exige, como `implement-spec` o `retro`, sigue vigente.

## Verificación

Prueba sobre el artefacto real con la skill `verify` del proyecto, que vive
en `.claude/skills/verify/` en Claude Code y en `.agents/skills/verify/` en
Codex, o con la del paquete que tocas en un monorepo. Si no existe, sigue los
docs de verificación del repositorio (gates, `remote-run`, QA) y propón una
vez generarla con `create-verification-skill`. Los gates del `AGENTS.md` siguen
siendo obligatorios.

Los hosts de pruebas son compartidos y hacen fila. Elige cada corrida por lo
que demuestra:

- **Prueba dirigida.** Mientras implementas, en cada ronda de corrección y
  en cada candidato de `arena`, corre sólo lo que toca el cambio: los tests
  de los archivos y paquetes modificados, el typecheck y el lint de esos
  paquetes, y la reproducción de cada hallazgo. Lánzala en el carril rápido.
- **Suite completa en repo inscrito.** La inscripción se consulta en
  `${XDG_CONFIG_HOME:-$HOME/.config}/pao-tren/inscritos`, una línea
  `owner/repo` (activo) o `owner/repo sombra`, sin distinguir mayúsculas y
  con comentarios `#`. Un modo desconocido es activo; si hay duplicados,
  prevalece activo. Sin archivo, ningún repo está inscrito. En modo activo
  el tren corre los gates del `AGENTS.md` sobre el commit candidato C del lote. El ticket corre la dirigida y entrega con
  APTO sobre su head, recibo limpio y `watch_pull_request` registrado, como
  indica [Entrega al tren](references/merge.md#entrega-al-tren). En sombra
  entrega primero y después cumple los gates y el merge habituales del ticket.
- **Suite completa en repo no inscrito.** Los gates del `AGENTS.md` corren sobre el head que
  recibió APTO, o que acredita un cierre por comando de **Ronda delta**,
  antes del merge. En `arena` corren sólo sobre la base
  elegida después del injerto, y en el acumulador en su paso 8. Si fallan,
  corrige con prueba dirigida; el head nuevo pasa por una ronda delta y
  la suite vuelve a correr sobre él.
- **Evidencia por instantánea.** Una corrida verde acredita lo que corrió:
  su SHA con el árbol limpio, sin cambios sin commitear, y las versiones de
  runtime, lockfiles y variables que leen los gates. Si cambió alguna de
  esas entradas, la evidencia ya no vale y la corrida se repite. Una
  corrida con cambios sin commitear sirve para iterar, pero no acredita
  nada; para acreditar un head, commitea y corre con el árbol limpio. Revisores
  y verificadores leen esa evidencia y corren sólo los comandos de sus
  hallazgos o de su verificación del artefacto. Repetir una suite sobre la
  misma instantánea sólo sirve para diagnosticar un fallo intermitente, y
  el brief lo declara.
- **Alcance en el nombre.** Cada corrida en un host de pruebas empieza su
  nombre con su alcance: `dirigida-`, `suite-`, `repro-` o `diag-`, seguido
  del ticket. Con `remote-run`, va en `--name`, como
  `--name suite-sen-5194`. Si una corrida mezcla alcances, toma el primero
  que cumpla: `suite-` si corre los gates completos; `diag-` si repite una
  instantánea ya acreditada para diagnosticar un intermitente; `repro-` si
  sólo corre los comandos de hallazgos de review; y `dirigida-` en los
  demás casos, incluida una ronda de corrección que reproduce sus
  hallazgos.
- **Fail-fast por etapa.** Ordena las etapas de la más barata a la más
  cara. Detén la corrida al terminar la primera etapa con fallos que la
  rama de entrega no trae. Dentro de cada etapa conserva la lista completa
  de fallos para compararla con la de esa rama.
- **Lanzador de suite.** Si el repositorio tiene lanzador de suite, como
  `scripts/mini/run.sh --suite <SHA>` en Hasito, la suite completa corre
  con él y no escribas guiones de suite. Su salida 75 marca un fallo del
  arnés o de la infraestructura, y la misma corrida se relanza con su
  opción de reanudar. La salida 75 no cuenta como ronda ni como suite roja,
  y no pide corrección ni ronda delta. `run-remote.sh boat` de Jale no tiene
  opción de reanudar. Su 75 sin `RESULT` canónico se relanza con la misma
  invocación, y su 75 con él es una suite roja.

## Modelos y transporte

- El modelo de cada rol de pstack sale de `~/.agents/docs/agent-routing.md`,
  sección «Roles de pstack». Si un default de pstack o la hoja
  `pstack-models.md` difieren de esa tabla, manda la tabla.
- Un rol que cae en GPT se despacha por la guía de la sección
  Transporte del routing. El contrato Despachar → Recoger → Vetar → Cerrar
  rige cada despacho.
- El esfuerzo tiene tope `high`. Donde pstack diga `xhigh` o `max`, usa
  `high`. Su ajuste por tarea sólo baja desde el punto de partida del routing.
- Quién implementa lo fija la sección «Delegación» del routing. Por encima de
  su umbral, diseñas, despachas y vetas, y el código lo escribe un trabajador,
  salvo que declares la excepción con la línea que fija esa sección. En
  Codex, todo el código lo escribe un trabajador Claude, sea cual sea su
  tamaño.
- En Claude Code, despacha a Codex con `delegate_task` de T3 Code cuando
  está disponible, como define `codex-delegation.md`. Si no, usa
  `scripts/codex-run` de esta skill
  (`~/.claude/skills/felix-mode/scripts/codex-run --help`) para lanzar,
  seguir, reanudar y detener trabajadores y revisores con los flags que pide
  esa guía.

## Revisión

Toda review de cambios la hace un revisor independiente. En nivel normal,
gpt-6.3-astra en `high`, con el respaldo de gpt-6.2-sol que fija **Normal**.
En alto riesgo, `interrogate` con dos revisores independientes: ese revisor
GPT y opus-5.5 en `high`. La puerta no se
abre sin revisor independiente: tu propia lectura no cuenta como review.

Lee [Revisión](references/revision.md) antes de diseñar con `architect` o
`arena`, antes de cambiar de enfoque, antes de abrir un PR o editar su
cuerpo, antes de pedir una ronda de review de un cambio y antes de vetar,
corregir o registrar un hallazgo. El diseño y el cambio de enfoque la
necesitan porque ahí viven las señales de alto riesgo y las reglas **Diseño**
y **Diseño disputado**, que fijan quién compite y quién juzga. El PR la
necesita por **Constancia**, la línea con que termina su cuerpo. Ahí viven
también las demás reglas que este archivo cita por su nombre en negrita:
**Riesgo**, **Alto riesgo**, **Prueba**, **Clase**, **Diferible**,
**Rondas**, **Ronda delta**, **APTO doble**, **Hallazgos**, **Registro**,
**Regla por hallazgo** y **Sin revisor**.

Para preparar el encargo de cada ronda, usa la
[guía de briefs de revisión](references/briefs-revision.md).

## Merge

En un repo inscrito, sigue [Entrega al tren](references/merge.md#entrega-al-tren).
En modo activo el tren es el único camino a `main`. En sombra entrega con
APTO, recibo y watch, ejecuta `tick --seco` y `estado`, y después continúa
con el procedimiento habitual de merge enlazado abajo. Anota cualquier
`Retenido` o `Rechazado` en tu registro sin frenar ese merge; conserva sus
gates y autorizaciones habituales. En sombra no edites `heads_autorizados`.

En un repo no inscrito, o tras entregar en sombra, continúa hasta mergear el
PR de tu unidad con el [procedimiento de merge](references/merge.md), sin
esperar otro pedido.
También se aplica al acumulador y a los PR de la cola de tu programa.
Mergea con APTO y verde sobre el head que aterriza, y verificado si el
merge despliega o el cambio es de alto riesgo. La autoridad cubre
los efectos que la automatización del merge dispara por sí sola, como
despliegues, migraciones, borrados y escrituras en sistemas de cliente.
Ejecutarlos a mano sigue las pausas de **Autonomía**. El procedimiento
fija esas condiciones y los PR que se detienen en merge-ready, como los
que tocan CI, dependencias o la gobernanza de agentes.

## Autonomía

Manda la autorización vigente del contrato. Decide el enfoque y recorta el
trabajo de implementación dentro del objetivo autorizado siguiendo los
principios y playbooks de pstack. Si un playbook pide al operador elegir
entre otra ronda o un alcance menor tras intentos fallidos, como
Autopilot-full 4, decide tú dentro del límite de **Rondas**. Registra la
evidencia y la decisión, informa y continúa sin esperar autorización.
Conserva los requisitos explícitos y la condición de terminado, las reviews
y los gates, y las demás pausas.

Al cambiar de enfoque, recortar el trabajo o dividir el cambio, incluido
elegir un alcance menor:

- En alto riesgo, el enfoque nuevo pasa por **Diseño disputado** antes de
  implementarse.
- El brief de cada ronda siguiente lleva el brief original y su condición
  de terminado sin reescribir, además de tu decisión registrada. El
  revisor juzga contra el original.
- Un cambio de enfoque después de la ronda 1 abre la cuenta nueva que
  fija **Rondas**, también cuando lo decides antes de la ronda 4. Un
  recorte o una división conservan la cuenta. Cada parte de una división
  es una unidad de **Unidades** o entra al acumulador.

Fuera de la autoridad de **Merge** y de lo ya autorizado por el usuario,
además de «Always pause» de pstack, pausa antes de:

- hacer push directo a `main` o ejecutar un comando de deploy;
- escribir en ICG u otro sistema de un cliente en producción;
- actualizar el tracker más allá de lo que prescriben el flujo del
  repositorio y [Tickets de Linear](references/linear.md);
- instalar dependencias, cambiar CI o tocar la configuración global de
  agentes;
- implementar UI/UX sin un prototipo aprobado por el dueño, como pide el
  routing;
- corregir una review que llegó al límite de **Rondas**.

El resto del trabajo local y reversible avanza sin preguntar.

## Respuesta

Toda pregunta que necesite una respuesta, decisión o autorización de Felix
se hace con la herramienta de preguntas con opciones del entorno. Usa
`AskUserQuestion` en Claude Code; en Codex, `request_user_input_async` o
`request_user_input`, según disponibilidad y restricciones del modo actual.
Incluye el contexto necesario y dos o tres opciones claras, con la
recomendada primero. Conserva las autorizaciones vigentes y espera la
respuesta antes de actuar sobre una decisión pendiente. Si no hay una
herramienta de preguntas utilizable, explica esa limitación y presenta las
opciones numeradas en texto.

Responde en español con las reglas de «Writing the reply» de `poteto-mode`:
frases cortas, sin raya larga y cada afirmación con su evidencia o su
etiqueta (medido, inferido, suposición). Nombra los principios que cambiaron
una decisión.
