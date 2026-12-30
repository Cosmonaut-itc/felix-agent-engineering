# Limpieza de disco de la Mini

`limpieza-disco.sh` libera espacio regenerable en la Mini. El LaunchAgent
`com.cosmonaut.limpieza-disco` lo ejecuta al cargar y cada hora, con Nice 10 y
E/S de baja prioridad. Escribe en `~/Library/Logs/limpieza-disco.log`. La
cabecera del script lista las diez reglas y sus umbrales.

## Recorridos y exclusión mutua

Cada `find`, `du` y `lsof` del shell tiene un tope de 600 segundos, sin
coreutils. También lo tienen el inventario, su medición recursiva de una
copia, la recomprobación de corridas fuera del inventario y la captura
adicional de cwd. Diez minutos dan margen sobre la pasada normal de
1–3 minutos y cortan la espera indefinida de File Provider o NFS.
El supervisor Python inicia un grupo de procesos separado y, al
vencer el plazo, envía SIGKILL al grupo, registra regla y ruta y devuelve
124. Espera como máximo un segundo adicional: un proceso retenido por el
kernel puede tardar en morir. Sus salidas van a archivos temporales, de
modo que ese proceso tampoco puede retener un pipe y bloquear la pasada.

Sólo se publica stdout tras completar el recorrido con éxito. La excepción
es `lsof` con código 1: conserva su salida para que una captura parcial no
se confunda con ausencia de uso. Un error o corte de actividad conserva la
candidata; uno de tamaño tampoco autoriza borrado; uno de inventario o
corridas nuevas cierra las reglas 1 y 3. Un corte del listado de cachés no
publica candidatas. El log de topes usa un descriptor separado para seguir
visible aunque la consulta capture stdout y stderr.

La regla 7 busca cachés a partir del home. Recorre cada entrada de primer
nivel por separado, oculta o no, con su propio tope, así que una
raíz que bloquea sólo pierde su propio contenido. Salta estas raíces:

- las rutas podadas por nombre, sin línea en el log: `Documents`, `Desktop`,
  `Downloads`, `Movies`, `Music`, `Pictures`, `OrbStack`, `Library`, `.Trash`,
  `.cache`, `.bun`, `.rustup`, `.android`, `.cargo` y `remote-run`. Se saltan
  antes de consultar `stat`, `xattr` o `find`: TCC bloquea incluso la lectura
  de xattrs de esas carpetas del usuario bajo launchd. Documents y Desktop
  tienen `com.apple.file-provider-domain-id` en la Mini; OrbStack está
  montado por NFS; Library cubre CloudStorage y Mobile Documents;
- las raíces en otro dispositivo que el home, porque `-xdev` no excluye la
  raíz desde la que arranca el `find`, y lo anota en el log;
- las raíces con `com.apple.macl` o `com.apple.file-provider-domain-id`,
  con o sin sufijo `#…`, y lo anota en el log.

Bajo launchd, `/bin/bash` no tiene Acceso total al disco. Abrir un
directorio con `com.apple.macl` (en la Mini, `Codex`, `Downloads` y un
instalador descargado) dispara una aprobación de `sandboxd` que nadie
contesta, y `open` se bloquea. Por ssh no pasa, porque sshd sí tiene ese
acceso, así que una sonda por ssh no reproduce el bloqueo. Si `stat` o
`xattr` fallan, la raíz se salta. No se siguen enlaces simbólicos.

El lock registra pid, inicio del proceso y comando. Pasados 120 minutos
sólo se recupera si el dueño murió, cambió su identidad o dejó de ejecutar
la limpieza. Un dueño vivo o una consulta no verificable conserva el lock y
queda registrado. Para locks legados sin dueño se comprueba que no haya
otra limpieza viva. La adquisición y recuperación se serializan con
`flock` de Python sobre `lock.guard`; el sistema suelta ese cerrojo si muere
el recuperador. El archivo puede permanecer sin bloquear. No hay un límite
global de pasada: muchas candidatas pueden sumar más de 120 minutos; en
ese caso una invocación posterior registra el dueño vivo y sale.

