# Preparar y observar un PR

Desde la raíz del checkout, `python3 -IB scripts/pr_listo.py` lee una línea JSON
y devuelve una línea JSON. El código 2 indica bloqueo. Con código 0 comprueba
el estado. **Sólo usa `argumentos` una vez si aparecen en la respuesta actual
de `crear`.** La utilidad no ejecuta Git, T3 ni el tren. Un solo orquestador
comprueba las fuentes, decide según el procedimiento vigente y realiza cada
efecto externo.

## Ejemplo sintético

El bloque usa archivos y diarios temporales independientes. Simula una
creación normal, una respuesta perdida recuperable y otra sin coincidencia.
En el último caso la nueva creación debe salir con código 2.

```sh
python3 -IB - <<'PY'
from pathlib import Path
import sys, os, subprocess, tempfile, json, time, uuid
sys.path.insert(0, str(Path.cwd() / "tests"))
from test_pr_listo import G, P, D, R, PR, LIST, A, E
from dominio import clave

for caso in ("normal", "perdida", "bloqueo"):
    with tempfile.TemporaryDirectory() as tmp:
        sesion = uuid.uuid4().hex
        version = 0
        foto = G
        def paso(op, codigo=0, **datos):
            global version
            q = dict(accion=op, foto=foto, version=version, sesion=sesion, **datos)
            p = subprocess.run([sys.executable, "-IB", "scripts/pr_listo.py"],
                               input=json.dumps(q)+"\n", text=True, capture_output=True,
                               env=dict(os.environ, XDG_STATE_HOME=tmp))
            print(caso, op, p.returncode, p.stdout.strip())
            assert p.returncode == codigo
            actual = json.loads(p.stdout)
            if codigo == 0:
                version = actual["version"]
            return actual

        def recibo(nombre, datos):
            ruta = Path(tmp).resolve() / nombre
            ruta.write_text(json.dumps(datos))
            return dict(datos=datos, ruta=str(ruta), evaluacion=evaluacion)

        inicio = paso("inicio")
        paso("commit", sha=G["head"])
        paso("dirigida")
        t = time.monotonic_ns
        a = t()
        paso("preparar", publico=P, nivel="normal")
        b = t()
        # Aquí se espera el resultado del doble de dirigida.
        c = t()
        evaluacion = dict(foto=foto, generacion=inicio["generacion"])
        controles = dict(limpio=True, decision=dict(datos=D, evaluacion=evaluacion),
                         dirigida=recibo("dirigida", R))
        paso("cerrar", enlaces=P["enlaces"], tiempos=dict(preparacion=[a,b], espera=[b,c]),
             **controles)
        actual = paso("crear", listado=LIST, autorizado=True, **controles)
        assert actual["argumentos"]["draft"] is False
        intento = actual["intento"]
        a = t()
        respuesta = dict(number=7, headBranch=G["rama"], repository=G["repo"], created=True)
        tiempos = dict(cliente=[a,t()])
        if caso == "normal":
            actual = paso("respuesta", intento=intento, respuesta=respuesta, tiempos=tiempos)
            assert "argumentos" not in actual
            actual = paso("confirmar", pr=PR, **controles)
        else:
            paso("timeout", intento=intento, tiempos=tiempos)
            if caso == "bloqueo":
                actual = paso("conciliar", listado=LIST, **controles)
                assert actual["estado"] == "incierto"
                paso("crear", codigo=2, listado=LIST, autorizado=True, **controles)
                continue
            actual = paso("conciliar", listado=dict(LIST, candidatos=[7], lecturas=[PR]),
                          **controles)
        assert actual["estado"] == "listo"
        paso("revisar")
        revision = dict(apto=recibo("apto", A), independiente=True)
        paso("revision", **revision)
        entrega = paso("entregar", pr=PR, ci="verde", autorizacion=True, watch=True,
                       **revision, **controles)
        datos = dict(E, intento_entrega=entrega["intento_entrega"])
        paso("custodia", estado="custodia", **datos)
        miembros = [E["recibo"]]
        base = foto["destino"]
        lote = clave("tren", G["repo"], base, miembros)
        actual = dict(G, destino="e"*40, ancestro=G["head"])
        if caso == "normal":
            foto = actual  # Primera observación después del push.
        paso("admision", estado="admision", lote=lote, base_lote=base,
             recibos=miembros, generacion_lote=0, **datos)
        if caso == "perdida":
            foto = actual
            base = "d"*40
            anterior = lote
            lote = clave("tren", G["repo"], base, miembros)
            paso("admision", estado="admision", lote=lote, relevo=anterior,
                 retirado=True, base_lote=base, recibos=miembros, generacion_lote=0, **datos)
        paso("merge", estado="merge", lote=lote, promovido=foto["destino"],
             aterrizado=True, **datos)
        final = paso("estado")
        assert final["estado"] == "merged" and final["historial"][-1]["hitos"]["merge"]
PY
```

