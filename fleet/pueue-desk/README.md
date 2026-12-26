# Pueue en el desk

El [contrato local de clientes CC0](CLIENT-CONTROL.md) define el esquema y
corpus común para coordinar mutaciones. No instala el coordinador ni cambia
la ejecución: la compuerta de clientes coordinados sigue apagada hasta CC8.

`tests/private_client.py --run-private` (CC3-X) prueba CC1, CC2, el emisor,
el adaptador de `remote-run` y el subárbol `scripts/mini` de Hasito contra
un daemon Pueue 4.0.4 privado. Corre sólo en la Mini y sólo dentro de
remote-run. Prepara una carpeta compuesta con `git archive` de commits exactos
y un `arboles.json` con commit, árbol del commit, ruta y árbol del subárbol de
cada uno:

```text
git archive <commit-pao>:fleet/pueue-desk > compuesta/pao.tar
git -C <hasito> archive <commit-hasito>:scripts/mini > compuesta/hasito.tar
remote-run start --carril normal --dir compuesta --no-git --script guion.sh
```

El guion extrae `pao.tar` en `pao/` y `hasito.tar` en `hasito/`, y ejecuta
`/usr/bin/python3 -I -B pao/tests/private_client.py --run-private --hasito
hasito --arboles arboles.json`. Sale con 0 y `RESULT passed` sólo si corre
completa, con los tamaños por defecto, todos los casos pasan y todos los
mutantes mueren por aserción. Sale con 3 (`BLOCKED`) si E10, que corre
primero, contradice R3, y con 143 ante SIGTERM tras limpiar. `--only CASO` y
`--no-mutants` acotan una corrida de diagnóstico: si todo lo que corre pasa,
termina con `RESULT diagnostic` y código 4, nunca con 0. `--samples` < 50,
`--reps` < 20 y `--hold-kill-sample` exigen además `--diagnostic` y salen
igual con 4. `--hold-kill-sample` deja a E10 detenido antes de señalar su
primera muestra `Running`, para que un corte externo caiga con esa muestra
viva. Que cada subárbol sea el de su commit se coteja fuera de la corrida
contra `arboles.json`. Véase «Entrega CC3-X» en `CLIENT-CONTROL.md`.

Servicio systemd **de usuario** para Pueue 4.0.4 en WSL, listo para instalar
tras U10 (NVMe). No instala binarios. El [retiro de deskpolicy](../deskpolicy/)
se despliega por separado durante el corte coordinado de los clientes a Pueue.

El desk ya tiene la autoridad durable de U3.3. Para actualizar desde la MacBook:
`fleet/pueue-desk/deploy-desk.sh --seco` valida sin escribir y
`fleet/pueue-desk/deploy-desk.sh` publica por el SSH existente. También se puede
usar `install-desk.py` desde el checkout en WSL, como se describe abajo.
Ambos actualizan la unidad y hacen `daemon-reload` **sin reiniciar pueued**.
No relevan ni adoptan incidentalmente un daemon manual. No instalan binarios,
llaves ni listeners. Un fallo de cuotas no reinicia el daemon.

Cuando arranca la distro, systemd de usuario inicia el servicio habilitado con
linger. Esto no acredita que Windows inicie WSL sin intervención tras Update.
La entrega no promete reinicio desatendido de Windows.

`control.py` guarda las tablas de cuotas en `DESK_TABLES` y `DESK_TABLE` nombra
la activa. Hoy es `mitote-tren@2` (día/noche): caja 1/2, hasito 3/2, jale 2/2,
jale-verify 1/1, otros 2/2, pesadas 2/3, rapidas 3/3 y mitote-tren 1/1.
`mitote-tren@1` (SEN-9774) sigue conocida para revertir y sólo difiere en `jale`,
2/6. Con ese tope entraron cinco corridas de noche y agotaron la memoria del desk.
Para pasar de una a otra, en los dos sentidos, despliega primero un rack que
conozca ambas y migra después el controlador.
`caja@1` sigue conocida para revertir: caja 1/2, hasito 3/3, jale 3/6,
jale-verify 1/1, otros 2/2, pesadas 2/3 y rapidas 3/3.
Se cambia como indica «Cambiar GROUP_LIMITS después de adoptar».
Noche: [05:00Z, 14:00Z). La suma es 15/16; Pueue no impone un máximo global.
`rapidas` es el carril rápido que comparten Hasito, Jale y Bodega para la
prueba dirigida; cada lanzador corta sus tareas a los 600 s. `pesadas` recibe
las suites de horas (`contract` y `e2e` completas de Jale) para que no ocupen
todo `jale`, y `jale-verify` las sesiones de verify, que ya eran de una en una.
El lanzador de Jale las enruta desde SEN-HASO/Jale#705. Los timers
y el arranque aplican el modo UTC vigente, sin interrumpir tareas vivas.
Usar sólo esos grupos; `default` y otros grupos quedan fuera de estas cuotas.
`remote-run` encola en `otros` las corridas normales de repositorios sin grupo
propio. El lanzador de Hasito fija `REMOTE_RUN_PROYECTO=hasito`. Caja usa
`REMOTE_RUN_PROYECTO=caja` para sus suites.
El instalador conserva `suites`, `pg5434` y otros grupos existentes. Sus pausas
se registran por separado del perfil. Un retiro explícito y vacío puede hacerse
con `control.py retirar suites --host desk` (o `pg5434`, o un grupo de
`DESK_TABLES` que no esté en la tabla activa), bajo el mismo candado,
con intención recuperable. Un grupo de la tabla activa no se retira. Si hay cualquier tarea, incluso terminal, se rechaza.
Nunca se retiran grupos como efecto incidental del despliegue.

### Reparto

El reparto inicial salió de la medición del 2026-11-13 sobre el historial de Pueue
(891 tareas del desk en 31 h, 645 de la Mini en 44 h):

- `hasito` tuvo cero tareas corriendo 57 % del tiempo y dos o más sólo 0,8 %.
- Las corridas de Jale de menos de 10 min sumaron 11,8 h corriendo y 153,4 h
  en fila, con espera mediana de 13,8 min.
- `contract` completa de Jale ocupó 52 % de las horas-lugar de `jale`, con
  hasta seis a la vez.
- Las sesiones de verify retuvieron 8 % de las horas-lugar de `jale`, y 29
  salieron con 75 por su candado tras esperar turno.

El 2026-12-02 Felix ordenó dejar `hasito` y `jale` en 3 lugares cada uno de
día para que las partes del tren de Hasito puedan correr en paralelo cuando
caigan al desk. De noche quedaron `hasito` en 3 y `jale` en 6; hoy manda la tabla activa. En la Mini,
`suites` queda en 3 y `rapidas` en 3; ahí la tabla desk no aplica. Después
de adoptar U3.1, los ajustes pasan exclusivamente por el panel/controlador
durable descrito abajo; una llamada directa a `parallel` se considera deriva.

Ver fila: `ssh desk '~/.local/bin/pueue status -g hasito'`.
Pausar a mano, dejando terminar tareas:
`ssh desk '/usr/bin/python3 -I ~/.local/lib/pao-pueue-desk/control.py pausar hasito'`.
Reanudar en un desk adoptado:
`ssh desk '/usr/bin/python3 -I ~/.local/lib/pao-pueue-desk/control.py reanudar hasito'`.
Ese comando retira la razón manual/ambigua y comprueba cuotas, horario, generación, presión y Docker antes de abrir.
Con presión no abre y conserva la pausa manual. Para devolver el grupo a la guardia sin esperar a que baje:
`ssh desk '/usr/bin/python3 -I ~/.local/lib/pao-pueue-desk/control.py soltar hasito'`.
Cambia la pausa manual por una de presión, no abre el grupo ni arranca tareas, y la guardia decide desde su
vuelta siguiente. Se niega si el grupo no tiene pausa manual o tiene además otra retención.
Tras reiniciar el equipo funciona igual, grupo por grupo, cuando la guardia ya hizo su primera pasada y Docker
responde; si no, se niega y dice por qué. Tampoco suelta un grupo retenido por una pausa de origen desconocido o
una tarea ambigua: ésos se revisan y se abren con `reanudar`.
El guardia respeta grupos previamente pausados. **Si el guardia ya había
pausado el grupo, usar siempre el comando `pausar` anterior**: Pueue no distingue
una segunda pausa manual de la suya. Ese comando retira la propiedad del guardia
bajo el mismo candado; una pausa directa de Pueue no puede expresar ese relevo.

Cada 60 s el guardia lee PSI avg60 y MemAvailable. Pausa con E/S >40,
CPU >30 o RAM <4 GiB; reanuda sólo sus grupos con E/S <20, CPU <15 y RAM ≥6 GiB.
Los bordes intermedios mantienen el estado. Cierra todos los grupos a la vez, pero
los reabre por turnos (véase «Reapertura por turnos»). `rapidas` sólo mira la memoria:
se pausa con RAM <4 GiB y se reanuda con RAM ≥6 GiB. Registro JSONL UTC, con
lecturas, decisiones (`accion` para los demás grupos y `accion_rapidas`) y acciones: `ssh desk 'tail -f ~/.local/state/pao/pueue-desk/guardia.log'`.
Rota a `.1` al llegar a 1 MiB. Estado y candado comparten ese directorio.
Ante errores de lectura o de Pueue falla sin reanudar; consultar también
`journalctl --user -u pueue-desk-guard.service`.

Retirar: `fleet/pueue-desk/withdraw-desk.sh` (admite `--seco`). Detiene y
deshabilita timers y daemon; conserva unidades, cola, autoridad, biblioteca
y linger, y deja `maintenance` para impedir reactivaciones. No drenar tareas automáticamente: retirar cuando hayan terminado.

Pruebas: `/usr/bin/python3 -B -I -m unittest discover -s fleet/pueue-desk/tests -v`.
`-B` evita reutilizar bytecode generado al alternar perfiles del mismo tamaño
en los módulos temporales del arnés de migración.
ShellCheck: `shellcheck --severity=warning fleet/pueue-desk/*-desk.sh`.

## Poda del historial (SEN-6495)

Después de una guardia exitosa, en desk y Mini, `control.py` suelta
`control.lock` y ejecuta una pasada independiente de poda. Sólo selecciona
`Done` con `end` válido y anterior a 24 h, a 3 h en el grupo `rapidas`, o a 6 h
en los demás grupos cuando el lanzador ya guardó su resultado en disco;
`Killed` se conserva 7 días en cualquier grupo,
incluidos los avisos de interrupción por reinicio del panel. Retiene cualquier
dependencia de una tarea que aún no terminó. Si no puede leer las dependencias
de una tarea no terminada, conserva todos los candidatos de esa lectura.
Las variantes vivas y las formas inesperadas nunca se podan.

Tampoco poda la tarea del último intento de admisión incremental mientras su
resultado sea `reserved` o `unknown`: esa tarea es la evidencia con la que la
guardia y `resolver-admision` acreditan que el intento se ejecutó. Si no puede
leer el permiso en `control.sqlite3`, la pasada no poda nada y registra
`error: true`.

`rapidas` tiene plazo propio porque aporta la mayor parte del historial y cada
consulta a Pueue lo devuelve completo. Los demás grupos conservan 6 h si la
carpeta de la corrida tiene su resultado (`exit` en `remote-run`, `result.json`
en Jale) y 24 h si no lo tiene. La carpeta sale del comando de la tarea, que debe
ser el del lanzador: una tarea ajena encolada desde ahí conserva 24 h.
`remote-run` lee ese resultado sin Pueue. Jale no: si alguien reanuda una
corrida cuya tarea ya se podó, su lanzador sale con 75 y «la tarea desapareció
de Pueue», y no la vuelve a encolar. También conserva 24 h una `rapidas` de `remote-run` sin su archivo `exit`: el vigilante sólo
encuentra esa corrida huérfana por su tarea en Pueue.

El `remote-run` propio de Bodega da la corrida por desaparecida si falta su
tarea, aunque exista `exit`. Por eso las tareas con su etiqueta exacta,
`apotheca-remote-run`, conservan 24 h en cualquier grupo, también en `rapidas`.

La política está en `PRUNE_*` dentro del controlador único. `poda.json` limita
la lectura adicional a una por hora; si se seleccionaron 500 tareas, el próximo
tick vuelve a podar sin esperar esa hora. Quita como máximo 500 por pasada,
las más antiguas primero, en lotes de 100. `poda.lock` es independiente y no
bloqueante: un segundo proceso omite la pasada. No hay unidades ni timers nuevos.
Una excepción de guardia impide la poda; los fallos de poda no cambian su salida.
Cada lote fallido se registra y los siguientes se intentan normalmente.

Para apagarla, crear un archivo vacío `poda.off` en el directorio de estado
que corresponde al host (el mismo que contiene `guardia.log`). Para reactivarla,
retirar ese archivo; no hace falta reinstalar. La cadencia conservada sigue
vigente. Un retroceso del reloj retiene hasta alcanzar la fecha de la última
pasada. Una marca ilegible retiene la poda y registra `error: true`.

La bitácora existente agrega una línea JSONL `evento: "poda_historial"` por
pasada intentada, sin ids, comandos ni errores arbitrarios. `podadas` cuenta
sólo los ids reconocidos en `Tasks removed from list:` de Pueue 4.0.4;
`sin_confirmar` cuenta los ids sin esa confirmación, y `lotes_fallidos` cuenta
los lotes parciales, fallidos o con respuesta inesperada. Un lote puede quitar
algunas tareas y aun así devolver código 0: el código de salida solo no basta. Los descartes son excluyentes: `vivas`, `omitidas` (forma
inesperada), `admision` (evidencia de un permiso incierto), `dependencias`,
`retenidas`, `retenidas_killed` y `tope` (elegibles
que exceden 500). `error` señala fallos de lectura o persistencia. Se aplica
la misma rotación del log a 1 MiB. Si falla el propio log, la guardia conserva
su resultado y no se promete una línea persistida.

`pueue remove` elimina también el archivo de `task_logs/` de la tarea podada:
ya no aparecen ni su estado ni su salida en `pueue log <id>`. No se guarda
un archivo histórico. Una espera de un id ausente imprime
`No tasks found for selection TaskIds([...])` y sale con código 0 en 4.0.4.
El daemon rechaza quitar una tarea que aún es dependencia de una tarea en fila;
la selección la conserva desde su lectura, antes de enviar cualquier `remove`.

Pruebas dirigidas y mutaciones (mediante `remote-run`):
`/usr/bin/python3 -I -m unittest discover -s fleet/pueue-desk/tests -p test_prune.py -v`
y `/usr/bin/python3 -I fleet/pueue-desk/tests/mutate_prune.py`.
`tests/private_prune.py --run-private` mide M1–M5 con daemon, socket y
configuración temporales propios, tareas reales y hora de poda adelantada
sólo en el argumento de la función. No toca el reloj ni la instancia real.

## Guardia de la Mac Mini

La Mini comparte la lógica de `control.py` (perfil `--host mini`), pero lee la
carga de 1 minuto con `os.getloadavg()`, los núcleos con `os.cpu_count()` y la
presión de memoria con `/usr/sbin/sysctl -n kern.memorystatus_vm_pressure_level`.
Los umbrales viven en `MINI_THRESHOLDS`; los de `rapidas`, en
`RAPIDAS_THRESHOLDS["mini"]`. `PRESSURE_THRESHOLDS` es sólo del desk, porque
`fleet/rack/snapshot.py` lo lee del controlador instalado allí.