## Temporales de mktemp en el home

La regla 9 considera directorios propios del primer nivel del home
con modo exacto `0700` y nombre `prefijo.sufijo`. El prefijo usa uno o
más caracteres `[A-Za-z0-9_-]`. El sufijo usa de seis a ocho caracteres
`[A-Za-z0-9]`, con al menos una mayúscula y una minúscula. Excluye los
sufijos con forma de palabra capitalizada y dígitos opcionales al final
(`^[A-Z][a-z]+[0-9]*$`). Por ejemplo, `x.AbC123` puede ser candidato y
`x.Backup12` queda fuera.

El filtro no prueba que un directorio se haya creado con `mktemp`. Un
directorio propio con ese tipo de nombre y modo `0700` puede borrarse si
cumple las demás condiciones de antigüedad y uso.

Comprueba el mtime y el ctime de cada entrada con el tope común. Exige
siete días sin cambios, o dos días si al empezar había menos de 15 GB libres.
Conserva la carpeta si el recorrido falla o vence su plazo, si detecta
otro dispositivo o si un directorio tiene `com.apple.macl` o
`com.apple.file-provider-domain-id` (incluidas variantes con sufijo
`#…`). Comprueba los atributos antes de abrir cada directorio y no
sigue enlaces. Un fallo de acceso o de lectura de atributos veta el
borrado.

Reutiliza `EN_USO` de la regla 2 para detectar cwd y archivos abiertos.
Antes de renombrar, comprueba el uso con un `lsof +D` acotado y verifica
que el directorio sigue siendo el mismo. Una captura no verificable lo
conserva.

Sólo renombra en el mismo filesystem, de forma exclusiva, a
`$STATE/borrando-mktemp-<aleatorio>`. En cuarentena repite el recorrido y
`lsof +D` antes de borrar. El recorrido usa el ctime anterior al rename
para la raíz sólo si su ctime coincide en nanosegundos con el leído justo
después del rename. Si detecta actividad, uso o un error, devuelve el
árbol al origen con un rename exclusivo. Si falla la vuelta o el borrado,
los datos que queden en `$STATE` requieren autorización explícita. El log
registra el origen, el resultado y el motivo de conservar la candidata.
`--dry-run` registra la candidata tras las comprobaciones previas al rename.

Un directorio de evidencia que un guion cree con `mktemp -d` en el home
y que cumpla estos criterios se borra tras siete días sin cambios
(dos en emergencia).

## Pruebas de móvil terminadas

La regla 10 borra carpetas `AAAA-MM-DD_HHMMSS` de `~/.maestro/tests` con tres
días sin cambios de mtime ni ctime en todo su contenido. En emergencia el plazo
no se acorta. Otros nombres y los enlaces no se tocan.

Conserva la carpeta que:

- aparece en `lsof` o en el comando de un proceso;
- cita un mensaje o una acción de un hilo de T3 sin archivar;
- cita un encargo (`~/.claude/encargos/*` y `~/.claude/orchestrate/*`) en el
  que algo cambió en los últimos tres días, sea en el contenido de un archivo,
  en un nombre o en el destino de un enlace. No busca dentro de archivos
  comprimidos ni de carpetas enlazadas más abajo del primer nivel.

Juzga todas las carpetas antes de borrar la primera. Como leer las citas tarda,
después vuelve a mirar los hilos, lo que cambió en los encargos, el contenido
de cada carpeta y, al final, lo que está abierto. Si no puede leer algo de eso,
la pasada no borra ninguna y el log dice por qué. Para saber que `lsof` ve los
archivos abiertos, abre la carpeta de pruebas y exige encontrarla en la captura.

Lee los encargos y la base de hilos enteros, unos minutos en la Mini. Por eso
espera 24 horas entre pasadas (`maestro-stamp` en `$STATE`), también si la
anterior falló. `--dry-run` no usa ese sello.

