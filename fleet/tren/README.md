# Tren — sombra, tick activo, feedback, juicio y CI sobre C (U16), sin repos activados por defecto

Python stdlib 3.9+, SQLite y flock POSIX. El agente registra su watch antes
de entregar; con el recibo durable termina su turno:

```sh
fleet/tren/pao-tren entregar --repo owner/project --pr 123 --head <SHA40> \
  --apto /ruta/apto.json --dirigida /ruta/dirigida.json
fleet/tren/pao-tren estado --repo owner/project
fleet/tren/pao-tren tick --repo owner/project --seco --config /ruta/config.json
```

`--apto` y `--dirigida` aceptan una ruta local, la URL de un comentario del PR
o un JSON en línea (empieza por `{`). La ruta se congela como absoluta y la URL
se guarda tal cual. El JSON en línea debe ser un objeto válido: si no, `entregar`
sale con 2 y no guarda nada. Se guarda normalizado, así que reentregar el mismo
contenido con otro orden de claves es la misma entrega.

Respuestas operativas: JSON de una línea. Exit 0: registro, lectura o paso;
exit 2: entrada/error o tick activo sin inscripción activa (no abre el ledger).
`estado --juicio` incluye el expediente, los comandos admitidos y el historial
durable de decisiones con su resultado; véase U15 al final.

Estado: `${XDG_STATE_HOME:-~/.local/state}/pao-tren/ledger.sqlite3`. Un
ledger nuevo nace en el formato físico 4 con versión de escritor 24. La primera
apertura mediante `Ledger` o compactación eleva el formato 3 a 4
sin reescribir eventos. Los formatos 1 y 2 siguen guardando fotos enteras
hasta que se convierten con `ledger compactar`.
Se conserva todo: requests, entries, trains, effects, events y outbox. Cada
entrega `(repo, PR, head)` tiene un recibo determinista. Repetirla conserva el
recibo y no escribe otro evento; cambiar sus referencias produce conflicto.
Un head nuevo exige otra entrega. Las rutas relativas se fijan al entregar.

### Apartar un diagnóstico

La opción booleana por repositorio `apartar_diagnosticos` está apagada por
defecto. Sólo durante el paso que agota el presupuesto de una unidad o deja
inconclusa su confirmación en candidato o base puede cerrarse la ocupación
del carril. Se exige el resultado definitivo, el origen rojo intacto, las
mismas reglas de diagnóstico y ausencia de promoción, preparaciones abiertas,
adelantos inciertos, ventanas y decisiones pendientes. Una pausa ya guardada
sigue necesitando su resolución ordinaria.

`APARTADO` indica fin de ocupación. Su `expediente` conserva el diagnóstico sin
veredicto, el tren original y las fechas anteriores a la pausa. Sus recibos,
evidencias y snapshots siguen protegidos tras desactivar la opción. Todos los
heads de esos PR quedan retenidos. No hay reingreso automático. Resolver los
fallos exige además acreditar la cobertura pendiente y revalidar los recibos.
Otra base requiere nuevo armado, CI, suite y certificado.

Mientras haya apartados, el APTO vigente de cada PR que quiera avanzar debe
declarar sus dependencias directas completas. Por ejemplo, para una única
dependencia del PR 42, el objeto APTO incluye estos campos adicionales al
veredicto y los hallazgos.

```json
{
  "head": "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
  "veredicto": "APTO",
  "hallazgos_abiertos": 0,
  "dependencias": {
    "base": "bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb",
    "completa": true,
    "directas": [[42, "cccccccccccccccccccccccccccccccccccccccc"]]
  }
}
```

Una lista vacía declara que no hay dependencias. El observador vuelve a
comprobar la cadena de entregas sobre la misma base y contrasta ascendencia,
rutas y fusión con todos los apartados, también antes del push. Se retiene
ante ciclos, identidades ausentes, evidencia incompleta o límites de lectura
(64 dependencias por declaración, 64 niveles y 4096 commits por historia).
La declaración tiene la misma fuente de confianza que el APTO. En cada
enlace, si el APTO también indica una base fuera de `dependencias`, ambas
deben coincidir con la vigente para acreditar la cadena.

La falta de independencia acreditada retiene una entrega. Si la vista ya
acredita otro head, el cierre del PR o un destino distinto de `main`, el
recibo caduca aunque falte la declaración. Volver a apuntar a `main` o
restaurar el APTO no rehabilita ese recibo. Si una promoción pudo cerrar el
PR, primero se reconcilia la escritura.

Quien emite el APTO debe revisar las relaciones semánticas y las entregas
vigentes para el head y la base concretos. Si no puede enumerar todas las
dependencias, omite la declaración o indica `completa: false`. Git sólo
comprueba ascendencia y conflictos. Las reglas de aprobación siguen vigentes.

Para renovar sin cambiar el recibo, desde la primera entrega guarda el APTO
en una ruta privada estable por repositorio, PR y head. Usa la misma ruta
absoluta aunque cambie main.

```sh
pao-tren entregar --repo "$repo" --pr "$pr" --head "$head" \
  --apto "$directorio/$head.json" --dirigida "$dirigida"
```

`--repo` no distingue mayúsculas: el comando usa el nombre tal como está inscrito.
`entregar` rechaza con código 2 un repositorio sin inscribir. `estado` hace lo mismo,
salvo que el ledger guarde historia suya.

Al avanzar main vuelve a comprobar el dictamen y las aristas de cada head
sobre la nueva base. Escribe el JSON completo en otro archivo del mismo
directorio y reemplaza el original mediante rename atómico. El observador
relee esa ruta. Cambiar la referencia del recibo está prohibido. Un APTO
en línea permanece fijo y no se puede convertir en referencia para ese
mismo recibo. Si falta cobertura, el afectado espera y su próxima generación
debe volver a pasar las barreras. Cuando la generación anterior ya pudo
pedir CI, la siguiente usa una rama numerada propia aunque C se repita.
Perder la cobertura no cuenta como rojo. Renovar la declaración sobre otra
base deja obsoletos también la suite y el diagnóstico de la anterior.
Una promoción iniciada se reconcilia antes de resolverla.

El panel muestra primero a los miembros apartados en la espera, como
`retenido` por `custodia`. La espera admite hasta 50 filas en total.
El expediente completo permanece en el ledger. En la misma foto de cierre
se vuelve a evaluar la independencia de la cola.

La acreditación limita cada observación a 32 apartados, 256 vistas, 512
consultas locales distintas, 16384 rutas protegidas y 4096 rutas propias por
head. Una consulta puede ejecutar varios comandos Git. Al agotar un límite,
la independencia que falte por demostrar queda desconocida. Las rutas
mutables se verifican de nuevo y el control final comparte el presupuesto
de transporte de la observación.

El resultado rojo conserva `detectado` y fija el presupuesto de diagnóstico
con el coste sano configurado o el de la foto. El cierre contrasta ese
presupuesto y la política con el diario, incluido el paralelismo de las
repeticiones. Un diario anterior sin esa evidencia impide apartar.

El único evento `diagnostico-apartado` guarda el instante del diagnóstico
inconcluso, junto con el ACK y el expediente en la transacción que libera
el carril. Sólo
después del commit se toma la cota superior de liberación y se registra
`liberacion-confirmada` por tren. Si el ejecutor muere entre ambos commits,
el plazo queda desconocido. No se repite el cierre. La oferta distingue
`elegible`, `sin-elegibles` y `cobertura-insuficiente`. La muestra se toma
al observar la cola. Las entregas posteriores se evalúan en el siguiente. La meta de
300 s aplica con trabajo elegible. El primer armado independiente aceptado genera
`avance-independiente` desde el mismo origen. Sin encadenar, tres intervalos
de 120 s desde el rojo hasta consumir las repeticiones ya suman 360 s.

### Fotos del estado

Las fotos de `operativo`, `sombra` y `sombra-doble-camino` retiran los
lotes terminales y las entradas cerradas o rechazadas cuando su fila ya era
igual en la última foto del carril y en una anterior al corte de 24 horas.
La regla excluye los lotes en custodia con resultado `APARTADO` y sus entradas.
La foto conserva los recibos de los lotes visibles, las referencias de efectos
pendientes y el último rearme durante una pausa por escritor externo.

La tabla `archivo_fotos` conserva esas filas por carril y secuencia, con
un intervalo nuevo por cambio de sus datos o de su posición, o si la fila
vuelve a archivarse después de pasar por una foto visible. El tick guarda la
foto y los cambios del archivo en la misma transacción. La custodia distingue los
recibos archivados de las entregas nuevas. `requests` sigue guardando los
recibos para reconocer entregas repetidas.

El reductor puede consultar los lotes usados, sus miembros y los antecedentes
de relegación. La sombra reconstruye el FIFO desde las primeras admisiones.
`estado`, el panel y los informes que necesitan la historia leen la vista
completa al consultar la foto. Los hitos siguen en sus eventos originales.
Si se copia el ledger, se copia la base completa, con `archivo_fotos`. Los
lectores de fotos deben usar una versión que reconozca esa tabla.

`tick --seco` toma un flock por repo, observa y guarda un evento `sombra` con
estado propuesto y efectos con clave idempotente. El siguiente tick continúa
esa simulación, incorporando nuevas entregas. No altera entries operativas,
no crea filas en trains/effects/outbox ni ejecuta efectos. `estado` separa
custodia de sombra. Un fallo de observación global no guarda un plan parcial.
No hay writes de GitHub, fetch, push, suite, Pueue ni activación automática.

Configurar fuera del repo una copia de [config.example.json](config.example.json)
(por defecto `pao-tren/config.json` en el directorio de estado). Las tres
categorías de `sensibles` son obligatorias y usan glob de `fnmatchcase` sobre
la ruta completa. La clave opcional `sensibles_en_lote` lista categorías de
`sensibles` que permiten viajar en lote, por ejemplo `["gobierno"]`. Toda
categoría de la lista debe existir en `sensibles`. Un PR sensible puede viajar
en lote si todas las categorías que coinciden con sus archivos figuran en la
lista. Si la clave se omite o la lista está vacía, toda categoría sensible
fuerza un tren propio. En todos los casos se exige autorización por head.
Revisar los patrones de gobierno propios del repo antes de usarlo.
En sombra, `entregar` y `tick --seco`, `git` debe apuntar a un
checkout con los objetos de base/head ya disponibles. Sin ellos, retiene; no
hace fetch. El tick activo no lee ese checkout: usa el bare del tren y trae
lo que falte (véase U17). La lectura `merge-tree` legacy no escribe objetos;
GitHub también debe acreditar `mergeable=true`.

Contrato de evidencia U1 (JSON UTF-8; sin Markdown alrededor):

```json
{"veredicto":"APTO","head":"<SHA40>","hallazgos_abiertos":0,"verificado":"Verificado"}
```

`verificado` se exige sólo con una etiqueta configurada de alto riesgo.
La dirigida es `{"head":"<SHA40>","resultado":"limpio"}`. APTO acepta un
archivo o URL `https://github.com/owner/project/pull/123#issuecomment-456`
cuyo cuerpo sea ese JSON. La dirigida también acepta ese formato de URL.
Las evidencias son declaraciones del review/dirigida del llamador, no una
autenticación de su autor. Un formato desconocido retiene. `heads_autorizados`
es la lista local explícita de heads sensibles autorizados por Felix; no se
deduce permiso de un comentario cualquiera. No subir configuración privada.
`gh api --method GET` usa su propia sesión; ningún token va en argv.

CI exige la corrida más nueva de cada check completada con success y el
último status de cada contexto verde; una corrida cancelada que un re-run
reemplazó no cuenta. Ausencia, skipped o neutral retienen. `checks_esperados`
(opcional) lista nombres que deben existir; `[]` declara un repo sin CI, y
sólo entonces cero checks cuenta como verde. Todas las páginas se leen. Un
inventario de archivos truncado retiene. El head se relee antes de terminar.
Alto riesgo exige Verificado y la autorización de su head en
`heads_autorizados`; sin ella queda retenido (`alto-riesgo-excluido-del-piloto`
mientras `excluir_alto_riesgo` sea verdadero, `merge-ready` si no). Sensibles
permanecen en merge-ready hasta autorización del head. El alto riesgo fuerza
un tren propio si la clave booleana opcional `alto_riesgo_en_lote` se omite o
vale `false`. Con `true`, un PR de alto riesgo admitido puede viajar en lote
si todas sus categorías sensibles figuran en `sensibles_en_lote`. En el tick
activo, una ventana de migración también fuerza un tren propio.
El primer tick con el tren libre forma un lote de hasta cinco PRs de la cola
FIFO por admisión, con desempate por hora de entrega y recibo. Mientras un
tren está activo, los admitidos esperan el siguiente lote. Si un PR requiere
tren propio, el lote se corta antes de él. Cuando llega al frente, sale solo.
Jale y mitote nacen en pausa `etapa-1`.

El tick activo ejecuta efectos; `--seco` conserva la simulación sin IO de escritura.

## Panel del rack

`pao-tren panel --repo owner/project` imprime un documento `tren-host@1`
en stdout. `pao-tren panel --todos` proyecta los repos del registro
`inscritos` (entre uno y cuatro). Incluye el lote, la cola y los terminados
de las últimas 12 horas. Proyectar un repo individual no requiere inscripción.
Si el ledger contiene varias grafías del mismo repo, el panel usa la del tick
más reciente por secuencia en el modo seleccionado. Sin un tick de ese modo,
usa la primera grafía del ledger en orden de SQLite, o la solicitada si no
hay eventos del repo. Ante un error del ledger, usa la grafía del registro
para `--todos` y la del argumento para `--repo`.

El comando abre el ledger en SQLite `mode=ro`, sin tomar el candado del
tick. Ante un bloqueo de SQLite, reintenta una vez con un presupuesto de
espera total de dos segundos. El ledger del tren usa el journal de SQLite por
defecto. La única escritura del comando es el cursor regenerable
`panel-cursor.json`, junto al ledger. El lugar de cada corrida se extrae de
`HOST`, `PUEUE_ID` y
`PUEUE_REF` en el registro local de Jale. Si falta el registro, el lugar
queda sin confirmar.

## Sombra con doble camino (U12)

El registro `${XDG_CONFIG_HOME:-~/.config}/pao-tren/inscritos` admite
`owner/project` (activo) y `owner/project sombra`, sin distinguir mayúsculas
y con comentarios `#`. Modo desconocido o duplicado activo prevalece sobre
sombra. Registro ilegible conserva la negación del guard. En sombra el ticket
entrega con APTO, recibo y watch, consulta `tick --seco` y `estado` y después
completa los gates y merge habituales. Una retención/rechazo se anota y no
frena ese merge; el ticket no edita `heads_autorizados`.
Ambos lectores separan registros sólo por CR/LF. Si una línea contiene
separadores verticales o Unicode (`VT`, `FF`, U+001C–U+001E, U+0085,
U+2028/U+2029), todos sus tokens `owner/repo` cuentan como activos, incluso
tras `#`: una línea ambigua nunca concede sombra.

`entregar` observa la admisión D7 en ese momento y la guarda atómicamente
con la custodia en un evento `admision-entrega`. Acepta `--config` como tick;
sin lectura/config válida conserva custodia y registra retención por
observación incompleta. Reentregar el mismo head no cambia esa muestra.
Sólo para un repo inscrito en sombra, `tick --seco` usa un reductor separado:
los lotes pasan directamente a `SIMULADO`, sin efectos ni ejecución de suites.
Cada lote simula 68 minutos de ocupación, la mediana medida de los trenes de
Jale que recoge el encargo SEN-7119 (ronda 2).
Su continuación se guarda en eventos `sombra-doble-camino`; los eventos
`sombra` de U1/U2/U4 siguen perteneciendo al reductor activo. Al cambiar la
inscripción a activo, los PR abiertos se readmiten desde custodia y sus
muestras iniciales, sin arrastrar lotes simulados.
Un PR que GitHub confirma mergeado en main con el head entregado termina
`MERGEADO-FUERA`; cerrado sin merge sigue siendo rechazo. Los avances de
main no pausan la sombra. La primera admisión se conserva incluso después
del merge externo para reconstruir el contrafactual. No activa escrituras;
el tick sin `--seco` exige inscripción activa explícita.
Un rechazo conserva esa admisión histórica y registra `caducada`, el instante
en que se observó. La entrega sale de la fila desde entonces; un lote cerrado
antes queda intacto. Si coincide con el cierre, la caducidad gana. El merge
externo confirmado conserva su muestra. El campo tiene default para leer
eventos anteriores; en medición, su ausencia usa el primer rechazo observado.

```sh
fleet/tren/pao-tren medir --repo owner/project \
  --desde 2026-11-01T00:00:00Z --hasta 2026-11-08T00:00:00Z
```

`medir` abre SQLite en modo de sólo lectura, sin crear directorios ni ledger.
Imprime una línea JSON determinista: entregas en `[desde, hasta)`, admisión
al entregar y motivo, primera admisión observada, lotes, distribución de 1 a 5,
pendientes y `suites_ahorradas_estimadas`.
`admitidas` conserva la cuenta histórica. `modo` indica el último tramo
observado antes de `hasta` (`activo` o `sombra`). Cada lote contiene
`instante`, `motivo`, `recibos`, `prs`, `tamano` y `fuente` (`real` o `sombra`).
El historial conserva los lotes de ambas fuentes. Para la distribución y el
ahorro, cada recibo cuenta una vez y tiene prioridad su lote real. Cada lote
de sombra aporta los recibos que quedan, en orden de despacho. Los lotes sin
recibos únicos se omiten del cálculo. El ahorro es el número de recibos únicos
en lotes o pendientes menos el número de lotes que aportan recibos.
Los eventos U1 se leen igual. Sin muestra al entregar se informa custodia y fuente
`sin-observacion-al-entregar`, sin inventar evidencia retroactiva.
La entrega y el tick en sombra aplican `sensibles_en_lote` y
`alto_riesgo_en_lote` al formar lotes.
En sombra, `medir` proyecta con la cola FIFO y la ocupación estimada de 68
minutos. Al activar el tren, conserva los despachos simulados anteriores al
primer snapshot `operativo`. Los PR que aún esperaban pasan al tramo activo.
Cada lote real toma sus miembros y su instante del primer snapshot
`operativo` en que aparece. Al corte, el último snapshot activo aporta
los pendientes que siguen admitidos y sin tren.
Al volver a sombra, el despacho empieza en el cambio de modo y los
pendientes conservan su orden de admisión original.
La historia anterior a `desde` también cuenta para formar los lotes. El
informe muestra los miembros de la cohorte `[desde, hasta)` y sólo usa
observaciones anteriores a `hasta`.

### Latencia de espera

`pao-tren latencia --repo owner/project --desde 2026-11-01T00:00:00Z [--hasta ISO] [--prs archivo.json]`
lee el ledger en modo de sólo lectura. Informa horas-PR y horas de carril
por causa, horas de la primera entrega al merge por PR (`tren`, `sesion`
y `otras`), media, p50 y p90 de `tren`, y minutos de las pausas de juicio
e infraestructura levantadas en la ventana. La ventana incluye `--desde`
y excluye `--hasta`, que por defecto es el instante de la consulta. Con
`--prs` toma los merges de la salida de `gh pr list --state merged --json number,mergedAt,state`.
Sin el archivo, toma los aterrizajes registrados por el tren.

### Pausas

`pao-tren pausas --repo owner/project --desde ISO [--hasta ISO]` lee el
ledger en sólo lectura. Un episodio es un tramo de ticks con la misma pausa.
Por causa informa episodios, minutos y quién resolvió cada uno:

- `sesion`: hubo un juicio manual dentro del episodio. Un `pausar` manual
  no cuenta como resolución, aunque sí como decisión del día.
- `regla`: el tren registró un evento automático (`relanzamiento-automatico`,
  `lote-relegado` o `intermitente-absuelto`) hasta 300 s después del fin.
- `tick`: la pausa se fue sola.
- `abierta`: sigue vigente; sus minutos llegan hasta `--hasta`.

### Consultar una noche

```sh
pao-tren noche --noche 2025-12-15
pao-tren noche --desde 2025-12-15T23:00:00-06:00 --hasta 2025-12-16T07:00:00-06:00
pao-tren noche --desde 2025-12-16T05:00:00Z --repo example/project --pr 42
pao-tren noche --cambios-desde "$cursor"
pao-tren noche --lectura "$cursor" --evidencia "$id"
```

La fecha local abre a las 23 y cierra a las 07 del día siguiente en
`America/Mexico_City`. Los extremos explícitos requieren zona. Se incluye
`desde` y se excluye `hasta`, limitado al instante de lectura. Los instantes
del JSON son segundos Unix. Se puede repetir `--repo` con nombres del registro.
`--pr` requiere un único repo y conserva el contexto del lote compartido.
Sólo los inscritos activos aportan tiempos y casos. Sombra y ambigüedad
aparecen por separado en `repos`.

Conserva el `cursor` de la respuesta y el `id` de cada caso para abrir su
cronología del ledger en otro proceso. El cursor fija filtros y ventana.
Sin `--hasta`, cada lectura avanza hasta ahora. Una noche o intervalo con fin
explícito deja de avanzar al llegar al cierre, pero admite eventos tardíos.
`--cambios-desde` devuelve las altas, actualizaciones y resoluciones, incluso
altas ya cerradas entre lecturas. Omite el mero paso del tiempo y conserva
los totales completos. Usa el nuevo cursor para continuar. Para cambiar filtros
o ante error de cursor (código 2), repite la consulta inicial. El cursor
contiene huellas para detectar cambios del historial y corrupción accidental.
La consulta vuelve a comprobar la inscripción y reconstruye la evidencia.
El primer carácter del cursor usa `+` si la codificación anterior producía
`-`. Para leer uno antiguo que empiece por guion usa `--cambios-desde="$cursor"`
o `--lectura="$cursor"` junto con `--evidencia "$id"`.

Cada aviso registrado cuenta como novedad aunque vuelva a fallar en el mismo
instante. Si hay varios entre lecturas, se devuelve un solo caso. La cronología
los distingue por secuencia. La verificación de un juicio o su aviso puede
llegar tras la admisión. Si ya viste la resolución, recibes una actualización
del mismo expediente y se conserva la hora de cierre.

`carril_s` suma las uniones de pausas de cada repo. `reloj_s` cuenta sólo una
vez el solapamiento entre repos. Las retenciones individuales y el seguimiento
de recibos tras una relegación se miden aparte. Una extensión manual conserva
el inicio. Una nueva aparición recibe otro identificador. El lote se representa
por una huella. La causa omite los detalles privados. El responsable y la
acción orientan según la política. Una autorización del head pendiente se
distingue de un juicio registrado. Un aviso nunca acredita resolución.

Si el operador aparta un lote en el mismo paso, `tipo: seguimiento` empieza
al liberar los recibos y aporta cero segundos de carril. Si ya había una
pausa, el seguimiento continúa en su expediente. Se comprueban el lote
anterior, sus recibos, la base, el efecto y el evento de la misma operación.
Las pausas manuales y de etapa 1 conservan las retenciones sólo mientras
la admisión de cada recibo siga pendiente o falte evidencia de su cierre.

Una autorización registrada para ese PR y head pide confirmar la admisión
en el siguiente tick. Una ventana vencida requiere renovar la autorización
y reanudar. La consulta sólo muestra los hechos registrados y nunca concede
permisos. La observación incompleta deja `parcial` en el intervalo afectado.
Al recuperar una foto válida, la acción vuelve a reflejar la evidencia actual.

Un dato desconocido aparece como `null`. El origen es la primera foto de la
aparición conservada. Si falta el comienzo, la edad es un mínimo observado.
Los tiempos abiertos llegan al corte, incluso si falta evidencia para cerrar.
Comprueba `parcial`, `ultimo_tick` y `operador` antes de interpretar un cero.
`sin_latido_s` suma tramos observables que exceden los 900 segundos de vigencia
del tick. La última pasada de guardia es independiente. Si el archivo actual
es incompatible, posterior o se podó, quedan los hechos atribuibles del
ledger. Se distinguen el primer fallo con reintento y el segundo proceso
del agente de los reenvíos de aviso. Un proceso que agota su plazo cuenta
como lanzamiento. Un error al iniciarlo no lo acredita. Una clave de retención
redondeada al mismo segundo puede ser ambigua. El informe omite las
atribuciones dudosas.
Un aviso terminal de la guardia deja el juicio pendiente a cargo de la sesión.

Una respuesta válida acredita un lanzamiento incluso si se rechaza el juicio
o el agente pide escalar. El contador del agente reconstruido del ledger es
un mínimo si faltan eventos. Un juicio puede reintentarse con la misma
propuesta. Sólo el archivo compatible acredita su contador, una reserva aún
sin registrar y, en algunos casos, la detección y la próxima pasada.
El cursor separa la huella del ledger de la de esos datos adicionales.
Perder la copia o adelantar la pasada fuera del corte no genera un cambio.
La consulta inicial muestra lo aún observable. Un aviso nuevo o un cambio
del contador de juicio en una copia compatible sí puede generar una actualización.

Si falla la escritura del aviso en el ledger, una copia compatible puede
acreditar un reenvío posterior al fallo. La cronología sigue mostrando sólo
el registro durable. Sin la copia se pierde el detalle exclusivo de esa pasada.
La lectura reconoce la firma única de los cursores antiguos cuando la vista
coincide. Si falta la copia necesaria para reproducirla o la firma anterior
no distingue los fallos que sólo constan en ella, puede aparecer una
actualización al cambiar de versión.

La consulta abre el ledger en modo de medición, sin candado de escritura,
envíos ni registro de lecturas. Tanto la lectura inicial como los cambios y
la evidencia recorren por tramos el prefijo histórico de los repos elegidos.
El coste depende de las filas, el tamaño de las fotos reconstruidas y los casos
abiertos. Se conservan las apariciones abiertas y las de la ventana. El cursor
crece con el número de casos. Para acotar una lectura muy grande (cursor de
más de 120 000 caracteres), reduce el intervalo o filtra por repo.

### Resumen diario

```sh
pao-tren resumen --dia 2026-11-29 [--repo owner/project ...] [--escribir]
```

Resume un día UTC (`--dia ayer` es el día UTC anterior) de cada repo del
registro de inscritos, o sólo de los `--repo` dados. Lee el ledger en sólo
lectura, sin candado, e imprime una línea JSON. Por repo informa:

- lotes cerrados por resultado y PRs aterrizados;
- pausas por causa, con minutos y quién las resolvió (`pausas`), y las que
  siguen abiertas al cierre;
- juicios manuales por decisión: la cifra que debe llegar a cero;
- eventos automáticos por tipo;
- espera en tren por PR aterrizado (p50 y p90, en horas, de `latencia`);
- entradas retenidas al cierre del día con su motivo: lo que espera a una
  persona. Quedan fuera `custodia` y `observacion-incompleta`, que son del
  propio tren.

Un repo en sombra no tiene lotes reales: muestra sólo cuántas entregas
recibió ese día. El día en curso llega hasta el instante de la consulta.
Con `--escribir` guarda además un Markdown en
`${XDG_STATE_HOME:-~/.local/state}/pao-tren/resumen/AAAA-MM-DD.md`, con
escritura atómica. Repetir el mismo día reescribe el mismo archivo. Con
`--repo`, el archivo trae sólo esos repos.
`instalar.py --resumen` deja un LaunchAgent que lo escribe para el día
anterior a las 06:10 locales y al cargar.

### Duración por fase

```sh
fleet/tren/pao-tren fases --repo owner/project \
  --desde 2026-11-01T00:00:00Z --hasta 2026-11-08T00:00:00Z
```

`fases` lee SQLite sin candado ni inscripción activa e imprime una línea JSON.
Incluye cada tren cuyo cierre cae en `[desde, hasta)` y sigue su historial
hasta el último evento disponible, incluso después de `hasta`. Los hitos son
segundos desde el epoch y usan el instante de arranque del tick que registró
el evento. Los tramos tienen resolución de un tick.

- `cierre`: primer estado operativo que contiene el tren.
- `ci_solicitado`: primer resultado de `solicitar-ci`.
- `suite_iniciada`: primer inicio de `iniciar-suite`, cuando se observó CI verde.
- `suite_terminada`: último paso operativo que consume el resultado de
  `iniciar-suite` o `reanudar-suite`. El resultado del efecto lleva el
  instante de arranque del tick que lo registra: el que lanzó la suite o,
  tras una interrupción, el que recupera su recibo. Ese instante no es el
  fin de la suite; por eso el fin lo marca el paso que consume el resultado.
  El hito vale `null` hasta el primer consumo y cada consumo posterior lo
  actualiza.
- `certificado`: primer estado operativo en `Certificado` o `Promoviendo`.
- `fin`: primer estado operativo en `Terminal`, con su resultado.

Los tramos son diferencias en segundos: `armado_s` del cierre a la solicitud
de CI, `ci_s` de la solicitud al inicio de suite, `suite_s` del inicio al
fin de suite, `promocion_s` del fin de suite al fin y `total_s` del cierre
al fin. Un hito ausente o un tramo sin alguno de sus extremos vale `null`.

Un verde directo aterrizó sin diagnóstico, reanudación de suite ni pausa
mientras estaba vivo. El resumen de verdes directos usa el rango más cercano
(`ceil(p × n)`, contando desde uno) para p50 y p90, y el máximo por tramo.
Cada estadística usa los valores disponibles y vale `null` si no hay muestra.
Los demás trenes terminados se cuentan por resultado. Los vivos aparecen en
el detalle y quedan fuera del resumen.

## Instalación en macOS (U7, sombra)

Desde un checkout estable de PAO, `bin/pao sync --no-plugins --no-schedule`
enlaza `~/.local/bin/pao-tren` al CLI; éste resuelve sus módulos incluso con
`python3 -I ~/.local/bin/pao-tren --help`. Preparar primero el config privado
descrito arriba, con un checkout que ya contenga los objetos necesarios.
El instalador necesita `python3`, `gh` y `git` en PATH:

```sh
python3 -I fleet/tren/instalar.py --repo owner/project
# Revisar el plist y ejecutar el launchctl bootstrap impreso, o usar:
python3 -I fleet/tren/instalar.py --repo owner/project --cargar
# Retirar sin borrar el plist, los logs ni el ledger:
python3 -I fleet/tren/instalar.py --repo owner/project --retirar
# Tick activo, sin --seco, con la inscripción ya en activo:
python3 -I fleet/tren/instalar.py --repo owner/project --activo --cargar
```

