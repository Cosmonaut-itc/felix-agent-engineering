# Delegación y elección de modelo

Política común para seleccionar trabajadores y revisores.

## Modelos

Elige siempre dentro de esta tabla; es la única copia, y los entrypoints
globales apuntan aquí. Las puntuaciones son preferencias
operativas (10 = mejor; en costo, más económico) y se ajustan con resultados
observados. Inteligencia y gusto de gpt-6.3-astra, gpt-6.2-astra,
gpt-6.2-sol, gpt-6.1-terra, opus-5.6, sonnet-5.6 y haiku-5.5 son hipótesis
iniciales, pendientes de calibrar con encargos propios. opus-5.6 y sonnet-5.6
parten de las notas de sus versiones 5.5. Gusto valora criterio de producto,
claridad y coherencia visual; admitir imágenes no demuestra buen gusto.

| Modelo        | costo | inteligencia | gusto | Cuándo |
|---------------|-------|--------------|-------|--------|
| gpt-6.3-astra | 5     | 10           | 7     | Reviews de cambios en high, y juez y candidato GPT de `arena`; ver «Roles de pstack». |
| gpt-6.2-astra | 5     | 10           | 7     | Fallback de fable-5.2; ver «Roles de pstack». |
| gpt-6.2-sol   | 9     | 9            | 6     | Respaldo de gpt-6.3-astra en las reviews de cambios, en high. |
| gpt-6.1-terra | 10    | 8            | 6     | Computer Use y QA con usuarios simulados (`launch-qa`); cuesta la mitad que gpt-6.2-sol. |
| opus-5.6      | 8     | 9            | 9     | Gusto visual, decisiones de producto e implementación compleja. |
| sonnet-5.6    | 6     | 7            | 7     | Implementación habitual y trabajo en el entorno Claude que no requiera el juicio de Opus. |
| haiku-5.5     | 10    | 6            | 4     | Exploración, lectura y extracción de alto volumen, e implementación clara y fácil de verificar. |

Ninguna ruta es gratis. Administra **dos presupuestos limitados: Codex y
Claude**. Considera cuota disponible, tarifa, caché y reintentos al estimar el
coste del encargo completo.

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

Sólo los modelos Claude implementan. Elige por la complejidad del encargo:

| Encargo | Implementa |
|---------|------------|
| Claro y fácil de verificar | haiku-5.5 en `medium` |
| Habitual | sonnet-5.6 en `high` |
| Complejo: alto riesgo según `felix-mode`, diseño que cruza módulos, bug de causa desconocida o problema de rendimiento | opus-5.6 en `medium` |

Los modelos GPT no implementan, salvo el candidato gpt-6.3-astra de `arena` en
diseño disputado (ver «Roles de pstack»). Revisan cambios, compiten y juzgan en
`arena`, y hacen Computer Use y QA con gpt-6.1-terra. Un orquestador GPT
tampoco escribe código: todo cambio de código, sea cual sea su tamaño, lo
escribe un trabajador Claude por la ruta Codex → Claude de Transporte.

Para ejecución, parte del modelo más barato que plausiblemente dé la talla y
sube por escalado en vez de abrir con el más capaz; los pases obligatorios de
revisión siguen su propia sección.

Compara el costo del despacho completo, no el precio nominal del modelo: un
modelo capaz en `low` puede salir más barato que uno económico en `high` para
el mismo resultado, y un despacho barato que hay que repetir cuesta más que
el caro que cierra. En conflicto sobre algo que se embarca: **inteligencia >
gusto > costo**. La elección explícita del usuario prevalece.

## Delegación

Delegar sirve para tres cosas: llevar el gasto a modelos más baratos que el
orquestador, aislar el contexto del orquestador y paralelizar. Cuesta además un brief, un
trabajador que redescubre lo que el orquestador ya sabe, la lectura del diff
completo en el veto y las rondas de corrección.

El umbral vale para un orquestador Claude, que escribe él mismo hasta unas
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

El tope de cualquier despacho con escala de esfuerzo comparable, aunque
reanude, es **high**. Esto incluye trabajadores, revisores, adaptadores y
descendientes GPT/Claude.

Configura el esfuerzo explícitamente en el runtime; un default de
configuración no es un tope y pedirlo en el prompt no lo fija. Si se hereda,
comprueba el valor efectivo. Si la ruta no permite fijarlo, usa otra ruta o,
si eres un orquestador Claude, resuelve directamente.

## Escalado

