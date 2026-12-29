# Pool de VMs de Boat

`boat-pool` concede lugares en VMs preparadas por los lanzadores de los
repositorios. Sólo admite sesiones ya encendidas y con cierre facturable
acreditado. Un LaunchAgent reduce la exposición cuando quedan ociosas.

## Cobertura económica

El pool impone un tope de USD 250 por mes UTC, incluida la cuota. Reserva
la sesión física entera antes de una sonda, preparación, arriendo o protección.
Cuenta una sola vez los intervalos compartidos, incluidos sus huecos. Cada
ID y generación conserva su obligación aunque cambie el registro, se pierda
la respuesta, se suelte el lugar o la VM aparezca detenida. Una cuota de
USD 100 que da USD 105 de uso sólo suma USD 100 a la factura.

La API actual acepta TTL relativos. Un emisor suspendido podría enviar el
POST o PATCH mucho después del plazo local. Por eso cada arranque o
renovación es una **expansión acotada**:

- El TTL relativo no pasa de `TTL_MAX` = 3 h (10 800 s). Cubre la suite más
  larga (`SUITE_MAX`, 2 h) más la inactividad habitual de 30 min (9 000 s de
  auto-stop). Con una pasada del generador cada 180 s y de `vigilar` cada
  300 s, una VM sin inactividad que se renueva al quedar menos de 2 h
  (`RENEW_BEFORE`) tiene más de 20 ocasiones antes de vencer. El arriendo de
  `pedir` dura como mucho 3 600 s y la sonda 600 s.
- Antes de enviar, el libro reserva el peor caso
  `factor × (TTL + cola_s)` segundos ponderados contra el crédito incluido
  libre de la proyección, y su equivalente en microUSD contra el margen del
  tope mensual. Si el corte cubre dos meses, se usa el menor de los dos
  márgenes. Un arranque reserva además un arranque diario y
  `RECOUNT` = 480 s más de VM, por lo que puede crecer su plazo.
- La petición lleva un plazo local de 60 s que se comprueba justo antes de
  enviar. Vencido, no se envía y la reserva se suelta.
- Cada expansión paga desde su creación hasta el plazo que puede explicar
  más la cola. Se descuenta el intervalo que ya cubre el corte de esa misma
  sesión. El resto se redondea primero a segundos ponderados y después a
  microUSD. Un plazo mayor de la misma sesión no consume otro arranque.
  Hasta que el corte incorpore una parada o desaparición, la reserva sigue
  abierta. Una renovación posterior tampoco libera el tramo aún sin proyectar,
  incluido lo que el arranque todavía puede crecer. Con la sesión ya en el
  corte, el tramo común a varias expansiones respondidas se paga una vez.
  Una fecha por debajo del TTL pedido no abarata la reserva hasta que el
  corte la proyecte.
- Una petición que todavía puede aplicarse mantiene como mínimo su reserva
  independiente. Si murió el emisor local y no se ve el efecto, se conserva
  hasta `muerto + APPLY_MARGIN + TTL + cola_s`. El margen de aplicación es
  de 600 s desde que se detectó la muerte. Para recuperar una renovación
  se exige un cambio respecto del plazo anterior al PATCH, compatible con
  el instante de aplicación. Si la respuesta llegó sin fecha, la siguiente
  lectura legible puede completar la confirmación aunque el emisor viva, y
  va antes que atribuir ese plazo al crecimiento de un arranque.
- Si dos renovaciones de una VM quedan sin respuesta y el plazo nuevo pudo
  ser de cualquiera, sin otra expansión que lo pague, ninguna se confirma.
  Desde que Boat muestra ese plazo y mientras la VM siga encendida, no se
  publica ningún corte ni se financia ninguna VM. Cuando Boat la para, el
  corte siguiente liquida la parada si una pendiente explica el plazo y la
  parada no pasa de él más su cola. Si pasa, el corte se sigue rechazando y
  hace falta una persona. Las dos reservas siguen hasta que ya no puedan
  aplicarse.
- Boat puede volver a contar el TTL al quedar lista la VM. Los 480 s de
  `RECOUNT` se miden desde la reserva del arranque e incluyen los 60 s de
  envío y los 420 s de `RESUME_TIMEOUT`. El margen sobrante se libera con
  la VM lista, la ventana vencida y un plazo que alguna expansión pague.
  El servicio concedido sigue limitado al plazo del corte.
- Antes de la primera sesión publicada, un primer plazo tardío atribuible
  al arranque amplía la reserva hasta esa fecha exacta, aunque ya hubiera
  respuesta inicial. No abre otro margen. Un alargue posterior sin explicación
  pide otro corte y se rechaza al publicar.
- Mientras arranca una VM sin fila ni fecha legible, su reserva íntegra
  permite atender a las demás dentro de esa ventana, también si la escribió
  una versión anterior sin ese margen, que no lo gana por ello. Para financiarla a
  ella, publicar el corte o conceder más crédito pasada la ventana hace
  falta un plazo legible.

**Riesgo residual.** Una VM ajena sin plazo (`sin_plazo`) se proyecta en
cada corte hasta `vigente_hasta + HORIZON + cola_s`, donde `HORIZON` =
60 + 600 + 480 + 10 800 + 600 = 12 540 s es lo más lejos que llega el gasto de
una expansión concedida bajo ese corte (plazo local de envío, `APPLY_MARGIN`,
`RECOUNT`, `TTL_MAX` y `COLA_MAX`). La autoridad rechaza un corte cuya fila sin plazo
acaba antes y niega una expansión que pase de ese fin, así que ninguna
expansión cuenta con crédito que la VM sin plazo ya gasta. Lo único que
puede escapar a la proyección es una
petición de un emisor muerto que Boat aplica más de `APPLY_MARGIN` (600 s)
después de que una pasada viera muerto al emisor. Por petición cuesta como
mucho `FACTOR_MAX × (RECOUNT + TTL_MAX + COLA_MAX) / creditSecondsPerDollar` USD, con la
tarifa que Boat informa en `limites`. La autoridad y el generador rechazan una
garantía con `factor` por encima de `FACTOR_MAX` = 4 o `cola_s` por encima de
`COLA_MAX` = 600 s. Con 100 000 s por USD son 4 × 11 880 = 47 520 s, USD 0.475
por petición (USD 0.238 con multiplicador 2). Sólo las VMs del pool envían
expansiones, así que `FACTOR_MAX` acota sus garantías y no las de VMs ajenas
(una xlarge informa 5.555555555555555). Además, el plazo que esa petición
alarga no cuadra con el corte: la pasada siguiente no publica y la autoridad
deniega ese inventario como alargue sin expansión. Cada concesión descuenta
del crédito y del margen mensual todas las reservas aún sin proyectar. Si un plazo tardío agota
el margen, no se concede otra expansión y el corte asienta el déficit
que resulte del gasto físico. Una fila o un lote sólo reserva capacidad. Cada VM necesita
cobertura propia para mantenerse activa.

### Actualización y recuperación

1. Drena los escritores, despertares y vigías anteriores. Inventaría también
   sesiones sin arriendo, efectos en vuelo y productores ajenos. Acredita un
   único host, cuenta local y organización. Altas y TTL directos de clientes,
   runners, CI, alineación, otros hosts y operaciones manuales eluden este
   candado. Si carecen de cotas vinculantes, deja el gasto cerrado.
2. Instala desde una sola revisión. Se comprueban las importaciones de un
   paquete privado completo y se sustituye el enlace de entrada bajo el
   candado de la organización. Conserva el libro y la generación activa en
   `$XDG_STATE_HOME/boat-authority` (por omisión
   `~/.local/state/boat-authority`). La autoridad usa las mismas raíces XDG
   que el pool: `operador.json`, `cobertura.json` y `activated.json` en
   `$XDG_CONFIG_HOME/boat-pool`, y el libro en `$XDG_STATE_HOME`. Una corrida
   con raíces XDG aparte no lee ni escribe las reales. `install.sh` anota las
   raíces en `release.json`; con otras, la instalación es divergente y la
   puerta queda cerrada, así que un XDG distinto sólo sirve para consultas
   independientes. Mantén las rutas y el usuario
   estables. El candado sólo coordina procesos cooperantes del mismo host.
