# Vigilante externo de Pueue

Libera lugares retenidos por tareas manuales colgadas en la Mini y el desk.
Sólo corta tareas `Running`. No corta tareas con lanzador ni tareas DUDOSAS.
En el desk también cierra las corridas de `remote-run` cuyo lanzador murió.
No toca pausas, cuotas, la guardia de carga, rack ni el daemon `pueued`.
No cubre procesos que corren fuera de Pueue.

## Identidad y límites

Reconoce tres reglas, desde los campos de la cola y sin abrir archivos:

- Bodega: etiqueta exacta `apotheca-remote-run`.
- Hasito/remote-run: ruta `~/remote-run/runs/AAAAMMDD-HHMMSS-hex6`.
- Jale: comando exacto `exec bash ~/.local/state/jale/pueue/job-XXXXXXXX/task.sh`,
  con ruta absoluta al home y ocho caracteres alfanuméricos.

La franja DUDOSA protege formas parecidas. Incluye rutas bajo
`~/remote-run/runs/` con otro nombre, comandos que contienen
`/remote-run/runs/` o `pueue.py exec`, comandos `exec bash …/job-*/task.sh`
con otro padre y etiquetas que contienen `remote-run`. Se cuentan en la
bitácora. Una persona debe revisarlas. Todo lo demás es MANUAL.

| Grupo | Tope en minutos |
| --- | ---: |
| rapidas | 10 |
| suites, caja, hasito, otros, jale | 45 |
| pesadas | 150 |
| default y cualquier otro | 45 |

Los topes y el silencio copian `TOPES_MIN` de los lanzadores U10: Bodega
`scripts/remote-run-pueue.py`, Hasito `scripts/mini/pueue.py` y Jale
`scripts/test-hosts/run-suite.sh`. Si cambian allí, se cambian aquí.

El silencio permitido es 15 minutos. La etiqueta puede reemplazar ambos
límites al encolar una tarea manual:

```sh
pueue add -g pesadas --label 'restaurar tope=120 silencio=40' -- bash restaurar.sh
```

Cada declaración debe ser una palabra `tope=N` o `silencio=N`, con N de
1 a 150. Puede bajar el límite. En `rapidas`, el tope nunca pasa de 10.
Una declaración repetida, mal formada o fuera de rango se ignora para ese
límite. Se conserva el valor del grupo y se registra un `aviso`.
Las corridas de más de 150 minutos deben usar un lanzador.

## Reloj y corte

Cada minuto lee `pueue status --json` y sólo hace `stat` del log de Pueue.
El tiempo corre desde `max(start, reanudado_en)`. El silencio corre desde
el más reciente entre esa base y el `mtime` del log. Sin log sólo aplica
el tope. Sin inicio válido, o con inicio más de 60 s futuro, registra
`indeterminada` y no corta.

`pulso.json` guarda `ultima` y `reanudado_en`. Si falta, está corrupto,
el reloj retrocede o pasan más de 180 s entre lecturas, registra `hueco`
y abre una ventana completa nueva. La primera pasada también lo hace.
No hay estado por tarea. El candado `pasada.lock` impide pasadas cruzadas;
una segunda registra `omitida` y sale con 0.

En modo `informe`, registra `cortaria` y no envía señales ni añade marcas.
En modo `cortar`, relee la cola. Exige el mismo `id|created_at|start`,
estado `Running` y clase MANUAL antes de cada señal. Envía
`pueue kill -s SIGTERM ID`, sondea durante 20 s y después usa
`pueue kill ID`. Espera hasta 10 s más. Si persiste, registra `persiste`
y lo reintenta en la siguiente pasada. Una identidad, clase o estado
distintos producen `cambio` y detienen el corte.

Sólo después de observar `Done` de esa huella añade al log:

```text
PAO_VIGILANTE_CORTE motivo=tope limite_min=45.0 grupo=jale transcurrido_min=46.0 sin_salida_min=0.0
```

La marca queda visible con `pueue log ID`. Si no puede escribirla, registra
el error sin anular el corte. Nunca escribe en un log de una tarea viva.

## Cierre de corridas sin lanzador

Si el desk se reinicia, muere el `runner.sh` de cada corrida de `remote-run`.
La tarea termina en Pueue, pero nadie publica su `exit` ni suelta la reserva
de su espejo. `remote-run status` deduce el código; quien lee el archivo
`exit` no lo encuentra.