Cada repo tiene un label `local.pao.tren.<sha256-del-repo>` en
`~/Library/LaunchAgents/`. Corre `pao-tren tick --repo owner/project --seco`
al cargar y cada 120 segundos. El plist fija HOME, XDG y PATH, incluidos los
directorios de los ejecutables detectados; los logs quedan bajo
`${XDG_STATE_HOME:-~/.local/state}/pao-tren/launchd/<label>/`.
No se carga por defecto; `--cargar` recarga si ya está cargado, para aplicar
también cambios preparados antes. Repetir una instalación idéntica conserva el plist;
un cambio guarda `.bak-*` antes del reemplazo atómico. `--retirar` hace
bootout si está cargado y renombra a `.retirado-*`. Nada se borra.
La activación y los siete días de sombra requieren una decisión posterior.
`--activo` prepara el mismo label con `pao-tren tick --repo owner/project`,
sin `--seco`. El tick activo sale con 2 mientras la inscripción no esté en
activo, así que primero se cambia `inscritos` y después se carga el plist.
Volver a instalar sin `--activo` restaura el tick en sombra; el plist activo
queda en `.bak-*`.
CI prueba la suite en Ubuntu en cada PR. En `main` la prueba además en macOS,
con `python3` y `/usr/bin/python3`. Windows queda fuera por flock POSIX. Antes
de entregar un PR que toque `fleet/tren`, corre la suite en una Mac y anota el
resultado en el PR:

```sh
python3 -I fleet/tren/probar_ci.py --parte 1 --partes 1 --procesos 3
/usr/bin/python3 -I fleet/tren/probar_ci.py --parte 1 --partes 1 --procesos 3
```

### Ticks encadenados

El tick activo repite el tick en el mismo proceso mientras el anterior haya
hecho avanzar el carril, hasta ocho veces. Avanzar es que cambie la pausa, la
fase de algún tren o el estado de algún efecto del outbox. Un efecto que
falla cuenta como pendiente, así que la cadena no lo reintenta por sí solo.
La cadena necesita una huella antes y después del tick para comparar. El
primer tick de un repositorio crea el ledger y cede el siguiente a launchd.

Si la huella queda igual y un tren está en `EsperandoCI`, el proceso sondea
el CI de ese candidato cada 20 s, hasta 100 s desde el arranque del proceso.
El plazo deja margen antes del siguiente disparo de launchd, a los 120 s.
La espera lee el ledger en sólo lectura, sin tomar el candado, y cierra la
conexión antes de dormir. Corta si hay una pausa o una decisión pendiente,
si cambia el tren, su fase, su C o su solicitud de CI, si falla la lectura
del ledger o de la configuración, o si ya no cabe otro intervalo.
Un CI verde o rojo da paso a otro tick si la cuota y el programa todavía
lo permiten. Si ese tick deja la huella igual, la cadena termina.

El plazo acota la espera, no los ticks. El tick que sigue a la espera puede
arrancar unos segundos después del plazo, porque la consulta de cuota y la
lectura del ledger tienen su propio tiempo de espera, y la cadena continúa
después como cualquier otra. Los cortes de la espera sólo evitan esperar en
vano. Una pausa o una decisión que llegue después del último corte la aplica
ese tick, bajo el candado del carril, como en cualquier otro tick.

Cada tick de la cadena toma y suelta el candado del carril y observa de nuevo.
`stdout.log` recibe una línea JSON por tick y el proceso sale con el código
del último. `tick --seco` corre un solo tick.

Las lecturas guardan el ETag, el cuerpo y el enlace siguiente de cada página
en `github-cache.sqlite3`, junto al ledger. GitHub revalida cada página con
`If-None-Match`. Un 304 autorizado reutiliza el cuerpo y el enlace guardados
sin gastar cuota primaria. Al abrir se podan las respuestas sin uso durante
siete días. El archivo y sus `-wal` y `-shm` quedan en modo 0600, porque
guardan cuerpos de repositorios privados. Si falla la caché, la lectura sigue
contra GitHub.

Un límite de GitHub durante el tick o el sondeo de CI corta la cadena con
salida 75 y emite un JSON como
`{"error":"limite-github","recurso":"core","reinicio":"2026-01-01T12:00:00+00:00"}`.
Antes de guardar el paso operativo, el límite deja intactas la fase, la cola
y las admisiones, sin consumir plazos ni reintentos. Si llega en la relectura
de CI previa al CAS, queda el paso ya guardado que dejó al tren en
`Promoviendo`. El CAS se recupera con la misma clave de efecto y el mismo
intento. Se cancela la preparación del gancho, y el próximo verde abre un
plazo nuevo. Una cancelación sin confirmar deja una obligación durable que
retiene el push hasta que se resuelva.
`reinicio` sale de `Retry-After` cuando GitHub lo envía. Si no, sale de
`X-RateLimit-Reset`. Un límite secundario con cuota primaria disponible, o
sin `X-RateLimit-Reset`, espera un minuto.
La limpieza local previa a observar sigue ocurriendo. Los POST de feedback
conservan su reintento habitual.

La cadena termina también en dos casos:

- Cambió algún módulo instalado de `fleet/tren` desde que el proceso arrancó.
  El tick en curso acaba con el código anterior y launchd lanza el siguiente
  con el nuevo.
- A la cuota de la API de GitHub le quedan menos de 1,000 llamadas, o no se
  pudo leer.

Cuando uno de esos dos casos corta la cadena con un lote vivo y sin pausa, el
tick escribe un evento `cadena-cortada` en `events`. El lote tarda entonces un
disparo de launchd más por paso, y el evento dice por qué. Su payload trae
`motivo` y las fases de los lotes vivos en `fases`:

| `motivo` | Qué pasó | Campos |
|---|---|---|
| `cuota-baja` | Quedaban menos de 1,000 llamadas. | `restante` |
| `cuota-ilegible` | `gh api rate_limit` falló o pasó de 10 s. | `clase` del error y `lectura_s` |
| `programa-cambiado` | Se instaló una versión nueva durante el tick. | |
| `programa-ilegible` | El programa instalado no pudo leerse al arrancar. | |
| `tope` | El proceso dio sus ocho ticks y el último todavía hizo avanzar el carril. | `ticks` |

Con `tope`, el proceso sale para no pasar de sus plazos, que cuentan desde su
arranque. Si el vigía está instalado y el lote quedó en una fase que avanza
sola, el vigía pide el tick siguiente en su próxima vuelta.

El tick consulta la cuota y el programa también cuando la huella no cambió,
antes de sondear el CI del candidato, y escribe el mismo evento. El evento no
cambia la huella ni el estado del carril. `pao-tren estado` lo muestra entre
sus diez últimos eventos. Si otro carril tiene ocupado el ledger más de 2 s,
el evento se pierde y el tick termina igual. Un paso que sale con error y una
huella ilegible no escriben evento: el error lo dice la línea del tick en
`stdout.log`.

### Vigía del lote en vuelo

Un LaunchAgent opcional ejecuta `pao-tren vigia --repo owner/project` cada
20 s para adelantar el próximo tick. Lee el ledger sin tomar los candados
del carril ni del programa. Mientras el lote espera CI, consulta el resultado
del candidato con el mismo lector que el tick. En `Corriendo` y
`Diagnosticando`, lee los registros de cada efecto de suite de Jale en
`ejecutando` sin abrir los candados de las corridas. Hay señal cuando todos
los registros del efecto tienen un `codigo.json` legible, sin cancelación
ni salida 75 con pendiente de Boat: la misma regla con que el tick decide
recoger una salida, también cuando el coordinador publicó `null` porque no
pudo ejecutar el lanzador. Si existe `completo.json`, se lee el
intento que indica. Una salida presente que no se puede leer termina la
vuelta con `lectura-fallida`. Si un coordinador muere sin dejar
`codigo.json`, el tick ordinario recupera la corrida. Tampoco hay señal
cuando una repetición de diagnóstico reutiliza la salida que otro lote dejó
en la caché de la base: el vigía sólo mira los registros del lote y esa
repetición la recoge el tick ordinario.

En `Congelado`, `Armado`, `Certificado` y `Promoviendo` el siguiente tick
avanza el lote sin esperar nada externo. Si no hay un tick vivo, porque agotó
su cadena o salió con error, el vigía pide el arranque sin leer GitHub ni los
registros de la suite (señal `paso`). La cuenta de tres arranques es por lote
y fase: un lote que espera en `Promoviendo` a que el gancho previo al
aterrizaje lo deje pasar recibe tres ticks de más y después sigue con la
cadencia de launchd. Si hay otro lote en `EsperandoCI`, `Corriendo` o
`Diagnosticando`, su señal va primero.

Un repositorio sin inscripción activa, en pausa, con una decisión pendiente o
sin lote en esas fases se omite en silencio.

El vigía deja trabajar al tick si launchd lo muestra en ejecución. Por la
misma señal puede pedir hasta tres arranques, separados por al menos 20 s.
La memoria queda en `pao-tren/vigia/<sha256-del-repo>.json` en el directorio
de estado. La cuenta se guarda, con su hora, justo antes de pedir el
arranque: si no se puede guardar, el vigía no arranca nada, y un arranque
que falla consume su lugar.

Cada vuelta da 15 s en total a `gh` y a la consulta a launchd; pasado ese
plazo no empieza ninguna lectura. Si la consulta a launchd termina dentro
del plazo, la cuenta se guarda aunque el plazo venza en ese momento; guardarla
no tiene límite propio, así que una vuelta puede pasar de 18 s con el disco
lento. Con la cuenta ya guardada, el arranque se pide siempre, con su propio
límite de 3 s. La caché
ETag puede añadir su espera fija de 1 s por operación, y un fallo al
escribirla no descarta la respuesta de CI ya leída.

```sh
python3 -I fleet/tren/instalar.py --repo owner/project --activo --vigia --cargar
python3 -I fleet/tren/instalar.py --repo owner/project --retirar
```

`--vigia` exige `--activo`. La guardia tiene su propia instalación (véase
«Guardia del tren»). Reinstalar con `--activo` deja el vigía ya
instalado. Para quitarlo, usa `--retirar`, que retira ambos agentes, y
vuelve a instalar el tick con `--activo --cargar` si quieres mantenerlo.
La línea JSON del vigía queda en `pao-tren/launchd/<label>.vigia/stdout.log`
en el directorio de estado.

`--resumen` instala además `local.pao.tren.resumen`, único para toda la
máquina: corre `pao-tren resumen --dia ayer --escribir` a las 06:10 locales
y al cargar, con logs en `pao-tren/launchd/local.pao.tren.resumen/`. No exige
`--activo`. Con `--retirar --resumen` también se retira esa unidad.

#### Entrega de evidencia y poda de checkouts

`pao-tren archivables --seco` muestra cantidades, tamaños y motivos de
retención. `instalar.py --archivables` prepara la pasada horaria, que
empieza en el primer intervalo tras cargarla. La instalación del paquete
carga también esta unidad.

- La evidencia de Hasito se queda en la máquina del tren al menos 24 h
  después del cierre del lote. Las carpetas sin dueño identificado y las
  rutas que todavía usa el tren se conservan. Esto incluye las
  cancelaciones de Hasito sin acuse y los recibos referenciados por
  snapshots del operador.
- Jale se conserva en su ubicación actual, incluidos su caché y los
  recibos a los que apuntan sus punteros.
- La pasada sólo poda checkouts del tren con al menos 24 h, sin referencias
  vivas a la ruta o al SHA y sin uso. Omite el repo entero si su almacén
  tiene una configuración que el tick rechazaría, objetos prestados
  (`alternates` o enlaces simbólicos dentro de `objects/`) o, cuando exige
  procedencia, no tiene una marca `pao-tren` válida.
- Antes de mover cada copia, y otra vez ya apartada, exige que una referencia
  del almacén alcance su commit. Lee el commit, los árboles y los blobs con
  Git, sin reemplazos, y recalcula sus identificadores. Compara nombres,
  bytes, ejecución y enlaces con el disco. Conserva ante archivos sueltos o
  ignorados, ausencias, carpetas extra, enlaces duros, archivos especiales y
  submódulos. También pregunta a Git, con el entorno con que se crean las
  copias, qué atributos rigen: con `eol=crlf`, `ident` o
  `working-tree-encoding` una copia nueva tendría otros bytes que el blob, y
  la que hay se conserva como no verificable. Cuentan los `.gitattributes`
  anidados, las macros y los atributos del usuario y del sistema.
- El registro de Git debe ser el de una copia nueva desacoplada, con
  `HEAD`, `ORIG_HEAD`, `commondir`, `gitdir`, `index` y `refs/` vacía. Sólo se
  admite un índice v2 SHA-1 íntegro, sin marcas ni conflictos, igual al árbol
  y con la caché `TREE` como única extensión opcional. Un reflog, un rebase
  detenido o cualquier dato desconocido conserva la copia.
- Una copia ocupada o con trabajo se queda en su sitio. La que pasa la
  revisión se mueve a `worktrees/.podando/<almacén>/<commit>/copia/`, y su
  ruta queda libre para otro tick. Un centinela `.git` junto a `copia/`
  evita que Git suelte su registro. Allí se repiten `lsof` y la revisión. Si
  todo coincide, `copia/` pasa a `borrando/` y se quita por nombre lo
  comprobado. Al final el registro se renombra a `podando-<nombre>` dentro
  del almacén, se comprueba otra vez junto con la referencia al commit, y
  sólo entonces sale y se borra. Tras un corte, la pasada siguiente
  comprueba lo que queda y termina.
- Una copia apartada no vuelve a su ruta. Si la segunda revisión encuentra
  algo, se queda en `copia/`, donde Git sigue funcionando: puedes ver los
  cambios y confirmarlos o copiarlos a otro sitio. Cada pasada la vuelve a
  mirar y la borra si ya cumple. Si no va a cumplir, por ejemplo porque
  hiciste un commit en ella, guarda lo que quieras (un commit necesita una
  rama u otra referencia) y borra la carpeta `<commit>/` entera. Si lo que
  cambió fue el registro ya reservado, en `borrando/` no queda copia que
  rescatar: el índice y el `HEAD` están en
  `<almacén>/worktrees/podando-<nombre>/`.
- `checkouts_saltados` da el motivo y la ruta de las copias con cambios, sin
  otra referencia o no verificables, de las que siguen apartadas y de las que
  están en almacenes sin configurar. Las retenidas en su sitio por edad, uso
  o referencias vivas sólo se cuentan por motivo en `checkouts`. Las
  cuarentenas de versiones anteriores y los apartados que la pasada no
  reconoce se informan y no se tocan.
- `pao-tren archivables` sale con 65 mientras quede algo apartado que no pudo
  terminar por tener trabajo o no poder verificarse. Antes hace todo lo demás
  e imprime el informe, con esas rutas en `apartados_retenidos`. Un apartado
  ocupado o con una referencia viva no cuenta. Si el ledger o `config.json` no
  se pueden leer (`estado_omitido`), todos los apartados que no llegó a mirar
  cuentan como retenidos y se quedan como están. Un repo omitido por candado
  ocupado no se mira en esa pasada. launchd repite la pasada igual a la hora
  siguiente.
- `--seco` revisa los apartados pendientes sin moverlos, sólo para informar de
  los retenidos y dar el mismo código. No estima cuántos se borrarían ni los
  suma en `borrar`.
- El tick sigue pudiendo podar, al pedir otro checkout, un registro cuyo
  `.git` ya faltaba antes de la pasada.
- Al final, con los candados de los repos libres, se buscan sólo paquetes
  `evidencia-*.tar` regulares, no vacíos, con un solo enlace dentro de
  `archivables/`. La compresión nunca recorre `hasito/` ni sigue enlaces.
  Se busca `zstd` en PATH y en `/opt/homebrew/bin`. Si falta se omite este
  paso. Los paquetes se procesan de uno en uno con prioridad baja (`nice`).
  Antes de cada paquete se comprueba que ningún repo tenga un tren sin
  terminar y que no hayan pasado 120 s. El que ya empezó termina.
- La pasada toma la carpeta entera por movimiento atómico al taller privado
  `comprimiendo/` y comprueba el uso antes y después. Asienta el `.zst`,
  nuevo o previo, lo relee y exige que al descomprimir coincidan SHA-256
  y tamaño. En macOS usa `F_FULLFSYNC` e invalida la caché antes de releer.
  En Linux, donde esta pasada no se instala, `POSIX_FADV_DONTNEED` es una
  petición y la relectura puede salir de memoria. Antes de quitar el original
  asienta el nombre y `.pao-tren-comprimidos.tsv` con suma y tamaño de ambos
  y ruta relativa. Omite rutas con tabulador o salto de línea. Si ya hay
  un `.pao-tren-comprimidos.tsv` con algo que no sea una fila completa de ese
  formato, es de otro: no se toca ni se comprime ese paquete. Si otro escribe
  en él mientras se publica, lo suyo se conserva y la razón es
  `archivo-en-uso`. Una escritura ajena entre la última comprobación del
  registro y el borrado no se detecta. Si otro escribe en el registro ya
  publicado, tras un corte en ese momento o si llegan dos escrituras
  seguidas, puede quedar en la entrega un `.pao-tren-comprimidos.tsv-<hex>`:
  la pasada no lo borra ni lo informa. Compáralo con el registro antes de
  quitarlo. Al primer
  desacuerdo conserva los archivos, para y lo informa en `compresion`.
  Para extraer un paquete usa `zstd -dc <paquete>.zst | tar -xf -`.
- Los logs de launchd de más de 64 MiB se renombran en su carpeta. En una
  pasada posterior se entregan cuando llevan más de una hora sin cambios
  y ningún proceso los tiene abiertos.

`archivables/` es el punto de entrega para un archivador externo. Cada
entrega es una carpeta en `archivables/<grupo>/<carpeta>/`, siempre dos
niveles: el grupo es `owner__nombre` para la evidencia de un repo y
`launchd` para los logs rotados. El archivador debe tomarla con un movimiento
atómico o comparar íntegramente lo copiado con el origen antes de borrarlo.
Si falta, debe reintentar. Puede pasar un rato en el taller, hasta la próxima
pasada tras un corte. Esta devuelve primero las entregas pendientes, incluso
sin `zstd` o con un tren activo. Si el nombre está ocupado añade el sufijo
`-devuelta-N` y acorta el nombre si no cabe. Una entrega que no puede volver
se queda en el taller, sale en `entregas_pendientes` con su ruta y no frena a
las demás. Sólo si contiene un `.tar` junto a su `.zst` se deja de comprimir
hasta que vuelva y se compruebe ese par.

Los movimientos de copias, registros y entregas nunca reemplazan un destino.
Si el sistema no ofrece el movimiento exclusivo, no se toca nada y se informa.

La garantía supone que sólo la pasada escribe en sus carpetas privadas, que
el disco respeta la sincronización y que `lsof` ve los descriptores abiertos.
Si falla la inspección se conserva la unidad. En los checkouts quedan fuera
los atributos extendidos, las fechas y los permisos que Git no guarda.

#### Compactar el ledger

Los formatos 3 y 4 conservan una fila por evento en `event_rows` y una sola
copia de cada payload exacto en `event_payloads`, compartida entre repos
y tipos de evento. Guardan los bytes comprimidos con zlib según SQLar.
Si comprimir no reduce el tamaño, guarda los bytes originales. La vista
`events` conserva las columnas `seq`, `repo`, `tipo`, `instante` y
`payload` y devuelve cada payload con su tipo original de SQLite
(`TEXT` o `BLOB`). La CLI de macOS, `/usr/bin/sqlite3`, puede leer la
vista. Otra `sqlite3` del PATH puede no traer `sqlar_uncompress`.
SQLar permite insertar eventos administrativos. Para confirmar una foto
operativa la conexión también debe acreditar la versión del escritor.
Los informes históricos conservan todos los ticks y sus secuencias.

Después de actualizar el programa, usa estas órdenes para convertir un
ledger del formato 1 o 2 al formato 4. Los formatos 3 y 4 ya tienen los
eventos comprimidos y admiten la actualización sin recodificar la historia.

La versión de escritor y la representación física se distinguen en
`user_version`. El primer escritor actualiza 1 y 11 a 21, 2 y 12 a 22,
y 3, 4 y 14 a 24.
La unidad identifica el formato físico. Los lectores actuales siguen leyendo
los formatos anteriores. Sólo la conversión explícita de fotos de tipo 1 o 2 a 24
sustituye las fotos enteras. La actualización crea en una transacción de
escritura el índice de eventos por repo, tipo y secuencia, y la tabla de
obligaciones por repo, tipo e identidad. Ambas vías instalan los disparadores
y marcan las promociones pendientes de importación antes de publicar la
versión, incluso si se compacta antes de abrir el primer tick. Crear el índice requiere recorrer
los eventos una vez y aumenta el espacio de la base.

Cada promoción histórica se interpreta una sola vez bajo el candado del
repo. Se contrasta el certificado con el intento, el último evento de la clave
y su resultado. Un intento en ejecución puede tener un resultado anterior.
Mientras falte prueba de terminación se conserva como incierto. Una lectura
que sólo estuvo en memoria antes de la caída carece de efecto durable.

```sh
pao-tren ledger compactar --seco
pao-tren ledger compactar
```

En seco se cuentan filas, payloads distintos y bytes lógicos de los
payloads originales, únicos y comprimidos. El ahorro estimado por
deduplicación excluye índices, metadatos y páginas de SQLite.
En seco no se toma ningún candado del programa, pero se lee el
ledger entero en una sola transacción de lectura, con el candado de
lectura de SQLite. Un tick que quiera confirmar mientras tanto espera,
como mucho su plazo de 30 s.

La conversión toma `ticks.lock` y `programa.lock` en exclusivo y el candado
exclusivo de SQLite. Si coincide con un tick o si SQLite está ocupado al tomar
el candado, usa el código 75 para indicar que se puede reintentar. El ledger
queda bloqueado durante toda la orden, no sólo durante la copia:

- los ticks y `archivables` se omiten;
- la vigía y la guardia registran una lectura fallida en las pasadas que
  coinciden, sin avisar ni actuar, y vuelven a leer en la pasada
  siguiente;
- el panel publica un documento de error, y el rack muestra «No se pudo
  leer: ledger» hasta la publicación siguiente;
- `ventanas` espera hasta 30 s por repo; si el plazo vence, anota la
  ventana fallida de ese repo, sigue con los demás y sale con 2;
- `resumen` sale con 2 y no escribe; no la corras cerca de las 06:10.

El tiempo de conversión depende del volumen y la compresión de los
payloads. Reserva en el volumen del ledger unas 3,5 veces su tamaño para
la copia de trabajo y sus journals. El temporal de `VACUUM` cae donde
SQLite lo pone (`SQLITE_TMPDIR` o `TMPDIR`) y ocupa del orden del
ledger convertido. La publicación es una transacción SQLite y deja
`auto_vacuum=INCREMENTAL`. Un segundo intento sobre un ledger convertido
devuelve `ya-compactado`. Una interrupción abrupta puede dejar un
directorio temporal `.compactar-ledger-*`, que puede retirarse al
terminar la orden, y un `ledger.sqlite3-journal` junto al original.
No borres ese journal: SQLite decide si lo necesita para recuperar el
original.

La actualización del escritor es irreversible. Los binarios anteriores
rechazan 21, 22 y 24 con `versión de ledger no soportada`. La decena 3, que
sólo sube `recuperar_main`, sí se baja: véase «Lectura y recuperación de main». Los disparadores
de SQLite exigen la función que registra la conexión de `Ledger` al iniciar o
confirmar efectos y al guardar una foto operativa, incluso sin tren ni efectos.
Así se protege también frente a conexiones abiertas antes del cambio. La
lectura y los eventos administrativos siguen disponibles. La comprobación
de compatibilidad presupone escritores de confianza con SQLite que expone
`pragma_function_list`.

### Instalar un paquete

Quien construye un paquete del tren lo instala con `instalar-paquete.sh`
cuando su PR tiene APTO y CI verde; la operación no instala.

```sh
fleet/tren/instalar-paquete.sh <SHA40> [--esperar-ci <PR>] [--repo owner/project ...]
```

El SHA ya debe estar descargado en el checkout instalado
(`~/.local/share/personal-agent-orchestration`). El guion comprueba que el
checkout esté limpio y que su HEAD sea ancestro del SHA. Con `--esperar-ci`
sondea `gh pr checks` del PR hasta que esté verde y exige que el head del PR
sea el SHA. Después espera un hueco sin coordinadores de Jale
(`ejecucion_jale.py`) ni esperas del pool de Boat
(`~/.local/state/boat-pool/espera/`). En el hueco toma `pao-tren candado`,
respalda `config.json` con `.bak-<fecha>-<sha7>`, hace `checkout --detach`
y corre `instalar.py --activo --vigia --cargar` por cada repo activo del
registro, o sólo por los `--repo` dados, que deben estar activos. Una
inscripción dudosa cuenta como no activa, igual que para el tick. El primero
lleva también `--resumen`. Dentro del candado repite el hueco y las
comprobaciones del checkout, porque otro paquete pudo instalarse mientras
este esperaba. Imprime `ANTES tren=<sha>` antes de mover el checkout y
termina con `INSTALADO tren=<sha> antes=<sha> a <ISO>` como última línea.

Salidas: 0 instalado; 75 sin hueco o candado ocupado al vencer el plazo, o
CI sin terminar al vencer el suyo; 1 CI rojo o PR con otro head; 2 uso o
comprobación previa fallida, sin cambios; 3 instalación a medias: el
checkout ya se movió o un `instalar.py` falló. La línea
`A_MEDIAS tren=<sha> antes=<sha> paso=<paso> faltan=<repos>` dice qué repos
quedaron sin reinstalar. Se repara volviendo a correr el guion con el mismo
SHA. Una vez actualizado el escritor del ledger, volver a un SHA incompatible
falla con `versión de ledger no soportada`. No reinstala el pool de Boat ni compara
`pool.py`: esa parte era de un paquete concreto y su instalación sigue siendo
la de `fleet/boat-pool/install.sh`.

Variables, todas con su valor real por omisión: `PAO_TREN_CHECKOUT`,
`PAO_TREN_ESPERA_POOL`, `PAO_TREN_PS` (el `ps` que busca coordinadores),
`PAO_TREN_REPO_PAO` (repo del PR), `PAO_TREN_PLAZO_HUECO_S` (5400),
`PAO_TREN_PLAZO_CI_S` (3600) y `PAO_TREN_SONDEO_S` (5). El estado sale de
`XDG_STATE_HOME` y el registro de `XDG_CONFIG_HOME`. Con ellas, una prueba
corre el guion contra un checkout y un estado temporales.

### Guardia del tren

El tren corre solo. La guardia no gasta nada mientras camina. Sólo cuando
queda detenido por una causa sin regla, despierta a un agente chico con un
playbook fijo. Si el agente no puede resolverlo, avisa a Felix con una
notificación de macOS.

```sh
pao-tren guardia [--repo owner/project ...] [--seco]
python3 -I fleet/tren/instalar.py --guardia --cargar
python3 -I fleet/tren/instalar.py --guardia --retirar
```

`--guardia` instala una sola unidad, `local.pao.tren.guardia`, cada 300 s. No
se combina con `--repo`, `--activo`, `--vigia`, `--resumen` ni `--ventanas`: falla con un
mensaje que los nombra. Recorre los repos de `config.json` con inscripción activa. Un
repo en sombra o sin inscripción se omite. Lee el ledger sin candado y no
toma el candado de ningún carril. Falla si `claude` no está en el `PATH` que
le daría a la unidad.

**Cuándo actúa.** Una pausa que `politica` no resuelve sola, o un PR retenido
por `infraestructura-reincidente`, y que lleva más de `guardia.minutos`
detenida (20 por defecto, contados desde el primer tick con esa pausa).
La pausa `manual` y `etapa-1` son de Felix y no cuentan: mientras dura una, la
guardia no juzga nada de ese repo, tampoco las retenciones, para no bloquearle un
`pao-tren pausa --levantar` con `decision-pendiente`. Una pausa con regla
automática que sigue ahí tras tres veces ese plazo es una regla sin efecto:
avisa sin despertar al agente.

**Tick parado.** Un tick largo que espera un efecto de suite puede pasar más
de 15 min sin escribir un snapshot, pero conserva el candado del repo. Con el
último snapshot de más de 15 min, la guardia prueba ese candado sin esperarlo:
si está tomado, el tick sigue vivo y no avisa; si lleva tomado más de 3 h sin
terminar, avisa «tick atorado»; si no está tomado, avisa «tick parado». Tras un
reposo de la máquina (un hueco de más de 10 min entre pasadas) no avisa por esa
causa, porque nadie corrió. El hueco se mide hasta el inicio de la pasada, no
hasta que le toca a cada repo: un agente lento en un repo no hace pasar por
reposo al siguiente. En los 34 huecos de más de 15 min de Jale en 7
días, 32 traen efectos en curso: antes avisaban los 34, ahora quedan 2.

Las 3 h son el valor por omisión de `guardia.tick_atorado_min` (180, entre
60 y 1440). El lanzador de Hasito espera dentro del tick la fila de Pueue y
la suite, que pueden pasar de 3 h sin estar atoradas: su repo sube el umbral.
El mismo umbral decide si el tick sigue vivo antes de ejecutar un juicio.

**Sólo avisos.** Con `guardia.solo_aviso: true` (por defecto `false`) la guardia
no lanza al agente ni ejecuta `pao-tren juicio` en ningún caso. Toda detención
que pasa el umbral se avisa, también las que tienen decisiones permitidas y los
juicios que esperaban el candado al encender la opción. Cada línea del JSONL
añade `utiles`, las decisiones admitidas en ese momento, y `habria_lanzado`, si
sin esta opción habría lanzado al agente.