## ~/remote-run

Sobre `~/remote-run` sólo actúan las reglas 1 y 3. Las dos dependen de
`~/bin/pao-inventario.py`, la copia instalada de
`scripts/hosts/inventario/inventario.py`. El script ejecuta el inventario al
empezar la pasada y aplica las reglas 1 y 3 justo después, antes de las
demás.

- **Regla 1.** Borra copias de `work/` que el inventario marca `borrable` con
  clase `inactiva` (siete días sin uso, sin lock y sin corridas vivas o
  dudosas) o `lock-huerfano` (siete días sin uso, con un lock cuya reserva ya
  no está viva; ver «Espejos hermanos»). Una reserva viva o no verificable
  conserva la copia.
- **EMERGENCIA work.** Sólo si al iniciar quedan menos de 40 GB libres,
  la regla 1 usa una hora sin uso. Es temporal hasta SEN-7602; antes eran
  seis. El shell pasa explícitamente
  `--copia-minutos 60` al inventario y recorre el árbol completo con
  `find -mmin -60`. Excluye de esa comprobación `.git/index`,
  `.git/FETCH_HEAD`, `.git/ORIG_HEAD`, los archivos `.git/*.lock` del primer
  nivel y el mtime
  del directorio `.git` (el reemplazo de `index` también lo modifica).
  Sigue recorriendo los demás hijos de `.git`: por ejemplo, un `HEAD`
  reciente veta la copia. Las exclusiones exigen archivos regulares y que
  `.git` sea directorio para ignorar su mtime: un enlace reciente se conserva.
  El nombre de la copia se escapa como literal en los patrones de `find`;
  sus metacaracteres no amplían las exclusiones a directorios anidados.
  Un cambio reciente fuera de `.git`, incluso
  profundo, también la veta. El limpiador legado de la Mini ejecuta
  `git status --porcelain` periódicamente sobre copias viejas: ese comando
  puede refrescar el índice sin usar la copia para una corrida.
  Repite el mtime directo de la copia con el mismo umbral. En modo normal pasa
  `--copia-minutos 10080` y mantiene `find -mtime -7`.
  Ordena las candidatas por `ultimoUso`, de más vieja a más nueva, y mide
  espacio antes y después de cada copia. Para la regla 1 cuando `df` alcanza
  60 GB reales. Los tamaños estimados sólo se registran: no frenan.
  No hay otro tope: si no se alcanza el objetivo, agota las candidatas que
  superan todas las protecciones. En la primera pasada de la Mini,
  23.125 GB contabilizados sólo produjeron 3 GB observados; un límite
  basado en esa suma interrumpiría la emergencia prematuramente.
  Conserva bloqueo global, locks, corridas vivas/dudosas, preparación reciente,
  revalidación de corridas nuevas y rename exclusivo.
  La protección de cwd cubre **los procesos del usuario que ejecuta la
  limpieza**, que crea y usa `~/remote-run`. Toma sus PID vivos con
  `ps -ax -o pid=,uid=,stat=`, filtrando por uid efectivo, antes de consultar
  una sola vez `lsof -a -d cwd -Fn`. `ps -U` también lista procesos de root con
  uid real propio, como el `login` de una pestaña de Terminal, y `lsof` no puede
  leer su cwd: la cobertura quedaba incompleta mientras hubiera una abierta.
  Valida la captura entera antes de la primera candidata:
  cada registro debe ser `p<pid>`, `fcwd`, `n<ruta absoluta>`, sin PID repetidos,
  campos sueltos ni rutas vacías. Si un PID propio falta, vuelve a consultar
  `ps`: si sigue vivo y falta, no borra ninguna copia. Los estados transitorios
  de macOS que empiezan por `?` (como `?` y `?E`) cuentan como vivos y se
  comprueban del mismo modo. Excluye zombies, que ya no tienen cwd. Error,
  diagnóstico, captura vacía o formato no verificable también cierran la regla 1
  con motivo en el log.
  Compara rutas físicas (`realpath`) con frontera de directorio: un cwd igual
  o dentro de una copia la protege. Los procesos de root y de otros usuarios
  quedan fuera de esta cobertura; lo mitigan los permisos: en emergencia
  exige que `~/remote-run` y `~/remote-run/work` sean directorios regulares
  sin bits de lectura ni ejecución para group u other (`mode & 0055 == 0`).
  Si no cumplen, no borra copias ni cambia sus permisos. Esos permisos no
  impiden el acceso de root. La captura es una observación; no elimina la
  ventana de un proceso que cambie su cwd después.
  Mide sólo el tamaño de la copia candidata con el lector del inventario,
  sin cambiar la clasificación de `runs/`. El log anota nombre, bytes asignados
  y último uso UTC por copia, y totales.
  `--dry-run` hace las mismas comprobaciones sin rename ni borrado y enumera
  todas las candidatas mientras `df` siga por debajo de 60 GB. La suma
  registrada no predice cuántas borraría una pasada real: APFS puede
  compartir bloques o retenerlos en snapshots. El log distingue
  los bytes de las copias y el cambio de libre observado por `df`.
  Las demás reglas y la emergencia de menos de 15 GB conservan sus umbrales.
