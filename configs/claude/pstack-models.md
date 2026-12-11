# pstack model configuration

Cada fila es el asiento Claude de un rol de la sección «Roles de pstack» de
`~/.agents/docs/agent-routing.md`. Esa tabla manda, y esta hoja se actualiza
con ella. Donde la tabla pone GPT primero (`interrogate reviewers` y
`arena cross-judge pool`), `felix-mode` despacha ese modelo por Transporte y
la fila sólo corre cuando la tabla pide Claude. Los roles de código parten de
`sonnet @high`, salvo `perf-issue`; un encargo complejo pasa a `opus @medium` y uno claro y fácil
de verificar a `haiku @medium`, según la tabla. Ninguna fila se omite: sin ella, pstack vuelve a su panel
por defecto, que incluye modelos fuera del routing. `session hook: off` apaga
el enrutamiento automático del plugin, porque lo activa la sección «Flujo de
ingeniería» del `CLAUDE.md` global.

feature, refactoring: sonnet @high
bug-fix: sonnet @high
perf-issue: opus @medium
hillclimb: sonnet @high
judgment and prose: inherit-parent
strongest judgment: opus @medium
how explorer: haiku @low
how explainer: sonnet @medium
why investigators: haiku @low
why synthesizer: sonnet @medium
reflect tooling: haiku @low
reflect judgment, divergent, synthesizer: sonnet @medium
arena runners: opus @high
arena cross-judge pool: fable @high
swarm workers: haiku @low
architect runners: opus @high
interrogate reviewers: opus @high
thermos reviewers: opus @high
no-comments reviewer: sonnet @medium

default effort: medium
session hook: off