Cada pasada ejecuta, en la carpeta de esa corrida y con sus propios
programas, las dos órdenes que el runner no alcanzó: `pueue.py publish` y,
si sale con 0, `reserva.py release`. `publish` decide el código y no escribe
nada mientras no pueda acreditarlo. `release` sólo retira la reserva si sigue
siendo de esa corrida. El vigilante nunca escribe `exit` por su cuenta.

Actúa sólo si se cumple todo esto:

- La tarea está en `Done` desde hace menos de 3 días.
- Ninguna otra tarea de la misma corrida sigue pendiente o viva.
- No existe `exit`.
- El proceso con el pid y la hora de arranque guardados en `pid` ya no
  existe. Si ese archivo falta o no se puede leer, no toca la corrida.

Registra `cierre` con el código y, en `release_ok`, si `release` salió con 0.
También sale con 0 cuando el espejo ya es de otra corrida y lo deja como está.
Si `publish` aún no puede dar un código, registra `cierre_pendiente` una vez
y reintenta después.
En `informe` sólo registra `cerraria`, también una vez por corrida.
Una pasada empieza por las más recientes y deja de abrir cierres a los 60 s.
La siguiente continúa después de la última intentada, que guarda en
`cierres.json`, para que las que agotan su tiempo no frenen a las demás.

La Mini queda fuera: allí el runner reserva y suelta el espejo sin
`reserva.py`, y su `pid` no lleva hora de arranque.

La bitácora JSONL UTC está en
`~/.local/state/pao/pueue-vigilante/vigilante.log`. Rota a `.1` al alcanzar
1 MiB. Guarda huella, grupo, etiqueta, ruta, programa, motivo y medidas.
No copia el comando completo ni el entorno. `fin_corte` indica
`terminada`, `forzada`, `persiste` o `cambio`. `pasada` sólo se registra
si hubo tareas manuales, DUDOSAS o ilegibles. `bitacora.lock` serializa
las escrituras y la rotación, incluidas las pasadas omitidas.

## Instalación desde la MacBook

Hay una sola entrada para ambos hosts. Usa sólo biblioteca estándar y
envía una carga autónoma con `FILES` por
`ssh -o BatchMode=yes -o ControlPath=none HOST /usr/bin/python3 -I -`.
No requiere checkout remoto. No instala Pueue.

Desde la raíz de PAO, comprobar el plan y el censo sin escribir:

```sh
python3 -I fleet/pueue-vigilante/instalar.py instalar --host mini --modo informe --seco
python3 -I fleet/pueue-vigilante/instalar.py instalar --host desk --modo informe --seco
```

El ensayo sí contacta el host. Hace las comprobaciones previas y muestra
los conteos por clase y regla. No carga unidades ni escribe estado.
`instalar` sin `--modo` sale con 2.

Instalar en informe:

```sh
python3 -I fleet/pueue-vigilante/instalar.py instalar --host mini --modo informe
python3 -I fleet/pueue-vigilante/instalar.py instalar --host desk --modo informe
```

Antes de escribir exige el daemon activo y una cola válida sin tareas
ilegibles. La Mini comprueba `launchctl print gui/$UID/sh.brew.pueue` y
usa `/opt/homebrew/bin/pueue`. El desk comprueba `pueued.service` y usa
`~/.local/bin/pueue`. Los respaldos `.bak-<sello>` comparten sello.
Reinstalar sin cambios no crea otro respaldo. La escritura es atómica.

El código queda en `~/.local/lib/pao-pueue-vigilante/vigilante.py`.
El estado queda en `~/.local/state/pao/pueue-vigilante/` en ambos hosts.
La Mini usa `local.pao.pueue-vigilante.plist`, con `StartInterval 60`.
Sus salidas van a `launchd.out.log` y `launchd.err.log` en el estado.
El desk usa un servicio de usuario `oneshot` y un timer de 60 s.
El servicio tiene `After=pueued.service`, sin `Requires=`.

## Arranque y humo supervisado

Instalar primero en `informe`. Hacer el humo en cada host, con su binario
de Pueue. Estos comandos son pasos de operación; no forman parte del test.
La guardia de carga de la Mini pausa `default`, `suites` y `rapidas` cuando
sube la carga. Encolar el humo en un grupo que esté corriendo, sin reanudar
la pausa. Antes de esperar, comprobar con `pueue status` que la tarea pasó
a `Running`: los minutos cuentan desde su inicio, no desde que entró en
cola. Si sigue `Queued`, el humo queda pendiente hasta que la guardia
reanude el grupo.

```sh
pueue add -g default --label 'pao-humo tope=1' -- sleep 600
```