| Acción | Carga1 / núcleos | Presión de memoria |
| --- | --- | --- |
| Pausar admisión | > 2,0 **o** | ≥ 2 (aviso 2 o crítico 4) |
| Reanudar grupos propios | < 1,2 **y** | = 1 (normal) |
| Pausar `rapidas` | > 3,0 **o** | ≥ 2 |
| Reanudar `rapidas` | < 2,5 **y** | = 1 (normal) |

Así, con 10 núcleos se pausa por carga >20 y sólo se reanuda por carga <12
con memoria normal. `rapidas` es lo último en pausarse y lo primero en
reabrir: se pausa con carga >30 y reabre con carga <25 y memoria normal. Una
suite sostiene la carga entre 24 y 31 toda su corrida; con el umbral de los
demás grupos, `rapidas` quedaba cerrado hasta 50 min (SEN-9320). Si un grupo
no existe en Pueue, la guardia lo omite y deja de
tenerlo como propio. Los bordes mantienen el estado. Una lectura ausente,
no finita, negativa o un nivel de memoria desconocido causa error, se registra
y no decide ni modifica grupos.

Instalador histórico de **sólo guardia**, antes de adoptar U3.5 (no instala Pueue).
El relevo del daemon se describe en «Reinicios de la Mini (U3.5)»; los comandos
con `--relevo` administran ese relevo. Sin ese flag se conserva la actualización
de guardia de U3.1, sin drenar ni reiniciar el daemon; una guardia adoptada ya
cargada permanece cargada durante la publicación atómica de su código.

```sh
/usr/bin/python3 -I fleet/pueue-desk/install-mini.py instalar --solo-guardia --seco
/usr/bin/python3 -I fleet/pueue-desk/install-mini.py instalar --solo-guardia
/usr/bin/python3 -I fleet/pueue-desk/install-mini.py desinstalar --solo-guardia --seco
/usr/bin/python3 -I fleet/pueue-desk/install-mini.py desinstalar --solo-guardia
```

`--seco` imprime el plan sin ejecutar comandos ni escribir; las comprobaciones
se ejecutan al instalar. Antes de cualquier cambio exige el LaunchAgent
`sh.brew.pueue` cargado y una respuesta válida de `/opt/homebrew/bin/pueue status
--json` con `suites` y `default`. No arranca, detiene ni reinicia ese daemon,
ni modifica `parallel`. La instalación es idempotente, reemplaza cada archivo de
forma atómica y copia el controlador a
`~/.local/lib/pao-pueue-mini/control.py`, renderiza rutas absolutas en
`~/Library/LaunchAgents/local.pao.pueue-mini.guard.plist` y usa
`launchctl bootstrap gui/$(id -u)`; para retirar usa `bootout` del servicio de
la guardia. El LaunchAgent ejecuta `/usr/bin/python3 -I` cada 60 s
(`StartInterval`, sin `KeepAlive`).

Afecta sólo a `suites`, `rapidas` y `default`. No reclama grupos ya pausados, y suelta la
propiedad si observa que alguien los arrancó. Para tomar manualmente una pausa
que hizo la guardia, usar el mismo candado y retirar su propiedad. El grupo
sigue en pausa, ahora como pausa manual:

```sh
/usr/bin/python3 -I ~/.local/lib/pao-pueue-mini/control.py pausar suites --host mini
```

Para reanudarlo después: `/usr/bin/python3 -I ~/.local/lib/pao-pueue-mini/control.py reanudar suites --host mini`.
Una segunda pausa directa de Pueue no expresa ese relevo. El estado
`guardia-state.json`, `control.lock` y el log JSONL UTC viven en
`~/.local/state/pao/pueue-mini`. Verlo con
`tail -f ~/.local/state/pao/pueue-mini/guardia.log`; rota a `guardia.log.1` a
1 MiB. Los errores de ejecución de launchd aparecen en `launchd.err.log` del
mismo directorio. Desinstalar reanuda los grupos que pausó la guardia y vacía su propiedad; las
pausas manuales no son suyas y siguen en pausa. Conserva el log.
Si instalar o desinstalar fallan con la guardia descargada, el guion reanuda
sus grupos y, si no puede, vuelve a cargarla con la propiedad intacta; en ambos
casos sale con error. Si tampoco puede recargarla, el error nombra los grupos que
siguen en pausa. En una instalación adoptada, reanudarlos siempre por `control.py reanudar GRUPO --host mini`, que conserva razones y admisión fresca.

**Límite:** sólo frena la admisión: las tareas que ya corren siguen. Las
corridas de `remote-run` encolan en `suites`, o en `rapidas` con `--carril rapido`; las corridas de Jale en la Mini
no pasan por Pueue y esta guardia no las frena.

Pruebas en la Mini, siempre mediante su Pueue:

```sh
REMOTE_RUN_HOST=mini ~/.local/bin/remote-run start --name dirigida-u18 -- '/usr/bin/python3 -I -m unittest discover -s fleet/pueue-desk/tests -v'
REMOTE_RUN_HOST=mini ~/.local/bin/remote-run wait ID
```

Mutaciones dirigidas (también dentro de `remote-run`):
`/usr/bin/python3 -I fleet/pueue-desk/tests/mutate_mini.py`.

## Lugares durables de la Mini (U3.1)

El perfil administrado es `suites=3`, `default=1`, `rapidas=3`, tope **7**.
Cada componente está entre 1 y 8; un grupo pausado sigue consumiendo su cuota.
El controlador valida el vector entero visto, revisión, hash de perfil y generación
del daemon. Un clic sólo admite delta −1/+1. Desde un exceso heredado permite
bajar de forma monotónica; nunca aumentar sobre el tope. Reducir no mata tareas
activas: sólo limita las admisiones siguientes.

Tras la adopción, `~/.local/state/pao/pueue-mini/control.sqlite3` es la autoridad.
Una transacción `synchronous=FULL`/`fullfsync=ON` guarda deseo, revisión y recibo
antes de toda RPC. El ajuste dura **hasta otro cambio manual**, sin vencimiento.
Los overrides incluyen actor fijo `Felix`, fecha e ID, y deshacer restaura los
overrides anteriores, no sólo el número. El índice de ID/digest/resultado no se poda.
Una revisión/vector distinto impide deshacer. El ensayo devuelve before/target,
subidas, bajadas y argv previsto sin escribir, recuperar ni cambiar cuotas.