- **Copias con tarea en la fila (temporal hasta SEN-7602).** Con una ventana de
  una hora, una corrida que espera turno podría perder su copia. En
  EMERGENCIA work, la regla 1 lee `pueue status --json` al empezar la pasada
  y conserva la copia que nombra el `meta` de cada tarea de `remote-run` que no
  esté en `Done`. Compara los nombres sin distinguir mayúsculas ni forma
  Unicode, como el disco. Si `pueue` falla, o si alguna de esas tareas no trae
  ruta absoluta o un `meta` válido, la pasada vuelve a la regla de siete días y
  lo registra. En ese caso conserva también las copias que sí identificó y
  busca cambios en el árbol completo. Si no puede consultar la lista, no borra
  copias.
- **Regla 3.** Borra corridas de `runs/` que el inventario marca `borrable`
  con clase `terminal`, más de 30 días, y que tengan archivo `exit`.
- **Orden de comprobación de una copia.** Desde el padre fijado con `cd -P`
  y verificado con `pwd -P`, primero recorre los dos primeros niveles con
  `find -maxdepth 2 -mtime -7` y vuelve a comprobar `runs/`. Considera
  nuevas las entradas con mtime posterior a `MARCA`, creada antes del
  inventario, y las que faltaban en el inventario aunque su mtime sea
  anterior a `MARCA`. En ambos casos consulta `espejo()` del inventario.
  Si el `mirror` corresponde a la copia (sin distinguir mayúsculas), la
  veta. La ausencia de `meta` o un fallo de lectura o formato vetan cada
  candidata. El log identifica la corrida, la copia y si el veto se
  detectó por `mtime` o por estar `fuera del inventario`. Si la captura ya
  validada deja de poder leerse, la recomprobación sigue usando el mtime.
  Después consulta `EN_USO` y ejecuta `lsof +D`. Exige salida vacía, además
  de código 1; cualquier diagnóstico o estado distinto conserva la copia.
  Al final vuelve a comprobar el lock, con `-e` y `-L`, y exige mediante
  `stat` directo que el mtime del propio directorio tenga al menos siete
  días. No hay otro recorrido de árbol entre ese bloque y la acción.
