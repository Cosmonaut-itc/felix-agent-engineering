# Vigilante de memoria de git

Una búsqueda paralela sobre muchos commits puede agotar la memoria. Este
LaunchAgent de macOS cierra, cada 3 s, todo proceso del usuario cuyo ejecutable
se llame `git` y pase de 6 GB. Es la segunda barrera: la primera es el hook
[`git-grep-guard`](../../skills/felix-mode/scripts/git-grep-guard), que sólo ve
los comandos que lanza Claude Code.

- Mide la huella física (`ri_phys_footprint`), que incluye la memoria
  comprimida. RSS no la cuenta.
- Mira el ejecutable, no los argumentos: `git-lfs`, `gitk` o un programa con
  «git» en sus argumentos no cuentan.
- Envía SIGTERM y, si a los 2 s sigue vivo, SIGKILL. Antes de cada señal
  comprueba que la hora de inicio y el ejecutable son los mismos.
- Cierra cualquier operación de git, no sólo `grep`. Un `gc` o un `clone` que
  pase del tope también se corta.
- El tope es por proceso. Varios `git` por debajo de él pueden sumar más que la
  memoria del equipo.

## Instalar

Requiere `/usr/bin/python3`, que viene con las Command Line Tools.

```sh
fleet/git-memoria/instalar.sh
```

Acepta `--umbral-gb N` (1 GB = 1024³ bytes), `--intervalo S` y `--seco`, que
anota sin cerrar. Cada instalación fija las opciones que recibe: sin ninguna,
vuelve a los valores por defecto. Repetirla sin cambios no reinicia el
servicio. El programa es una copia, así que después de actualizar el
repositorio hay que volver a instalar.

## Comprobar

```sh
launchctl print gui/$(id -u)/local.pao.git-memoria | grep -E 'state|pid'
cat ~/.local/state/pao/git-memoria/cierres.log
# Un ciclo sin cerrar nada, con un tope bajo: lista los git de más de 10 MB.
/usr/bin/python3 -I fleet/git-memoria/vigilante.py --una-vez --seco --umbral-gb 0.01
```

El registro tiene una línea por cierre, con hora, pid, memoria y los primeros
160 caracteres de los argumentos. Un ciclo normal no escribe nada.

Cada ciclo cuesta unos 5 ms de CPU con 1700 procesos del usuario, cerca del
0.15 % de un núcleo, y el vigilante ocupa unos 15 MB.

## Deshacer

```sh
fleet/git-memoria/instalar.sh --desinstalar
```

Quita el servicio y el programa. Conserva el registro.

## Pruebas

```sh
/usr/bin/python3 -I -m unittest discover -s fleet/git-memoria/tests -v
```

Las pruebas que envían señales sólo miran sus propios hijos, de 40 MB cada uno.