## Procedencia de los datos

1. Usa siempre el mismo directorio local privado fuera del checkout.
   `$XDG_STATE_HOME/pao-pr-listo` (por defecto bajo `~/.local/state`)
   guarda un diario SQLite por repositorio y rama con transacción inmediata y
   sincronización completa. No hay exclusión entre hosts o directorios.
   `inicio` lleva versión 0. Cada escritura lleva la última versión devuelta.
   Tras un corte recupera versión e intento con `estado`. La consulta abre
   en sólo lectura. Si SQLite necesita revertir un commit interrumpido,
   reintenta la lectura con permiso de escritura sobre el diario existente
   para que SQLite lo recupere bajo bloqueo. No registra transiciones.
   Si falla, conserva los archivos juntos y comprueba acceso y bloqueo.
   No borres el journal ni repitas una creación incierta. No adaptes una
   petición antigua cambiándole la versión ni reutilices una rama para otro
   trabajo.
2. Aporta en cada paso la `foto` actual. Conserva la grafía inscrita
   de `repo`, también para el cálculo de `Entrega.recibo`. Las variantes de
   mayúsculas comparten diario y se rechazan si discrepan. Usa nombres cortos
   de ramas con su capitalización exacta. Verifica checkout, rama y repositorio
   de push por la configuración y URL efectiva de Git. Contrasta `head` con
   `git rev-parse HEAD` y, tras actualizar las referencias, `destino` con
   `git rev-parse refs/remotes/origin/main` (sustituye remoto y base) y
   `ancestro` con `git merge-base HEAD <destino>`. Exige un único ancestro.
   Sólo se cubren ramas del mismo repositorio en GitHub. Comprueba el host y
   normaliza al nombre inscrito una vez acreditada la identidad.
3. Durante la dirigida prepara título, descripción, resumen de cambios y
   enlaces a runs, incidencias o PR públicos del mismo repo. Repite `preparar`
   para completar los campos antes de `cerrar`. Revisa manualmente la prosa
   y las ramas, ya que el filtro sintáctico no reconoce todos los secretos.
   Sólo son publicables `argumentos` y el cuerpo revisado `texto`. El resto
   de la salida, las rutas, los identificadores y el diario son privados.
4. Tras la dirigida contrasta limpieza, foto y decisiones de
   [Revisión](../skills/felix-mode/references/revision.md) y
   [Entrega al tren](../skills/felix-mode/references/merge.md).
   Usa `risk-classify`, el diff, los patrones sensibles y `decidir-revision`
   antes de la ronda y al renovar o entregar. Si cambia alguna decisión,
   riesgo o foto, usa `renovar`, repite preparación, dirigida y evaluaciones
   independientes sobre la generación nueva y concilia el PR. Una escritura
   con deriva invalida la anterior. Una decisión válida distinta para la
   evaluación actual también invalida la generación y avanza la versión
   aunque el comando salga con código 2. Consulta `estado` antes de renovar.
   Un permiso puntual ausente o datos inválidos o ajenos no reclasifican.
   Si ya salió una entrega, registra las observaciones del recibo antes de
   renovar. Para una creación incierta, renueva y concilia antes de actuar.
   Nunca vuelvas a etiquetar objetos viejos
   sin reevaluar su vigencia. Cada decisión y recibo lleva `evaluacion`
   con foto y generación. `datos` debe coincidir con el JSON del archivo
   absoluto, regular e inmutable en `ruta` para cada recibo. Se comprueban
   contenido, referencia y SHA-256 al registrarlo y al usarlo.
