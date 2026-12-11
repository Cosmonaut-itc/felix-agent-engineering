# Delegación y elección de modelo

Política común para seleccionar trabajadores y revisores.

## Modelos

Elige siempre dentro de esta tabla; es la única copia, y los entrypoints
globales apuntan aquí. Las puntuaciones son preferencias
operativas (10 = mejor; en costo, más económico) y se ajustan con resultados
observados. Inteligencia y gusto de los modelos Go, de gpt-6.3-astra,
gpt-6.2-astra, gpt-6.2-sol, gpt-6.1-terra, gpt-6-luna, sonnet-5.5 y haiku-5.5 son
hipótesis iniciales, pendientes de calibrar con encargos propios. Gusto valora criterio de
producto, claridad y coherencia visual; admitir imágenes no demuestra buen
gusto.

| Modelo        | costo | inteligencia | gusto | Cuándo |
|---------------|-------|--------------|-------|--------|
| gpt-6.3-astra | 5     | 10           | 7     | Juez de `arena`; ver «Roles de pstack». |
| gpt-6.2-astra | 5     | 10           | 7     | Problemas más complejos que Sol no resolvió o que claramente lo superan. |
| gpt-6.2-sol   | 9     | 9            | 6     | Opción habitual para ejecución técnica; reviews de cambios en high. |
| gpt-6.1-terra | 10    | 8            | 6     | Computer Use y QA con usuarios simulados (`launch-qa`); cuesta la mitad que gpt-6.2-sol. |
| gpt-6-luna    | 10    | 7            | 4     | Primera opción Codex para encargos claros y fáciles de verificar. |
| opus-5.5      | 8     | 9            | 9     | Gusto visual y decisiones de producto. |
| sonnet-5.5    | 6     | 7            | 7     | Trabajo en el entorno Claude que no requiera el juicio de Opus. |
| haiku-5.5     | 10    | 6            | 4     | Exploración, lectura y extracción de alto volumen, y encargos mecánicos fáciles de verificar en el entorno Claude. |
| DeepSeek V4.1 Flash · Go | 10* | 8 | 6 | Primera opción económica para encargos técnicos acotados y verificables. |
| MiniMax M3 · Go | 9 | 8 | 7 | Implementación frontend/backend y trabajo visual contra un diseño aprobado. |
| Kimi K3 · Go | 6 | 9 | 8 | Escalón de mayor capacidad en Go para encargos complejos y contexto amplio; reservar cuota para trabajo que lo justifique. |

