# Runners de GitHub Actions en la Mini y el desk

La organización SEN-HASO está en el plan gratuito de GitHub: 2,000 minutos al
mes de runners de GitHub para repositorios privados. Los gates rápidos de Jale
corren en Boat, pero dos trabajos no pueden ir ahí: el guard que decide qué
recibe Boat y las unitarias que leen datos excluidos de Boat. Con unos 190
pushes al día, esos dos trabajos agotarían los minutos en menos de una semana.
Los runners de la Mini los corren sin costo.

## Qué instala

`instalar.sh` instala un runner por papel:

| Papel | Trabajo | Etiqueta | Nombre |
|---|---|---|---|
| `guard` | «Política de exportación a Boat» y «Selección de web en sombra» | `jale-guard`, `jale-tren` | `mini-jale-guard` |
| `guard-2` | Los mismos que `guard` | `jale-guard`, `jale-tren` | `mini-jale-guard-2` |
| `tren` | Los trabajos de la Mini de un candidato del tren de merges | `jale-tren` | `mini-jale-tren` |
| `datos` | «Unitarias con datos o recursos excluidos de Boat» | `jale-datos` | `mini-jale-datos` |
| `hasito-noche` | Gate completo nocturno de Hasito sobre `main` | `hasito-noche` | `mini-hasito-noche` |
| `hasito-ci` | CI de los PR de Hasito; hoy ningún workflow lo pide | `hasito-ci` | `mini-hasito-ci` o `desk-hasito-ci` |
| `migraciones` | «Pruebas de migraciones» de Jale, sólo en el desk; hoy ningún workflow lo pide | `jale-migraciones` | `desk-jale-migraciones` |
| `cuenta-salud` | Revisión de salud de la Cuenta SEN, el workflow `salud.yml` de `sen-plataforma` | `cuenta-salud` | `mini-cuenta-salud` |

Cada runner toma un trabajo a la vez y GitHub guarda su fila. Van separados
porque los trabajos de Boat esperan al guard, que tarda segundos: con un solo
runner, el guard haría fila detrás de unitarias de varios minutos.

`guard-2` es un segundo runner con la etiqueta `jale-guard`. GitHub entrega
cada trabajo que pide esa etiqueta al runner que esté libre, así que la fila
del guard se reparte entre los dos sin cambiar ningún workflow. Existe porque
los trabajos del guard de un lote del tren de merges esperaban detrás de los
de los PR: el 2026-11-28 la política de un lote esperó 10.4 min.

`tren` es un runner reservado al tren de merges. Sólo lleva la etiqueta
`jale-tren`, que piden los trabajos de un candidato del tren (ramas `tren/*`).
Los trabajos de los PR piden `jale-guard` o `jale-datos` y nunca lo toman, así
que un candidato no espera detrás de ellos. Con dos runners `jale-guard`, la
política de un lote todavía esperó 69 y 105 s en dos de ocho lotes, y sus
pruebas del guard esperaron hasta 492 s a `jale-datos`.

`guard` y `guard-2` llevan también `jale-tren`: si el runner del tren está
ocupado o caído, GitHub entrega el trabajo del candidato a uno de ellos, como
antes de reservarlo. La etiqueta `jale-tren` debe existir en algún runner
conectado antes de que un workflow la pida; sin ninguno, el trabajo espera en
GitHub y el tren no avanza.

Para los papeles de Jale de la Mini instala:

- El runner oficial `actions/runner` 2.338.2 para macOS arm64, en
  `~/actions-runner-jale-<papel>`. `instalar.sh` fija su sha256 y no extrae un
  paquete que no coincida.
- Un registro de repositorio en `SEN-HASO/Jale`. Los trabajos lo piden con
  `runs-on: [self-hosted, jale-<papel>]`; `guard-2` atiende los de `jale-guard`,
  y los tres de `guard`, `guard-2` y `tren` atienden los de `jale-tren`.
- El LaunchAgent `local.pao.gha-runner-jale-<papel>`, con log en
  `~/Library/Logs/pao-gha-runner-jale-<papel>.log`.

## Instalar

Desde la MacBook, con el checkout de PAO de la Mini al día:

```sh
gh api -X POST repos/SEN-HASO/Jale/actions/runners/registration-token -q .token \
  | ssh mini 'bash ~/.local/share/personal-agent-orchestration/fleet/gha-runner/instalar.sh guard'
```

Repite el comando con `guard-2`, con `tren` y con `datos`. Cada instalación
pide su propio token.