La guardia existente de 60 s también reconcilia el deseo: reducciones primero,
verificación de cada RPC y después aumentos. No hay otro timer o recuperador.
Un fallo ofrece `partial` con observado/deseado, o `unknown` cuando no se puede
leer el resultado; consultar el mismo recibo, sin enviar otra acción. El siguiente
tick converge al deseo aceptado incluso con acciones nuevas apagadas. Se mantienen
la histéresis y la escalera de `rapidas` (#118).

El canal del panel espera hasta 1 s por `control.lock`: un tick breve de la
guardia o del snapshot puede terminar antes de atender el ajuste. Si vence sin
entrar, `slots` y `undo` devuelven `rejected/lock_busy`, `effects=false`, sin
escribir deseo ni recibos en el host. El rack guarda ese rechazo terminal y
permite una acción nueva. Las capacidades muestran «El control está ocupado.
Vuelve a intentarlo.», sin atribuir una pausa. Consultar un recibo con el candado
ocupado conserva `unknown`; nunca reenvía la mutación.

Las RPC ordinarias de `control.py rack` en la Mini tienen límite de 3 s;
reorder aplica ≤1 s/restante por RPC y fases de 6 s (véase U3.6). Las guardias
del desk y de la Mini, y `aplicar`, esperan a Pueue como antes: un `status` o una
pausa lentos no cancelan el cierre protector por ese límite del panel.

La propiedad de pausas vive separada del perfil: `pressure`, `manual` y
`ambiguous`. La intención de pausar se guarda antes de la RPC. La adopción importa
`guardia-state.json`, conserva como manual cualquier pausa sin dueño verificable,
y retiene referencias legacy/ajenas con motivo, sin asignarles cuotas ni abrirlas.
Si observa un grupo Running, suelta inmediatamente su razón `pressure`, incluso
en la banda de histéresis. Una pausa posterior de otro actor no le pertenece;
las pausas que siguen siendo propias por presión conservan su admisión habitual.
El JSON anterior se renombra a `guardia-state.imported.json`; deja de ser escribible
como autoridad. Una lectura corrupta o una base desaparecida nunca aplica la tabla
por defecto ni permite abrir grupos. `control.adopted` impide reinicializarla.

La protección por presión sigue cerrando los grupos Running existentes aunque
la autoridad de cuotas sea ilegible, falte un grupo, haya una cuota inválida o
falle una RPC. Conserva el diagnóstico y el deseo; no crea grupos ni aplica el
perfil por defecto. No abre mientras falle la reconciliación, y un fallo al
pausar un grupo no impide proteger los demás. Se conserva la escalera #118.
Si no puede guardar propiedad en SQLite, una marca durable
`pause-GRUPO.manual` conserva el origen del cierre en ambos hosts. En un cierre
protector contiene exactamente `pressure\n` sólo si la guardia leyó el estado en
esa pasada y no había razones `manual` ni `ambiguous`; sin esa prueba escribe
`manual\n`. Un fallo al soltar propiedad tras un arranque externo siempre escribe
`manual\n`; también se sube una marca pressure si no pudo retirarse antes de
soltar esa propiedad. La guardia nunca rebaja a presión una marca previa distinta de
los bytes exactos `pressure\n`; contenido vacío, desconocido, ilegible o un enlace roto retiene
como manual. La marca no asigna cuotas ni evita los gates de admisión.

El preparador del reinicio incorpora la marca antes de inferir pausas sin dueño.
En la primera pasada sana, la guardia guarda `pressure` en SQLite y **después**
borra su marca; la presión y los gates normales deciden cuándo reabrir.
`pausar GRUPO` sube una marca existente a `manual\n` con fsync antes de guardar
la pausa manual o enviar su RPC; sin marca no crea una. Las marcas manuales
siguen reteniendo después de reparar SQLite. Sólo las retiran `control.py reanudar GRUPO`
(con `--host mini` en la Mini), con reconciliación y sensores frescos, y en el desk
`control.py soltar GRUPO`, que las cambia por una pausa por presión sin abrir.
No borrar marcas a mano para recuperar admisión.

En la Mini, la generación se identifica con el `pid_path` configurado, su fecha y la identidad
`ps` del PID concreto (el desk usa otra; ver «Identidad del daemon del desk»). No se buscan ni terminan procesos por nombre. Tras reiniciar
`pueued`, se reponen cuotas, pero las pausas observadas quedan ambiguas y retenidas.
**No se promete reapertura automática ni recuperación de tareas tras reboot**:
`restart_queue=false`. Para resolver una pausa de un grupo administrado, Felix
comprueba la causa por SSH y usa, por ejemplo:

```sh
/usr/bin/python3 -I ~/.local/lib/pao-pueue-mini/control.py reanudar suites --host mini
```

El comando reconcilia primero, exige presión fresca baja y vuelve a verificar
vector/generación antes de admitir. No hay botón de reanudación en el panel.
`pausar suites --host mini` toma propiedad manual antes de la pausa.

### Instalar en la Mini (pasos; no forman parte de las pruebas)

1. Desde el checkout verificado **en la Mini**, para la primera adopción comprobar
   el perfil vivo 3/1/3,
   Pueue estándar 4.0.4 y el `pid_path` de su configuración. El valor predeterminado
   es `~/Library/Application Support/pueue/pueue.pid`; si la instalación lo
   personaliza, añadir `--pid-file /ruta/configurada/pueue.pid` en ambos comandos.
   No modificar la configuración de Pueue para ajustarla a esta suposición.
2. Preparar copia de seguridad del controlador/plist anteriores y del estado de
   guardia, con la guardia detenida o bajo `control.lock`. No copiar una SQLite
   abierta con `cp`: usar la API SQLite `backup` bajo ese candado.
3. Revisar el plan y luego ejecutar:

   ```sh
   /usr/bin/python3 -I fleet/pueue-desk/install-mini.py instalar --solo-guardia --cuotas --seco
   /usr/bin/python3 -I fleet/pueue-desk/install-mini.py instalar --solo-guardia --cuotas
   ```

   El modo `--seco` sólo imprime el plan; no ejecuta el preflight. Al instalar,
   el preflight de configuración/perfil ocurre antes de bootout o escrituras.
   Después se bloquean sólo las cuotas con `slots.disabled`, se descarga la guardia,
   se espera su candado, se adopta/importa y se reemplaza atómicamente el controlador.
   Sólo tras `bootstrap` se retira el switch creado por esa instalación; uno anterior
   se conserva. Las reinstalaciones detectan la autoridad ya adoptada aunque se
   omita `--cuotas`, y conservan sus ajustes/recibos. No instala ni reinicia
   `pueued`, ni cambia sus LaunchAgents.
4. Instalar después el rack actualizado (`fleet/rack/instalar.sh`). Verificar
   capacidades y ensayo por el canal existente. Leer también la guía del rack.
   Si un intento falló, **conservar** SQLite, marcador y switch; reinstalar la misma
   versión. Si el switch era del intento fallido, quitarlo a mano sólo después de
   verificar guardia cargada, deseo legible y vector reconciliado. Nunca re-adoptar
   una base ausente o corrupta: restaurar una copia verificada bajo el candado.

### Revertir sin perder la intención de Felix

Deshacer con el recibo original mientras la revisión/vector sigan iguales devuelve
exactamente los valores y overrides anteriores; no reduce la revisión ni borra la
auditoría. Para apagar esta entrega, crear `slots.disabled` en el directorio Mini:
se apagan capacidades/cuotas nuevas, y siguen lectura, cancelación y reconciliación.
Se puede restaurar la versión anterior del rack manteniendo **este controlador y
su guardia**. No devolver la guardia antigua ni borrar SQLite mientras haya deseo
durable: `desinstalar --solo-guardia` lo rechaza antes de bootout. Una retirada completa requiere
migrar explícitamente propiedad y deseo; no la simula abriendo grupos directamente.

Canario de instalación, sólo supervisado por Felix: sin alerta, grupo vacío con
cuota ≥2, guardar before completo y ensayar. Con tope lleno, bajar `suites 3→2`
y **deshacer inmediatamente ese recibo** (`2→3`); comprobar valores y overrides
originales. Así se ejercitan bajada, subida y undo sin dejar un override nuevo
para el mismo número. Cada envío usa revisión/vector recién confirmados. Si se
intercala otro ajuste, el undo estricto se rechaza: no encadenar undos antiguos
ni forzar una restauración. Ante unknown, consultar el mismo ID, nunca lanzar la
inversa a ciegas. Las pruebas del repositorio usan exclusivamente dobles y un
daemon privado, sin este canario productivo.

El guion `tests/private_slots.py --run-private` admite Mini y desk únicamente
dentro de `remote-run`, con Pueue estándar y directorio/configuración propios.
En Linux usa `~/.local/bin/{pueue,pueued}`; admite rutas explícitas con
`--pueue` y `--pueued`. Comprueba tanto pérdida de `parallel` sin guardado como
persistencia tras una operación guardadora y reconciliación en ambos casos.

### Lugares del desk desde el rack (U3.2)

El desk usa el mismo `rack-host-control@1`, recibos SQLite, undo y `control.lock`
que la Mini. Su tabla vigente tiene **siete** grupos con las cuotas indicadas
al inicio de este README.
Suman **15/16**. `pg5434` fue retirado; `default` queda fuera del reparto y sin ±.
No se absorben grupos ajenos en el perfil; su propiedad de pausa se conserva
por separado, incluso cuando el grupo ya no existe.
Si aparece trabajo no terminal fuera del reparto (incluido `default`), se publica
sólo su conteo `foreign_work`: no se exponen tareas ni entornos. Bloquea aumentos
sólo en ± y undo; permite reducciones seguras. La reconciliación hacia el deseo
durable (horario o ajuste ya aceptado) sigue aplicando su tabla sin tocar el grupo ajeno.
La guardia conserva sus razones de presión y su capacidad de reabrir.

Cada grupo admite 1..8 lugares, contando también las cuotas de grupos pausados.
El host coteja revisión, hash de tabla/horarios, generación y vector vivo completo.
Sólo admite una reducción monotónica si el vector ya excede el tope. Aplica
bajadas antes de subidas y verifica cada RPC. Un parcial conserva el deseo y
su recibo; `guardia` y `aplicar` usan el mismo reconciliador, sin un job nuevo.
Ni las guardias ni el timer heredan el timeout de las RPC del panel.

Un ± dura **hasta el próximo evento estricto 05:00/14:00 UTC**, no hasta que un
timer consiga ejecutarse ni hasta que cambie el nombre del modo. Se guarda la
identidad del evento y el vencimiento absoluto. Consulta y ensayo proyectan
los eventos perdidos sin escribir ni recuperar. La guardia y `aplicar` retiran
ajustes vencidos y reconcilian la tabla actual. Un `slots` real ordinario también
recupera un evento perdido antes de juzgar el clic: responde conflicto y pide
actualizar, indicando efectos de horario si hubo recuperación. Una llamada anticipada a
`aplicar` conserva el ajuste vigente. Un undo tras el evento se rechaza sin RPC;
antes del evento restaura números y metadatos originales, sin renovar vigencia.
Una intención incompleta vencida conserva `partial`/`unknown` mientras falle la
tabla nueva; termina `aborted/expired` sólo tras verificar su convergencia, y
jamás se presenta como el ajuste anterior aplicado.

`slots.disabled` apaga nuevos ± y undo; no impide consultar ni completar una
intención aceptada. `maintenance` retiene también reconciliación/aperturas.
Una autoridad ilegible/ausente con marcador nunca habilita la tabla por defecto:
no hay aperturas ni aumentos; la guardia conserva su cierre protector y #118.
Tras perder `parallel`, se repone el deseo sin abrir pausas ambiguas. Esta
entrega mantiene `reorder` y `restart_queue` en false; U3.3 habilita `mode` sólo en el desk.
Un controlador instalado que nunca fue adoptado responde `unsupported`, sin
crear archivos; una consulta de recibo devuelve `unknown`. Un marcador o SQLite
perdido/corrupto conserva el diagnóstico de recuperación, sin readoptar.

### Instalar U3.2 en un desk que ya tiene servicio y timers

Pasos para el operador, **no ejecutados por las pruebas**:

1. Llevar el checkout verificado al desk. Comprobar Pueue **4.0.4 estándar** y
   el `pid_path` configurado; no publicar `status --json`, pues incluye `envs`.
   El instalador exige `--pid-file` explícito y valida su identidad. Preparar
   respaldo del controlador y propiedad anteriores; si ya hay SQLite, usar su
   API `backup` bajo `control.lock`, nunca copiar una base abierta.
2. Desde ese checkout **en WSL**, con los dos timers existentes activos:

   ```sh
   /usr/bin/python3 -I fleet/pueue-desk/install-desk.py --pid-file /ruta/configurada/pueue.pid --seco
   /usr/bin/python3 -I fleet/pueue-desk/install-desk.py --pid-file /ruta/configurada/pueue.pid
   ```

   `--seco` y la instalación comparten el preflight de lectura: controlador
   existente, ambos timers activos, autoridad válida o tabla vigente, y PID de
   `pueued`. El ensayo no crea archivos y distingue lo comprobado de los pasos
   pendientes. La instalación comprueba lo mismo antes de detener nada;
   apaga cuotas nuevas, detiene los dos timers y espera sus
   oneshots, toma el candado, publica atómicamente el controlador y adopta/importa
   propiedad, o conserva la autoridad y sus recibos. Reconcilia, reactiva los
   mismos timers y retira sólo su propio switch. No reinicia `pueued`, no edita
   su configuración. En U3.4 también publica unidades y hace daemon-reload, sin restart. Conserva `control.pre-slots.py`.
3. Ejecutar después `fleet/rack/instalar-desk.sh` desde la máquina de despliegue
   y actualizar el rack en la Mini (`fleet/rack/instalar.sh`): sólo actualizan
   snapshot/despachador y panel, con las llaves existentes. Verificar capacidades
   y ensayo por el canal forzado antes del canario. El canario productivo lo
   ejecuta el orquestador tras el merge; no forma parte de esta instalación.
4. Si falla, conservar marcador, SQLite y switch; reinstalar esta versión.
   Retirar manualmente el switch de un intento fallido sólo tras verificar
   ambos timers activos y deseo reconciliado. Un switch previo se conserva.
   No readoptar una base perdida/corrupta: restaurar respaldo verificado bajo
   el mismo candado. En U3.4 `deploy-desk.sh` usa el mismo instalador;
   `withdraw-desk.sh` realiza el mantenimiento ordenado descrito abajo.

### Cambiar GROUP_LIMITS después de adoptar

Si la tabla incorpora un grupo, sigue este orden:

1. Lee la autoridad en sólo lectura y confirma `overrides == {}`,
   `mode_override == null` y cero recibos `applying`, `partial` o `unknown`.
   La migración retira los ajustes vigentes y cualquier adelanto de modo.
2. En la Mini, crea `~/.local/state/pao/rack/actions.disabled`, el interruptor
   del rack (véase «Cerrar a mano un recibo sin confirmación» en
   `fleet/rack/README.md`). El rack lo comprueba antes de enviar cualquier
   acción al host. Sin él, un ± hecho con la foto anterior manda el vector viejo,
   el controlador nuevo lo rechaza antes de mirar `slots.disabled` y el diario
   del rack queda con un recibo `unknown` que bloquea los ajustes del desk hasta
   cerrarlo a mano.
3. Crea el grupo vacío con la cuota del horario vigente justo antes del ensayo.
   El preflight valida las cuotas de todos los grupos de la tabla nueva. Si
   `pueued` se reinicia antes de instalar, el grupo queda fuera del reparto y
   pausado; revisa sus `pause_reasons` después de migrar.
4. Corre el ensayo y la instalación de esta sección.
5. Actualiza enseguida el rack, como el paso 3 de «Instalar U3.2 en un desk que ya tiene servicio y timers». Mientras el controlador y el
   rack tienen tablas distintas, el panel descarta la foto del desk y no lo
   muestra; vuelve sola cuando ambos coinciden.
6. Cuando el panel muestre los grupos nuevos, retira `actions.disabled` en la Mini.

Para `caja`, habilita su lanzador después de migrar el controlador y actualizar el rack.

#### Activar `mitote-tren`

`mitote-tren` es el lugar de la suite del tren de mitote. Sólo lo usa ese tren;
`remote-run` y el lanzador de mitote encolan en `otros` si el host no tiene el
grupo. La guardia lo pausa por presión como a `otros`.

Activar requiere el visto bueno de Felix, porque cambia la infraestructura de
pruebas compartida. Revertir no lo pide.

1. Despliega el rack de esta versión antes que nada. Acepta las dos tablas con
   los mismos 15/20, así que sigue mostrando el desk con `caja@1`.
2. Abre el PR de activación: `DESK_TABLE = "mitote-tren@1"` en `control.py`,
   la prueba de la tabla activa (`test_tabla_activa_…` en
   `tests/test_desk_slots.py`, con su tabla y su hash) y el mutante de esa línea
   en `tests/mutate_slots.py`. El resto de las pruebas corre con `caja@1` como
   tabla del fixture y arma cada migración con sus dos tablas explícitas, así que
   no cambia.
3. Elige una ventana lejos de las 05:00Z y las 14:00Z. Sigue los pasos 1 y 2 de
   arriba: autoridad limpia y `actions.disabled` en la Mini.
4. Crea el grupo vacío: `pueue group add mitote-tren --parallel 1`. Un grupo vacío
   no cuenta como trabajo ajeno.
5. Con el PR ya en `main`, desde una copia limpia, corre el ensayo y después la
   instalación (`install-desk.py --seco` e `install-desk.py`, o `deploy-desk.sh
   --seco` y `deploy-desk.sh`). Lee la autoridad otra vez: `policy_hash` empieza
   por `4c0d5795`, con `overrides == {}` y sin adelanto de modo. Comprueba que el
   panel muestra `mitote-tren` y sólo entonces retira `actions.disabled`.
6. Al final, sin una corrida del tren en marcha, avanza la copia del operador del
   tren de mitote a la versión que emite `mitote-tren`. Ese avance es la
   activación. El candidato siguiente debe llevar `"group": "mitote-tren"` en su
   `run-control.json`.

#### Revertir `mitote-tren`

1. **Obligatorio y primero**: devuelve la copia del operador del tren de mitote a
   su versión anterior a la activación. Con eso el tren vuelve a `otros` de
   inmediato y nadie más encola en `mitote-tren`. Esta reversión inmediata basta
   por sí sola. Sin ella, entre la migración y la retirada el tren seguiría
   encolando en un grupo fuera de la tabla: sin pausa por presión y contado como
   trabajo ajeno, que bloquea los aumentos del rack.
2. En el desk, comprueba que `mitote-tren` no tiene tareas vivas:
   `pueue status -g mitote-tren`. Si las tiene, espera a que terminen antes de
   migrar de vuelta.
3. Abre el PR de reversión: `DESK_TABLE = "caja@1"` en `control.py`, la prueba
   de la tabla activa y el mutante de esa línea, como en «Activar», paso 2. El
   rack no cambia.
4. Con `actions.disabled` en la Mini, corre el ensayo y la instalación de esta
   sección. La migración fija el deseo de `caja@1`, deja `mitote-tren` en Pueue
   fuera del reparto y conserva sus tareas. Lee la autoridad: `policy_hash`
   empieza por `06149091`. Retira `actions.disabled`. Si la última admisión de
   la guardia fue de `mitote-tren`, el permiso sigue nombrándolo y la migración
   lo conserva tal cual (ver abajo).
5. Cuando el grupo no tenga tareas, ni siquiera terminales, retíralo con
   `control.py retirar mitote-tren --host desk`. Con tareas, el retiro se rechaza
   sin efectos. La poda borra las `Done` a las 24 h y las `Killed` a los 7 días,
   así que esta retirada puede tardar hasta 7 días. Mientras tanto, el grupo vacío
   fuera de la tabla no estorba, porque nadie envía a él.

Cambiar la tabla en el checkout revisado y ejecutar primero `install-desk.py --seco`
y luego `install-desk.py` con el mismo `--pid-file` de los pasos anteriores.
El ensayo toma el `control.lock` existente sin crear archivos e imprime la migración:
retira ajustes vigentes, fija el deseo a la tabla nueva del evento actual, cambia
`policy_hash` y sube una revisión. La instalación hace esos cuatro cambios en una
sola transacción y después reconcilia reducciones antes que aumentos. Conserva
recibos y razones de pausa; nunca readopta ni reinicia el daemon.

Ambos caminos validan la estructura de la autoridad anterior, salvo el hash y
la correspondencia del deseo con la tabla sustituida. Exigen cero recibos
`applying`, `partial` o `unknown`: si hay alguno, recuperar primero con el
controlador anterior. Una base perdida, ilegible o corrupta se rechaza sin efectos.
La comprobación se repite bajo el candado antes de publicar. El controlador en
operación sigue rechazando un hash diferente; sólo el instalador puede migrarlo.
`deploy-desk.sh` delega esta actualización al mismo instalador y lee la autoridad
en modo de migración, así que también despliega un cambio de tabla.

Cambiar `DESK_TABLE` sigue el mismo camino en los dos sentidos. El instalador
reconoce el hash de cada tabla de `DESK_TABLES` y valida el deseo guardado con
los grupos de la tabla que sustituye. Si a Pueue le falta un grupo de la tabla
nueva, el ensayo y la instalación se detienen sin efectos y piden crearlo vacío.

El permiso de admisión de la guardia sobrevive al cambio de tabla. Su grupo es
historia: el de la última tarea admitida de una en una, que puede ser de la
tabla sustituida, como `mitote-tren` al volver a `caja@1`. El controlador acepta
en el permiso cualquier grupo de `DESK_TABLES` salvo `rapidas`, y el instalador
lo conserva sin reescribirlo ni descartarlo. Es seguro porque la guardia sólo
elige candidatos de la tabla activa y la espera entre admisiones no depende del
grupo. Del grupo del permiso sólo lee una cosa: si el intento quedó incierto,
busca en Pueue esa tarea en ese grupo como evidencia. La poda protege esa tarea
y `retirar` rechaza un grupo con tareas, así que el grupo sigue en Pueue
mientras haya algo que resolver.

Para revertir la entrega, deshacer el recibo antes de su evento, o apagar cuotas
con `slots.disabled` y volver al panel anterior, **conservando este controlador y
los timers** para recuperación/expiración. No borrar autoridad ni restaurar el
controlador anterior sobre un deseo vigente. Una retirada completa exige una
migración explícita de deseo/propiedad y queda fuera de U3.2.

Prueba privada dirigida: `tests/private_slots.py --run-private --host desk`
comprueba pérdida/reposición de `parallel`, las entradas `aplicar` y `guardia`,
retiro de ajustes al evento, undo vencido sin RPC tras perder el timer y
recuperación de otro evento por un clic ordinario (reloj/sensores inyectados,
daemon stock real).
No encola tareas y siempre espera al PID exacto de su daemon al terminar.

### Cambiar MINI_PROFILE después de adoptar y relevar

Con la Mini adoptada y `mini_handoff.phase=done`, editar sólo `MINI_PROFILE`
en el checkout revisado, conservando los grupos suites/default/rapidas y valores
enteros de 1 a 8 que en conjunto respeten el tope existente de **7** lugares.
Desde ese checkout en la Mini, ejecutar primero:

```sh
/usr/bin/python3 -I fleet/pueue-desk/install-mini.py instalar --relevo --seco
```

Después, ejecutar el mismo comando sin `--seco`. Ambos toman el `control.lock`
existente y validan configuración, cola, PID, generación, dueño del daemon,
guardia habilitada, autoridad y recibos. El ensayo anuncia el hash, la revisión,
el deseo resultante y si conserva o retira ajustes, sin escribir. La instalación
anuncia esos mismos datos, publica la biblioteca y migra `policy_hash`, deseo y
una revisión en una transacción FULL, sin reiniciar el daemon, descargar la
guardia ni abrir grupos. Reconcilia las cuotas con reducciones antes de aumentos.
Conserva `startup`, `mini_handoff`, razones de pausa y todos los recibos.

Los ajustes `slots` vigentes conservan sus valores absolutos y metadatos sobre
la base nueva. Si el conjunto supera el tope de 7, se retiran todos los
ajustes activos y el deseo pasa a la base nueva, como en la migración del desk;
los recibos permanecen. La revisión anterior cambia una sola vez. Repetir con
la tabla ya migrada y la biblioteca idéntica al checkout no escribe; volver al
perfil anterior usa el mismo procedimiento y vuelve a migrar, sin resucitar
ajustes retirados.

Una base corrupta o ilegible, recibos `applying/partial/unknown`, preparación
pendiente, relevo distinto de `done` o generación no vigente bloquean la migración
antes de publicar o cambiar cuotas. Recuperar primero con la versión anterior;
nunca borrar/readoptar SQLite. El runtime mantiene la comprobación estricta del
hash: sólo este instalador inicia una migración. Antes de publicar el primer
archivo guarda bajo `control.lock` una intención durable `table-migration.json`
con los hashes origen/destino y la biblioteca completa. Si hay un corte, el
login y la guardia instalados completan esa intención sin necesitar el checkout
ni un daemon vivo; repetir el instalador también la completa antes del preflight.
Al repetir desde A una transición pendiente A→B, primero completa B y después
migra de vuelta a A. Sólo esa recuperación acreditada admite el hash anterior;
retira la intención tras validar estrictamente biblioteca y autoridad destino.
La reparación de una biblioteca distinta, aun con el mismo perfil, usa esa misma
puerta: instalar sobre `done`, dueño PAO y generación vigente. Repetir una
retirada o converger desde `aborted` no inicia una intención de tabla.
Si se acepta mantenimiento después de un corte, la intención espera mientras
el relevo propio pasa por `maintenance`, `switch` y `verify`; `continuar` y los
ticks reconstruyen primero el daemon y `done`, y después completan la tabla.
Durante esa espera el runtime conserva la lectura estricta de su perfil.
Si la publicación parcial dejó biblioteca y autoridad de perfiles distintos,
mantenimiento rechaza antes de detener servicios: completar primero la intención
con la guardia, login o reinstalación, y repetir mantenimiento.
El camino legacy `--cuotas` sigue rechazando
cualquier instalación que contenga `mini_handoff`.

### Día/Noche del dashboard (U3.3)

La cabecera del desk permite elegir Día o Noche por el mismo canal
`rack-host-control@1` (`op: "mode"`, `change: {"mode": "dia"|"noche"}`).
Aplica la tabla completa del destino (15/16), retira los ajustes de lugares y
verifica reducciones antes de aumentos. Reducir `parallel` deja seguir las tareas
vivas. Pedir el modo vigente es `same_mode`, sin restablecer cuotas.
La Mini conserva `fijo`, perfil 3/1/3, y rechaza `mode` sin mutar Pueue.
`reorder` y `restart_queue` siguen deshabilitados.

El host fija el vencimiento al próximo evento **estricto** 05:00/14:00 UTC;
volver al modo automático retira el adelanto. Timer y guardia existentes resuelven
el evento por identidad, también si no corrió el timer o confirma el mismo modo.
Un adelanto nocturno a las 16:00 de México muestra «Adelantado · vuelve a día a
las 08:00» y «Ajustes manuales hasta las 23:00». A las 23:00 vence y pasa a
«Automático · cambia a día a las 08:00». Las notas vienen del host con
`America/Mexico_City`; el reloj del navegador no decide la vigencia. Tras calcular
las notas se vuelve a validar el evento antes de aceptar modo, undo o ensayo:
si cruzó, responde stale_state o undo_conflict sin cambiar la política ni emitir
RPC. Sin tzdata se deshabilita mode, conservando ±, undo y recuperación UTC.
La vista publica las tablas desde GROUP_LIMITS; el canal valida las notas del
modo y las horas 00:00–23:59, manteniendo las dos notas si coexisten adelanto y ±.

El recibo conserva modo, adelanto y ajustes anteriores. Undo exige la revisión
posterior exacta, vector y generación observados y ningún evento cruzado;
restaura también los vencimientos originales. Si cambió algo devuelve
`409 undo_conflict`: «El horario o los lugares cambiaron; no se puede deshacer
este ajuste». Un adelanto o undo que aumente cualquier grupo se rechaza entero
con `foreign_work` cuando hay trabajo vivo fuera de los siete grupos. Los cambios
que sólo bajan pasan; reconciliar la tabla del evento conserva la excepción de U3.2.
Un parcial conserva deseo/observado y se recupera por el mismo motor; un resultado
incierto se consulta con su ID, nunca se repite. `slots.disabled` cubre modo y undo.

**Instalación sobre U3.2 ya adoptada:** usar los mismos dos comandos de
`install-desk.py --pid-file … --seco` y sin `--seco` documentados arriba, desde
el checkout revisado en WSL. El preflight y la instalación toman `control.lock`.
La única ampliación de la política JSON en SQLite es `mode_override: null`;
no cambia tablas ni `policy_hash`, revisión, ajustes, vencimientos ni recibos.
Ambos rechazan la migración si hay recibos `applying`, `partial` o `unknown`,
sin apagar timers ni escribir archivos. La publicación conserva
`control.pre-mode.py`; no reinicia, readopta ni borra la base de `pueued`.
Después actualizar despachador/snapshot con `fleet/rack/instalar-desk.sh` y
panel con `fleet/rack/instalar.sh`; verificar capacidades/ensayo antes del
canario, que ejecuta el orquestador después del merge.

**Reversión:** primero volver al panel/despachador anteriores, conservando esta
autoridad/controlador para timer y guardia. Para retirar también el controlador,
esperar a que venza el adelanto y que el reconciliador confirme tabla y recibos
terminales; verificar `mode_override=null`, sin deriva ni pendientes. Bajo el
mismo candado y con disparadores/oneshots detenidos como en el instalador,
restaurar `control.pre-mode.py` y reactivar los timers. El campo nulo adicional y
los recibos se conservan; U3.2 los tolera. No restaurar un SQLite viejo ni borrar
recibos. Con un adelanto activo el controlador anterior falla cerrado: no usar
ese procedimiento para cancelar un modo pendiente o desconocido.

Pruebas dirigidas: `tests/test_mode.py`, `tests/mutate_slots.py --mode-only` y
`tests/private_slots.py --run-private --host desk --mode`. La última se ejecuta
sólo mediante `remote-run`: daemon/configuración propios, siete tareas sintéticas
acotadas, reducción 20→15 sin detenerlas, evento 05Z y undo exacto, con limpieza
por la puerta privada y espera del PID propio.


### Identidad del daemon del desk (DESK-GEN)

El desk guarda `linux-proc-v1:` seguido de 64 hexadecimales SHA-256. Identifica
el `pueued` del `pid_path` configurado con `boot_id`, PID, campo 22 (`starttime`,
ticks desde el arranque) de `/proc/PID/stat` y la firma del pid file
`dev/ino/mtime_ns/ctime_ns/size`. No depende de `ps lstart`, `btime` ni del reloj
de pared: un ajuste de reloj en WSL no simula un reinicio. El lector valida
nombre, PID, estado vivo y formato, fija el archivo abierto y compara dos
lecturas coherentes. Cualquier lectura ilegible o incoherente detiene la admisión.
La Mini conserva su fórmula y validación anteriores, sin leer `/proc`.

La firma detecta cambios observables, incluida una reescritura con mtime
restaurado mediante ctime/inode. No demuestra un historial que termine con
exactamente las mismas observaciones. El boot_id es del kernel/VM de WSL;
un reinicio de distro con VM viva se distingue también por ticks y firma.

La conversión de un hash anterior (64 hex) ocurre sólo en `install-desk.py`,
incluso si la tabla ya está vigente, y exige **todos los grupos Running**,
incluidos `default`, `rapidas` y grupos ajenos al reparto. No prueba continuidad
histórica del daemon: es la política explícita para convertir cuando ninguna
pausa puede quedar oculta. Conserva razones, revisión, deseo, ajustes, actor,
fechas y recibos. Convierte `startup.previous_generation` sólo si coincide con
la generación sustituida; un enlace histórico distinto se conserva. No hay
testigo ni ventana temporal, ni conversión desde consultas, guardia o panel.

Antes de instalar, resolver deliberadamente cualquier pausa con el controlador
vigente y comprobar presión baja. Usar los comandos de instalación de abajo,
primero con `--seco`: anuncia `convertir legado con todos los grupos Running`,
`vigente` o `reinicio`, sin escribir. Un arranque durable distinto de ausente o
`ready` (por ejemplo `intent` o `prepared`) también impide instalar.

El instalador comprueba identidad completa y MainPID antes de efectos, bajo
`control.lock` después de detener timers y guardia, antes del commit de SQLite
y antes de retirar mantenimiento. Repite la condición Running durante una
conversión. Si aparece una pausa, indica `Conversión detenida; grupos Paused:`
con sus nombres. Antes de efectos no escribe nada; después conserva
`maintenance` y `slots.disabled`, no reactiva timers y requiere recuperación
deliberada. Si el fallo fue después de publicar código, conservarlo y la
autoridad, resolver la causa bajo mantenimiento y reinstalar; retirar sólo las
marcas del intento fallido después de verificar el deseo reconciliado. No
readoptar, borrar razones ni restaurar una SQLite antigua sobre otro daemon.

Una generación ya nueva igual a la actual no se convierte; una distinta sigue
la reconciliación de reinicios de U3.4, incluidas pausas `ambiguous`. El panel
transporta el token completo y compara exactamente: una petición anterior al
cambio se rechaza como `stale_state` y requiere refrescar.

La reversión al código anterior no se automatiza. Hacerla bajo mantenimiento
con un respaldo verificado de esta instalación (los `.pre-u34` pueden ser más
antiguos). Tras volver, los grupos `Paused` quedan `ambiguous` una vez y se
resuelven deliberadamente con `control.py reanudar <grupo> --host desk`, con
las comprobaciones habituales. Volver después al código nuevo requiere otra
conversión con todo Running; no es una reversión transparente de SQLite.

### Reinicios del desk (U3.4)

`pueued.service` ejecuta `control.py preparar --host desk` como `ExecStartPre`,
y después el **pueued estándar 4.0.4**. Usa `Restart=always`, `RestartSec=5`,
`StartLimitIntervalSec=0`, `KillMode=mixed` y `OOMPolicy=continue`. Guardia y modo se ordenan después
del daemon; la guardia existente es el único recuperador periódico. Un error
al reconciliar deja los grupos cerrados, sin reiniciar el daemon.

Bajo `control.lock`, el preparador valida configuración, binarios, cola y
SQLite sin escribir. Rechaza JSON duplicado, estado comprimido, Reset, enums o
tipos desconocidos, identidades inconsistentes y fechas RFC3339 inválidas,
incluidos offsets `+00:99`, `-00:99`, `+24:00` y fechas anidadas. Un `state.json`
ausente en un desk adoptado bloquea, igual que una autoridad ausente/corrupta.
No se sustituye por una cola vacía ni una tabla por defecto. Un PID anterior
vivo o no identificable también bloquea; no se mata por nombre. systemd espera
la terminación anterior antes del próximo `ExecStartPre`.

La transacción SQLite guarda la intención de arranque **antes** del rename de
`state.json`. Incluye hashes de origen/destino, cambios de estado y propiedad de
pausas. Luego escribe cola con flush/fsync/rename/fsync del directorio y confirma
la preparación en SQLite. Caer antes/después de cada frontera se recupera de
forma repetible; un hash ajeno bloquea sin sobrescribir. El evento UTC vigente
se proyecta de nuevo al recuperar y al terminar: ni adelantos ni ajustes vencidos
se reponen. No hay una transacción conjunta ficticia entre SQLite y Pueue.

Todos los grupos quedan Paused offline, incluidos vacíos, `default` y grupos
fuera del reparto. Los administrados ausentes se crean en esa imagen cerrada.
La razón `startup` es independiente de las cuotas y de `manual`, `pressure`,
`ambiguous`. Sólo una preparación confirmada permite reconocer la nueva
generación como propia. La guardia reconcilia reducciones, después aumentos,
verifica todo el vector/generación y exige presión fresca y `docker info`
correcto antes de retirar sólo sus razones liberadas. Los grupos ajenos al
reparto quedan retenidos hasta resolución explícita, sin apropiarse de sus cuotas.
`control.py reanudar default` o `reanudar suites` admite un grupo existente por
el mismo gate de Docker, presión, mantenimiento, cuotas y generación; no lo añade
al reparto. Un grupo inexistente se rechaza. Observar Running tras un start externo
libera la propiedad startup: una nueva pausa externa no se reabre automáticamente.

- `Queued` sin log conserva id, estado, prioridad, dependencias y lugar.
- `Running` y tareas `Paused` quedan `Done/Killed` y no se reejecutan.
- `Queued` con un log existente, incluso un enlace roto, falla de forma
  conservadora y retiene su grupo por lanzamiento ambiguo. No se usa mtime.
- Un `Locked` desconocido queda para revisión; stock lo restaura como Stashed.
  Nunca se convierte en Queued. Stashed y resultados terminales previos se conservan.
- `ExecStop` registra identidades activas antes de una parada administrada; si
  stock ya guardó su `Killed`, la próxima preparación conserva su motivo.
  Un Killed previo sin esa evidencia no se atribuye a un reinicio ni a cancelación.
  Por eso las paradas operativas pasan por systemd: un `pueue shutdown` externo
  puede terminar antes de que ExecStop observe las identidades y deja sólo Killed,
  sin motivo atribuible. Stock no distingue ese caso de un kill o cancelación previa.

El snapshot conserva para la tarea identificada por id + created_at el texto
**«Interrumpida al reiniciar Pueue; relanzar manualmente»**. No fabrica recibos
ni procedencia de cancelación. El panel conserva esas interrupciones mientras existan la tarea y su identidad
atribuida, aunque sean terminales o tengan más de 24 h; no aplica un tope de 64.
Las agrupa bajo cada carril en una sola fila plegable: **«N interrumpidas por
reinicio»** y **«No vuelven solas · relanzar es corrida nueva»**. Al abrirla
muestra la hora local del corte, ticket (o «Sin ticket»), asunto o rama y
alcance de cada corrida. Arranca plegada y recuerda el despliegue por host y
grupo durante los refrescos de la instantánea; no ofrece relanzar ni limpiar.
La espera automática de cuotas/Docker se muestra como espera con reanudación
automática, sin instrucciones manuales. Junto al grupo realmente retenido muestra
**«Retenido al reiniciar · <motivo> · resolver con control.py reanudar <grupo>»**
en la celda de lugares libres, sin repetir instrucciones en el host. La espera
conserva «reanudación automática»; una pausa ambigua de la Mini también se
explica allí. Un grupo lleno no muestra el aviso de pausa.
Los motivos `pausa manual` y `pausa de origen desconocido` se muestran como
**«Pausa manual»** y **«Pausa de origen desconocido»**, con la misma instrucción
`resolver con control.py reanudar <grupo>`, sin atribuir la pausa al reinicio.
El lanzamiento ambiguo con log previo conserva **«Retenido al reiniciar»** y
su motivo.
No incorpora botón ni repite la instrucción SSH en la cabecera. `default` vacío
sigue oculto; una terminal atribuida al reinicio lo hace visible.

Felix revisa la causa y resuelve por el SSH existente, por ejemplo:

```sh
/usr/bin/python3 -I ~/.local/lib/pao-pueue-desk/control.py reanudar jale --host desk
```

`reanudar` exige presión baja en ese momento y abre el grupo entero. Con varios
grupos en pausa manual, usar `control.py soltar GRUPO`: la guardia los abre por
turnos y admite tareas de una en una con presión media.

La reanudación solicita admisión por el mismo motor; si falla Docker, presión,
cuotas, generación o mantenimiento, conserva el cierre. Relanzar una tarea
interrumpida significa una **corrida nueva del cliente**, nunca `pueue restart`
del id anterior. Antes de relanzar hay que revisar procesos supervivientes;
`Killed` es un estado de cola y no demuestra por sí mismo el retiro de hijos.
`KillMode=mixed` cubre el cgroup de la unidad del desk, sin buscar descendientes
por un PID viejo ni prometer lo mismo en otros gestores.

`OOMPolicy=continue` (OOM-DESK): cuando el kernel mata un proceso por falta de
memoria, sólo muere ese proceso y su tarea falla; `pueued` y las demás corridas
siguen. Con el valor de systemd por omisión (`stop`), un solo `next-server` sin
memoria detenía toda la unidad con SIGKILL a todas las corridas, y el reinicio
las marcaba interrumpidas (2026-11-15, 16 corridas en dos OOM). Si el elegido es
el propio `pueued`, la unidad cae y `Restart=always` la levanta con el preparador.
La prueba privada lo comprueba con un tope de memoria sólo en su unidad transitoria
y un contraste con `OOMPolicy=stop`.

Residuo conocido: si el kernel elige al proceso líder de una tarea, Pueue la marca
terminada y libera su lugar, pero los hijos de ese líder siguen vivos dentro de
`pueued.service`, sin tarea, hasta que terminen solos o pare la unidad. Es el mismo
caso de una tarea que termina dejando hijos en segundo plano, que ya ocurría antes de
este cambio. Para detectarlos, comparar `cgroup.procs` de la unidad con los árboles
de procesos de las tareas `Running`. Retirarlos es la unidad ORFANOS-DESK.

#### Mantenimiento e instalación sobre U3.3 adoptada

Los siguientes pasos son para el operador; las pruebas no los ejecutan en el
servicio compartido. Conservar respaldo SQLite mediante `backup` bajo
`control.lock`, y de controlador/unidades. No copiar una SQLite abierta con cp.

1. Desde el checkout revisado en WSL, ejecutar el ensayo y después la instalación:

   ```sh
   /usr/bin/python3 -I fleet/pueue-desk/install-desk.py --pid-file /run/user/1000/pueue.pid --seco
   /usr/bin/python3 -I fleet/pueue-desk/install-desk.py --pid-file /run/user/1000/pueue.pid
   ```

   Usar el pid_path real. Se aceptan las rutas estándar XDG absolutas; las rutas
   propias, `daemon.env_vars` complejo o `shell_command` explícito se rechazan,
   también en seco, **antes** de copiar, detener, tocar unidades o linger.
   No se arregla la configuración borrando campos. El mismo validador se usa
   en el preparador. El instalador consulta sólo las claves de rutas XDG/PUEUE del
   entorno del gestor (`systemctl --user show-environment`) y usa HOME como cwd,
   igual que la unidad. No usa el cwd ni las rutas XDG de la consola instaladora.
   El preflight comprueba también la cola, perfil y PID vivo, ambos binarios y
   MainPID/ActiveState antes de cualquier efecto.
2. Bajo `control.lock`, migrar aditivamente `startup_version=1`. Conservar deseo,
   modo, adelanto, ajustes, revisión, vencimientos y todos los recibos. Recibos
   applying/partial/unknown rechazan sin efectos, incluso con esquema ya vigente.
   No se readopta ni se borra la autoridad. La migración de tabla de U3.2 sigue
   siendo explícita; esta entrega no cambia tabla ni horarios.
3. La instalación crea `maintenance` antes de detener **primero timers**, después
   guardia/modo. Publica controlador y las cinco unidades, guarda copias
   `.pre-u34`, hace `daemon-reload` y conserva el MainPID. No para ni reinicia
   `pueued`. Antes de retirar mantenimiento comprueba lo efectivamente cargado:
   mismo MainPID y ActiveState, NeedDaemonReload=no, Restart=always, KillMode=mixed,
   OOMPolicy=continue
   y la ruta/argumentos del ExecStartPre entregado. Un drop-in divergente hace
   fallar la instalación y conserva mantenimiento. El preparador se estrenará
   en el siguiente arranque natural.
   Sólo retira sus propias marcas tras comprobar el deseo y reactiva timers;
   un mantenimiento previo, incluido un enlace roto, se conserva. Ante fallo,
   deja mantenimiento y cuotas apagadas para completar o revertir explícitamente.
   Una reinstalación conserva esas marcas previas: retirarlas manualmente sólo
   después de verificar publicación, unidad cargada, autoridad y cuotas. Reactivar
   los timers después de quitar el mantenimiento propio; no borrar marcas ajenas.
4. Comprobar sin reiniciar:

   ```sh
   systemctl --user show pueued.service -p MainPID -p ExecStartPre -p ExecStart -p ExecStop -p Restart -p RestartUSec -p KillMode -p OOMPolicy -p StartLimitIntervalUSec -p NeedDaemonReload
   systemctl --user cat pueued.service
   systemctl --user is-active pueue-desk-mode.timer pueue-desk-guard.timer
   ```

   Comparar MainPID antes/después y exigir NeedDaemonReload=no, Restart=always,
   el ExecStartPre nuevo, KillMode=mixed, OOMPolicy=continue y StartLimitIntervalUSec=0.
   `OOMPolicy` rige desde el `daemon-reload`, sin reiniciar `pueued`. No usar
   `status --json` como evidencia pública: contiene entornos con secretos.
5. Actualizar snapshot/despachador y panel con los instaladores del rack ya
   existentes. Conservar el canal forzado y las llaves actuales; verificar
   capacidades y ensayo. `reorder` sigue no disponible; `restart_queue` conserva
   su valor histórico false como capacidad de acción del panel, no como permiso
   para ejecutar reintentos.

Para una parada de mantenimiento explícita, `withdraw-desk.sh` crea la marca
bajo el candado, detiene los timers, detiene guardia/modo, deshabilita disparadores
y para el daemon al final. Conserva cola, autoridad y unidades. La marca impide
que guardia/timer reactiven el daemon. Requisite (además de la marca y After)
impide que un timer arranque el daemon ausente. No usarlo con trabajo ajeno
como ensayo de esta entrega.

Para revertir **antes del próximo arranque**, crear/conservar maintenance,
parar timers y luego guardia/modo, tomar control.lock, restaurar
`control.py.pre-u34` y cada unidad `.pre-u34`, y hacer daemon-reload. No reiniciar
pueued ni restaurar una base SQLite vieja: U3.3 tolera el campo adicional y los
recibos siguen vigentes. Retirar sólo las marcas propias tras verificar el
controlador anterior, su deseo y las unidades cargadas; reactivar timers.
Después de estrenar un arranque U3.4, conservar este controlador mientras existan
razones startup o interrupciones pendientes: volver sólo al panel anterior es
seguro. Para quitar también el controlador, resolver primero esas razones con
Felix y retirar los campos/razones de arranque en una migración bajo candado;
U3.3 rechaza una razón startup desconocida. No borrar evidencia ni abrir grupos
directamente para forzar la reversión.

#### Límites aceptados de stock y verificación

Se mantienen los dos riesgos raros elegidos por Felix: stock puede lanzar una
tarea antes de guardar Running y volverla a ejecutar tras una caída; y un add
confirmado puede perderse ante un apagón porque State::save no hace fsync.
La comprobación de logs reduce la primera ventana, sin eliminarla. Nuestro
fsync no cambia el save de Pueue. SIGKILL no acredita durabilidad ante apagón.

Pruebas dirigidas: `tests/test_startup.py`, `tests/mutate_startup.py`,
`fleet/rack/tests/test_startup.py` y `fleet/rack/tests/check_mutations.py --startup-only`.
`tests/test_private.py --run-private` se ejecuta sólo dentro de remote-run en el
desk: daemon/config/data/PID privados y unidades transitorias `pao-u34-injerto-*`,
con limpieza y comprobación al terminar. Acredita restauración stock y orden
ExecStartPre → daemon → guardia, Restart=always tras una salida correcta,
propiedades leídas de la unidad entregada con RestartSec=5, SIGKILL del MainPID
verificado, retiro de hijos de su cgroup y cola corrupta que reintenta. La vaciedad
del cgroup tras detener se exige por aserción; se limpian sólo nombres exactos
de esta corrida, nunca por prefijo.
No reinicia WSL, Windows ni el servicio productivo. El arranque de Windows/WSL
queda como verificación separada del orquestador.

### Reinicios de la Mini (U3.5)

La Mini conserva `MINI_GROUPS=(suites, default, rapidas)`, perfil 3/1/3 y tope 7.
No se readopta su autoridad ni se alteran los ajustes de Felix. `mini.py arrancar`
es el arranque fijo del LaunchAgent `local.pao.pueue-mini.daemon`: toma el candado,
llama al mismo `prepare_start` de `control.py preparar --host mini` y hace `exec`
del **pueued estándar 4.0.4 de Homebrew**. Tiene RunAtLoad, KeepAlive incondicional
y ThrottleInterval=10; una salida correcta también vuelve a pasar por preparar.
Declara `ProcessType` `Interactive`: sin él, launchd frena la CPU y el disco del
daemon y de todas sus tareas (`ps -o pri` da 20 en lugar de 31). `Nice` 5 las deja
por detrás de lo que alguien usa en la Mini. La guardia declara la misma clase, sin
`Nice`, para no quedar por debajo de lo que vigila. launchd lee esas claves sólo al
cargar el agente y `instalar --relevo` no reinicia un relevo ya terminado, así que en
una Mini instalada se cambian con mantenimiento, como dice
[Cambiar la clase de launchd](#cambiar-la-clase-de-launchd).
Las rutas de entorno XDG/PUEUE de la consola no se propagan al cliente/daemon:
ambos usan HOME, cwd HOME y configuración estándar previamente validada.

El preparador comprueba socket y PID anterior muerto, configuración, cola y
SQLite antes de escribir. Conserva la fórmula Mini de identidad (pid_path, su
mtime y `ps lstart/comm`); no lee `/proc`. Sólo el MainPID único de su LaunchAgent
puede preparar y hacer exec. Además exige que Homebrew esté descargado **y deshabilitado**.
No arranca un segundo daemon si el socket falla pero el PID o su dueño son dudosos.
Sus archivos propios usan fsync, F_FULLFSYNC en macOS, rename y fsync de directorio;
SQLite sigue usando synchronous=FULL/fullfsync. Esto no modifica State::save stock.

Todos los grupos, incluidos vacíos, default y ajenos, se publican Paused offline
con las cuotas deseadas vigentes. Queued sin log conserva id/lugar/prioridad y
dependencias; Running/Paused fallan como Done/Killed. Queued con log (también
enlace roto) falla y retiene su grupo por lanzamiento ambiguo. Locked desconocido
queda retenido, nunca se reencola; stock lo convierte en Stashed. Stashed,
Success/Failed y cancelaciones terminales previas se conservan. Un state.json
ausente/corrupto o SQLite ilegible bloquea; no hay tabla por defecto de rescate.
La intención de preparación precede al rename de cola y se recupera repetiblemente.

Si `arrancar` bloquea, mirar `~/.local/state/pao/pueue-mini/arranque.log`
(y `arranque.log.1`): fecha, fase y motivo seguro del rechazo. Cada archivo está
acotado a 64 KiB, con permisos 0600; KeepAlive sigue reintentando cada 10 s.
No contiene comandos, entornos ni el texto arbitrario de excepciones/subprocesos.
La salida cruda de `pueued` sigue en `/dev/null`: Pueue 4.0.4 imprime el comando
de una tarea en su log `info` (`spawn.rs:245`); redirigirlo al registro propio
filtraría comandos y podría filtrar secretos. El registro propio diagnostica el
preparador y la autorización, no los fallos internos posteriores al exec stock.

CC2 no convierte un `control.lock` ocupado en rechazo de arranque: el wrapper
espera su turno como antes; su ciclo cliente previo es independiente y su
contención no impide preparar al quedar libre el candado. KeepAlive vuelve a
invocar el wrapper si el proceso sale; no garantiza un turno por sí solo.
El diagnóstico usa `arranque.log.lock`, independiente de la autoridad: omite
la línea si otro escritor lo retiene más de 0,1 s o falla el disco. Esa omisión
no cambia el rechazo original ni espera que se libere `control.lock`.
La guardia protege antes de revisar clientes; copia/aplica al final de su
turno y recoge después. La evidencia entre ticks es descartable y se coteja
contra acción, proceso, generación y revisiones/digests antes de aplicar.
Véase «Entrega CC2» en `CLIENT-CONTROL.md` para la garantía N/N+1 y su límite
cuando la guardia no consigue entrar al candado.

La **misma guardia de 60 s** repara el relevo y los recibos aceptados del rack;
conserva sensores, umbrales y escalera de rapidas. No se instala otro recuperador.
Orden: control.lock → validar autoridad → deseo vigente → intenciones sin abrir →
reducciones/aumentos → verificar vector/generación → sensores frescos → retirar
sólo razones propias. La Mini no recibe la admisión de una tarea de SEN-6417.
`slots.disabled`, mantenimiento y las pausas manuales siguen siendo independientes.

El snapshot conserva «Interrumpida al reiniciar Pueue; relanzar manualmente» para
la identidad atribuida. El panel agrupa las interrumpidas en un plegable por grupo,
con conteo, consecuencia y horas/detalles; abrirlo persiste tras cada snapshot y
queda aislado por host/grupo. Un grupo retenido muestra «Retenido al reiniciar · motivo ·
resolver con control.py reanudar grupo», sin botón. Default vacío sigue oculto.
Para resolver por el SSH existente, después de revisar el motivo y posibles
procesos supervivientes:

```sh
/usr/bin/python3 -I ~/.local/lib/pao-pueue-mini/control.py reanudar suites --host mini
```

Esto verifica cuotas/generación/presión; no hace un start directo ni reinicia ids.
Relanzar una interrumpida significa una corrida nueva del cliente. Una parada
administrada registra identidades antes del bootout. Un shutdown/bootout externo
que stock alcance a guardar como Killed antes de que nadie registre la identidad
es indistinguible de una cancelación previa: se conserva Killed sin inventar motivo
ni recibo. **Límite aceptado (C-W1, decisión del dueño del 2026-11-15):** este
caso externo, que incluye el reinicio de macOS, el cierre de sesión, `kill` al PID
de `pueued` y `pueue shutdown`, deja la tarea `Killed` sin el motivo de reinicio. La
tarea sigue terminal y no se reejecuta. Un envoltorio que intercepte la parada se
retomará sólo si la medición del orden real de señales en un reinicio lo justifica.
El negativo SIGTERM sin record_stop acredita terminalidad y ausencia de reejecución;
no resuelve esa atribución. SIGKILL no prueba el retiro de descendientes en macOS; revisarlos antes
de relanzar. No se busca ni se mata por nombre.

#### Instalar el relevo (operador; reinicia el daemon, no ejecutado por las pruebas)

1. Partir de U3.1 adoptada y sana. Guardar respaldos del controlador/plists y de
   SQLite mediante `backup` bajo `control.lock`; no copiar una SQLite abierta.
   La primera adopción sigue siendo explícita por `--solo-guardia --cuotas`.
2. Desde este checkout **en la Mini**, ejecutar primero el ensayo:

   ```sh
   /usr/bin/python3 -I fleet/pueue-desk/install-mini.py instalar --relevo --seco
   ```

   El ensayo sí llama al validador y a la proyección pura comunes con preparar,
   valida la imagen exacta y rechaza preparación pendiente, lee cola/autoridad/perfil/PID y dueño
   launchd, comprueba ambos binarios 4.0.4 y rechaza recibos applying/partial/unknown
   antes de todo efecto. Usa el lock existente abierto en lectura y no crea
   directorios ni migra, recupera, copia, pausa o descarga servicios. Una
   configuración compleja no se arregla borrando campos.
   Admite el plist de Homebrew 4.0.4 con el binario resuelto de pueued,
   `--verbose`, `WorkingDirectory=/opt/homebrew/var` y sus rutas de log stock.
   Rechaza otros argumentos, binarios y cualquier `EnvironmentVariables`.
   `--verbose` sólo ajusta tracing; no selecciona configuración, socket ni PID.
   El directorio de trabajo sí puede cambiar el fallback `pueue.yml`: el ensayo
   exige que origen y destino elijan el mismo archivo (primero el estándar
   `~/Library/Application Support/pueue/pueue.yml`, después el cwd), o que
   ninguno tenga archivo. Si difieren, conserva el origen sin efectos.
3. Sólo en la ventana aprobada, ejecutar el mismo comando sin `--seco`.
   Publica primero las dos plantillas launchagents en la biblioteca instalada,
   después mini.py/control.py y el plist de la guardia existente, con reemplazos
   atómicos, sin descargar la guardia, y comprueba que siga cargada. El paquete
   instalado es autosuficiente: el próximo job no requiere este checkout. Si se interrumpe esa
   publicación inicial, el daemon original sigue vivo; repetir el instalador.
   Después migra aditivamente `startup_version` y `mini_handoff` en policy bajo
   control.lock: conserva deseos, revisión, ajustes, pausas y todos los recibos.
   No borra ni readopta SQLite. Una reinstalación terminada no reinicia otra vez.
4. `mini_handoff` conserva destino, fase, enable/disable originales y el efecto
   pendiente y una deadline absoluta durable (nula cuando no se pidió espera).
   Cada disable/bootout/enable/bootstrap del relevo tiene intención
   FULL previa. Publica el plist nuevo **deshabilitado**, reclama sólo grupos
   Running con razón handoff antes de pause --wait y deja drenar las activas.
   Mientras drena, no acepta ajustes nuevos del rack. No mata trabajo para acelerar
   el relevo. Sin `--esperar` rechaza tareas Running o Paused antes de escribir.
   Para esperar explícitamente hasta 10 minutos: añadir `--esperar 10` al ensayo
   y al comando real (admite 0..120 minutos). Al vencer, marca aborted, conserva
   el daemon origen y registra `retained_owner` (`homebrew` o `prepared`). La
   intención versión 2 conserva `source`: gestor verificado, PID y generación
   Mini (fecha del pid file e identidad de ps). El aborto retiene ese origen,
   sin deducirlo del destino. Si se pide el gestor que ya sigue vivo, converge
   a done/withdrawn sin publicar, pausar, drenar ni tocar launchd, incluso con
   tareas Running; repetirlo no escribe. Un
   retiro abortado conserva el wrapper con preparación offline para KeepAlive
   y login, sin reactivar Homebrew; la guardia repara un dueño ausente desde
   `source`. Una intención anterior sin origen sólo se migra si verifica un
   único gestor vivo con su PID; si no puede acreditarlo, conserva el cierre.
   Transfiere las razones handoff a pressure
   en el perfil y a ambiguous en grupos ajenos. Un grupo ajeno permanece cerrado
   con motivo y se resuelve con `control.py reanudar <grupo> --host mini`, pasando
   las mismas comprobaciones de cuotas y sensores. Nunca abre
   directamente: la guardia reconcilia y toma sensores frescos; las pausas
   manuales y de terceros permanecen. Una Paused no bloquea indefinidamente.
5. Deshabilita Homebrew antes de bootout, verifica que terminó el PID anterior,
   habilita y carga el nuevo. Si el instalador o el propio job muere entre bootout
   y bootstrap, la siguiente pasada del job continúa desde SQLite; también tras
   login. Verifica dueño/cuotas y entrega sólo su pausa a la guardia. Una pausa
   manual agregada durante el drenado no se pierde.
6. Actualizar snapshot/validador/panel con el despliegue del rack existente.
   Conservar llaves/canal y acceso sólo tailnet del dueño. No añade listener.

**Tiempo sin daemon:** desde que termina el origen hasta que prepara y hace exec
el destino; normalmente no incluye un tick entero de guardia porque el solicitante
ejecuta bootstrap. Tras morir justo en ese hueco, la siguiente pasada nominal de
60 s lo repara, más preparación/arranque. La apertura de grupos puede esperar otro
tick/sensores. No hay cota finita si launchd, disco o sensores fallan. La medición
privada acelera sólo el job a 2 s y registra tiempos; no convertirlos en un SLA.
La instalación normal drena activas; un reinicio/crash con Running persistido las
deja fallidas, sin reejecución. Las pendientes conservan su id y orden.

#### Mantenimiento y vuelta a Homebrew

```sh
/usr/bin/python3 -I ~/.local/lib/pao-pueue-mini/mini.py mantenimiento
/usr/bin/python3 -I ~/.local/lib/pao-pueue-mini/mini.py continuar
```

Mantenimiento registra primero su intención y marcador durable, detiene/deshabilita
la guardia y después los daemons. Registra identidades activas antes de pararlos.
Ni wrapper ni recuperador reabren aunque una sesión relance el job. Continuar
publica la intención de arranque cerrado, carga la guardia y retira sólo su propio
marcador reconocido antes de completar el relevo. Un marcador ajeno, incluido un
enlace roto, se conserva y exige resolución del operador. Tras una interrupción
se puede repetir mantenimiento; continuar repara por el mismo diario.
Tras un relevo abortado, mantenimiento/continuar conserva el gestor que retuvo
el aborto; no completa el destino rechazado. Cambiar de gestor requiere de nuevo
la petición explícita `instalar/desinstalar --relevo`.

#### Cambiar la clase de launchd

Cambia sólo `ProcessType` y `Nice` en los plists instalados. Conserva el `mini.py` y
el `control.py` de la Mini. Mantenimiento detiene el daemon, así que avisa antes a
quien tenga corridas o esperas en la Mini.

1. Pausa `suites`, `rapidas` y `default` con `control.py pausar GRUPO --host mini`. Es
   una pausa manual: la guardia no la levanta.
2. Espera a que se cumpla todo esto:
   - Pueue no tiene tareas en `Running` ni en `Paused`, tampoco las que alguien metió
     sin `remote-run`. Ésas no tienen fila en el árbitro, y reiniciar `pueued` las
     cortaría o dejaría su proceso suelto (SEN-10085). Este comando las lista y no
     debe imprimir nada. No imprimas el JSON completo, porque trae el entorno de cada
     tarea:

     ```sh
     pueue status --json | /usr/bin/python3 -I -c '
     import json, sys
     for numero, tarea in json.load(sys.stdin)["tasks"].items():
         estado = tarea["status"]
         estado = estado if isinstance(estado, str) else next(iter(estado))
         if estado in ("Running", "Paused"):
             print(numero, tarea["group"], estado)'
     ```

   - El árbitro no tiene filas en `claimed`, `running`, `draining` ni `unknown`. Las
     filas en `waiting` y en `reserved` se conservan. El árbitro no mira la pausa: al
     terminar la última corrida puede reservar la siguiente, que se queda en `Queued`
     sin arrancar hasta el paso 6. No esperes a que esa fila desaparezca. Su límite de
     espera (6 horas si nadie fijó otro) sigue contando durante la pausa.
   - No existe `~/.local/state/pao/pueue-mini/table-migration.json`. Con él, la
     recuperación de esa migración vuelve a escribir los plists anteriores.
3. Guarda una copia de los cuatro plists y cambia la clase:

   ```sh
   /usr/bin/python3 -I ~/.local/lib/pao-pueue-mini/mini.py mantenimiento
   for carpeta in ~/Library/LaunchAgents ~/.local/lib/pao-pueue-mini/launchagents; do
     for etiqueta in local.pao.pueue-mini.daemon local.pao.pueue-mini.guard; do
       plutil -replace ProcessType -string Interactive "$carpeta/$etiqueta.plist"
     done
     plutil -replace Nice -integer 5 "$carpeta/local.pao.pueue-mini.daemon.plist"
   done
   /usr/bin/python3 -I ~/.local/lib/pao-pueue-mini/mini.py continuar
   ```

4. Comprueba, con los grupos aún en pausa:
   - `launchctl print gui/$(id -u)/local.pao.pueue-mini.daemon` dice
     `spawn type = interactive`, y la guardia sigue cargada con la misma clase.
   - La cola conserva ids, estados, grupos y dependencias.
   - El árbitro publicó su estado hace menos de 30 segundos y conserva sus filas.
5. Si `pueued` murió de golpe durante el cambio, confirma que no quedan procesos de sus
   tareas antes de seguir.
6. Reanuda cada grupo con `control.py reanudar GRUPO --host mini`. Se niega si hay
   presión de CPU, memoria o disco: repítelo hasta que los tres queden reanudados.
7. Comprueba que una tarea corre con prioridad 31 y `Nice` 5 (`ps -o pri,nice`).

Para volver atrás, repite los pasos con los plists guardados.

Para revertir el **gestor** desde la instalación sana:

```sh
/usr/bin/python3 -I fleet/pueue-desk/install-mini.py desinstalar --relevo --seco
/usr/bin/python3 -I fleet/pueue-desk/install-mini.py desinstalar --relevo
```

Repite validación/drenado, deshabilita y descarga el daemon nuevo, prepara offline
esa vuelta y habilita/carga Homebrew. Restaura su disable original, deja el plist
nuevo deshabilitado y conserva la guardia, código, autoridad y evidencia: siguen
siendo dueños de pausas/recibos. No elimina grupos, historia ni SQLite. Después
de retirar U3.5, los arranques futuros de Homebrew vuelven a carecer de preparador;
las pausas ambiguas se resuelven por control.py. No retirar también el controlador
mientras existan razones startup/interrupciones. `--solo-guardia` rechaza una
autoridad que ya tiene mini_handoff para impedir ese downgrade accidental.

Los LaunchAgents de gui/$UID existen después del login. RunAtLoad no crea esa
sesión tras reboot; no se promete servicio antes del login ni se cambia autologin.
Se conservan los dos riesgos raros aceptados: spawn antes de guardar Running puede
repetir una tarea y un add confirmado puede perderse ante apagón porque stock no
hace fsync. Nuestros fsync/SIGKILL no eliminan ni certifican esas ventanas.

Aceptación dirigida: `tests/test_handoff.py`, `tests/mutate_handoff.py`,
`fleet/rack/tests/test_mini_startup.py`, `check_mutations.py --startup-only` y
`mini_startup_browser_fixture.py`. `tests/private_handoff.py --run-private` requiere
remote-run autorizado en macOS: daemon/config/cola/PID propios y etiquetas
`pao.u35.injerto.*` dentro de la corrida; limpia etiquetas exactas y verifica PID,
comm y --config antes de terminar el daemon. No toca los LaunchAgents reales.

### SEN-6417: una tarea en la banda media (sólo desk adoptado)

Los umbrales anteriores no cambian. Cuando `decide` devuelve `mantener`, la
Guardia intenta **una candidatura global**, sin abrir el grupo: `pueue start
<id>`. Sólo participan grupos administrados excepto `rapidas`, Paused y con
razones efectivas exactamente `pressure` (un tombstone manual también bloquea).
Una marca con bytes exactos `pressure\n` aporta la misma razón que SQLite;
conserva la selección y los gates de la candidatura.
La Mini y la vía legacy no obtienen admisión incremental. Por debajo de los
umbrales de reanudar se abren grupos como antes, sin consultar este permiso, salvo
que espere una parte del tren (véase «El tren primero»).

El turno lo gana primero una parte del tren y después la tarea más antigua de toda la fila, por fecha `enqueued_at` UTC,
id numérico y grupo. Dentro del grupo que lo gana entra la de mayor prioridad de Pueue y, a igual prioridad, la más
antigua. Una prioridad no le da el turno a su grupo ni adelanta a una parte del tren. Sí puede retrasar un lugar a las tareas más
nuevas de otros grupos: usa el turno de la más antigua de su grupo, que conserva su hora y gana también el siguiente,
siempre dentro del cupo del grupo. Con varias, el retraso se repite por cada una. `admision_una` anota entonces `por_prioridad_antes_de` con el id de la que cedió su
lugar. Sólo Queued, con identidad y dependencias
presentes Done/Success. Running, Paused y Locked cuentan contra el
`parallel_tasks` vigente. No se alteran cuotas ni se mata trabajo. Pueue 4.0.4
arranca por id aun en Paused y omite su cuota; el candado PAO sólo serializa
escritores cooperantes. Un cliente directo entre la última lectura y start
puede superar cuota: stock Pueue no ofrece compare-and-start atómico.

`control.sqlite3.guard_admission`, fila 1, JSON versión 1, conserva el último
intento y la última confirmación independientemente de policy/revisión. El
intento incluye boot id, CLOCK_BOOTTIME en ns de reserva/finalización, UTC,
generación, grupo/id, created_at/enqueued_at y resultado. No se exportan los
metadatos de identidad al registro. La reserva FULL se confirma antes del RPC,
sin mantener transacción durante Docker/Pueue. Tras ella se repite una sola vez
el gate final: mantenimiento/arranque/recibos, Docker cuando aplica, vector,
generación, muestra y evento. Toda la secuencia tiene presupuesto de 10 s;
la escritura previa al efecto también debe caber. No hay bucle de revalidación.
Permanece la ventana no atómica con otros clientes del daemon.

Entre intentos terminados se exigen 60 segundos completos desde la finalización
observada, también si no se envió el RPC (`not_sent`). Un RPC lento no adelanta
el permiso siguiente. Otro boot exige 60 s de uptime; retroceso/reloj ilegible
retiene. Cambiar reloj civil, generación, horario o reinstalar no borra el
permiso. Un fallo/timeout después de invocar el cliente puede haber tenido
efecto: sólo la misma identidad Running/Done, inicio compatible y grupo aún
Paused permiten `confirmed`; lo demás queda `unknown`. Al recuperar,
`reserved` se trata como `unknown`. Confirmar una ejecución recuperada consume
el permiso desde el reloj actual, no desde el intento perdido.

El JSONL conserva `lectura`/`decision` y añade `tick_id`. Siempre termina con un
resumen `admision_una`, `tope_alcanzado`, `retenido` o `guard_fin`;
`bloqueos` contiene `{grupo|null, operacion:one|resume|unknown, causa}`. Las causas son
`fresh_sample`, `docker`, `generation`, `desired`, `event`, `admission`,
`startup`, `authority`, `maintenance`, `reason`, `pressure_high`, `dependency`,
`quota`, `task_changed`, `cooldown`, `admission_unknown`, `clock`, `log`, `rpc`.
Antes de una decisión, una muestra ilegible usa `fresh_sample` y operación
`unknown`, sin atribuir un fallo de autoridad. Las causas globales no se repiten por grupo. Cada resumen tiene como máximo 16
bloqueos y menos de 4 KiB. Se mantiene la rotación a 1 MiB y `.1`.
`admision_intento` y `apertura_intento` se escriben antes del efecto; si falla el
registro se retienen aperturas/admisiones y aún se intentan cierres protectores.
Sólo se registran campos operativos permitidos: nunca tareas crudas, envs,
comandos, rutas ni mensajes arbitrarios de excepciones.

**Reapertura por turnos (sólo el desk).** Con presión baja, cada pasada abre como
mucho un grupo pesado. El siguiente espera 120 s completos desde que terminó la
apertura anterior y una lectura tomada después de ese plazo que todavía permita
reanudar: `avg60` tarda ese tiempo en mostrar lo que costó abrir. Va primero el
grupo con trabajo en fila que lleva más tiempo sin que la guardia lo abra; los que
no tienen nada en fila van al final. `rapidas` no espera turno, y cerrar por
presión no espera nunca. La admisión de a una tarea en `mantener` también respeta
el plazo. Reabrir los siete grupos pesados tarda unos 12 minutos o más, también
tras reiniciar el desk; `control.py reanudar GRUPO` no usa turnos ni los gasta.

La marca es `heavy_opening` en la fila `policy`: `boot_id`, `ns` de
CLOCK_BOOTTIME y `turns`, del abierto hace más tiempo al más reciente. Se guarda
antes del RPC con `ns: null` y se completa cuando el RPC termina bien. Si quedó en
`null` por una caída o una respuesta perdida, no se sabe cuándo abrió: los 120 s
empiezan en la primera pasada siguiente que no pausa y el orden se conserva. Una
pasada que pausa no lee ni escribe la marca, para que cerrar no dependa de ella. Con otro boot se piden
120 s de uptime. Una marca ilegible no abre nada: se reemplaza por una espera
completa desde ese momento y el orden empieza de nuevo. Con el reloj ilegible, los
grupos pesados siguen cerrados. La espera aparece como `cooldown` en `bloqueos`.
Para revertir basta el controlador anterior, que ignora la marca.

**El tren primero (sólo el desk).** Una parte del tren de merges que espera con lugar
en su grupo toma el siguiente turno de la guardia. Con presión media, gana la
candidatura de a una tarea. Entre partes del tren, y entre las demás, el turno es de
la más antigua y dentro de su grupo decide la prioridad. Con presión baja, la parte
que sale de esa misma elección arranca por id antes de abrir un grupo, con los mismos
gates y los 60 s entre admisiones, y esa pasada no abre ninguno. No se abre su grupo porque
Pueue tomaría la primera de la fila, que puede ser de una sesión.

La reconoce la etiqueta completa, en los grupos de `TRAIN_GROUPS`: nombre
`suite-`, `diag-` o `repro-` con el identificador del lote, `repo=` con un commit de 40
hexadecimales y `sha=` igual al principio de ese commit. El motor trabaja en una
copia sin `origin` cuya carpeta se llama como el commit, y `remote-run` escribe ese
nombre; una sesión lleva el nombre de su repositorio. Evita accidentes, no es una
credencial. Si la etiqueta falta o no cumple, la tarea espera como cualquiera.

El lanzador de Jale no pone etiqueta. Sus partes se reconocen, en cualquier grupo menos
`rapidas`, por el registro que él guarda en `~/.local/state/jale/pueue/claves/` al admitir una
clave del tren, `pao-jale-` y 64 hexadecimales: el id y la carpeta del trabajo deben ser los de
la orden en fila. Una parte que cae de Boat al desk con otra clave espera como cualquiera, igual
que si el registro falta o no se puede leer.

Los demás grupos conservan su turno: el tren ocupa como máximo los lugares de sus
grupos y, con ellos llenos, deja de competir. Si una parte del tren no puede arrancar
(espera entre admisiones, permiso incierto o error), la pasada abre un grupo como
antes. No cambia umbrales, cupos ni prioridades de Pueue, y con presión alta no entra
nadie. Para revertir basta el controlador anterior: no hay estado nuevo.

**Préstamo de un lugar a `otros` (sólo el desk; apagado de fábrica).** Con el desk tranquilo, la
guardia arranca por id la siguiente tarea en espera de `otros` y ocupa así un lugar vacío de
`rapidas`. La tarea conserva su grupo y su id, y `otros` queda en su cupo más uno. Es lo último de la
pasada y hay a lo más un préstamo a la vez. Se presta si se cumple todo:

- la presión permite reanudar al empezar la pasada y otra vez en los gates de reapertura, y esa
  segunda muestra tiene al menos 20 GiB de memoria libre;
- `otros` y `rapidas` están Running, sin razones, marca de pausa ni acción de cliente abierta;
- `otros` ocupa exactamente su cupo vigente (Running y Paused). Con más ya hay un préstamo; con menos,
  Pueue arranca sola la siguiente;
- `rapidas` tiene un lugar libre;
- ningún otro grupo administrado tiene tareas en fila, y ninguna tarea administrada está Locked;
- fuera de `otros` y `rapidas`, ninguna tarea arrancó hace menos de 120 s, aunque ya haya terminado: la
  presión aún no la muestra. Abrir un grupo vacío no cuenta;
- fuera de `otros` y `rapidas`, ninguna tarea está en pausa: espera el turno de su grupo y va primero;
- pasaron 60 s desde la última admisión por id y su permiso no está `reserved` ni `unknown`.

Las condiciones sobre la fila se leen otra vez después de la segunda muestra. Entra la que Pueue 4.0.4
arrancaría: mayor prioridad y, a igual prioridad, menor id, con sus dependencias en Done/Success. La
hora de encolado no cuenta. Queda la misma ventana no atómica con otros clientes que en la admisión de
a una: una tarea que entra a `rapidas` después de esa lectura encuentra su lugar libre igual, porque
el préstamo no cambia ningún cupo.

El préstamo no escribe el permiso, las razones, el deseo ni el turno de apertura. La foto siguiente
dice si sigue vivo, así que una respuesta perdida no retiene al tren ni a otra admisión; si el arranque
no tuvo efecto, la pasada siguiente lo intenta de nuevo. Un fallo del préstamo no hace fallar la
pasada: deja una línea `prestamo_fallo` con la clase del error, para que un préstamo roto no parezca
una fila sin nada que prestar. Las llamadas a Pueue del préstamo se cortan a los 10 s de empezar, para
que un cliente sin respuesta no retenga `control.lock` hasta la pasada siguiente. Si la presión sube
después, la guardia pausa como siempre.

El interruptor es el archivo `~/.local/state/pao/pueue-desk/prestamo`, que dice `sombra` o `activo`, con
un salto final opcional. En `sombra` se evalúa todo y se registra lo que se habría prestado, sin
arrancar nada. Para apagarlo, borrar el archivo: rige desde la pasada siguiente y la tarea ya
prestada termina normal. Ausente, ilegible o con otro texto está apagado y no cuesta lecturas.

En `guardia.log`, `prestamo_intento` se escribe antes del arranque y `prestamo` después, con
`tick_id`, `grupo`, `id`, `modo`, `presion`, `cupos` y `ocupadas` de los dos grupos (antes del préstamo).
`resultado` es `confirmed` si la tarea se vio en marcha o terminada, o `unknown`. Un intento sin su
línea `prestamo` no llegó a arrancar o falló el registro. `sombra` escribe sólo `prestamo`, sin
`resultado`, en cada pasada en que habría prestado: la misma tarea puede repetirse. Cuando no se
presta no hay línea ni bloqueo.

**Recuperación operativa de unknown.** Primero mantener `maintenance`, detener
los dos timers/oneshots y tomar el mismo `control.lock`. Inspeccionar una
proyección privada de la fila y de la tarea: generación, id, grupo,
created_at/enqueued_at e inicio; nunca volcar `status --json` ni envs a logs.
Si la ejecución de esa identidad queda probada, conservar `last_confirmed` y
finalizar `confirmed` con boot/CLOCK_BOOTTIME actuales. Si se prueba que no se
envió, o que el cliente ya terminó y no existe posibilidad de efecto tardío,
finalizar `not_sent` con esos relojes. Usar `control.py resolver-admision` bajo mantenimiento: el comando toma
`control.lock`, valida la fila y la evidencia de A (identidad creada/encolada,
generación, grupo Paused, Running/Done e inicio entre reserva y ahora) y finaliza
con CLOCK_BOOTTIME fiable. Si no hay evidencia, sólo
`control.py resolver-admision --sin-efecto` permite cerrar `not_sent`: el operador
certifica que el cliente terminó y que no puede llegar ningún efecto tardío;
ver Queued o estar en otro boot no lo demuestra. El cambio de boot sólo rebasa
reserva/finalización tras esa certificación. Conserva fila, UTC original e
historial; una ejecución confirmada actualiza `last_confirmed`. Exige 60 s
completos desde resolución y rechaza reloj ilegible o retroceso al finalizar.
Registra `admision_resolucion_intento` y `admision_resuelta` sin metadatos de tarea.
Sin evidencia suficiente sigue retenida: no borrarla, restaurar una DB antigua,
vencerla por 60 s ni cambiar la generación para liberarla. La reapertura normal
con presión baja permanece disponible con sus gates.

**Instalación y reversión (operador; no son comandos automáticos del panel).**
En el checkout del desk ejecutar primero
`/usr/bin/python3 -I fleet/pueue-desk/install-desk.py --pid-file <pid_path configurado> --seco`,
y después el mismo comando sin `--seco`. El plan valida la tabla antes de
`engine.view`, sin crear nada. La migración aditiva ocurre bajo mantenimiento,
con timers/oneshots detenidos y `control.lock`; crea sólo si falta y rechaza
corrupción. Conserva policy, recibos y permiso existente, incluso unknown.
Antes de publicar respalda el controlador inmediatamente anterior en
`control.py.pre-sen6417-<UTC con microsegundos>`, además de los respaldos viejos.
Se mantienen los fences DESK-GEN, `--pid-file` configurado, daemon-reload y
MainPID/generación constantes: no se reinicia ni configura pueued. Fallos
conservan mantenimiento. Actualizar después snapshot/validador/panel del rack.

Para revertir, detener timers/oneshots bajo mantenimiento, tomar control.lock y
restaurar ese respaldo fechado y los archivos del rack anteriores. Conservar
SQLite completa, tabla guard_admission y recibos; nunca restaurar una DB
histórica. Recargar unidades si cambiaron y retirar sólo las marcas propias
tras comprobar deseo/generación/cola. El código anterior ignora la tabla extra;
reinstalar esta versión la valida sin reiniciar el permiso. Observar una
admisión real en mantener, su cooldown, y una reapertura con presión baja
natural; no provocar carga ajena. Medir espera por causa y recaída de presión:
los escenarios del sondeo son condicionados, no ahorro medido ni pronóstico.

Ensayo SEN-6417 (sólo remote-run autorizado): `tests/private_trickle.py
--run-private` crea configuración, socket y daemon propios. Usa `shlex.join`
para las tareas sintéticas, comprueba Pueue 4.0.4, `start <id>` con Paused y
exceso de parallel=1, luego admisión en mantener, cooldown y reapertura baja con
la guardia de esta versión. Sólo emite grupos, ids y estados; verifica el PID
de su Popen y su config antes de terminarlo. El ensayo no instala ni demuestra
reducción de espera real. `tests/test_private_trickle.py` valida la integración
del arnés con el contrato A mediante dobles, sin daemon.

Regresión SEN-6487: `tests/test_pause_fence.py` reproduce el cierre protector
con fallo de escritura y reinicio administrado, con y sin presión previa en
SQLite, y comprueba las retenciones manuales y el orden de recuperación.
Mutaciones dirigidas: `/usr/bin/python3 -I fleet/pueue-desk/tests/mutate_pause_fence.py`,
siempre mediante `remote-run` en el host de pruebas.

### Reordenar la Mini y deshacer (U3.6)

El motor comparte `control.lock`, la autoridad y el índice durable `host_actions`
con lugares y horario. No usa `switch`, no retira tareas ni crea ids nuevos.
El desk conserva `reorder=false` hasta U3.7. La Mini conserva también la
capacidad **deshabilitada mientras no se acredite el contrato de clientes**:
el cliente inspeccionado `~/.local/bin/pueue.py:1925` hace `start <id>` durante
una cancelación en fila. No hay una opción JSON, variable de entorno ni botón
para eludir este cierre. El daemon privado de aceptación inyecta el contrato;
no se ejecuta un canario sobre la fila compartida. La única compuerta durable es
`MiniControl.coordinated_reorder = False` en `control.py` («clientes coordinados»).
La unidad posterior del cliente cambiará ese fuente tras acreditar todos sus
escritores; ninguna ruta de producción actual la enciende. Apagada publica
`capabilities.reorder=false`, `capabilities.reason_reorder` y el motivo por grupo. El primer uso real será de
Felix desde el panel después de cerrar esa dependencia y pasar aceptación.

Las pausas y aperturas manuales pasan por `control.py pausar GRUPO --host mini`
y `control.py reanudar GRUPO --host mini`. Los clientes pueden hacer `add`
ordinario, pero no `add --immediate`, `start ID`, pausa/apertura directa de grupo
ni editar prioridades durante una acción. Stock no permite atribuir una pausa
redundante externa. Una pausa manual, por presión, ambigua o retenida al arrancar
impide reordenar y se muestra con su motivo. Una marca `pause-GRUPO.manual`
también lo impide, con el motivo que le da la guardia: `pressure` sólo con los
bytes exactos `pressure\n`, `manual` en otro caso. La recuperación de un
reordenar nunca reabre un grupo con marca; la guardia la retira después de
persistir su propiedad y reabre con sus gates. El instalador legacy también tiene
`start -g`, pero rechaza la autoridad adoptada antes de llegar a ese camino.

La petición `rack-host-control@1` lleva revisión, generación, revisión de
admisión, grupo, `queue_etag`, identidades opacas y la permutación completa de
Queued. El token se calcula en el host con id, creación, grupo, comandos, path,
label, entorno y dependencias; esos campos privados no salen en el recibo.
El destino inicial asigna N..1, omitiendo prioridades que ya coinciden. Antes
conserva el vector exacto, incluidos negativos y empates. Las dependencias
siguen decidiendo qué tareas son elegibles.

La secuencia es intención durable con propietario → `pause --wait` → confirmar
pausa y cotejar fila exacta → intención por edición → helper TOML fijo por id →
verificar identidad/campos/prioridades → reconciliar cuotas → sensores frescos
→ admitir por grupo → recibo durable. Un alta posterior al cotejo conserva su
id y prioridad y queda fuera del plan; invalida Deshacer estricto. No se edita
una tarea con alias expandido, un alias actual aplicable aunque se añadiera
después del add, ni formatos que el helper no reconoce: se devuelve
`edit_unsafe` antes de pausar. El helper reconoce la clave serializada `command`
de Pueue 4.0.4, consume completas las cadenas TOML multilínea y sólo sustituye
el entero de `priority`; no registra el documento ni acepta rutas del navegador.
Usa directorio 0700, plan 0600 y TMPDIR privado. La configuración de conexión
TOML se prepara una vez por acción antes de pause; cada id conserva plan,
TMPDIR, cliente, helper y revocación propios. La compuerta stdin precede incluso
a la lectura del plan, de modo que se escribe una sola vez con PID+nacimiento
antes de liberar el cliente. No hay edición multitabla ni bloqueo por lotes.

Los aliases se leen de la configuración realmente seleccionada por el daemon
U3.5 (archivo estándar, HOME/cwd fijos, sin overrides); no se infieren del config del cliente
de edición. Si falta el config o su mtime/ctime es posterior al nacimiento del daemon, se rechaza. No se cambia silenciosamente a un config de fallback; sólo se aceptan alias_file absolutos o con ~/ del dueño.
Config y aliases también requieren coordinación bajo `control.lock`; formatos
YAML ambiguos o escapes no acreditados fallan cerrados. El helper decodifica
command/path/label del TOML recibido y compara su huella opaca y prioridad
previa con el plan **antes** de escribir; preserva todos los demás bytes.
Antes de escribir el TOML, el helper consulta el socket fijo y exige Locked con
previous_status Queued, grupo Paused, prioridad e identidad esperadas y el mismo
inicio de kernel del daemon y cliente. Revalida la revocación antes del efecto.

El mismo recuperador de `control.py` atiende acciones desde la guardia existente
`local.pao.pueue-mini.guard` (60 s) y desde `preparar`; no se agrega job ni bucle.
El preparador resuelve Locked propio antes del restore stock, con identidad,
previous_status Queued y ausencia de log. Stashed ajeno y tareas terminales no
se reviven. Si alguien omite el preparador y stock ya convirtió Locked a
Stashed, la recuperación online retiene el grupo: no puede distinguir esa
conversión de una cancelación externa. El arranque normal U3.5 resuelve el
Locked atribuible antes de esa pérdida de información.
Si queda un cliente/editor vivo, se revoca su plan y sólo se señala
un PID cuyo inicio de kernel coincide (microsegundos Darwin, boot/ticks Linux).
No se inicia otra edición hasta confirmar su salida. `enqueue ID` se limita al
id anotado y se persiste con edit, apertura o repetición de nuestra propia pausa.
Cuando enqueue cambia su fecha, el diario conserva el enlace entre la fecha
anterior y la nueva; el snapshot mantiene la edad visual sólo si coinciden la
identidad opaca y la fecha de reparación actual, sin trasladarla a un id nuevo.
La incertidumbre conserva el grupo cerrado y muestra «En pausa recuperando…»
y el action_id propietario. Los switches de acciones nuevas no abandonan una
acción aceptada; consultas y ensayos no recuperan ni escriben. El índice de
id/digest/resultado no se poda.

Deshacer usa otro action_id, el recibo anterior y el estado actual completo;
restaura las prioridades anteriores exactas. La ventana del host es 60 s.
Cambios de conjunto, identidad, estado, prioridades, revisión o generación, o
vencimiento, devuelven `undo_conflict` sin efectos: «La fila cambió; no se puede
deshacer». Una tarea que empezó al abrir el grupo puede invalidarlo enseguida.
Si sube la presión durante el reordenado, el orden queda aplicado y la pausa
pasa a la guardia; no se abre sólo porque la pausa empezó siendo nuestra.
En la banda de histéresis (`mantener`), se restaura el estado Running anterior
con las dos muestras frescas de admisión; sólo `pausar` transfiere la pausa a
la guardia. Una pausa manual o de otro propietario sigue cerrada.

Los límites de entrada son 64 pendientes y 16 KiB. La fase normal pausada
usa 6 s (constante `reorder_budget`) y cada RPC de reorder ≤1 s y el tiempo restante de su fase,
incluidas lecturas, reparación y reconciliación. Una recuperación tiene su
propio presupuesto acotado y puede continuar en otro tick; el vencimiento no
es un recibo terminal de aborto. El ámbito se restaura al salir: las lecturas
ordinarias de guardia mantienen su espera histórica sin timeout global.

El arnés `tests/private_reorder.py` nombra los intervalos con precisión:
`acceptance_to_pause_seconds` empieza después del commit de prepared;
`pause_start_envelope_seconds` va de antes de enviar pause a después de la RPC
start, **no mide los instantes internos exactos del daemon**. Separa
verificación, admisión, recibo y handle completo. Si no hubo start conserva
`retained_close_observed_seconds`; no publica ese cierre retenido como pausa
normal completada. Registra por edición lecturas status, arranque del cliente,
arranque/status/escritura del helper, CLI, diario y total (varios son intervalos
anidados, no sumandos independientes). `helper_start` va de la creación del
plan a la entrada del helper, incluyendo arranque de cliente/CLI/puerta;
no aísla sólo el intérprete. Cada escenario emite sus métricas
parciales antes de comprobar éxito y el siguiente sigue aunque falle el previo.
El diagnóstico del editor conserva `trace-controller.json`, `trace-client.json`
y `trace-helper.json` dentro del directorio privado de cada edición: sólo fases
fijas y tiempos de `CLOCK_MONOTONIC`, compartidos también en Python 3.9.
Separa Popen, identidad, escritura del plan, commit de client_ready, puerta,
imports y comprobaciones del helper. La creación del helper se obtiene de
`proc_pid_rusage` y se convierte desde `mach_absolute_time` con el reloj del kernel,
sin usar la hora civil como cronómetro. En el arnés privado, un observador del
CLI estándar reduce su salida de diagnóstico en memoria a tres marcas:
EditRequest, respuesta Edit y preparación del spawn; descarta el resto y no
guarda documentos, comandos ni entornos. Esas tres marcas tienen la demora de
observación del lector, no precisión de syscall. No se modifica el binario ni
se agrega un listener. Las marcas se publican atómicamente sin fsync dentro del
observador; no son autoridad y no deben retrasar la lectura del siguiente evento.
`--only diagnostic` repite reorder/undo con ids nuevos y
los mismos límites de 1 s y 6 s; una recuperación no convierte un fallo en PASS.
Cliente y editor arrancan con el ejecutable del controlador (`sys.executable`),
`-I -S`: se conserva el aislamiento y sólo se carga biblioteca estándar, sin el
launcher adicional de `/usr/bin/python3` ni inicialización de `site`. La rama
del cliente omite `pathlib`, el import del escáner regex, `hashlib` y `subprocess`;
valida plan y directorio con las mismas operaciones de `os` y `stat`. La puerta
sigue cerrada hasta persistir PID/inicio, plan y client_ready; no se omiten las
comprobaciones de identidad, revocación, deadline ni Locked del helper.
La admisión privada usa sensores bajos sintéticos e incluye el coste del sensor
real; no acredita apertura bajo presión de producción. Conserva la fixture de
1500 Stashed / 9,43 MB y carga load1/load5/load15 de cada medición.

Las cifras anteriores de A, 3,082 s sin historial y 5,382 s con historial, eran
**prepared→start**, no sección pausada exacta; los handles fueron 3,158 y
5,663 s. Su unknown de 64 ocurrió en client_ready de la edición 36 y no guardó
la clase de error: process=None por sí solo no distingue salida no-cero de
timeout. El motor actual conserva fase/clase/rc sin argv, stderr ni documentos.
La admisión calibrada rechaza los planes que no caben antes de pause. Usa
`0,95 + 0,08 × MB + escrituras × (0,90 + 0,08 × MB)` segundos, donde MB son
millones de bytes del snapshot completo serializado en memoria, incluido
historial de otros grupos. No se registra su contenido ni se hace otra RPC.
Se omiten escrituras que ya coinciden; el panel usa el tamaño completo de la
fila como previsión conservadora y comparte estimador con la admisión/undo.
Con unos 6 KB caben cinco escrituras (5,453 s); seis (6,353 s) se rechazan.
Con 9,43 MB caben dos (5,013 s); tres (6,668 s) y cinco (9,976 s) se rechazan.
El coste por edición usa el máximo completo bajo carga, 0,858 s pequeño en el
segundo pre-vuelo, redondeado a 0,90. El máximo completo grande anterior era
0,717 s (corrida 4); el primer pre-vuelo agotó 1 s de editor con historial:
es muestra censurada, no edición completada. Se conserva el margen por tamaño
de 0,08 s/MB, también en la reserva para pausa, lecturas y admisión.
La derivación y los bytes exactos de cada decisión están en la evidencia del
encargo, `evidencia-injerto/calibracion-admision.txt`. La calibración final
sólo estrecha la admisión; conserva las decisiones de los escenarios de la
segunda corrida por sus tamaños registrados. No es una garantía ante toda
carga ni acredita ejecución real de cada número de escrituras admisible.
Los plazos efectivos siguen activos.

La guardia actual tiene cadencia de 60 s; no se promete recuperación ≤10 s ni
un peor caso finito. La capacidad sigue apagada por clientes no coordinados,
independientemente de la estimación temporal y del resultado de aceptación.

Aceptación privada de pre-vuelo (2026-11-16): dos corridas adicionales, sin
instalación y con daemon privado Pueue 4.0.4. La primera agotó el plazo del
editor grande y terminó `aborted` por recuperación; se conserva su FAIL.
La segunda pasó normal/undo, rechazo previo de large, aliases nuevos,
cliente/helper huérfanos, reinicio y rechazo previo de 64. Normal/undo dieron
2,475/1,067 s de envolvente con load1 de 11,17/10,59. Large se rechazó en
0,114 s antes de pause; no corresponde undo de una acción sin efectos.
Los seis cleanup confirmaron daemon salido, cero procesos propios y ningún
LaunchAgent creado en ambas corridas.

Tras la segunda se elevó la base por edición de 0,40 a 0,90 al observar el
máximo completo de 0,858 s. No hubo tercera corrida: se comprobó con los bytes
exactos registrados que esa calibración conserva todas las decisiones de los
escenarios ensayados y sólo estrecha la admisión. La ejecución real cubre cinco
pequeñas y el rechazo de cinco grandes/64; las demás combinaciones son
predicciones. La compuerta sigue apagada. Suites completas y revisión
independiente corresponden al orquestador antes de habilitar producción.

Actualización sin reiniciar `pueued`, a ejecutar sólo en la Mini adoptada:

```sh
/usr/bin/python3 -I fleet/pueue-desk/install-reorder.py --seco
/usr/bin/python3 -I fleet/pueue-desk/install-reorder.py
```

El ensayo valida configuración, autoridad, generación, cuotas e intenciones
antes de cualquier copia. La publicación conserva `control.py.u36-before`,
publica el helper y después el controlador bajo el mismo candado. No releva
Brew, no toca LaunchAgents y no cambia cuotas ni modo. La UI/canal del rack se
actualizan con su procedimiento existente; el daemon Pueue sigue vivo. No se
ha ejecutado esta instalación como parte del encargo.

Para revertir: `install-reorder.py --retirar --seco`, después
`install-reorder.py --retirar`. Si hay acciones pendientes se rechaza la
reversión: primero recuperarlas con la versión que las entiende. Se conserva
el helper inerte, los recibos y la autoridad. Restaurar además la UI del rack
con la versión anterior si se revierte su publicación.

## Sombra del carril rápido

`shadow.py` funciona fuera del controlador. Sólo devuelve recomendaciones en
memoria o JSON por salida estándar. No instala nada ni inicia, interrumpe o
cambia prioridades de tareas.

Para observar, crea una `Queue(host, slots)` por host y generación de la cola
`rapidas`. Conserva versión, configuración y eventos desde el origen. Repite
`apply(secuencia, instante_ms, tipo, valor)` en orden, desde cero, con tiempos
no decrecientes y desempate estable por secuencia. Un duplicado idéntico no
tiene efecto. Ante un hueco o conflicto, descarta el consejo, conserva el
orden del servicio y reconstruye desde un registro completo. No mezcles
eventos de un ensayo con observaciones.

- `add` recibe un `Job` de identidad única. El lector aporta prioridad entera,
  dependencias por ID y recursos exclusivos por nombre. Usa `ready=False`
  mientras falte confirmar el estado Queued, la disponibilidad o cualquier
  condición externa. `ready` recibe (ID, disponible). Disponibilidad y éxito
  exigen booleanos explícitos, incluso en eventos repetidos.
- `pause` recibe un booleano y `limit` el máximo concurrente por presión
  (cero cierra la admisión). Inicializa ambos antes de consultar.
- `start` recibe el ID realmente iniciado y `finish` recibe (ID, éxito).
  Cada final aporta la duración ocupada, incluso si falla. Sólo el éxito
  desbloquea dependientes. El lector debe incluir los titulares de recursos
  o reflejar conflictos externos en la disponibilidad.
- `plan()` propone IDs para plazas libres, reservando recursos dentro de esa
  propuesta. Sólo los eventos observados avanzan el estado. El consumidor
  serializa eventos y consultas y vuelve a consultar ante cada cambio.

Se respeta prioridad descendente, con desempate por ID salvo en prioridad
cero. Se rechaza un host desconocido. Repositorio o etiqueta ausentes,
en blanco, `-` o `?` impiden aprender y predecir. Se conserva la identidad
exacta de los demás valores. Toda estimación se congela al llegar.

En `A` (predeterminado) la clase es breve si los últimos tres finales
estrictamente anteriores de idénticos host, repositorio y etiqueta no vacíos
duraron cada uno menos de 30 s. Un final mayor o igual reinicia la racha.
Cada cuatro inicios ordinarios, tres prefieren breves y el cuarto al resto,
por llegada e ID, aprovechando siempre la otra fila si hace falta. Con k
anteriores del resto, incluidas las bloqueadas, la espera hasta iniciar
es como máximo 4(k+1) despachos ordinarios si la tarea permanece elegible
y se siguen las decisiones. Sin elegibilidad continua o ante prioridades
superiores no hay garantía de tiempo.

En `Queue(host, slots, "B")` se toman hasta cinco finales estrictamente
anteriores de la misma identidad. Con al menos tres, la estimación es la
mediana más la desviación absoluta mediana. Menos de 30 s cuenta como breve.
Un final de al menos 30 s que supere el doble de su estimación inicia una
nueva serie con ese dato. Sin suficientes muestras se ordena después de
las estimadas, sin usar datos de otras pruebas del repositorio.

B elige la menor estimación por plaza, desempatando por llegada e ID.
Cada elegible ordinaria adelantada acumula un turno de protección. Tras
tres adelantamientos, ella y las anteriores son las únicas candidatas
ordinarias mientras sea elegible. Con k anteriores pendientes, incluso
bloqueadas, hay a lo sumo k+4 despachos ordinarios durante su elegibilidad,
incluido el propio, si se siguen las decisiones. Al reconstruir se cuentan
los inicios reales. Una recomendación por sí sola no consume turnos.

Para comparar sin servicio, ejecuta desde la raíz del repositorio

```sh
python3 -I fleet/pueue-desk/shadow.py < muestra.tsv > informe.json
```

El TSV usa las columnas de `read_rows`, hora local ISO sin zona, segundos
con precisión de milisegundos y cero dependencias. Por host, `observed`
reconstruye inicios con la espera registrada, `base` simula prioridad e ID
y se comparan la cuota de `A` y los adelantamientos limitados de `B`.
Las simulaciones parten vacías con tres plazas,
sin pausas ni restricciones adicionales. Cada una aprende de sus propios
finales. La duración sólo programa el final tras seleccionar. A igual hora
se procesan altas, finales e inicios por ID dentro de cada tipo antes de
volver a planificar.

El informe agrupa por host, repositorio, duración real (cortes de 30 y
240 s) y clase prevista en cada serie. Los percentiles usan rango superior.
Los desplazamientos, factor y objetivo de p95 dividido entre 100 usan la
base simulada para los mismos IDs. Un cociente indefinido es null.
`after_drift` cuenta solicitudes tras romper una racha breve (en B, tras
reiniciar la serie), hasta otro final. La serie observada y la base usan
el predictor de A sólo para informar. `missing_repo` agrupa ausencias
sólo para estadísticas. `contested_rest / contested` mide la cuota efectiva cuando ambas
filas tienen candidatos. Los turnos incluyen el propio despacho. Para
observaciones son aproximaciones bajo los mismos supuestos de elegibilidad.
La ocupación divide trabajo por plazas nominales desde la primera llegada
hasta el último final de las tres series, con drenaje completo. La muestra
no permite inferir capacidad efectiva, presión, pausas, trabajo previo,
estabilidad de etiquetas ni bloqueos reales. La simulación por sí sola
no acredita una mejora en producción.