- **Preparación en curso.** Para una corrida que el inventario marca
  `preparacion-abortada`, la regla 1 protege la copia indicada en `meta` durante
  la primera hora. A cualquier edad, también protege la copia si un proceso
  `git-cache instalar` nombra tanto la corrida como su copia y su UID en `ps`
  coincide con el del dueño de la raíz de `remote-run`. La señal de `ps` se
  descarta si el UID falta o no se puede verificar. El log registra la copia y
  la señal. Las demás copias siguen sujetas a las comprobaciones de inactividad
  y uso.
  Si falta la identidad, la preparación veta toda la regla 1 durante 1 h en
  modo normal o 15 min en EMERGENCIA work. Entre 15 min y 1 h en emergencia,
  también veta si hay `git-input` o `git-preparado`, porque el productor puede
  estar reconstruyendo un bundle en el cliente sin un proceso visible en el
  host. Sin esos artefactos, `EN_USO` conserva el veto si detecta rutas en
  `runs/<id>` o falla su captura o lectura. El log registra la carpeta y el
  motivo del veto. Esto deja pasar una preparación vacía de más de 15 min en
  emergencia cuando la captura tampoco encuentra procesos.
  `run-control.json` llega después de `meta`, al encolar. Publicar la identidad
  en el host antes de sincronizar cubriría el tramo previo a `meta` incluso
  sin un proceso visible. Las corridas nuevas durante la pasada conservan su
  veto.
- **Rename antes de borrar.** La regla 1 comprueba con `stat -f %d` que
  `~/remote-run` y `$STATE` (`~/Library/Application Support/limpieza-disco`)
  están en el mismo filesystem. Desde el padre fijado renombra la copia a
  `$STATE/borrando-<nombre>-<UTC>-<aleatorio>`, con aleatorio de
  `openssl rand -hex 8`. Usa `renamex_np` con `RENAME_EXCL`: un destino
  existente o un cambio de filesystem hacen fallar el rename, sin copiar ni
  sobrescribir. Sólo tras el rename ejecuta `rm -rf` sobre el nombre nuevo.
  Un fallo de rename conserva la copia y se anota; un fallo de `rm` deja el
  resto en `$STATE` y se anota. Al empezar, cada `borrando-*` previo se
  registra y se conserva: sólo se trata con autorización explícita.
  En `--dry-run` se comprueba la candidata sin renombrar ni borrar.
- **Borrado anclado.** Las dos reglas fijan su padre físico como cwd. La
  regla 3 conserva el borrado de `./<nombre>` sin rename y exige `exit` de
  nuevo antes de actuar. Si alguien sustituye el padre por un symlink
  después de entrar, la ruta relativa permanece anclada al padre fijado.
- **Entradas ocultas.** Ninguna regla toca un nombre que empiece por punto,
  como `.comprador-*` o `.borrando-*`. Esas entradas sólo las trata
  `borrar_copias.py`, con autorización explícita.
- **Nombres raros.** Un nombre con caracteres de control, tabulador incluido,
  invalida la salida del inventario, y la pasada no borra nada en
  `~/remote-run`.
- **Bloqueo global.** Las reglas 1 y 3 no borran nada en estos casos, y el
  log dice por qué:
  - el inventario falla;
  - su salida no valida;
  - no se pueden listar `runs/` o `work/`;
  - una copia trae el motivo de corridas de dueño desconocido;
  - ninguna copia llegó a clasificarse como `inactiva`, `reciente` o
    `lock-huerfano`. Sólo esas clases prueban que el inventario no halló
    corridas de dueño desconocido, porque su JSON no publica esa lista.
- **Fallos de comprobación.** Se comprueban todos los `mktemp`, la
  existencia de `MARCA`, el estado de cada `find` crítico, las lecturas de
  `meta`, la captura y lectura de `EN_USO`, `lsof`, `cd -P`, `pwd -P` y el
  inventario. Un fallo conserva la candidata y deja motivo en el log.
  Si no se puede comprobar `runs/` en conjunto (incluida la pérdida de
  `MARCA`), se detienen ambas reglas para el resto de la pasada. Un fallo
  de un temporal exclusivo del inventario (`MARCA`, `INV_JSON`, `INV_LISTA`
  o `RUNS_NUEVAS`) o del listado de restos `borrando-*` detiene sólo las
  reglas 1 y 3. Si falla un temporal compartido (`INV_ERR`, `EN_USO` o
  `USO_*`), se detienen también las reglas 2, 5, 6, 7 y 9, que consultan
  `EN_USO`. Cada fallo deja su motivo en el log y ningún veto se revierte
  durante la pasada.
  Si la lectura inicial de `df` no es un entero no negativo, toda la pasada
  sale con código 1 antes de cualquier regla, también fuera de emergencia.
  Es un cierre deliberado ante espacio libre no verificable.