El token de registro dura una hora y viaja por stdin. `instalar.sh` se lo pasa
a `config.sh` por entorno, nunca por argumentos. Termina cuando el runner
escribe `Listening for Jobs` en su log; si no lo hace en 60 s, sale con 1.

`instalar.sh --seco guard` imprime los pasos sin escribir nada.

Comprueba el registro desde la MacBook:

```sh
gh api repos/SEN-HASO/Jale/actions/runners \
  -q '.runners[] | [.id, .name, .status, (.labels | map(.name) | join(","))] | @tsv'
```

Debe imprimir cada runner con su id, `online` y sus etiquetas.

Las etiquetas se fijan al registrar. Un runner ya registrado no las cambia al
reinstalar, y `instalar.sh` lo dice al terminar: «ya estaba registrado y
conserva las etiquetas de su registro». Para añadir `jale-tren` a un `guard`
que se instaló sin ella, usa el id de la primera columna de la lista anterior:

```sh
gh api -X POST repos/SEN-HASO/Jale/actions/runners/<id>/labels -f 'labels[]=jale-tren'
```

Volver a correr `instalar.sh <papel>` no descarga ni registra de nuevo y no pide token.
Reescribe el LaunchAgent y reinicia el servicio: un trabajo en curso se pierde y
hay que relanzarlo en GitHub.

## Retirar

```sh
gh api -X POST repos/SEN-HASO/Jale/actions/runners/remove-token -q .token \
  | ssh mini 'bash ~/.local/share/personal-agent-orchestration/fleet/gha-runner/instalar.sh --retirar guard'
```

Descarga el servicio, da de baja el registro y renombra el directorio y el
plist a `.retirado-<fecha>`. No borra nada. Si GitHub ya no tiene el registro,
avisa y termina el retiro local. Si no hay registro local, porque una
instalación falló a medias, también avisa: borra entonces el runner en GitHub
o vuelve a instalarlo, que reemplaza el registro.

GitHub borra el registro de un runner que pasa 14 días sin conectarse. Para
recuperarlo, retíralo e instálalo de nuevo.

## Gate nocturno de Hasito

El tercer runner ejecuta el gate completo nocturno sobre la punta de `main`
de `SEN-HASO/Hasito`. Usa la etiqueta `hasito-noche`, el directorio
`~/actions-runner-hasito-noche`, el LaunchAgent
`local.pao.gha-runner-hasito-noche` y el log
`~/Library/Logs/pao-gha-runner-hasito-noche.log`.

`solo-main.sh` admite un solo workflow por repositorio. En este runner,
`GITHUB_REPOSITORY=SEN-HASO/Hasito` con el ref exacto
`SEN-HASO/Hasito/.github/workflows/gate-noche.yml@refs/heads/main` y los eventos
`schedule` o `workflow_dispatch`. El otro par que admite es el de «Revisión de
salud de la Cuenta SEN». Con cualquier otro valor o variable ausente
imprime una línea que identifica el valor rechazado y termina al proceso
`Runner.Worker` del trabajo. Salir con error no basta: el runner marca el
trabajo como fallido y sigue con los pasos `if: always()`. Con el proceso
terminado no corre ningún paso y GitHub muestra el trabajo como fallido. Si el
hook no encuentra ese proceso entre sus ancestros, lo dice en una segunda línea
y sale con 1.

El hook impide ramas, otros workflows y otros eventos. Dos límites quedan fuera:

- Quien pueda cambiar ese workflow en `main` de Hasito sí ejecuta código en la
  Mini.
- Un workflow reutilizable hereda la identidad de quien lo llama. Si
  `gate-noche.yml` llamara a uno, sus trabajos pasarían el hook. Por eso
  `gate-noche.yml` define sus trabajos en el propio archivo y no llama a
  workflows reutilizables.

GitHub restringe un grupo de runners a workflows concretos sólo en sus planes
Enterprise, así que el hook es la única barrera de este runner.

Para instalar, con el checkout de la Mini al día:

```sh
gh api -X POST repos/SEN-HASO/Hasito/actions/runners/registration-token -q .token \
  | ssh mini 'bash ~/.local/share/personal-agent-orchestration/fleet/gha-runner/instalar.sh hasito-noche'
```