*DeepSeek recibe costo 10 mientras esté vigente la promoción 4×; fuera de
ella, costo 8 sujeto a tarifas y cuota actuales. Verifica la promoción antes
de usar esa ventaja para elegirlo; si no puedes confirmarla, usa costo 8.
Consulta [tarifas y cuota Go](opencode-workers.md#tarifas-y-cuota).

gpt-6.3-astra aún no corre en Codex con cuenta ChatGPT: el 2026-12-11 el
backend respondió 400 `model_not_found`. Hasta que el catálogo de Codex lo
liste, el juez de `arena` cae en su fallback y los demás usos de Astra
(escalado, esfuerzo y fallback de fable-5.2) siguen en gpt-6.2-astra.

Ninguna ruta es gratis. Administra **tres presupuestos limitados: Codex,
Claude y Go**. Los modelos de una misma suscripción Go comparten cuota:
cambiar de perfil no recupera presupuesto agotado. Considera cuota disponible,
tarifa, caché y reintentos al estimar el coste del encargo completo.

Dentro del presupuesto Codex, gpt-6-luna y gpt-6.2-sol son el punto de partida para
ejecución: luna si el encargo es claro y verificable, sol si pide más criterio.

Para ejecución, parte del modelo más barato que plausiblemente dé la talla y
sube por escalado en vez de abrir con el más capaz; los pases obligatorios de
revisión siguen su propia sección. Gasta Claude donde el gusto, el entorno o
una perspectiva independiente pagan. Con capacidad adecuada y cuota
disponible, prefiere Go para ejecución acotada. Elige entre sus tres modelos
por el encargo; no recorras los tres como una cadena obligatoria de reintentos.

Compara el costo del despacho completo, no el precio nominal del modelo: un
modelo capaz en `low` puede salir más barato que uno económico en `high` para
el mismo resultado, y un despacho barato que hay que repetir cuesta más que
el caro que cierra. En conflicto sobre algo que se embarca: **inteligencia >
gusto > costo**. La elección explícita del usuario prevalece.

## Delegación

Delegar sirve para tres cosas: repartir el gasto entre Codex, Claude y Go,
aislar el contexto del orquestador y paralelizar. Cuesta además un brief, un
trabajador que redescubre lo que el orquestador ya sabe, la lectura del diff
completo en el veto y las rondas de corrección.

El umbral es el punto de partida: el orquestador escribe él mismo hasta unas
150 líneas de código de producción en hasta 2 archivos, sin contar las
pruebas. Por encima, un trabajador de la tabla de Modelos implementa, y el
orquestador diseña, despacha y veta. El umbral cuenta el cambio completo de la
tarea, no cada edición. Las correcciones de una ronda de review se miden
aparte, por ronda.

El orquestador se aparta del umbral en dos casos:

- **Escribe por encima.** Ya tiene el contexto completo del cambio, por
  ejemplo porque acaba de diagnosticar el bug, y un trabajador tendría que
  redescubrirlo. Si el cambio pide diseño que el orquestador aún no tiene,
  delega.
- **Delega por debajo.** El trabajo se puede paralelizar, o llenaría el
  contexto del orquestador.

Cada excepción abre con una línea de la respuesta, antes de escribir o
despachar, con esta forma literal:

`Excepción de delegación: <escribo|delego> <N> líneas en <M> archivos, porque <motivo>.`

El motivo nombra el contexto que ya se tiene, el trabajo que se paraleliza o
el límite de contexto que se evita. «Es más rápido» no es motivo. La línea permite contar las excepciones
después con `grep "Excepción de delegación:"` sobre las respuestas, y vigilar
que el orquestador, más caro por token, no absorba implementación grande.

La excepción no alcanza a la review. Un cambio que escribe el orquestador pasa
por el mismo revisor independiente que uno de un trabajador.

## Esfuerzo

Selecciona modelo y esfuerzo por separado, usando sólo niveles admitidos por
cada modelo. El esfuerzo sigue la incertidumbre del encargo, no su tamaño.

| Esfuerzo | Criterio |
|----------|----------|
| low | Contexto suficiente para una solución directa y una comprobación sencilla. |
| medium | Hace falta interpretar, planificar o comparar alternativas; punto de partida habitual. |
| high | Persisten incertidumbres importantes o se necesita razonamiento profundo. |

**gpt-6.2-astra parte de `low`.**
Con Astra, `low` es el punto de partida habitual; sube a `medium` con
incertidumbre real y reserva `high` para incertidumbres que medium no
resolvió. Sol y Astra se distinguen por el tipo de problema, no por
equivalencias de esfuerzo: al pasar de Sol a Astra, elige el esfuerzo de
Astra por la incertidumbre que queda.

El tope de cualquier despacho con escala de esfuerzo comparable, aunque
reanude, es **high**. Esto incluye trabajadores, revisores, adaptadores y
descendientes GPT/Claude.

Configura el esfuerzo explícitamente en el runtime; un default de
configuración no es un tope y pedirlo en el prompt no lo fija. Si se hereda,
comprueba el valor efectivo. Si la ruta no permite fijarlo, usa otra ruta o
resuelve directamente, salvo la excepción Go siguiente.

**Go:** DeepSeek y Kimi K3 parten de low y escalan a high; ambos conservan el
tope high. K3 está habilitado con variantes explícitas low/high. Su validación
y la limitación del esfuerzo interno están en
[Estado de validación](opencode-workers.md#estado-de-validación).

**Excepción Go para MiniMax M3:** usa none/thinking. Configura y registra el
modo nativo soportado y el presupuesto de pasos/duración indicado en su guía.
No etiquetes un modo adaptativo como high ni confundas pasos con tokens. Si
el control efectivo no puede verificarse, la ruta sigue pendiente de
validación. Esta excepción no amplía el tope de los modelos que sí admiten
una escala comparable.

## Escalado

Tienes **permiso permanente** de escalar a un modelo o esfuerzo mejor cuando
el output no da la talla, sin preguntar. Escala ante contradicciones,
hipótesis pendientes o criterios de aceptación incumplidos por razonamiento;
entrega al nuevo intento la evidencia útil del anterior. En Codex, el paso
habitual es de Sol a Astra cuando el problema resultó más complejo de lo que
Sol pudo resolver.

La falta de contexto, acceso o herramientas se resuelve aparte, no escalando.
Si ninguna opción de la tabla basta, devuelve el estado parcial y la decisión
pendiente.

## Revisión y UI/UX

Las reviews de cambios las hace un revisor independiente con gpt-6.2-sol en
esfuerzo `high`. En un cambio de alto riesgo, según lo juzgue el orquestador,
se suma opus-5.5 en `high` como segundo revisor independiente de las rondas
completas. En las rutas sensibles de un repositorio inscrito en el tren, el
APTO doble de `felix-mode` añade un segundo revisor sobre el SHA que se entrega. Cuando el usuario pide consejo, revisan juntos gpt-6.2-sol en
`high`, opus-5.5 en `high` y fable-5.2 en `high`, con el fallback de «Roles de
pstack», como define `felix-mode`.
Fuera de esos casos, ningún otro modelo revisa cambios. El orquestador veta el cambio y los hallazgos.

UI/UX: primero un prototipo de fidelidad baja o media aprobado por el dueño.
Si faltan prototipo y guía, diseña opus-5.5. Implementa con los criterios
generales y verifica contra el diseño y sus estados de interacción.

## Roles de pstack

pstack asigna un modelo a cada rol. Esta tabla fija el punto de partida de
cada rol con los nombres de la hoja `pstack-models.md`, y sustituye los
defaults de pstack. A partir de ahí rigen Esfuerzo y Escalado.

| Rol de pstack | Punto de partida |
|---------------|------------------|
| `feature, refactoring`, `bug-fix`, `perf-issue`, `hillclimb` | Selección normal de ejecución según Modelos. En el entorno Claude, sonnet-5.5. |
| `strongest judgment` | opus-5.5 en `medium`. |
| `judgment and prose` | El orquestador (`inherit-parent`). |
| `how explorer`, `why investigators`, `swarm workers`, `reflect tooling` | haiku-5.5 en `low`, o DeepSeek en Go. |
| `how explainer`, `why synthesizer`, `reflect judgment, divergent, synthesizer` | sonnet-5.5 en `medium`. |
| `architect runners`, `arena runners` | opus-5.5; en diseño disputado (alto riesgo o empate entre los candidatos de opus-5.5, según `felix-mode`), también gpt-6.2-sol. |
| `arena cross-judge pool` | gpt-6.3-astra en `high` por Transporte, juez único cuando `arena` lleva juez (diseño disputado, según `felix-mode`), sea cual sea la familia de los runners. Fallback: fable-5.2 en `high`. |
| `interrogate reviewers` | Según Revisión (`felix-mode/references/revision.md`): gpt-6.2-sol en `high`; en alto riesgo, también opus-5.5 en `high`. |
| `thermos reviewers` | opus-5.5 en `high`. `felix-mode` no usa `thermos` para revisar cambios; la fila sólo fija el asiento si alguien lo invoca. |
| `no-comments reviewer` | sonnet-5.5 en `medium`. Limpia comentarios antes de la review y no cuenta como revisor de cambios. |
| Revisor del rastro de `show-me-your-work` | fable-5.2 en `high`. |

**Fallback del juez de `arena`.** Si el catálogo de la ruta GPT no lista
gpt-6.3-astra, si el despacho se rechaza por modelo no disponible, o si
termina sin dictamen por cuota o error, el mismo encargo pasa a fable-5.2 en
`high`: por `Agent` desde Claude Code y por la ruta Codex → Claude de
Transporte desde Codex. Registra la sustitución y su motivo.

**Fallback de fable-5.2.** Si el `Agent` rechaza el modelo `fable`, o el
despacho termina sin dictamen por cuota o error, el mismo encargo pasa a
gpt-6.2-astra en `high` por Transporte. Vale para el revisor del rastro y
el miembro fable-5.2 del Consejo. Registra la sustitución y su motivo.

El `Agent` de pstack en Claude Code sólo acepta modelos Claude, así que la
hoja `~/.claude/pstack-models.md` lleva el asiento Claude de cada rol. Un rol
en GPT o en Go se despacha por Transporte, y su fila de la hoja sólo corre
cuando esta tabla pide Claude.

## Transporte

Antes del primer despacho por una ruta en la sesión, lee su guía:

| Ruta | Guía |
|------|------|
| Codex → GPT (subagentes nativos) | `~/.agents/docs/native-subagents.md`, rama Codex |
| Claude Code → Claude (subagentes nativos) | `~/.agents/docs/native-subagents.md`, rama Claude Code |
| Codex → Claude (T3 Code; si no, CLI externo) | `~/.codex/docs/claude-workers.md` |
| Claude Code → GPT (T3 Code; si no, plugin o CLI) | `~/.claude/docs/codex-delegation.md` |
| Codex o Claude Code → OpenCode Go (CLI externo o HTTP) | `~/.agents/docs/opencode-workers.md` |

Las guías determinan mecanismos y parámetros; este documento determina la
selección. Comunica cualquier sustitución de modelo o esfuerzo.