3. Publica por reemplazo atómico el comprobante privado
   `~/.config/boat-pool/cobertura.json`. Ejecuta `boat-pool conciliar --inicio`
   sólo al inaugurar una autoridad sin historia. Para los demás cortes,
   incluida una actualización, usa `boat-pool conciliar`. Si cambió la
   revisión vuelve a preparar el cruce. La salida informa el saldo posterior.
   `presupuesto` sigue siendo una consulta independiente. El
   [generador](#generador-del-comprobante) hace este paso y el cruce.
4. Repite una inicialización interrumpida con el comprobante original vigente.
   Si vence después de asentar la revisión 1, conserva el libro, su cabecera
   y la marca provisional. Publica un comprobante fresco contra la revisión 1
   con un corte posterior y todos los prefijos. Ejecuta `boat-pool conciliar`
   sin `--inicio`. Sólo esta conciliación puede completar la marca pendiente
   con una prueba nueva. Bajo el candado se valida el cruce, se completa la
   marca y se asienta la revisión 2. Si se interrumpe, vuelve a consultar la
   revisión antes de repetir. Si falta únicamente la proyección
   de un arriendo, el libro mantiene ocupada la plaza y permite reconstruirla.
   Una liberación deja una marca independiente incluso si falta el libro.
   Si falta el libro o su cabecera, conserva las copias,
   detén las admisiones y reconcilia contra los productores antes de restaurar
   la última revisión íntegra. Nunca borres las marcas para reinicializar ni
   vuelvas a una versión que ignore el libro. El protocolo recupera escrituras
   interrumpidas mediante una intención sincronizada. No detecta la restauración
   conjunta de todos los archivos a un punto anterior. Requiere almacenamiento
   local fiable, reloj UTC fiable y protección externa frente a esa restauración.

### Contrato privado v2

El ejemplo reproducible es `proof` en [las pruebas](tests/test_admission.py).
El operador custodia los comprobantes originales y sólo publica datos
verificados. Una referencia de prueba identifica el documento vinculante
del productor. El programa comprueba estructura, cruce y vigencia, sin
autenticar firmas externas. Una petición de trabajo carece de autoridad para
aportar esos datos. Usa segundos Unix UTC enteros salvo las fechas ISO de
movimientos y del proveedor. Las huellas son SHA-256 de JSON canónico según
`admission.digest`.

- `version=2`, `org`, `moneda=USD`, `revision` del libro (cero al inicio),
  `instalacion` de `active.json`, `config` de pool.json, `corte`, `vigente_hasta`
  (máximo 900 s, menor si vence una fuente), `completa`, `drenado` y
  `fuentes` para facturación, derechos, garantía y drenaje. Incluye la respuesta
  completa `limites` al mismo corte. Entre cortes cada campo de los límites
  vivos se trata según su clase (`admission.CONTRACT`, `admission.PREPAID` y
  `check_limits`):
  - **Contractuales**: topes de sandboxes y arranques (`maxActiveSandboxes`,
    `startLimits*`, `currentLimits`, `starts.*.limit`), ciclo, cuota, tarifa
    (`creditSecondsPerDollar`, `overagePrices`), plan, compras de crédito y
    configuración del monedero (`keepGoing.enabled`, `mode`, `capDollars`).
    Si cambian, la autoridad deniega y exige otro cruce.
  - **Dinero que se mueve por consumo**: el saldo incluido
    (`subscriptionRemainingSeconds`) sólo baja, y a lo sumo lo que cubren las
    sesiones del corte hasta ahora, las cotas `incluidos` de los productores
    y las reservas abiertas; `planIncluded.vmHoursRemaining` cuadra con él
    dentro de su resolución; el monedero baja a lo sumo los débitos externos;
    los saldos prepagados de paquetes y crédito sólo bajan; lo gastado con
    `keepGoing` sube a lo sumo la factura externa. Si no, deniega.
  - **Volátiles**: contadores de arranques (`starts.*.remaining`, `used`),
    `activeSandboxes`, `canStart`, `liveUsageSeconds`, `last24hUsageSeconds`,
    `nextStartDollars` y cualquier campo que Boat añada. Nunca bloquean. Un
    arranque comprueba en vivo los arranques del día y que
    `nextStartDollars` sea 0.
- `garantias` por nombre de VM del pool: `id`, `tipo`, `factor` y `cola_s`.
  Es la garantía de expansión que usan arranques y renovaciones.
- `politica` debe coincidir con `admission.POLICY`. Se admite consumo sólo
  de incluidos con multiplicador acreditado, segundos completos y
  horas con decimales convertidas a segundos con `Decimal`, sin cargos fijos
  extra. Los paquetes son prepago: su cargo está en `movimientos`, su saldo
  nunca cuenta como disponible y sólo puede bajar entre cortes.
  Boat no informa el inicio del ciclo: sale del plan pagado declarado cuyo
  `hasta` es el fin de ciclo de Boat.
  Una sesión debe caber en el ciclo vigente. Puede cruzar al mes UTC
  siguiente si el corte cubre ambos meses. Cada tramo se imputa a su mes.
  El modelo de simulación también permite ensayar otras fuentes y
  particiones sin habilitarlas.
- `saldo_inicial` y `movimientos` usan el contrato de presupuesto. Agrega
  `futuros` pendientes, incluso `renovacion` por ID si vence el ciclo dentro
  del mes. La fecha fija el mes de imputación. Si es incierta cubre todos
  los meses posibles externamente. Un pago sustituye al pendiente por ID.
  La desaparición de una fila conserva su obligación.
- Cada entrada de `externos` cubre desde antes del corte hasta el fin del mes
  y del ciclo, incluidos huecos de publicación, emisiones tardías e inactividad
  previa a cualquier protección. Declara `prueba`, `desde`, `hasta`, máximos
  independientes de `factura` y `debito` en microUSD, `incluidos` ponderados y
  `arranques` diarios. `autorizado` limita los débitos externos y el piso del
  monedero es al menos USD 10. No se compra ni recarga.
- El inventario de la organización debe coincidir con todas las sesiones vivas
  del comprobante, aunque nadie haya pedido una plaza. Las máquinas archivadas
  o detenidas salen del inventario vivo. Salir no liquida la generación.
  La puerta y el generador no usan el agregado de eliminadas y leen con
  `include=cost`. Si hay varias páginas, releen con `include=cost,deletedCost`
  y repiten la lectura para exigir los mismos ID, costes y agregado.
  Por ID en `sesiones` acredita `fuente=incluidos`, generación, identidad, tipo, inicio más
  temprano, factor y `servicio_hasta` absoluto coincidente con `archiveAfter`.
  `fin` cubre además `cola_s` hasta el cese de facturación. La prueba
  independiente debe excluir aplicaciones tardías y cubrir preparación,
  transferencia, espera, ejecución, recolección, cancelación y cierre incluso
  si el emisor se suspende. Un TTL observado por sí solo es insuficiente.
- Se consideran disjuntas las cotas exteriores y las sesiones. Para declarar
  una parte común usa `incluye` en la cota del productor. Cada fila lleva
  `session` (huella del par ID y generación), `desde` igual al corte, `hasta`
  igual al fin y `segundos` ponderados de ese intervalo. La cota debe cubrir
  esa suma y sólo puede incluir cada sesión una vez. Un importe agregado
  sigue restando íntegro. Un débito exterior también debe estar cubierto
  por la cota de factura del mismo productor.
- `liquidaciones` conserva por sesión la última fila acumulada con ID propio,
  clave de sesión del libro, fin de prefijo `through`, consumo ponderado
  `seconds` ya descontado, `closed` y referencia `proof`. Acredita el prefijo
  hasta el corte o el cierre físico definitivo sin emisor pendiente. Repetir
  la fila conserva la liquidación. Desde el primer corte la suma de los
  prefijos de todas las sesiones dentro del ciclo, contados hasta la lectura
  del saldo, debe caber en la cuota menos el saldo restante, en segundos
  ponderados. Al renovar se cuentan
  sólo los tramos posteriores al límite del ciclo. Con 19 400 s disponibles y 18 200 s
  reservados quedan 1 200 s. Tras acreditar 4 000 quedan 15 400 menos 14 200.
- `lectura` da, en milisegundos enteros del reloj local, los instantes entre los
  que Boat contestó el saldo (`desde_ms`, `hasta_ms`). Un corte sin ellos, o con
  instantes invertidos, posteriores al corte o futuros, no se concilia. Tampoco
  uno cuya lectura empieza antes del segundo del corte asentado, o cuando la
  lectura de ese corte no había terminado: no mide lo gastado desde entonces.

El saldo se lee antes que el inventario, así que siempre es anterior al `corte`,
y no siempre por los mismos segundos. Por eso el cruce entre dos cortes no usa
sus horas: exige que el saldo haya bajado al menos lo que gastaron, entre la
lectura anterior y la nueva, las sesiones que ya estaban en el inventario del
corte anterior, vivas o en tránsito, y que en el nuevo están vivas, sin margen.
Quién está viva sale del inventario que la autoridad lee de Boat al publicar, no
del comprobante. A una VM recién encendida, en tránsito, apagada o que falta no
se le exige nada en ese cruce: Boat puede listarla sin descontarla. Una sesión
recién vista se exige desde el instante en que la autoridad la vio, si en el
corte siguiente está viva. Si una sesión se cierra y otra de la misma VM empieza
justo donde acaba, la VM no paró: la nueva se exige desde donde se exigía la
cerrada, diga lo que diga `proof`, y la autoridad comprueba que tenga la misma
identidad y factor. Así se parte a los 31 días la de una VM ajena, y un cierre
con esa referencia y sin ese tramo contiguo se rechaza. Si un corte vio la VM
parada, el arranque siguiente es otra sesión y no hereda nada.

Boat mide el saldo en algún punto de la lectura, y el libro no sabe en cuál. Guarda
el último que la baja permite: el final de la lectura o, si es antes, el instante
hasta el que la baja cubre el gasto de las sesiones exigidas. El cruce siguiente
exige desde ahí, así que dos cortes no pueden repartirse el mismo rato de lo
exigido. El saldo viene en segundos enteros: la fracción que la baja no cubrió se
exige en el corte siguiente, sólo a las que ya gastaban entonces. Ese instante es
exacto y el mismo para todas, sin redondear, así que nada se perdona por muchos
cortes que pasen ni porque una de ellas se apague. Si hay una VM no exigida, su
gasto puede tapar el rato de la lectura, y eso sale en el evento de abajo.

El saldo es uno para toda la cuenta, y de ahí sale un límite: lo que gastó una
VM no exigida puede tapar lo que Boat no descontó de otra que sigue viva. Si A
sigue viva y gastó 200 segundos, B se apagó tras gastar 300 y el saldo baja 300,
el corte pasa, aunque pueden faltar 200 de A. También es lo que se ve si Boat
dejó de contar a B antes de su parada, y los datos no distinguen un caso del
otro. Lo tapado nunca pasa de lo que gastaron las no exigidas en ese tramo, y no
se arrastra: el corte siguiente exige entero lo de A. Cada corte asentado así
deja un evento `baja_tapada` en `eventos.jsonl` del directorio de estado, con
las VM recién encendidas, en tránsito o apagadas que gastaron en el tramo
(`vms`), los segundos ponderados que faltaron (`faltan`) y lo que gastaron ellas
(`tope`), los dos sin la fracción: lo que no llega a un segundo en un corte no se
dice. Cada VM lleva `nueva`: `true` si su sesión no estaba en el corte
anterior, para distinguir un encendido de un apagado. También lo producen un
encendido o un apagado normal si Boat no los descuenta enteros, o si la lectura
del saldo tarda. Si el evento no se puede escribir, el corte sigue publicado y
se avisa.

Lo que se cobra sigue contando hasta el corte o la parada. Lo que cada sesión
del libro gastó entre la lectura y el corte, que el saldo leído aún no refleja,
se resta del crédito disponible en ese corte. De una VM que Boat dejó de listar
no se sabe cuándo paró: se le cuenta hasta el corte que la cierra. Una que
apareció y desapareció sin salir en ningún inventario no se puede contar: su
gasto llega con el saldo siguiente. El libro guarda `lectura` dentro de `cycle`
y le añade `vivas_us`: desde qué instante, en microsegundos, exigir gasto a cada
sesión del inventario, viva o en tránsito, si en el corte siguiente está viva.
También `cuenta_us`: hasta qué instante contó el gasto de las no exigidas. Los
calcula la autoridad, no el comprobante. El que no cae en un microsegundo se
escribe como fracción exacta (`numerador/denominador`). Si su divisor pasa de
12,000 bits, el corte se rechaza con ese motivo en vez de redondear, y el pool
deja de conceder al vencer el anterior. Vuelve con un corte cuya baja cubra la
lectura entera o con el ciclo siguiente. El primer corte sobre un libro que no
trae `vivas_us` compara los dos cortes, como hacían las versiones anteriores, y
si se rechaza lo repite la pasada siguiente. El motivo del rechazo dice cuánto
bajó el saldo, cuánto se exigía, en qué tramo y cuánto faltó.

Una orden de parada queda pendiente en el libro antes del envío. Tras un
corte o una respuesta perdida, ni el paso del tiempo ni observar READY
permiten repetirla o cargar esa VM. Acredita el cese sin aplicaciones
pendientes, liquida el prefijo y publica la generación siguiente. El emisor
debe incluir la inactividad anterior al primer pedido. Dos sesiones de
18 200 segundos requieren 36 400 desde el corte inicial. Con 37 600 libres
quedan 1 200 también tras imputar 400 segundos a cada una.

Si el cruce es coherente pero falta crédito, margen mensual, saldo sobre el
piso, autorización de débito o arranques tras descontar la reserva diaria y
las obligaciones externas, `conciliar` devuelve 75 y asienta la deuda sin
saldo utilizable. Esto incluye `--inicio`, que deja la revisión 1 bloqueada.
Repetir el inicio con la misma prueba vigente sólo completa una marca
pendiente y sigue devolviendo 75. Prepara un corte posterior sobre la
revisión asentada y usa `conciliar` sin `--inicio`. Si la prueba está vencida,
incompleta o contradice el inventario o los consumos, el cruce se rechaza
sin asentar esa revisión.

Tanto en déficit como tras reinstalar, la entrada activa puede apagar
una VM sin arriendos cuando
coinciden registro, sesión, proveedor y comprobante asentado. Conserva
ese comprobante hasta confirmar la parada o completar otro cruce. Si falta
ocupación fiable o cambió la generación, restaura la evidencia antes de
apagar. El vigía conserva la deuda de las archivadas sin renovar su plazo
ni despertarlas por un lote.

Ante `puerta` (75), espera la conciliación o usa el destino compatible que
determine el lanzador antes del despacho. Repite con la misma corrida y
cuerpo para recuperar el arriendo vivo. Tras soltar o vencer, el propietario
debe confirmar el cierre del trabajo anterior y asignar otra identidad.
Una repetición idéntica tras soltar recibe `sin_lugar` (75). El trabajo
queda en espera de capacidad incluso si se soltó antes del despacho.
El cuerpo queda fijado desde la primera reserva. La VM sólo la fija la
concesión: hasta entonces, el pedido que cede ante otro turno o una reserva,
recibe un veredicto de sonda enferma o se corta puede obtener otra VM cubierta.

### Multiplicador y estados de Boat

Boat informa `billingMultiplier` como entero (large: 2) o como float (small:
0.5, xlarge: 5.555555555555555). El comprobante y el libro guardan el valor
tal cual llega y sólo se opera con `admission.multiplier`. Esa función toma
el texto decimal más corto del float (`repr`), lo redondea hacia arriba a
millonésimas y lo devuelve como `Fraction`. Así 0.5 vale exactamente 1/2 y
5.555555555555555 vale 5.555556, nunca menos que el 50/9 que cobra Boat. Un
entero, un float no finito, un texto o un booleano no se aceptan. Los segundos
ponderados (`weighted`) se redondean hacia arriba en cada tramo; los tramos por
mes son diferencias de lo acumulado y suman el total. El exceso es como mucho
un segundo ponderado por tramo. Una garantía o política cuyo multiplicador no
es el mismo que el de Boat tras esa conversión se rechaza: 5.56 no es
5.555555555555555, y 5.555556 sí.

Cada estado de Boat pertenece a una clase, la misma para el generador, la
autoridad y `vigilar` (`admission.LIVE`, `TRANSIT` y `OFF`):

- **Vivo**: `ready`, `idle` y `running`.
- **En transición**: `init`, `provisioning`, `provisioned`, `cloning`,
  `resuming`, `archiving` y `stopping`, y también `error` y `cancelled`.
  Facturan: entran como vivas.
- **Detenido**: `archived` y `stopped`. No facturan; `stoppedAt` cierra la
  sesión.

Un estado desconocido falla cerrado: el generador no publica
(`estado de Boat desconocido en …`), la autoridad pide otro corte entre cortes
y deniega al publicar, y `vigilar` no apaga esa VM. Para el saldo cuenta como
que factura.

### Generador del comprobante

`boat-pool cobertura` arma el comprobante, lo valida con la misma
`Authority.validate` que usa `conciliar` sobre una copia del libro, lo
publica por reemplazo atómico y concilia. Cada campo sale de una sola fuente:

- **Boat**: `limites` completos, inventario de la organización, y por VM viva
  nombre, `createdAt`, tipo, `billingMultiplier` y `archiveAfter`
  (`servicio_hasta`). Una VM en transición (arrancando o parando) entra
  como viva. Un `stoppedAt` de una VM detenida o archivada fija el
  cierre de su generación. `archiveAfter` no garantiza el apagado: una VM del
  pool puede parar después de su fin acreditado (`archiveAfter + cola_s`). El
  corte la cobra hasta su `stoppedAt` si nombre, `createdAt`, tipo y
  multiplicador son los de la sesión, su garantía sigue declarada con la misma
  `cola_s` y `archiveAfter` es nulo, el del último corte, el que Boat respondió
  a una expansión del libro o el que explica una pendiente, si la parada no
  pasa de él más la cola. Si no, no publica y el motivo nombra el dato. Mientras
  siga encendida fuera de plazo el corte tampoco se publica. Una VM ajena con
  parada tardía sigue sin publicar.
- **Estado local**: `revision` y sesiones del libro, `instalacion` de
  `active.json`, `config` de `pool.json` y el repo de cada VM del pool. Las
  liquidaciones cerradas se repiten tal cual. Cada sesión viva iniciada antes
  del corte lleva su prefijo hasta el corte con el multiplicador acreditado.
- **Operador**: todo lo que Boat no informa, en `~/.config/boat-pool/operador.json`
  (fuera del repositorio, sólo legible por su dueño). Parte de
  [operador.example.json](operador.example.json).

La declaración del operador contiene:

- `version=2`, `org` y `vigente_hasta` (Unix UTC). Hasta ese instante el
  operador responde de los movimientos y de las cotas. El comprobante nunca
  vence después.
- `completa` y `drenado` en `true`, y las cuatro referencias de `fuentes`.
- `saldo_inicial`, `movimientos`, `futuros`, `renovacion` si el ciclo vence
  dentro del mes y `autorizado`, según el contrato v2. Si Boat informa un
  ciclo cuyo plan pagado no está
  declarado, el generador rechaza con un motivo que dice qué movimiento
  añadir; la pasada siguiente a la edición publica.
- `externos` con los seis productores. En `incluye` basta listar el ID de VM
  o la huella de sesión. El generador calcula cada tramo desde el corte.
- `garantias`, una vez por VM: por nombre para una VM del pool (`factor`,
  `cola_s`, `sin_pendientes: true`, `prueba`; `repo`, si figura, debe ser el
  del pool) y por ID para una VM ajena concreta (además `repo` y, si Boat no
  los informa, `tipo` y `factor`). Una VM ajena siempre encendida, que Boat
  informa sin `archiveAfter` ni `ttlSeconds`, declara además
  `sin_plazo: true`. Cada corte la acredita hasta su `vigente_hasta`
  (`servicio_hasta`) y la proyecta hasta `vigente_hasta + HORIZON + cola_s`
  (ver el riesgo residual); la fila lleva `sin_plazo: true`. Si Boat le pone
  plazo, la autoridad deja de reconocer la fila y el corte siguiente la
  acredita con su `archiveAfter`. Sin esa marca, una VM sin plazo no publica.
  Una sesión dura como mucho 31 días (`SESSION_MAX`). Una VM ajena encendida
  más tiempo se parte sola en tramos: cuando el fin del tramo vivo pasaría de
  31 días desde su inicio, el corte cierra ese tramo en el corte (o en su fin
  acreditado, si hubo un hueco entre cortes) y abre otro que empieza ahí, con
  una generación nueva. Lo liquidado hasta el corte queda en el tramo cerrado
  y lo demás en el nuevo: ni se cobra dos veces ni queda tiempo sin cobrar.
  Al inaugurar, una VM ajena encendida hace más de 31 días entra con un tramo
  de 31 días que acaba en su fin acreditado; lo anterior ya está en el saldo
  de Boat. `inicio` (Unix UTC, no anterior a `createdAt`) es opcional y sólo
  adelanta el inicio de la primera sesión. Una VM del pool no se parte: una
  sesión suya de más de 31 días no publica y el motivo lo dice.
- `politicas` opcional por productor de `externos`: `nombre` (expresión
  regular que debe casar con el nombre entero de la VM), `tope` de VM vivas a
  la vez, `repo`, `cola_s`, `sin_pendientes: true`, `prueba` y, si Boat no
  lo informa, `factor`. Cada VM viva que casa entra sola en
  `externos.<productor>.incluye`, sin conocer su ID de antemano. La cota
  `incluidos` del productor debe cubrir `tope × factor × (TTL + cola_s)`.
  Una VM viva que no casa con ninguna garantía ni política, que casa con
  dos políticas o que supera el tope sigue bloqueando la publicación.
  Entre cortes, una VM que aparece y casa con una política se cuenta dentro
  de su tope y de `incluidos` con su peor caso (`archiveAfter + cola_s`), sin
  otro corte. Si no cabe o no casa, la autoridad pide otro corte (Refresh):
  `pedir` hace una pasada síncrona y reintenta una vez, y `vigilar` mantiene
  la VM cubierta. Nunca bloquea el libro.
  Una VM ajena del corte que ya no está viva no pide otro corte: sigue contada
  al máximo hasta el siguiente. Si Boat la muestra parada sin un `stoppedAt`
  dentro de su fin acreditado, o ya no la lista y ese fin pasó, sí lo pide. Si la que falta es del pool, o su fila no deja
  saber de quién es, sí lo pide. Al publicar, el inventario debe ser exacto.
- `cierres` opcional por huella de sesión, con `through` y `prueba`. Sirve
  cuando una VM sin política ya no aparece en Boat. Una VM de una política
  que Boat deja de listar se cierra sola con lo ya liquidado. Una sesión viva
  no se cierra a mano: un cierre declarado de una sesión viva no publica, y
  el motivo pide quitarlo. Las de más de 31 días se parten solas en tramos.

Boat informa `createdAt`, `archiveAfter` y `stoppedAt` con milisegundos
(`2030-01-02T03:04:05.203Z`). Generador y autoridad los pasan a segundos
enteros con una sola función, `budget.boat_second`, que redondea en contra del
gasto: el inicio (`createdAt`) hacia abajo y el plazo y la parada
(`archiveAfter`, `stoppedAt`) hacia arriba. El fin del ciclo de `/limits`
redondea hacia abajo, así el comprobante vence antes. Una parada en el mismo
segundo del corte, que hacia arriba caería después, espera a la pasada
siguiente.

La generación de cada sesión sale de los hechos de Boat: huella de ID,
`createdAt` e inicio. Mientras la sesión sigue viva se conservan generación e
inicio, y una renovación sólo alarga su fin. En una VM del pool el alargue
exige una expansión del libro que lo explique. Una sesión nueva empieza en el
mayor de `createdAt`, el corte asentado, el `stoppedAt` de la sesión anterior
y el último cierre resumido de esa VM. Una sesión nueva de la misma VM no
pide editar `operador.json`.

Si falta una fuente, vence, contradice a Boat o al libro, o el candidato no
pasa la autoridad, el generador no toca el comprobante y sale con 75. El
comprobante anterior vence solo. Un déficit coherente sí se publica para
asentar la deuda, también sale con 75 y no abre plazas. Si `conciliar`
rechaza el corte ya publicado, el generador restituye el anterior mientras
siga asentado y reintenta hasta tres veces. Cada pasada deja el resultado,
el motivo y la condición de reintento en
`~/.local/state/boat-pool/cobertura-estado.json`. Cada motivo nuevo se avisa
una vez en `avisos.log` y por notificación. Cuando el rechazo es porque faltan
sesiones en Boat, el motivo las cuenta y las nombra, y el estado y el evento
`rechazo` llevan `faltantes`: `id`, `nombre`, `repo` y `pool` (`true`, `false` o
`null` si no se sabe).

El LaunchAgent `local.pao.boat-cobertura` ejecuta `boat-pool cobertura` al
cargar y cada 180 s. El comprobante vale hasta 900 s y nunca pasa del fin del
día UTC, del ciclo ni de la declaración. Una pasada que termina a menos de
240 s de la medianoche UTC espera sin el candado y corta otra vez en 00:00:01.
Si aun así el comprobante vence, `vigilar` mantiene la VM cubierta hasta el
corte siguiente y `pedir` hace una pasada síncrona y reintenta. El generador y `conciliar` comparten el
candado `cobertura.lock`. Otra pasada o una conciliación manual en curso
salen con 75 sin escribir. Un corte en cualquier punto se recupera en la pasada
siguiente: antes de publicar no cambia nada, entre publicar y conciliar el
corte nuevo no concede plazas hasta asentarse, y tras conciliar sólo falta el
estado. Un `pedir` que lee un corte recién sustituido o aún sin asentar no
bloquea el libro: espera a que se asiente y repite el paso sobre la misma VM,
sin soltarla ni encender otra. Lo repite hasta tres veces y, si no basta, hace
una pasada propia. Si aun así cambia, sale con 75. Encender una VM y renovar un
arriendo siguen la misma regla, y `despertar` vuelve a comprobar su lote en cada
intento. Un arranque que encuentra un corte que ya no sirve hace también una sola
pasada propia y un solo reintento, tras confirmar de nuevo la demanda y las
reservas. Repetir una corrida ya concedida también espera, y devuelve el mismo
arriendo. Justo antes de cada arranque y de cada concesión, `pedir` vuelve a
mirar la fila y las reservas de lote, haya o no corte nuevo. Un latido que
espera un corte no detiene la fila. El LaunchAgent nunca usa `--inicio`.

### Modo en seco

`boat-pool cobertura --seco` hace la pasada completa sin publicar: lee Boat
(sólo `GET`), el libro y `operador.json`, arma el candidato y lo valida con la
misma `Authority.validate` sobre una copia del libro en memoria. No escribe
comprobante, candidato, libro, estado ni avisos, y no toma candados: lee el
libro sin `org.lock`, porque sólo se reemplaza de forma atómica, y no espera a
otra pasada ni a `conciliar`. Funciona sin autoridad inaugurada (valida como
`--inicio`) y con `operador.json` ausente o incompleto.

Imprime un objeto JSON en la salida estándar y cada motivo de bloqueo en la de
errores, con el prefijo `boat-pool: seco:`. Da dos veredictos separados:

- `resultado`: `publicaria` si el candidato pasa la autoridad, o `bloqueado`
  con cada motivo en `motivos`.
- `instalacion`: el estado del paquete que corre, que no cambia el veredicto
  del candidato. `conforme` si es la instalación activa; `pendiente` si aún
  no está instalado (faltan `release.json`, `active.json` o el enlace
  `~/.local/bin/boat-pool`), como al probar desde el checkout antes del
  corte; `divergente` si está instalado y no cuadra. Fuera de `conforme`
  añade `instalacion_motivo` y una línea `boat-pool: seco: instalación …`.

Antes de instalar, desde el checkout:

```json
{"resultado": "publicaria", "motivos": [], "notas": ["autoridad sin inaugurar: se valida como la primera publicación (`cobertura --inicio`)"],
 "instalacion": "pendiente", "instalacion_motivo": "faltan …/release.json",
 "corte": 1893553200, "vigente_hasta": 1893554100, "sesiones": ["…"]}
```

`motivos` lista cada campo de `operador.json` que falta o no cuadra, cada VM
viva que no cubre, el rechazo de la autoridad o el déficit. Cada rechazo de la
autoridad nombra la VM, la regla y el valor. Con `resultado: publicaria`
añade `corte`, `vigente_hasta` y los nombres de las sesiones. Sale con 0 si
publicaría y la instalación es `conforme` o `pendiente`, y con 75 si no.

### Poda del libro

El libro (`book.json`, versión 2) tiene un límite de 4 MiB. Cada conciliación
resume, en el mismo commit atómico, lo que ya no puede cambiar: sesiones
cerradas cuyo cierre quedó más de 6 h (`RETENTION`) antes del corte, con sus
recibos, inventario, efectos, operaciones y peticiones, operaciones cuyo
arriendo venció antes de ese horizonte y cargos pagados de meses anteriores.
En su lugar quedan en `pruned` los agregados que usan las comprobaciones:
segundos cerrados del ciclo vigente, último cierre por VM que Boat aún lista,
y el número y la huella encadenada de los recibos resumidos. Un corte en
mitad de la poda se recupera con la intención sincronizada: el libro queda
entero antes o después de la poda. Con N sesiones vivas el libro guarda como
mucho las sesiones y recibos de las últimas 6 h, de modo que no crece sin cota.

## Instalación en la MacBook

Copia [pool.example.json](pool.example.json) a
`~/.config/boat-pool/pool.json` y completa la organización, las VMs y
`<servicio-del-llavero>`. En la lista obligatoria `prohibidos`, pon los IDs
reservados del inventario privado. Los bloqueos permanentes se escriben
como cadena y los temporales como un objeto con `id` y `hasta` en UTC.
El instalador copia el programa a `~/.local/lib/boat-pool`, lo enlaza en
`~/.local/bin/boat-pool` y carga en la sesión gráfica los LaunchAgents de
`vigilar` y del generador. Descarga el generador antes de cambiar el enlace.

```sh
fleet/boat-pool/install.sh
```

Si el tren usa Boat, actualiza ambos desde el checkout instalado bajo el
candado del programa. Antes de ejecutar el comando, asigna a `checkout`
la ruta absoluta del checkout y a `sha` el SHA ya descargado.

```sh
pao-tren candado -- sh -c '
  git -C "$1" merge --ff-only "$2" &&
  "$1/fleet/boat-pool/install.sh"
' sh "$checkout" "$sha"
```

El instalador copia el pool y recarga `vigilar` y el generador bajo el
candado. El tick siguiente ya puede usar el pool nuevo.

#### Corte conjunto con la autoridad de coste

La autoridad y el generador se instalan juntos. Sin comprobante vigente,
Boat queda cerrado para los trenes.

1. Copia [operador.example.json](operador.example.json) a
   `~/.config/boat-pool/operador.json` con permisos `600` y declara los datos
   reales con sus referencias. Incluye una garantía por cada VM viva.
2. Drena escritores y vigías según «Actualización y recuperación» y ejecuta
   el instalador. Sin autoridad inaugurada, cada pasada del generador sale con
   75 y avisa `autoridad sin inaugurar`.
3. Inaugura una sola vez con `boat-pool cobertura --inicio`. Comprueba
   `resultado: publicado` en la salida y en `cobertura-estado.json`, y que
   `pedir` concede.
4. A partir de ahí el LaunchAgent renueva el comprobante. Actualiza la
   facturación, las cotas y `vigente_hasta` en `operador.json`.
   Sesiones nuevas, VMs del CI y otros productores con política no piden
   ediciones.

Antes del último día UTC, si el ciclo entra en el mes siguiente, declara
en `futuros` los cargos pendientes de ese mes. Si el ciclo vence antes de
terminar ese mes, incluye el cargo de tipo `plan` con la fecha exacta de
vencimiento y el importe del plan vigente, y pon su ID en `renovacion`.
Extiende el `hasta` de cada cota de `externos` hasta el más tardío de los dos
límites, el fin del ciclo o el inicio del mes posterior al que declaras.
La `factura` de cada cota cuenta entera en ambos meses. Comprueba el corte
con `boat-pool cobertura --seco`.

Al cambiar de mes, ajusta `saldo_inicial` y retira de `movimientos` los
del mes anterior, conservando el plan pagado del ciclo vigente. El
comprobante sigue venciendo a medianoche UTC y hace falta un nuevo corte.

El contrato v2 no lee comprobantes, declaraciones ni libros v1. El corte
conjunto drena escritores y vigías, instala, reemplaza `operador.json` por
su forma v2, archiva el libro v1 y vuelve a inaugurar con
`boat-pool cobertura --inicio`. Véase
[Instalar una versión nueva](../tren/README.md#instalar-una-versión-nueva).

El LaunchAgent ejecuta `vigilar` al cargar y cada cinco minutos. Cada VM
puede indicar su propio `inactividad_min` o usar el valor global. Con
`inactividad_min: null`, `vigilar` exige igualmente cobertura para conservarla encendida.
El estado y los avisos quedan en `~/.local/state/boat-pool`. Para los comandos
interactivos también se admiten `XDG_STATE_HOME` y `XDG_CONFIG_HOME`.
El LaunchAgent usa los valores del entorno de launchd.

Cada VM puede declarar `peso_clase` en `pool.json`, por ejemplo `{"contract": 2}`. Cada peso es un entero entre 1 y `lugares` y las clases sin peso declarado ocupan un lugar por arriendo.

## Alineación automática de Jale

`fleet/boat-pool/install-alinear-jale.sh` carga `local.pao.boat-alinear-jale`
en la sesión gráfica y deja un ejemplo con `activo: false` si falta la
configuración. Con la alineación activa, el agente consulta `origin/main`
al cargar y cada cinco minutos, actualiza un worktree dedicado con HEAD
separado e invoca `boat-pilot.py alinear`. Si el worktree está sucio, avisa
y conserva los cambios.

Cuando `alinear` ya esté en `main` de Jale, copia el ejemplo a
`~/.config/boat-pool/alinear-jale.json` y cambia `activo` a `true` para
permitir el uso de Boat. Puedes indicar `repo` si el clon vive fuera de
`~/VSCODE/REPOS/SEN-CheckIn` y `worktree` para elegir otra ruta dedicada.
El worktree predeterminado es `main/` dentro del directorio de estado
`~/.local/state/boat-pool/alinear-jale/`. El agente usa `XDG_CONFIG_HOME` y
`XDG_STATE_HOME` si están definidos en el entorno de launchd. Para apagar
la alineación, pon `activo: false`. Surte efecto desde la siguiente pasada.

Jale espera las corridas vigentes antes de preparar cada VM. Si falla una
preparación, Jale la intenta hasta tres veces por revisión y después salta
esa VM. El agente guarda el código de salida de `alinear` en `estado.json`.

- **0** indica que las VMs quedaron alineadas o se saltaron sin un fallo
  nuevo. El agente vacía el historial de avisos y omite `alinear` en las
  siguientes pasadas para el mismo SHA.
- **1** indica que falló alguna VM. El agente avisa con las líneas `fallo:`
  y vuelve a invocar a Jale en la siguiente pasada, incluso con el mismo SHA.
- **75** indica que la alineación quedó pendiente porque otro proceso
  tiene el candado o está preparando una VM. El agente lo registra en el
  log y vuelve a invocar a Jale en la siguiente pasada sin avisar.
- Cualquier otro código, como el **143** de una interrupción, se avisa y
  se reintenta en la siguiente pasada.

La pasada de `alinear` tiene un plazo de cinco horas para las dos VMs en
serie. Al vencer, el agente envía `SIGTERM` al grupo y le da 120 s de
gracia. Jale ejecuta su limpieza al recibir `SIGTERM` o `SIGHUP`, suelta
los arriendos y sale con 143. Si el comando sigue activo tras la gracia,
el agente envía `SIGKILL`. El agente registra el plazo vencido como fallo
y avisa aunque Jale alcance a salir durante la gracia.

El directorio de estado guarda la salida de `alinear` en `alinear-*.log`.
Si se repiten el código y la huella del resultado anterior, el agente
reescribe `ultimo.log`. La huella incluye el SHA, la etapa, el código y
la salida con las duraciones (`ms`, `s`, `min`) normalizadas, para ignorar variaciones de tiempo sin confundir causas como dos códigos HTTP.
El agente avisa ante fallos de Git, plazos vencidos y códigos inesperados,
y recuerda hasta las últimas 50 huellas avisadas. Los fallos de Git quedan
en `estado.json`. Las pasadas sin invocación a `alinear` no generan archivos
de log. El stderr del agente queda en `launchd.err.log`.

## Operación

- `pedir --repo R --corrida ID --clase C [--candidatas A,B] [--prioridad P] [--esperar S] [--ttl S]`
  devuelve un JSON con el arriendo, nombre de VM, ID en Boat y vencimiento.
  `--candidatas A,B` limita la concesión a esas VMs de `pool.json` del mismo
  repositorio y sólo se admite en clases distintas de `preparar`.
  Entre las VMs con cupo, `pedir` pospone las que tienen un apagado pendiente
  o cuyo último evento de energía para el ID vigente es un apagado. Mientras
  sigue una reanudación, da preferencia a las candidatas que ya están listas.
  Elige por menor proporción de lugares ocupados y desempata en el orden de
  `pool.json`. Un diario ilegible deja la VM al final. Si la lectura del diario
  falla al validar la candidata, `pedir` prueba con las demás.
  Cuando el pool confirma que una VM está lista después de un evento
  `apagada` del mismo ID y sin un apagado pendiente, registra `encendida`.
  La VM vuelve al orden por carga.
  Los valores predeterminados son prioridad `otra`, espera de cero segundos
  para un lugar y arriendo de 900 segundos. La espera admite de 0 a 7200 s
  y el arriendo de 300 a 3600 s. Una VM está arrancando cuando Boat la
  muestra en arranque o detenida y su marca en `operacion.json` para ese ID
  registra un `inicio` de hace menos de 420 s. Para marcas anteriores se
  toma `desde` como `inicio`. Cualquier pedido que tenga la VM como candidata
  puede adoptar esa reanudación y deja libre el candado de la VM entre
  consultas. Si a los 90 s del último POST Boat aún la muestra detenida,
  `pedir` puede reenviar el `resume` y renovar `desde`. Los reenvíos
  conservan `inicio`. Si Boat la muestra en arranque, `pedir` sigue
  consultando su estado. Un pedido que sigue una reanudación permite al
  siguiente turno elegible arrancar otra VM detenida. Las concesiones
  cuando una VM queda lista siguen el orden de la fila.
  `pedir` publica el plazo del turno antes de enviar el POST. Mientras alguna
  candidata arranca, el turno puede durar más que `--esperar` y se extiende
  hasta el mayor plazo de esas reanudaciones. Si a los 420 s
  del primer POST Boat sigue sin confirmar que la VM está lista, el pedido
  la rechaza con `Boat no confirmó el cambio de estado`. Si otro proceso
  tiene el candado al vencer el plazo o tras limpiar la marca, un pedido
  que siguió la reanudación tiene hasta 10 s de margen para observar la VM.
  Tras limpiar la marca, el margen se cuenta desde la primera contención
  sin marca. Si el último sondeo encuentra un intento iniciado después
  del vencimiento del que seguía el pedido, rechaza esa candidata.
  Un pedido nuevo puede iniciar otra reanudación de una VM detenida con
  una marca ya vencida cuando se cumplan 90 s desde el último POST. Hasta
  entonces puede seguir sondeando dentro de su `--esperar` y probar
  otras candidatas. Estados como `error` o `cancelled` provocan el rechazo
  inmediato. Si `pedir` no consigue un arriendo, sale con 75.
- `pedir --repo R --corrida ID --clase preparar --vm NOMBRE` reserva toda
  la VM para el repositorio dueño aunque el registro indique `apta: false`.
  Un turno `preparar` impide que la VM siga otorgando lugares y tiene
  prioridad sobre `tren`, `suite` y `otra` una vez que terminan los arriendos
  vigentes.
- `latido ARRIENDO [--ttl S]` renueva el arriendo desde el momento actual.
  El lanzador lo llama cada `ttl/3`. Sólo renueva hasta el máximo absoluto
  financiado. El 69 indica pérdida del arriendo. Antes del envío se concilia
  la reserva. Tras despachar, Jale continúa consultando la carga original.
- `soltar ARRIENDO` libera el lugar y se puede repetir.
- `reservar --repo R --lote ID --clases C1,C2 --ttl S` anuncia un lote del tren
  al formarlo, antes del CI. Repetirlo con el mismo repo y lote reemplaza
  las clases y renueva el vencimiento. El TTL admite de 300 a 3600 s.
  La reserva despierta y mantiene despiertas las VMs aptas del repo con un
  límite positivo para alguna de sus clases, con gasto de Boat desde la reserva.
  Las clases sin límite declarado usan `lugares`. Si el piso de horas o
  monedero está cerrado o el vigía no puede comprobarlo, la reserva no
  protege del apagado por inactividad ni renueva el auto-stop.
  Mientras viva la reserva, un turno `suite` u `otra` entra sólo si deja lugar
  para las clases pendientes. Los arriendos vivos del tren cubren sus clases.
  Si las clases pendientes no caben juntas, la reserva protege entera cada VM que
  admite alguna, el tren las corre una tras otra y las demás VMs siguen abiertas.
  Un turno `preparar` no queda frenado por la reserva del lote.
  Si la reserva impide la concesión hasta vencer la espera, `pedir` devuelve `sin_lugar`.
- `reservar --repo R --lote ID --clases C1,C2 --vence EPOCH` usa un instante
  Unix en segundos, limitado a 3600 s desde la aplicación. Para una reserva
  del mismo repo y lote ya fijada con `--vence`, Boat conserva el menor
  vencimiento. Si la reserva caduca o se libera, Boat descarta los reintentos
  con `--vence` hasta 3600 s después del vencimiento guardado.
  `--ttl` sigue renovando desde el reloj de Boat.
  Un instante alcanzado libera la reserva del lote y devuelve 0. Usa sólo
  una de las opciones `--vence` y `--ttl`. La reserva de relevo con `--vence`
  no despierta VMs ni las protege del apagado por inactividad.
- `liberar-reserva --repo R --lote ID` quita la reserva del lote.
  Se puede repetir. Si el tren omite la liberación, la reserva vence sola.
- `despertar --repo R` reanuda las VMs apagadas o en apagado que cubra un
  lote vivo, sujeto a las puertas de gasto de `encender`. Cada VM espera su
  arranque en paralelo. Salta las VMs con el candado tomado, arriendos, un
  turno que acepten, una reanudación pendiente o un aviso de credenciales.
  Ante un apagado normal pendiente, espera a observar la VM detenida antes
  de reanudarla. `reservar` y `vigilar` lo lanzan en una sesión aparte y
  dejan su stderr en `launchd.err.log`. La causa `lanzamiento` indica que
  falló el inicio del proceso y la reserva sigue vigente.
- `estado [--json]` muestra VMs, arriendos, lugares, puertas de arranque y reservas vivas.
- `menos PROYECTO|VM` pone en pausa la VM abierta con menos pruebas, o la que
  nombres. `pausar PROYECTO|VM` pone en pausa todas las del proyecto. El proyecto
  es el nombre del repositorio, como `hasito`, o `dueño/proyecto`.
  Una VM en pausa no recibe pruebas nuevas, `pedir`, `encender` y las reservas
  del tren no la despiertan. La excepción es la clase `preparar`, que sí la
  enciende: así vuelve con el runner al día, y `vigilar` la apaga después.
  Lo que ya corre termina. Si está vacía se apaga enseguida; si no, la apaga `vigilar`.
  Los pedidos en espera pasan a otra VM o salen con 75 y `sin_vm`.
- `mas PROYECTO|VM` abre una VM en pausa y `reanudar PROYECTO|VM` las abre todas.
  No las encienden: lo hace la primera prueba, también si ya esperaba en la fila.
  Las VMs no aptas o enfermas siguen en pausa. El tope es de 4 VMs abiertas por proyecto. Pasarlo con `--tope N`
  requiere permiso de Felix. Ambos imprimen el saldo del plan y los días que
  dura al ritmo de las últimas 24 horas. Todavía no crean VMs nuevas.
  La pausa vive en `vms/<nombre>/pausa.json`, fuera de `pool.json`, así que no
  invalida el corte de cobertura ni los pedidos en curso.
- `encender NOMBRE|--todas` y `apagar NOMBRE|--todas` actúan sobre VMs
  declaradas y registradas. `encender` espera hasta 420 s a que Boat confirme
  la reanudación. Una VM con arriendos vivos se protege del apagado.
- Los lanzadores piden arriendos desde la MacBook. En otros hosts, si el
  comando no está instalado, si falta `pool.json` o ante otra salida 75,
  usan su host habitual. La primera línea de stderr de una salida 75 es
  `boat-pool: <causa>: <detalle>`. Las causas son `sin_vm`, `sin_lugar`,
  `puerta`, `api`, `apagado` y `enferma`. El detalle de `enferma` nombra
  cada VM con su causa, por ejemplo
  `vm-1: docker-sin-respuesta; vm-2: contenedor-no-arranca`.
- `reporte [--dia AAAA-MM-DD]` escribe una fila TSV por día UTC, con estas
  columnas en orden.

  1. Fecha UTC.
  2. Horas `default`, `large` y `xlarge` (tres columnas), y USD estimados del
     pool. El reporte lee los diarios y registros vigentes y retirados en
     `vms/`. El periodo de cada ID empieza en el `createdAt` que Boat
     confirma con el mismo nombre e ID. Ese `createdAt` puede ser hasta
     60 s posterior a `preparada_en`, porque los dos salen de relojes
     distintos. El periodo termina con el marcador
     `registro.retirado-<epoch_ns>.json` que el lanzador deja tras confirmar
     el borrado. Según el contrato v1.6, si faltaba `registro.json`, el
     lanzador escribe el marcador con `id`, `nombre`, `tipo`, `preparada_en`
     igual a la creación local de la VM y `apta: false`. Si el registro sigue
     vigente, el periodo llega hasta ahora.
     Si faltan ambos registros, los días posteriores al último evento del ID
     muestran `NA`. Boat mide el uso en `/sandboxes/{id}/usage`
     desde medianoche UTC hasta la siguiente medianoche o hasta ahora. Las
     horas suman `seconds / billingMultiplier / 3600` según el tamaño actual
     (`sandboxType`). Si el tamaño cambió durante el día, todas sus horas
     se atribuyen al tamaño actual y los USD siguen sumando `dollars` a
     precio de lista. Sin creación acreditada, todos los días del periodo
     muestran `NA` y el próximo reporte reintenta confirmar la creación.
     Un ID desconocido o reservado y una consulta fallida también dan `NA`
     en las cuatro columnas, con el motivo en stderr.
     Un cierre inválido o un evento de actividad sin ID fuera de todo periodo también dan `NA`.
     El cierre requiere 1 s desde la preparación y creación. A menos de 1 s de medianoche UTC, la creación da `NA` en ambos días y el cierre conserva la consulta del día que empieza en esa medianoche.
     Una VM declarada da `NA` desde su creación si el inventario de Boat
     muestra un ID ajeno a sus registros y diario. Si falta `deletedCost`,
     la consulta falla o el inventario sigue cambiando tras el reintento,
     las cuatro columnas del pool muestran `NA` en todos los días.
  3. Arranques del pool y corridas distintas concedidas, según los eventos
     `arranque` y `concedido` del diario. Las corridas se deduplican por
     repositorio e identificador dentro del día.
  4. Horas facturables ponderadas y USD de la organización, según el
     inventario paginado de Boat con `include=cost,deletedCost`. Incluyen
     las VMs reservadas y borradas y repiten el acumulado del mes UTC en
     curso hasta ahora. Para fechas de otro mes o si Boat no confirma el
     total, muestran `NA` y el motivo sale en stderr.

Cada lanzador escribe de forma atómica `vms/<nombre>/registro.json` en el
directorio de estado al acabar de preparar. El registro v1 contiene
`nombre`, `id`, `repo`, `tipo`, `preparada_en`, `revision_runner`,
`cpu_robada_pct` y `apta`. Se coteja con la declaración y con el nombre e
ID devueltos por Boat. Cada lanzador decide cómo tratar una revisión del
runner distinta de la que necesita.

`vigilar` renueva a `TTL_MAX` (3 h) el TTL de Boat para VMs cubiertas con
`inactividad_min: null` si `archiveAfter` queda a menos de 2 horas, siempre
como expansión acotada.
Con inactividad configurada, la creación y la reanudación fijan el plazo
de auto-stop de una VM ociosa. `vigilar` conserva ese plazo y apaga la VM
si no puede acotarlo. En el peor caso son unas 2.5 horas por VM con
30 minutos de inactividad.
Si Boat no acreditó que la reanudación dejó la VM sin las
credenciales de su creador, `vigilar` reintenta el apagado pendiente y
omite la renovación del TTL hasta que Boat confirme el apagado. Si una VM
lleva 12 días detenida según `stoppedAt`, el vigía avisa que su disco se
acerca al límite de retención de 14 días.

El lanzador de un repositorio puede dejar en la carpeta de la VM un
`disco.json` con `ocupado_pct`, el porcentaje ocupado del recurso más escaso
entre espacio e inodos, y `medido`, los segundos Unix de la medida. `vigilar`
avisa una vez al pasar de 80 % y vuelve a avisar sólo después de bajar de 75 %.
Ignora una medida de más de 6 horas, anterior a la última preparación de la VM
o ilegible, y conserva el aviso como estaba.

Si la llave tiene un alcance que impide listar llaves, `vigilar` registra
que no pudo comprobar su vencimiento. Los avisos se escriben en `avisos.log`
y se notifican mediante macOS.

## Sonda de salud

Un repositorio puede declarar en `sondas` de `pool.json` un comando que
comprueba la VM antes de concederla (véase
[pool.example.json](pool.example.json)). Sin esa clave, `pedir` no cambia.

- `modo` es `sombra` o `activa`. En `sombra`, la sonda sólo registra su
  veredicto y la VM se concede igual. En `activa`, una VM enferma no se
  concede.
- `sondar` y `preparar` son listas de argumentos con ruta absoluta en el
  primero. `preparar` queda para la re-preparación automática.
- `plazo_s` acota la sonda que puede reparar la VM: de 30 a 600 s, 150 por
  omisión.

Una clave distinta de `modo`, `sondar`, `preparar` y `plazo_s` invalida la
configuración, igual que cualquier otro error de `pool.json`.

`pedir` sondea cuando la VM está lista y el turno puede conceder, con el
candado de la VM tomado. No sondea los turnos `preparar`. Agrega
`--vm NOMBRE --id ID` al comando. Si la VM no tiene arriendos vivos, agrega
`--reparar` y usa `plazo_s`. Si tiene arriendos vivos, el plazo baja a 15 s.
Así el candado de la VM, que también cubre hasta cuatro llamadas de 10 s a
Boat y al aviso, queda por debajo de los 60 s del latido del lanzador. El
comando corre desde `/`, sin stdin, con un entorno de `PATH`, `HOME`,
`TMPDIR`, `XDG_*` y `LC_ALL=C`. Al vencer el plazo, el pool mata su grupo de
procesos. También lo mata si `pedir` recibe SIGTERM o SIGINT mientras la
sonda corre. Un veredicto `sana` vale 300 s dentro del mismo pedido.

La sonda sale con 0 e imprime una línea JSON:
`{"veredicto": "sana", "ms": N}` o
`{"veredicto": "enferma", "causa": "<a-z0-9->", "ms": N}`. Cualquier otra
salida, un código distinto de 0, más de 64 KiB o el plazo vencido dan
`indeterminada`. Con `indeterminada`, el pool concede la VM y avisa una vez
hasta la siguiente sonda concluyente.

Cada sonda agrega al diario de la VM el evento `sonda` con `veredicto`,
`causa` si no es `sana`, `ms`, `modo`, `reparar` y `corrida`. En modo
`activa`, una VM enferma recibe la marca `vms/<nombre>/enferma.json` y el
evento `enferma`. `pedir` prueba la siguiente candidata. Si ninguna está
sana, sale con 75 y la causa `enferma`. La marca deja la VM fuera de
`pedir`, de los despertares por reserva y de los lugares que cuenta una
reserva del tren, y `estado` la muestra con la línea `enferma`. Sólo un
turno `preparar` puede obtenerla. La marca vale mientras coincidan el ID de
la VM y no haya una preparación posterior a su `desde`, y sólo mientras el
repositorio tenga su sonda en modo `activa`. Nadie la borra: al volver a
`sombra` o quitar `sondas`, el pool la ignora.

`medir_sonda.py` resume las sondas registradas: percentiles de `ms` con y
sin `--reparar`, veredictos, causas de `indeterminada` y los falsos
positivos. Un falso positivo es un `enferma` en modo `sombra` cuya corrida
terminó con código 0 en esa misma VM, según `result.json` de Jale.

```sh
/usr/bin/python3 -I -B fleet/boat-pool/medir_sonda.py --desde 2026-12-01
```

## Pruebas

Ejecuta la suite dirigida en el desk con Python 3.12 y 3.9.

```sh
REMOTE_RUN_HOST=desk remote-run start --carril rapido --sha <HEAD40> \
  --name dirigida-sen-6820 --script fleet/boat-pool/tests/remoto.sh
REMOTE_RUN_HOST=desk remote-run wait -q <id>
```

## Presupuesto de la organización

`boat-pool presupuesto [--datos archivo.json] [--json]` consulta únicamente
los límites y el inventario de la organización de `pool.json`. Hace un GET
de límites y lee hasta diez páginas de 200 máquinas. Si hay varias páginas,
repite la lectura y exige los mismos ID, costes y agregado de eliminadas
(máximo 21 GET, timeout de 10 s por petición). No lee diarios, completa arriendos ni evalúa la admisión.
La salida 0 significa que se emitió el informe. Consulta `incertidumbre`
y `margen_usd` antes de interpretarlo. Un valor desconocido sale como
`null` en JSON. El dinero se entrega como texto decimal en USD.

El tope mensual es 250 USD para toda la organización. El margen al corte
resta cargos pagados y compromisos pendientes del mes UTC. Puede ser
negativo. Un plan de 100 USD con 10 500 000 segundos a 100 000 s/USD
incluye 105 USD de valor de uso. Solo el cargo del plan entra en el gasto.
La renovación cambia la cuota del ciclo. El informe conserva por separado
los saldos observados de paquetes y monedero, sin asumir que se suman
o se reponen. La demanda futura hasta el fin del ciclo extrapola el uso
de las últimas 24 horas a ritmo constante o doble, truncando a segundos
enteros. El exceso sobre la cuota restante no predice compras ni autoriza
arranques.

### Comprobantes locales

Sin datos privados no se conoce el margen. Guarda fuera del repositorio
un JSON de hasta 1 MiB, solo legible por su dueño. No se envía a Boat.
Ejemplo sintético con corte a medianoche UTC y lectura a las 00:01:00 UTC
del 16 de diciembre de 2026. Si el plan y su periodo coinciden con los
límites y el monedero conserva 15 USD, `contabilidad_al_corte` muestra
`hasta` y un `margen_contable_usd` de 137 USD (250 − 100 − 10 − 3).
Solo describe los comprobantes hasta medianoche. El minuto siguiente
queda sin cubrir, por lo que `margen_usd` es `null`. Ningún margen
autoriza gasto.

```json
{
  "org": "demo", "moneda": "USD", "completa": true,
  "desde": "2026-12-01T00:00:00Z", "hasta": "2026-12-16T00:00:00Z",
  "inicio_ciclo": "2026-12-02T00:00:00Z", "saldo_inicial": "15",
  "total": {"fuente":"extracto", "unidad":"segundos_ponderados", "segundos":250000,
            "desde":"2026-12-01T00:00:00Z", "hasta":"2026-12-16T00:00:00Z"},
  "movimientos": [
    {"id":"a","tipo":"plan","estado":"pagado","fecha":"2026-12-02T00:00:00Z","usd":"100","monedero":"0",
     "desde":"2026-12-02T00:00:00Z","hasta":"2027-01-02T00:00:00Z"},
    {"id":"b","tipo":"paquete","estado":"pagado","fecha":"2026-12-03T00:00:00Z","usd":"10","monedero":"0"},
    {"id":"c","tipo":"otro","estado":"pendiente","fecha":"2026-12-04T00:00:00Z","usd":"3","monedero":"0"}
  ],
  "usos": [
    {"id":"u1","origen":"bx_abcdefgh","proyecto":"demo","tipo":"pool","segundos":600,
     "desde":"2026-12-03T00:00:00Z","hasta":"2026-12-03T01:00:00Z"},
    {"id":"u2","origen":"eliminadas","proyecto":"demo","tipo":"ci","segundos":120,
     "desde":"2026-12-03T00:00:00Z","hasta":"2026-12-03T01:00:00Z"}
  ]
}
```

- `completa` declara la cobertura de cargos, compromisos, movimientos
  y comprobantes de CI desde el inicio del mes hasta el corte, máximo
  15 minutos atrás. Usa listas vacías solo para ausencias comprobadas.
  Se requiere exactamente un pago del plan al precio vigente para
  confirmar margen. Sus campos `desde` y `hasta` acreditan el ciclo vigente
  y deben coincidir con los límites publicados, incluido el inicio si consta.
  Incluye también el comprobante si fue anticipado en un mes anterior.
  En ese caso su cargo y variación de saldo quedan fuera del mes actual.
- `total` acredita por una fuente independiente el consumo de toda la
  organización en segundos ponderados desde el inicio del mes hasta el
  mismo corte que los comprobantes. Para conciliar `margen_usd`, el corte
  debe coincidir con el inicio de lectura UTC al segundo. Si difiere, el
  inventario queda sin atribuir y no se calcula un residual por diferencia.
  Si vence la evidencia o cambia el mes o el ciclo durante la consulta,
  ambos márgenes quedan desconocidos.
  El corte no puede preceder al inicio del mes. Con cortes iguales, el
  mínimo de segundos incluidos usados debe caber en cada ventana que
  contiene el ciclo (mes y últimas 24 h), descontando los usos acreditados
  que terminan antes de la renovación o justo en ella. Los usos que cruzan
  una frontera conservan su intervalo sin suponer cómo se repartieron.
  Si las ventanas se contradicen, se informa la incertidumbre y se omiten
  las atribuciones, el residual y ambos márgenes.
  Los identificadores deben venir sin espacios en los extremos.
- Cada movimiento lleva ID estable, fecha, cargo externo `usd` y variación
  firmada de saldo `monedero`. Para un movimiento interno usa tipo
  `monedero` con cargo cero. Un pendiente tiene variación cero. Un pago
  sustituye al pendiente del mismo ID, tipo e importe. Las copias idénticas
  cuentan una vez. El saldo inicial más las variaciones debe cuadrar.
- Cada uso aporta segundos ponderados de un intervalo semiabierto por ID
  de VM o del único agregado `eliminadas`. Usa ID único e intervalos
  disjuntos por origen, clasificando cada tramo como `ci`, `pool` u `otro`.
  No dupliques una ejecución de CI como uso del pool. El informe distribuye
  el inventario mensual (`inventario.total_s`) una sola vez. Para CI fuera
  del inventario usa origen `externo`, limitado a la diferencia entre
  `total.segundos` y el inventario. El saldo sin atribuir de todos los
  orígenes queda en `desconocido_s`.
