# Revisión

Procedimiento completo de review de cambios de `felix-mode`. Lo lees antes de
diseñar con `architect` o `arena`, antes de cambiar de enfoque, antes de abrir
un PR o editar su cuerpo, antes de pedir una ronda de review de un cambio y
antes de vetar, corregir o registrar un hallazgo. Los nombres en negrita que no son reglas de este archivo, como
**Unidades**, **Autonomía** y **Verificación**, son secciones de
[SKILL.md](../SKILL.md).

- **Riesgo.** Antes de cada ronda, trae la rama de entrega y corre
  `scripts/risk-classify` de esta skill desde el checkout del cambio.
  Compara con los patrones de `.agents/high-risk-paths`, uno por línea y sin
  prefijo, lo que cambiaron desde el merge-base HEAD, el stage, el working
  tree y esa rama, y marca `rename de directorio` cuando git podría mover un
  archivo; su `--help` da la sintaxis. Si imprime `Nivel: alto`, el nivel es
  alto. Si sólo lista archivos que la rama no tocó, o un `rename de
  directorio`, actualiza la rama con el destino y vuelve a correrlo. Una capa
  de una pila corre el script como fija
  [Pilas](merge.md#pilas-la-base-aterriza-primero) y conserva su
  rama. Si imprime `Rutas:`, clasifica
  el diff completo con las demás señales de **Alto riesgo**. Si sale con 2,
  corrige lo que dice antes de la ronda; un error no cuenta como normal. Un diff que crece puede subir de
  nivel. El brief de cada ronda abre con `Nivel: <normal o alto> por <señal
  o ruta>`, y tu respuesta repite el nivel y su motivo.
- **Pre-vuelo.** Antes de cada ronda, atiende los comentarios abiertos del
  PR, corrige lo que ya sabes que falla y corre la prueba dirigida del
  cambio. El brief nombra los checks que faltan o que ya fallaban. Empuja
  las correcciones de la ronda en un solo push y deja la rama destino para
  el final, como fija
  [Sincronizar una vez, al final](merge.md#sincronizar-una-vez-al-final).
  Si la rama base del PR es la rama de otro PR abierto, el PR es una capa
  de una pila: antes de sincronizarla o de pedirle una ronda, sigue
  [Pilas](merge.md#pilas-la-base-aterriza-primero).
- **Decisión antes del despacho.** Tras el pre-vuelo y antes de abrir una
  ronda, también al renovar APTO o entregar al tren, corre desde el checkout
  `scripts/decidir-revision < historial.json` de esta skill. Guarda entrada
  y salida con la evidencia y muestra por puesto la acción, el motivo, el
  head de partida, el de entrega y la evidencia. Despacha sólo los puestos
  indicados. Si faltan datos, hay contradicciones o el comando falla,
  acláralos antes de seguir. La salida planifica, nunca otorga APTO.
  Ejemplo de entrada para una corrección normal (sustituye los SHA y las
  referencias por los reales):

  ```json
  {
    "head": "bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb",
    "nivel": "normal", "doble": false, "destino": null,
    "rondas": "continuar", "evidencia": "riesgo, veto y diff A..B",
    "GPT": {
      "head": "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa", "nivel": "normal",
      "tipo": "completa", "veredicto": "NO APTO",
      "alcance": "acotado", "evidencia": "acta de la ronda 1"
    },
    "Claude": null
  }
  ```

  - Toma `nivel` de **Riesgo** y `doble` del paso 2 de **Entrega al tren**.
    Pon `continuar` sólo tras aplicar **Rondas**, incluidas sus pausas.
    En `evidencia` cita las salidas y el registro que justifican esos datos.
    Para renovar, da en `destino` el SHA de la rama destino actualizada.
    La ayuda llama a `apto-vigente` desde cada origen acreditado que deba
    renovar. Guarda la salida en `consulta` del puesto y repite la de GPT
    en la raíz. Fuera de esa comprobación usa `null` en `destino`.
  - Por puesto copia de **Constancia** el último dictamen literal y su
    evidencia, con tipo `completa`, `delta` o `sincronización`. Usa `null`
    sólo si nunca revisó. Desde el head que juzgó ese puesto, indica
    `enfoque`, `comportamiento` o `producción` si aplica la excepción
    correspondiente de **Ronda delta**, y `acotado` en otro caso.
    Evalúa el parche propio. Si `APTO vigente` confirma que sólo se incorporó
    el destino al head revisado, sus archivos de producción entrantes no
    exigen completa. Si imprime `Ronda delta` para un alcance acotado, el
    puesto hace una sincronización que no cuenta para el límite de **Rondas**.
    Aplica después **APTO doble** por puesto. Con vigencia y sin veredicto
    literal sobre la entrega, el puesto que ya revisó hace delta y quien
    nunca revisó hace completa.
    Un intento sin dictamen sigue **Normal** dentro del despacho original.
    No avanza el historial ni abre otra ronda.
  - Para solicitar **Cierre por comando** añade `cierre` con `desde` y
    `sobre` (SHA revisado y corregido), `critical` (si la ronda trajo
    alguno), `abiertos` (lista completa de ids tras el veto),
    `dirigida_verde` (referencia al recibo sobre el corregido) y
    `comandos` (objeto por id con `comando`, `rojo`, `esperada` y `después`
    como textos). Verifica tú que las salidas demuestran **Prueba** antes
    de aportarlas. Para renovar un cierre ya registrado, presenta ese
    mismo objeto como `constancia_cierre`. El puesto conserva su NO APTO.
  - El ejemplo pide una delta GPT desde A. Si sube a alto, la completa
    lleva gpt-6.3-astra y opus-5.6 en `high`, independientes y con contexto
    nuevo. Si ambos aprueban A y una delta GPT aprueba B, en **APTO doble**
    falta sólo opus-5.6 en `high` desde A sobre B si el delta es acotado.
    Deben quedar los dos APTO literales sobre B. Si B sólo sincronizó A
    con APTO vigente, sin doble se evitan ambos despachos y con doble
    ambos revisan B. El respaldo de **Normal** ocupa el puesto GPT.
- **Normal.** Toda review de cambios la hace un revisor independiente
  gpt-6.3-astra en `high`, con contexto nuevo y evidencia primaria. Si
  gpt-6.3-astra no está disponible, o su corrida termina o se corta sin
  veredicto o con `SIN DICTAMEN`, relanza la misma ronda sobre el mismo
  head con gpt-6.2-sol en `high` y el mismo brief. El relanzamiento no es
  otra ronda. Guarda el intento de gpt-6.3-astra y su motivo con la
  evidencia del encargo; ese intento no lleva línea propia. Al despachar
  el respaldo, la línea de **Constancia** del asiento pasa a `gpt-6.2-sol
  high` y sigue `pendiente`, con la misma ronda y el mismo head. Si
  gpt-6.2-sol también termina sin veredicto, la línea copia `SIN DICTAMEN`
  y rige **Sin revisor**. Las demás reglas llaman a este asiento el
  revisor GPT. Para **Ronda delta** y **APTO doble**, el historial es del
  asiento y no del modelo: si gpt-6.2-sol revisó un head anterior,
  gpt-6.3-astra recibe la ronda que ese historial fija, y al revés. Donde
  pstack pida `interrogate`, `thermos` o un veredicto independiente para
  un cambio normal, ese revisor cumple el paso.
- **Alto riesgo.** Corre `interrogate` con dos revisores independientes:
  el revisor GPT de **Normal** por Transporte, siempre como Reviewer A, y opus-5.6
  en `high`, el asiento Claude que trae la hoja. Ese asiento corre sólo en
  las rondas completas de alto riesgo y en el **APTO doble**. Vetas sus hallazgos con **Prueba**.
  Cuentan como señales: escrituras a producción o a un sistema de cliente
  (ICG, ERP, pagos, CFDI, nómina), migraciones o borrado de datos,
  autenticación y permisos, cálculos de dinero o impuestos, contratos entre
  paquetes o servicios, y las rutas de `.agents/high-risk-paths`.
- **Prueba.** El brief de todo revisor pide que cada critical o warning
  traiga el comando que corrió, la salida que imprimió y la salida que exige
  la intención, como el brief de `interrogate`. En un hallazgo de
  documentación, el comando muestra las líneas que se contradicen. En un
  warning de probabilidad baja, muestra las líneas que causan el daño
  cuando ocurre el disparador, sin reproducirlo. En el
  veto lees todos los hallazgos y corres un comando sólo donde su salida
  puede cambiar tu decisión: el de todo critical, el de todo hallazgo que
  vas a rebatir, bajar de clase o diferir, y el de todo hallazgo cuya
  salida pegada no muestra lo que afirma. Un `previo` pide además su
  comando sobre la base, como fija **Diferible**. Aceptas los demás warning
  con la salida que pegó el revisor, porque su corrección ya lo reproduce.
  Esa corrección muestra el comando en rojo sobre el head revisado y con
  la salida esperada sobre el head nuevo. Si sobre el head revisado el
  comando no sale en rojo, el hallazgo vuelve al veto y lo rebates con esa
  evidencia. Un critical o warning sin comando no queda abierto, y tampoco
  uno cuyo comando, ya corrido por ti, no muestra lo que afirma.
- **Clase.** El brief de todo revisor copia esta matriz y sus
  definiciones, y pide en cada hallazgo, también en un NO APTO,
  `Probabilidad`, `Gravedad` y el disparador: el llamador, la entrada o el
  estado del sistema real que lo produce. La clase sale de la matriz:

  | Gravedad \ Probabilidad | alta | media | baja |
  |---|---|---|---|
  | alta | critical | critical | warning en nivel alto, nit en normal |
  | media | warning | warning | nit |
  | baja | nit | nit | nit |

  Probabilidad alta: el uso habitual lo dispara. Media: lo dispara un caso
  raro que el sistema ya produce, como un reintento, un timeout o una
  entrada vacía. Con probabilidad alta o media, el hallazgo cita lo que
  hoy produce el disparador: el llamador, el job o el dato, con archivo y
  línea o con la consulta que lo muestra. Baja: el hallazgo no trae esa
  cita, el disparador no aparece hoy en el código ni en los datos, o pide
  una combinación que nada genera. Una carrera entre dos operaciones es
  baja mientras el hallazgo no cite el mecanismo que la genera, como un
  reintento, un job programado o un doble envío. Gravedad alta: pierde o
  corrompe datos, escribe mal en producción o en un sistema de cliente,
  calcula mal dinero o impuestos, o abre acceso. El hallazgo de gravedad
  alta dice cuál de esas consecuencias causa; sin ella, la gravedad es
  media o baja. Media: da un resultado
  incorrecto o un fallo que pide intervención y se recupera. Baja: causa
  una molestia sin efecto en datos ni resultados. El revisor da APTO
  cuando no queda critical y todo warning que queda lleva
  `Diferible: sí`, como define **Diferible**. En el veto confirmas el disparador
  además del comando. Si no lo encuentras en el código ni en los datos, la
  probabilidad es baja. Un critical o warning que el veto baja a nit queda
  en el registro como `rebatido`, con la clase que traía y la búsqueda que
  hiciste como evidencia. El revisor delta lo reabre sólo con la cita que
  faltaba. Si conserva gravedad alta en nivel normal, queda `asumido`.
- **Diferible.** En nivel normal, el brief de todo revisor copia esta
  regla y pide en cada warning `Diferible: no` o `Diferible: sí, <razón>`.
  El warning con `Diferible: sí` queda fuera del veredicto del revisor.
  Un critical bloquea siempre. El revisor decide cada warning en este
  orden. Primero, el warning lleva `Diferible: no` si explica un gate o
  una prueba en rojo, aunque ya fallara en la base, o si el PR rompe un
  caso que la base resuelve. Después busca una de dos razones. `previo`:
  la base del PR ya tiene el mismo defecto, y el hallazgo trae el comando
  que lo muestra sobre la base, como `git show <base>:<archivo>`, y su
  salida. `raro`: la probabilidad es media, el daño es un fallo visible
  que se recupera al reintentar o con una intervención, y ni el objetivo
  ni la condición de terminado del brief mencionan su disparador. Sin
  razón, o ante la duda, el warning lleva `Diferible: no`. En nivel alto
  el brief omite esta regla y todo warning bloquea. En el veto repites
  esa decisión. Para `previo` corres el comando sobre la base. Para
  `raro` lees el brief y la salida del hallazgo. Si la razón se
  sostiene, el warning queda `diferido`. Abres un issue con el hallazgo,
  su comando y su salida, y con la regla que lo impide si es mecánico. El
  PR sigue sin corregirlo, y el arreglo y la regla siguen **Unidades**.
  Si no se sostiene, queda `abierto`, lo corriges y el head nuevo pasa
  por **Ronda delta**. El revisor delta reabre un `diferido` sólo si el
  delta cambia su razón.
- **Rondas.** La ronda 1 es completa, y cada revisor del nivel recibe el
  diff completo. Las siguientes siguen **Ronda delta**. Las rondas se
  cuentan por enfoque. La cuenta empieza en la ronda 1 del cambio y vuelve
  a empezar en la ronda completa que sigue a un cambio de enfoque. Si el
  enfoque cambia tras la ronda 4, la ronda 5 del registro es la ronda 1
  contada del enfoque nuevo. Una review converge cuando la ronda deja,
  tras el veto, menos critical y warning en `abierto` que la ronda contada
  anterior, y ninguno es otro caso del mismo defecto que una ronda
  anterior ya corrigió, como otra entrada que rompe una validación ya
  corregida. En las rondas 1 a 3 contadas de cada enfoque, tras el veto de
  un NO APTO corrige y corre la ronda siguiente, salvo el cierre por
  comando de **Ronda delta**. En el primer enfoque,
  desde su ronda 4 contada, decide antes de corregir si la review
  converge. Si converge, corrige y sigue las rondas que hagan falta. Si no
  converge, cambia de enfoque. Lee y aplica `principle-attack-the-premise`
  de pstack para escribir la premisa que compartían las correcciones.
  Después rehaz, con un diseño que no dependa de esa premisa, la parte del
  cambio donde caen los hallazgos abiertos, y sigue **Autonomía**. En el
  enfoque nuevo, desde su ronda 4 contada, pausa tras el veto de un
  NO APTO, converja o no la review. En cualquier ronda, pausa también
  antes de cambiar de enfoque por segunda vez. Ese es el límite de un
  cambio sin autorización adicional. Entrega al usuario lo que sigue
  abierto, los dos enfoques, por qué no cerró cada uno y las opciones que
  ves. Las rondas de sincronización no cuentan, y tras su NO APTO corriges
  y sigues. Son las que pide el paso 3 del
  [procedimiento de merge](merge.md) cuando `apto-vigente`
  imprime `Ronda delta`; ese procedimiento define también la excepción de
  altas disjuntas en catálogos de traducción. Un cierre por comando tampoco cuenta. No es una ronda de
  revisor: no entra en la cuenta del enfoque, en `converge` ni en el límite
  de rondas, y no reinicia nada. No salta la decisión de convergencia ni las
  pausas de esta regla, y un cambio de enfoque no se cierra por comando. En el registro, todas las
  rondas se numeran en orden, también las de sincronización y las del
  enfoque nuevo.
- **Ronda delta.** La hace un solo revisor GPT, como en **Normal**, con
  contexto nuevo, también en alto riesgo. Su brief lleva el brief original,
  el registro, el head ya revisado y el diff desde ese head, con
  `git range-diff` si hubo rebase. El revisor marca cada id del registro
  como `resuelto`, `sigue asumido`, `sigue diferido` o `sigue abierto: <motivo>` y busca critical, warning y riesgos asumidos en
  lo que el delta cambió. Fuera del delta reporta sólo un critical. Da APTO
  sobre el head nuevo cuando ningún id sigue abierto, no trae critical
  nuevo y todo warning nuevo lleva `Diferible: sí`, y ese APTO vale por todo el nivel. La ronda vuelve a ser completa si la corrección cambia de enfoque según
  **Autonomía**, si el nivel sube a alto, o si el delta añade comportamiento
  que ningún hallazgo pidió o toca archivos de producción que la ronda
  completa no vio. Un head nuevo que sólo incorpora la rama destino conserva
  su APTO sin ronda cuando lo permite el paso 3 del
  [procedimiento de merge](merge.md).

  **Cierre por comando.** En nivel normal, un NO APTO de una ronda delta que
  no es de sincronización y no trae ningún critical se cierra sin revisor,
  porque cada corrección se acredita con su propio comando y la comprobación
  final sigue después. Vale cuando cada id abierto trae el comando de
  **Prueba** y la corrección no cambia de enfoque, no añade comportamiento
  que ningún hallazgo pidió ni toca archivos de producción que la ronda
  completa no vio. Para cada id, corres su comando sobre el head revisado,
  donde sale en rojo, y sobre el head nuevo, donde imprime lo que exige la
  intención. La prueba dirigida del cambio queda en verde sobre el head nuevo.
  Un hallazgo de juicio sin comando, un comando que no reproduce lo que el
  hallazgo afirma o cualquier otra condición incumplida piden la ronda delta
  de arriba. En alto riesgo y en la ronda 1 no rige. En Jale, Hasito y Mitote
  no sustituye el veredicto de ninguno de los dos revisores del **APTO doble**
  sobre el SHA que se entrega. Fuera de ese par, donde este modo o el
  [procedimiento de merge](merge.md) piden APTO sobre un head, vale el
  cierre por comando que lo nombra. La ronda delta siguiente parte del último head
  que juzgó un revisor y lleva en su registro los ids cerrados así, para que
  los marque. Ningún revisor lee la corrección hasta la comprobación final,
  y ese es el riesgo que acepta la regla.
- **APTO doble.** Rige en Jale, en Hasito y en Mitote. El paso 2 de
  [Entrega al tren](merge.md#entrega-al-tren) puede pedir, justo
  antes de entregar, el veredicto que falte del revisor GPT de **Normal** o de
  opus-5.6 en `high` sobre el SHA que entregas. Un asiento que no revisó el
  cambio hace una ronda completa sobre el diff completo, con el brief
  original. Uno que revisó un head anterior, con cualquiera de sus modelos, hace la ronda que fija **Ronda
  delta**: una delta desde ese head, o una completa cuando esa regla la
  exige. Es la única excepción al revisor único de **Normal** y de **Ronda
  delta**, y la única ronda que corre aunque `apto-vigente` imprima `APTO
  vigente`. Un NO APTO de cualquiera de los dos sigue **Rondas**.
- **Hallazgos.** El brief de todo revisor pide critical y warning. En nivel
  normal pide también los nits de gravedad alta, que son riesgos asumidos.
  Pide cerrar el reporte con `Nits descartados: <n>`, la cuenta de los
  demás nits, sin describirlos. Descarta esos nits sin registrarlos. La clase sale de **Clase**, también en documentación. En la
  review de UI la fija [Menos es más](menos-es-mas.md). Corrige
  cada critical y warning aceptado con el cambio mínimo, difiere el que cumple **Diferible** y rebate con evidencia el que esté mal. Como
  orquestador Claude, escribe tú la corrección de la ronda si cabe en el
  umbral de «Delegación» del routing, o si declaras la excepción que fija esa
  sección. Si lo supera sin excepción, o si corrige un candidato del
  [acumulador](acumulador.md), despáchala. Como orquestador Codex, despacha
  toda corrección de código a un trabajador Claude por la ruta Codex → Claude;
  el umbral y sus excepciones no te aplican. Lo que pide trabajo
  fuera del objetivo sigue **Unidades** y el
  [procedimiento de merge](merge.md).
- **Registro.** Lleva cada critical, warning y riesgo asumido en
  `hallazgos.tsv`, junto a los encargos de la unidad o en el store del
  programa, con las columnas
  `id	ronda	probabilidad	gravedad	severidad	estado	evidencia`. El `id` no
  cambia entre rondas. El estado es `abierto`, `corregido`, `rebatido`,
  `declinado`, `asumido` o `diferido`. `asumido` y `diferido` existen sólo
  en nivel normal. Si el nivel sube a alto, cada uno vuelve a `abierto`
  como warning. Un `diferido` lleva en `evidencia` su razón y su issue. Un id cerrado por
  comando queda `corregido` y su `evidencia` empieza con `cierre por comando`
  y trae el comando, su salida antes y su salida después, con el head de cada
  una. Conserva su `ronda` de origen. Anota
  la cuenta de `Nits descartados` de cada ronda en una fila con id
  `nits-r<ronda>`, `-` en probabilidad y gravedad, severidad `nit`, estado
  `declinado` y la cuenta en `evidencia`. Anota cada cambio de enfoque en
  una fila con id `enfoque-r<ronda>` y los mismos valores en las demás
  columnas, salvo `evidencia`, que lleva la premisa y el enfoque nuevo.
  Su `<ronda>` es la última ronda del enfoque anterior. El brief de la
  ronda delta omite las filas `nits-r<ronda>` y `enfoque-r<ronda>`.
- **Regla por hallazgo.** Si un critical o warning que corriges es mecánico, como un
  patrón de sintaxis, una API prohibida, una forma de import o una regla de
  ubicación o de nombre de archivo, el mismo PR añade lo que lo impide. Sigue
  el orden de `pstack:correct`: arquitectura, tipos, un lint cuyo error
  nombra el arreglo, y por último un test. Muestra en la verificación del PR
  que la regla falla sobre el código anterior al arreglo y pasa después. Si
  la regla sale del objetivo del PR, o pide instalar dependencias o cambiar
  CI, no la metas en el PR. Abre un issue con el hallazgo y la regla
  propuesta, y la regla sigue **Unidades**. El hallazgo se corrige igual en
  el PR. Un hallazgo de juicio no lleva regla.
- **Diseño.** `architect` y `arena` no son review de cambios. En diseño
  normal, la fase B de `architect` corre `arena` con un solo runner opus-5.6
  que entrega dos candidatos estructuralmente distintos. Tú eliges y no hay
  juez cruzado.
- **Diseño disputado.** Lo es un cambio de alto riesgo, con las señales de
  **Alto riesgo**, o un diseño cuyos dos candidatos de opus-5.6 empatan en la
  rúbrica sin un ganador claro. En alto riesgo, `arena` corre desde el inicio
  con opus-5.6 y gpt-6.3-astra. En un empate, conserva los dos candidatos de
  opus-5.6 y suma uno de gpt-6.3-astra. En ambos casos, gpt-6.3-astra en `high`
  es el juez único de todos los candidatos, con fable-5.2 en `high` como
  fallback, según el routing. En
  todo diseño disputado corre además el `arena` de implementación del paso 4
  del playbook Feature, con opus-5.6 y gpt-6.3-astra, y produce dos
  implementaciones completas aunque no veas varias formas válidas. Fuera de ese caso, un solo delegado implementa
  contra el sketch elegido.
- **Sin revisor.** Si no puede correr ningún revisor independiente, la
  puerta sigue cerrada, como dice `poteto-mode`. Tu propia lectura no cuenta como review.
- **Constancia.** El cuerpo de cada PR termina con una línea por revisor
  exigido, con la forma
  `Revisión: <modelo> <esfuerzo>, ronda <n>, <veredicto> sobre <head>`.
  Antes de ellas va una línea
  `Riesgo asumido: <id> <hallazgo>. Disparador: <disparador>` por cada
  `asumido` del registro, y una línea
  `Diferido: <id> <hallazgo>. Razón: <previo o raro>. Issue: <issue>` por
  cada `diferido`.
  Copia el veredicto literal, también NO APTO o SIN DICTAMEN. Mientras el
  head del PR no tiene veredicto, `<veredicto>` es `pendiente` y `<n>` es
  la ronda que lo juzgará. Una ronda delta se escribe `ronda <n> delta`, y
  una de sincronización `ronda <n> sincronización`. Un
  revisor que sólo corre en rondas completas conserva la línea de su última
  ronda, y la línea del revisor delta acredita el head actual, salvo tras un cierre
  por comando. Éste va en su propia línea, después de la del revisor,
  `Cierre por comando: <ids> sobre <head>`, y nombra el head que acredita. La
  línea del revisor conserva su NO APTO sobre su head, y sólo la línea de
  cierre acredita el head nuevo. Un APTO o un cierre que sigue vigente por el
  paso 3 del procedimiento de merge añade `, vigente en <head nuevo>`. En un acumulador sólo cuenta la review final del
  conjunto. Hasta entonces la línea dice `pendiente`, con los revisores del
  nivel vigente. Quien abre el PR la escribe, el orquestador la actualiza
  tras cada ronda y cambio de head, y quien edita el cuerpo la conserva.
  Esta línea sustituye la exclusión de veredictos «CLEAN» del cuerpo en
  «Opening a PR». En una review con [Consejo](consejo.md), cada
  miembro lleva su línea, y la tabla del consejo va antes de esas líneas.
