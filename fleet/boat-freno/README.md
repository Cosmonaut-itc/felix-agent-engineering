# Freno de saldo de Boat

Cuando el saldo total de Boat (plan y monedero) llega a un piso, apaga lo que
enciende VM. Lo que ya corre termina: el freno sólo deja de conceder. Python 3.9
y biblioteca estándar.

```sh
boat-freno revisar          # la pasada del LaunchAgent, cada 300 s
boat-freno revisar --seco   # recorre todo y dice qué haría, sin escribir nada
boat-freno estado           # saldo, cuánto falta, cada pieza y el valor que tenía
boat-freno soltar [PIEZA]   # restaura todo o una pieza, con el nombre que da `estado`
```

## Qué corta, en este orden

1. **Gestor de VM de la CI** (`gestor:<archivo>`). Pone `tope` a 0 en todos los
   repos del archivo y no cambia nada más. Antes comprueba, sin llamar a Boat, que
   el gestor instalado lee esa configuración.
2. **Pool** (`pool:<vm>`). Pausa todas las VM que declara `pool.json` en ese momento,
   cada proyecto con una sola orden. Desde entonces el pool contesta `sin_vm`, y el
   lanzador se va a otro host. `boat-pool` apaga las ociosas al pausarlas; las
   que tienen trabajo las apaga su vigía cuando acaban.
3. **Workflows** (`workflow:<repo>/<archivo>`), en el orden de la configuración.
   Los apaga con `gh`.

`guiones_en_main` es para un repo cuya CI lee ese mismo archivo con el gestor de su
propio `main`. El freno descarga ese guion con `gh` y comprueba que también acepta
0. Si no lo acepta, no toca **ninguno** de los topes del archivo: un gestor atrasado
rechaza el archivo entero aunque el 0 sea de otro repo, y sus trabajos fallarían en
vez de quedar en cola. Para cortar los demás repos, pon ese en un archivo aparte.

## Reglas

- Corta con dos lecturas buenas seguidas en el piso o debajo. Un dato ausente o
  inválido no corta. A los 30 min sin una lectura buena, avisa.
- `aviso_horas` es un umbral previo: avisa una vez y no corta.
- Guarda el valor anterior antes de cambiar cada pieza. Si se interrumpe, la
  siguiente pasada termina el corte.
- Un episodio empieza cuando el saldo llega al piso y termina cuando dos lecturas
  seguidas lo confirman otra vez encima. Dentro de un episodio no corta dos veces la
  misma pieza: respeta lo que alguien encienda, lo haya cortado el freno o ya
  estuviera apagado (`ajena` en `estado`). Lo que ya estaba apagado no se reabre.
- Avisa una vez por episodio de cada pieza que respeta y sigue encendida, con su
  nombre, y de cada repo nuevo en el archivo del gestor. Lo que soltaste con
  `boat-freno soltar` no avisa.
- Nunca se suelta solo. Al terminar el episodio, todo lo que esté encendido, con
  `soltar` o por fuera, puede cortarse en el siguiente. Lo que siga apagado conserva
  su valor anterior, también si es sólo un repo del gestor.
- Al soltar, no pisa lo que alguien cambió después del corte, y lo dice.
- Un repo que se abre y se vuelve a cerrar durante el episodio se reabre con `soltar`.
- Si una pieza falla, corta las demás, avisa y reintenta en la siguiente pasada.

`boat-pool reanudar` admite cuatro VM abiertas por proyecto. Si había más, `soltar`
deja en pausa las restantes y sale con 1.

El freno corta la demanda automática. `boat-pool encender` y `pedir --clase preparar`
siguen funcionando sobre una VM en pausa: son órdenes explícitas de una persona o
de un alta.

Los avisos son notificaciones de macOS, una por hecho; cada episodio avisa de nuevo.
Si macOS no entrega una, la siguiente pasada la reintenta. Salen en `estado` hasta
que termina el episodio. `--seco` sale distinto de 0 si algo impediría cortar.

## Instalar

Copia `freno.example.json` a `~/.config/boat-freno/freno.json`, en modo 0600, y pon
tus valores. Ese archivo es privado.

```sh
./instalar.sh               # copia versionada; conserva las anteriores y no arranca nada
boat-freno revisar --seco
./instalar.sh --activar     # exige un --seco limpio y carga el LaunchAgent
```

Con el LaunchAgent ya cargado, `./instalar.sh` corre `revisar --seco` con el código
nuevo y no cambia el enlace si falla.

## Volver atrás

```sh
./instalar.sh --desactivar  # primero, para que ninguna pasada corte de nuevo
boat-freno soltar
```

Para volver a una versión anterior, apunta `~/.local/bin/boat-freno` a la ruta que
`instalar.sh` imprimió como «Anterior». El estado vive en
`~/.local/state/boat-freno`; `diario.json` guarda los valores previos: no lo borres
con piezas cortadas.

## Pruebas

```sh
python3 -IB fleet/boat-freno/tests/test_boat_freno.py
python3 -IB fleet/boat-freno/tests/test_pool_real.py   # contra el `pool.py` real
```