El token llega por stdin y se pasa a `config.sh` sólo por entorno, igual que
para Jale. `instalar.sh --seco hasito-noche` anuncia todos los pasos sin escribir.
El instalador copia el hook con modo 0755 y reemplazo atómico a
`~/.local/lib/pao-gha-runner/solo-main.sh`, fuera del directorio del runner.
Conserva las demás líneas de `.env` y deja una sola línea
`ACTIONS_RUNNER_HOOK_JOB_STARTED` con la ruta absoluta de esa copia antes de
arrancar el servicio. Si falla la copia o la configuración, no carga launchd.
Una reinstalación actualiza el hook y reinicia el servicio: `.env` se lee al
arrancar. Los papeles `guard`, `guard-2`, `tren` y `datos` no reciben hook.

Comprueba en la Mini que la copia es ejecutable y que `.env` apunta a ella:

```sh
test -x "$HOME/.local/lib/pao-gha-runner/solo-main.sh"
grep '^ACTIONS_RUNNER_HOOK_JOB_STARTED=' "$HOME/actions-runner-hasito-noche/.env"
launchctl print "gui/$(id -u)/local.pao.gha-runner-hasito-noche"
```

Después de instalar o reinstalar, el log debe mostrar un nuevo
`Listening for Jobs`. Comprueba también que `mini-hasito-noche` aparece
`online` con etiqueta `hasito-noche` en
`gh api repos/SEN-HASO/Hasito/actions/runners`. Un despacho manual del workflow
desde `main` debe pasar el hook. Desde otra rama debe fallar sin ejecutar ningún
paso, tampoco uno con `if: always()`.

Para retirar:

```sh
gh api -X POST repos/SEN-HASO/Hasito/actions/runners/remove-token -q .token \
  | ssh mini 'bash ~/.local/share/personal-agent-orchestration/fleet/gha-runner/instalar.sh --retirar hasito-noche'
```

Descarga el servicio y da de baja el registro como en Jale. Conserva el
runner, el plist y la copia del hook renombrándolos a `.retirado-<fecha>`.

## Revisión de salud de la Cuenta SEN

El papel `cuenta-salud` ejecuta en la Mini la revisión de `/health` de la Cuenta
SEN, el workflow `salud.yml` de `SEN-HASO/sen-plataforma`, que corre cada 5
minutos. Corre en la Mini para no depender del saldo de Boat. Usa la etiqueta
`cuenta-salud`, el directorio `~/actions-runner-cuenta-salud`, el LaunchAgent
`local.pao.gha-runner-cuenta-salud` y el log
`~/Library/Logs/pao-gha-runner-cuenta-salud.log`.

Lleva el hook `solo-main.sh` en una copia propia,
`~/.local/lib/pao-gha-runner/solo-main-cuenta-salud.sh`, así que retirar este
runner o el de `hasito-noche` no toca el hook del otro. Acepta sólo el ref
`SEN-HASO/sen-plataforma/.github/workflows/salud.yml@refs/heads/main` con los
eventos `schedule` o `workflow_dispatch`. Rechaza igual que en «Gate nocturno
de Hasito» y tiene sus mismos dos límites: quien pueda cambiar `salud.yml` en
`main` ejecuta código en la Mini, y ese workflow no debe llamar a workflows
reutilizables.

Para instalar, con el checkout de la Mini al día:

```sh
gh api -X POST repos/SEN-HASO/sen-plataforma/actions/runners/registration-token -q .token \
  | ssh mini 'bash ~/.local/share/personal-agent-orchestration/fleet/gha-runner/instalar.sh cuenta-salud'
```

Comprueba que `mini-cuenta-salud` aparece `online` con su etiqueta:

```sh
gh api repos/SEN-HASO/sen-plataforma/actions/runners \
  -q '.runners[] | [.name, .status, (.labels | map(.name) | join(","))] | @tsv'
```

Instala el runner antes de que `salud.yml` pida
`runs-on: [self-hosted, cuenta-salud]`. Para enterarte desde la MacBook de que
la revisión dejó de correr, activa la clave `chequeo` del vigía de
`fleet/pueue-aviso`.

Para volver a Boat, regresa `runs-on: boat` en `salud.yml` y, con el cambio ya
en `main`, retira el runner:

```sh
gh api -X POST repos/SEN-HASO/sen-plataforma/actions/runners/remove-token -q .token \
  | ssh mini 'bash ~/.local/share/personal-agent-orchestration/fleet/gha-runner/instalar.sh --retirar cuenta-salud'
```

Descarga el servicio y da de baja el registro. Conserva el runner, el plist y
la copia del hook renombrándolos a `.retirado-<fecha>`.

## CI de los PR de Hasito