**Avisos en T3 Code.** `guardia.hilos_t3` es una lista ordenada de ids de hilo
(vacía por defecto). Cada episodio que se avisa por macOS se entrega también a
uno de ellos con `~/.t3/bin/t3`, una sola vez y sólo mientras el tren siga
detenido por esa causa: la guardia relee el ledger antes de cada entrega. El
rechazo de un juicio cuya pausa ya no existe sale sólo por macOS. Una entrega
sin hilo libre se conserva mientras dure su episodio. El texto dice que es
automático y que no es respuesta ni autorización de Felix, y da repositorio,
causa, minutos detenido y lote.

`t3 thread send` contesta la pregunta pendiente del hilo si la hay. Por eso la
guardia lee el hilo justo antes y envía sólo con `activeRunId` nulo,
`pendingRequestCount` en 0 y sin archivar. Si falta un campo, la lectura falla o
la respuesta no tiene la forma esperada, no envía y lo intenta en la pasada
siguiente. El envío tiene un plazo de 3 s. Entre la lectura y la entrega queda
una ventana de segundos en la que el hilo podría abrir una pregunta. Si ocurre,
el evento lo registra con `contesto: true`.

Un envío sin confirmar queda incierto: antes de repetirlo, la guardia busca la
referencia del aviso entre los últimos 200 mensajes del hilo. Mientras no pueda
leerlo, o esos mensajes no alcancen hasta el momento del envío, no reenvía ni
cambia de hilo. A los 30 min del primer intento prueba también el segundo hilo
de la lista, y así sucesivamente, con las mismas comprobaciones. Un hilo donde
el envío falló va después de los que han fallado menos.

**El agente.** Por defecto `claude -p` con `claude-sonnet-5-5`, salida JSON y
herramientas de sólo lectura: `cat` de este playbook y del expediente, `tail -n 200`
y `cat` de los logs de `launchd` y de la guardia, `pao-tren estado --repo R`,
`pao-tren pausas` y `git log|show|diff|rev-parse` en los checkouts del repo. Quedan
fuera `estado --juicio` y `latencia`: la primera recorre la pausa entera en una
transacción y la segunda mantiene abierta una sobre todo el historial del repo
mientras calcula. Medido en el desk con el ledger sintético de 5 200 snapshots:
`estado --repo` tarda 114 ms en total, `pausas` 137 ms de transacción con una
ventana de un día y 216 ms con toda la historia, y `latencia` 2,7 s con la
transacción abierta, y crece con el historial. No lleva `sqlite3`:
con `-nonce` y un `.nonce` en el archivo el modo seguro se apaga y `.shell` ejecuta
cualquier cosa. Lo que necesita del ledger viaja en el expediente. Arranca con `--safe-mode` y `--setting-sources project`: no hereda el
`CLAUDE.md`, la memoria, los hooks, los plugins ni los permisos del usuario.
Sí hereda la ruta de autenticación: si los ajustes de usuario de Claude Code
(`$CLAUDE_CONFIG_DIR/settings.json`, o `~/.claude/settings.json`) traen
`apiKeyHelper` o `env.ANTHROPIC_BASE_URL`, la guardia pasa esas dos claves, y
ninguna otra, con `--settings`. Sin ellas el CLI sale con 1 en menos de un
segundo con «Not logged in», sin llegar a la API (SEN-9722). Una clave de API
en `env` no viaja. El comando de `apiKeyHelper` y la URL base sí viajan tal
cual en el argv: se ven en `ps` mientras corre el agente y en el JSON de
`pao-tren guardia --seco`. No deben llevar secretos embebidos, como una clave
literal en el comando o credenciales en la URL: el ayudante es un ejecutable
que obtiene la clave por su cuenta.
Cada lanzamiento tiene un tope de gasto, `guardia.presupuesto_usd` (1.5 por
defecto, `--max-budget-usd`). Puedes cambiar el comando con `guardia.agente`, una
lista de argumentos donde `{playbook}`, `{expediente}`, `{repo}` y `{causa}` se
sustituyen. El argv por defecto no se probó contra un `claude` real al
escribirlo: corre `pao-tren guardia --seco` y revisa el argv antes de cargarla.

**Qué acota al agente.** Con `--permission-mode dontAsk`, Claude Code aprueba
solo sus comandos de lectura (`cat`, `tail`, `git` de lectura) sobre cualquier
ruta: las reglas de `cat` y `tail` del argv no acotan nada (la de `tail` sólo fija
las 200 líneas). El agente puede
leer cualquier archivo del usuario. La defensa es otra: nada de su texto libre
sale del equipo. El `--motivo` del juicio lleva una plantilla fija (guardia,
modelo, causa, minutos, decisión y sección del playbook, más el PR si el caso
tiene uno: así dos retenciones a la vez no comparten motivo) y es lo único que el
ledger y el comentario del PR en GitHub reciben. La guardia valida y descarta el motivo
libre del agente. Los avisos usan mensajes fijos.
Tampoco puede escribir: se bloquean `--output` y `git diff --no-index`, y
`pao-tren panel` no está permitido porque escribe un cursor.

El agente propone: su última línea es `{"accion": "juicio"|"escalar", "motivo",
"comando"}`. La guardia ejecuta `pao-tren juicio` sólo si la decisión está en la
lista de la causa (`PERMITIDAS` en `guardia.py` y la línea «Permitidas» de cada
sección del playbook) y en las `admitidas` del expediente. Reconstruye el
comando y sólo conserva decisión y PR; el CLI revalida todo bajo el candado del
repo. Antes de ejecutarlo comprueba que el episodio siga siendo el mismo y que
el tick siga vivo. El comando no lleva `--pausa-id`, así que entre esa
revalidación y el registro otra pausa podría tomar el lugar de la vista. Lo
mitiga la propia revalidación, hecha justo antes de ejecutar; que el CLI
revalida pausa, tren y decisión bajo el candado del repo; y que una pausa de la
misma causa que toma el lugar es la misma situación. El id del tren cambia con
`absolver`, `expulsar` y `abortar`, pero no con `reanudar`: ahí no protege
`--tren` y la carrera sólo la cubren esas tres defensas. Una causa que el
playbook no lista no se resuelve: se avisa. `head-cambiado-en-tren` siempre
escala: desde U9 el dominio expulsa solo al PR con el head movido, y la pausa
sólo queda en `Promoviendo` (el push pudo empezar o cerrar el PR), sin base o con
otro miembro rechazado. Eso lo decide una persona y los precedentes del ledger
son anteriores a U9.
Una decisión entra a la lista sólo si el ledger tiene un juicio registrado con
esa decisión para esa causa. Si ninguna decisión permitida está admitida ahora,
no se lanza al agente: se avisa.

**Freno de bucle.** `absolver` crea un tren nuevo, así que contar por tren no
frena nada. La guardia cuenta sus propios `absolver` por candidato (el commit C,
o el conjunto de PR si C cambia) en su estado. Desde el segundo `absolver` sobre
el mismo candidato en 24 h escala sin despertar al agente.

**Topes.** Un intento por episodio. La guardia reintenta una vez si no pudo
lanzar el agente (`lanzamiento-agente`), si salió con error (`salida-agente`)
o si devolvió una `respuesta-invalida`. Al vencer el plazo mata al grupo,
guarda `plazo-agente` y avisa de inmediato. Un `error-agente` antiguo admite
reintento salvo que su detalle indique que venció el plazo. Si
el agente ya respondió (escaló, propuso algo fuera de la lista, o el juicio se
rechazó) y el aviso falla, la pasada siguiente repite el aviso, nunca al agente
ni el juicio. Nunca hay dos juicios por episodio. Tras un juicio ejecutado, o
con una decisión pendiente en el ledger, la pasada no lanza al agente ni juzga
otro caso del mismo repo: el otro caso espera a la pasada siguiente, sin contar
intento ni avisar. Lo mismo vale si el CLI responde `decision-pendiente`: el
episodio sigue abierto, sin intento gastado, y se reintenta el mismo juicio.
Antes de reintentarlo comprueba que nadie haya registrado otra decisión del repo
después de la propuesta: si la hay, descarta la propuesta y avisa. No
cuentan como ajenas las decisiones de la propia guardia: se reconocen por el
motivo exacto de sus juicios, que es una plantilla fija guardada en su estado, no
por texto libre. Un episodio con juicio pendiente cuyo caso desaparece (la pausa o la retención ya no
están) se cierra con una línea `guardia-escalo` de resultado `episodio-cambio` en
el JSONL y en el ledger; no queda abierto hasta la poda. Una pausa de Felix no es
una desaparición: mientras dura, los episodios pendientes quedan suspendidos, sin
cerrarse. Sólo una retención puede quedar así, porque el CLI no pausa un carril ya
pausado. Al levantarla vuelve la retención con la misma clave. El reintento llega a
la comprobación de decisión ajena (el `pausar` de Felix es posterior a la
propuesta), descarta la propuesta y avisa. Una pausa del tren que Felix resuelve antes
de pausar cambia de clave: su episodio se cierra sin aviso, porque decidió él. Si la pausa de Felix
aparece entre la lectura de la pasada y la revalidación, el juicio también espera.
Un episodio es una pausa por
su `pausa_id`, o un PR retenido por su recibo y el inicio de la retención. Hay un
máximo de `guardia.max_diario` lanzamientos por repo y por día local (8 por
defecto). Al llegar, avisa una vez y no lanza más ese día. El agente tiene
`guardia.plazo_agente_s` (900 por defecto).

**Después del juicio.** Si `pao-tren juicio` sale con 75 (candado ocupado, nada
registrado), la pasada siguiente reintenta sólo el juicio con el mismo argv
mientras el episodio siga vigente; tras 3 intentos avisa. Con el juicio
registrado, cada pasada comprueba que el tick lo aplicó (`aplicada`). La
verificación sólo acepta su propio juicio: lo busca por id y, sin id, por el
`motivo` exacto de su argv (la plantilla lleva causa y minutos), nunca por
prefijo ni por el último del repo. Tras un reposo de la máquina el plazo de 15
min empieza de nuevo, pero la búsqueda sigue acotada por el instante real del
lanzamiento. Si el tick lo rechazó, o no lo aplicó en 15 min, avisa. Si el tick se para mientras el agente
trabajaba, avisa en el acto y no ejecuta el juicio.

**Diagnóstico del agente.** El ledger registra el código de salida cuando lo hay
y la fase observada (lanzamiento, proceso, plazo o respuesta). La duración no
indica si el proceso llegó a deliberar. Sólo el estado y el JSONL locales
guardan los indicadores de recorte y una frase de una lista fija reconocida en
los primeros 8 KiB de stderr, o `no clasificado` si el texto es desconocido.
Si stdout es un objeto JSON con `is_error: true`, la guardia clasifica
`result` por separado. Si supera 8 KiB en UTF-8, registra `result_truncado`
en privado y deja el diagnóstico indeterminado. Guarda la categoría en
`error_cli` aunque haya ruido en stderr. El campo local `diagnostico_cli`
distingue ausencia del ejecutable, fallo de lanzamiento, plazo del supervisor,
salida 1 sin explicación, indicios de cuota, tasa o presupuesto y fallos de
autenticación (`not logged in`, `authentication required`, token OAuth vencido
o revocado, `apiKeyHelper`, `unable to connect to api`). Señales
contradictorias o canales recortados dejan el diagnóstico de la salida
indeterminado. Las frases son indicios. Para atribuir un fallo al proveedor
hace falta evidencia independiente de la respuesta y de su significado.
La guardia drena ambos canales hasta el cierre o el plazo. Rechaza stdout
mayor de 1 MiB o con UTF-8 inválido, aunque incluya una propuesta válida.

**Salud de la consulta.** Para probar el contrato con dobles en el host de
pruebas, usar `python3 -I -m unittest discover -s fleet/tren/tests -p 'test*guardia.py' -v`.
La sonda crea dos fotos en memoria de un PR retenido tras dos relegaciones y
una entrega correctiva posterior a la última relegación. La racha pertenece
al PR y puede ser anterior al recibo. Antes de consultar comprueba el tick,
los vínculos, la cronología y la autorización de reanudar ese PR. Una pausa,
decisión pendiente o evidencia incompleta bloquean la consulta.
La sonda exige una única propuesta JSON final, admite narrativa previa y
bloques Markdown y descarta el comando y el resumen. Rechaza propuestas
múltiples, claves duplicadas y texto posterior. También rechaza números no
finitos y sustitutos Unicode aislados en cualquier clave o valor del
envoltorio o la propuesta. Cada JSON admite hasta 128 niveles de objetos y
listas, incluida la raíz. El servicio conserva la búsqueda de la última
línea que empieza con `{`. El éxito exige que la segunda
foto confirme la decisión. Un head nuevo con el recibo antiguo rechazado
demuestra cambio de episodio. Si falta ese recibo, la evidencia es insuficiente.
La sonda también comprueba secuencia y origen como defensa ante datos
incoherentes. Estas comprobaciones adicionales no cambian la política del servicio.

Una **consulta real** requiere autorización y aislamiento externo previo.
Ejecutar `python3 -I -B /sonda/salud_guardia.py --comprobar` desde un directorio
desechable dentro de ese entorno. Montar sólo la sonda, sus módulos y el CLI
verificado con sus dependencias. Usar un PATH controlado, directorios de usuario
y estado desechables, sin checkouts, ledger, comandos operativos, notificaciones,
sockets de control ni acceso a archivos reales. Las políticas y los hooks
administrados pueden seguir activos en modo seguro. Omitir la consulta si no
puede garantizarse la separación.

La sonda selecciona la primera entrada presente del PATH de confianza una
sola vez. Si carece de permiso de ejecución o falta su intérprete, informa
`lanzamiento` sin probar otra ruta. Sólo informa `ausente` si no encuentra
ninguna entrada. Con código cero, dos indicios distintos en stderr o el
recorte de ese canal dejan el resultado `indeterminado` aunque la versión
o la propuesta sean válidas. En la fase de versión esto evita la consulta.
El ruido sin clasificar y una frase aislada no invalidan el positivo ni
acreditan una causa como el agotamiento de cuota. Cada
invocación usa un directorio de trabajo vacío y otro de estado independiente.
Sólo recibe HOME y TMPDIR desechables y PATH limitado a `/usr/bin:/bin`.
Tampoco recibe `--settings`: no hereda la ruta de autenticación del anfitrión
aunque el HOME de quien la lanza la tenga.
El positivo requiere que el entorno aislado ya proporcione una identidad
autorizada compatible con esas restricciones. La guardia operativa conserva
su entorno y sus herramientas.

Primero comprobar sin identidad ni red. Registrar la salida observada sin
presuponer el código. Para el positivo permitir sólo la conexión necesaria al
proveedor y una identidad ya autorizada. La sonda verifica la versión en 10 s
y hace como máximo una consulta con los valores predeterminados de la guardia
(900 s, 1,50 USD), entrada cerrada y `--tools ""`. Emite sólo indicadores,
versión y duración. Sale con 0 sólo para `vigente`, con 1 ante fallo o
escalada y con 2 ante argumentos incorrectos.

**Salud en el entorno del servicio.** `--comprobar --servicio` hace la misma
consulta sin herramientas, pero hereda el entorno del proceso en vez de
aislarlo: se lanza con las `EnvironmentVariables` de la unidad de la guardia,
por ejemplo `env -i HOME=… PATH=… XDG_…=… python3 -I -B salud_guardia.py
--comprobar --servicio`. Así prueba la identidad y la ruta de autenticación
del servicio, que pasa con `--settings` igual que en la guardia. Sigue con `--tools ""`, fotos en memoria y un directorio de
trabajo vacío: no puede juzgar, promover ni tocar colas. Cada corrida gasta una
consulta real.

El resultado acredita únicamente el contexto ensayado. Para confirmar la
recuperación del servicio hay que observar la misma versión, identidad,
configuración y perfil operativo con Bash bajo aislamiento equivalente,
con archivos sintéticos de lectura y sin facultad de actuar. Esa comparación
queda fuera de la sonda. Un fallo actual tampoco explica por sí solo salidas
históricas sin evidencia de los canales.

**Seguimiento.** En el JSON de versión 1, `cerrado` marca el fin de la actuación.
El bloqueo conserva su propio `seguimiento` (abierto, relegado o resuelto),
origen (`desde` y secuencia `origen`), detección, último `avance`, `proxima`
comprobación y última `observacion` por secuencia e instante. La comprobación
se programa a 300 segundos de la detección o del avance. Consultar sin cambios
deja ese plazo intacto. La guardia recupera episodios antiguos con la racha
guardada. Si falta una foto verificable, deja constancia en `sin_evidencia`.
Para un tick antiguo sin racha exige una foto viva posterior al segundo
de la clave, a la última observación de la parada y al aviso confirmado.
El tick guarda su hora de inicio. Leer una foto demorada no mueve ese límite.
Al migrar busca la primera actuación
acreditada y la entrega confirmada por repo, clave y causa en las últimas
4096 secuencias desde el último evento del repo y el último MiB de su JSONL.
La verificación de un juicio podía confirmar el aviso antes de leer los casos.
Si esa lectura fallaba, la última pasada completa y la última consulta quedaban
atrás. Para aceptar una entrega posterior a ambas, el registro debe coincidir
con el resultado y los minutos desde la ejecución del juicio (cero si sólo
consta el lanzamiento), sin modelo ni tiempo de agente. Los vencimientos
exigen además que haya transcurrido el plazo, incluido cualquier reinicio
por reposo. La entrega debe estar entre el inicio del juicio y el reloj actual.
Basta una fuente confirmada, incluso el JSONL si falló la escritura al ledger.
Dos fechas plausibles distintas dejan el historial incierto. La verificación
no acredita la detección y la última consulta no inicia otro plazo.

La guardia lee el reloj al reservar el aviso (`reservado_en`) y de nuevo al
confirmar la entrega (`avisado_en`). Al liberar el carril descarta los avisos
de bloqueo pendientes. Los rechazos de juicio se comunican por separado.
Un fallo de lanzamiento admite hasta cinco intentos, uno por pasada. Un plazo
vencido o una reserva interrumpida dejan la entrega incierta e impiden repetir
el envío, también al alcanzar el tope diario. La guardia guarda la propuesta
antes de revalidarla. Si pierde la respuesta, marca el resultado incierto.

Sólo una foto operativa posterior acredita la recuperación. Durante una pausa
manual se verifican los juicios y se conserva el bloqueo. Al liberar el carril
por relegación se contrastan efecto y evento `lote-relegado` del mismo paso,
tren, base, causa, PR y recibos. Cada recibo sigue pendiente hasta su desenlace
terminal o su regreso en otro tren. Puede regresar en la misma base cuando
no queda otro trabajo disponible. Si todos fueron rechazados, el evento debe
traer la lista vacía y la foto debe acreditar cada rechazo. Una expulsión
terminal puede remitir al lote relegado de un head anterior del mismo PR.
La reconciliación comparte hasta 100 fotos
por repo y pasada, incluidas las compactas, y continúa desde el cursor guardado.
Se conservan bloqueos abiertos y verificaciones pendientes. Los sondeos sin
actuación no generan eventos.

**Estado.** `pao-tren/guardia/<repo>.json` en el directorio de estado, con
episodios (intentos, resultado, si se avisó), la cuenta diaria, las absoluciones
de las últimas 48 h y un caché de las rachas de pausa y retención. Con ese caché
la guardia sólo lee los snapshots nuevos para prolongar una racha vigente.
El ledger no está en WAL y el tick espera hasta 30 s
para escribir, así que la guardia nunca retiene una lectura tanto tiempo: lee la
racha en tramos de 100 snapshots, cada uno en su transacción, hasta el origen
real de la pausa (el mismo que `Ledger.origen_pausa`, sin tope), y interpreta el
JSON fuera de la transacción. Medido en el desk con un ledger sintético de 5 200
snapshots de unos 108 KB y 1 761 efectos (513 MB): la primera pasada sobre una
pausa de esos 5 200 snapshots hace 55 transacciones; la más larga dura 56 ms (69 ms
en la pasada completa, que repite el recorrido) y todas suman 0,66 s. El resto de esa primera pasada,
unos 19 s en un desk con carga, es CPU sin transacción abierta. Con el caché la
pasada siguiente hace 3 transacciones de 27 ms como máximo. Se escribe de forma atómica. Una pasada repetida no
relanza ni repite avisos. El intento se guarda antes de lanzar al agente y el
juicio se anota antes de ejecutarse, así que una muerte a medias no lo repite.
`pao-tren/guardia/<repo>.jsonl` lleva una línea por actuación y
`pao-tren/guardia/expedientes/` los expedientes que recibió el agente (el nombre
lleva un hash de la clave completa del caso y el número de intento, así que dos
retenciones no escriben el mismo archivo). Al final
de cada pasada se podan las líneas y los expedientes de más de 14 días.

**Eventos.** Cada actuación deja un evento `guardia-actuo` (juicio ejecutado o
aplicado) o `guardia-escalo` (aviso o reintento) en el ledger, con causa,
modelo, duración y resultado, sin el texto libre del agente. Se escriben sin el
candado del repo, con un plazo de 2 s, como `cadena-cortada`. Los cambios de
estado de una entrega a T3 dejan `guardia-t3` con el hilo, la referencia y el
estado (`ocupado`, `incierto` o `entregado`). Si el ledger no los
acepta, la línea del JSONL queda con `en_ledger: false`.

`--seco` imprime el plan de cada repo (casos, acción y el argv del agente) sin
lanzar al agente, avisar ni escribir estado. Los avisos usan `osascript` con el
mensaje como argumento.

### Instalar una versión nueva

Todos los carriles corren el mismo programa instalado. Si el tren usa Boat,
actualiza el checkout y copia el pool nuevo bajo el mismo candado del
programa. Antes de ejecutar el comando, asigna a `checkout` la ruta
absoluta del checkout instalado y a `sha` el SHA ya descargado.

```sh
pao-tren candado -- sh -c '
  git -C "$1" merge --ff-only "$2" &&
  "$1/fleet/boat-pool/install.sh"
' sh "$checkout" "$sha"
```

El tren está enlazado al checkout. Al completar la instalación, el pool
nuevo está disponible para el siguiente tick. El instalador recarga
`vigilar`, que funciona con sus propios candados.

En una instalación del tren sin Boat, usa el comando de avance del checkout.

```sh
pao-tren candado -- git -C <checkout instalado> merge --ff-only <sha>
```

**Gancho del candado.** Un gancho de Git rechaza un `git pull` o un `git merge`
en el checkout instalado cuando nadie tiene el candado del programa. Se instala
una vez, desde el checkout:

```sh
python3 -I fleet/tren/instalar.py --gancho
```

`--gancho --retirar` lo quita. El instalador deja una copia en `.git/hooks`, así
que el gancho sigue activo si vuelves a una versión que no lo trae. Si una
versión nueva lo cambia, repite el comando. Se detiene con 2 y no toca nada si ya
hay otro gancho `reference-transaction`, si `core.hooksPath` manda los ganchos a
otro directorio o si Git es anterior a 2.51. Con Git 2.43, un `git pull --rebase`
con divergencia se rechaza cuando ya cambió archivos. Si el equipo tiene varios
Git, todos los que actualicen el checkout deben cumplir ese mínimo.

- El rechazo llega antes de que Git cambie archivos o ramas, y su mensaje trae
  el comando correcto. `git pull` se rechaza aunque no haya nada que traer. Si
  no puede saber si el candado está tomado, también rechaza y dice por qué.
- Sólo actúa en el checkout al que enlaza `~/.local/bin/pao-tren`. `git fetch`,
  las demás copias de trabajo y un clon que ya no es el instalado siguen igual.
- El gancho comprueba que alguien tenga el candado, no que sea quien actualiza.
- `git reset`, `git checkout` y `git rebase` pasan sin comprobación. Para volver
  a la versión anterior, toma el candado tú:
  `pao-tren candado -- git -C <checkout instalado> reset --keep <sha anterior>`.
- Si `pao update` no puede usar `pao-tren candado`, intenta avanzar sin él. Con
  el gancho, ese avance se rechaza y el checkout se queda en su versión.

Si una actualización se corta a la mitad, el checkout puede quedar con archivos
de dos versiones y la rama en la anterior. Comprueba que ningún proceso de Git
siga vivo en él y quita `.git/index.lock` si quedó. Después corre, bajo el
candado, `git reset --hard` y otra vez el `merge --ff-only`. `reset --hard`
descarta cambios locales, así que mira antes `git status`.

**Convive o exclusiva.** Cada PR que cambia el motor (cualquier archivo de este
directorio, salvo `tests/`, `convive/` y este README) dice si su versión puede
convivir con un tick de la anterior.

- **Convive:** el PR añade un archivo `convive/<tema>.md` con una frase que
  dice por qué.
- **Exclusiva:** todo lo demás. Un PR sin ese archivo cuenta como exclusivo.

Es exclusivo un cambio de formato del ledger, de los tipos o campos guardados,
del significado de un campo o de lo que el tick acuerda con sus coordinadores.
Parte de eso no depende de la declaración. La instalación es exclusiva, diga lo
que diga el PR, si algún commit entre la versión instalada y la nueva cambia
cualquier línea de lo siguiente, aunque otro lo deshaga después:

- `dominio.py`, que define los tipos guardados, u `operativo.py`, que elige qué
  campos de un resultado se guardan;
- un módulo que, en cualquiera de las dos versiones, contiene una orden SQL de
  escritura o ejecuta algo que no es una lectura escrita a la vista. Si la orden se
  arma por partes o llega de otro archivo, cuenta como escritura. También cuenta
  un archivo que no se puede analizar, como `guardia-playbook.md`, que lee el agente
  de la guardia.

El resto no se ve en el código. El PR que se declara «convive» copia estas tres
preguntas, y quien lo revisa contesta cada una:

1. ¿Cambia el contenido de un evento u otro dato que este código entrega a otro
   módulo para guardarlo?
2. ¿Cambia el significado de un campo guardado, aunque sólo cambie quien lo lee?
3. ¿Cambia algo de lo que el tick y sus coordinadores se pasan: archivos,
   argumentos, descriptores, variables de entorno, señales o códigos de salida?

Con un «sí», o sin respuesta, el PR es exclusivo.

También es siempre exclusivo un cambio en `fleet/boat-pool`, salvo sus `tests/` y
su documentación. Su instalador sustituye el paquete activo, y con eso niega la
renovación de un arriendo del anterior aunque el código sea el mismo. Por eso una
instalación que corre `install.sh` va sin `--version`. Si el tramo no cambia el
pool, basta con avanzar el checkout.

`pao-tren candado --version <sha> -- <comando>` revisa cada commit de la línea
principal entre la versión instalada y `<sha>`, y pone en `exclusiva` el motivo,
o `null` si todos conviven. En `main`, cada PR es un commit. El head de un PR
todavía son varios: cada uno que toque el motor añade su propia declaración, o la
instalación es exclusiva. Volver atrás, o avanzar desde una versión que no está
en esa línea, es siempre exclusivo. Una instalación exclusiva no corre con ticks
vivos. Una que convive sólo espera a que terminen de cargar.

Hay dos candados en el directorio de estado. Cada proceso `pao-tren tick`,
activo o `--seco` y de cualquier carril, los toma compartidos al arrancar:

- `ticks.lock` lo conserva hasta salir: mientras corre sus ticks, mientras
  espera el CI y mientras espera una suite.
- `programa.lock` lo suelta en cuanto carga todos sus módulos. Desde ahí no
  carga nada más del checkout. Entre ticks compara fechas y tamaños de sus
  archivos: si cambiaron, deja de encadenar y el siguiente disparo de launchd
  corre con el programa nuevo. Un tick `--seco` carga sobre la marcha y lo
  conserva hasta salir.

Los coordinadores de Jale y Hasito pueden sobrevivir al tick y corren sin
candado. El tick lee su código al cargar, lo copia en la carpeta de cada
corrida y lanza esa copia, así que no dependen del checkout.

`candado` toma los dos en exclusiva, sin esperar, y corre el comando. Empieza
por `programa.lock`, y con `--version` compara entonces la versión instalada, que
ya no puede cambiar: si convive, no toma `ticks.lock`. Después
los conserva 5 s más, los suelta y sale con el código del comando. Su
última línea es `{"candado": "tomado", "codigo": N}`. Si alguno está tomado,
sale con 75 y `{"candado": "ocupado"}` sin correr el comando; `exclusiva` falta
si el ocupado era `programa.lock`. No crea el
ledger: sin él sale con 2. Las órdenes que reescriben el ledger, como
`ledger compactar`, toman siempre los dos.

Un proceso de tick que arranca mientras alguien instala escribe
`{"omitido": "instalacion-en-curso"}` y sale con 0. No abre el ledger, no
observa, no encadena y no espera el CI. Esa línea en `stdout.log` no es un
tick; el siguiente disparo de launchd corre con el programa nuevo. Un tick
activo sin inscripción activa, o con el registro de inscritos ilegible,
responde su error de siempre y sale con 2. Un proceso que arranca a media
instalación pudo cargar módulos de dos versiones; los 5 s de más cubren su
arranque, porque prueba el candado en cuanto termina de cargar.

Cuándo sale 75:

- Con un tren en `EsperandoCI`, el tick sondea el CI hasta 100 s desde el
  arranque. Si cierra el lote, espera sus candados hasta el segundo 110
  como máximo. Reintenta cada pocos segundos hasta caer en el hueco:
  `until pao-tren candado -- <comando>; [ $? -ne 75 ]; do sleep 2; done`.
- Un tick activo impide una instalación exclusiva mientras vive. Una que
  convive sólo espera su carga. Los coordinadores siguen entre ticks. Si la cola
  del host de pruebas está en pausa o retenida, la suite no termina sola.

Límites conocidos:

- Sólo queda cubierta una instalación hecha con `candado`.
- `estado`, `entregar`, `juicio`, `pausa` y los comandos de medición no toman
  el candado del programa.
- Un proceso que tarda más de 5 s en cargar a media instalación no queda
  cubierto.
- Sin directorio de estado no hay candado: el primer tick de una máquina, que
  lo crea, corre sin él.
- Si `pao-tren candado` muere por una señal, su comando hijo sigue sin el
  candado.
- Un proceso que arranca a media instalación puede fallar al importar un
  módulo de cabecera y salir con 1 antes de llegar al candado. No abre el
  ledger, y el siguiente disparo de launchd corre normal.

## Aterrizaje (U2, sólo ejecutor explícito)