5. La decisión declara nivel normal o alto, sensibilidad, permiso para abrir
   pendiente, modelo GPT según routing, ronda completa, APTO doble y exigencia
   de Verificado. Usa `perfil:"general"` o `"evidencia"` según la autoridad
   vigente del repo. Alto requiere ambos revisores high y Verificado.
   Sensibilidad por sí sola en el perfil general exige autorización del head.
   Para repos con autorización por evidencia, alto o sensible requiere
   `doble:true`, `verificado:true` y archivo local con los dos APTO high
   sobre ese SHA, GPT y Opus. El autorizador externo añade el head y la
   admisión activa lo confirma. Respeta ventanas y journal de migraciones.
   No edites autorizaciones a mano ni solicites otro permiso en esa vía.
   Declara Verificado también cuando lo exija el despliegue.
   `independiente` acredita la revisión externa a cargo del orquestador.
   Si `pendiente` es falso, registra `revisar` y `revision` antes de crear
   y añade esos controles también al crear y confirmar. Actualiza la constancia
   con los votos literales tras cada ronda. Esta interfaz cubre rondas
   completas simples con revisores explícitos en el archivo. Para deltas,
   cierres por comando, APTO conservado en otro SHA, comentarios, consejo,
   riesgos asumidos, diferidos o vías manuales usa el procedimiento habitual
   completo fuera de esta utilidad. No declares una ronda simple en su lugar.

## Contrato con T3 y el tren

- Antes de crear y al conciliar recorre `pull_request_list(state:"all")`,
  siguiendo `nextCursor` como `cursor`. Incluye todos los `number` de
  `pullRequests` con `headBranch` homónima en `candidatos`, incluso forks
  y PR cerrados. Declara `completa:true` sólo con todas las páginas, sin
  truncamiento pendiente, `truncated:false` y `nextCursor:null` al acabar.
  Incluye una lectura individual en el mismo orden en `lecturas`.
  Si la búsqueda inicial quedó incompleta sin candidatos ni intento,
  repite `conciliar` con el listado completo. Sólo si devuelve `libre`
  puedes solicitar `crear` con controles y búsqueda actualizados.
- Traduce `pull_request_read` tomando `repository → repo`, `number → numero`,
  `headBranch → rama`, `headSha → head`, `baseBranch → base`,
  `state → estado` e `isDraft → borrador`. Añade destino y ancestro
  actualizados. Para `origen` contrasta `head.repo.full_name` y
  `base.repo.full_name` de los metadatos completos del PR del proveedor
  con los repositorios comprobados. T3 no garantiza esos campos. Si faltan
  datos, deja la lectura incompleta. Nunca infieras el origen del autor,
  del nombre de rama o del repositorio de destino.
- La respuesta de `pull_request_create` se pasa como `respuesta` con su
  `number`, `repository`, `headBranch` y `created` originales. Tanto una
  creación nueva como un PR existente requieren lectura posterior. T3
  puede empujar la rama y carece de condición de SHA. La transacción local
  no elimina la carrera externa. Relee Git y PR antes de `confirmar`.
  `estado:"listo"` refleja la última lectura disponible para esa foto.
  Tras la intención de entrega figura `entregada` aunque falte custodia.
  Un cambio de destino durante la promoción conserva el seguimiento.
  Otro head o rama base indica `invalidada` y el merge confirmado da
  `merged`. Consultar `estado` no cambia la versión ni autoriza efectos.
  La apertura de un
  borrador y la primera vez listo se conservan por separado.
- Tras pérdida, corte, renovación o incertidumbre, usa `conciliar` con
  listado exhaustivo. Un número conocido no basta. Ante timeout, ni siquiera
  una búsqueda vacía permite reintentar. Sólo si consta fallo local anterior
  a todo efecto registra `sin_efecto` con intento, `push:false` y
  `creacion:false`. Exige conciliación exhaustiva vacía,
  `sin_efecto_confirmado`, `renovar` sin cambiar la foto y evaluación nueva.