- **Captura de uso.** Los filtros de cwd, basetemp y archivos abiertos se
  ejecutan por separado y añaden a `EN_USO` todas las rutas recuperables.
  Se acumulan los errores de las fuentes (`id`, ambos `lsof` y `ps`), de la
  extracción de basetemp y de cada `sed`, `sort` o escritura de `EN_USO`;
  cada causa se registra. Un fallo al abrir la salida de basetemp cuenta
  como fallo de extracción y no como ausencia de coincidencias. Cualquier
  fallo, o diagnóstico de `lsof` o `ps`, deja sin borrar las reglas 1, 2, 3,
  5, 6, 7 y 9 durante esa pasada. Las reglas 4 y 8, que no consultan `EN_USO`,
  siguen.
- **Regla 7.** Busca cachés de Next.js en el home, raíz por raíz, con las
  exclusiones descritas arriba, y poda
  `~/remote-run` y `~/.local/state`, así que no entra en las copias, el
  registro de propietarios de Fleet ni el estado de comprador.

El script borra un subconjunto del que el inventario llama borrable. Deja las
corridas `preparacion-abortada`, que el inventario sí admite.

### Espejos hermanos, estado y candados

`remote-run` reparte las sesiones de un mismo árbol entre espejos hermanos
`<base>-<sha1(origen\nranura)[:8]>` (ranuras 2 a 8). Cada espejo tiene un
recibo de dependencias en `~/remote-run/espejos-estado/<espejo>.deps` (más su
temporal `.deps.tmp`) y un candado por espejo en
`~/remote-run/locks/<sha256(realpath(espejo))>.lock`. El productor anota la
reserva en el marcador `.remote-run.lock` del espejo, con el id de la corrida.
Otros productores (el del equipo de escritorio) anotan además `locks/<clave>.owner`;
el de la Mini no lo escribe. El limpiador lo comprueba si existe, por prudencia.

- **Qué es un espejo abandonado.** El inventario (`reserva_viva`) replica la
  regla de vida del productor. Una reserva está viva si su corrida tiene
  `exit` de menos de 5 min y su proceso sigue vivo, o no tiene `exit` y su
  proceso sigue vivo; si, sin pid, hay una preparación en curso de menos
  de 1 h; o si, sin pid ni preparación, la corrida (o el marcador, si no hay
  corrida) tiene menos de 5 min.
  Fuera de eso, la reserva está abandonada y el espejo clasifica
  `lock-huerfano`. Cualquier duda (marcador ilegible o con id desconocido,
  lectura fallida) cuenta como reserva viva.
- **Política.** Un `lock-huerfano` borrable (mismas antigüedades que una copia
  inactiva: siete días, una hora en emergencia) se retira igual que una
  copia `inactiva`. Antes sólo se retiraba la clase `inactiva` y todo marcador
  vetaba el borrado; este cambio es deliberado y se puede revertir quitando
  `lock-huerfano` de la lista de clases de `validar_inventario`.
- **Candado del espejo.** Justo antes del rename exclusivo, y en el mismo
  proceso, el limpiador toma `flock` no bloqueante sobre
  `locks/<clave>.lock`. Si está tomado (una corrida reclama el espejo en ese
  instante) no borra y lo anota. Con el candado en su poder revalida el
  marcador y, si existe, `locks/<clave>.owner`: una reserva viva o no
  verificable también detiene el borrado. En modo seco hace las mismas
  comprobaciones sin tocar nada.
