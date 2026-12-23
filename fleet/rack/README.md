# Rack de pruebas

Panel de Mac Mini y Desk · WSL, con lectura del rack y cancelación
por lanzador en ambos hosts, con la variante
«C · Lugares». Python 3.9 y biblioteca estándar; sin dependencias de frontend.
Cada host entrega `rack-host@1`; el servidor sirve `rack@1` cada 15 segundos.

Las corridas terminales atribuidas a un reinicio se agrupan bajo su carril en
una fila plegable: «N interrumpidas por reinicio» y «No vuelven solas · relanzar
es corrida nueva». Al abrirla se ven la hora local del corte, ticket o «Sin
ticket», asunto o rama y alcance. Empieza plegada y recuerda el despliegue por
host y grupo al refrescar el snapshot. No incluye acciones de relanzar o limpiar.
La celda de lugares libres distingue «Pausa manual» y «Pausa de origen
desconocido», con `resolver con control.py reanudar <grupo>`. Las retenciones
por lanzamiento ambiguo conservan «Retenido al reiniciar · <motivo>» y esa
instrucción; la espera automática de cuotas/Docker conserva su reanudación
automática.

## Canal del tren

La sección Tren muestra una tarjeta por repositorio arriba de los hosts, con
la etapa del lote, sus PRs, el lugar y tiempo de cada corrida y los avisos de
lectura. Muestra ocho PRs en espera y tres lotes terminados de las últimas
12 horas, con «Ver N más». Sin repositorios publicados, la sección se omite.
`tests/test_tren_ui.py` ejecuta el JS de producción con
`tests/tren-ui-check.js`. `tests/tren_browser_fixture.py OUTPUT.html` genera
la página sintética en claro y oscuro para capturas a 390 y 1280 px.

El receptor `recibir_tren.py` acepta por stdin un documento `tren-host@1` de
hasta 256 KiB, con un plazo de lectura de 30 s. El servidor y el receptor leen
el mismo `rack.json`, junto a los scripts por omisión, o el archivo que se
indique con `--config`.
Para habilitar el canal, configura la lista de repositorios, por ejemplo
`{"tren":{"repos":["OWNER/NAME"]}}`. La configuración y el documento rechazan
repositorios repetidos aunque difieran en mayúsculas. El receptor y el servidor
validan los nombres sin distinguir mayúsculas y publican la grafía de
`tren.repos`. En las URL de comentarios, la comparación del nombre sigue
la misma regla y se conserva la URL original. Ambos scripts usan el mismo
directorio de estado y aceptan `--state-dir`.

Una recepción válida marca la hora de llegada y sustituye `tren.json` de
forma atómica. El receptor devuelve 0 al aceptar, 65 al rechazar el documento
o agotar el plazo y 75 si falla la escritura. El rack relee y valida el archivo
en cada ciclo y comprueba `taken` respecto a la hora de llegada guardada.
Publica `rack@1.tren` cuando hay repositorios configurados y existe el archivo.
El dato es fresco durante 660 s desde la recepción. Los títulos y tickets del
tren se consultan en GitHub con el mismo plazo que los commits y se guardan en
`pulls.json`.

## Preparación e instalación

Estos pasos son manuales, después de revisar y fusionar el cambio. No publicar
el puerto por Serve, Funnel, un proxy ni un túnel de red local.

1. En la MacBook, `bash fleet/rack/instalar-desk.sh` copia únicamente la
   instantánea y el despachador autónomo `desk_action.py` a WSL, como
   `~/.local/bin/pao-rack-snapshot` y `~/.local/bin/pao-rack-action`, a través
   del alias SSH `desk`, que entra directo al sshd de Ubuntu. Reemplaza cada
   archivo de forma atómica. No instala servicios, controladores ni llaves.
2. En la Mini, la llave exclusiva del rack es `~/.ssh/id_ed25519_pao_rack`
   (comentario `pao-rack@mini`). Su pública vive en el archivo Windows
   `C:\ProgramData\ssh\administrators_authorized_keys`, que conserva los
   permisos de SYSTEM y Administrators. La línea completa es:

   ```text
   restrict,command="MSYS_NO_PATHCONV=1 wsl -d Ubuntu -u <usuario> -- /usr/bin/python3 -I /home/<usuario>/.local/bin/pao-rack-snapshot" ssh-ed25519 <PUBLICA> pao-rack@mini
   ```

   El shell de OpenSSH de Desk · WSL es Git Bash. Sin `MSYS_NO_PATHCONV=1`
   convierte `/usr/bin/python3` en una ruta de Windows y el comando falla.
   `restrict` quita PTY y reenvíos; el comando forzado ignora lo que pida el
   cliente y sólo devuelve JSON.
3. En la Mini, guardar el destino `<usuario>@<host-desk>` en una sola línea
   en `${XDG_CONFIG_HOME:-~/.config}/pao/rack-desk-ssh`, con permisos 600.
   Debe ser un archivo regular, sin enlace simbólico, del usuario del rack.
   Usar la cuenta de OpenSSH de Windows y el hostname del desk en el tailnet.
   Al actualizar, el instalador recupera el destino de la configuración
   instalada anterior si ambos canales coincidían y el archivo local no existe.
   La entrada `ssh` de `hosts.json` ejecuta `/usr/bin/ssh -T` con
   `BatchMode=yes`, `ConnectTimeout=10`, `IdentitiesOnly=yes` y
   `-i ~/.ssh/id_ed25519_pao_rack` contra el destino local. SSH expande
   `~` por sí mismo. La host key de
   `<host-desk>` debe estar ya en `~/.ssh/known_hosts` de la Mini.
4. Para títulos y proyectos de Linear, poner una API key de sólo lectura en
   `~/.config/pao-rack/linear-key`, con `chmod 600`. Sin ella el panel funciona
   sin títulos y el servidor registra la razón una vez al arrancar.
5. Copiar `fleet/rack/` a la Mini y, allí, ejecutar `bash instalar.sh`.
   Obtiene la IP con `/Applications/Tailscale.app/Contents/MacOS/Tailscale ip -4`,
   verifica los JSON de `serve status` y `funnel status` y aborta si mencionan
   el puerto 8788. También aborta si no puede consultar su configuración.
   Resuelve el dueño mediante `status --json`: `Self.UserID` →
   `User[<id>].LoginName`. Copia `snapshot.py`, `serve.py`, `accion.py`, `desk_action.py`, `index.html` y `hosts.json` a
   `~/.local/lib/pao-rack/` y carga `com.cosmonaut.pao-rack` con KeepAlive y
   `ProcessType` `Interactive`. Sin él, launchd limita al agente: con la Mini
   cargada, `whois` pasa de 3 s y el dueño recibe 403.
   El puerto es **8788**, fijado en `puerto=` de `instalar.sh`; en la Mini
   el 8787 ya lo usa otro servicio. El Funnel existente en 10000 no se modifica.

El LaunchAgent ejecuta `/usr/bin/python3 -I serve.py --bind <IP tailnet>
--port 8788 --owner <LoginName> --name <nombre MagicDNS> --name <nombre corto>`. Logs en `~/Library/Logs/pao-rack.log`.
`bash instalar.sh --desinstalar` descarga el agente y quita sus archivos;
conserva historial, caché, diario de acciones, interruptor, key de Linear, llave SSH y logs.

## Sólo dispositivos del dueño dentro del tailnet

El servidor sólo acepta bind en `100.64.0.0/10` (o `127.0.0.1` para pruebas).
Rechaza con 403 sin datos clientes fuera de `100.64.0.0/10` y
`fd7a:115c:a1e0::/48`. Rechaza cualquier cabecera `Tailscale-Funnel-Request`.
No confía en `X-Forwarded-For`. Resuelve cada IP permitida con
`Tailscale whois --json <ip>`, timeout de 3 segundos y caché de 5 minutos por
IP, comparando `UserProfile.LoginName` con `--owner`. Si no coincide o falla
la consulta o su formato, responde 403. `--owner` es obligatorio fuera del
modo loopback; `--tailscale` permite sustituir el binario en las pruebas.
La caché de 5 minutos sólo se usa para lectura. Cada petición a `/api/accion`
y `/api/accion/<id>` exige whois fresco, incluso en loopback: no hereda la
excepción de lectura local. El servidor de pruebas inyecta un whois falso.

Antes de todo eso exige que la cabecera `Host` nombre a este servidor con su
puerto: la IP de `--bind` o un `--name` (sin distinguir mayúsculas), en una
sola cabecera. Si no,
responde 403. Así una página de otro sitio cuyo nombre resuelva a la IP de la
Mini (DNS rebinding) no lee el panel desde el navegador del dueño.
`instalar.sh` pasa el nombre MagicDNS completo y el corto.

Después de instalar, desde otro dispositivo del dueño conectado al tailnet:

```bash
curl -sS -o /dev/null -w '%{http_code}\n' http://<IP-TAILNET-MINI>:8788/
# 200
curl -sS -o /dev/null -w '%{http_code}\n' -H 'Tailscale-Funnel-Request: ?1' http://<IP-TAILNET-MINI>:8788/
# 403
curl -sS -o /dev/null -w '%{http_code}\n' -H 'Host: otro.example:8788' http://<IP-TAILNET-MINI>:8788/
# 403
curl --connect-timeout 3 http://<IP-LAN-MINI>:8788/
# Conexión rechazada: no debe responder HTTP por la IP de red local.
```

Comprobar también desde un dispositivo de otro dueño: debe dar 403. No usar
Funnel para verificarlo. Revisar de nuevo `Tailscale serve status --json` y
`Tailscale funnel status --json`: no deben exponer 8788.

## Datos y operación