`git_ops.GitTren(remoto, ruta=None)` usa un bare propio bajo `pao-tren/git/`
o en la ruta indicada. `armar(B, [(pr, head), ...])` trae las refs de PR y
comprueba sus heads; usa `merge-tree --write-tree` y `commit-tree` sin índice
ni checkout. Requiere git >=2.38, con error tipado si falta. Un conflicto
devuelve `ConflictoCadena(pr, archivos)`. El tren rearma el prefijo, devuelve el
resto a la fila sin liberar particiones de CI y avisa al PR en conflicto. Si el
prefijo deja de estar activo, el PR recupera su lugar FIFO. Sobre la misma base,
los recibos del prefijo viajan en otro lote. Si el conflicto fue con `main`, el
PR espera otro `main` u otro head.
El SHA es reproducible con las mismas entradas y versión de git: identidad
y mensaje fijos, sin firma ni configuración global/sistema al construir.
La identidad de autor y committer es `PAO Tren <tren@example.invalid>`. La
clave opcional `identidad_commits` del repo, con `nombre` y `email`, la
sustituye. Sirve cuando el deploy de `main` verifica al autor del commit y
bloquea una cuenta que GitHub no conoce. Una identidad inválida falla al leer
la configuración. Los candidatos ya armados conservan la identidad con la que
se construyeron.
La clave opcional `refs_origen` del repo, booleana y apagada por defecto, sirve
a un repo cuyas pruebas leen `origin/main` o un commit que sólo alcanza un tag.
Con `true`, `armar` trae los tags del remoto al bare y fija
`refs/remotes/origin/main` en B. La copia de la suite ve así `origin/main` y los
tags. `origin/main` vale B, la base del lote, no la punta de `main`. No trae
otras ramas. Un fallo de ese fetch es un `ErrorGit` de armado, sin PR. Un valor
no booleano falla al leer la configuración. Sin la clave, el bare sólo guarda
`refs/tren/candidatos/*`.
La fecha de cada merge es el máximo timestamp de committer de B y todos los
heads, más su posición (1..N), en UTC. Sale de los objetos, nunca del reloj.
Fetch/push conservan la configuración del usuario para credenciales.
El bare sólo admite las claves y valores de configuración local que escribe
`git init --bare` (incluidos sus probes de filesystem); una clave ajena,
duplicada o `info/attributes` produce error tipado antes del fetch. Los
includes locales se rechazan sin seguirlos. Cada C queda anclado en
`refs/tren/candidatos/<C>` y el fetch desactiva el mantenimiento automático.

`efectos.ejecutar` implementa `armar-candidato`, `solicitar-ci` y `promover`
para una instantánea guardada. Publicar crea `tren/<id>` con lease vacío;
repetir con el mismo C converge, otro C produce `RamaOcupada`, ligada al tren,
ref y C esperado; el reductor pausa `rama-tren-ocupada`. Esto solicita CI sin
declararlo verde. No abre PR ni corre suite. Devuelve
`Ejecucion(observacion, completo)`: sólo `completo=True` permite confirmar el
outbox al guardar la observación. Una promoción `Incierto` queda pendiente
de conciliación. Los demás errores de armado o publicación
quedan tipados en `EfectoFallido.resultado`, sin confirmar outbox.
El tick activo serializa el ejecutor con el candado del carril.
El reductor incorpora el candidato o la pausa por conflicto/rama ocupada aun
con admisión retenida; ésta bloquea solicitar CI o promover, sin perder el
resultado completado al confirmar el outbox.

`Certificado` añade B con default vacío para leer eventos U1; uno antiguo sin
base pausa `certificado-sin-base`. Antes de pasar a `Promoviendo` se revalida
la admisión de cada miembro; un head cambiado sale del lote (ver «Head cambiado
en vuelo»), y
una evidencia que ya no admite retiene el certificado sin emitir promoción.
Promover verifica árbol y ancestros antes
de un único push a main con `--force-with-lease=refs/heads/main:<B40>`, sin
hooks, tags ni submódulos. Siempre reconcilia leyendo el remoto después del
push, también tras un fallo de transporte. `main == C` exige árbol igual al
certificado y cada head ancestro de C. `Observacion.main` lleva ese resultado
ligado a B, C, tren e intento; `Observacion.base` sigue siendo la base para
congelar lotes, no evidencia de promoción.

El escritor registra la posibilidad de transporte antes de invocar Git.
Cada operación tiene un identificador propio bajo la clave estable del intento.
Después de confirmar vuelve a comprobar la operación, el intento en ejecución,
la preparación, el vencimiento del gancho, la ventana y la configuración de
gancho y permisos que el tick tiene en memoria. Los cambios en disco se
observan al cargar configuración. En las lecturas del PR y su refresco se
contrasta el nombre del repositorio de destino y, cuando se aportan, sus
identificadores `id` y `node_id` entre respuestas y recibos. La ausencia de un
identificador opcional no contradice otro presente. El origen puede ser un fork.
Git hereda el descriptor del candado del repo. El cierre del último descriptor
libera el carril, incluso si el proceso del tick muere primero. Para un origen
local por ruta absoluta se limita Git al protocolo de archivos. Tras una caída
en esa frontera, readquirir el candado acredita el fin del escritor local.

La respuesta porcelain de rechazo sólo vale para la ref e intento exactos.
Una desconexión ambigua o una marca de posible envío remoto sin respuesta
impiden repetir el envío y cancelar la preparación, aunque main siga en B.
El tick sigue conciliando. Si se acredita C o un sucesor que lo contiene,
confirma el éxito. Otro actor puede haber incorporado C incluso si el servidor
rechazó el envío del tren. Una negativa de ascendencia sólo demuestra
divergencia con historia completa. Si la copia es superficial o Git no puede
comprobarlo, se conservan el intento, la preparación y las decisiones pendientes
hasta poder verificar la llegada o la divergencia. El tick no profundiza la
copia automáticamente.

Sin prueba de llegada ni terminación se requiere que el
responsable autorizado del repositorio concilie con el proveedor. El tick
carece de una orden para dar por terminado un transporte remoto incierto.
Ni un juicio ni el paso del tiempo otorgan esa facultad.

Un intento en ejecución que deja una versión previa sin exclusión heredada,
por ejemplo un envío en vuelo cuando el checkout avanza y el diario migra, se
importa como incierto con origen `version-previa`. Esa versión ejecutaba Git
dentro de su tick, con el candado del repo tomado y sin pasarlo a Git. Por eso,
con el candado readquirido, el tick busca entre los procesos vivos cualquiera que
nombre el remoto, el git-dir del ejecutor junto a `push`, o C. Si encuentra uno,
o no puede leer la lista de procesos, el intento sigue retenido sin segundo
envío. `estado` lo muestra en `envios_retenidos` con el motivo
`emisor-previo-activo` o `emisor-previo-no-verificable`. Si no queda ninguno y
main sigue en B, el intento concluye como no llegado. Se escribe el evento
`envio-previo-no-llegado` una sola vez, y el lote se rearma por la vía ordinaria,
con otra generación, otro candidato y otro certificado, sin reutilizar C. Si
C ya llegó, se reconoce una vez como cualquier llegada. Un servidor remoto que
aplicara la actualización después del fin de los procesos locales chocaría con
la concesión del siguiente envío, y su llegada se leería como escritor externo.
Para escalar el caso, conservar la clave del efecto, la operación si existe,
el repositorio, la ref, B y C. Pedir al proveedor el resultado definitivo
de esa actualización y la evidencia de recepción y término. Si C llegó,
el tick verifica el árbol y la ascendencia antes de reconocerla una vez.
Si el proveedor acredita un rechazo sin que lo haya registrado el tren,
conservar la evidencia y solicitar una intervención autorizada específica.
No editar la base ni forzar otra publicación para desbloquear el carril.

Con `recuperar_main` activo, si falta C en el bare privado del tren, la
verificación puede traerlo de main o de la publicación de CI del certificado,
incluido el número de solicitud. Se comprueban el SHA, el árbol y la ascendencia
de B y de cada head. La descarga comparte el presupuesto y la espera de lectura.
No se sustituye el almacén ni se usa el checkout del operador.

La marca y la procedencia del bare sólo rigen con `recuperar_main`. Con la
opción apagada el bare se prepara y se usa como en N, sin marca ni retención
por procedencia.

Al crear el bare en una ruta ausente, el tren deja una marca local ligada al
remoto, ruta, dispositivo e inodo. Antes de escribir vuelve a comprobar la
identidad de la copia validada. Una rama local, incluso empaquetada, o una
marca de otra copia impiden usarla.

En una copia anterior sin marca se comprueban la ruta del remoto, los merges
anclados en `refs/tren/candidatos/<C>` y el rastro de su uso por N.
`FETCH_HEAD` debe ser el de un fetch de N: una sola línea del remoto con el
head de un PR por su ref, de cualquier PR, o un objeto por su SHA, como dejan
el armado, el lector del observador y el gancho; o vacío tras un fetch
fallido. Si el productor usó `refs_origen`, se exige además una base del tren
en `origin/main`, y vale también la coincidencia exacta de las etiquetas con
el fetch del origen, incluso si tienen otra raíz o la lista está vacía.
Cuenta el rastro del productor aunque hoy haya cambiado la opción. Descargar
C y fijar su ref no acredita la copia: un `FETCH_HEAD` con un C anclado no
es de N. Una copia que sólo usó la admisión de N, sin candidatos anclados,
también es de N: el lector del observador la prepara y trae la base y el
head de los PR antes de armar. Se acredita si no tiene más refs que las del
operador, ni `origin/main` ni etiquetas, y su `FETCH_HEAD` es el de un fetch
de N o no existe. Si queda un checkout por SHA en el
directorio de ese almacén, su `.git` debe apuntar a un registro del bare
con el mismo HEAD, el vínculo de vuelta y el directorio común correctos.
Un checkout ya podado o un adaptador con otro árbol, como Jale, no exige
ese registro. Antes de reemplazar `FETCH_HEAD` por
primera vez se vincula la copia histórica comprobada con la misma marca local.

Se presupone que los escritores respetan el candado del carril. Una réplica
sin marca idéntica en todos esos rastros es indistinguible del original.
Si faltan pruebas, por ejemplo con una ref que N no escribe o un C anclado
en `FETCH_HEAD`, el tren retiene el uso del bare con la salida «apartar el
bare sin procedencia y solicitar releer-main». Con el carril detenido, el operador debe
verificar la procedencia y preservar aparte la copia ambigua antes de dejar
libre la ruta para regenerarla; `releer-main` regenera entonces el bare. No fabricar una marca para forzar la apertura.

Con main en B y transporte terminado hay hasta tres intentos totales,
con claves estables por intento. Con `recuperar_main`, sólo un rechazo porcelain
del servidor para la ref e intento exactos cuenta para ese límite; apagada,
cuenta cada intento, como en N. Antes de cada reintento se readmiten los
miembros. Una retención conserva `reintento_pendiente` sin gastar otro intento. Al
recuperarse la admisión, una lectura fresca basta para emitir el reintento.
Después de tres intentos pausa `promocion-rechazada`. El ejecutor aplica la
misma admisión antes de empujar: si no admite, sólo reconcilia, de modo que
un ACK perdido todavía puede terminar `ATERRIZADO` con los PR ya cerrados.
Si el servidor rechazó el intento exacto, Git confirma B y cambió un head,
el tren conserva la pausa `head-cambiado-en-tren` antes de otro intento.
El operador puede abortar o expulsar al miembro en esa misma generación.
La falta de cobertura del nuevo head ante un lote apartado conserva esta
pausa, incluso al desactivar la opción. Un rojo simultáneo queda pendiente
para el juicio.
Una lectura incierta conserva el estado.
Si ya existe un acuse `EnBase` y después se acredita la llegada o un
escritor externo, el diario conserva el acuse original. Registra
`promocion-reconciliada` junto con el consumo de esa clave.
Una punta ajena que excluye C termina en `REARMAR`, devuelve los miembros
a la fila sin cambiar sus fechas FIFO y pausa `escritor-externo` con el SHA observado. Al reanudar, el
reductor congela sobre la base nueva. La reconciliación de Promoviendo corre
antes de readmitir PR, pues GitHub puede haberlos cerrado tras aterrizar.
Si vuelve a una B ya usada con los mismos recibos, el id incorpora la primera
generación libre (1, 2, …); cada generación tiene sus propias claves estables
y conserva el orden FIFO de sus miembros.

El reductor no espera a la promoción para ver un main que avanzó por fuera.
Un rojo ya leído para la solicitud vigente conserva su efecto aunque avance
main en esa observación. El primero rearma y la reincidencia parte el lote
o devuelve la entrega individual. La pausa manual conserva su plazo y la
decisión de CI se guarda aunque no se pueda despachar. Una orden que cambia
la solicitud de CI invalida la lectura simultánea de la anterior. Si un
envío aún puede llegar, se conserva el rojo del certificado hasta poder
cotejar la llegada.

Cuando se agota la cuota al leer statuses u otro job, se mantienen los
fallos ya concluyentes y la salida 75. Se requiere haber seleccionado el
check vigente, incluida su suite en una solicitud numerada. Un `failure` de
Actions aún sin evidencia de ejecución del workflow queda sin atribuir.

Si `Observacion.base` deja de ser la B de un tren en `Congelado`, `Armado` o
`EsperandoCI`, el tren termina `REARMAR` en ese paso, antes de pedir CI o de
lanzar la suite, porque su C ya no puede aterrizar. Esto ocurre, por ejemplo,
al levantar una pausa larga durante la que se mergeó por fuera. Los miembros
vuelven a la fila igual que en la promoción, pero sin pausa: en el tick
siguiente el lote se congela sobre main. Como en `EsperandoCI`, conservan su
fecha FIFO aunque un check vuelva a pendiente, hasta entrar al lote siguiente. En `EsperandoCI` sólo se rearma
mientras el efecto `iniciar-suite` del tren siga `pendiente` en la outbox.
Desde que deja de estarlo, puede haber coordinadores vivos aunque la fase
no haya cambiado. Un efecto `fallido` cuenta como iniciado sólo si el adaptador
lee de disco que un coordinador pudo arrancar (`iniciado.json`, `codigo.json` o
el candado tomado, sin red); si falló antes de lanzar, como cuando `disponer`
no transfiere C, el tren se rearma. Sin esa consulta, como en Hasito, un `fallido`
sigue contando. Cuando cuenta, el tren sigue por la suite y la promoción, que pausa
`escritor-externo`. Un tren en `Corriendo` o `Diagnosticando` tampoco se
rearma por este camino. Sin apartados, el rearme por B obsoleta prevalece
sobre la ocupación de la rama de CI anterior y deja intacta la ref ajena.
Con custodia vigente se conserva la pausa por ocupación, incluso al apagar
la opción. Al recuperar tras una muerte, al levantar una pausa o al resolver un juicio,
`solicitar-ci` e `iniciar-suite` de un tren con la B atrás de main esperan
sin publicar ni lanzar, y el paso siguiente rearma el tren.

Los campos añadidos tienen defaults; el encoding etiquetado y esquema 1
del ledger siguen vigentes. Sólo el tick activo importa este ejecutor.

Pruebas sólo en desk, sin red y con HOME/XDG temporales:

```sh
REMOTE_RUN_HOST=desk remote-run start --carril rapido --sha <HEAD40> \
  --name dirigida-tren-u2 --script fleet/tren/tests/remoto.sh
REMOTE_RUN_HOST=desk remote-run wait <id>
```

El guion prueba cada intérprete disponible de los tres solicitados. Cada
prueba borra sus fixtures al terminar y el guion borra su directorio aislado al
salir.

## Suite y atribución (U4)

`Hasito(lanzador, git, runner=...)` ejecuta argv sin shell: `--suite C --perfil
final --base B`, y `--repetir resultado.json --sha SHA --worktree ARBOL
--veces 2 --unidad CHECK=UNIDAD`. El lanzador se configura fuera del repo;
las pruebas usan siempre un runner falso. Cada clave conserva un recibo
local; un intento interrumpido se reengancha al coordinador existente.
`GitTren.worktree(SHA)` crea desde su bare un checkout desacoplado en
`pao-tren/worktrees/<hash-del-bare>/<SHA40>`, valida HEAD, almacén y limpieza
antes de reutilizarlo. Si la ruta falta, poda el registro de Git y lo vuelve a
crear. La evidencia vive en `pao-tren/hasito` hasta que `pao-tren archivables`
la entrega y poda el checkout, como describe «Entrega de evidencia y poda de
checkouts».

Los lectores aceptan `suite-resultado@1` y `suite-repeticion@1`. Cruzan SHA,
base, origen, código de salida, selección, cobertura e intentos; los errores
son `ErrorResultado` dentro de `EfectoFallido` y dejan pendiente el outbox.
Los recibos anteriores sin `firma` usan `detalle`. `Completo` verde guarda
B, C, árbol, suite y recibo de CI en `Certificado`; rojo entra al diagnóstico.
Un verde contra base también certifica. Un 75 conserva `Incompleto`, nunca
se usa como fallo: espera 5, 15 y 60 minutos según `Observacion.ahora`, y
relega el lote al agotarse las tres reanudaciones. La misma regla
se aplica a las repeticiones; su costo también consume el presupuesto.

`atribucion.planificar` es puro y elige la siguiente reproducción. Confirma cada
unidad con dos intentos sobre C y dos sobre B. Exige la misma firma estable
en C y pases positivos en B para atribuir; la misma firma estable en B es
preexistente. Una firma vacía del origen requiere firmas nuevas estables y
no vacías. La tabla de pausas detalla cuándo una repetición permite absolver
un intermitente.
Una unidad que el lote añade no existe en B (SEN-9602). Jale lo consulta con
`GitTren.existe_archivo` y, sin lanzar, responde la repetición con la unidad
`existe=False` y sin intentos. Con C fallando estable, esa B no puede fallar la
unidad y la causa queda en el lote; un subconjunto sin la unidad no la
reproduce. Si C no falla estable, la pausa sigue en `confirmacion-candidato`
y no se absuelve. Un error de git no cuenta como ausencia.
Luego prueba todos los tickets solos y, si ninguno reproduce, las combinaciones
de 2 hasta N-1, con N hasta `LIMITE_LOTE`, el mismo tope que forma los lotes;
C ya confirmado acredita el conjunto completo. El presupuesto acota los ensayos. Los archivos sólo
pueden ordenar los ensayos de atribución. Se guardan todos los mínimos observados.
Sin culpables, certifica sólo si la suite no dejó `restantes`; si el
fail-fast cortó checks, pausa `necesita-juicio` con `suite-incompleta`.

Una tanda reúne las confirmaciones pendientes y los subconjuntos del tamaño
en curso que pueden probarse con la evidencia disponible. Con
`repeticiones_paralelas` mayor que 1, Jale corre a la vez los dos intentos de
cada reproducción y adelanta las demás de la tanda hasta el límite configurado.
El reductor conserva un solo pendiente y consume las reproducciones una por una.

Presupuesto: `min(3600 s, 0.5 * costo_suite_sana_s)`. La medida sana
viene de `Observacion.costo_suite_sana_s` o de la última suite verde limpia
guardada en `Estado`; si falta, pausa para juicio. No se estima una suite
sana desde una suite roja cortada. Cada ensayo reserva dos veces el máximo
entre la duración de origen del fallo y las de los intentos ya observados;
el consumo es el máximo entre reserva y costo observado. Sin duración o sin
saldo, no despacha la reproducción. En serie se suman los costos. Con
`repeticiones_paralelas` mayor que 1 se suma el mayor costo de cada tanda
presupuestaria (todas las confirmaciones juntas y un grupo por tamaño de
subconjunto), aunque el host haya puesto las corridas en fila. El costo de
infraestructura de cada reanudación se suma aparte.

En Hasito, la duración de origen es la del caso que falló, con un mínimo de
60 s por el arranque y sin pasar de los segundos de su check. Un caso de pytest
(`archivo.py::caso`) sin medida reserva ese mínimo, porque Hasito lo repite
solo. Reserva el check entero un fallo sin caso, como los de recolección o
arranque, una unidad de bun o vitest sin medida y un `solo-en-completa` de bun
o vitest, que Hasito repite con el check entero.

La reserva no es un tope. A cada intento lo corta el `tiempo_max_s` que Hasito
fija para su check. Si la repetición vuelve incompleta, el diagnóstico descuenta
la duración que Hasito publica de los intentos `sin-observacion`, o la reserva si
es mayor. Los ya observados se cobran al terminar, porque Hasito los conserva al
reanudar en el mismo host. En Boat la evidencia es de cada corrida: la reanudación
puede repetir un intento observado, y su primera vez no se cobra. Un intento que se
interrumpe por otra causa llega con duración 0 y sólo gasta la reserva. Sin saldo
para otra reserva, pausa con `presupuesto-agotado-en-reanudacion` en vez de
relanzar.

Los culpables reciben `Entrada.terminal=Terminal("DEVUELTO")`; `devolver`
es sólo un dato idempotente por PR, con lote, B, C, fallos, firmas, conjuntos
causales y el argv dirigido observado, con la ruta concreta del worktree.
Los sobrevivientes forman inmediatamente una generación fija sobre B,
sin incorporar nuevas entregas, y recorren armado, CI y suite completa.
El tick activo publica el feedback D6 descrito abajo. Ningún repo se activa automáticamente.

Las fixtures de U4 son sintéticas, sin invocar Hasito ni Pueue. El mismo
guion remoto anterior descubre las pruebas U1/U2/U4; usar el nombre
`dirigida-tren-u4` y el SHA completo, commiteado y empujado.

## Tick activo y recuperación (U13)

`pao-tren tick --repo owner/project` sólo corre si `inscripcion.activacion`
confirma una inscripción explícita e inequívoca: `owner/project` o
`owner/project activo`, sin distinguir mayúsculas y con comentarios `#`.
Los duplicados idénticos son válidos; modos desconocidos, duplicados
contradictorios o separadores ambiguos que afectan al repo cierran la puerta.
`modo()` conserva la política conservadora del guard, donde la duda niega
merges; nunca se usa como permiso de escritura del tick.
Sin inscripción, en sombra o ante ambigüedad devuelve exit 2. Se comprueba antes de
abrir el ledger y otra vez bajo el candado. `--seco` conserva sus reductores,
eventos y continuación anteriores; jamás drena el outbox operativo.

El feedback D6 está implementado. Siguen siendo requisitos de activación:

- Acreditar la enmienda de gobierno D2 y la exclusividad cooperativa D8.
- Acreditar en el lanzador real deduplicación/reenganche durable por nombre
  o evidencia e intento para suite, reanudación y repetición. Hace falta una
  prueba de contrato con muerte después de aceptar trabajo y antes de
  publicar `recibo.json`: la misma identidad debe recuperar el trabajo sin
  crear otro. Jale acredita este requisito con la prueba de contrato de su
  lanzador real por `REMOTE_RUN_CLAVE` y la recuperación del coordinador por
  esa misma clave (U23, véase U9). Las pruebas del lanzador falso del tren
  verifican la integración; por sí solas no acreditan otros lanzadores reales.

Un sincronizador externo del checkout `git` no es requisito de activación:
desde U17 el tick activo trae al bare del tren la base y los heads que le
falten (véase U17).

Esta unidad no activa repos, no instala tareas y no cambia el gobierno.

Además de la configuración de admisión, el tick activo requiere `remoto`
explícito (URL de git sin credenciales o ruta a un origen). La admisión del
tick activo lee el bare del tren de ese `remoto`; `git` sólo lo usan la sombra
y `tick --seco`. Para
usar Hasito, `lanzador_hasito` es la ruta absoluta a su lanzador existente;
sin adaptador, los efectos de suite quedan fallidos y visibles, reintentables.
`costo_suite_sana_s` puede aportar el presupuesto de diagnóstico antes de que
el ledger tenga una suite sana. Estos datos viven en el config privado:

```json
{
  "remoto": "https://github.com/owner/project.git",
  "lanzador_hasito": "/path/to/project/scripts/mini/run.sh",
  "costo_suite_sana_s": 3600
}
```

Son campos adicionales del objeto `repos["owner/project"]`, no otro archivo.
El observador activo consulta el CI del C exacto cuando espera CI; publicar
la rama nunca acredita que esté verde. Un error global de observación no
guarda un paso parcial ni despacha trabajo. Los errores del ejecutor quedan
registrados con datos tipados o clase pública, sin argv ni stderr privados.

Todo el ciclo mantiene el flock del repo, incluido git y el adaptador:

1. Lee la continuación operativa y observa GitHub/git en modo activo.
   Al incorporar una entrega nueva conserva su muestra inicial de admisión;
   ninguna generación simulada ni ningún evento de sombra se vuelve operativo.
2. Recupera efectos marcados `ejecutando` por un proceso muerto, sobre esa
   fase, antes de readmitir PR que nuestro push cerró. Un recibo de suite,
   reanudación o repetición ya existente se valida y recupera aunque hoy haya
   cambiado el head, APTO o CI; la admisión fresca sólo permite lanzar trabajo
   nuevo. Para la suite inicial se conserva el contexto de CI verde del C con
   el que se autorizó el lanzamiento, incluso si el CI actual cambió.
3. Toma como máximo un resultado durable del buzón y aplica un solo `paso`.
   Repone únicamente los campos de resultado ligados a tren/intento; hora,
   base y vistas de admisión vienen de la observación actual. La suite inicial
   conserva también el recibo de CI con el que fue lanzada sobre C.
4. En una transacción guarda el evento `operativo` con la continuación
   completa (incluidas entradas, pausa y costo sano), la proyección `trains`,
   los efectos nuevos por clave y su outbox; confirma a la vez el resultado
   consumido. `entries` conserva sólo custodia inmutable, y las muestras de
   `admision-entrega` siguen importándose al incorporar entradas nuevas.
   La sombra nunca se toma como estado operativo ni hereda su continuación.
5. Drena en orden de inserción los efectos pendientes o fallidos conocidos,
   una vez por clave en cada tick. Antes del IO marca `ejecutando`; después
   guarda su resultado en `effect_results` y lo marca `resultado`. El tick
   siguiente lo incorpora al reductor antes de marcarlo `completo`. Un fallo
   o `completo=False` queda `fallido` para reintentar; no confirma el efecto.
   Publicar CI también exige admisión actual, aunque su clave ya estuviera
   pendiente o en ejecución antes de una muerte.

`effect_results` es una extensión aditiva del esquema 1. Los eventos de
sombra y su encoding no cambian. El ACK del resultado y el paso consumidor
comparten COMMIT: una muerte deja ambos pendientes o ambos guardados.
No se pierde un candidato construido aunque la nueva admisión retenga el PR.

Ante una muerte tras el IO, armar reconstruye el mismo C; solicitar CI relee
la rama con lease; Hasito reutiliza su recibo por clave, escrito con rename
atómico y fsync. Si aún no hay recibo, vuelve a llamar al lanzador con los
mismos nombre/evidencia para reenganchar su coordinador idempotente. Esto
requiere ese contrato del lanzador: no se puede garantizar una sola suite
con un lanzador que cree otro trabajo al recibir el mismo identificador.
Promover primero reconcilia: `main == C` verifica árbol/ancestros y confirma
sin otro push. `main == B` permite el CAS. Ante otro SHA se comprueba si
contiene C antes de pausar por escritor externo.
Una lectura incierta conserva el intento. La pausa impide despachar efectos
de git/suite; permite despachar feedback.
También se relee main al consumir un resultado de promoción ya guardado:
un ACK antiguo no oculta un escritor externo entre dos ticks.
Si falla la lectura inicial de main sin constancia de otra punta, se puede
intentar el CAS protegido por lease y sólo su reconciliación decide el resultado.

### Lectura y recuperación de main

`recuperar_main` es un booleano opcional por repositorio, apagado por defecto.
Con la opción apagada el ledger se queda en el escritor 24 de main. El primer
tick de un repo con la opción encendida sube el ledger compartido al escritor
v3 (31, 32 o 34 según el formato físico), crea `recuperacion_main` y
`recuperacion_repos` y exige `escritor_tren_v3` en sus disparadores. Desde
ese momento el escritor de main rechaza el ledger con `versión de ledger no
soportada`. Apagar la opción no baja la versión.

**Antes de revertir a un programa sin `recuperar_main` es obligatorio bajar el
ledger:**

```sh
pao-tren ledger bajar-recuperacion
```

La orden toma `ticks.lock` y `programa.lock` en exclusivo. Rechaza la bajada
con salida 2 y el motivo si un repo tiene una relectura de main pendiente o una pausa con tren
dueño (`tren_pausa` con pausa vigente, o una pausa diferida): primero hay que
resolverlas. También la rechaza si el ledger no está en el formato físico 4.
Si puede, quita de cada foto `tren_pausa`, `pausa_diferida` y `aparicion`, que
main no lee. No borra eventos: cada fila conserva su secuencia, tipo e instante.
Después borra las dos tablas de la recuperación y quita su bit: 34 vuelve a
24, con los disparadores de main, y 54 vuelve a 44, con los de las
continuaciones. Sobre un ledger sin ese bit no hace nada y sale con 0.
Al habilitarlo, `estado` y el tick muestran `recuperacion_main` ante un fallo
de API, referencia Git, lectura del operador o promoción incierta. El primer
tick admisible tras cada espera de 120, 240 y 480 segundos hace la relectura.
La cuota de GitHub sigue prevaleciendo. La espera se guarda en el ledger y
deja libres el candado y los demás repositorios. Sólo el mecanismo habitual
de snapshots puede recrear el checkout del operador, con sus límites de
propiedad y frecuencia.

El tick reserva cada relectura antes de consultar. Una caída consume esa
reserva. Una cuota que impide consultar aplaza la oportunidad sin gastarla.
Si otra lectura ya usó la reserva, la cuota posterior conserva el gasto.
La punta válida de la API cuenta incluso si una vista de PR posterior
agota la cuota. El tick conserva el mayor plazo de cada recurso de las
consultas en curso y espera hasta el último de esos plazos.
Cambiar de origen del fallo no repone el presupuesto. Si la referencia falta, es
inválida o el almacén está ocupado, la retención es inmediata. Una lectura
incierta durante limpieza o prelanzamiento conserva la obligación pendiente.
La cuota y la obligación de cancelar se guardan antes de intentar la limpieza.
Hasta el reinicio de cuota el tick aplazado devuelve 75 y el vigía omite
el sondeo de ese repositorio. Una pausa local registra la cancelación con
la decisión y libera la reserva después del commit. Levantarla conserva
la obligación de cancelar antes de otra verificación.
El tick sigue registrando su actividad durante la espera sin confirmar efectos.

