# Limpiezas horarias del desk

Tres limpiezas que corren solas con timers de usuario de systemd.

| Guion | Minuto | Qué borra |
|---|---|---|
| `limpieza-remote-run.sh` | :05 | Copias de `~/remote-run/work` con más de 6 h sin cambios |
| `temporales-android.sh` | :05, antes que la anterior | Archivos `TMP*.qcow2` que el emulador de Android deja en Windows, con más de 6 h sin cambios |
| `limpieza-docker.sh` | :35 | Contenedores detenidos con más de 2 h |

- **Copias:** conserva las de tareas pendientes en Pueue, las de corridas de los últimos 3 días sin `exit` y las que son la carpeta de un proceso vivo. Si Pueue no responde, no borra nada.
- **Ritmo:** borra las copias en tandas de 500 archivos con 0.2 s de pausa, para no frenar el disco a las pruebas que corren al lado. Por lo mismo, los contenedores van media hora después.
- **Android:** sólo mira los archivos directos de `%LOCALAPPDATA%\Temp\AndroidEmulator`. Abre cada uno en exclusiva y lo borra con ese mismo descriptor. Si otro programa lo tiene abierto, se lo salta.

## Instalar

En el desk, desde un checkout en un commit que ya esté en `main`:

```sh
scripts/hosts/limpieza-desk/instalar.sh
```

Los archivos que reemplaza quedan en `~/.local/state/pao/limpieza-desk/anterior-<fecha>/`. Para volver atrás, cópialos a `~/.local/bin` y `~/.config/systemd/user`, y corre `systemctl --user daemon-reload` y `systemctl --user restart` con los dos timers.

## Apagar

```sh
touch ~/.local/state/pao/limpieza-desk/android.off                 # sólo Android
systemctl --user disable --now limpieza-remote-run.timer           # copias y Android
systemctl --user disable --now limpieza-docker.timer               # contenedores
```

## Comprobar

```sh
MODO=ensayo ~/.local/bin/limpieza-remote-run.sh   # cuenta las copias, sin borrar
tail ~/.local/state/limpieza-remote-run.log       # copias y Android
tail ~/.local/state/limpieza-docker/limpieza.log  # contenedores
```

## Pruebas

```sh
python3 -I -m unittest discover -s scripts/hosts/limpieza-desk/tests -v
```

Las copias y el lanzador se prueban en Linux, el borrado de Android en Windows y el instalador en Linux y macOS.