`hosts.json` es una lista de `{id,name,transport,argv,actions}`. `local` ejecuta la
instantánea como subproceso y admite `{rack_dir}` en argv; `ssh` ejecuta el
argv sin shell. Un host futuro será otra entrada (no se implementan VMs).
Los hosts se consultan en paralelo con timeout de 25 segundos. Si falla un
host se conserva su último dato bueno, marcado como antiguo. Las lecturas
parciales se indican en `snapshot.errors`. No se exportan comandos, rutas ni
entornos de Pueue. `body.sh` se recorre por líneas, extrayendo sólo MODE,
BASE_REPO, REQUESTED_SHA, BRANCH y SLOT_KIND; nunca se ejecuta ni registra su contenido.

En Linux con `/run/WSL`, el campo opcional `snapshot.wsl_interop` publica
`ok`, la duración de la sonda en `ms`, un `detalle` de hasta 120 caracteres
y la hora UTC de la última transición en `desde`. La sonda ejecuta
`cmd.exe /d /c exit 0` con un plazo de 5 segundos y el socket base
`/run/WSL/1_interop`. Para verificar la sonda se puede indicar otro socket con
`PAO_RACK_INTEROP_SOCKET`. Si la ruta falta o es un enlace roto, la sonda
publica `ok: false` con `detalle: socket ausente` sin lanzar `cmd.exe`, porque
WSL usaría el socket de un proceso padre y daría un falso sano.

El desk guarda cada transición en
`~/.local/state/pao/wsl-interop/transiciones.jsonl`. Al registrar un cambio,
el log rota a `.jsonl.1` si supera 256 KiB. En una caída, PowerShell usa el
interop de la sesión de recolección para buscar procesos `wslhost.exe` de la VM
con `--vm-id` y sin `--distro-id`. El log guarda su PID, hora de inicio y sesión
de Windows, o la causa del fallo de la consulta. Una lista vacía indica que
la consulta terminó sin encontrar procesos visibles que cumplieran el filtro.
La sonda corre en paralelo con las demás etapas de la foto, así que sus plazos
(5 s la sonda, 2 s de espera del candado y 5 s la consulta) no alargan el
snapshot mientras las otras etapas tarden más. Si el candado sigue ocupado a
los 2 s, la sonda publica su medición sin escribir.
El forense queda en el log local del desk.

El desk añade `orphans` y `orphans_total`: procesos que siguen en el cgroup v2
del MainPID de `pueued.service`, o en un subgrupo suyo, sin ser el daemon ni
descendientes suyos. Un subgrupo que desaparece durante la lectura cuenta como
vacío; uno que no se puede leer es un fallo de la etapa. Se
comprueba `pid` + `starttime` entre lecturas y se descartan procesos que
desaparecen, cambian de identidad o abandonan el cgroup. No actúa sobre ellos,
la cola ni la guardia. La lista incluye como máximo 64, ordenados por
`rss_bytes` descendente; `orphans_total` conserva el conteo anterior al corte.
Cada fila tiene exactamente:

- `pid` entero positivo y `comm` de hasta 32 caracteres.
- `origin_task` string decimal o null: se atribuye por fd 1 o 2 a
  `task_logs/<id>.log`, sin exportar la ruta. Sin descriptor atribuible es null.
- `group` de hasta 128 caracteres o null y `origin_state`, uno de `Done`,
  `Killed`, `Running` o `desconocido`, tomados sólo del grupo y estado de Pueue.
  Un resultado terminal `Killed` se distingue del resto de tareas `Done`.
- `rss_bytes` entero no negativo, `cpu_percent` número no negativo o null y
  `started_at` ISO UTC terminado en `Z`. CPU es porcentaje de un núcleo y
  puede superar 100; usa dos lecturas de ticks con intervalo máximo de 0.5 s.

El recolector del campo sólo lee `stat`, `cgroup`, `cgroup.procs` y enlaces de
fd; nunca `cmdline` ni `environ`. Comparte una única espera de 50 ms entre
todos los candidatos, limita `systemctl` a 0.5 s y comprueba un presupuesto
total de 1 s. Un fallo entrega lista vacía/total cero con
`errors.stage=orphans`; debe distinguirse de una lectura válida sin huérfanos.
El servidor admite snapshots anteriores sin ambos campos. Cuando están
presentes, valida la forma, los límites, las fechas y el orden de las filas,
y publica sólo los campos conocidos.
El panel los muestra en una franja abierta entre la capacidad del desk y los
carriles, agrupados por `origin_task` y sin acciones. Cada origen ocupa dos
renglones: tarea, grupo y estado (`Killed` es «Matada», nunca OOM) con memoria y
CPU; debajo `comm pid` y la antigüedad del más antiguo, con la hora en `title`.
La cabecera suma memoria y núcleos (`cpu_percent`/100; null es «—») y avisa
cuando `orphans_total` supera la lista. Desde 4 orígenes muestra tres y «Ver N
más». Sin huérfanos o sin ambos campos no aparece nada. Los textos entran sólo
por `textContent`. Pruebas: `tests/test_orphans_ui.py` con
`tests/orphans-ui-check.js`; `tests/orphans_browser_fixture.py OUTPUT.html`
genera la página sintética para capturas a 390 y 1280 px.

La aceptación privada se ejecuta con
`REMOTE_RUN_HOST=desk ~/.local/bin/remote-run start --carril rapido --name dirigida-orfanos-desk -- /usr/bin/python3 -B fleet/rack/tests/private_orphans.py --run-private`.
Crea su propio pueued y configuración bajo `/tmp`, confirma el origen por log,
excluye un hijo de una tarea Running, mide siete muestras y comprueba limpieza
de su unidad transitoria y procesos. No se ejecuta como parte de la suite local.

El clon del desk no conserva ramas remotas al día, así que la instantánea
entrega la rama solicitada cuando no es un SHA, además del SHA y el
repositorio (`owner/nombre`, sacado de
`remote.origin.url`). El servidor resuelve el ticket con el `gh` de la Mini,
que ya tiene sesión: primero `commits/<sha>/branches-where-head` y luego
`commits/<sha>/pulls`, y toma el primer `sen-<n>` del nombre de rama. Guarda
el ticket, la primera rama y la primera línea del mensaje del commit en
`commits.json`; las entradas antiguas se completan en la próxima consulta.
Una entrada completa no se vuelve a consultar; los datos ausentes se
reintentan cada 30 minutos, con máximo diez commits por ciclo.

Las corridas `remote-run` de Mini y del grupo `hasito` del desk leen sólo
`src` y `mirror` de `meta`, sin exportar `cmd`. Del espejo se consultan rama
y último asunto con Git; si fallan quedan en null. Las tareas incluyen su
prioridad de Pueue. Un ticket ausente se deduce también de `sen-<n>` en la
rama, sin distinguir mayúsculas.

### Admisión de recursos de la Mini

El recolector lee opcionalmente
`~/.local/state/comprador/mini/admission-v1/resource-state.json` de Hasito.
Acepta `resource-state@1` con estado `ok` y antigüedad entre 0 y 30 s. El
archivo debe ser regular, del UID del recolector y de hasta 1 MiB. Los límites
incluyen 4096 filas, 64 recursos por fila y 4096 bloqueantes por recurso. Una
proyección ausente, ilegible, inválida u obsoleta deja la vista nativa. Se puede
desplegar este recolector antes del árbitro. El desk sigue tomando los candados
dentro del grupo y conserva su vista.

El recolector compara el ID, `created_at` y un único `run=` saneado contra
la tarea bruta, con la misma generación del daemon antes y después de la
consulta. Si coinciden varios intentos de esa tarea, muestra el de mayor
`seq`. El nombre gestionado viene del `run=` acreditado. Para esas corridas
se omite `meta`. El campo opcional `admission` publica identidad, fase,
tiempos, recursos, posiciones y bloqueantes saneados (`holder`,
`predecessor`, `legacy`, `unknown`). Se excluyen el diagnóstico de corte, el
inventario de migración, los entornos y los comandos.

Las corridas gestionadas en `Stashed` aparecen en la fila de su grupo con
«Esperando recurso · …» o «Esperando lugar en …». Se muestran hasta dos
bloqueantes y se indica cuántos más hay. Una corrida del legado que ocupa un
lugar conserva su vista nativa: Pueue puede reutilizar el ID de un bloqueante
retirado para una tarea sin `run=`, y el rack no tiene con qué distinguirlas.
El estado de admisión tiene prioridad sobre «Sin actividad» y la barra
empieza con `payload_started_at`. Los lugares ocupados, las
pausas de grupo y el orden de Pueue siguen usando sus estados nativos.

`tests/test_admission.py` comprueba la lectura y el render con los fixtures del
rack. `tests/admission_browser_fixture.py OUTPUT.html` genera una página
sintética sin servidor, con los escenarios `con-admision`, `sin-admision` y
`texto-largo`.

El historial `~/.local/state/pao/rack/history.jsonl` conserva 30 días, sin
duplicar `(host,id,start)`. El estimado usa la mediana de las últimas 20
corridas exitosas con igual host, grupo y nombre sin sufijos `-sol`, `-opus`
o `-rN`; necesita cinco muestras. Devuelve mediana (típico), p10 y p90, con
interpolación lineal entre las duraciones ordenadas. La barra sólo se pone
amarilla al superar p90. No se muestran tareas Done en la API.
Las corridas nuevas se agregan al final del archivo. Las de más de 30 días
dejan de contar en la siguiente lectura correcta de un host y salen del archivo
por lotes de 1,000, en un reemplazo atómico. Si una escritura falla, la
siguiente lectura rehace el archivo completo. `tickets.json` cachea Linear por seis horas, con máximo diez
consultas por ciclo, y se reemplaza atómicamente en cada cambio. `--state-dir` y `--hosts`
permiten usar ubicaciones independientes.