Cada episodio puede tener varias lecturas pendientes. La primera mantiene
el formato histórico y las demás aparecen en `otras`. El ledger compara
la versión al confirmar. Acreditar una limpieza antes de invocar el gancho
conserva la deuda de cancelar y las lecturas de los demás consumidores.
Una nueva verificación tras cancelar tiene otra apertura local con el mismo
identificador público.

Una vista incompleta que omite Git conserva la espera de la base para sus
recibos. El tick incorpora cierres concluyentes sin congelar el lote parcial.
Admisión y cotejo comparten el resultado de descargar la misma punta sólo
durante ese tick. El cotejo vuelve a verificar la referencia y la ascendencia.
GitHub conserva la base anterior del PR cuando main avanza con el PR
abierto. Si esa base es ancestro de la punta leída, la vista se evalúa con
merge-base y merge-tree contra la punta, que es la base del lote.
Si la vista de un PR trae otra punta, la lectura inicial de main no acredita
esa vista ni descarta el fallo posterior de descarga. Tras un rechazo de
transporte, el cierre de los PR tampoco sustituye el cotejo de main.
Al cambiar main, se comprueba si la suite ya empezó antes de retirar el
trabajo obsoleto. El armado acredita B antes de traer los heads. Un fallo
de transporte queda registrado como infraestructura de la fase. El resultado
o retiro del armado cierra su espera en la misma transacción. Un snapshot
de otra punta no acredita la anterior.

Cuando `retenida` sea verdadera, comprobar la causa y corregirla. Usar
`pao-tren releer-main --repo owner/project` para reabrir la lectura en el
siguiente tick activo con la opción habilitada. Funciona con juicio pendiente
y pausa de infraestructura. Conserva el juicio y la marca del push. Una pausa
manual sigue exigiendo levantarla. Levantar una pausa manual tras agotar
también reabre la lectura. Ninguna de estas órdenes acredita el resultado.
Desactivar la opción congela la recuperación pendiente. Una identidad
discordante exige reparar la discrepancia antes de reconciliar.

Con la opción apagada, el tren sigue las reglas de main en pausas, juicios y
armado. Un escritor externo sustituye la pausa vigente, sin `pausa_diferida`
ni `tren_pausa`, y una llegada no extingue la pausa. Un juicio sobre un tren
cerrado se valida como en main y `promover` no exige la admisión vigente.
`armar-candidato` se ejecuta con base vieja y sin `armado_valido`. Un PR
fusionado de una promoción pausada caduca. La marca de envío incoherente y el
ACK discordante no aplazan el tick, y no se registra ninguna espera de main.
El ledger guarda la opción del último tick de cada repo en
`recuperacion_repos`, y `estado` la toma de ahí.

Un ACK ya registrado se conserva aunque falle la consulta posterior. El
evento `reconciliacion-incierta` documenta el fallo de verificación por
separado.

La compactación protege el tren y los miembros de una intervención vigente.
Una llegada extingue la pausa automática de esa promoción y conserva las
órdenes independientes. Tras la llegada, una pausa humana de gancho admite
únicamente `reanudar`. Un avance externo que coincide con otra intervención
se conserva en `pausa_diferida` hasta resolver la primera.

Los efectos sin ejecutor (`caduca` y feedback futuro) quedan pendientes y
se saltan sin bloquear los demás. `devolver` y `avisar-caducidad` tienen el
ejecutor D6 descrito abajo. `estado` muestra
las entradas, todos los trenes con su fase, pausa/causa y el `outbox` pendiente,
en ejecución, con resultado por consumir o fallido, indicando si hay ejecutor.
La lectura usa un snapshot SQLite y no espera el flock de una suite en ejecución.

Las pruebas U13 usan un origen local, GitHub/lanzador falsos, HOME y XDG
temporales, muertes reales en fronteras de COMMIT/IO y dos procesos con flock.
Se ejecutan con el mismo guion remoto del tren, sin pruebas en la máquina
coordinadora ni escrituras a repos externos durante esa verificación.


### Continuar un diagnóstico apartado (SEN-9726)

`continuar_diagnosticos` es un booleano opcional por repositorio, apagado por
defecto. Con la opción apagada el ledger no cambia. El primer tick de un repo
con la opción encendida sube el ledger compartido al bit de continuaciones:
24 pasa a 44 y 34 a 54. La subida crea la tabla `continuaciones` y exige
`escritor_tren_v4` en sus disparadores. Desde ese momento main rechaza el
ledger con `versión de ledger no soportada`. Apagar la opción no baja la
versión.

La tabla guarda una fila por vuelta de un conjunto apartado, con su historial
de intentos. La vuelta cuenta las filas que el conjunto ya tenía, cerradas
incluidas, y entra en la identidad de la fila y de sus lotes: tras cerrarse
una vuelta, el mismo APARTADO u otro lote del conjunto abre la siguiente. Sus
disparadores rechazan una fila cuyo contenido no coincide con sus columnas,
una vuelta mal contada y un cambio que reescribe el historial: un intento
cerrado no cambia, el gasto sigue al de sus intentos, cada intento nuevo trae
su huella y una fila cerrada es final. La fila no se borra.

Una fila nace apartada con un solo lote. La vuelta 0 empieza de cero. Las
siguientes sólo se abren tras una vuelta cerrada, nunca tras una retenida, y
el disparador las compara con la anterior: heredan su cadena de lotes, su
tope, su gasto, sus huellas y su antigüedad. Sobre el mismo APARTADO, el
intento 0 es el último de la anterior, vuelve con los mismos recibos y no se
cobra otra vez. Otro lote se cobra y no puede repetir uno de la cadena. Entra
sólo si a la vuelta anterior le quedaba tope, y el presupuesto de su intento 0
no pasa de ese saldo. Es la misma cota que pone `abrir_continuacion`: la
política acota al sembrar el diagnóstico (`saldo_conjunto`), no al apartar.

Cada gasto, el de la fila y el de cada intento, sea de esta vuelta o heredado,
es un número finito y no negativo. El de la fila sube exactamente lo que gasta
el intento que se cierra, y nada en otro cambio. Las comparaciones con sumas o
restas llevan una holgura relativa de 1e-9, porque SQLite relee el double del
texto JSON y algunas versiones, como la 3.45, no lo releen bit a bit. Una fila
que se cierra desde apartada lleva un motivo de cierre, `conjunto-cambiado` o
`autorizacion-retirada`. Una que se cierra al terminar su intento en curso no
lleva motivo.

Las reglas son las del programa que escribe. Si las de un ledger ya subido
difieren, se reemplazan en la misma transacción antes de escribir: al volver a
subir, al subir o bajar la recuperación, al compactar un ledger de formato 1 o
2 y al guardar una fila, sea alta o cambio. Compactar un ledger que ya está en
el formato actual no lo convierte y no toca sus reglas.
Si coinciden, no se toca el esquema. Con la opción apagada no se reemplazan:
el primer tick encendido lo hace antes de cualquier escritura. Las filas ya
guardadas no se revalidan; la regla nueva frena el siguiente cambio que la
incumpla.

**Antes de revertir a un programa sin `continuar_diagnosticos` es obligatorio
bajar el ledger:**

```sh
pao-tren ledger bajar-continuaciones
```

La orden toma `ticks.lock` y `programa.lock` en exclusivo y sale con 75 si
alguno está ocupado.
Rechaza la bajada con salida 2 y el motivo si una continuación está en curso,
si alguna ya abrió un lote o si una tabla o vista con `payload` guarda un lote
`CONTINUADO` o un diagnóstico que continúa otro. Desde que una continuación
abre un lote, la bajada queda rechazada para siempre: las filas no se borran y
los eventos sólo crecen. Si puede, copia las filas de cada repo en un evento
`continuaciones-bajadas`, borra la tabla y quita el bit: 44 vuelve a 24 y 54
a 34. Sobre un ledger sin ese bit no hace nada y sale con 0.

Tras la primera continuación, volver atrás no pasa por la bajada. Es una de
dos cosas: apagar la opción, en `false` o quitándola, o reinstalar un programa
que ya lea el bit de continuaciones, como main desde SEN-9726 U2. Los dos
abren el ledger y siguen con sus ticks. Sin la opción el gancho no corre: una
fila apartada o retenida espera, y su `APARTADO` conserva la custodia como
cualquier apartado. Un `CONTINUADO` sigue guardando su evidencia y no pasa a
`LIBERADO`. El lote de una continuación en curso sigue como cualquier otro, y
si se aparta queda en custodia. Al encender la opción, el gancho retoma cada
fila donde quedó y cierra el intento de un lote que terminó mientras tanto.

## Feedback al dueño (U14, D6)

El dueño registra su watch del PR antes de entregar. En modo activo,
`pao-tren/resultado` es una señal al dueño y se excluye del gate de CI: un
aviso de caducidad no impide reentregar el mismo head actual. Su ciclo es
`pending` al incorporarse a un lote, `failure` al devolver o caducar y
`success` al aterrizar. Así una reentrega del head vigente reemplaza el rojo
anterior y el siguiente resultado vuelve a cambiar la señal. Los demás
checks/statuses conservan sus gates. Todo observador sin doble camino excluye
ese contexto, incluido `tick --seco` en un repo activo. La sombra con doble
camino conserva su lectura histórica de statuses y sus gates. El escritor
`feedback.EscritorGitHub`, separado del observador de sólo lectura, usa
`gh api --method POST` para comentarios y statuses; la sesión de `gh`
aporta las credenciales. No se publica configuración privada. Sólo el tick
activo drena feedback: `entregar`, la sombra y `tick --seco` no hacen POST.

Cada `devolver` publica primero un comentario en el PR culpable con lote,
B, C, head entregado, unidad, check, firma como digest `sha256:<16 hex>`,
conjunto causal y comando dirigido. El digest se calcula sobre el texto original
UTF-8; el mensaje completo del fallo sólo permanece en el ledger privado.
Unidad y check siguen siendo los identificadores públicos del test (el productor
debe mantener secretos fuera de esos identificadores). El resto de la proyección
contiene IDs de lote/entrega, SHAs y números de PR, motivos de un enum y texto
fijo; no se transportan otros campos del diagnóstico ni del config privado.
En Hasito se publica la plantilla `bash scripts/mini/run.sh --repetir <resultado.json>
--sha <SHA-causal> --worktree <worktree-en-SHA> --veces 2 --unidad check=unidad`.
En caja y en mitote se publica la misma plantilla sobre `bash scripts/tren/lanzador`, con
`--evidencia <evidencia> --nombre <nombre>` al final, porque su lanzador los exige.
En Jale se publica `bash scripts/test-hosts/run-remote.sh <host> <log>
<modo> <SHA-causal> <unidad>`. Con host `boat` el comando empieza con
`SEN_RUN_OWNER=<agente>`, porque Boat sólo admite corridas con un dueño válido.
El dueño sustituye las rutas de resultado, worktree o log, y el agente, por los
de su entorno. En ambos casos se usa el SHA de la
reproducción observada o el SHA de la evidencia si ésta carece de comando.
Una devolución por juicio usa el SHA del candidato. El payload durable
original permanece en el ledger.
Después publica un status `failure`, contexto **`pao-tren/resultado`**, sobre
el **head entregado culpable**, con `target_url` al comentario y descripción
corta que remite a él. Los sobrevivientes no reciben una devolución.

`paso` emite `avisar-en-tren` por cada entrega que incorpora a un tren y
`avisar-aterrizaje` por cada entrega cuyo aterrizaje confirma. Cada efecto
lleva `(lote, recibo)` y la clave `clave(tipo, lote, recibo)`. Sólo publican
status sobre el head entregado: `pending` («En el tren; lote …») y `success`
(«Aterrizado; lote …»), sin comentario ni `target_url`. Los sobrevivientes
que forman otra generación reciben otro `pending` con su lote y clave nuevos.
La emisión es pura; el paso y su outbox comparten COMMIT, por lo que una muerte
después de guardarlos deja el status pendiente para el tick siguiente.
La simulación con `tick --seco` filtra estas dos señales antes de escribir
su evento `sombra`; conserva sus efectos históricos. `paso_sombra` y los
eventos `sombra-doble-camino` y `admision-entrega` mantienen su contrato.

Cada `avisar-caducidad` resuelve su recibo contra la entrada durable y publica
un comentario con el motivo exacto de `Rechazado` y la instrucción de volver
a entregar. Después relee el PR en GitHub y, si sigue abierto y no mergeado,
publica `failure` con el mismo contexto sobre **su head actual**. Un status
sobre el head anterior no despierta al watch que mira el actual. Cada
reintento relee ese head; no usa la vista de admisión antigua. Si el PR está
cerrado o mergeado, se conserva el comentario y no se publica status.
La lectura se hace inmediatamente antes del POST del status; un push concurrente
posterior requiere otra entrega, pues GitHub no ofrece un CAS del head para
crear statuses. No se modifican las reglas del reductor: APTO retirado,
dirigida roja o CI pendiente son retenciones, no `Rechazado`, y hoy no emiten
`avisar-caducidad`. La emisión existente cubre head cambiado y rechazos como
PR cerrado/base distinta, incluso para entregas que esperan su primer tren.

El comentario contiene el marcador oculto `<!-- pao-tren/efecto:<clave> -->`.
Antes de cada POST se buscan todas las páginas de comentarios del PR con
`--paginate --slurp`; si existe el marcador, se reutiliza su URL. El flock
por repo serializa el escritor. Una muerte después de aceptar el comentario
y antes de registrarlo se recupera sin otro comentario. El status se publica
siempre después: una muerte puede repetir su POST, que conserva el resultado
lógico por contexto/SHA, descripción y URL (GitHub conserva su historial).
No se actualiza un comentario ya publicado.

El drenaje de feedback ignora pausa y fase del tren, admite efectos sin tren
y no toca main ni lanza suites. Un POST o lectura fallidos deja la fila
`fallido`, visible en `estado` con error de clase pública, sin argv ni stderr.
Se reintenta en el siguiente tick. El feedback de cada PR se ejecuta en orden
estricto de emisión (inserción durable del efecto), incluso durante recuperación:
un efecto espera hasta que todos sus predecesores del mismo PR estén `completo`.
Se ordena por PR y no por SHA, pues la caducidad resuelve el head al ejecutarse.
No se descarta ninguna señal: un `pending` retrasado se publica antes del
`failure` o `success` posterior. Si un efecto anterior falla siempre, todo el
feedback posterior de ese PR queda bloqueado y visible; requiere resolver el
fallo para avanzar. Esperar no inicia un intento ni registra un fallo: la fila
conserva su estado y `estado` muestra `espera` con el motivo
`feedback-anterior-incompleto`, el PR y la clave del predecesor que la bloquea.
El feedback de otros PR y el resto del drenaje continúan sin esperar.
La observación global del tick conserva el contrato U13: si falla, el tick
no despacha IO.

Un feedback exitoso guarda en `effect_results` sólo `comentario_url` y
`status_sha` (null cuando se omite status; `comentario_url` es null para los
efectos que sólo publican status) y marca su outbox directamente
`completo` en la misma transacción. No pasa por `resultado` ni contiene una
`observacion`: el reductor y el consumo de resultados U13 no lo consumen.
Los eventos `efecto-iniciado` y `efecto-resultado` conservan su evidencia.
Git/suite mantienen su buzón y ACK transaccional de U13.

El PR del tren, el aviso de salida 75 en ese PR y la notificación de macOS
siguen como mejoras pendientes. Continúan pendientes los requisitos de
activación listados arriba.

Las pruebas de U14 usan el mismo origen git local de U13, un escritor `gh`
falso que registra cada POST, HOME/XDG temporales, paginación y muertes
reales entre comentario/status/COMMIT. El guion `tests/remoto.sh` reproduce
las seis regresiones de R1 contra `49fd41dc`, las dos de R2 contra `0a1aabd8`
y descubre la suite completa del tren. R2 comprueba la secuencia aceptada
`failure → pending → failure` con pending fallido hasta que el lote vuelve rojo,
el avance de otro PR, la espera visible sin intentos y el observador del CLI
con `--seco`, sin POST. También cubre orden por PR entre heads distintos y
durante recuperación.
Se ejecuta sólo en el host remoto de pruebas,
con el head commiteado y empujado a la rama de trabajo.

## Juicio y pausa manual (U15)

```sh
pao-tren estado --repo owner/project --juicio
pao-tren juicio --repo owner/project --tren <id> --decision absolver --motivo 'Repetir el lote'
pao-tren juicio --repo owner/project --tren <id> --decision expulsar --pr 123 --motivo 'Devolver al dueño'
pao-tren juicio --repo owner/project --tren <id> --decision abortar --motivo 'Readmitir las entregas'
pao-tren juicio --repo owner/project --tren <id> --decision reanudar --motivo 'Causa resuelta'
pao-tren pausa --repo owner/project --minutos 30 --motivo 'Mantenimiento'
pao-tren pausa --repo owner/project --levantar --motivo 'Mantenimiento terminado'
pao-tren hueco --repo owner/project --minutos 60 --motivo 'Merge por fuera'
pao-tren hueco --repo owner/project --cerrar --motivo 'Merge terminado'
```

`juicio`, `pausa` y `hueco` exigen `activacion(repo) == activo`, antes de abrir el
ledger y bajo su flock. En sombra, sin inscripción o con inscripción ambigua
salen con 2. No activan repos, ejecutan efectos, leen recibos ni llaman a
GitHub. El motivo es obligatorio y no puede estar vacío. `--tren` es
obligatorio cuando la pausa corresponde a un tren; se omite para `etapa-1`.
`--pr` es obligatorio para expulsar. Si la entrada está retenida por
`infraestructura-reincidente`, también identifica el PR que se quiere
readmitir con `reanudar` o `absolver`.
Una pausa automática no puede sustituirse ni levantarse con `pausa`.

`pausa` acepta entre 1 y 120 minutos y usa 120 por omisión, desde el tick que
aplica la decisión. El primer tick al vencer levanta la pausa manual y anota el
motivo original en `pausa-manual-vencida`. El lote recibe un plazo completo
de progreso y, en `EsperandoCI`, de CI, igual que al levantarla por orden.
Para una pausa manual anterior sin vencimiento guardado, las dos horas
cuentan desde el primer tick que la ve.
`--levantar` permite terminarla antes. Si se registra a tiempo, el tick aplica
la orden aunque el plazo haya vencido para entonces.

`hueco` retiene las nuevas promociones mientras siguen el armado, las suites y
las repeticiones. Mientras está activo, el tren no cambia main. Si un tren está
en `Promoviendo`, abrirlo devuelve código 2 con `push-a-main-en-curso`. La
promoción en curso sigue su ciclo de verificación, reconciliación y reintentos.
El hueco acepta entre 1 y 120 minutos y usa 60 por omisión, desde el tick que
aplica la orden. El tick lo cierra al vencer con el evento `hueco-vencido`, y
`--cerrar` permite cerrarlo antes. El carril retoma la promoción al cerrarse.
Tanto `estado` como el panel muestran el vencimiento de cada control.

Los comandos registran una entrada `pendiente` en la tabla aditiva
`decisions` y el evento `juicio-registrado`: id, repo, tren, acción, PR,
motivo, instante y copia/identidad de la pausa que resuelve. Admiten una
entrada pendiente por repo. El siguiente tick activo consume esa entrada
**antes de recuperar cualquier efecto git/suite** y dedica el paso entero a
ella. Así, una pausa manual registrada ya impide el siguiente despacho,
incluso de un efecto que quedó `ejecutando`. Hasta ese tick, `estado --juicio`
muestra la orden pendiente y el snapshot anterior. El feedback sigue
publicándose durante la pausa y respeta el orden de U14. `tick --seco` no
consume decisiones ni cambia esta continuación operativa.

Mientras el carril está en pausa, se conserva la admisión de los miembros
de un tren en `Promoviendo` cuyo último push no tiene resultado consumido:
pudo aterrizar con su ACK aún guardado o perdido tras una muerte. Sus
caducidades se difieren hasta la reconciliación de main al reanudar, antes de
readmitirlos; si aterrizó, sus entregas quedan resueltas sin avisos falsos.
Si el tick ya consumió que el push no aterrizó (`EnBase`), como en
`promocion-rechazada`, nada se difiere: una caducidad real se publica durante
la pausa y sobrevive a `abortar` o `expulsar`. Las demás entregas siguen
readmitiéndose y el feedback pendiente sigue drenándose durante la pausa.

La identidad de la pausa es la primera secuencia `operativo` de su aparición
(más el caso de la pausa inicial), no sólo su texto. Ticks pausados conservan
la identidad; levantar y volver a pausar la renueva. Los snapshots anteriores
se leen con los campos de vencimiento y hueco ausentes.
`paso` recibe la decisión y la identidad vigente en su observación y vuelve a
validar repo, pausa, tren, miembro, fase y política. Un juicio ya obsoleto se
registra `rechazada` sin modificar el estado. Si el CLI puede determinar el
error, devuelve 2 sin registrarlo. Detalles desconocidos cierran la puerta.

`resolver-juicio` es un resultado interno del reductor, no un efecto de IO:
`guardar_paso` guarda en una sola transacción su resultado (`aplicada` o
`rechazada`), `juicio-resuelto`, el snapshot, las proyecciones y el outbox.
Una muerte tras registrar la decisión conserva la entrada pendiente; una
muerte tras reducir pero antes de COMMIT la vuelve a intentar; después del
COMMIT no la vuelve a consumir. El outbox git/suite de trenes terminales se
marca `cancelado` en esa misma transacción, conservando payload y resultados.
Nunca se cancela su feedback. Un resultado anterior no puede contaminar una
generación nueva.

La tabla siguiente es la política completa de `juicios.POLITICA`.
«Suite nueva» conserva exactamente C, cierra la generación anterior como
`ABSUELTO` y crea otra en `Armado`, con identidad nueva de rama/recibos:
readmisión, publicación, CI verde y **otra suite completa** antes de certificar.
Nunca interpreta una absolución como verde. «Expulsar» emite `devolver` de
U14 (comentario con juicio/motivo y `failure` sobre el head entregado), cierra
el tren `DEVUELTO` y congela sólo sus sobrevivientes sobre B en otra
generación, con `pending`, CI y suite completa. Los miembros ya rechazados
no pasan a esa generación ni reciben otro `pending`; conservan su caducidad.
En un conflicto sin C todavía,
el feedback conserva B y deja C vacío; no inventa una unidad de prueba.
«Abortar» cierra `ABORTADO`, libera sus entregas con custodia intacta y sin
rojo, y las readmite por las reglas normales desde el tick siguiente.

El tren relega el lote ante un rechazo relanzable del lanzador, al agotar las
reanudaciones de infraestructura o el plazo de CI en `EsperandoCI` o
`Certificado`. Un `salida-sin-recibo` relanzable conserva hasta dos reenganches
por lote, con el mismo registro y clave para la corrida que pueda seguir viva.
Si se agotan, el tren relega. Una suite con varios modos que salen 64 relega
una sola vez. Si otro modo quedó sin recibo, se conserva la pausa para resolver
la corrida de estado incierto. Desde `Promoviendo` se conserva la pausa y la
reconciliación del push CAS.

Los PRs relegados conservan su fecha FIFO. En la misma base dejan pasar al
siguiente lote. Si sólo quedan relegados elegibles, entran en orden FIFO.
Un aterrizaje o un merge por fuera del tren mueve `main` y los devuelve al
frente. La marca de relegación se limpia al entrar en otro lote. Se vuelven
a exigir CI y suite sobre el candidato de ese lote. El tren
también relega si pasan más de dos veces el costo de la última suite sana
más una hora desde el último progreso. El reloj empieza al formar el lote
y se renueva al solicitar CI, levantar una pausa, acreditar el verde que
autoriza la suite o incorporar un veredicto que avanza el diagnóstico.
Un 75, un reenganche o un reintento de infraestructura conservan el plazo.
Si falta la medición, usa cinco minutos como costo. El plazo abarca
`Congelado`, `Armado`, `EsperandoCI`, `Corriendo` y `Diagnosticando`.
Al vencer, el tick consulta los recibos durables, incluidos
los de suites prelanzadas antes de registrar su efecto. Un verde válido
certifica el candidato. Un rojo de CI legible en `EsperandoCI` cierra el
lote como si llegara a tiempo: el primero lo rearma, sin contar un atasco.
Si falla la lectura, el tren vuelve a leer en el
siguiente tick. Un CI ilegible detiene la suite y el push, pero permite recuperar
la publicación de la rama y rearmar un lote cuya base ya cambió. El plazo de CI
pendiente de `EsperandoCI` vuelve a empezar con la primera lectura legible.
En `Certificado` y `Promoviendo`, el reloj de CI pendiente se suspende al
primer fallo de lectura y continúa cuando vuelve un pendiente legible. La
consulta final antes del push también cuenta y exige verde para publicar.
En las fases con plazo de
progreso, si la incertidumbre persiste más de
una hora desde el vencimiento, relega por `plazo-progreso:lectura-incierta`
sin contar un atasco al PR. Si la lectura confirma que falta el resultado,
el lote se relega en ese tick.

El ledger registra `lote-relegado` con su motivo para `pao-tren latencia`, el
panel muestra el lote en `recientes` y el PR recibe un aviso informativo sin
status de fallo. Si reinciden entregas en un lote conjunto, vuelven de una en
una para aislar la causa. La devolución por `atasco-reincidente` exige dos
atascos consecutivos del PR en lotes individuales y un aterrizaje de otro
lote entre ambos. Los atascos sin un aterrizaje intermedio siguen relegándose
y registran `atasco-sin-aterrizaje`.

Un vencimiento de progreso cuenta contra el PR sólo cuando la fase transcurrió
sin señales de infraestructura, incluida la última lectura. Un resultado
incompleto (75), un rechazo del lanzador, un recibo inválido, una lectura
incierta descartan la atribución. También la descarta un efecto del lote que
falla por git o por E/S en esa fase, como un armado del candidato o una
publicación de la rama que no terminan. La señal vale para el lote vivo aunque la observación no traiga
su id, como en `Corriendo` y `Diagnosticando`. El plazo de CI exige tiempo observado en
pendiente legible. Si Actions falla al preparar el runner, el workflow no
llegó a ejecutarse. Esa señal impide atribuir la espera al PR. En Certificado
y Promoviendo suspende el reloj igual que una lectura ilegible.
Cada relegación sin atribución libera el carril y emite un aviso informativo.
Tras dos relegaciones sin atribución del mismo PR desde su último aterrizaje
o juicio, la admisión queda retenida por `infraestructura-reincidente`.
Los demás PRs siguen en la fila. Con `juicio --pr N`, las decisiones
`reanudar` y `absolver` habilitan otra admisión, y `expulsar` devuelve la entrega.

Cada modo de una suite y cada intento de una repetición paralela conserva su
registro y clave mientras pueda seguir vivo. Un 75 sin recibo conserva su
clave si Pueue no confirmó el fin y Boat no indicó una causa sin resultado
recuperable. Para el desk, incluso si llegó por fallback de Boat,
el aviso de fin para esa tarea y el pie completo del supervisor con
`PUEUE_STATE=Done`, `PUEUE_EXIT=75`, corte y cancelación acreditan el fin.
Una reanudación de infraestructura puede entonces abrir otro registro y clave. Un 75 tras perder el
contacto con el desk conserva su clave para recuperar el mismo trabajo.
Si el fallback deja `corrida.log.boat-pendiente`, el fin confirmado sólo
prevalece cuando `corrida.log` tiene una fecha de modificación estrictamente
posterior. Con un pendiente recuperable más reciente o de la misma fecha,
la reanudación conserva la clave.
En un reenganche de la suite, el modo señalado por la pausa recupera su
registro y clave. Los demás aplican la regla a su propia corrida y abren
otro registro y clave si su fin está confirmado y hace falta volver a correrla.
La caché reutiliza los recibos válidos, incluido un 75 de producto acreditado.
La regla se aplica a los reenganches automáticos y a las decisiones de la
tabla, incluso al reanudar una pausa histórica.

Para cortar una corrida del tren a propósito, pausa el tren antes de cortarla.