- **Estado y anotaciones propios.** Con el candado aún tomado, tras el rename,
  desvincula `espejos-estado/<espejo>.deps`, `.deps.tmp`, `locks/<clave>.owner`
  y los temporales de su reclamo (`locks/<clave>.<id>`). No toca los de un
  espejo que se conserva. Quitar el estado evita que un espejo nuevo con el
  mismo nombre, frío, herede un recibo que certificaría dependencias no
  instaladas.
- **El `.lock` no se quita nunca.** Pesa 0 bytes. Quitarlo mientras otro
  reclamante lo tiene abierto, o lo abre justo después, dejaría que un
  segundo reclamante cree otro archivo en la misma ruta y tome su propio
  candado: dos corridas dueñas del mismo espejo. Por eso ni la regla 1 ni la
  1b desvinculan un `locks/<clave>.lock`, y el inventario lo marca huérfano
  pero no borrable. Un espejo retirado deja su `.lock` de 0 bytes.
- **Regla 1b.** Tras la regla 1 y mientras el inventario sea válido, retira
  los estados y las anotaciones `.owner` huérfanos (los que no corresponden a
  ningún espejo de `work/`) con la antigüedad de la copia, y los temporales de
  reclamo `locks/<clave>.<id>` con más de 1 h. Una anotación huérfana cuyo
  candado está tomado se conserva. Si no se pudo listar `work/`, no acredita
  huérfanos. Lo que no tiene la forma de remote-run no se toca. En modo seco
  registra «[dry-run] retiraría …». Cada retiro se anota en un archivo de
  rastro a medida que ocurre y la pasada lo vuelca al log aunque el hijo
  falle o venza su tope.
- **Limitación conocida.** Un reclamo que ya espera el candado del espejo
  mientras el limpiador lo retira falla al arrancar y hay que relanzarlo: el
  productor crea el directorio del espejo antes de pedir el candado y no
  vuelve a comprobarlo. Corregirlo exige cambiar el productor; no pierde datos.
- **Duplicación.** `reserva_viva` copia la regla del productor. Si el
  productor cambia sus ventanas (5 min, 1 h), hay que actualizar las
  constantes `VENTANA_RECLAMO` y `VENTANA_PREPARACION` del inventario.

Pruebas: `tests/test_espejos_hermanos.py` cubre el hermano vivo (corrida viva,
reserva vigente, reserva en `.owner`), el abandonado (reserva sin corrida,
corrida terminal, runner muerto, antigüedad), el estado huérfano, el candado
tomado, la regresión de los dos dueños (el retiro conserva el inodo del
candado), el rastro de la regla 1b y los mensajes de error. Reutiliza el
arnés `tests/arnes_limpieza.py`. Se ejecutan todas con
`cd scripts/hosts/limpieza-disco/tests && /usr/bin/python3 -B -m unittest discover -v`
en la Mini.

Las pruebas de `tests/test_emergencia_work.py` extraen sólo la regla 1 a un
harness temporal con HOME de fixture. Cubren `--dry-run` y borrado real sólo
dentro del fixture, con rename exclusivo y freno sólo por `df`.
Simulan `df` y, en los casos de decenas de GB, los tamaños estimados,
reemplazando las funciones únicamente en esa copia temporal: el script de
producción no admite variables ni flags para falsear el espacio. Los casos
cwd lanzan un `sleep` real dentro del fixture. Para comparar las mismas
pruebas contra main, `LIMPIEZA_TEST_SOURCE` puede señalar un `git archive`
temporal de `origin/main`; sólo el harness interpreta esa variable.
Ejecutar las suites exclusivamente en la Mini por
`REMOTE_RUN_HOST=mini remote-run start --name limpieza-emergencia`.
`tests/test_recorridos_acotados.py` ejecuta la pasada completa con HOME y
temporales de fixture, comandos falsos en PATH y un tope de 0,5 segundos
inyectados sólo en la copia temporal. Comprueba cortes de find/du/lsof,
salidas parciales, continuidad hasta `fin`, podas y recuperación del lock.
Los casos mktemp comprueban el borrado y la cuarentena dentro del fixture,
la antigüedad en ambos modos, las protecciones y el modo seco.
También admite `LIMPIEZA_TEST_SOURCE` para comparar contra main.