- En `entregar` comprueba de nuevo PR listo sobre main, limpieza, CI verde,
  watch registrado, autorización, cero hallazgos y evidencias vigentes.
  En perfil general alto o sensible aporta `autorizado_head` con el SHA
  autorizado. El orquestador ejecuta `pao-tren entregar` con el mismo repo,
  número, head y rutas. Tras pérdida repite sólo con las mismas referencias
  y bytes. Vincula la respuesta `estado=custodia` al último intento y recibo.
  Contrasta con la entrada activa de `pao-tren estado` por repo, PR y head,
  verifica admisión y pertenencia al lote, y conserva su identificador en
  `lote`. Si aún no hay lote, espera para anotar esa observación. Excluye
  sombra, simulaciones y ticks secos. En cada `admision` aporta la base
  congelada B en `base_lote`, los `recibos` en orden del lote y
  `generacion_lote` entera desde cero. Conserva el destino vigente en
  `foto.destino`, incluso si ya es C durante Promoviendo. B puede diferir
  tanto de C como del destino al entregar. Se fecha la observación, sin
  reconstruir el inicio real. Si se rearma, verifica la retirada anterior
  y la entrada activa del mismo recibo. Repite `admision` sin reentregar,
  con el nuevo lote y sus datos, `relevo` igual al anterior y
  `retirado:true`. Contrasta
  la generación con el historial del tren. La clave omite el cero y añade
  la generación al reutilizar base y miembros. Se conservan `lotes` en orden
  y la primera admisión. Sólo el último lote puede acreditar el merge.
  Para `merge` espera ATERRIZADO del mismo lote e intento de promoción,
  verifica el certificado B, C y árbol, y declara `aterrizado:true`.
  Comprueba PR fusionado y destino actualizado al candidato `promovido` con
  el head como ancestro común. El mero avance de main no acredita merge.
  Si main ya avanzó de nuevo, verifica por el procedimiento habitual. La
  utilidad contrasta declaraciones del orquestador, no consulta las fuentes.

  Por compatibilidad, sin `base_lote` la primera admisión sólo admite el
  destino de entrega y el relevo contrasta su clave con el destino vigente.
  En esos recorridos antiguos `promovido` ya declara el aterrizaje. Un
  diario anterior puede haber guardado C como B. Para completar ese
  `merge` aporta también `base_lote`, `recibos` y `generacion_lote`
  verificados contra el lote registrado, junto con `aterrizado:true`.
  Sin esa evidencia conserva los hitos y deja el merge pendiente.

## Tiempos

`estado` devuelve historial por generación, intentos y entregas, primeros
hitos UTC en ns y duraciones monotónicas en ns. Usa `sesion` única por
sesión del observador y cámbiala al reiniciar. Aporta los pares inicio y fin
externos de preparación, espera y llamada T3 en un mismo reloj monotónico
por par. Los demás intervalos corresponden a observaciones del diario en el
mismo host, intérprete, reloj y sesión. En macOS con Python anterior a 3.10
se usa CLOCK_MONOTONIC del sistema. Las filas antiguas sin origen comprobable
conservan UTC y pares externos, con duración interna desconocida.
`trabajo_ns` y el resumen de trabajo y hasta_listo cuentan una observación
desde inicio hasta el primer commit y el primer listo de todo el trabajo,
aunque cambie el head. Registra `inicio` con el head previo, luego `renovar`
con la foto nueva y `commit` con su SHA. Los intervalos de cada generación
se mantienen separados en el historial sin heredar controles.
El resumen de custodia cuenta cada intento de entrega. En `entregas`,
`custodia_ns` queda censurada si no llegó respuesta y `reiteracion_ns`
mide desde el intento anterior de la generación. Los otros resúmenes
cuentan generaciones. Creación mide cierre a intención, respuesta
mide intención a registro de respuesta y entrega mide listo a primera intención de
entregar. La custodia parte del último intento. La latencia interna de GitHub
queda sin dato. `null` indica dato ausente o relojes incompatibles y `-1`
seguimiento censurado con inicio observado y sin final. El resumen usa rango
superior para p50 y p90. Mide aparte el coste de invocar la CLI con arranque.
No sumes intervalos solapados. El ahorro por preparar durante la dirigida
está acotado por la menor duración entre preparación y espera disponible.