| Motivo de pausa | Detalle | Decisiones admitidas y efecto |
|---|---|---|
| `etapa-1` | vacío | `reanudar`: levantar la pausa del repo; siguen vigentes los permisos operativos externos para cada suite. |
| `certificado-sin-base` | vacío | `abortar`: no se puede promover sin B conocido. |
| `escritor-externo` | vacío | Main avanzó por fuera y el tren lo vio en la promoción. Antes de CI y suite rearma sin esta pausa. `reanudar`: levantar la pausa del tren `REARMAR`; sus entregas ya liberadas se readmiten sobre el main observado de nuevo, en otro tren. Nunca sobrescribe main ni marca el C anterior aterrizado. |
| `infraestructura` | `lanzador-rechazo` / `corrida-interrumpida` | El lanzador salió 64 o Jale confirmó la interrupción con 125 y `PUEUE_INTERRUPTED=1` sin recibo. La pausa conserva la ruta del log y cierra el efecto. `reanudar` lanza otro intento con registro y clave nuevos. `abortar` termina el tren y devuelve las entregas a la fila sin feedback de producto. |
| `infraestructura` | `salida-sin-recibo` | Jale guardó una salida entera distinta de 75 y 64 sin recibo, en cualquier host. La pausa conserva la ruta del log y cierra el efecto. `reanudar` reengancha el mismo registro con la misma clave y conserva la salida anterior. Usa `absolver` cuando el log de la pausa confirma que esa corrida terminó. Esa corrida vuelve a lanzarse con registro y clave nuevos. Las demás que puedan seguir vivas conservan sus claves. `abortar` termina el tren y devuelve las entregas a la fila sin feedback de producto. |
| `infraestructura` | `recibo-malformado` | La corrida de Jale terminó, pero su línea `RECIBO` no se puede leer: formato inválido, base64 inválido, JSON que no decodifica o bytes no UTF-8. La pausa conserva la ruta de `corrida.log` y cierra el efecto, así que el tick siguiente no vuelve a leer el mismo log. `reanudar` lanza otro intento con registro y clave nuevos. `abortar` termina el tren y devuelve las entregas a la fila sin feedback de producto. |
| `infraestructura` | `cobertura-parcial-boat` | `corrida.log` acredita omisiones de cobertura. `reanudar` lanza otro intento con registro e identidad nuevos para el modo afectado. `abortar` termina el tren y devuelve las entregas a la fila sin feedback de producto. |
| `infraestructura` | `suite-cancelada` | Alguien canceló la suite de Hasito desde fuera y su lanzador salió con 3. La pausa conserva la ruta de `lanzador.log` y cierra el efecto. No se relega sola. `reanudar` lanza otro intento con registro y clave nuevos. `abortar` termina el tren y devuelve las entregas a la fila sin feedback de producto. En una repetición, y en Mitote y Caja, el 3 sigue siendo `salida-no-utilizable`. |
| `infraestructura` | `checkout-operador:<estado>` | El tick no pudo obtener el SHA, verificar su snapshot o recrear el checkout del operador (`checkout-ocupado`, `registro-bloqueado`, `repo-distinto`, `recreacion-reincidente` y los fallos de Git). `reanudar` permite reintentar, aunque con `recreacion-reincidente` vuelve a pausar mientras no venza la ventana de una hora ni se recree el checkout a mano; y `abortar` termina el tren. El tick conserva cualquier pausa vigente. |
| `infraestructura` | `tres-reanudaciones-agotadas` | `reanudar`: un intento adicional del comando guardado, con contador/clave nuevos y sin certificado; otro 75 vuelve a pausar. `absolver`: abandonar el diagnóstico o reenganche anterior y exigir CI y suite completa nuevos sobre el mismo C, incluso si el diagnóstico agotó D5. `abortar`: liberar entregas sin rojo. |
| `infraestructura` | `ci-sin-resultado` | Relega al vencer los 60 minutos. En una pausa histórica, `reanudar` solicita CI sobre el mismo C con ref y clave nuevas y reinicia el plazo, y `abortar` libera las entregas sin rojo. |
| `infraestructura` | `pre-aterrizaje:ci-sin-resultado` | En `Certificado` relega. En `Promoviendo`, `reanudar` reinicia el plazo de CI y `abortar` reconcilia el CAS antes de cerrar. |
| `rama-tren-ocupada` | vacío | Con el tren vivo, `abortar` libera las entregas y `reanudar` reintenta publicar C si la base sigue vigente. Si la rama sigue ocupada vuelve a pausar sin reemplazarla. Si avanzó la base, rearma. Tras el cierre por avance o CI roja sólo se admite `reanudar` con el mismo `--tren`. Levanta esa pausa sin publicar C ni cambiar el resultado terminal. |
| `conflicto-en-cadena` | vacío; PR/archivos en la pausa | `expulsar`: sólo el PR en conflicto; sobrevivientes con suite completa. `abortar`. |
| `candidato-no-corresponde` | vacío | `reanudar`: reintentar el armado sobre la B guardada, con clave nueva; no certificar el candidato rechazado. `abortar`. |
| `head-cambiado-en-tren` | vacío | Desde U9 sólo pausa en `Promoviendo`, con otro miembro rechazado por otro motivo, o en un snapshot que ya traía la pausa. En las demás fases el reductor expulsa solo (ver «Head cambiado en vuelo»). `expulsar`: un miembro del tren; los sobrevivientes pasan de nuevo por admisión y suite completa. `abortar`. |
| `promocion-rechazada` | vacío | `reanudar`: un intento CAS adicional, con el certificado guardado y nueva readmisión/reconciliación; no vuelve a correr una suite ya verde. Otro rechazo vuelve a pausar. `abortar`. |
| `necesita-juicio` | `incompleto-invalido`, `resultado-desconocido`, `verde-incoherente` | `absolver`: suite nueva sobre C. `expulsar`: devolver un miembro. `abortar`. |
| `necesita-juicio` | `subconjunto-no-corresponde`, `conflicto-en-subconjunto`, `repeticion-no-corresponde`, `origen-distinto` | `absolver`, `expulsar`, `abortar`, con los mismos efectos. |
| `necesita-juicio` | `presupuesto-agotado-en-reanudacion`, `suite-incompleta`, `tamano-de-lote-no-soportado`, `sin-costo-de-suite-sana` | `absolver`, `expulsar`, `abortar`, con los mismos efectos. |
| `necesita-juicio` | `sin-duracion:<unidad>`, `presupuesto-agotado:<unidad>`, `confirmacion-candidato:<unidad>`, `definicion-distinta:<unidad>`, `confirmacion-base:<unidad>`, `reproduccion-incierta:<unidad>` | `absolver`, `expulsar`, `abortar`, con los mismos efectos. |
| `necesita-juicio` | `intermitente-reincidente:<unidad>` | La unidad ya tiene dos absoluciones automáticas en siete días para este repo. `absolver` exige una suite nueva sobre C. También admite `expulsar` y `abortar`. |
| `manual` | motivo humano | Continúa desde la fase guardada al vencer o con `pausa --levantar`. |

El tick activo puede absolver una unidad que pasa dos veces en C y dos veces en
B (caso 1), o que falla dos veces con una firma estable en C y al menos una vez
con esa firma en B (caso 2). En ambos casos exige dos intentos observados en
cada commit y la misma definición. Para el caso 1, el recibo debe traer la
identidad de cada caso que falló en la suite y su resultado en cada repetición
de C y de B, con un pase para cada caso en los cuatro intentos. Jale lo acredita
con el campo `casos` del recibo. En Hasito, el tren acredita un intento `pasa`
con testigo `junit` para un caso de pytest sólo si el recibo declara
`cobertura.protocolo: "pytest-fases"`. Si Hasito deja de declararlo, el tren
vuelve a pausar en `confirmacion-candidato`.
Para el caso 2, el adaptador debe declarar que la firma del recibo distingue
fallos distintos del mismo caso. Ningún adaptador habilita hoy el caso 2.
Las firmas de Hasito y Jale pueden coincidir para errores
distintos del mismo caso, por lo que se conserva `confirmacion-base` con B mixto.

La absolución requiere una suite sin etapas pendientes,
un máximo de dos unidades fallidas y que todas sean intermitentes que cumplen
estas reglas o fallos preexistentes confirmados. Una unidad que sólo identifica
el check, o cuya firma está vacía o sólo contiene un código de salida, conserva
su pausa de diagnóstico.

El tick une los diffs propios de los heads congelados de cada PR, desde su
ancestro común único con B, con las rutas del diff de B a C sin detección de
renombres. Los primeros conservan los cambios que la mezcla absorbió. El
segundo incluye las rutas donde la mezcla aplicó los cambios. Para cada PR,
el tick también compara las rutas de su diff propio con los borrados entre
su ancestro común y B, sin detección de renombres. Si B borró o movió una
ruta que el PR toca, el tick deja el inventario sin acreditar y conserva la
pausa de diagnóstico. Los archivos que el PR añade desde su ancestro común
quedan fuera de esta comprobación. El diagnóstico también conserva la pausa
si algún diff falla, si algún ancestro común falta o es múltiple, o si una
ruta del inventario coincide con el archivo de una unidad fallida. La
comparación admite rutas relativas a un paquete.

Al certificar C con la suite ya corrida, el ledger escribe un evento
`intermitente-absuelto` por unidad absuelta. Guarda repo, tren, B, C, unidad,
firma, caso y veredictos de C y B. Estos eventos fijan el límite de dos
absoluciones de la misma unidad en siete días. El certificado sigue el camino
habitual de pre-aterrizaje y promoción.

`pao-tren estado` lista las de los últimos siete días en
`absoluciones_automaticas`, con fecha, unidad, lote y C. La guardia avisa una
vez por cada absolución nueva, en macOS y en los hilos de `hilos_t3`, aunque el
tren no esté detenido. Si el aviso de macOS falla, lo repite en las pasadas
siguientes, hasta cinco intentos. Su primera pasada sólo fija desde dónde avisar.

Las decisiones admitidas se filtran también por la fase/evidencia guardada:
no se reanuda infraestructura sin comando durable o fuera del presupuesto
D5 de diagnóstico, ni promoción sin
`Promoviendo`. Sólo se absuelve en `Corriendo` o `Diagnosticando`, con
candidato y sin miembros rechazados en el snapshot; el CLI sale con 2 sin
registrar la decisión y el expediente la omite si no cumple esas condiciones.
Una intervención nunca cambia
heads, inventa una base o evita CI verde/suite verde. `absolver` y `abortar`
no publican rojo; los miembros de una generación nueva reciben `pending`.

`estado --juicio` añade `juicio` al JSON habitual: identidad, motivo/detalle,
tren y fase, miembros con PR/head, resultados durables de suite/repetición y
las decisiones admitidas con cada comando exacto (uno por PR cuando aplica).
Incluye todas las decisiones registradas del repo y su estado, motivo de
rechazo e instante de consumo. El expediente manual muestra también el tren
que quedó detenido, aunque la orden manual tenga alcance de repo.
No requiere red y conserva la lectura consistente de U13 bajo SQLite.

Las pruebas U15 invocan el CLI real y avanzan con `tick`, con HOME/XDG
temporales canónicos, origen git local y los transportes falsos U13/U14.
Cubren verde/rojo después de absolver, expulsión y sobrevivientes, aborto y
custodia, escritor externo, decisiones inválidas y obsoletas, cada reintento
operativo, pausa manual durante recuperación y muertes reales antes/después
del consumo. Los injertos añaden expulsión con dos heads caducados, rechazo
de absolución por snapshot/fase, salida de infraestructura con D5 agotado,
sombra con decisión pendiente, cobertura de cada motivo/detalle del reductor
y muerte durante el reintento de promoción con ACK perdido sobre git real
(un aterrizaje y una sola suite). `tests/remoto-u15-injerto.sh` ejecuta las
tres regresiones contra `185e7a46` y exige sus fallos antes de probar el head
actual. Se incluyen en `tests/remoto.sh`; no se ejecutan en la máquina
que sólo edita código. No se activó ningún repo. Siguen pendientes D2/D8
y el contrato del lanzador real. La salida de CI rojo sobre C queda cubierta
por U16.

### Head cambiado en vuelo (U9)

Si el dueño empuja un head nuevo mientras su entrega está en un lote en
`Congelado`, `Armado`, `EsperandoCI`, `Corriendo`, `Diagnosticando` o
`Certificado`, el reductor aplica solo el `expulsar` de `head-cambiado-en-tren`
(`expulsar_head_cambiado` en `dominio.py`, sobre `separar_devueltos`). No hay
pausa global ni juicio. El eslabón viejo queda `DEVUELTO` y los sobrevivientes
forman otro lote en `Congelado` sobre la misma B, al frente de la fila. El C
anterior contenía el head viejo: nunca se promueve. Un lote de un solo
miembro termina sin sobrevivientes. Un head nuevo que sólo rebasea sobre
`main` se trata igual. Los resultados ya completados se incorporan antes de la
salida, como antes del juicio.

La salida no es un fallo del PR. No emite `devolver` ni `avisar-caducidad`, no
publica `failure`, no toca `ultimo_atasco` ni `relegaciones` y no cuenta para
`LIMITE_RELEGACIONES_SIN_ATRIBUCION`. En su lugar, al ver el head nuevo, emite
`avisar-head-cambiado` `(lote, recibo, payload)`: un comentario sin status,
como `avisar-relegacion`. Dice que el lote siguió sin la entrega y que para
volver hay que entregar el head nuevo. El payload lleva lote, B, C, PR y head
viejo, y queda en el ledger con el efecto. La entrega nueva del mismo PR pasa
por la admisión de siempre: su APTO y, si es sensible o de alto riesgo, la
autorización de *su* head. Sin entrega nueva, el PR queda fuera de la fila.

En `Promoviendo` el push puede estar en curso o haber cerrado el PR, así que
se conservan `avisar-caducidad`, la pausa `head-cambiado-en-tren` y su juicio.
La pausa también se conserva si otro miembro del lote está rechazado por otro
motivo (PR cerrado o base distinta). Un snapshot instalado que ya trae la pausa
sigue esperando su juicio, con las mismas decisiones.


## CI sobre el candidato y salida del carril (U16)

La promoción vuelve a observar el CI del candidato en `Certificado` y
`Promoviendo`. El verde vigente permite pedir la promoción. Un rojo aplica
las salidas de CI del lote y un pendiente espera otro tick. El primer
pendiente abre el plazo `PLAZO_CI` de 60 minutos. Un verde limpia el plazo.
Al vencer, `pre-aterrizaje:ci-sin-resultado` relega un lote `Certificado`.
En `Promoviendo` abre una pausa que admite `reanudar` para reiniciar la
espera o `abortar` tras reconciliar el CAS anterior.
En `Certificado`, un PR retenido por CI conserva su fecha de admisión FIFO.

El ejecutor reconcilia intentos anteriores y consulta de nuevo el CI del
mismo candidato justo antes del push CAS, también cuando el repo no usa
gancho. Si hay gancho, la lectura de CI ocurre después de que éste autorice
seguir. Si el CI deja de estar verde en esa lectura, el efecto espera otro
tick sin empujar ni gastar un intento CAS. Si había una preparación del
gancho, registra su cancelación y abre un plazo nuevo para el gancho cuando
el CI vuelva a verde y se confirme la cancelación.

El permiso positivo sólo sirve para ese intento. Cada respuesta del PR exige
número, identificador, repositorio de destino, estado, rama y SHA coherentes.
Un fork puede cambiar el repositorio de origen. Se comprueban los controles
en ambas respuestas del par ordinario y, con custodia, también en el par del
refresco. Si cambian el riesgo, la cobertura, la fusión, el permiso de viajar
en lote o la ventana, se necesita otra evaluación suficiente. El CAS protege
la base del envío. GitHub aún puede cambiar el PR después de la última lectura.

El PR puede seguir indicando una punta anterior de `main` si se mantiene
estable durante las lecturas y Git acredita que es antecesora de la punta
vigente. El tren comprueba la fusión sobre la base vigente. Cuando el APTO
o su declaración de dependencias indican una base, debe ser esa misma base.

El dueño del ledger recoge las negativas acreditadas, también cuando otra
lectura falla por cuota. Guarda el rechazo por recibo y el rojo por solicitud
del tren con las marcas de reincidencia originales. Acumula el reloj de CI
pendiente y su suspensión por ilegibilidad antes de cancelar una preparación.
La sustitución por `ci-nuevo` retira el resultado de la solicitud anterior
observado al tramitar esa orden. Un rojo ya registrado antes de la orden
conserva su autoridad, aunque coincidan los instantes del reloj.

Una promoción abierta condiciona sólo los rechazos de sus miembros. La
llegada acreditada de C prevalece incluso si lo incorporó otro actor. Al
descartarla se resuelven tanto el rojo como los rechazos. El paso guarda
la foto, los avisos, la resolución del juicio, los efectos consumidos o
retirados y la extinción de las obligaciones en la misma transacción.
La pausa manual conserva su vencimiento. Un movimiento de main queda
pendiente de conciliación y puede requerir intervención al levantarla.

`GitHubGit.ci` devuelve `ResultadoCI(estado, rojos)`: tres valores y los
nombres de checks/statuses rojos, ordenados y sin duplicados. La admisión
sigue exigiendo verde en cada head. La solicitud 0 consulta el CI por SHA de
C y usa `ci_recibo=github:<C>`. Las solicitudes positivas filtran los
checks por la ref propia y añaden
`:tren/<id>-ci-<n>` al recibo. El reductor exige el ID del tren y el recibo
vigentes. Las entregas liberadas por el aborto de un tren que pudo probar C,
y las de una absolución que conserva C, piden una ref nueva. Esa marca no
cuenta como un rearme por rojo.

| Fuente | Conclusión / estado | Lectura |
|---|---|---|
| Check terminado | `success`, `skipped`, `neutral` | `verde` |
| Check terminado (salvo la excepción Actions siguiente) | `failure`, `timed_out` | `rojo` |
| Actions terminado en `failure` | falla `Set up job` o `Set up runner` antes de ejecutar un paso del workflow | `pendiente` |
| Actions terminado en `failure` | pasos no disponibles, incompletos o job no verificable | `pendiente` |
| Actions terminado en `failure` | el workflow llegó a ejecutar pasos y no hubo ese fallo previo de preparación | `rojo` |
| Check terminado | `cancelled`, `action_required`, `startup_failure`, `stale` | `pendiente` |
| Check no terminado | cualquiera, incluido `success` prematuro | `pendiente` |
| Check terminado | conclusión ausente o desconocida | `pendiente` |
| Commit status, solicitud 0 | `success` | `verde` |
| Commit status, solicitud 0 | `failure` | `rojo` |
| Commit status, solicitud 0 | `error`, `pending`, estado desconocido | `pendiente` |
| Commit status, solicitud positiva | `success` | Requiere checks verdes en la ref |
| Commit status, solicitud positiva | Cualquier otro estado | Bloquea el verde |

En modo activo, `success` acredita aprobación; `skipped` y `neutral` son
conclusiones aceptadas por GitHub, incluso si el check figura en
`checks_esperados`. La configuración exige presencia: un workflow que nunca
emite su check sigue pendiente. `failure` y `timed_out` informan el resultado
negativo observado, sin afirmar una causa de producto D5. Una cancelación
humana o por concurrencia, una intervención requerida, un fallo de arranque,
evidencia vencida o un status `error` en la solicitud 0 no acreditan un fallo del cambio:
esperan hasta el plazo de infraestructura. Valores desconocidos también
esperan sin inventar éxito ni culpa.