La guardia desk publica `action` (`pausar`, `mantener`, `reanudar` o null) y
`at` ISO UTC, manteniendo `cpu_pause`/`cpu_resume`. Los umbrales instalados se
leen con AST limitado (constantes, dict, multiplicación/potencia; sin ejecutar
el controlador); si faltan o son inválidos son null y se declara error, sin
inventar política vigente. `thresholds` contiene `normal` y `rapidas`, cada
uno con `pause`/`resume`; memoria en bytes. `pressure` es la lectura actual
CPU some avg60, E/S full avg60 y MemAvailable, con su propio `at` ISO UTC.

`status` indica `fresh`, `stale`, `incomplete` o `unknown`. `last_result` es
sólo el resumen del tick de la última decisión, con `evento`, `tick_id`, `at`
y `bloqueos` saneados; no se reutilizan bloqueos con decisión >120 s, tick
incompleto o una lectura nueva que cambió de banda. Los logs se leen acotados
a 1 MiB por archivo, incluyendo `.1`. `last_admission:{at,grupo,id}` viene de
SQLite en modo ro, no del log rotable; ausencia histórica es null y corrupción
produce `errors.stage=guard_admission`. Las otras fuentes fallidas usan
`guard_pressure`/`guard_thresholds`. Todos los campos nuevos son opcionales en
`serve.validate_snapshot` para admitir snapshots anteriores, con tipos/rangos
y whitelist estrictos cuando se proporcionan. La Mini sigue publicando null.

Los lugares libres de un grupo Paused se funden en una celda con su causa.
Presión alta indica la métrica que bloquea; mantener sano indica «Entra de a
una» y la última admisión del grupo. Un gate cerrado muestra su causa, sin
prometer admisión por CPU. Un grupo lleno no muestra pausa; ambiguous/startup
quedan en la celda y no en una línea extra. Sin autoridad/sensor se muestra
estado desconocido. Un grupo Running conserva «Libre».

La página no agrega controles al prototipo. Sólo añade los estados mínimos
pedidos: host antiguo, servidor sin respuesta, progreso sin estimado o
excedido y tarea pausada; una lectura de capacidad ausente se muestra como
«—» o «Sin lectura de CPU». Los lugares se apilan en móvil.

Cada host con tareas `Running` y una lectura de consumo muestra debajo una
tabla ordenada por CPU y después por RAM, de mayor a menor, con una fila final
«Fuera de las corridas». Los porcentajes usan los núcleos y la memoria total
del host. En macOS, una sola llamada a `ps` obtiene CPU reciente y RSS de los
árboles de procesos hijos de `pueued`; en Linux, dos lecturas de `/proc` en una
muestra de aproximadamente un segundo calculan CPU por delta de contadores
y RSS, y la memoria usada del host es total menos disponible. Se incluyen
contenedores Docker atribuibles por sufijo de PID del árbol o, en Linux,
por `sen-test-db-N` y el cwd `worktrees/sen-test-N`. Una sola llamada a
`docker stats` lee todos los contenedores mientras se muestrean los procesos,
porque tarda unos 2 segundos. Los contenedores sin dueño único quedan en el
resto del host, sin sumar otra vez su consumo al total. Si Docker falta o
falla, se conserva el consumo de procesos y la nota indica que no incluye
contenedores. Una tarea cuyo árbol no se encontró muestra «—». `usage` es
opcional en `rack-host@1`: una instantánea antigua conserva su presentación.
La lectura adicional comparte un presupuesto de 4 segundos; argv, cwd y
nombres de contenedores se usan localmente y no se exportan.

La fila muestra proyecto, objetivo, rama y tiempo en espera, con descripción
del ticket o, en su ausencia, asunto, rama u objetivo. Se ordena por prioridad
descendente e id ascendente; muestra ocho tareas por grupo y permite ver el
resto. No permite reordenar ni cambiar cupos u horarios.

## Actividad y referencias

El aviso aparece tras más de 15 minutos sin salida; los arranques Jale con
`MODE=launch` y `SLOT_KIND=verify` indican que esperan liberar sus servidores.
La actividad usa sólo tamaño y `mtime`: el más reciente entre el log de Pueue
(`~/Library/Application Support/pueue/task_logs/<id>.log` en Mini,
`~/.local/share/pueue/task_logs/<id>.log` en desk) y el `log` de
`~/.local/state/jale/pueue/job-…/` o `~/remote-run/runs/<id>/`.
Sin archivos, `last` es null; no se calcula un tiempo de silencio.
La fila conserva tipo y referencia, sin consultar salida hasta correr.

El menú ⋯ ofrece «Cancelar…» y «Copiar referencia»: host e id, grupo, ticket, producto,
objetivo, rama, referencia propia y tiempos. Conserva el menú al actualizar.
`manifest` instala el guion ejecutable en `~/.local/bin/rack-inspeccionar`:

```bash
rack-inspeccionar desk:77
rack-inspeccionar 'rack desk:77 · jale · SEN-5731 · …'
rack-inspeccionar mini:288 --json
```

Consulta el panel por Tailscale y muestra metadatos, actividad y comandos de
lectura para seguir por SSH. Los comandos `remote-run` se ejecutan en la
MacBook y fijan `REMOTE_RUN_HOST` a la máquina de la referencia.
`--json` devuelve la tarea original de la API.
La URL del panel sale de `--url`, de `RACK_URL` o de la primera línea de
`${XDG_CONFIG_HOME:-~/.config}/pao/rack-url`, en ese orden, con la forma
`http://<host>.<tailnet>.ts.net:8788/api/rack.json`. El repositorio es público
y no guarda la URL real. Sin ninguna de las tres, sale con 2.
Códigos: referencia inválida 2, tarea ausente 3, panel inaccesible 4.

## Cancelar una corrida de la Mini o del desk

«Cancelar…» consulta las capacidades de esa corrida con su lanzador antes de
habilitarse. Abre la confirmación aprobada «¿Cancelar <ticket> · <objetivo> en
<host>? La sesión que la espera la verá como cancelada». «No» y Escape cierran
sin actuar. Al confirmar, la fila muestra «Cancelando…» hasta que el lanzador
confirma el resultado; el aviso dura 8 segundos. Sólo el recibo `cancelled`
con `result.exit: 130` acredita una cancelación. La pestaña conserva en
sessionStorage las identidades canceladas `(host, task_id, ref)`: una instantánea
anterior no vuelve a mostrar la misma corrida, tampoco al recargar. Otra
referencia con el mismo ID, o el mismo ID en otro host, sigue visible.
`already_finished` conserva la
salida anterior; `stale_state` pide actualizar y decidir de nuevo. No se escala
una petición observada en fila a detener una corrida que ya arrancó.

El panel nunca ejecuta kill/remove/stash de Pueue. Envía `rack-cancel@1` por
stdin a `/usr/bin/python3 -I ~/.local/lib/remote-run/run-control.py`, una ruta
fija resuelta con el usuario Unix del servicio. No hay shell ni TTY. El único
ejecutor (`Executor`, con el intercambio acotado compartido de `desk_action.py`) usa cwd `/`, un entorno nuevo con HOME del usuario Unix, PATH fijo y
TMPDIR=/tmp; no hereda tokens ni configuración del panel. Tiene plazo de 10 s para Mini (12 s para
cancel, ver «Procedencia de la cancelación») y 40 s para desk,
termina únicamente su grupo de procesos si vence, recoge al hijo y limita la
respuesta JSON a 16 KiB durante la ejecución (como máximo 16 385 bytes
capturados); si excede el límite, termina y recoge sólo su grupo propio.
Un timeout, respuesta inválida o fallo de transporte
significa `unknown`, porque el efecto pudo ocurrir antes del corte.

### Procedencia de la cancelación (C5)

`rack-cancel@1` admite en `cancel` la clave opcional `origin`, con el único
valor `"rack-panel"`. Con ella el controlador guarda el origen junto al instante
de aceptación, y la espera de la sesión, en la MacBook, añade la línea
«Cancelada desde el panel del rack a las HH:MM; no la relances sin preguntar»
en su hora local. La extensión es **por corrida**: el controlador anuncia
`capabilities.cancel_origin: true` sólo si el manifiesto de esa corrida lo
declara, y sólo lo declaran las corridas nuevas del productor actualizado.

El navegador, la API HTTP, el diario SQLite y la envoltura SSH
`rack-desk-action@1` no cambian ni llevan `origin`. Lo añade el canal local
junto al controlador (`desk_action.send`): el ejecutor de la Mini, o el
despachador del desk. Para un cancel, ese canal consulta antes `capabilities`
de la misma corrida al mismo controlador y añade `origin` sólo si la respuesta
es válida (esquema, `ref`, `queued`/`running` booleanos) y `cancel_origin` es
exactamente `true`. Si falta, es falsa o inválida, el controlador falla o el
sondeo vence, envía el cancel anterior sin origen. El sondeo nunca bloquea la
cancelación ni cambia `expected`, y su proceso termina y se recoge antes del
cancel, para no retener el candado del controlador. `status` y `capabilities`
siguen siendo una sola llamada, sin sondeo.

Presupuestos, con un único plazo monotónico: el cancel conserva su ventana
de 10 s y el sondeo sólo usa el margen por encima, hasta 2 s. En la Mini el
cancel local tiene hasta 12 s dentro del presupuesto HTTP de 14 s y su reserva
de recibo; en el desk el despachador da 12 s interiores al cancel y el límite
SSH exterior sigue en 40 s (presupuesto HTTP 44 s). Con menos margen se omite
el sondeo. Si el plazo vence durante el sondeo, no se inicia el cancel y el
resultado es `unknown`. No hay reintentos: cada `action_id` emite un único
cancel, y un duplicado, un GET o un reinicio sólo consultan `status`.

