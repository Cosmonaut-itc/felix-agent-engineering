# Preparar y observar un PR

Desde la raíz del checkout, `python3 -IB scripts/pr_listo.py` lee una línea
JSON y devuelve una línea JSON. El código 2 indica un bloqueo. Con código 0
también hay que mirar el resultado. **Sólo la presencia de `argumentos` en
la respuesta de `crear` corresponde a una intención nueva.** Nunca vuelvas a
usar esa salida. La herramienta no ejecuta Git, T3 ni el tren y no concede
autorizaciones. Un solo orquestador hace cada efecto.

## Recorrido reproducible

Ejecuta el bloque desde la raíz en un entorno de pruebas. Usa los datos
sintéticos de [test_pr_listo.py](../tests/test_pr_listo.py) y un diario
temporal por escenario. Imprime cada observación y su resultado. La tercera
ejecución exige código 2 al intentar recrear tras un timeout y búsqueda vacía.

```sh
python3 -IB - <<'PY'
from pathlib import Path
import sys, os, subprocess, tempfile, json
sys.path.insert(0, str(Path.cwd() / "tests"))
from test_pr_listo import G, P, D, R, PR, LIST, A, T, E

for caso in ("normal", "perdida", "bloqueo"):
    with tempfile.TemporaryDirectory() as tmp:
        ultimo = {"version": 0}
        def paso(op, codigo=0, **datos):
            q = dict(accion=op, foto=G, version=ultimo["version"], **datos)
            p = subprocess.run([sys.executable, "-IB", "scripts/pr_listo.py"],
                               input=json.dumps(q)+"\n", text=True, capture_output=True,
                               env=dict(os.environ, XDG_STATE_HOME=tmp))
            print(caso, q, p.returncode, p.stdout.strip())
            assert p.returncode == codigo
            ultimo.update(json.loads(p.stdout))

        paso("inicio")
        paso("commit", sha=G["head"])
        paso("dirigida")
        paso("preparar", publico=P, nivel="normal")
        paso("cerrar", dirigida=R, decision=D, enlaces=P["enlaces"])
        paso("crear", listado=LIST, autorizado=True)
        assert ultimo["argumentos"]["draft"] is False
        if caso == "normal":
            paso("respuesta", numero=7, intento=ultimo["intento"],
                 repository=G["repo"], headBranch=G["rama"])
            paso("confirmar", pr=PR)
        else:
            paso("timeout", intento=ultimo["intento"])
            if caso == "bloqueo":
                paso("conciliar", listado=LIST)
                assert ultimo["estado"] == "incierto"
                paso("crear", codigo=2, listado=LIST, autorizado=True)
                continue
            paso("conciliar", listado=dict(LIST, lecturas=[PR]))
        assert ultimo["estado"] == "listo"
        paso("revision", apto=A)
        paso("entregar", **T)
        paso("custodia", **E)
        paso("admision", **E)
        paso("merge", **E)
PY
```

## Entradas y límites

- El orquestador aporta en **cada** paso la `foto` actualizada. Comprueba
  `repo` de destino y `origen` de la rama (mismo owner/repo en minúsculas),
  `rama`, `head`, `base`, SHA de `destino` y `ancestro` común. Usa lecturas
  nuevas de Git y del PR, incluidos metadatos de origen si T3 no los expone.
  Sólo se admiten ramas del propio repositorio con identidad comprobada.
  Empieza con versión 0 y pasa la última versión devuelta. `estado` permite
  recuperar la versión y el intento tras un corte. No adaptes una operación
  vieja cambiándole la versión.
- `inicio` marca el primer instante observable con foto. Si consta, registra
  `commit` con el SHA inicial. `dirigida` señala el arranque externo. Durante
  la espera prepara sólo título, descripción y cambios de una línea y enlaces
  públicos a runs, incidencias o PR del mismo repo. Selecciona texto ya
  publicable, sin secretos ni datos internos. La validación sintáctica no puede
  detectar información confidencial en prosa. Sólo publica `argumentos` o
  el contenido revisado de `texto`, nunca el expediente.
- Tras la dirigida relee la foto, comprueba limpieza y vigencia del recibo,
  recalcula riesgo, sensibilidad y decisión de revisión con el procedimiento
  vigente. `cerrar` fija enlaces definitivos y estos datos. `pendiente` declara
  si se permite abrir antes de revisar. De lo contrario registra `revision`
  antes de `crear`. Aporta los dictámenes independientes literales con modelo,
  esfuerzo y head. Alto, sensible o doble requieren GPT y Opus high. Esta
  versión cubre rondas completas sobre el head exacto. Para otras rondas,
  cierres por comando o constancias con hallazgos adicionales usa el
  procedimiento habitual. Actualiza la constancia del PR tras revisar.
- Antes de crear comprueba permiso, foto y listado `pull_request_list` de
  todos los estados. Incluye en `lecturas` cada candidato de la rama, también
  homónimos, tras `pull_request_read` individual. Marca `completa` sólo tras
  agotar páginas y comprobar los datos. Ante dudas no declares ausencia.
  Si aparece un único abierto exacto se reutiliza. Un borrador sólo marca
  apertura. Repite `confirmar` al observarlo listo. La intención sella la foto
  y los argumentos definitivos. Comprueba rama y checkout antes de pasar
  esos argumentos a `pull_request_create`. Puede empujar o devolver un PR
  existente y no ofrece creación condicionada al SHA. Puede publicarse un
  cambio concurrente. Verifica repo y rama de la respuesta, registra número
  e intento y **vuelve a leer** PR y referencias antes de confirmar.
- Ante pérdida o corte concilia con el mismo listado exhaustivo. Una
  respuesta perdida, incluso con cero resultados, no habilita otro intento.
  Sólo ante fallo local inequívoco antes de cualquier efecto declara
  `sin_efecto` con `intento`, `push:false` y `creacion:false` mientras siga
  en intención. Exige conciliación completa vacía y nueva validación al crear.
  Incompleto, origen incierto, cerrado, fusionado o ambiguo bloquean.
  Si cambia la foto, usa `renovar`, repite dirigida, preparación y decisiones,
  y concilia el PR existente. También puedes renovar tras reclasificación.
  Una deriva presentada en una escritura invalida la generación. No
  reutilices una rama para otro trabajo.
- Justo antes de entregar relee foto y PR abierto listo sobre main, verifica
  los contenidos de las rutas absolutas inmutables, CI, watch, autorización
  aplicable y Verificado cuando corresponda. `entregar` registra la intención.
  Ejecuta externamente `pao-tren entregar` con esos mismos datos. Un reintento
  requiere idénticas referencias y contenidos. Coteja la salida de custodia
  y después las observaciones de estado activo de admisión y merge por
  recibo, número y foto. Indica `modo:"sombra"` para la simulación. El
  recibo por sí solo no acredita admisión. El orquestador responde por la
  veracidad, procedencia y vigencia de todas las observaciones.
- Usa un único directorio privado local fuera del checkout para todos los
  procesos. El diario SQLite en `$XDG_STATE_HOME/pao-pr-listo` (por defecto
  bajo `~/.local/state`) serializa por repo y rama. Cada fila de `diario`
  conserva versión, UTC y reloj monotónico en ns, host, entrada y estado
  acumulado. Puedes añadir `fuente` y `utc_origen` a la entrada. Los hitos son
  primeras observaciones locales de la generación, con creación y respuesta
  por intento. Usa las filas anteriores para recuperar intentos previos.
  Un valor nulo significa sin dato. La intención no da la hora de solicitud
  interna de GitHub. Mide la llamada T3 completa desde el orquestador.
