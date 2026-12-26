# Aviso de disco de la Mini y del desk

Manda un mensaje a un hilo de T3 Code cuando a la Mini le quedan menos de 20 GiB libres. No mide el disco ni borra nada: lee cada minuto la medición que publica [mini-vigilante](../mini-vigilante/README.md).

- **Cuándo avisa:** con dos mediciones seguidas por debajo de 20 GiB. Una medición repetida cuenta una vez. Una inválida o vencida corta la racha.
- **Cuántas veces:** una por episodio. El episodio termina al llegar a 25 GiB; si después vuelve a bajar, avisa otra vez.
- **A quién:** al primer hilo de la lista que no tenga turno en curso ni preguntas abiertas. Si está ocupado, reintenta cada minuto; a los 30 minutos prueba también el siguiente. El envío es el de [la guardia del tren](../../../fleet/tren/aviso_t3.py), que lee el hilo justo antes de enviar y no repite un aviso sin confirmar. Si el hilo abre una pregunta en los segundos entre esa lectura y el envío, el aviso la contesta; el registro lo dice.

## Configuración

`~/.config/pao/aviso-disco.json`, fuera del repositorio:

```json
{"hilos_t3": ["<hilo principal>", "<hilo de respaldo>"]}
```

### Discos del desk

Con `desk` en ese mismo archivo, también vigila los discos que se nombren. Sin esa clave, sólo la Mini.

```json
{"hilos_t3": ["<hilo>"], "desk": {"host": "<alias de ssh>", "discos": {"C:": "/mnt/c", "F:": "/mnt/f"}}}
```

- Los lee por ssh con `df` cada 10 minutos, o cada minuto si hay un aviso sin entregar.
- Cada disco avisa por su cuenta con dos lecturas seguidas por debajo de 40 GiB, y se rearma al llegar a 50 GiB.
- Si el desk no contesta, lo escribe en el registro, sale con 2 y **no manda aviso al hilo**. La Mini se revisa igual.

## Instalar

En la Mini, desde un worktree aparte en el commit fusionado. No uses el checkout `~/.local/share/personal-agent-orchestration`: es el programa que ejecuta el tren.

```sh
scripts/hosts/aviso-disco/instalar.sh
scripts/hosts/aviso-disco/instalar.sh --retirar
```

Instala el LaunchAgent `com.cosmonaut.pao-aviso-disco`. Retirarlo conserva la configuración, el estado y el registro.

## Comprobar

```sh
/usr/bin/python3 -IB ~/.local/lib/pao-aviso-disco/aviso_disco.py --seco
```

Imprime el espacio libre y el estado que resultaría, sin enviar ni guardar. El registro está en `~/Library/Logs/pao-aviso-disco.log`.

Si la medición falta, no trae el espacio libre o tiene más de 5 minutos, sale con 2 y lo escribe en el registro. **En ese caso no manda ningún aviso al hilo**: si `mini-vigilante` se detiene, este aviso también queda mudo.

## Pruebas

```sh
/usr/bin/python3 -m unittest discover -s scripts/hosts/aviso-disco/tests -v
```

Corren en un HOME temporal, con un CLI de T3 y un `launchctl` falsos.