La compatibilidad se decide por camino. Un despachador del desk nuevo añade
el origen aunque el servidor del panel sea anterior, porque la envoltura no
cambió; un despachador anterior cancela sin origen. La Mini lo añade sólo con
el ejecutor actualizado. Un controlador anterior, o una corrida sin la
declaración, conserva la cancelación y el mensaje de siempre. La UI mantiene
su promesa actual; no anuncia la procedencia, porque depende de la versión de
cada pieza. Instalación: cerrar la admisión con el interruptor del host,
esperar a que terminen las llamadas cancel/capabilities admitidas, instalar
controladores y productores de Hasito y Jale, y después el canal de PAO en el
desk (`desk_action.py`) y el servidor de la Mini, en cualquier orden; reabrir.

La instantánea añade por tarea:

```json
{"control":{"launcher":"remote-run","ref":"20261112-184713-d976b4",
 "expected":{"task_id":77,"state":"Queued"},"reason":null}}
```

La identidad se deriva exclusivamente de los campos de la cola: directorio
`~/remote-run/runs/<ref>` o comando fijo de Jale que apunta a
`~/.local/state/jale/pueue/job-<8 alfanuméricos>/task.sh`. Este dato no presume
compatibilidad: sólo el controlador confirma capacidades. No añade lecturas
de `body.sh`, `meta` ni logs. Sin lanzador reconocido, `launcher/ref` son null;
fuera de Queued/Running, `expected` es null. `reason` explica por qué no hay
acción. Instantáneas antiguas conservan lectura y deshabilitan cancelación.
El grupo `otros` sin lanzador reconocido queda deshabilitado;
una corrida reconocida consulta capacidades independientemente del grupo.
Jale directo en la Mini fuera de Pueue no está cubierto por este contrato.
Una tarea con la etiqueta de Pueue `apotheca-remote-run` es del remote-run de
Bodega (repo apotheca). Usa la misma ruta `~/remote-run/runs/<ref>` que Hasito,
así que la etiqueta manda: `launcher/ref` son null, el proyecto es `apotheca`
(«Bodega» en la UI) y `reason` dice que su cancelación todavía no está
disponible desde el panel.

El transporte de escritura es independiente del de instantáneas:

| Host | `actions.transport` | `actions.controllers` | `actions.reason` |
| --- | --- | --- | --- |
| mini | local | remote-run → `~/.local/lib/remote-run/run-control.py` | null |
| desk | ssh | remote-run → misma ruta; jale → `~/.local/lib/jale/pueue-control.py` | null |

El presupuesto se mide con reloj monotónico desde la entrada al manejador HTTP,
antes de whois y de leer el cuerpo. La UI conserva **45 s desk / 15 s Mini**;
el servidor trabaja hasta **44 s / 14 s**, dejando **1 s para entregar HTTP**.
Whois conserva su límite de **3 s**, sin candado durante el proceso. La lectura
del cuerpo completo tiene **5 s** como máximo (hasta 8 s desde la entrada,
incluyendo whois), también con clientes que lo envían byte a byte.

| Parte de la petición | Desk | Mini |
| --- | --- | --- |
| Whois fresco | ≤ 3 s | ≤ 3 s |
| Cuerpo HTTP completo (POST) | ≤ 5 s | ≤ 5 s |
| Admisión al diario | candado ≤ 0.5 s; espera SQLite ≤ 0.5 s | igual |
| Transporte | `min(40, 44 − transcurrido − 1)` s | `min(10, 14 − transcurrido − 1)` s |
| Reserva para guardar el recibo (objetivo) | 1 s | 1 s |
| Espera HTTP por diario y transporte, desde entrada | ≤ 44 s | ≤ 14 s |
| Margen de entrega HTTP antes del plazo UI | 1 s | 1 s |

La cuenta no suma siempre todos los máximos: **whois + cuerpo + diario +
transporte restante + reserva + entrega ≤ 45/15 s**. Por ejemplo, tras 3 s
de whois, 5 s de cuerpo y 1 s de admisión, quedan **34 s desk / 4 s Mini**
de transporte, 1 s de recibo y 1 s de entrega. El mínimo útil antes del
transporte es **1 s**. El tiempo real del diario y de la validación se resta
antes de invocar al ejecutor; sus consultas SQLite comprueban el plazo y
sus esperas no recuperan un presupuesto completo. El plazo de intercambio
incluye también la creación del proceso.

El manejador espera al trabajador sólo hasta el límite monotónico de 44/14 s,
contado desde la entrada, y devuelve `unknown` con la identidad si no terminó.
Esa espera es independiente del candado y de SQLite: una apertura, escritura o
confirmación FULL bloqueada en E/S no queda acotada por el timeout de SQLite
ni por su callback de progreso. El trabajador conserva la intención durable,
la exclusión y el plazo original mientras acaba; nunca recupera presupuesto
ni lanza un cancel nuevo después del límite. La reserva de 1 s ayuda a
completar normalmente el recibo, pero no es la garantía del plazo HTTP.
El seguimiento usa el mismo ID. Los GET de IDs aún desconocidos en memoria
usan como máximo 14 s; al arrancar se cargan las identidades del diario.

Si no queda ese mínimo, no se llama al controlador. Con una intención ya
confirmada se guarda `rejected/deadline`: «No se lanzó una cancelación nueva:
se agotó el plazo. Consulta el mismo recibo». Si no se pudo entrar al diario,
la respuesta es 503/unknown con ese mensaje: no se lanzó nada nuevo, pero
puede existir un recibo anterior con efecto para ese ID. No se afirma que
una acción anterior no ocurrió. Si el transporte pudo actuar, vence o no
puede confirmarse el guardado, queda `unknown` y se consulta el mismo ID.
La UI muestra el texto de rechazo mediante su tratamiento habitual de errores.

El candado sólo protege lectura/intención/guardado del diario, nunca un
transporte. Un registro en memoria excluye `cancel` y `status` simultáneos del
mismo `action_id`; los GET y POST duplicados devuelven el recibo guardado
mientras está en vuelo. Otro cuerpo sigue dando 409 y `pending_reason` sigue
bloqueando un segundo ID de la misma corrida. El registro se libera también
si falla el guardado; la intención durable permite reconciliar después.
Así una consulta lenta no pisa una cancelación posterior ni un cancel pisa
un status posterior. Desk y Mini pueden transportar en paralelo, también
dos acciones independientes del desk. No se cambian los plazos del navegador.

`actions` tiene exactamente `transport`, `controllers` y `reason`; el transporte
`ssh` requiere además `argv`, que debe coincidir **entero** con `DESK_ARGV` de
`accion.py`, incluido el marcador de destino. Cada ejecución sustituye ese
marcador con el mismo archivo local que usa el canal de lectura.
Sólo se acepta ese canal SSH para `id: desk` con lectura `ssh`.
Se valida al cargar `hosts.json` y antes de ejecutar: sólo se admiten las rutas
fijas por lanzador. Un transporte habilitado requiere controladores y razón
null; uno deshabilitado requiere una razón legible de hasta 240 caracteres.
Sin configuración, el host queda deshabilitado. La API no admite rutas ni argv.
El desk también puede tener grupos en pausa: una corrida Queued conserva la
consulta de capacidades de su lanzador; la pausa no implica incompatibilidad.

### Canal SSH del desk e instalación manual

Estos pasos los ejecuta el orquestador **después del merge**. No se ejecutan en
las pruebas. El despachador funciona con Python 3.8+; la instantánea existente
asume Python 3.9, y los controladores tienen contrato Python 3.9. Verificar
Python 3.9+ en WSL al instalar el conjunto.

1. Instalar instantánea/despachador con `bash fleet/rack/instalar-desk.sh` desde
   la MacBook. Los controladores compatibles se instalan desde Hasito y Jale,
   sin modificarlos desde este repositorio.
2. Crear en la **Mini** una llave nueva, nunca reutilizar la de lectura:

   ```bash
   # Ejecutar sólo si la ruta nueva no existe; nunca sobrescribir otra llave.
   test ! -e ~/.ssh/id_ed25519_pao_rack_accion
   ssh-keygen -t ed25519 -N '' -C pao-rack-accion@mini -f ~/.ssh/id_ed25519_pao_rack_accion
   chmod 600 ~/.ssh/id_ed25519_pao_rack_accion
   cat ~/.ssh/id_ed25519_pao_rack_accion.pub
   ```

   Ejecutar `ssh-keygen` sólo tras el éxito del `test` anterior. No copiar la
   privada al desk. La llave no lleva passphrase porque la usa el servicio;
   sólo autoriza el comando forzado de esta sección.
3. Agregar su pública como **otra línea** de
   `C:\ProgramData\ssh\administrators_authorized_keys`, preservando las ACL de
   SYSTEM/Administrators y la línea de lectura. Línea exacta propuesta, donde
   `<PUBLICA_ACCION>` es sólo el bloque base64 de la nueva pública:

   ```text
   from="<ip-tailnet-mini>",restrict,command="MSYS_NO_PATHCONV=1 wsl -d Ubuntu -u <usuario> -- /usr/bin/python3 -I /home/<usuario>/.local/bin/pao-rack-action" ssh-ed25519 <PUBLICA_ACCION> pao-rack-accion@mini
   ```

   **Activar `from=` sólo tras verificar en los logs de OpenSSH de Windows
   que éste ve `<ip-tailnet-mini>` como origen de la Mini.** Si no está verificado,
   omitir únicamente `from="<ip-tailnet-mini>",` hasta completar esa comprobación.
   No sustituirlo a ciegas por una IP de WSL. Git bash requiere
   `MSYS_NO_PATHCONV=1`, igual que la lectura. `restrict` impide TTY y reenvíos;
   el comando forzado no usa `SSH_ORIGINAL_COMMAND`.