El papel `hasito-ci` ejecuta trabajos de CI de los PR de `SEN-HASO/Hasito`.
Se instala una vez en cada host. Comparten la etiqueta `hasito-ci` y el
directorio `~/actions-runner-hasito-ci`. Cada runner toma un trabajo a la vez.
No lleva hook de inicio de trabajo.

Cualquier PR de Hasito que pida esa etiqueta ejecuta código con el usuario del host.
El límite de confianza es el mismo que el de `jale-guard`.

Un trabajo elige esta ruta con `runs-on: [self-hosted, hasito-ci]`. Hoy
ningún workflow de Hasito la pide: sus lints corren con los tests de raíz en
un solo trabajo, en Boat. Instalar el runner no mueve ningún trabajo hasta
que un workflow pida la etiqueta.

Para instalar en la Mini, con su checkout de PAO al día:

```sh
gh api -X POST repos/SEN-HASO/Hasito/actions/runners/registration-token -q .token \
  | ssh mini 'bash ~/.local/share/personal-agent-orchestration/fleet/gha-runner/instalar.sh hasito-ci'
```

El desk no tiene checkout de PAO. Para instalar ahí, copia primero el
instalador desde el checkout de PAO de la MacBook, con `main` al día. El papel
`hasito-ci` no necesita ningún otro archivo del repositorio:

```sh
ssh desk 'mkdir -p ~/.local/lib/pao-gha-runner-instalador && cat > ~/.local/lib/pao-gha-runner-instalador/instalar.sh' \
  < fleet/gha-runner/instalar.sh
gh api -X POST repos/SEN-HASO/Hasito/actions/runners/registration-token -q .token \
  | ssh desk 'bash ~/.local/lib/pao-gha-runner-instalador/instalar.sh hasito-ci'
```

Repite la copia antes de reinstalar o retirar si `instalar.sh` cambió en `main`.

Cada instalación requiere un token propio. Viaja por stdin y se pasa a
`config.sh` por entorno. `instalar.sh --seco hasito-ci` anuncia los pasos sin
escribir. El sistema detectado elige el paquete: macOS arm64 en la Mini;
Linux x64 en el desk. Un papel exclusivo de la Mini falla en Linux.

La Mini usa el LaunchAgent `local.pao.gha-runner-hasito-ci` y el log
`~/Library/Logs/pao-gha-runner-hasito-ci.log`. El desk usa la unidad de usuario
`local.pao.gha-runner-hasito-ci.service` y el log
`~/.local/state/pao-gha-runner/hasito-ci.log`. No usa `sudo` ni `svc.sh`.
El usuario necesita un systemd de usuario activo con linger.

Los trabajos del desk corren fuera de Pueue. La unidad usa `Nice=10` y
`CPUWeight=10`, frente al nice 0 y peso de CPU por defecto (100) de Pueue.
El systemd de usuario del desk delega CPU, memoria y PIDs, pero no E/S.
El disco usa el planificador `none`, que no aplica la prioridad de `ionice`.
No se fijan `IOWeight` ni `IOSchedulingClass`: hoy sólo baja la prioridad de
CPU. Dar prioridad de E/S a Pueue requiere ajustar el host con permisos de
administrador. Windows Update puede reiniciar el desk. WSL vuelve a arrancar
al entrar por ssh; mientras está apagado, el runner de la Mini puede recibir
los trabajos.

Antes de registrar en Ubuntu 24.04, el instalador consulta `dpkg-query` y
`ldconfig -p`: requiere `libc6`, `libgcc-s1`, `libstdc++6`,
`libgssapi-krb5-2`, `libkrb5-3`, `libicu74`, `libssl3t64` y `zlib1g`.
Si falta algún paquete o biblioteca, sale con la lista.
No ejecuta `bin/installdependencies.sh`: requiere `sudo`. Un administrador
instala los paquetes que falten antes de reintentar. La lista no incluye
`liblttng-ust1t64`: ese paquete sólo sirve a las trazas de .NET, `config.sh`
no lo comprueba y la imagen oficial del runner tampoco lo instala.
Los runtimes de cada trabajo los prepara su workflow.

El PATH de los trabajos es fijo. En la Mini es
`/opt/homebrew/bin:/usr/bin:/bin:/usr/sbin:/sbin`; en el desk,
`/usr/local/bin:/usr/bin:/bin:/usr/local/sbin:/usr/sbin:/sbin`.
Una reinstalación no descarga ni registra de nuevo. Reescribe el servicio y
`.path`, y reinicia el runner. Un trabajo en curso se pierde; hay que
relanzarlo en GitHub. Si la instalación falla, el servicio queda detenido.