A los 2 o 3 minutos de su inicio debe aparecer `cortaria`. Cancelar esa
tarea a mano.
Revisar el censo, las tareas DUDOSAS y las filas `cortaria` y `hueco`.
Para leer el censo desde el propio host:

```sh
# Mini
/usr/bin/python3 -I ~/.local/lib/pao-pueue-vigilante/vigilante.py censo --host mini --pueue /opt/homebrew/bin/pueue
# Desk
/usr/bin/python3 -I ~/.local/lib/pao-pueue-vigilante/vigilante.py censo --host desk --pueue ~/.local/bin/pueue
```

Con la revisión resuelta, pasar a cortar y repetir el humo:

```sh
python3 -I fleet/pueue-vigilante/instalar.py instalar --host mini --modo cortar
python3 -I fleet/pueue-vigilante/instalar.py instalar --host desk --modo cortar
```

En cada host, encolar primero el caso que ignora SIGTERM. Pueue une con
espacios los argumentos que siguen a `--` y ejecuta el resultado con
`sh -c`, así que una orden con comillas va como una sola cadena:

```sh
pueue add -g default --label 'pao-humo tope=1' -- 'trap "" TERM; sleep 600'
```

Se espera `fin_corte` con `desenlace=forzada`, la marca al final del log
y ningún proceso de ese humo vivo. Identificar el PID y sus hijos antes
del humo; no terminar procesos ajenos por nombre. Repetir con `sleep 600`
sin trap y comprobar `desenlace=terminada`.

En Pueue 4.0.4, `pueue kill -s SIGTERM` llega a toda la cadena de la
tarea, no sólo al proceso que lanza el daemon. Se midió en el desk y en la
Mini con un `sh` que ignora TERM y lanza un `python3` que restaura la
acción por omisión. En los dos hosts, el log mostró `rc_py=143` y la tarea
terminó `forzada`. Para repetir la medición:

```sh
pueue add -g default --label 'pao-humo-alcance tope=1' -- 'trap "" TERM; /usr/bin/python3 -c "import signal,time; signal.signal(signal.SIGTERM, signal.SIG_DFL); time.sleep(600)"; echo "rc_py=$?"; sleep 600'
```

`pueue edit` sólo edita tareas `Stashed` o `Queued`, así que la etiqueta
de una tarea viva no cambia. El desk escribe nueve decimales en las marcas
de tiempo de Pueue y la Mini seis. El parser acepta `Z`, offsets y de uno
a nueve decimales. CI imprime la versión del Python de Apple antes de
ejecutar la suite con él. No se fija una espera de 24 h.

## Volver y retirar

Desde la MacBook, elegir el host. Ambos admiten `--seco`:

```sh
python3 -I fleet/pueue-vigilante/instalar.py volver --host mini --seco
python3 -I fleet/pueue-vigilante/instalar.py volver --host mini
python3 -I fleet/pueue-vigilante/instalar.py retirar --host desk --seco
python3 -I fleet/pueue-vigilante/instalar.py retirar --host desk
```

`volver` restaura el juego completo de respaldos más reciente y recarga.
Antes copia los archivos que reemplaza a `.antes-volver-<sello>`.
Rechaza juegos incompletos. `retirar` detiene sólo el trabajo del vigilante
y renombra el código y las unidades a `.retirado-<sello>`. Conserva el
pulso, los candados y la bitácora. Repetir el retiro no cambia archivos.
Si una carga falla después de escribir, revisar la salida y reinstalar o
volver; no se modifica ni reinicia el daemon de Pueue.

## Pruebas dirigidas

Sólo en el desk o la Mini. Usan dobles privados y no el daemon real.
La suite inyecta gracia de 0,2 s y reloj. Debe tardar menos de dos minutos.
Desde la raíz del repo:

```sh
# Desk
python3 -I -m unittest discover -s fleet/pueue-vigilante/tests -v
# Mini
/usr/bin/python3 -I -m unittest discover -s fleet/pueue-vigilante/tests -v
```

Para la RED, `PAO_VIGILANTE_SOURCE` puede apuntar al directorio del
esqueleto con los dos módulos. El fake y las unidades siguen saliendo del
checkout de las pruebas. La paridad sólo carga `fleet/rack/snapshot.py`
por ruta, con `importlib`, y comprueba que toda tarea que rack reconoce
queda fuera de MANUAL. `test_readme_humo.py` lee los bloques `sh` de este
README y falla si una orden de `pueue add` con sintaxis de shell llega
partida en varios argumentos.