4. Confirmar por un canal de confianza que la host key Windows del nombre
   `<host-desk>` ya está en `~/.ssh/known_hosts` de la Mini. No usar
   `accept-new`, ni desactivar su verificación. Instalar el panel actualizado
   en la Mini con `bash instalar.sh`.

El argv cerrado de escritura, sin comando remoto ni datos de la corrida:

```text
/usr/bin/ssh -F /dev/null -T -o BatchMode=yes -o IdentitiesOnly=yes -o IdentityAgent=none -o ConnectTimeout=10 -o StrictHostKeyChecking=yes -o UserKnownHostsFile=~/.ssh/known_hosts -o ClearAllForwardings=yes -o PermitLocalCommand=no -o ControlMaster=no -o ControlPath=none -i ~/.ssh/id_ed25519_pao_rack_accion <usuario>@<host-desk>
```

`-F /dev/null` evita comandos/proxies configurados por el usuario y la
configuración global; no se usa agente ni una conexión multiplexada que pudiera
haber autenticado con la llave de lectura. SSH expande los `~` de las opciones.
La llave de lectura y su argv permanecen independientes.

El panel escribe por stdin una envoltura **interna**, cerrada y de hasta 16 KiB:

```json
{"schema":"rack-desk-action@1","launcher":"jale","request":{"schema":"rack-cancel@1","op":"cancel","ref":"job-AbCd1234","action_id":"action-0001","expected":{"task_id":77,"state":"Queued"}}}
```

El despachador valida también la petición interior por operación, tipos
exactos, identidades y claves duplicadas; acepta sólo capabilities, cancel y
status. El stdin tiene plazo de 5 s y límite de 16 KiB. No recibe una ruta ni
argumentos de controlador. Su **propia tabla fija**, independiente de
`hosts.json`, es:

| Lanzador | Ruta en WSL |
| --- | --- |
| remote-run | `/home/<usuario>/.local/lib/remote-run/run-control.py` |
| jale | `/home/<usuario>/.local/lib/jale/pueue-control.py` |

Invoca `/usr/bin/python3 -I <ruta fija>`, sin argumentos adicionales ni TTY,
con cwd `/` y un entorno nuevo: `HOME=/home/<usuario>`, `PATH=/usr/bin:/bin`,
`TMPDIR=/tmp`, y USER/LOGNAME calculados con la cuenta Unix efectiva. Sólo pasa
`XDG_RUNTIME_DIR=/run/user/<uid>` si existe como directorio propiedad de esa
cuenta. No transmite el entorno de SSH, tokens ni overrides de pruebas.
Comparte con el ejecutor el intercambio acotado: stdout de hasta 16 KiB,
plazo de 10 s para el controlador (12 s para cancel, con el sondeo de
procedencia), terminación de su propio grupo y recogida.
Devuelve la respuesta del controlador, verificando esquema e identidad; el
panel conserva además su saneamiento y validación semántica antes de la UI.

| Fallo propio del despachador | Salida | Respuesta |
| --- | --- | --- |
| Envoltura inválida, claves extra/duplicadas, tamaño, stdin vencido o argv extra | 2 | rejected / invalid_request |
| Lanzador desconocido | 2 | rejected / unsupported |
| Controlador ausente, capabilities | 0 | queued=false, running=false |
| Controlador ausente, cancel nuevo | 0 | rejected / unsupported |
| Controlador ausente, status | 0 | unknown / unsupported |
| Interruptor apagado, cancel | 0 | rejected / unsupported, no se invoca controlador |
| Interruptor apagado, capabilities | 0 | queued=false, running=false |
| Plazo del controlador vencido | 4 | unknown / timeout |
| Salida excesiva o JSON/esquema/identidad inválidos | 5 | unknown / invalid_response |
| Controlador no arranca o termina con otro código | 6 | unknown / controller_failed |

Una respuesta válida del controlador conserva su código 0 o 2. Los errores
propios usan textos fijos sin rutas, logs ni secretos. Un fallo de transporte
SSH, **incluida cualquier salida no cero**, se convierte en `unknown` en el
panel, aunque el despachador haya podido responder antes de cortarse. El
panel nunca repite automáticamente una cancelación incierta; consulta status
con el mismo ID mediante el diario existente.

El límite de transporte del desk es **40 s**, reducido por el presupuesto
restante de la petición descrito junto a la tabla de transporte. Su reparto
orientativo es 10 s de conexión, 10 s de arranque WSL, 10 s de controlador y
10 s de holgura, incluida la entrada JSON; no es una medición de WSL en
producción. Un arranque más lento deja unknown y se reconcilia. No se promete
que la limpieza del trabajo termine dentro de esos plazos. Matar SSH local
no garantiza matar el proceso remoto: el despachador limita su controlador.

Para apagar nuevas acciones en **WSL**, sin tocar lectura ni llaves:

```bash
mkdir -p /home/<usuario>/.local/state/pao/rack
touch /home/<usuario>/.local/state/pao/rack/actions.disabled
# Reactivar:
rm /home/<usuario>/.local/state/pao/rack/actions.disabled
```

Se comprueba con `lstat` antes de cada cancel y capabilities. Cualquier entrada
(archivo, directorio o enlace colgante), o error distinto de ausencia,
apaga las acciones. Status permanece disponible
para reconciliar acciones aceptadas, aunque pueda continuar su limpieza.
El interruptor no revoca una acción que ya superó la comprobación. Es distinto
del interruptor del panel en la Mini y no se copia ni borra al instalar.
Para revocar acceso, borrar **sólo** la línea con la pública/comment de acciones
de `administrators_authorized_keys`; la de lectura sigue funcionando. Borrar
la de lectura tampoco revoca acciones. Conservar el diario y los recibos;
quitar una llave no corta sesiones ni revoca una acción ya en vuelo.

Este canal conserva el contrato y los controladores; el presupuesto y la
concurrencia del panel conservan la autorización y las garantías del diario.
No toca Pueue desde el panel, no cambia cuotas/horarios/prioridades ni permite
comandos generales, Jale directo de Mini o lanzadores no reconocidos. La
instalación Windows/ACL, comprobación de origen y canario de waiters/130 reales
se verifican por el orquestador tras el merge; las pruebas locales son falsas.

### API y autorización

`POST /api/accion` admite sólo `cancel` y la consulta `capabilities` (ensayo sin
cancelar). Envoltura cerrada, sin claves adicionales:

```json
{"schema":"rack-action@1","op":"cancel","host":"mini","launcher":"remote-run",
 "ref":"20261112-184713-d976b4","action_id":"action-0001",
 "expected":{"task_id":77,"state":"Queued"}}
```

`capabilities` usa los mismos campos salvo `action_id`. El servidor comprueba
host, identidad y estado de la instantánea, con máximo 45 s de antigüedad,
y transmite el `expected` exacto al lanzador, que cierra la carrera real.
`GET /api/accion/action-0001` consulta el recibo; no acepta referencias o rutas
nuevas desde el cliente. Respuesta común `rack-action@1`: `action_id`, `op`,
`host`, `launcher`, `ref`, `status`, `result` y `error`; las capacidades añaden
`capabilities`. Errores del controlador se traducen a mensajes fijos sin
rutas, comandos, logs o secretos. 409 indica conflicto, 403 rechazo de acceso
o interruptor, 400 petición inválida. Un resultado incierto se expresa como
`unknown` aun cuando HTTP falle; un ID no hallado responde 404/unknown y nunca
se interpreta como una cancelación fallida. La UI reenvía una vez el mismo
cuerpo con el mismo ID ante ese 404, protegido por el diario idempotente.

Además de Host permitido, cliente del tailnet y rechazo de Funnel, cada POST
exige `Origin` exactamente igual a `http://<Host servido>`, JSON y
`X-Rack-Action: 1`. `Sec-Fetch-Site`, si está presente, debe ser `same-origin`;
no sustituye Origin. No hay CORS ni confianza en cabeceras de proxy.
Whois se vuelve a consultar sin caché en cada petición de acciones. El GET
también requiere whois fresco: puede continuar la limpieza ya aceptada por
el lanzador. No abre una cancelación nueva.

Una acción abierta (`cancelling`, `unknown` o `cancel_unconfirmed`) bloquea
otra cancelación de la misma combinación host/lanzador/ref en el diario,
incluso desde otra pestaña o tras reiniciar el servidor. El POST nuevo da
409 con el ID abierto y capacidades muestra la misma razón. La fila pendiente
sigue visible aunque Pueue indique Done o Stashed. La exclusión tras un recibo
`cancelled` incluye encolado y arranque: un intento nuevo vuelve a aparecer.


### Diario e interruptor

`~/.local/state/pao/rack/actions.sqlite3` es el diario autoritativo, modo 0600,
con commits SQLite `synchronous=FULL`. La tabla `actions` guarda `action_id`
(clave primaria sensible a mayúsculas), digest SHA-256 del JSON canónico,
petición, respuesta, created y updated. Se confirma `unknown` **antes** de
llamar al controlador; después se guarda su recibo. El mismo ID/cuerpo no
vuelve a cancelar; un cuerpo diferente con ese ID es 409/idempotency_conflict.
El diario no se rota ni depende de history.jsonl. No borrarlo para reparar
un timeout o liberar un ID.