**Premisa y ventanas residuales.** El productor `remote-run` sincroniza
con `rsync --delete` sin tomar el lock de la copia. El lock lo escribe
`runner.sh` después del rsync, de la preparación de git y del scp de `meta`.
La captura del inventario y el trabajo sobre candidatas anteriores pueden
durar minutos; por eso cada copia repite sus comprobaciones en el orden
indicado antes de actuar.

- **Ventana A:** del fin del rsync a `mkdir runs/<id>`, sin lock, sin proceso,
  sin corrida nueva y con el mtime que el rsync restaura del origen. El
  limpiador no puede deducir esa preparación. Puede borrar la copia antes
  de que el productor la use y provocar un fallo de preparación o de entrada
  al directorio. SEN-3915 cambia el productor para tomar el lock antes del
  rsync: es el cierre de esta ventana y, hasta que se mergee e instale, la
  ventana sigue abierta.
- **Ventana B:** una corrida que arranca durante el `rm -rf` podría operar
  sobre un árbol a medias y producir un resultado incorrecto sin fallo
  explícito. El rename previo mitiga esta ventana: el nombre original queda
  ausente y una corrida nueva lo recrea limpio, mientras `rm` actúa sobre el
  nombre separado en `$STATE`. Sigue sin haber exclusión compartida entre
  la comprobación final y el rename; un proceso que ya hubiera abierto la
  copia puede conservar referencias al árbol renombrado.

Felix acepta estas ventanas con la opción C.

## Instalar y actualizar

La instalación necesita la autorización del orquestador de PAO. El commit de
partida debe estar publicado en un remoto. Los archivos se extraen de ese
commit con `git show`, no del árbol de trabajo.

```sh
bash scripts/hosts/limpieza-disco/instalar.sh --en-seco
bash scripts/hosts/limpieza-disco/instalar.sh
```

- **`--en-seco`.** Copia los archivos a un temporal de la Mini, comprueba sus
  sumas y ejecuta allí `limpieza-disco.sh --dry-run` con el inventario del
  temporal. No cambia `~/bin` ni el LaunchAgent. Usa el lock y el directorio
  de estado reales, así que sale sin evaluar si hay una pasada en curso, y
  sólo recupera un lock de más de 2 h si descarta que su dueño siga vivo,
  como haría la pasada horaria. Un lock legado con limpieza viva también
  impide evaluar: el dry-run lo informa y sale.
- **Sin argumentos.** Hace lo siguiente, en orden:
  1. Comprueba las sumas.
  2. Toma el lock de la limpieza; si está ocupado, aborta.
  3. Solicita `bootout`, tolera su error y espera hasta 10 s a que el job
     deje de estar cargado; si sigue cargado, sale con error.
  4. Respalda `~/bin/limpieza-disco.sh` como `~/bin/limpieza-disco.sh.bak-AAAAMMDD`.
     El plist se respalda en `~/Library/Application Support/limpieza-disco/`, fuera de
     `LaunchAgents`. Ninguno pisa un respaldo existente de ese día.
  5. Instala el inventario, el script y el plist.
  6. Suelta el lock y hace `bootstrap`. `RunAtLoad` lanza la primera pasada.

  Si algo falla después del `bootout`, intenta recargar el plist que haya en
  sitio y avisa si el LaunchAgent queda descargado.

El instalador anota en `~/bin/pao-inventario.origen` el SHA de PAO, si está
en `origin/main`, y el blob y el sha256 de `~/bin/pao-inventario.py`. Avisa
cuando el commit no está en `origin/main`. Para actualizar el inventario, vuelve
a ejecutar el instalador desde el `main` nuevo. Todos los `ssh` y `scp`
deshabilitan la multiplexación.

Para volver a la versión anterior, haz `bootout`, copia los `.bak-AAAAMMDD`
sobre el script y el plist, y haz `bootstrap`.