Para un `failure` de la app `github-actions`, se hace una sola consulta extra
al [job de Actions](https://docs.github.com/en/rest/actions/workflow-jobs#get-a-job-for-a-workflow-run),
no por cada check verde o pendiente. Se toma el id del job de `details_url`
(`https://github.com/<repo>/actions/runs/<run>/job/<job>`), sin suponer que
coincida con el id del check. Su `head_sha` y `check_run_url` deben corresponder
al C y al check consultados. Los pasos se recorren por `number`: un fallo de
`Set up job` o `Set up runner` antes de cualquier paso del workflow no
saltado conserva `pendiente`, incluso si aparecen `failure` sintéticos más
adelante (p. ej. tras checkout e instalación saltados). `Complete job` no
cuenta como ejecución del workflow. Un fallo de un paso del workflow después
de una preparación correcta sigue rojo. Si falla la consulta, la URL no
identifica un job verificable o no hay pasos terminados suficientes, se
espera al plazo de infraestructura: no se inventa rojo. Los checks de otras
apps y `timed_out` conservan la tabla anterior. La sombra y `--seco` no
consultan jobs.

Se conservan todas las páginas. Sólo decide el check-run con mayor id por
nombre y el status más reciente por contexto. Un rojo explícito prima sobre
pendientes y esperados ausentes; un faltante sólo impide **verde**. Verde
exige que todos los checks/statuses vigentes sean aceptables y que existan
todos los esperados. Sin observaciones se espera, salvo CI declarado vacío
(`checks_esperados: []`). `pao-tren/resultado` se excluye tanto en checks
como en statuses; sólo la sombra de doble camino conserva su inclusión.
La sombra y `tick --seco` mantienen su lectura histórica: únicamente
`success` es verde, cualquier otra conclusión retiene.

La tabla `SALIDAS_CI` y `avanzar_ci` modelan la salida de `EsperandoCI`:

El rojo acreditado de la solicitud vigente prevalece sobre el verde con
que se inició la suite, también al recogerla fuera de plazo o tras un
reinicio. Cerrar por ese rojo deja sin consumir el resultado de producto.
Si la rama de CI está ocupada, la pausa conserva las marcas del lote
aunque caduque un miembro. En ese caso `abortar` cierra la publicación
como `ABORTADO`, conserva los rechazos y exige una nueva referencia
para los miembros que vuelvan a la fila. Si ya había un rojo propio,
esos miembros conservan el turno y reciben la marca del primer rojo o
la partición que corresponda al lote original, incluso cuando sólo el
miembro rechazado estaba marcado. El aborto no atribuye el fallo a nadie.
Al expulsar por juicio con un rojo pendiente, sólo el expulsado recibe la
devolución del juicio. En el mismo paso se aplica el rojo del lote original
a los recibos que siguen en la fila, con referencia nueva y sin reagrupar
antes de decidir la partición.

- **Verde:** mantiene el camino existente de suite y promoción de C.
- **Primer rojo, con uno o más miembros:** si ninguna entrega del lote tiene
  `rearme_ci`, cierra el tren `REARMAR` y devuelve
  sus entregas a la fila con su admisión FIFO y la marca `rearme_ci`, sin
  `devolver` ni `failure`. Un rojo de infraestructura no cuesta un head nuevo,
  aunque el PR viaje solo (SEN-8296). Una entrega `solo` vuelve a viajar sola,
  sin marcarse `partida`. El rearme no cuenta como atasco ni como
  relegación. Rige igual en `EsperandoCI`, `Certificado` y `Promoviendo`. El
  siguiente lote se arma sobre el main vigente. Si incluye alguna entrega
  marcada, comienza con la solicitud 1 en su propia ref `tren/<id>-ci-1`.
  Aunque el SHA de C coincida, sólo cuentan los checks de esa ref, y un
  commit status puede bloquear el verde de C. Las suites prelanzadas del tren
  cerrado quedan sin consumir.
- **Rojo de un lote de varios miembros con alguna entrega ya marcada:** cierra el tren
  `PARTIDO`, sin atribuir el fallo ni publicar feedback rojo. Devuelve sus
  entregas a la fila con `partida=True`, `solo=True` y el ID de la partición
  para probarlas individualmente sobre el main vigente.
- **Rojo con un miembro ya marcado:** el segundo rojo, o el primero de una
  entrega que ya pasó por un rearme o una partición, cierra `DEVUELTO`, resuelve esa entrega y deja
  libre el carril inmediatamente. Un efecto `devolver` de U14 publica un
  comentario marcado con lote, B, C, head y `ci_rojos`, seguido de `failure`
  enlazado al comentario. No inventa unidad ni comando de reproducción de
  Hasito para un fallo de GitHub. Otra entrega puede formar tren en el
  siguiente tick, aun si queda feedback pendiente.
- **Pendiente:** a los 59 minutos sigue esperando y a los 60 relega por
  `ci-sin-resultado`, sin rojo al dueño. El plazo
  usa `observacion.ahora` desde la transición a `EsperandoCI`, aunque falten
  checks o la admisión esté retenida, y se evalúa cuando el tick puede
  observar. Una caída que
  impide leer `main` hace fallar el tick hasta que vuelva GitHub; el primer
  tick que pueda observar evalúa el plazo vencido. Un snapshot anterior sin
  `desde` comienza a contar en el primer tick de U16.
- **Ilegible:** el tick conserva el resultado de suite y vuelve a consultar el CI.
  Si pasa una hora más desde el primer vencimiento de CI o de progreso aplicable,
  relega por `plazo-progreso:lectura-incierta`, sin sumar un atasco. En `Certificado` y `Promoviendo` la espera por CI ilegible carece de límite.
  Si ya hubo un intento de push, el tren reconcilia su resultado en main.
  Un verde observado sin suite confirmada **no detiene el plazo**: si el CI
  vuelve a pendiente se cuenta desde la entrada original. Levantar una pausa
  reinicia el plazo. La solicitud 0 puede recuperar una suite con el
  CI verde guardado en su recibo. Las solicitudes positivas requieren CI
  verde fresco de su ref antes de consumir la suite. Una suite en curso
  iniciada con el verde vigente mantiene suspendido el plazo. Si ya terminó
  y espera un verde fresco, el plazo se evalúa de nuevo. El buzón reintenta
  un fallo de recuperación al siguiente tick y, si la fila sigue fallida,
  vuelve a evaluar el vencimiento.

En una pausa histórica de CI, `reanudar` conserva el tren y C, reinicia
`desde` al consumir el juicio y emite `solicitar-ci` con contador y clave
nuevos. Publica una ref `tren/<id>-ci-<n>` sobre ese mismo C: repetir la publicación de la ref
original sería un no-op de git y no pediría otra ejecución. Una muerte
reutiliza exactamente la ref del contador guardado. Se sigue leyendo el CI
por C y se exige verde antes de consumir la suite. Para esta nueva solicitud se
consultan también todas las páginas de
[check suites del commit](https://docs.github.com/en/rest/checks/suites#list-check-suites-for-a-git-reference):
la API garantiza `head_branch`, `head_sha` e `id` en cada suite, mientras el
[check-run](https://docs.github.com/en/rest/checks/runs#list-check-runs-for-a-git-reference)
sólo garantiza `check_suite.id`. Se piden los checks con `filter=all` (el
default `latest` filtra por `completed_at`), se cruzan por ese id y se exigen C y la ref
publicada exactos **antes** de elegir el mayor id por nombre. Un check de la
ref anterior, aunque termine después de reanudar, no sirve. Sin checks de
la solicitud vigente ni evidencia negativa, la lectura es pendiente y
corre el plazo nuevo. Con CI declarado vacío (`checks_esperados: []`) no hay
check que esperar: la solicitud es verde si ningún status del C la bloquea
y, en una solicitud numerada, si su ref existe y apunta a C (sin checks,
nada más prueba que Git la aceptó). Un rearme tras vencer el plazo de suite
vuelve a la suite. Los commit statuses
identifican únicamente C. En solicitudes positivas se toma el último
status de cada contexto. Cualquier estado distinto de `success` bloquea
el verde hasta que ese contexto publique un `success` o venza el plazo.
Sólo los checks de la ref pueden dar rojo o acreditar un verde, salvo con
CI declarado vacío. El buzón
mantiene el resultado de la suite hasta que el tick observe ese verde fresco.
`abortar` conserva el comportamiento U15: cierra `ABORTADO`, libera
la custodia sin rojo y permite readmisión desde el tick siguiente.

El expediente ofrece `reanudar` y `abortar` para una pausa de
`ci-sin-resultado` en `EsperandoCI`. `absolver` exige `Corriendo` o
`Diagnosticando`.

La marca `rearme_ci` pertenece al recibo `(repo, PR, head)` y se borra al
aterrizar, devolver o rechazar esa entrega. Un CI verde conserva la marca.
La entrega marcada conserva su admisión FIFO entre el rearme y la solicitud
de CI del próximo lote, incluso si una retención coincide con otro avance de main.
La marca `partida` resiste cada readmisión y conserva la primera
`admitida`. Formar un tren individual, abortarlo o rearmarlo conserva el
aislamiento. Cuando una entrega de la partición aterriza, se devuelve por
CI, suite atribuida o expulsión, o se rechaza por caducidad u otra causa,
las demás entradas no terminales de esa partición recuperan el régimen habitual
de lotes con su admisión FIFO y su marca de rearme intactas. Un tren activo
conserva sus miembros hasta cerrar o devolverlos a la fila. Un rearme
posterior por escritor externo conserva también su admisión FIFO. Sensibles, alto
riesgo y ventanas siguen su propia política de viaje individual.

El reductor ignora un rojo sin nombres válidos y lo trata como pendiente;
no parte ni devuelve sin evidencia nominada. El escritor de feedback también
rechaza ese payload antes de consultar o publicar en GitHub.

Snapshot, devoluciones a la fila, cierre y efectos se guardan en el mismo
COMMIT de U13/U15. La recuperación del comentario usa el marcador U14; en
esta devolución por CI se reconcilia además el último status del contexto
contra el payload y URL antes de repetir un POST tras perder su ACK. Las
claves y el orden por PR impiden adelantar un `pending` posterior al feedback
anterior incompleto. Los efectos de trabajo del tren terminal se cancelan
sin cancelar su feedback. La extensión aditiva omite `partida=False` y los
IDs de partición y rearme ausentes. Las partidas históricas sin ID conservan
su aislamiento. Custodia y eventos `sombra`, `sombra-doble-camino` y
`admision-entrega` conservan su contrato. `tick --seco` usa la sombra sin
consumir el CI operativo ni ejecutar efectos.

`tests/remoto-u16.sh`, llamado por `tests/remoto.sh`, injerta las tres
regresiones de partición, devolución individual y plazo/reanudación sobre
`85138706`: exige tres fallos de aserción, cero errores, y conserva la
salida. Después, la suite completa comprueba el comportamiento corregido,
la tabla de conclusiones, la política exhaustiva de juicio, el aislamiento
de C, la marca por entrega y muertes reales entre COMMIT y drenado, después
del comentario y después del status. Todas las pruebas usan stdlib,
HOME/XDG temporales canónicos, git local y transportes falsos sin red.
`tests/remoto-u16-injerto.sh` exige siete regresiones de aserción sobre
`50cb5cda` (cancelación/infraestructura, skips esperados, rojo con faltantes,
partición tras aborto y rearme, rojo sin nombres en reductor y feedback), y
las ejecuta después sobre el código actual. La comparación contra `85138706`
exige igualdad de los eventos de sombra de doble camino y `--seco` fuera
de los campos de formación de lotes.
El lanzador remoto solapa los injertos históricos con la suite actual,
en procesos y temporales separados, para respetar el carril rápido de diez
minutos. Espera ambos resultados y conserva el log completo de los injertos;
un fallo en cualquiera de los dos caminos hace fallar la corrida.


## Admisión activa sobre el bare del tren (U17)

El tick activo observa la admisión en el mismo almacén con que arma y
promueve: `pao-tren` construye `GitTren(remoto, identidad=...)` y lo entrega como `almacen`
a `GitHubGit(config, activo=True, almacen=git)`. Antes de `merge-base` y
`merge-tree`, `GitHubGit.lector` prepara ese bare y comprueba con
`cat-file -e` la base y el head de cada PR. Sólo trae lo que falte: la base
por SHA y el head por `refs/pull/<n>/head`, con el mismo `traer` de U2 y el
mismo flock del carril. El C que acaba de aterrizar ya está en el bare,
porque allí se armó. El main que movió un escritor externo, y que Felix
reanudó, se trae por SHA en el tick siguiente.

Por qué el bare y no un fetch acotado en `config["git"]`: es un checkout de
uso humano. Un fetch allí escribe `FETCH_HEAD` y objetos sin ref, que su
propio `gc` puede podar, en un repositorio que el tren no serializa. El bare
ya es propiedad del tren, sólo se toca bajo el candado y ya contiene C y los
heads armados. Nada mueve `HEAD`, ramas ni el árbol de trabajo de `git`.

Un fallo al traer, un objeto que no coincide o un bare inválido dejan la
vista del PR incompleta. La entrega queda retenida por `observacion-incompleta`,
sin rojo, comentario ni status, y el tick siguiente reintenta. Los errores
no guardan argv ni stderr.

Los fetch de una observación comparten un presupuesto,
`PRESUPUESTO_TRANSPORTE_S` (120 s), sumado sobre toda la cola: cada fetch
recibe como plazo lo que quede. El primer fetch que falla, de la base o de un
head, da el remoto por caído: ninguna otra vista trae en ese tick, y las que
falten quedan incompletas. Así una caída cuesta a lo sumo un presupuesto por
tick bajo el candado del carril, no un timeout por PR. Un fetch que trae otro
SHA es propio de ese PR y no corta a los demás. El tick siguiente empieza con
el presupuesto entero.

Sólo el tick activo lee en paralelo, con hasta ocho hilos, los datos de los
PR, sus archivos, evidencias y CI. Los cierres con git se hacen en serie, en
el hilo del tick y en el orden de las entradas. `merge-base` y `merge-tree`
usan el almacén con su presupuesto de transporte compartido. Tras todos los
cierres, el mismo pool relee los PR que deben confirmar su vigencia. Cada
relectura ocurre después de las demás lecturas del PR y de su `merge-tree`,
por lo que sigue detectando un cambio de head durante el cierre.

La sombra, `entregar` y `tick --seco` no reciben almacén: un `GitHubGit` con
almacén fuera del tick activo es un error. Siguen leyendo `config["git"]`
sin fetch, y sus eventos `sombra`, `sombra-doble-camino` y `admision-entrega`
no cambian.

`tests/test_u17.py` usa como `config["git"]` un clon no bare, separado del
origen y del bare del tren, sincronizado una sola vez antes del primer tick.
Cada tick pasa por la construcción real de `pao-tren`; sólo se sustituye el
transporte de gh. Cubre dos lotes sucesivos, el main ajeno tras reanudar y
la falla al traer objetos. En los tres casos el checkout conserva `HEAD`,
ramas, árbol de trabajo y `FETCH_HEAD`, y nunca recibe C. `tests/remoto-u17.sh`,
llamado por `tests/remoto.sh`, exige que las tres regresiones fallen por
aserción sobre `0f7fff27` y pasen después. También compara los eventos de
sombra, `entregar` y `--seco` de ambos árboles fuera de la formación de lotes.

El checkout de esas pruebas tiene una rama propia, un índice distinto del
árbol y un archivo no versionado; todos sus bytes, `.git` incluido, quedan
iguales. Las pruebas de objetos cubren la base ausente cuyo fetch falla y se
recupera, la ref del PR adelantada respecto de la API (retiene sin leer otro
objeto, y la entrega nueva admite el head que sólo existe en esa ref), el
head ya presente que se lee sin consultar la ref mientras el armado la
vuelve a traer y no arma, y la composición productiva sin `GitTren`
inyectado. `tests/remoto-u17-injerto.sh` exige que las dos pruebas del
presupuesto fallen por aserción sobre `d0019396` y pasen después; usan
transporte y reloj falsos, sin esperas reales.

## Verificación previa al aterrizaje (U18)

El gancho es optativo y se declara en la configuración privada del repo:

```json
{
  "pre_aterrizaje": {
    "comando": ["/absolute/path/to/preflight", "--private-config", "/private/config.json"],
    "plazo_s": 30,
    "espera_max_s": 1800
  },
  "heads_autorizados": [
    "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
    {"head": "bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb", "ventana": {
      "inicio": "2026-12-01T10:00:00Z", "fin": "2026-12-01T10:30:00Z"
    }}
  ]
}
```

`comando` es argv sin shell; su primer elemento debe ser absoluto. El plazo
por llamada debe ser mayor que cero y como máximo 60 segundos. Todas las
invocaciones del gancho de un tick, tanto `verificar` como `cancelar` y para
todas las identidades pendientes, comparten **60 segundos de IO**: cada llamada
recibe como timeout el menor entre su plazo y el presupuesto restante; agotado
éste no se inicia otra llamada en ese tick. Este presupuesto corresponde al
gancho, no sustituye los plazos de los transportes git/GitHub ni de la suite.
`espera_max_s` es opcional (1.800 segundos por defecto), finito y mayor que cero;
limita la espera total entre ticks, independientemente del plazo por llamada.
Se usa el entorno del tick, sin variables que redirijan el almacén git; el gancho no
puede depender de su cwd. Configuración, ejecutable y credenciales pertenecen
al operador, fuera del árbol de C: un PR no elige el verificador que lo autoriza.
No se publican argv, stderr ni texto libre del gancho en eventos o feedback.

El tick escribe un JSON en stdin (sin argumentos añadidos):

```json
{"version":1,"accion":"verificar","id":"<identidad estable>",
 "repo":"owner/project","tren":"<id del lote>","B":"<SHA40>","C":"<SHA40>",
 "almacen_git":"/absolute/path/to/train.git",
 "prs":[{"pr":1,"head":"<SHA40>"}]}
```

`id` liga repo, lote, B y C y permanece igual al reconsultar o recuperar una
muerte. `prs` conserva el orden del lote y las cabezas exactas entregadas.
`almacen_git` es el bare del tren con B y C disponibles, para lecturas del
diff; el gancho no modifica sus objetos, refs ni configuración.
El gancho termina con código 0 y **un único objeto JSON** en stdout, sin
campos adicionales, con la versión e identidad recibidas:

```json
{"version":1,"id":"<la misma identidad>","resultado":"seguir"}
```

- `seguir`: autoriza **este intento** de push sobre B..C.
- `esperar`: no empuja ni consume un intento de CAS. El tick siguiente vuelve
  a llamar `verificar` con el mismo id; puede conservar una operación en curso.
  El vencimiento UTC se guarda en el diario **antes de la primera invocación**;
  las reconsultas y las muertes del tick no lo renuevan. Si vence, incluso durante
  una invocación que devuelve `seguir`, no se empuja: se cancela y se pausa
  `infraestructura` / `pre-aterrizaje:gancho-espera-vencida`, con `reanudar` y
  `abortar`, sin feedback rojo. Un registro anterior a este campo recibe su
  vencimiento al recuperarse para verificar por primera vez con esta versión.
- `pausar`: pausa `infraestructura`, con `reanudar` y `abortar` y sin rojo al
  dueño. `reanudar` exige otra verificación, con CI/suite ya certificados
  sobre el mismo C. No hay absolución que permita omitir el gancho.
- Código distinto de 0, timeout, versión/id/resultado desconocidos, JSON
  mal formado, claves duplicadas o stdout mayor que 16 KiB: misma pausa. Al agotar el plazo se
  mata el grupo del proceso; stderr se descarta. Nunca interpretar un error
  como permiso para empujar.

La llamada corre bajo el flock del carril, sólo en el efecto de promoción,
después del CI y la suite verdes sobre C y de comprobar su árbol y ancestros,
inmediatamente antes del push CAS. Después del gancho se relee el remoto y
el reloj UTC: si B cambió, su permiso no sirve; si el cambio ocurre después
de esa lectura, el lease sigue impidiendo el push sobre la otra base.
Un permiso no se guarda como certificado ni se reutiliza en otro tick.

Las autorizaciones históricas por SHA siguen válidas sin ventana. Una entrada
con ventana guarda ambos extremos junto a su head, exige UTC con `Z`, segundos
y `inicio < fin`; no admite duplicados. Sólo el observador activo incorpora
la ventana y fuerza viaje individual. Se comprueba incluso sin gancho: antes
de `inicio` espera, desde `inicio` y antes de `fin` permite comprobar el
aterrizaje, y desde `fin` pausa `infraestructura` / `pre-aterrizaje:ventana-vencida`.
Se usa la hora real previa al push, no la hora de apertura del tick: también
se comprueba después de esperar al gancho y como última lectura local antes
de entregar el control al push. El tick garantiza que esa lectura está dentro
de `[inicio, fin)`; **no garantiza que el remoto acepte la actualización antes
de `fin`**. La ventana puede vencer durante el transporte y el CAS aún puede
aterrizar C: el lease protege B, no la hora. Tras un aterrizaje acreditado se
recupera su aviso, sin cancelarlo ni emitir rojo. La garantía de hora de
aceptación requiere enforcement de la ventana en el destino; un margen local
sólo reduce la carrera. Una ventana vencida requiere que
el operador renueve la autorización del head y reanude; reanudar por sí solo
no amplía la ventana. Ningún motivo del gancho o de la ventana devuelve el PR
ni publica status `failure` o comentario de fallo.

### Operaciones pendientes y cancelación

Antes de invocar `verificar` se guarda en SQLite un diario privado con el
request, argv y plazo. Una muerte entre el gancho y el CAS deja ese registro
pendiente: al recuperar se reconcilia main; si sigue B se vuelve a verificar,
incluso si la ejecución muerta había obtenido `seguir`. Si C ya aterrizó se
cierra el diario y se recupera el aviso de aterrizaje, sin llamar al gancho
ni cancelar. El ACK de promoción guardado tampoco autoriza otro push.

Si no aterriza y hay una operación pendiente, se envía el mismo request con
`"accion":"cancelar"`; la única respuesta válida es código 0 y
`{"version":1,"id":"<la misma identidad>","resultado":"cancelado"}`.
Se cancela al pausar, abortar, caducar/perder admisión, salir de la ventana,
cambiar B, cambiar o retirar el gancho, ante un fallo del gancho o un CAS
rechazado. `esperar` conserva la operación mientras el lote y su admisión,
base, ventana y configuración sigan vigentes. La cancelación utiliza el
comando y plazo guardados, aunque ya no estén en la configuración.

El paso que confirma una pausa guarda en la misma transacción el deber
de cancelar cada apertura pendiente del repositorio. La conciliación y
la llamada al gancho ocurren fuera de esa transacción. Ni levantar la
pausa ni dejarla vencer permite reutilizar la apertura.

Antes de cancelar se reconcilia: sólo se cancela con no aterrizaje acreditado;
si main es ajeno se trae y comprueba que no contiene C. Si lo contiene, se
cierra el diario sin cancelar. Una lectura incierta o una cancelación fallida
retiene en el diario la **obligación durable de cancelar**, junto con el último
error. Esa obligación es la barrera de todo el repo: ningún tren puede hacer
push de promoción hasta confirmar `cancelado` o acreditar que C ya aterrizó.
No crea una pausa del carril. `reanudar` no la borra; armado, CI, suite,
decisiones y feedback de los demás trenes siguen avanzando hasta antes del
push. Se reintenta en cada tick y, al resolverse, el carril sigue sin otra
decisión humana. Esto también vale para una lectura incierta después del CAS:
al acreditar C se cierra el diario y sale su aviso de éxito sin cancelar.
Si el push no aterrizó y la cancelación falla, al confirmarla en otro tick se
vuelve a verificar el gancho antes de reintentar el push, sin decisión humana.
Una cancelación fallida no sustituye la lectura ni el motivo original de un
gancho o una ventana que sí exigían pausa. `pao-tren estado` muestra las
obligaciones pendientes en
`cancelaciones_pre_aterrizaje`, con id, tren, B, C y `ultimo_error`, sin argv ni
salida privada del gancho. Se hace **a lo sumo una tentativa de cancelación por id
y tick**, incluida su reconciliación. La obligación se guarda al decidir cancelar,
antes de aplicar ese límite o el presupuesto de IO; diferir la tentativa no la
borra, y volver a verificar el mismo id tampoco puede borrarla. Sólo la cierra
un `cancelado` confirmado o C acreditado como aterrizado. El fallo de una no impide intentar las
otras dentro del presupuesto compartido. La limpieza pendiente no impide
consumir decisiones ni drenar feedback de ningún tren. Antes de aplicar
`abortar` a un tren en promoción se reconcilia sin push: si C aterrizó (también
si main ya lo contiene), se registra ATERRIZADO, se emite su éxito y se rechaza
el aborto por pausa resuelta. Si la lectura sigue incierta, el aborto queda
pendiente y se reintenta en otro tick, sin cancelar ni cerrar como ABORTADO.
La política del prefijo `pre-aterrizaje:<unidad>` sólo ofrece `reanudar` y
`abortar`; estas pausas del gancho o la ventana conservan su decisión humana.
Si se acredita el aterrizaje histórico mientras se resuelve un juicio de
otro PR, `juicio --tren ID --decision reanudar` levanta la pausa del gancho
sin volver a promover. El aterrizaje ya confirmado no admite aborto.
Por compatibilidad, una pausa `cancelacion-pre-aterrizaje` guardada por una
versión anterior se levanta con `reanudar`, conservando la obligación del
diario. Los ticks nuevos no crean ni reponen esa pausa de limpieza.
Los registros se marcan cerrados, no se borran. No se promete cancelar mientras
no haya otro tick: el operador debe recuperar el diario si retira el servicio.

El implementador del gancho debe hacer `verificar` y `cancelar` idempotentes
por id, con estado y evidencia durables **antes** de cada efecto remoto.
Debe serializar esas operaciones por id, incluso si un proceso sobrevive a la
muerte de su tick; respetar el plazo y no dejar trabajadores fuera del grupo.
`cancelar` es seguro aunque la solicitud sólo se registrara y no llegara a
escribir un efecto. Debe comprobar también la identidad del destino remoto y
que C no haya aterrizado antes de deshacerlo; ante incertidumbre devuelve
error. Una operación que no puede garantizar eso requiere intervención, nunca
un `cancelado` inventado. La implementación propia del repo conserva su
evidencia detallada y cualquier dato privado fuera del diario público de eventos.

Por ejemplo, la primera llamada `verificar(id)` registra durablemente una
solicitud de preparación, la pide idempotentemente y consulta su estado. Si
todavía no está lista devuelve `esperar` inmediatamente. Los ticks siguientes
consultan la misma solicitud por el mismo id y vuelven a devolver `esperar`
hasta que esté lista; entonces responden `seguir` tras validar B..C de nuevo.
No se mantiene un proceso vivo durante toda la espera. El vencimiento durable
del tick limita ese ciclo aunque cada consulta tarde poco; el guion también
debe acotar y conservar durablemente la vida de su operación remota. Si se
abandona el intento, `cancelar(id)` lo deshace con seguridad. Una reanudación
tras cancelación confirmada abre otro plazo total, pero vuelve a verificar:
el mismo id no puede reutilizar un permiso ni eludir la idempotencia.

Sin `pre_aterrizaje` y sin ventanas se conserva el comportamiento previo.
Sombra, `entregar` y `tick --seco` no ejecutan el gancho ni su cancelación,
conservan la interpretación histórica de `heads_autorizados` (sólo SHA
literales), no importan ventanas a sus vistas y mantienen los mismos eventos
byte a byte.
U18 no cambia ninguna inscripción ni activa repos.

Para activar un repo que requiere verificación previa se necesita el gancho
configurado y un guion propio que cumpla este contrato. Ese guion y su prueba
de contrato sobre el entorno real pertenecen al repo consumidor; PAO provee
y prueba el protocolo genérico.

`tests/remoto-u18.sh`, llamado desde `tests/remoto.sh`, exige seis regresiones
por aserción sobre `a1d24ec1` y su éxito después. Usa ticks, un origen git real,
un guion falso y una muerte de proceso entre verificación y push. También
compara los eventos de sombra, entrega y `--seco` de ambos árboles fuera
de la formación de lotes, con un gancho declarado que no debe ejecutarse.
La suite cubre cancelación,
recuperación del push con ACK perdido, timeout y expiración durante el gancho.
`tests/remoto-u18-injerto.sh` añade seis regresiones por aserción contra
`c06a9c70`: aborto y feedback con limpieza persistentemente fallida,
cancelación por id/tick con reloj y transporte falsos, espera durable,
configuración productiva con el nuevo plazo total y ventana individual
(los otros PR siguen admitidos), y lectura final del reloj local. La ventana
individual ya existía en esa base; su regresión de composición falla antes
porque el contrato anterior rechaza `espera_max_s`. Se prueba además el límite
documentado con un transporte que acepta el push cuando ya venció la ventana,
y el presupuesto compartido entre identidades y entre verificar/cancelar.
`tests/remoto-u18-r1.sh` exige tres regresiones por aserción contra `4498b3dd`:
aborto y reanudación con cancelación fallida dejando avanzar armado/CI/suite,
reanudación del mismo tren sin saltar la barrera, y aborto tras recuperar una
lectura incierta del CAS sin perder el éxito. La suite comprueba además el
aborto que espera acreditación y C contenido en un main posterior.

## Ventanas y avisos de migración

`pao-tren ventanas [--repo R ...] [--seco] [--config RUTA]` da las ventanas de
migración y avisa al dueño del PR cuando su migración choca con `main`. Sin
`--repo` recorre los repos inscritos activos cuya config trae el bloque
`ventanas`; con `--repo` recorre esos, y sin `--seco` exige que estén activos
(si no, sale con 2). Cada repo se lee de su checkout `git`.

```json
"ventanas": {"migraciones": ["apps/api/drizzle/"], "duracion_h": 72}
```

Cada directorio de `migraciones` es un journal de drizzle independiente. Un
head puede tocar varios; los valida todos. `duracion_h` es 72 por omisión y
debe pasar de 6 h, el margen con que se renueva una ventana que se acaba.

**Reglas.** Decisión de Felix del 2026-11-26: las ventanas se dan solas, sin
preguntarle, y renumera quien aterriza segundo. Un head vivo (entrada sin
terminal y no rechazada) que toca un directorio recibe
`{"head": SHA, "ventana": {"inicio", "fin"}}` en `heads_autorizados` si, en cada
directorio que toca:

- las entradas del journal de `main` son un prefijo intacto del suyo;
- las altas siguen el idx de `main` y, aparte, el prefijo del tag de `main`
  (en un journal con una migración manual, como el `0023a` de Hasito, el
  prefijo va por delante del idx: el siguiente número sale del último tag, no
  del idx), con `when` creciente y el `.sql` presente;
- cada snapshot nuevo, que se busca por el prefijo de su tag, encadena su
  `prevId` al anterior (una migración sólo de datos no trae snapshot) y no
  repite `id`;
- no toca otras migraciones que `main` ya tiene.

La ventana no autoriza nada más. Un head de `heads_autorizados` salta también
la retención por categorías sensibles y por `etiquetas_alto_riesgo`. Por eso
sólo la recibe el head que ya tenía OK, o el que no es sensible ni de alto
riesgo, o el que trae el APTO doble. Regla de Felix del 2026-11-27, 2026-11-28
y 2026-12-11: el APTO de la entrega (ruta local o JSON en línea) trae en
`revisores` dos APTO high sobre ese head, uno de `opus` y otro del asiento de
Sol (`ASIENTO_SOL` en `ventanas.py`: hoy `gpt-6.3-astra`, `gpt-6.2-sol`,
`sonnet-5.6`, `opus-5.6` y, por las entregas ya firmadas, `sonnet-5.5` u
`opus-5.5`: el campo entero es el nombre, quizá con una sola nota cerrada al
final, como `sonnet-5.5 (sustituye gpt-6.2-sol)`; `opus-5.5` no admite `opus-5.50` ni
`opus-5.5-20261211`). Si los dos son Opus, cada entrada nombra en `reporte`
el informe de su revisión y los dos difieren. Sin eso cuentan como un solo
veredicto. La regla no vence. Hasta el 2026-12-27 10:15Z el asiento de Sol
acepta también `fable-5.2` (`ASIENTO_SOL_HASTA`): Felix decidió el 2026-12-23
que, sin cuota de GPT, revisan «Opus y Fable» «En todos los proyectos». Desde
esa hora una pasada ya no autoriza con ese par, aunque la entrega sea anterior,
y lo autorizado antes conserva su permiso. Con migración recibe ventana; sin
migración entra como `{"head": SHA}`. La vieja preautorización por número de PR
venció el 2026-11-29 y ya no existe.

**Escritura.** Cada repo tiene una pasada a la vez: toma
`ventanas/<owner>__<repo>.lock` antes de planear y lo suelta después de guardar
el estado, para que dos pasadas no se borren lo que registraron. Escribe bajo
`config.lock`, el candado de quien edita la config, más el del programa en modo
compartido. No espera a los ticks. Cada tick lee la config una sola vez al
empezar y termina con la que leyó; el siguiente ve la nueva. Un gancho puede
releerla antes del push, como el de Jale, y entonces decide con los permisos
vigentes. Los dos casos son seguros porque el reemplazo es atómico y `ventanas`
sólo agrega entradas o renueva las que están por vencer: nunca quita una ni
acorta su fin. Una ventana nueva vale desde el segundo en que se escribe, así
que un gancho que ya la ve decide lo mismo que decidiría el tick siguiente.
Sólo la frenan `pao-tren candado`, que cubre una instalación, y otra pasada.
Reintenta los candados cada 2 s, hasta 25 min desde que empezó, y si no los
consigue sale con 75 sin escribir la config, sin registrar eventos y sin
guardar el estado. Los avisos al dueño sí pudieron publicarse antes de intentar
`config.lock`; el marcador del comentario evita repetirlos en la pasada
siguiente. Abre la transacción de los eventos antes de tocar la config, así que
con el ledger ocupado no publica nada. Bajo el candado relee la config, salta
un head cuyo OK previo se retiró después de planear o que ya recibió otra
ventana, agrega o renueva las demás, guarda un respaldo
`config.json.antes-ventanas-<UTC>-<owner>__<repo>` (con `-N` si el nombre ya
existe, para que dos repos en el mismo segundo no se pisen), reemplaza de forma
atómica y deja modo 0600. Una pasada repetida no escribe ni respalda. Con
`--seco` sólo imprime, por repo, `main`, `plan` (head → PR), `sin_ventana` y
`apto_doble`; no escribe config, estado, eventos ni comentarios.

**Estado y eventos.** El estado propio vive en
`${XDG_STATE_HOME:-~/.local/state}/pao-tren/ventanas/<owner>__<repo>.json`: los
motivos ya registrados, los avisos ya publicados y, por head, la procedencia de
las autorizaciones por APTO doble. Lo que hace va al ledger como eventos, que
el resumen diario puede contar:

- `ventana-dada`: `pr`, `head`, `inicio`, `fin`, `main`, `apto_doble`.
- `autorizado-apto-doble`: `pr`, `head`, `con_ventana`, `apto` (hasta 500 car.).
- `ventana-negada`: `pr`, `head`, `main`, `motivo`, `directorio`. Una vez por
  head y `main`; no se escribe para un head sin migración.

Motivos: `journal-no-sincronizado-con-main`, `toca-drizzle-sin-alta-en-journal`,
`idx-no-consecutivo:<tag>`, `tag-no-consecutivo:<tag>`, `when-no-creciente:<tag>`,
`snapshot-mal-encadenado:<prefijo>`, `snapshot-id-repetido:<prefijo>`,
`toca-migraciones-de-main:<archivos>`, `sensible-sin-ok-de-felix:<categorías>`,
`alto-riesgo-sin-ok-de-felix`, `head-distinto-al-del-pr` y
`lectura-fallida:<clase>`. Un journal mal formado (`when` que no es número,
`entries` nulo, tag que no es texto) niega sólo ese head como
`lectura-fallida:<clase>`; un repo que falla no corta la pasada de los demás.
Un head que ya tiene ventana vigente también se revisa: si otro PR aterrizó
primero, recibe el aviso y el evento `ventana-negada`, pero no se le planea nada
ni se le quita la ventana. Los renombres cuentan con su ruta vieja (`git diff
--no-renames`), como en el tick.

**Aviso al dueño.** Los motivos que corrige el dueño del PR (los ocho de
migración: del journal desincronizado a `toca-migraciones-de-main`; no los de
OK ni las lecturas) publican un comentario en el PR, con el mismo
marcador y la misma reconciliación contra GitHub que el feedback (`feedback.py`):
la clave viaja en el comentario, así que perder el estado no lo duplica. Es uno
por head, motivo y directorio. Con `journal-no-sincronizado-con-main` la
clave incluye el último idx de `main` en ese directorio: dice qué migraciones
ya ocupan el número del PR, qué número le toca a cada una de las suyas
(`0003_x` pasa a `0004_x`) y repite la regla «renumera quien aterriza segundo».
Un `main` nuevo que mueve el journal da otro comentario; uno que no lo mueve,
no. Si GitHub falla, el aviso se reintenta en la pasada siguiente y la pasada
sale con 2.

**LaunchAgent.** Un solo agente para todos los repos:

```sh
python3 -I fleet/tren/instalar.py --ventanas --cargar
python3 -I fleet/tren/instalar.py --ventanas --retirar
```

Instala `local.pao.tren.ventanas` (cada 120 s, al cargar y luego `pao-tren
ventanas`). No se combina con `--repo`, `--activo` ni `--vigia`. Con
`--retirar` hace bootout y renombra el plist, sin borrarlo.

**Migración desde el guion suelto.** Esto reemplaza a `ventanas-auto.py` y a su
`local.tren.ventanas-auto`. El orden al instalar: agregar el bloque `ventanas`
a la config de cada repo, `bin/pao sync`, descargar el LaunchAgent viejo
(`launchctl bootout gui/$UID/local.tren.ventanas-auto`) y sólo entonces cargar
el nuevo. Así no hay dos procesos escribiendo la misma config. El plist y el
guion viejos no se borran.

`tests/test_ventanas.py` prueba todo con repos git temporales y sin GitHub.
Su prueba de equivalencia corre el guion viejo (copia en
`tests/ventanas_referencia.py`, que se borra con su plist) y el nuevo sobre los
mismos datos y compara el plan y los motivos. La referencia importa
`apto_doble` de `ventanas`: la equivalencia cubre el journal, el permiso y el
plan, y la regla del APTO doble tiene pruebas propias.

## Adaptador de caja

La configuración privada por repo admite `"adaptador": "caja"` con
`"lanzador"`, la ruta absoluta a `scripts/tren/lanzador` del checkout de caja.
Ese lanzador habla el contrato de Hasito: recibe los mismos argumentos y
escribe recibos `suite-resultado@1` y `suite-repeticion@1`. Por eso PAO usa la
clase `Hasito`. Cambian dos cosas. El estado vive en
`$XDG_STATE_HOME/pao-tren/caja`. El comando de reproducción que publica cada
devolución nombra `scripts/tren/lanzador`. Caja ignora `lanzador_hasito`, así
que sin `lanzador` la selección falla. Esta selección no inscribe ni activa el
repositorio.

```json
{
  "remoto": "https://github.com/owner/caja.git",
  "adaptador": "caja",
  "lanzador": "/path/to/caja/scripts/tren/lanzador"
}
```

mitote (SEN-9205) usa el mismo contrato y el mismo comando de reproducción con
`"adaptador": "mitote"`. Su lanzador corre la suite en el desk y nombra la parte
`mitote-desk`. El estado vive en `$XDG_STATE_HOME/pao-tren/mitote`. Como Jale,
mitote nace con la pausa `etapa-1`, que levanta Felix.

## Adaptador de Jale (U9)

La configuración privada por repo admite `"adaptador": "jale"`, `"lanzador"`
(ruta absoluta a `scripts/test-hosts/run-remote.sh`), `"host"` (por defecto
`"auto"`) y `"modos"` (por defecto `["contract", "e2e"]`). La configuración
actual de Hasito con `lanzador_hasito` sigue siendo válida. Esta selección no
inscribe ni activa repositorios.

`"host": "boat"` envía ambos modos al pool de Boat. Para elegir por modo, usa
`"host": {"contract": "auto", "e2e": "boat"}`. Los valores aceptados son
`auto`, `mini`, `desktop` y `boat`. El mapa debe incluir todos los modos
configurados y sólo puede tener claves `contract` y `e2e`.
Tras confirmar el estado del tick activo y antes de drenar sus efectos,
`"boat_pool"` (por omisión `~/.local/bin/boat-pool`) reserva por 30 min los
modos Boat del lote que necesita pruebas. Al certificar o vencer el plazo
libera la reserva. Al relegar un lote o cerrar un lote certificado, guarda
con el cierre un vencimiento inmediato y reintenta la liberación hasta
confirmarla o alcanzar el TTL. Para los demás cierres, el tren fija su
vencimiento de relevo a 300 s, intenta guardarlo y pide el recorte con
`reservar --vence` aunque falle el registro. Cada tick reintenta los recortes
vigentes. Boat conserva el menor vencimiento aplicado y deja de contar la
reserva al alcanzarlo. Si el tren muere después de guardar el cierre y antes
de guardar el vencimiento y llamar a Boat, el primer tick que recupere el
cierre fija los 300 s desde ese tick. Si se recupera en el tick siguiente,
el relevo se desplaza una cadencia.

El tren renueva al vivo aunque falle un recorte. Tras confirmar la reserva
del vivo, o en pausa, el tick intenta liberar los terminales del relevo. En
pausa también libera la reserva del vivo, incluida una pausa guardada al
drenar. Cuando pasa el vencimiento de un relevo, el tren pide liberar su
reserva hasta confirmarlo o hasta 1800 s después de ese vencimiento. Si
Boat sigue caído, la reserva larga vence por su TTL de 1800 s desde la
última renovación. Para actualizar ambos programas, sigue
[Instalar una versión nueva](#instalar-una-versión-nueva).

`"boat_esperar_s": 180` fija cuánto espera Boat un lugar con prioridad
`tren`. Al agotarse la capacidad mantiene el pendiente con la misma identidad.
Un rechazo previo por `puerta` permite al lanzador usar el desk en una suite
o repetición compatible. Un fragmento explícito espera en Boat. Un 69
posterior al despacho exige seguir consultando la carga. El plazo acepta enteros entre
0 y 7200 y vale 180 por omisión. Las repeticiones filtradas usan el host de
su modo. En Boat piden el lugar con la misma prioridad y la misma espera que
la suite. Esto exige un
lanzador de Jale que emita en Boat el recibo parcial de una corrida filtrada
(SEN-7601) y VMs preparadas con esa revisión: sin él, la repetición termina
sin recibo y el tren se pausa con `salida-sin-recibo`.

`"boat_esperar_no_sano_s": 900` activa una sonda de hasta seis segundos
que comparten las corridas nuevas de Boat del mismo tick. Conserva
`boat_esperar_s` si los grupos del desk están en ejecución y la carga de un
minuto es menor o igual a `nproc`. Si el desk
está saturado, un grupo está en pausa o la sonda falla, el lanzador usa la
espera configurada y, si el pool sigue lleno, conserva el pendiente.
La espera debe estar entre `boat_esperar_s` y 7200 segundos.
`desk_host` indica el alias SSH y vale `"desk"` por omisión. `desk_grupos`
vale `["pesadas", "jale"]` por omisión. El registro de la corrida guarda
el motivo, la carga y la espera elegida en `salud-desk.json`. Al reanudar
una corrida con el mismo `SEN_RUN_ID`, se conservan su decisión y su espera.
Sin la clave `boat_esperar_no_sano_s`, se usa directamente `boat_esperar_s`.

`"prelanzar": true` adelanta todos los modos configurados de Jale al tick que
publica C y pide su CI. La clave es booleana, vale `false` por omisión y se
lee en cada tick. Apagarla surte efecto en el tick siguiente sin instalar.

`"deduplica_clave"` lista los hosts de Jale cuyo destino deduplica por
`REMOTE_RUN_CLAVE`. Vale `[]` por omisión. Hoy sólo el desk deduplica. La Mini
y Boat rechazan la clave con 2, y Boat la recibe como `SEN_RUN_ID` y no como
`REMOTE_RUN_CLAVE`. Al crear un registro de un host declarado, el adaptador
escribe `deduplica.json` con el plazo. Jale sale con 79 cuando suelta la espera y
la tarea sigue en ejecución en el desk. Escribe entonces
`REMOTE_RUN_ESPERA=soltada` en el log. El adaptador lee un 79 como espera
soltada si el log trae esa línea o no trae `RECIBO`, aunque traiga bytes no
UTF-8 de la salida de pruebas. Un 79 con recibo y sin esa línea es la salida de
la suite y se lee como cualquier otro código: con bytes no UTF-8 es un
`recibo-malformado`. Con
`deduplica.json`, la clave en el entorno del lanzador y un log que publica la
tarea (`PUEUE_ID` y `PUEUE_REF`) y la línea de la espera soltada, el coordinador
abre una ventana. Copia el log a `corrida-79.log` y relanza el mismo argv con la
misma clave. Entre un intento y el siguiente espera 1 s, y la espera se duplica
hasta un tope de 60 s.

Sólo cierra la ventana un relanzamiento cuyo log prueba el reenganche. El
relanzamiento tiene que reescribir el log: el coordinador compara el inodo, el
tamaño y las marcas de tiempo de antes y después, no el contenido, porque dos 79
seguidos pueden dejarlo idéntico byte a byte. El log tiene que publicar la tarea
de la ventana con `PUEUE_REENGANCHE=<id>`, como lo imprime `run-suite.sh` al
encontrar la clave. Vale también la cadena del relevo: el tramo rápido publica la
tarea de la ventana con su `PUEUE_REENGANCHE=<id>`, pasa el tope y
`REMOTE_RUN_RELEVO:` lleva a una tarea del carril normal. Desde ahí la tarea de
la ventana es la del relevo. Su salida, si no es 79, pasa a `codigo.json` como
en cualquier corrida. Un 79 probado renueva `corrida-79.log` y sigue en la
ventana. Una salida sin esa prueba no liga el resultado a la tarea, que puede
seguir viva. Por ejemplo, el 64 de un lanzador desfasado, que sale sin abrir el
log, o un transporte caído que lo dejó truncado. El coordinador aparta ese log
como `reenganche-N.log` y repone el del 79, para que la recuperación siga
encontrando la tarea. No lo aparta si todavía publica la tarea de la ventana o si
soltó la espera de otra tarea, que sigue viva. Tras 255, 127 o 75 vuelve a
intentar dentro de la ventana. Cualquier otra salida sin prueba, incluido un 0,
cierra la ventana con 79. La ventana también cierra con 79 al agotar
`"plazo_79_s"`, que acepta enteros de 0 a 7200 y vale 1800 por omisión.

Mientras espera, el registro no tiene `codigo.json` y el vigía no adelanta el
tick. La ventana queda en `espera-79.json` con `desde`, `reenganches`, `tarea`,
el `estado` (`pausa`, `relanzando` o `cerrada`) y el `ultimo` código visto. Si
el coordinador muere en la pausa y el destino resuelto sigue igual a
`destino.json`, el siguiente sigue la misma ventana sin reiniciar su plazo. Si
murió con un relanzamiento en curso, o cambió el destino, falta el dato del
destino o la ventana es ilegible, repone el log del 79 y sigue la
`recuperacion` normal sin relanzar. Si vence el plazo, o el destino no
deduplica, el coordinador guarda 79 en `codigo.json`. El adaptador lo
lee como `Incompleto(79)`, que pausa el tren con `necesita-juicio`
(`incompleto-invalido`) sin gastar relanzamientos automáticos ni abrir otra
clave. El 79 tiene prioridad sobre los rechazos, los 75 y los resultados
inválidos de los otros modos o intentos. Mientras exista `espera-79.json`, un
64 se lee como `salida-sin-recibo` y no como rechazo relegable. La tarea puede
seguir viva en el host. Antes de `absolver`, que abre una suite nueva, confirma
en el desk que terminó o cancélala. Reanudar con `reenganchar` una ventana
vencida vuelve a dar 79 sin relanzar. Una cancelación pedida en la pausa entre
reenganches no alcanza la tarea. El coordinador deja
el acuse `espera-soltada` y el aviso lo registra como `error_cancelacion`. Si la
cancelación llega durante un relanzamiento, el INT alcanza al lanzador. Si éste
sale 130, Jale canceló la tarea: el acuse queda en `senal-enviada` y la ventana
cierra con 130. Con 75 Jale no lo confirmó, y el acuse vuelve a ser
`espera-soltada`.

`"repeticiones_paralelas"` acepta enteros de 1 a 8 y se lee en cada tick.
Con 1, el valor por omisión, los intentos corren en serie. Con un valor N
mayor, cada efecto `repetir` adelanta reproducciones de la tanda hasta
completar N vivas: cuentan la pendiente y las adelantadas de la tanda cuyo
coordinador sigue vivo. Una adelantada que ya terminó no ocupa lugar ni se
vuelve a lanzar. Si uno de los dos intentos simultáneos de una reproducción
no deja un resultado utilizable (un rechazo del lanzador, un 75 o un recibo
inválido), el efecto recoge antes el otro intento. Si ese intento deja un
resultado de producto válido, queda en la caché y el intento
siguiente no lo vuelve a lanzar. El efecto devuelve el resultado del primer
intento que impide la repetición, en orden de intento, salvo un rechazo del
lanzador como `recibo-malformado`, que gana sobre un 75 pendiente en
cualquier orden: el rechazo es definitivo y el 75 sólo pide esperar. Mientras algún
coordinador sigue vivo, el efecto queda en ejecución y el siguiente tick
vuelve a consultar sus registros. Un lanzador que sale por un envío sin
confirmar puede dejar su tarea en la cola del host.

### Checkout del operador

`checkout_operador` es un campo opcional del objeto de configuración privada
del repositorio. Contiene la ruta absoluta a la raíz de un checkout del
repositorio de producto. Al configurarlo, el tren ejecuta el lanzador
(`lanzador` o `lanzador_hasito`) y cada ruta absoluta de
`pre_aterrizaje.comando` situada dentro del checkout desde su ruta equivalente
en un snapshot. Esto incluye el primer elemento del comando. El intérprete
del sistema y las configuraciones privadas externas conservan sus rutas.
Al omitir el campo se ejecutan las rutas configuradas directamente.

`repo_operador` es otro campo opcional. Contiene la ruta absoluta al
repositorio Git del que `checkout_operador` es worktree, y exige que
`checkout_operador` exista. Con él, el tick repara el checkout si falta, en
vez de pausar. Antes de usarlo (snapshot, transferencia de commits y
validación de un argv guardado) comprueba que la ruta de `checkout_operador`
no sea un symlink y que sea la raíz de un worktree Git de `repo_operador`.
Si el checkout es válido pero su `--git-common-dir` no es el de
`repo_operador`, no recrea nada y pausa en
`checkout-operador:repo-distinto`: la configuración apunta a otro
repositorio. Si el checkout no es válido, hace esto:

- Un symlink en la ruta configurada, colgante o no, es un ocupante: el tren
  no lo sigue ni lo sustituye y pausa en `checkout-operador:checkout-ocupado`.
- Un `worktree add` que murió a medias deja el registro con
  `locked initializing`. El checkout no cuenta como válido. El tick
  desbloquea ese registro, lo quita con `worktree remove --force` y recrea el
  checkout con todas las comprobaciones. Sólo lo hace con ese motivo exacto,
  sólo en el registro de esta ruta y sólo si la ruta está vacía o contiene el
  worktree a medias (su `.git` es un archivo); con otro contenido pausa en
  `checkout-operador:checkout-ocupado` sin desbloquear nada. Se pierde lo que
  hubiera dentro de ese worktree a medias, también lo no versionado. Git no
  distingue el `add` del tren de uno manual en curso en la misma ruta: si
  coinciden, fallan los dos y el tren pausa; tras `reanudar`, el tick lo
  recrea. No recrees el checkout a mano mientras el tick corre.

- Ruta ausente o directorio vacío: trae el SHA de `main` al repositorio
  principal, igual que `traer`, y corre `git worktree add --detach <ruta> <SHA>`.
  Comprueba que HEAD sea ese SHA y el árbol esté limpio antes de seguir.
- Registro huérfano de esa ruta (registrada, sin directorio): el mismo
  `worktree add` lleva `--force` y sustituye sólo ese registro. No corre
  `git worktree prune`: los demás registros del repositorio compartido
  quedan intactos.
- Ruta con contenido que no es un worktree: no borra nada y pausa en
  `checkout-operador:checkout-ocupado`.
- Registro bloqueado (`locked`) con cualquier otro motivo: no lo fuerza y
  pausa en `checkout-operador:registro-bloqueado`.
- Cualquier fallo de Git al recrear pausa como siempre
  (`checkout-operador:git-del-operador`, `sha-no-disponible`,
  `checkout-no-valido`).

Cada recreación exitosa queda en el ledger como evento `juicio-automatico`
con `causa: "checkout-operador"`, la ruta, el SHA, si había registro
huérfano y si venía de un intento incompleto. No pausa el tren. Si ya hay 3
recreaciones en la última hora, la siguiente falta del checkout pausa en
`checkout-operador:recreacion-reincidente`: el checkout se sigue borrando y
una persona debe mirar por qué. Con el tope alcanzado, `reanudar` vuelve a
pausar en `recreacion-reincidente` en el mismo tick, hasta que venza la
ventana o alguien recree el checkout a mano. Sin `repo_operador` el comportamiento no
cambia: el checkout ausente pausa en `checkout-operador:git-del-operador`.

Para prelanzar, iniciar, reanudar o repetir trabajo de suite, el tick lee el SHA de
`refs/heads/main` del remoto explícito del tren. Para el gancho usa el mismo SHA
que la reconciliación previa acreditó como base del CAS. Si falta el objeto,
el tren lo trae a su almacén bare y lo transfiere desde ahí al repositorio del
operador, bajo `refs/pao-tren/operador/<SHA>`. La elección del SHA y la
transferencia local son independientes de los remotos del checkout del
operador. Antes de cada lanzamiento de Jale, el tren transfiere de la misma
forma el commit que se prueba, como el C recién armado en su clon. El export
de Boat lee ese commit del repositorio del snapshot y, sin él, cae al desk con
`export-ValueError`. Si la transferencia falla, el tren pausa en
`checkout-operador:sha-no-disponible` sin lanzar. Al prelanzar, sólo registra
el aviso, como cualquier fallo del snapshot. La pausa sólo llega si la
transferencia vuelve a fallar y el lote llega a `iniciar-suite`.
Jale conserva la comprobación de `origin/main` de su lanzador. Si
entra un cambio del lanzador tras fijar el SHA, el 64 pausa la vía en
`lanzador-rechazo` y el nuevo intento toma otra lectura de `main`.

El tren reserva en el ledger la ruta del worktree desacoplado por SHA antes
de crearlo. Lo marca completo después de comprobar el HEAD, el árbol limpio
y el destino de cada ruta mapeada, incluidos sus symlinks. Si la creación
queda a medias, el próximo intento recupera la ruta reservada. Una ruta
ocupada sin reserva produce la pausa `checkout-operador:ruta-ocupada` y el
ocupante se conserva. Cada corrida guarda su argv antes de ejecutar. El
reenganche y la recuperación usan el argv guardado, también para registros
anteriores a los snapshots. Tras un 75 de Hasito, un intento nuevo valida
los argumentos contra el registro anterior y usa el lanzador que permite
la configuración vigente. El diario del gancho guarda el comando
verificado para reconsultarlo o cancelarlo.

Al final de cada tick activo, la limpieza conserva el snapshot más reciente
del repositorio, los que usan los trenes no terminales y los de los diarios de
pre-aterrizaje pendientes. Tras el cierre de un tren, conserva los snapshots
con lanzamientos todavía activos. Si falta un recibo terminal y no se puede
determinar si el proceso sigue vivo, los conserva 24 horas desde que el tren
quedó terminal. Quita los worktrees limpios restantes con
`git worktree remove`; si el directorio de un snapshot ya no existe, quita
sólo su registro. No corre `git worktree prune`: el repositorio del operador
puede ser compartido y la poda borraría registros de worktrees ajenos. Los
worktrees sucios se conservan para inspección. Si el SHA o el snapshot fallan, el
efecto y la pausa `infraestructura/checkout-operador:<estado>` se registran
juntos, salvo al prelanzar, cuando se registra un aviso. `reanudar` vuelve a
intentar el efecto y `abortar` aplica el cierre habitual del tren.

Un push a `main` de Jale despliega a producción y aplica migraciones, así que
con `"adaptador": "jale"` el bloque `pre_aterrizaje` (U18) es obligatorio. Sin
él, la promoción pausa `infraestructura` / `pre-aterrizaje:configuracion-ausente`,
sin push ni rojo. El tick sigue limpiando el diario, drenando feedback y
consumiendo decisiones: retirar el bloque cancela la operación pendiente con
el comando guardado, como en U18, y detiene el carril antes del push.

Jale corre los modos configurados en paralelo sobre C sin filtros. Valida el
SHA, modo, selección, firmas, orden, unicidad, cobertura y código de salida
de `jale-recibo@1`.
Cada fallo conserva su firma sin declararlo preexistente; la atribución
requiere dos observaciones sobre C y dos sobre B. Las repeticiones usan la
ruta exacta como único filtro, guardan duración y versiones del entorno en
cada intento y reutilizan la evidencia de B por `(B, modo, unidad)`. El
adaptador publica los subconjuntos antes de lanzarlos con una ref estable por
tren y commit; los registros de repetición pertenecen al tren y la solicitud,
y la caché de B guarda por intento sólo punteros a recibos válidos sin 75. El
contrato identifica la definición por modo y ruta; no acredita igualdad del
contenido del archivo entre commits. En e2e, un recibo con código 0 puede
traer unidades `falla` cuando el juicio contra la base de main las dio por
compartidas; el adaptador las trata como fallos que la atribución repite. En
contract, una `falla` exige un código distinto de 0.

Con `prelanzar` habilitado, los modos empiezan al pedir el CI. Cuando
`iniciar-suite` observa CI verde y miembros admitidos, confirma los registros
especulativos y recoge las corridas. La confirmación es durable y permite
recuperar los resultados tras una caída del tick. Una salida 75 de una
corrida sin marca de cancelación que se produzca antes del verde ocupa la
primera reanudación cuando `iniciar-suite` la consume. Cada modo con recibo
válido y código distinto de 75 se conserva en caché para la reanudación.

Si `solicitar-ci` se reintenta tras la muerte de un tick, vuelve a prelanzar
sobre el mismo registro, salvo que ese tick ya lea en rojo el CI de esa
misma solicitud. El rojo de una solicitud anterior no lo impide: al reanudar
una pausa `ci-sin-resultado` se publica otra solicitud y se prelanza, salvo
que main haya dejado atrás la B del lote, que entonces se rearma.

Hasito también admite `"prelanzar": true` en el bloque del repositorio.
Por omisión está apagado. Antes de activarlo, instala un lanzador que admita
`--adelantar` y `--cancelar-suite` (SEN-8625). Al pedir el CI, el lanzador
despacha las partes independientes y espera el crédito para `gate-repo`.
En verde, `iniciar-suite` usa el mismo comando. Si el adelanto sigue vivo, o
ya publicó un 0 o un 1 sin cancelación, el lanzador recoge ese mismo despacho.
Ante CI rojo, cierre del lote o cambio de candidato, el adaptador pide la
cancelación por SHA con el comando guardado. Un 75 deja el pedido pendiente
para el siguiente tick. El lote puede cerrar mientras se cancela.

Apagar la clave sólo impide adelantos nuevos. Un adelanto que ya existe se
confirma con su mismo comando o se cancela, y los pedidos de cancelación
pendientes se siguen reintentando hasta el 0.

La opción `"reserva_boat": true` en el bloque del repositorio de Hasito
reserva la clase `suite-linux` al formar el lote, antes del CI. Está apagada
por omisión. Primero integra en la rama principal de Hasito el lanzador
que admite `SEN_BOAT_PRIORIDAD` y `SEN_BOAT_ESPERAR`. Después activa la opción
entre dos lotes: un lote ya formado conserva el snapshot del lanzador anterior.
Un lanzador anterior pide con prioridad `suite` y el cupo reservado puede
impedir que arranquen todas sus partes.
Con la reserva activa, el tren pasa `SEN_BOAT_PRIORIDAD=tren` y
`SEN_BOAT_ESPERAR=180` al lanzar, relanzar o reanudar la suite, incluido el
prelanzamiento, y al lanzar o reanudar una repetición. `boat_esperar_s`
permite configurar la espera del pedido de Boat con un entero de 0 a 600
segundos.

Mientras la reserva sigue viva, el pool guarda un lugar de `suite-linux`
para el lote y los pedidos ajenos al tren ceden. Una suite de sesión entra en
un solo lugar y sus demás partes van al desk. Una dirigida lanzada a mano a
Boat sale con 75 aunque quede un lugar físico libre, y se relanza en el desk
o al cerrar el lote.

El lanzador devuelve tal cual sólo un resultado 0 o 1 ya publicado. Un
adelanto que salió con 64 o 75 no deja resultado reutilizable: en verde,
`iniciar-suite` repite el comando y el lanzador abre un despacho nuevo, con
tareas nuevas, así que ese 64 o 75 no cuenta contra el lote. Antes confirma
que lo que dejó el despacho anterior ya no corre. Mientras no lo confirma,
sale con 75 sin línea `SUITE veredicto` y sin arrancar nada. El efecto falla
entonces por infraestructura con el detalle `despacho-aplazado`, guarda en
`lanzador.log` del registro lo que explicó el lanzador y no deja recibo. El
siguiente tick repite el mismo comando.

En el primer lote de Hasito, coteja la hora de publicación de C con la de
los primeros despachos. En verde, comprueba la identidad del despacho y del
resultado que recoge `iniciar-suite`. Si el lote cierra antes del verde,
revisa `cancelacion.json` en el registro del adelanto y confirma en los
hosts que se liberaron sus tareas y reservas.

Si falla el prelanzamiento, `prelanzamiento-fallido` registra el tren y
el error, y la solicitud de CI se completa. Cuando el tren pasa a
`Terminal`, el tick pide cancelar sus suites y repeticiones vivas, tanto
confirmadas como especulativas. Cada coordinador lee la solicitud durable
bajo el candado de su corrida, señala al lanzador que creó y conserva
el candado hasta que éste sale. En un destino que deduplica por clave
(`deduplica_clave`, con `REMOTE_RUN_CLAVE` en el entorno) manda INT y lo
repite cada segundo mientras el lanzador vive. Ahí Jale responde a un TERM
recibido después de «Running» soltando la espera (79), y la tarea sigue en el
desk. INT cancela en cualquier estado. bash descarta un INT dirigido a su PID
que llega antes de sus trampas, mientras espera a un hijo en primer plano. Por
eso se repite. En los demás destinos manda TERM una vez, como antes.
La corrida pedida para cancelación queda fuera de los reintentos
y su salida queda sin consumir. Los eventos `suite-prelanzada-sin-leer` y
`suite-sin-leer` registran en el mismo paso el modo, la clave (si llegó a
escribirse), si ya había terminado al observarla, si se pidió cancelar y si
el candado quedó libre dentro del plazo. Si el cierre se reintenta antes de
confirmarse en SQLite, el tick recupera las solicitudes de cancelación ya
escritas, conserva `terminada=false` para esas corridas y vuelve a comprobar
los candados.
`cancelacion_confirmada` indica que el lanzador salió y soltó el candado.
La liberación del recurso en el host depende del lanzador. Los errores de
cancelación se registran en ese aviso.

El tick espera hasta 30 s en total por los candados, con tope en el
segundo 110 desde el arranque. Si ya alcanzó el tope, pide la cancelación
y comprueba los candados sin dormir. Si quedan ocupados, el siguiente
lote puede publicar el CI y conserva en disco el prelanzamiento aplazado.
El primer tick elegible lo ejecuta cuando los candados se liberan y el
lote sigue esperando CI con sus miembros admitidos.
Una pausa por sí sola conserva las repeticiones adelantadas. El reductor
sólo consume su salida cuando pide la repetición y el efecto la confirma
con los miembros admitidos.

Boat atrapa TERM, pide la cancelación de la corrida despachada y al salir
llama a `pool.soltar`. Si el pool no confirma la liberación, el arriendo
vence por su TTL. En `desktop`, INT pide cancelar la tarea identificada
de Pueue; TERM sólo la cancela antes de «Running». Si Boat ya cayó a `desktop`, la corrida sigue en el desk
(SEN-7715). `auto` hereda el comportamiento del host que elige. El
lanzador de `mini` usa transporte SSH directo y carece de cancelación en
el host. Los coordinadores de la versión anterior sólo leen `cancelar.json`
en registros prelanzados. Antes de instalar, espera a que salgan las corridas
vivas o cancélalas a mano.

La suite de Jale libera el candado del carril al final del tick que lanza
o consulta los coordinadores. Mientras siga vivo algún modo o intento,
la fila de la outbox queda en `ejecutando`. Cuando hay resultado, el
siguiente tick lo recoge del registro durable. Con el vigía instalado,
`Corriendo` y `Diagnosticando` pueden adelantar ese tick en el siguiente
sondeo de 20 s, sujeto a las guardas del vigía. En `EsperandoCI` (también
durante la suite inicial) el vigía sólo usa la señal de CI. La cadencia
ordinaria del tick sigue siendo de 120 s para las recogidas que el vigía
no adelanta y para las instalaciones sin vigía. En serie, el tick que
recoge el primer intento de una repetición lanza el segundo.

El plazo de CI deja de aplicar cuando la suite empieza con la solicitud
vigente. El primer evento `efecto-iniciado` fecha el arranque de la suite.
El tick inicia una fila `iniciar-suite` pendiente sólo con el lote
admitido y el verde de la solicitud vigente, aunque la fila venga de otra
solicitud o de un tick que murió. Con la solicitud N mayor que 0, la suite
es de N si su primer `efecto-iniciado` sigue al primer `efecto-iniciado`
del `solicitar-ci` de N. Reiniciar una
fila `fallido` no cambia la solicitud con la que empezó. Si `juicio
reanudar` emite otra solicitud, su plazo cuenta desde que se reinicia
`desde`. El tren retiene el resultado de una suite que empezó con una
solicitud anterior hasta leer el verde de la vigente. Si el CI sigue
pendiente al vencer ese plazo, el tren relega por `ci-sin-resultado` y el tick
pide cancelar las corridas vivas de ese lote.

Si el tren pasa a `Terminal` con una corrida confirmada viva o con salida
pendiente de leer, el mismo paso emite `suite-sin-leer` con `tren`, `modo`,
`clave`, `terminada`, `cancelacion_pedida` y `cancelacion_confirmada`. Si
ocurre un error al cancelar, el aviso incluye `error_cancelacion`. La fila
de la outbox queda en `cancelado` y el resultado queda sin consumir.

Los logs y recibos durables quedan bajo `pao-tren/jale` en el directorio de
estado. Un coordinador desacoplado y un candado por corrida permiten recuperar
el resultado tras una caída del tick. Cada registro guarda su clave en
`iniciado.json` antes de lanzar el hijo. Boat recibe la clave como
`SEN_RUN_ID` desde `entorno.json`. Los demás hosts la reciben como
`REMOTE_RUN_CLAVE`. Antes de transmitir se fija la intención en `destino.json`.
El coordinador puede morir entre el alta de Pueue y la publicación de la
clave. Ante un corte, conserva el registro y consulta la tarea de Desk con
`run-suite.sh --pueue-poll` por ID y referencia. Requiere `DESKTOP` explícito,
el mismo transporte, el mismo guion y SHA. Si la rápida terminó con 124
por el tope de 600 segundos, el relevo debe enlazar el mismo SHA y guion
con una segunda publicación de ID y referencia distintos. Sólo se consulta
esa segunda tarea. El 143 que puede imprimir la carga interrumpida antes
del pie 124 pertenece a la rápida.
La consulta usa el mismo destino SSH y sólo admite el pie completo del
supervisor. Sin esas pruebas, o si el alta siguiente de una rápida pudo
quedar a medias, espera. Recupera el terminal en el host original y verifica
la identidad antes de absolver. Repetir el lanzador de Desk podría encolar
otra carga aunque la clave coincida.
Boat permite seguir el estado `dispatched` bajo la solicitud guardada, y
volver a pedir capacidad desde `new` incluso si aún falta `state.json`
cuando consta el pendiente inicial y no hay reserva ni envío. La raíz y
el destino deben continuar vinculados. Ante 255 o 127 hay hasta tres
invocaciones sólo si se acredita la consulta. Guarda el 125 sin
reintentar. Un 75 sigue la política de reanudación del tren. Un 64 cierra
el efecto como `lanzador-rechazo` y relega cuando el rechazo es relanzable. Si Jale
guarda un 125 con interrupción final de la tarea publicada,
su diagnóstico y `PUEUE_INTERRUPTED=1` sin recibo, el
detalle es `corrida-interrumpida`. Las demás salidas enteras sin recibo
llevan el detalle `salida-sin-recibo`, también en Boat y en su caída al desk.
La excepción es 79, que se lee como `Incompleto(79)` (ver `deduplica_clave`).
Un 125 con `PUEUE_INTERRUPTED=1` pero sin `PUEUE_ID` y `PUEUE_REF`, como el
de una corrida lanzada antes del relevo, no acredita la interrupción. Sigue
la política de `salida-sin-recibo`: dos reenganches sin otra clave ni
registro, y después relega el lote.
`lanzador-rechazo`, `corrida-interrumpida` y `salida-sin-recibo` conservan la ruta de
`coordinador.log`. La política de relegación también se aplica al recuperar
un efecto ya fallido. `reanudar` en una pausa por `lanzador-rechazo` o
`corrida-interrumpida` abre clave nueva para la corrida rechazada. Los demás
modos de una suite conservan su clave mientras puedan seguir vivos. Con
`salida-sin-recibo`, `reanudar` reengancha el mismo registro con la misma
clave y conserva la salida anterior. Si hay un checkout del operador, usa su
lanzador vigente. Consulta `coordinador.log` y, si existe, el `corrida.log`
del mismo registro. Cuando el log muestra que la corrida terminó y
reenganchar repetiría la misma salida, `absolver` abre un registro y una
clave nueva para la corrida que figura en la pausa. El modo con recibo
válido se recupera de la caché.
`abortar` libera las entregas sin rojo.
Un 75 con un recibo de producto validado, fallos y RESULT y EXIT canónicos
concordantes conserva el rojo en suite, repetición y caché. El recibo aislado
es insuficiente. Se acepta `coverage=partial` de Boat cuando la única
marca es `PARTIAL: boat types-skipped=tren` y todas las unidades se ejecutaron.
En una repetición filtrada, el aviso de archivos seleccionados de Desk
debe coincidir con el número y las rutas de la selección del recibo.
El resultado cubre sólo esas unidades. Si la infraestructura terminó antes
de ejecutarlas, el pie confirmado permite continuar sin guardar un resultado
de producto en caché.
Las omisiones reales o una unidad pendiente impiden certificar el resultado.
Una tarea de infraestructura terminada en Pueue puede abrir
otra clave. Cada hermano incierto conserva su registro, entorno y destino,
también en serie y al cambiar la configuración. Una cancelación o falta de VM
requiere consultar la misma carga o esperar. Un recibo de interrupción del
supervisor o el cierre acreditado por el propietario permite otro intento.
Un marcador `PARTIAL: boat omitted=N` con N mayor que cero produce el detalle
`cobertura-parcial-boat` con `corrida.log` como evidencia y relega el lote.
Un rechazo del lanzador prevalece sobre un recibo inválido del otro
modo. Si se interrumpió el coordinador sin guardar su salida, el efecto
queda pendiente para recuperar la corrida con la misma identidad. El
marcador `types-omitted` por sí solo permite usar el recibo.
Hasito también relega ante el 64 y conserva su log y recibo. Estos rechazos
no consumen reanudaciones de 75 ni presupuesto de diagnóstico. Si ningún
rechazo del otro modo prevalece, los errores de lectura de recibo quedan
pendientes y se aplica el plazo de progreso.

La regresión U9 y toda la suite del tren, dividida exhaustivamente entre dos
procesos aislados para el carril rápido, se verifican en el host de pruebas con
`bash fleet/tren/tests/remoto-u9.sh --completa`. El guion imprime los logs de
los dos procesos y borra sus fixtures al salir; las rutas `EVIDENCIA` que
imprime ya no existen cuando termina.