Tras una caída entre intención, efecto y recibo, un POST repetido devuelve lo
que sabe el diario. Para `cancelling`, `cancel_unconfirmed` y `unknown`, el GET
consulta únicamente `status` con la misma referencia e ID. Todo `rejected`
de esa consulta conserva `unknown`, sea `not_found`, `unsupported`,
`stale_state`, `idempotency_conflict` o `invalid_request`: un rechazo tardío
no demuestra que la cancelación aceptada no tuvo efecto. No se reenvían
mensajes privados del controlador. La UI guarda las acciones
pendientes en sessionStorage para continuar al recargar esa pestaña. Tras
un error de red consulta el recibo; sólo un 404 autoriza el reenvío único
del mismo `cancel`, cuerpo e ID. La fila y el
aviso distinguen incertidumbre y falta de confirmación del fin de procesos.

Sólo para el desk, el servidor comparte entre pestañas un límite por
`action_id`: como máximo un `status` cada **2 s durante el primer minuto**
desde la intención, y cada **30 s después**. Dentro del intervalo devuelve
el recibo guardado. La hora del último intento se confirma en SQLite antes
del transporte y sobrevive al reinicio. Una consulta en vuelo también excluye
otra de esa acción. La Mini conserva sus consultas habituales. `unknown`,
`cancelling` y `cancel_unconfirmed` siguen abiertos: el paso del tiempo o un
`rejected` de status nunca prueban que no hubo efecto.

#### Cerrar a mano un recibo sin confirmación

Si SSH/WSL falló antes de crear el recibo del controlador, o la cancelación
permanece sin confirmar, Felix o el orquestador pueden cerrar el recibo
**en la Mini**, fuera del panel. Primero apaga nuevas acciones con el
interruptor local indicado abajo y deja terminar los transportes en vuelo.
Comprueba en Pueue del desk (su interfaz habitual o `pueue status`) la tarea
exacta del recibo (`host`, lanzador, ref y `expected.task_id`): confirma con
el lanzador que ya no está cancelándose ni tiene limpieza pendiente. Si hay
procesos o recursos de estado incierto, conserva el recibo abierto. No basta
con que el controlador responda not_found ni con ver Done o una salida 130.

Después ejecuta, sustituyendo `action-0001` por el ID que muestra el panel:

```bash
TMPDIR=/tmp PYTHONDONTWRITEBYTECODE=1 /usr/bin/python3 -I "$HOME/.local/lib/pao-rack/accion.py" --state-dir "$HOME/.local/state/pao/rack" close-receipt action-0001
```

Con un directorio de estado personalizado usa el mismo `--state-dir` que
el servidor. El subcomando usa el mismo candado de escritura SQLite,
transacción y confirmación `synchronous=FULL` que el servidor, y no ejecuta
transportes. Guarda un terminal `rejected/manually_closed`: «Recibo cerrado
a mano tras comprobar la corrida en Pueue. No acredita una cancelación.»
Un ID inexistente o terminal por otra causa se rechaza con salida 2;
repetir un cierre manual devuelve el mismo recibo sin volver a escribir.
Un transporte anterior no puede sobrescribirlo. El próximo GET muestra el
mensaje y la UI deja de consultar; `pending_reason` deja de bloquear la
corrida. Para otro intento usa un ID nuevo. Reactiva las acciones sólo
después de la comprobación. No borres el diario ni recibos de los lanzadores.

Para apagar acciones localmente sin reinstalar ni afectar lectura:

```bash
mkdir -p ~/.local/state/pao/rack
touch ~/.local/state/pao/rack/actions.disabled
# Para reactivarlas:
rm ~/.local/state/pao/rack/actions.disabled
```

Con `--state-dir` usar ese directorio. El interruptor bloquea nuevas
cancelaciones y capacidades; los recibos y consultas de acciones ya aceptadas
siguen disponibles para no abandonarlas. No revoca retrospectivamente una
cancelación en curso.

Instalar el panel con `bash instalar.sh` después de revisión. El controlador
compatible se instala con el procedimiento del repo Hasito; el instalador del
rack no lo copia ni lo cambia. Si falta, la UI no habilita la acción. La
instalación y canarios productivos se hacen en otro paso, nunca con las
pruebas de este directorio.

## Pruebas locales sin hosts reales

```bash
cd fleet/rack
TMPDIR=/tmp /usr/bin/python3 -m unittest discover -s tests -v
TMPDIR=/tmp PYTHONDONTWRITEBYTECODE=1 /usr/bin/python3 tests/check_mutations.py
TMPDIR=/tmp /usr/bin/python3 tests/browser_fixture.py --port 0
```

El último comando imprime una URL en 127.0.0.1 para abrir en un navegador.
Ofrece una corrida sintética de la Mini y dos del desk (remote-run y Jale),
en grupos pausados. Tras confirmar, el
controlador falso responde `cancelling` durante 7 s y luego `cancelled`/130.
Ctrl-C cierra el servidor y borra su directorio temporal. No inicia recolector,
no conecta a hosts y no usa 8787. El fixture genera ambos controladores bajo /tmp y usa el ejecutor de
producción. Su runner comprueba el argv SSH exacto y sustituye sólo la conexión
por un shim Python; el despachador real valida la envoltura y ejecuta los
controladores sintéticos. No se ejecuta ningún binario SSH. Conserva la corrida en sus instantáneas para acreditar que
la fila cancelada no reaparece aunque el recolector todavía la incluya.

Las pruebas son Python 3.9/biblioteca estándar, con whois, transporte, reloj y
controladores falsos. Una guardia de auditoría impide ejecutar ssh, Pueue,
Tailscale o controladores instalados. La prueba JS ejecuta el script real con
DOM, red, reloj y almacenamiento sintéticos, mediante Node si está disponible,
sin paquetes de frontend. Prueba diálogo, No, pendiente, avisos de 8 s,
capacidades, razón configurable, conflictos e incertidumbre/red con el mismo
ID; después del recibo renderiza la instantánea anterior y recarga la página
con almacenamiento conservado. Las pruebas del ejecutor también lanzan
controladores sintéticos generados en /tmp, bajo la guarda global: observan
stdin, aislamiento, entorno y ausencia de TTY, y verifican que el plazo
termina el grupo conocido y recoge el proceso. En macOS, el shim de Python
puede añadir variables de SDK; se comprueba que ninguna variable del panel
llega al controlador. `check_mutations.py` copia el artefacto a /tmp y
acredita que quitar whois fresco, Origin, digest, intención unknown,
conservación de unknown ante rechazos de status o exclusión de canceladas
frente a instantáneas anteriores rompe las pruebas específicas. También
retira la selección por tabla del desk, el interruptor, la validación del argv
y unknown ante fallo SSH. También muta lstat, entorno/runtime, ausencia de
controlador, admisión, mínimo/plazo restante, efecto tardío, transporte fuera
del candado, exclusión de status/cancel, liberación tras fallo y origen del
presupuesto HTTP; también la espera independiente de E/S, el espaciado
del desk, la conservación del cierre manual y su fin de sondeo en la UI.
`tests/test_c5.py` cubre la procedencia: sondeo y un único cancel con
`origin` en la Mini y en el desk, envoltura SSH sin `origin`, degradación ante
controladores anteriores, corridas sin declaración y respuestas inválidas o
vencidas, parser cerrado, presupuestos con reloj virtual, sondeo que retiene
stdout y candado, duplicado/GET/reinicio sin reenviar cancel, y canales
viejos y nuevos por camino. Sus mutaciones (`c5-*`) usan `exchange` en vez de
`send`, añaden origen antes de SSH o en el servidor, aceptan valores
truthy, bloquean el cancel ante un sondeo fallido, abren el parser, sondean
toda operación, ignoran el margen, no recogen el sondeo, reinician el plazo o
reenvían cancel en GET. Borra las copias al salir.

`tests/rack-fixture.json` conserva la instantánea realista para las pruebas de
lectura y render existentes, sin comandos ni rutas.

## Botones −/+ de la Mini

U3.1 habilita lugares y deshacer únicamente en la Mini con el controlador adoptado.
Perfil `suites=3`, `default=1`, `rapidas=3`, tope 7; el tope cuenta `default` aun vacío.
En los dos hosts, la fila de `default` sólo aparece mientras tiene trabajo.
El «+» al llenar el tope explica: «Tope de 7 lugares. Quita un lugar a otro grupo
para añadirlo aquí.» En 1/8 se deshabilita la dirección correspondiente. La cifra
sigue siendo observada mientras se aplica; un parcial muestra observado/deseado,
y unknown conserva el ID y consulta sin reenviar el POST, incluso tras recargar.
El toast ofrece Deshacer durante 8 s desde la confirmación visible. Una instantánea
anterior a la revisión confirmada no revierte visualmente el número.

Se conserva `rack-action@1` y el mismo `POST /api/accion`/`GET /api/accion/<id>`:

```json
{"schema":"rack-action@1","op":"host_capabilities","host":"mini"}
```

`slots` usa claves exactas `schema,op,host,action_id,dry_run,expected,change`;
`expected` contiene `revision,policy_hash,generation,mode:"fijo",slots` con el
vector completo. `change` contiene `group` y `delta:-1|1`. `undo` sustituye
`change` por `undo_of`; el before se obtiene del recibo durable del host.
`dry_run:true` devuelve plan, bajadas y subidas sin crear recibos ni recuperar.
El host vuelve a validar límites, tope y expectativas bajo `control.lock`.
Los recibos del rack vinculan ID/cuerpo antes del transporte. Un mismo ID con
otro cuerpo es conflicto; no se elimina su deduplicación al rotar logs.