Comprueba desde la MacBook que ambos nombres aparecen `online` con la etiqueta:

```sh
gh api repos/SEN-HASO/Hasito/actions/runners \
  -q '.runners[] | [.name, .status, (.labels | map(.name) | join(","))] | @tsv'
```

Comprueba el servicio y un nuevo `Listening for Jobs` en cada host:

```sh
ssh mini 'launchctl print "gui/$(id -u)/local.pao.gha-runner-hasito-ci"; tail -n 20 ~/Library/Logs/pao-gha-runner-hasito-ci.log'
ssh desk 'systemctl --user status local.pao.gha-runner-hasito-ci.service; tail -n 20 ~/.local/state/pao-gha-runner/hasito-ci.log'
```

Para retirar cada runner:

```sh
gh api -X POST repos/SEN-HASO/Hasito/actions/runners/remove-token -q .token \
  | ssh mini 'bash ~/.local/share/personal-agent-orchestration/fleet/gha-runner/instalar.sh --retirar hasito-ci'
gh api -X POST repos/SEN-HASO/Hasito/actions/runners/remove-token -q .token \
  | ssh desk 'bash ~/.local/lib/pao-gha-runner-instalador/instalar.sh --retirar hasito-ci'
```

El retiro detiene el servicio y da de baja el registro. En Linux también
lo deshabilita. Conserva el directorio y el plist o unidad renombrados a
`.retirado-<fecha>`. No borra nada.

## Pruebas de migraciones de Jale en el desk

El papel `migraciones` ejecuta «Pruebas de migraciones» de `SEN-HASO/Jale`
(`bun test scripts/migraciones`) en el desk. Existe para sacar ese trabajo de
la Mini: en 45 corridas de «Gates rápidos» del 2026-12-10 y 11 ocupó el 54 %
del tiempo de los runners de la Mini (SEN-9463). El trabajo no usa
credenciales ni datos excluidos de Boat.

Sólo se instala en Linux x64: en la Mini, `instalar.sh migraciones` falla.
Registra `desk-jale-migraciones` con la etiqueta `jale-migraciones` en
`~/actions-runner-jale-migraciones`, sin hook de inicio de trabajo. Usa la
unidad de usuario `local.pao.gha-runner-jale-migraciones.service` y el log
`~/.local/state/pao-gha-runner/migraciones.log`. Las dependencias de Ubuntu,
la reinstalación y el retiro son los del desk en «CI de los PR de Hasito».

El runner usa un Git propio. Con el Git 2.43 de Ubuntu 24.04 fallan 4 de las
133 pruebas de `scripts/migraciones`, todas de detección de renombres; con
Git 2.51 pasan las 133 (medido en el desk el 2026-12-11, SEN-9477). El
instalador exige Git 2.51 o posterior en `~/.local/opt/git/bin` y pone esa
carpeta primero en el PATH fijo del desk, así que `actions/checkout` y las
pruebas usan ese Git. Sin él, `instalar.sh migraciones` falla antes de
descargar o registrar, y al reinstalar suelta el servicio.

`git-desk.sh` construye ese Git sin `sudo`. Compila Git 2.51.3 en un
contenedor `ubuntu:24.04`, tras comprobar el sha256 de la fuente de
kernel.org, y lo deja en `~/.local/opt/git-2.51.3` con el enlace
`~/.local/opt/git`. Comprueba que el host tiene las bibliotecas que el
binario enlaza, las mismas del Git de Ubuntu. Repetirlo no vuelve a compilar.
Para cambiar de versión, edita `version` y `sha256` en el guion y repite los
dos pasos de instalación.

La unidad conserva la prioridad de CPU por defecto: el trabajo es un gate de
los PR de Jale y compite con las tareas de Pueue del desk de igual a igual.
El trabajo añade `~/.bun/bin` a su PATH, así que el desk necesita ahí el `bun`
que pide Jale.

Instalar el runner no mueve ningún trabajo hasta que un workflow de Jale pida
`runs-on: [self-hosted, jale-migraciones]`. Un PR de Jale que pida esa
etiqueta ejecuta código con el usuario del desk; el límite de confianza es el
de `jale-guard`. Con el desk apagado, el trabajo espera en GitHub hasta 24 h:
un trabajo que no pueda esperar al desk no debe pedir esta etiqueta.

Desde el checkout de PAO de la MacBook, con `main` al día, construye el Git,
copia el instalador e instala:

