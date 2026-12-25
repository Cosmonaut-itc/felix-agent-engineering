# Temporales de la Mini e imágenes viejas del desk

Dos limpiezas independientes, cada una con su instalador y su interruptor.

## Temporales (Mini, cada hora)

`temporales.py` borra entradas de primer nivel de `/private/tmp` del propio
usuario (archivos y carpetas) que llevan 24 h sin ningún cambio dentro
(`mtime` o `ctime`). Si las nombra como `/tmp/<nombre>` un hilo abierto de
T3 Code o un archivo de encargo, aguantan 72 h.

Nunca borra:

- algo abierto por un proceso, nombrado en la orden de uno o montado en un
  contenedor en marcha;
- un worktree de otro repositorio, un clon con otras copias, cambios sin
  guardar, commits o stashes que su origen no tiene, o un origen local que
  también es temporal o ya no existe;
- copias de nuestros repositorios con algo que Git no tiene. Una entrada es
  copia nuestra si trae un archivo con la ruta de uno nuestro o con el mismo
  contenido (más de 200 bytes); entonces la protege cualquier archivo que
  ningún clon tenga, sea código o no, y también los de más de 10 MiB, que no
  se comparan. No cuentan los vacíos ni `node_modules` y `__pycache__`. Los
  repositorios son los clones que encuentre en las carpetas de `CLONES`;
- lo que contenga archivos cuyo nombre parezca de llave o contraseña (`.env`,
  `.pem`, `auth.json`, tokens, cookies y similares), también cuando Git ya
  tiene ese archivo. Ese caso lleva su propio motivo, `posible llave que Git
  ya tiene`, para saber cuánto suma;
- nombres con espacios, acentos u otros signos fuera de `A-Za-z0-9._@+-`, o
  con punto final: no los sabría buscar en hilos, encargos y procesos;
- entradas que no son archivo ni carpeta (enlaces, sockets), lo de otro dueño
  y lo que tenga otro volumen montado dentro;
- nombres ocultos, `claude-*`, `com.apple*` y los patrones de
  `protegidos.txt`.

Lo que no puede saber: si una carpeta sin `.git` es la copia de un repositorio
que no tiene clon en esas carpetas, no hay con qué compararla y se trata como
cualquier temporal. Para conservarla más de 72 h, ponla en `protegidos.txt`.

Si no puede leer hilos, encargos, procesos, contenedores, los clones o
`protegidos.txt`, no borra nada y anota `sin-lectura`. Lo mismo si un
contenedor en marcha monta todo `/tmp`. Con Docker apagado no hay contenedores
y la pasada sigue. Un archivo o una carpeta sueltos sin permiso
de lectura dentro de los encargos no la frenan: se saltan y la línea `pasada`
los cuenta.

Para no estorbar, anota `sin-pasada` y no recorre nada con carga mayor que 20
o si el grupo `suites` de Pueue tiene algo en marcha o en cola; si Pueue no
contesta, `sin-lectura`. Cada pasada, lectura incluida, dura 60 s como mucho,
con prioridad baja de CPU y disco. Al cumplirse deja de mirar, anota cuántas
entradas faltan y la siguiente empieza por ellas. Sólo termina lo que ya
estaba leyendo o borrando en ese momento. Lo leído de hilos y encargos se
guarda, así que la primera lectura puede tomar varias pasadas.

Si lleva 6 h sin una pasada, por el motivo que sea, manda una notificación de
macOS y la repite cada 6 h. No por eso se salta ningún freno.

Estado, en `~/.local/state/pao/temporales/`:

- `protegidos.txt`: obligatorio, un patrón de nombre por línea; `#` comenta.
- `encendido`: sin este archivo sólo ensaya.
- `apagado`: detiene la pasada, también a la mitad.
- `registro.tsv`: hora UTC, acción, GiB, nombre y motivo. `borrada-a-medias`
  es una carpeta que perdió parte de su contenido antes de un error; los GiB
  son los que tenía. `pasada` cierra cada vuelta con cuántas entradas y GiB
  hay por motivo.
- `ultima.tsv`: la última pasada, motivo por entrada, GiB y nombre.

Instalar, en la Mini y desde un commit que ya esté en `origin/main`:

```sh
mkdir -p ~/.local/state/pao/temporales
$EDITOR ~/.local/state/pao/temporales/protegidos.txt
scripts/hosts/temporales/instalar-mini.sh
```

La primera semana es de ensayo: `borraría` se anota una vez por entrada y
`usada-después` marca una propuesta que luego se usó, que habría sido un
borrado indebido. Revisado eso, se enciende con
`touch ~/.local/state/pao/temporales/encendido` y se apaga con
`touch ~/.local/state/pao/temporales/apagado`.

```sh
column -t -s $'\t' ~/.local/state/pao/temporales/registro.tsv | tail -50
grep usada-después ~/.local/state/pao/temporales/registro.tsv
```

Desinstalar:

```sh
launchctl bootout gui/$(id -u)/com.cosmonaut.temporales
rm ~/Library/LaunchAgents/com.cosmonaut.temporales.plist
rm -r ~/.local/share/pao/temporales
```

## Imágenes (desk, una vez al día)

`imagenes.py` borra por ID, de una en una y sin `-f`, sólo imágenes cuyo único
nombre de repositorio es `hasito-tool-origin-p` o `jale-r2-probe`, con más de
7 días desde su creación y su último etiquetado, y que ningún contenedor usa,
ni detenido. Si Docker se niega, la salta y lo anota. Antes de cada borrado
para si `docker ps` tarda más de 5 s o `io some avg10` pasa de 20. No hace
`prune` ni toca volúmenes o contenedores.

Instalar, en el desk y desde un commit que ya esté en `origin/main`:

```sh
scripts/hosts/temporales/instalar-desk.sh
```

El temporizador es de usuario: para que corra sin sesión abierta, la cuenta
necesita `loginctl enable-linger`.

Se apaga con `touch ~/.local/state/pao/imagenes/apagado`. El registro
(`registro.tsv` en esa carpeta: hora UTC, acción, imagen y motivo) se recorta
al pasar de 1 MiB.

Desinstalar:

```sh
systemctl --user disable --now imagenes-viejas.timer
rm ~/.config/systemd/user/imagenes-viejas.{service,timer}
systemctl --user daemon-reload
rm -r ~/.local/share/pao/imagenes
```