El nuevo destino lógico es `host-control`, con `rack-host-control@1` por stdin
hacia la ruta fija `~/.local/lib/pao-pueue-mini/control.py rack --host mini`, usando
Python aislado y transporte acotado. No acepta actor, comandos o rutas del navegador.
Los contratos cancel/capabilities de lanzador de C3–C5 conservan su forma.
Se mantienen whois fresco del dueño, tailnet, Host permitido y Origin exacto;
ningún fallback abre SSH o ejecuta shell a partir de datos. La variante host del
despachador desk admite el mismo control con `--host desk`. La Mini no tiene
Día/Noche; reordenar y reinicios se anuncian `false`; un controlador antiguo deja cuotas deshabilitadas sin romper
la lectura ni «Cancelar…».

Instalar **primero** el controlador Mini siguiendo
`fleet/pueue-desk/README.md`, con `install-mini.py instalar --cuotas`. Después
instalar este rack con `instalar.sh`: ahora incluye `host_action.py` junto a los
archivos anteriores. Sin adopción/capacidad válida no se habilitan los botones.
`slots.disabled` en `~/.local/state/pao/pueue-mini` apaga sólo estos ajustes;
`actions.disabled` del rack mantiene su significado de interruptor general.
Ni uno ni otro abandona el deseo ya aceptado. Para revertir el panel se puede
restaurar su versión anterior conservando controlador, SQLite y guardia nuevos.
La pausa ambigua tras reinicio se resuelve por SSH con `control.py reanudar`,
sin botón nuevo y sin promesa de reapertura automática todavía.

Verificación dirigida: `tests/test_slots.py` ejecuta el canal con Pueue/reloj y
transporte sintéticos, autorización HTTP y el JavaScript de producción mediante
`tests/slots-ui-check.js`. Las mutaciones nuevas están en
`fleet/pueue-desk/tests/mutate_slots.py`; nunca usan colas reales.

### Recibos y presentación de lugares U3.1

El control muestra `N/M en uso` separado de la cuota entera `− M +`, y la
capacidad indica `· tope 7`. Los botones tienen 44 px; el contenedor enfocable
explica el límite en una ayuda flotante sin ensanchar ni alargar la fila.
Un parcial conserva los valores observados y deseados desde su primera respuesta.

Conflictos y límites del host responden HTTP 409; `applying` responde 202,
también al duplicar o consultar un recibo. La consulta del panel acepta un 409
terminal como resultado confirmado. Si se perdió sólo la respuesta de un rechazo,
GET puede cerrarlo únicamente con el mismo ID, digest del cuerpo original y
`effects=false` desde el recibo durable del host. Un downgrade, ausencia de
recibo, digest distinto o `unsupported` genérico conserva unknown. GET nunca
reenvía un ajuste. Cancelar conserva sus contratos C3–C5.

Un rechazo `disabled` recuperado por GET responde HTTP 403: con el mismo
`action_id`, estado `rejected` y `effects=false`, el panel libera el bloqueo y
muestra que los ajustes están apagados. Cuando vuelven las capacidades permite
un clic nuevo con ID nuevo. Un 403 de autorización sin recibo sigue cerrado.

`control.py rack` espera hasta 1 s por el candado de la Mini. Si vence antes de
entrar, `slots`/`undo` reciben HTTP 409 `rejected/lock_busy`, sin efectos; el
recibo terminal del rack permite el ajuste siguiente. El snapshot muestra
«El control está ocupado. Vuelve a intentarlo.», sin afirmar que haya una pausa.
Si se pierde la respuesta de transporte, sigue consultando el mismo ID; nunca
reenvía el ajuste.

Las pruebas de snapshot inyectan `read_control`; su guardia de subprocess veta
además el `control.py` instalado fuera de temporales propios. El controlador
sintético del canal sigue probándose por su ruta fija dentro de `/tmp`.
# ± del desk y expiración (U3.2)

El desk ofrece los mismos controles −/+ y «Deshacer» que la Mini. Cada grupo
admite 1..8 lugares y el tope es 15 de día / 16 de noche. Con el tope lleno,
«+» explica que hay que quitar un lugar a otro grupo. Los grupos pausados
consumen su cuota completa. El `default` del desk queda fuera del reparto.
Cuando tiene trabajo, su fila explica «Reservado · fuera del reparto». Si hay trabajo no terminal
en grupos ajenos, el panel informa y bloquea «+», conservando «−» para reducir.
El host veta sólo aumentos nuevos de ± y undo; la reconciliación del deseo
durable sigue aplicando la tabla vigente o un ajuste ya aceptado. El panel
nombra el trabajo ajeno también con deriva o recuperación pendiente y conserva
«−». El snapshot publica sólo un conteo saneado, sin identidades ni entornos.
La tabla `caja@1` tiene siete grupos. `caja` tiene 1 lugar de día y 2 de noche.
`otros` tiene 2 lugares en ambos horarios.
El rack acepta también las tablas `mitote-tren@1` (SEN-9774) y `mitote-tren@2` de
`control.py`. Las dos añaden `mitote-tren` con 1 lugar en ambos horarios. La
primera suma 15/20 y la segunda, la activa, 15/16. El tope publicado debe ser la
suma de la tabla del modo vigente. Cada
vista se valida contra la tabla de su `desired`: un vector que mezcla grupos de
las dos tablas se descarta. Por eso el rack se despliega antes que una migración
de tabla y no necesita otro despliegue para revertirla.

Los ajustes del desk vencen en el próximo evento 05:00/14:00 UTC, aunque se
pierda el timer. La nota y el toast indican «hasta las HH:mm», en México.
Un clic real ordinario recupera primero el evento perdido y devuelve conflicto
para actualizar; el undo vencido se rechaza antes de toda RPC. Consulta y ensayo
proyectan la expiración sin recuperar ni escribir.
Ese conflicto declara `effects=true` por la recuperación del horario. Si se
pierde la respuesta, GET sólo lo acepta como terminal con digest vinculado y
evento explícito igual al de la vista saneada; otros terminales con efectos
siguen siendo inciertos.
Deshacer restaura los valores y vencimientos exactos si no hubo otro cambio
ni evento. Una respuesta demorada de un ajuste vencido no vuelve a confirmarlo
ni ofrece undo. La Mini conserva su duración hasta otro cambio manual.

Se reutiliza POST `/api/accion`, GET del mismo ID, `rack-host-control@1` y el
canal SSH forzado de C4/C5: envoltura cerrada con `target:"host-control"`, sin
`launcher`. El despachador sólo ejecuta la ruta fija del controlador desk con
`rack --host desk`, sin shell ni rutas del solicitante. Conserva las operaciones
de cancelación. No hay llave ni listener nuevos. Dueño con whois fresco, Host
permitido y Origin exacto siguen siendo obligatorios para mutar.

El snapshot incorpora la misma vista saneada de control en ambos hosts. No
transmite entornos, rutas privadas ni metadatos de undo. Un host antiguo queda
sin ± con «Falta actualizar el control de este host»; leer y cancelar siguen
disponibles. `mode`, `reorder` y `restart_queue` continúan deshabilitados.
Un desk sin primera adopción degrada igual, sin crear estado; perder una
autoridad ya adoptada conserva el error de recuperación.

Primero instalar la autoridad/guardia desk con
[`install-desk.py`](../pueue-desk/install-desk.py), siguiendo el
[`README del controlador`](../pueue-desk/README.md), y luego ejecutar
`fleet/rack/instalar-desk.sh` para snapshot/despachador y `instalar.sh` para el
rack de la Mini. Son pasos de despliegue; no forman parte de las pruebas.
Verificar capacidades y ensayo antes de cualquier canario real.

Ante parcial/unknown, consultar siempre el mismo ID: GET no repite la mutación.
Un evento que sustituye una intención incompleta conserva `partial`/`unknown`
hasta verificar la tabla vigente, y entonces entrega `aborted/expired`, sin undo.
El candado ocupado devuelve `lock_busy` terminal
sin efectos si vence antes de entrar. Un `disabled` confirmado por GET también
es terminal, mientras un 403 de autorización sigue cerrado.

Para apagar nuevos ajustes, crear `slots.disabled` en el estado del desk;
consultas y recuperación continúan. Puede revertirse el panel manteniendo la
autoridad nueva y sus timers. Nunca retirar la base durable o restaurar la
aplicación ciega de tabla para deshacer un cambio.

### Control Día/Noche del desk (U3.3)

Día/Noche vive en la cabecera del desk. El botón vigente aparece seleccionado;
la Mini no muestra ese control. El panel usa `op:"mode"` en `rack-action@1`,
con las mismas expectativas de revisión, política, generación, modo y vector que
±. El canal forzado `host-control` existente lo traduce a `rack-host-control@1`;
no hay llave ni listener nuevos. Leer, Cancelar y ± conservan su contrato.

Elegir un modo aplica su tabla completa y retira ajustes previos. El host fija
la vigencia al siguiente evento estricto 05:00/14:00 UTC y calcula las notas en
`America/Mexico_City`. «Adelantado · vuelve a día a las 08:00» describe el próximo
cambio visible: un adelanto de noche a las 16:00 vence a las 23:00, cuando pasa a
«Automático · cambia a día a las 08:00». La nota adicional indica el vencimiento
real. Los ajustes de lugares conservan su nota adicional cuando existen.