Tienes **permiso permanente** de escalar a un modelo o esfuerzo mejor cuando
el output no da la talla, sin preguntar. Escala ante contradicciones,
hipótesis pendientes o criterios de aceptación incumplidos por razonamiento;
entrega al nuevo intento la evidencia útil del anterior. En implementación,
la escalera es haiku-5.5, sonnet-5.6 en `high`, opus-5.6 en `medium` y
opus-5.6 en `high`.

La falta de contexto, acceso o herramientas se resuelve aparte, no escalando.
Si ninguna opción de la tabla basta, devuelve el estado parcial y la decisión
pendiente.

## Revisión y UI/UX

Las reviews de cambios las hace un revisor independiente con gpt-6.3-astra en
esfuerzo `high`. Si gpt-6.3-astra no está disponible o su corrida termina sin
veredicto, la misma ronda pasa a gpt-6.2-sol en `high`, como fija `felix-mode`. En un cambio de alto riesgo, según lo juzgue el orquestador,
se suma opus-5.6 en `high` como segundo revisor independiente de las rondas
completas. En las rutas sensibles de un repositorio inscrito en el tren, el
APTO doble de `felix-mode` añade un segundo revisor sobre el SHA que se entrega. Cuando el usuario pide consejo, revisan juntos gpt-6.2-sol en
`high`, opus-5.6 en `high` y fable-5.2 en `high`, con el fallback de «Roles de
pstack», como define `felix-mode`.
Fuera de esos casos, ningún otro modelo revisa cambios. El orquestador veta el cambio y los hallazgos.

UI/UX: primero un prototipo de fidelidad baja o media aprobado por el dueño.
Si faltan prototipo y guía, diseña opus-5.6. Implementa con los criterios
generales y verifica contra el diseño y sus estados de interacción.

## Roles de pstack

pstack asigna un modelo a cada rol. Esta tabla fija el punto de partida de
cada rol con los nombres de la hoja `pstack-models.md`, y sustituye los
defaults de pstack. A partir de ahí rigen Esfuerzo y Escalado.

| Rol de pstack | Punto de partida |
|---------------|------------------|
| `feature, refactoring`, `bug-fix`, `hillclimb` | sonnet-5.6 en `high`; opus-5.6 en `medium` si el encargo es complejo y haiku-5.5 en `medium` si es claro y fácil de verificar, según Modelos. |
| `perf-issue` | opus-5.6 en `medium`: un problema de rendimiento es complejo según Modelos. |
| `strongest judgment` | opus-5.6 en `medium`. |
| `judgment and prose` | El orquestador (`inherit-parent`). |
| `how explorer`, `why investigators`, `swarm workers`, `reflect tooling` | haiku-5.5 en `low`. |
| `how explainer`, `why synthesizer`, `reflect judgment, divergent, synthesizer` | sonnet-5.6 en `medium`. |
| `architect runners`, `arena runners` | opus-5.6; en diseño disputado (alto riesgo o empate entre los candidatos de opus-5.6, según `felix-mode`), también gpt-6.3-astra en `high` por Transporte. |
| `arena cross-judge pool` | gpt-6.3-astra en `high` por Transporte, juez único cuando `arena` lleva juez (diseño disputado, según `felix-mode`), sea cual sea la familia de los runners. Fallback: fable-5.2 en `high`. |
| `interrogate reviewers` | Según Revisión (`felix-mode/references/revision.md`): gpt-6.3-astra en `high`, con gpt-6.2-sol en `high` de respaldo; en alto riesgo, también opus-5.6 en `high`. |
| `thermos reviewers` | opus-5.6 en `high`. `felix-mode` no usa `thermos` para revisar cambios; la fila sólo fija el asiento si alguien lo invoca. |
| `no-comments reviewer` | sonnet-5.6 en `medium`. Limpia comentarios antes de la review y no cuenta como revisor de cambios. |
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
en GPT se despacha por Transporte, y su fila de la hoja sólo corre
cuando esta tabla pide Claude.

## Transporte

Antes del primer despacho por una ruta en la sesión, lee su guía:

| Ruta | Guía |
|------|------|
| Codex → GPT (subagentes nativos) | `~/.agents/docs/native-subagents.md`, rama Codex |
| Claude Code → Claude (subagentes nativos) | `~/.agents/docs/native-subagents.md`, rama Claude Code |
| Codex → Claude (T3 Code; si no, CLI externo) | `~/.codex/docs/claude-workers.md` |
| Claude Code → GPT (T3 Code; si no, plugin o CLI) | `~/.claude/docs/codex-delegation.md` |

Las guías determinan mecanismos y parámetros; este documento determina la
selección. Comunica cualquier sustitución de modelo o esfuerzo.