```sh
ssh desk 'bash -s' < fleet/gha-runner/git-desk.sh
ssh desk 'mkdir -p ~/.local/lib/pao-gha-runner-instalador && cat > ~/.local/lib/pao-gha-runner-instalador/instalar.sh' \
  < fleet/gha-runner/instalar.sh
gh api -X POST repos/SEN-HASO/Jale/actions/runners/registration-token -q .token \
  | ssh desk 'bash ~/.local/lib/pao-gha-runner-instalador/instalar.sh migraciones'
```

Comprueba que aparece `online` con su etiqueta, y un `Listening for Jobs`
nuevo en su log:

```sh
gh api repos/SEN-HASO/Jale/actions/runners \
  -q '.runners[] | [.name, .status, (.labels | map(.name) | join(","))] | @tsv'
ssh desk 'systemctl --user status local.pao.gha-runner-jale-migraciones.service; tail -n 20 ~/.local/state/pao-gha-runner/migraciones.log'
```

Para retirarlo:

```sh
gh api -X POST repos/SEN-HASO/Jale/actions/runners/remove-token -q .token \
  | ssh desk 'bash ~/.local/lib/pao-gha-runner-instalador/instalar.sh --retirar migraciones'
```

## Cambiar de versión

El runner se actualiza solo: GitHub deja de asignar trabajos a una versión
vieja. `version` y `sha256` de `instalar.sh` sólo cuentan en una instalación
nueva. Al cambiarlos, copia los sha256 de `osx-arm64` y `linux-x64` de las notas de
la versión en `github.com/actions/runner/releases`.

## Límites

- **Quién ejecuta código en la Mini.** Un trabajo corre el código de la rama
  como el usuario de la Mini, igual que `remote-run`. Con el runner, basta
  permiso de escritura en `SEN-HASO/Jale` para ejecutar código ahí; sin él
  hacía falta `ssh`. Eso incluye a cada colaborador y a cada app de GitHub con
  escritura en el repositorio; `gh api orgs/SEN-HASO/installations` lista las
  apps. Para acotarlo, quita la escritura a quien no deba tenerla o pasa los
  runners a un usuario de macOS sin acceso al home del dueño.
- **Fuera de Pueue.** Los trabajos no pasan por los grupos `suites` ni
  `rapidas` y la guardia de la Mini no los pausa. La carga queda acotada por
  los propios runners: un trabajo a la vez cada uno. Los de Jale se reservan
  para los trabajos de la tabla; los pesados van a Boat o a `remote-run`. Con
  `guard-2` y `tren` pueden correr tres trabajos del guard a la vez. El runner
  `hasito-noche` se reserva para el gate nocturno completo de Hasito.
- **Prioridad en la Mini.** El LaunchAgent de cada runner declara el mismo
  `ProcessType` y el mismo `Nice` que el de `pueued`
  (`local.pao.pueue-mini.daemon`): `Interactive` y 5. Un trabajo de un runner y
  una tarea de Pueue compiten así con la misma prioridad. Si uno de los dos queda
  en `Standard` o sin clase, launchd frena su CPU y su disco, y el otro lo
  adelanta (SEN-8870). Cámbialos juntos.
  launchd lee esas claves al cargar el agente. En un runner instalado, corrige su
  plist y descárgalo y cárgalo cuando esté libre: `launchctl bootout` corta el
  trabajo que tenga, y está libre si no hay un proceso `Runner.Worker` bajo su
  directorio.
  A diferencia del desk, los runners no bajan por debajo de Pueue: el guard de
  Jale abre paso a sus trabajos de Boat y tarda segundos.
- **Servicios de la Mini a la vista.** Un trabajo alcanza los puertos locales,
  como el Postgres de pruebas en `127.0.0.1:5435`. Un workflow que corre aquí
  no debe apuntar a ellos.
- **Mini apagada.** Los trabajos esperan en GitHub hasta 24 h y después fallan.
  En Jale, sin el guard no arranca ningún trabajo de Boat.

## Pruebas

`python3 -I -m unittest discover -s fleet/gha-runner/tests -v`. Usan dobles de
`curl`, `shasum`, `launchctl`, `systemctl`, `dpkg-query`, `ldconfig`, `uname`,
`git`, `docker` y `ldd`; no descargan ni registran runners, no compilan, ni
tocan servicios reales. Ejecútalas
con `remote-run` en el desk, desde el checkout de trabajo: este repositorio
no corre pruebas en la MacBook.