Durante el envío se bloquean los controles del host y se conserva el último modo
confirmado. Se muestran «Aplicando horario de noche…», «Horario aplicado
parcialmente · revisando…» o «Cambio sin confirmar · consultando…», con los
vectores observado/deseado desde el primer parcial. Unknown conserva el ID y
consulta GET; no reenvía POST. Un éxito confirmado ofrece «Deshacer» durante
8 s. Undo restaura modo, adelanto, ajustes y vencimientos originales; después de
otro ajuste o evento se explica `undo_conflict`. Una respuesta tardía tampoco
ofrece undo si cruzó el evento del recibo, incluso al volver al modo automático
sin adelanto ni ajustes. El rack marca cada respuesta de acción con su hora
(`served_at`), sin guardarla en el registro, y el panel juzga el vencimiento con
esa hora, nunca con la de la última instantánea. La Mini conserva «Lugares ajustados · hasta otro cambio
manual», emitido por su host. Si hay trabajo fuera del reparto,
se bloquea el modo que aumente algún grupo y se conserva el diagnóstico de U3.2.
El estado aparece una sola vez junto al segmento y conserva los conflictos junto
a la vigencia de los lugares, también en la Mini. El destino de presentación de
undo se conserva al recargar; el host determina la restauración. Las tablas de
destino llegan del host y se validan en el canal, sin otra tabla en JavaScript.
Los hosts anteriores muestran ambos botones deshabilitados con la actualización
pendiente y el servidor rechaza mode antes del transporte; GET de recibos
aceptados sigue disponible. Sin tzdata se deshabilita sólo mode; ±, undo y
recuperación UTC continúan disponibles. Reordenar y reinicios siguen deshabilitados.

Instalar primero el controlador desk mediante el preflight y la migración aditiva
de `fleet/pueue-desk/install-desk.py`, descritos en su README: en un desk adoptado
añade `mode_override=null` bajo `control.lock`, conserva recibos/ajustes y rechaza
recibos abiertos. No readopta ni reinicia `pueued`. Después ejecutar
`instalar-desk.sh` para snapshot/despachador y `instalar.sh` en la Mini para el
panel. El canario real se reserva al orquestador tras el merge, con filas vacías
en todos los grupos que suben, tanto a la ida como al deshacer.
Para revertir la UI, restaurar el panel/despachador previos conservando el
controlador/SQLite nuevos; para revertir el controlador seguir su README una vez
vencidos y reconciliados los adelantos, sin restaurar bases anteriores.

Pruebas de contrato y UI: `tests/test_mode.py` y `tests/mode-ui-check.js`.
`tests/mode_browser_fixture.py OUTPUT.html` genera una página sin servidor ni
collector, sólo con datos sintéticos, para los 18 estados, incluidas combinaciones de conflicto con lugares, undo en
ambos sentidos y unknown recargado, con capturas a 1280/390 px.

U3.4: `startup_holds` y `startup_waiting` se presentan en la celda fusionada de
lugares libres. La espera indica «reanudación automática»; las pausas ambiguas
de ambos hosts se resuelven desde esa celda, sin duplicación en la cabecera.

### Orden de la fila de la Mini (U3.6)

La variante aditiva `reorder` y el undo de fila usan `/api/accion` y
`rack-host-control@1`, con los mismos controles de dueño por whois fresco,
Host permitido, Origin exacto, JSON cerrado y límite de 16 KiB. No hay llave,
listener ni acceso público nuevo. El desk sigue sin capacidad de reordenar.
Un controlador viejo que responde `invalid_request` se presenta como
`unsupported`; una respuesta incierta se consulta por el mismo id, sin repetir
el POST. El índice durable conserva también los rechazos y sus digest.
Antes del POST de reorder o undo de fila se consultan capacidades frescas del
controlador real. Esto detecta una reversión posterior al snapshot: la base
66e2c1e devuelve recovery_error para reorder y unknown para la nueva variante
undo, que todavía no admite. La falta comprobada de metadata de fila en un
controlador sano se traduce a unsupported **antes de enviar la mutación**.
Timeout, capacidad corrupta y unknown de un host actual siguen inciertos;
GET nunca reenvía una operación ni convierte una incertidumbre en rechazo.

Cancelación y reordenado se excluyen mientras haya una acción pendiente del
host; el candado de control nunca se retiene durante la limpieza de un lanzador.

La Mini publica por grupo identidad opaca, prioridades y etag de la fila.
Antes de habilitar requiere contrato de pausas coordinadas, host listo, cuotas
reconciliadas, generación vigente y ausencia de pausa/Locked/Stashed o tareas
individualmente Paused. **La entrega queda cerrada en la instalación actual**:
`~/.local/bin/pueue.py:1925` fuerza `start ID` al cancelar. Debe corregirse y
auditarse ese cliente antes de habilitar en producción. No se cambia aquí el
cliente instalado. `MiniControl.coordinated_reorder=False` es la única
compuerta durable; su motivo llega en capabilities y por grupo. La comprobación
privada usa exclusivamente un daemon propio.

Cuando está acreditado, arrastrar una fila la levanta y sigue al puntero;
los vecinos se desplazan y la posición muestra `5→2`. Alt+↑/↓ usa la misma
operación y conserva el foco; Escape y pointercancel restauran sin POST.
`prefers-reduced-motion` quita desplazamientos de vecinos. Durante la petición
se bloquea el grupo y aparece «Reordenando…». Tras confirmación visible se
resalta 2,5 s con marcador `5→2` y franja lateral, y se ofrece «Deshacer»
durante 8 s con ticket/lugar/grupo. El toast usa `textContent`. En táctil sólo
la manija captura el arrastre; el cuerpo de fila conserva scroll vertical.
Los cambios se anuncian por aria-live. No se añade menú Subir/Bajar en esta
unidad; queda como mejora de accesibilidad separada del prototipo aprobado.

«No se pudo confirmar el orden · consultando» conserva la reserva y el mismo
id, sin toast de éxito. «La fila cambió; no se puede deshacer» indica que el
host rechazó el undo exacto sin efectos: puede haber empezado una tarea o
haber entrado otra. Las pausas muestran el motivo concreto. Una recuperación
pendiente muestra «En pausa recuperando…» y su propietario. La presión nueva
conserva el orden aplicado y entrega la pausa a la guardia.
La banda de histéresis conserva el estado abierto anterior al reorder; sólo
una decisión fresca `pausar` entrega la pausa a la guardia. Una instantánea
de recuperación que aún nombra la acción ya confirmada no reemplaza su
recibo terminal, aunque tenga igual revisión. Una pausa nueva observada con
esa misma revisión sí se muestra.

Si falla el sondeo de capacidades antes de enviar reorder o undo, el rack
guarda un rechazo terminal `preflight_unavailable`, `effects=false`, con el
motivo «la acción no se envió». GET conserva ese rechazo y otra acción puede
continuar. El sondeo tiene plazo de 0,5 s, menor que la espera del candado del
host; `unknown` se conserva si la mutación pudo llegar al controlador.

El límite es 64 pendientes; una fila mayor explica «Fila demasiado larga para
reordenar de una vez». Además, el host rechaza antes de pausar un plan que
excede el presupuesto de 6 s; las RPC tienen límite de 1 s.
La envolvente `pause_start_envelope_seconds` del arnés va desde antes de la
RPC pause hasta después de start; handle completo incluye más trabajo. Se
miden aparte aceptación→pause, verificación, admisión y recibo. Las antiguas
cifras 3,082/5,382 s de A eran prepared→start, no pausa exacta. Una avería
conserva cierre observado y propietario; ningún arnés llama éxito a superar
el presupuesto normal. La estimación se calibra con el pipeline completo y
la fixture de 9,43 MB; no es una garantía ante carga futura.
La guardia existente corre cada 60 s: no se promete recuperación en 10 s ni una cota
finita ante avería. El [README del controlador](../pueue-desk/README.md) describe
identidad, diario, helper TOML, medición, instalación `--seco` y reversión sin
reiniciar Pueue. La publicación del rack conserva su procedimiento actual;
no se ha ejecutado en esta entrega.

Las respuestas del canal de control de host admiten hasta 64 KiB para incluir
before, destino y observado de 64 identidades. Las peticiones y las respuestas
de cancelación conservan su tope de 16 KiB. Si llegaron más de 64 altas durante
la acción, el recibo marca el observado incompleto y la UI espera al snapshot;
no elimina filas a partir de un vector truncado. El host valida cualquier
intento de deshacer contra la fila completa y devuelve conflicto si cambió.

El rack exige las claves exactas en las entradas de `reorder_groups`, su
`expected` y las filas de `queue`, así como en los vectores de lugares,
`tables` y `mode_pending`. El canal de acciones devuelve al controlador
la vista de lugares o de la cola como `expected`. Proyectar esos campos
alteraría la identidad que el controlador coteja antes de actuar.

La admisión temporal U3.6 usa `0,95 + 0,08 × MB + escrituras × (0,90 + 0,08 × MB)`
segundos: MB decimales del snapshot completo, incluido el historial de otros
grupos. Con unos 6 KB caben cinco escrituras (5,453 s); seis (6,353 s) se
rechazan. Con 9,43 MB caben dos (5,013 s); tres (6,668 s) y cinco (9,976 s)
se rechazan antes de pause. Panel, reorder y undo comparten estimación; el
panel prevé tantas escrituras como filas. Se usa el máximo completo por
edición bajo carga (0,858 s en el segundo pre-vuelo, redondeado a 0,90),
y margen por tamaño tras el timeout del editor grande del primer pre-vuelo.
Fase efectiva de 6 s y RPC de 1 s/restante. La compuerta de clientes sigue apagada.

Aceptación privada del segundo pre-vuelo: PASS de normal/undo (envolventes
2,475/1,067 s), large rechazado antes de pause en 0,114 s, aliases, huérfano,
reinicio y 64. El primero falló por plazo del editor grande y se conserva como
FAIL. Después del segundo se elevó la base a 0,90 por el máximo observado de
0,858 s; un replay numérico con los bytes registrados conserva las decisiones
ensayadas. No se hizo una tercera corrida ni se acredita cada tamaño admisible.
La compuerta continúa apagada; suites completas y revisión independiente
quedan al orquestador antes de habilitar producción.
