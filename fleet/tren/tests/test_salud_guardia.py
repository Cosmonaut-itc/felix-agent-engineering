"""Sin red ni agente instalado. Sólo procesos Python de prueba y fotos en memoria."""
from contextlib import ExitStack
from dataclasses import replace
import json
import os
import subprocess
import tempfile
from pathlib import Path
import runpy
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import guardia as g
import salud_guardia as s


def respuesta(decision="reanudar", pr="7"):
    propuesta = {"accion": "juicio", "motivo": "PRIVADO", "comando": [
        "juicio", "--repo", s.REPO, "--pr", pr, "--decision", decision, "--motivo", "PRIVADO"]}
    return json.dumps({"is_error": False, "result": "PRIVADO\n" + json.dumps(propuesta)})


class Salud(unittest.TestCase):
    def setUp(self):
        seleccion = patch.object(s, "seleccionar_cli", return_value="/doble/claude")
        self.which = seleccion.start()
        self.addCleanup(seleccion.stop)
        # La ruta de autenticación sale de los ajustes del HOME que corre la sonda: uno vacío.
        hogar = tempfile.TemporaryDirectory()
        self.addCleanup(hogar.cleanup)
        entorno = patch.dict(os.environ, HOME=hogar.name)
        entorno.start()
        self.addCleanup(entorno.stop)
        os.environ.pop("CLAUDE_CONFIG_DIR", None)

    def consultar(self, agente, segunda=None):
        with ExitStack() as pila:
            for nombre in ("leer", "estado_tick", "candado_tomado", "directorio_estado", "Ledger",
                           "notificar_macos", "anotar", "guardar", "ejecutar_juicio", "pasada",
                           "lanzar_caso", "aplicar_juicio", "directorio_guardia", "atomico"):
                pila.enter_context(patch.object(g, nombre, side_effect=AssertionError(nombre)))
            fotos = pila.enter_context(patch.object(s, "lectura", side_effect=[
                s.lectura(), segunda if segunda is not None else s.lectura()]))
            lanzar = pila.enter_context(patch.object(g, "lanzar_agente", side_effect=[
                g.ResultadoAgente("proceso", 0, "2.1.345 (Claude Code)\n"), agente]))
            informe = s.comprobar()
            self.assertEqual(lanzar.call_count, 2)
            self.assertEqual(lanzar.call_args_list[0].args[0], ["/doble/claude", "--version"])
            self.argv, plazo, _ = lanzar.call_args.args
            self.assertEqual(self.argv[0], "/doble/claude")
            self.assertEqual(plazo, 900)
            self.assertEqual(informe["version"], "2.1.345")
            self.assertGreaterEqual(informe["duracion_s"], 0)
            for texto in ("PRIVADO", "--", "juicio ", "reanudar", "result\"", "costo", "/"):
                self.assertNotIn(texto, json.dumps(informe))
            if informe["resultado"] == "vigente":
                self.assertEqual(fotos.call_count, 2)
            return informe["resultado"]

    def test_perfil_y_expediente(self):
        self.assertEqual(self.consultar(g.ResultadoAgente("proceso", 0, respuesta())), "vigente")
        self.assertEqual(self.argv[self.argv.index("--tools")+1], "")
        self.assertNotIn("Bash", str(self.argv))
        with patch.object(g, "directorio_estado", return_value=Path("sintetico")):
            real = g.agente_defecto({}, g.AJUSTES)
        for opcion in ("--model", "--effort", "--output-format", "--max-budget-usd", "--permission-mode"):
            self.assertEqual(self.argv[self.argv.index(opcion)+1], real[real.index(opcion)+1])
        for opcion in ("--safe-mode", "--no-session-persistence", "--strict-mcp-config",
                       "--disable-slash-commands", "--setting-sources"):
            self.assertIn(opcion, self.argv)
        self.assertIn(s.lectura()["foto"].entradas[-1].entrega.recibo, self.argv[2])

    def test_rechazo_y_formato(self):
        for salida, esperado in [(respuesta("expulsar"), "fuera-de-lista"),
                                 (respuesta(pr="8"), "fuera-de-lista"),
                                 ('{"accion":"escalar","motivo":"PRIVADO"}', "escalo"),
                                 ("["*5000, "respuesta-invalida"), ("PRIVADO", "respuesta-invalida"),
                                 ('{"is_error":true,"result":"PRIVADO"}', "respuesta-invalida")]:
            with self.subTest(esperado=esperado):
                self.assertEqual(self.consultar(g.ResultadoAgente("proceso", 0, salida)), esperado)
        self.assertEqual(self.consultar(g.ResultadoAgente("proceso", 1, respuesta())), "salida-1")
        self.assertEqual(self.consultar(g.ResultadoAgente("plazo", None)), "plazo")

    def test_head_y_recibos(self):
        agente = g.ResultadoAgente("proceso", 0, respuesta())
        nueva = s.lectura(cambio=True)
        self.assertEqual(self.consultar(agente, nueva), "episodio-cambio")
        vieja, actual = nueva["foto"].entradas
        for entradas in ((actual,), (vieja, vieja, actual), (replace(vieja, tren="ausente"), actual)):
            foto = replace(nueva["foto"], entradas=entradas)
            self.assertEqual(self.consultar(agente, dict(nueva, foto=foto)), "juicio-pendiente")

    def test_foto_incompleta_o_caducada(self):
        agente = g.ResultadoAgente("proceso", 0, respuesta())
        for cambio in (dict(vigentes=set()), dict(de_felix=True), dict(decision_pendiente=True),
                       dict(seq=0), dict(ultimo_tick=s.AHORA-1), dict(seq=None)):
            self.assertEqual(self.consultar(agente, dict(s.lectura(), **cambio)), "juicio-pendiente")
        for cambio in (dict(origen=999), dict(admitidas=set()), dict(permitidas=())):
            otra = s.lectura()
            otra["casos"][0].update(cambio)
            esperado = "juicio-pendiente" if "origen" in cambio else "episodio-no-vigente"
            self.assertEqual(self.consultar(agente, otra), esperado)
        for ultimo in (None, s.AHORA-901):
            self.assertEqual(self.consultar(agente, dict(s.lectura(), ultimo_tick=ultimo)), "tick-detenido")
        self.assertEqual(self.consultar(agente, {}), "juicio-pendiente")
        foto = s.lectura()["foto"]
        entrada, = foto.entradas
        for alterada in (replace(entrada, caducada=s.AHORA), replace(entrada, tren="otro"),
                         replace(entrada, entrega=replace(entrada.entrega, repo="otro"))):
            otra = dict(s.lectura(), foto=replace(foto, entradas=(alterada,)))
            self.assertEqual(self.consultar(agente, otra), "juicio-pendiente")

    def test_argumentos_adicionales_no_lanzan(self):
        with patch.object(sys, "argv", ["salud_guardia.py", "--comprobar", "PRIVADO"]), \
                patch.object(sys, "path", sys.path.copy()), patch.object(g, "lanzar_agente") as lanzar:
            with self.assertRaises(SystemExit) as salida:
                runpy.run_path(s.__file__, run_name="__main__")
            self.assertEqual(salida.exception.code, 2)
            lanzar.assert_not_called()

    def test_indicios_por_canal_con_proceso_doble(self):
        salida = json.dumps({"is_error": True, "result": "quota exceeded PRIVADO"})
        programa = f"import sys; print({salida!r}); sys.stderr.write('rate limit PRIVADO'); sys.exit(1)"
        agente = g.lanzar_agente([sys.executable, "-c", programa], 5, Path.cwd())
        datos = g.indicadores(agente)
        self.assertEqual(datos["error_cli"], "indicio-cuota")
        self.assertEqual(datos["stderr"], "indicio-tasa")
        self.assertEqual(datos["diagnostico_cli"], "indeterminado")
        self.assertNotIn("PRIVADO", str(datos))

    def test_canales(self):
        for mensaje, stderr, esperado in [
                ("quota exceeded PRIVADO", "no clasificado", "indicio-cuota"),
                ("rate limit", "", "indicio-tasa"),
                ("max budget exceeded", "", "indicio-presupuesto"),
                ("unknown option", "no clasificado", "unknown option"),
                ("quota exceeded", "rate limit", "indeterminado"),
                ("quota exceeded rate limit", "", "indeterminado"),
                ("PRIVADO", "", "salida-1")]:
            salida = json.dumps({"is_error": True, "result": mensaje})
            self.assertEqual(self.consultar(g.ResultadoAgente("proceso", 1, salida, stderr)), esperado)

    def test_limites_y_ausencia(self):
        cwd = Path.cwd()
        for ruta, carpeta, esperado in [("./no-existe", cwd, "ausente"),
                                        (sys.executable, cwd/"no-existe", "lanzamiento"),
                                        (".", cwd, "lanzamiento")]:
            self.assertEqual(self.consultar(g.lanzar_agente([ruta], 4, carpeta)), esperado)
        for extra in (0, 1):
            programa = ("import sys; sys.stderr.buffer.write(b'x'*%d); sys.stdout.buffer.write(b'x'*%d)"
                        % (g.MAX_STDERR+extra, g.MAX_STDOUT+extra))
            agente = g.lanzar_agente([sys.executable, "-c", programa], 5, cwd)
            self.assertEqual((agente.stdout_truncado, agente.stderr_truncado), (bool(extra), bool(extra)))
            self.assertEqual(self.consultar(agente), "respuesta-invalida")

    def test_version_no_es_texto_libre(self):
        with patch.object(g, "lanzar_agente", return_value=g.ResultadoAgente(
                "proceso", 0, "2.1.345 PRIVADO")) as lanzar:
            informe = s.comprobar()
            self.assertIsNone(informe["version"])
            self.assertNotIn("PRIVADO", str(informe))
            lanzar.assert_called_once()

    def test_primera_invalida_no_consulta(self):
        for campo, valor in (("foto", None), ("vigentes", set()), ("seq", 9), ("seq", True),
                             ("de_felix", True), ("decision_pendiente", True),
                             ("ultimo_tick", s.AHORA-901), ("ultimo_tick", float("nan")),
                             ("ultimo_tick", s.AHORA+1), ("casos", [])):
            self.sin_consulta(dict(s.lectura(), **{campo: valor}))
        for campo, valor in (("recibos", {}), ("origen", -1), ("origen", 13), ("origen", True),
                             ("desde", float("inf")), ("permitidas", ()), ("admitidas", set()),
                             ("contexto", {"dato": "PRIVADO"}), ("utiles", ())):
            foto = s.lectura()
            foto["casos"][0][campo] = valor
            self.sin_consulta(foto)
        self.sin_consulta({})
        self.sin_consulta(None)

    def sin_consulta(self, primera):
        with self.subTest(primera=primera), patch.object(s, "lectura", side_effect=[primera, s.lectura()]), \
                patch.object(g, "lanzar_agente", side_effect=[
                    g.ResultadoAgente("proceso", 0, "1.2.3"), g.ResultadoAgente("proceso", 0, respuesta())
                ]) as lanzar:
            informe = s.comprobar()
            self.assertFalse(any("-p" in llamada.args[0] for llamada in lanzar.call_args_list))
            self.assertIn(informe["resultado"], ("juicio-pendiente", "tick-detenido"))
            self.assertNotIn("PRIVADO", json.dumps(informe, allow_nan=False))

    def test_cronologia(self):
        agente = g.ResultadoAgente("proceso", 0, respuesta())
        for instante in (s.AHORA-1800, s.AHORA+10, float("nan")):
            foto = s.lectura()
            entrada, = foto["foto"].entradas
            foto["foto"] = replace(foto["foto"], entradas=(replace(entrada, recibida=instante),))
            foto["casos"][0]["contexto"]["retencion"]["entregas"][0]["recibida"] = instante
            self.sin_consulta(foto)
            self.assertEqual(self.consultar(agente, foto), "juicio-pendiente")
        juicio = {"decision": "reanudar", "pr": 7}
        for ahora in (float("nan"), float("inf"), s.AHORA-1):
            self.assertEqual(s.contrastar(s.lectura(), s.lectura(), juicio, ahora), "juicio-pendiente")
        for cambio in (dict(seq=11), dict(ultimo_tick=s.AHORA+5)):
            self.assertEqual(self.consultar(agente, dict(s.lectura(), **cambio)), "juicio-pendiente")
        nueva = s.lectura(True)
        nueva["seq"] = 12
        self.assertEqual(self.consultar(agente, nueva), "juicio-pendiente")

    def test_propuesta_unica(self):
        propuesta = json.loads(respuesta())["result"].splitlines()[-1]
        for texto, esperado in [(propuesta+"\n"+propuesta, "respuesta-invalida"),
                                (propuesta+"\nPRIVADO", "respuesta-invalida"),
                                ("narrativa\n"+propuesta, "vigente"),
                                ("narrativa\n```json\n"+propuesta+"\n```", "vigente")]:
            for salida in (texto, json.dumps(dict(is_error=False, result=texto))):
                with self.subTest(texto=texto, salida=salida):
                    self.assertEqual(g.leer_respuesta(salida), json.loads(propuesta))
                    self.assertEqual(self.consultar(g.ResultadoAgente("proceso", 0, salida)), esperado)

    def test_result_en_bytes_y_codigos(self):
        prefijo = "quota exceeded "
        limite = prefijo + "x" * (g.MAX_STDERR - len(prefijo) - 2) + "é"
        for codigo in (0, 1, 2):
            for mensaje in (limite, limite+"x", limite[:-1]+"xé", limite+" rate limit"):
                salida = json.dumps(dict(is_error=True, result=mensaje))
                agente = g.ResultadoAgente("proceso", codigo, salida)
                datos = g.indicadores(agente)
                recorte = mensaje != limite
                esperado = "indeterminado" if recorte else "indicio-cuota"
                with self.subTest(codigo=codigo, longitud=len(mensaje.encode())):
                    self.assertEqual(datos["diagnostico_cli"], esperado)
                    self.assertEqual(datos.get("result_truncado", False), recorte)
                    self.assertEqual(self.consultar(agente), esperado if codigo else "respuesta-invalida")
            self.assertEqual(self.consultar(g.ResultadoAgente("proceso", codigo, respuesta())),
                             ("vigente", "salida-1", "salida-agente")[codigo])
        self.assertEqual(g.diagnostico(b"rate limit unknown option"), "indeterminado")

    def test_primera_ruta_presente_no_admite_sustituto(self):
        with tempfile.TemporaryDirectory() as directorio:
            raiz = Path(directorio)
            otra = raiz / "otra"
            otra.mkdir()
            doble = raiz / "claude"
            suplente = otra / "claude"
            env = dict(PATH=directorio, HOME=directorio, TMPDIR=directorio)
            for caso in ("ausente", "sin-permiso", "interprete", "sin-permiso-con-suplente",
                         "interprete-con-suplente"):
                if caso != "ausente":
                    doble.write_text(f"#!{raiz}/PRIVADO\n")
                    doble.chmod(0o700 if caso.startswith("interprete") else 0o600)
                if caso.endswith("suplente"):
                    suplente.write_text(f"#!{sys.executable}\nprint('1.2.3')\n")
                    suplente.chmod(0o700)
                    env["PATH"] = os.pathsep.join((directorio, str(otra)))
                with self.subTest(caso=caso):
                    proceso = subprocess.run([sys.executable, "-I", "-B", s.__file__, "--comprobar"],
                                             env=env, cwd=raiz, capture_output=True, timeout=10)
                    self.assertEqual(proceso.returncode, 1)
                    self.assertEqual(proceso.stderr, b"")
                    self.assertNotRegex(proceso.stdout.decode(), "PRIVADO|/|--")
                    informe = json.loads(proceso.stdout)
                    self.assertEqual(informe["etapa"], "version")
                    self.assertEqual(informe["resultado"], "ausente" if caso == "ausente" else "lanzamiento")

    def test_numeros_no_finitos(self):
        propuesta = json.loads(respuesta())["result"].splitlines()[-1]
        for numero in ("NaN", "Infinity", "-Infinity", "1e999"):
            extra = '{"meta":[{"dato":' + numero + '}],'
            directa = extra + propuesta[1:]
            for salida in (directa, extra + respuesta()[1:], "previo\n"+directa,
                           json.dumps(dict(result=directa)),
                           json.dumps(dict(result="previo\n```json\n"+directa+"\n```"))):
                with self.subTest(numero=numero, salida=salida):
                    self.assertEqual(g.leer_respuesta(salida)["accion"], "juicio")
                    self.assertEqual(self.consultar(g.ResultadoAgente("proceso", 0, salida)), "respuesta-invalida")

    def test_unicode_y_estructura(self):
        propuesta = json.loads(respuesta())["result"].splitlines()[-1]
        for texto in (r"\ud800", r"\udfff"):
            directa = propuesta.replace("PRIVADO", texto)
            for salida in (directa, json.dumps(dict(result=directa)),
                           '{"'+texto+'":0,'+respuesta()[1:], '{"meta":["'+texto+'"],'+propuesta[1:]):
                with self.subTest(salida=salida):
                    self.assertEqual(self.consultar(g.ResultadoAgente("proceso", 0, salida)), "respuesta-invalida")
        for texto in (r"\ud83d\ude80", "acción 🚀"):
            salida = propuesta.replace("PRIVADO", texto)
            self.assertEqual(self.consultar(g.ResultadoAgente("proceso", 0, salida)), "vigente")
        for caso, meta in (("duplicada", r'{"a":1,"\u0061":2}'), ("profunda", "["*5000+"0"+"]"*5000)):
            with self.subTest(caso=caso):
                salida = '{"meta":'+meta+','+propuesta[1:]
                self.assertEqual(self.consultar(g.ResultadoAgente("proceso", 0, salida)), "respuesta-invalida")
        for niveles, esperado in ((127, "vigente"), (128, "respuesta-invalida")):
            meta = "["*niveles+"0"+"]"*niveles
            salida = '{"meta":'+meta+','+propuesta[1:]
            self.assertEqual(self.consultar(g.ResultadoAgente("proceso", 0, salida)), esperado)

    def test_stderr_con_codigo_cero(self):
        for texto, recorte, esperado in (("PRIVADO", False, "vigente"),
                                         ("quota exceeded", False, "vigente"),
                                         ("quota exceeded rate limit PRIVADO", False, "indeterminado"),
                                         ("PRIVADO", True, "indeterminado")):
            for etapa in ("version", "consulta"):
                with self.subTest(texto=texto, etapa=etapa):
                    fases = [g.ResultadoAgente("proceso", 0, salida,
                                               g.diagnostico(texto.encode()) if nombre == etapa else "",
                                               stderr_truncado=recorte and nombre == etapa)
                             for nombre, salida in (("version", "1.2.3"), ("consulta", respuesta()))]
                    with patch.object(g, "lanzar_agente", side_effect=fases) as lanzar:
                        informe = s.comprobar()
                    self.assertNotRegex(json.dumps(informe), "PRIVADO|reanudar|/|--")
                    self.assertEqual(informe["resultado"], esperado)
                    if esperado == "indeterminado":
                        self.assertEqual(informe["etapa"], etapa)
                        self.assertEqual(lanzar.call_count, 1 if etapa == "version" else 2)

    def test_cli_aislado_concurrente(self):
        with tempfile.TemporaryDirectory() as directorio:
            raiz = Path(directorio)
            doble = raiz / "claude"
            hogar = raiz / "hogar"
            hogar.mkdir()
            with os.fdopen(os.open(doble, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o700), "w") as archivo:
                # Evita que Python escriba bytecode en HOME antes de comprobar que está vacío.
                archivo.write(f"""#!{sys.executable} -B
import os, sys
from pathlib import Path
assert sys.stdin.read() == ''
assert 'PRIVADO' not in os.environ
home = Path(os.environ['HOME']).resolve()
assert home != Path.cwd() and home != Path({str(hogar)!r}).resolve()
assert Path(os.environ['TMPDIR']).resolve() == home
assert os.environ['PATH'] == '/usr/bin:/bin'
assert not list(home.iterdir()) and not os.listdir()
(home/'marca').touch(exist_ok=False)
Path('marca').touch(exist_ok=False)
if sys.argv[1:] == ['--version']:
    print('1.2.3')
else:
    assert sys.argv[1:] == ['-p', {s.consulta(s.lectura()['casos'][0])[2]!r},
        '--model', 'claude-sonnet-5-6', '--effort', 'medium', '--output-format', 'json',
        '--max-budget-usd', '1.5', '--safe-mode', '--setting-sources', 'project',
        '--no-session-persistence', '--tools', '', '--permission-mode', 'dontAsk',
        '--disable-slash-commands', '--strict-mcp-config']
    print({respuesta()!r})
""")
            env = dict(PATH=directorio, HOME=str(hogar), PRIVADO="PRIVADO", TMPDIR=directorio)
            argv = [sys.executable, "-I", "-B", s.__file__, "--comprobar"]
            with subprocess.Popen(argv, env=env, cwd=raiz, stdout=subprocess.PIPE,
                                  stderr=subprocess.PIPE) as primero:
                segundo = subprocess.run(argv, cwd=raiz, capture_output=True, env=env, timeout=10)
                out, err = primero.communicate(timeout=10)
            for rc, stdout, stderr in ((primero.returncode, out, err),
                                       (segundo.returncode, segundo.stdout, segundo.stderr)):
                self.assertEqual(stderr, b"")
                self.assertEqual(rc, 0, stdout)
                self.assertEqual(len(stdout.splitlines()), 1)
                self.assertNotRegex(stdout.decode(), "PRIVADO|juicio|--repo|ejemplo")
                self.assertEqual(json.loads(stdout)["resultado"], "vigente")
            self.assertEqual(list(hogar.iterdir()), [])
            self.assertEqual(set(raiz.iterdir()), {doble, hogar})

    def test_servicio_hereda_entorno_y_ruta_de_autenticacion_sin_herramientas(self):
        with tempfile.TemporaryDirectory() as directorio:
            raiz = Path(directorio)
            hogar = raiz / "hogar"
            (hogar / ".claude").mkdir(parents=True)
            ruta = {"apiKeyHelper": "ayudante key", "env": {"ANTHROPIC_BASE_URL": "http://proxy.invalid:1"}}
            (hogar / ".claude/settings.json").write_text(json.dumps(
                dict(ruta, permissions={"allow": ["Bash(*)"]}, env=dict(ruta["env"], ANTHROPIC_API_KEY="SECRETO"))))
            antes = sorted(p.relative_to(hogar) for p in hogar.rglob("*"))
            doble = raiz / "bin" / "claude"
            doble.parent.mkdir()
            with os.fdopen(os.open(doble, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o700), "w") as archivo:
                archivo.write(f"""#!{sys.executable} -B
import json, os, sys
from pathlib import Path
assert sys.stdin.read() == ''
assert os.environ['HOME'] == {str(hogar)!r} and os.environ['SERVICIO'] == 'unidad'
assert os.environ['PATH'] == {str(doble.parent)!r}
assert Path.cwd().resolve() not in (Path({str(hogar)!r}).resolve(), Path({directorio!r}).resolve())
assert not os.listdir()
if sys.argv[1:] == ['--version']:
    print('1.2.3')
else:
    argv = sys.argv[1:]
    assert argv[argv.index('--tools') + 1] == '' and '--allowedTools' not in argv and 'Bash' not in argv
    assert argv[argv.index('--setting-sources') + 1] == 'project' and '--safe-mode' in argv
    assert json.loads(argv[argv.index('--settings') + 1]) == {ruta!r}
    assert 'SECRETO' not in str(argv)
    print({respuesta()!r})
""")
            env = dict(PATH=str(doble.parent), HOME=str(hogar), SERVICIO="unidad")
            for argv, codigo in (([], 2), (["--servicio"], 2), (["--comprobar", "--servicio", "x"], 2),
                                 (["--servicio", "--comprobar"], 2), (["--comprobar", "--servicio"], 0)):
                with self.subTest(argv=argv):
                    proceso = subprocess.run([sys.executable, "-I", "-B", s.__file__, *argv], env=env,
                                             cwd=raiz, capture_output=True, timeout=10)
                    self.assertEqual((proceso.returncode, proceso.stderr), (codigo, b""), proceso.stdout)
            informe = json.loads(proceso.stdout)
            self.assertEqual((informe["resultado"], informe["version"], informe["etapa"]), ("vigente", "1.2.3", "consulta"))
            self.assertNotRegex(proceso.stdout.decode(), "SECRETO|proxy|ayudante|/|--")
            self.assertEqual(sorted(p.relative_to(hogar) for p in hogar.rglob("*")), antes)
            self.assertEqual(sorted(p.name for p in raiz.iterdir()), ["bin", "hogar"])

    def test_ruta_de_autenticacion_del_padre_solo_en_modo_servicio(self):
        # La sonda aislada no hereda la identidad del anfitrión aunque su HOME la tenga (SEN-9722).
        with tempfile.TemporaryDirectory() as directorio:
            raiz = Path(directorio)
            hogar = raiz / "hogar"
            (hogar / ".claude").mkdir(parents=True)
            ruta = {"apiKeyHelper": "/marca/ayudante", "env": {"ANTHROPIC_BASE_URL": "http://marca.invalid:1"}}
            (hogar / ".claude/settings.json").write_text(json.dumps(
                dict(ruta, model="x", env=dict(ruta["env"], ANTHROPIC_API_KEY="SECRETO"))))
            antes = sorted(p.relative_to(hogar) for p in hogar.rglob("*"))
            registro = raiz / "argv.jsonl"
            doble = raiz / "bin" / "claude"
            doble.parent.mkdir()
            with os.fdopen(os.open(doble, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o700), "w") as archivo:
                archivo.write(f"""#!{sys.executable} -B
import json, sys
if sys.argv[1:] == ['--version']:
    print('1.2.3')
else:
    with open({str(registro)!r}, 'a') as salida:
        salida.write(json.dumps(sys.argv[1:]) + '\\n')
    print({respuesta()!r})
""")
            def argv(settings):
                return ["-p", s.consulta(s.lectura()["casos"][0])[2], "--model", "claude-sonnet-5-6",
                        "--effort", "medium", "--output-format", "json", "--max-budget-usd", "1.5",
                        "--safe-mode", "--setting-sources", "project", *settings,
                        "--no-session-persistence", "--tools", "", "--permission-mode", "dontAsk",
                        "--disable-slash-commands", "--strict-mcp-config"]
            env = dict(PATH=str(doble.parent), HOME=str(hogar))
            for modo, esperado in ((["--comprobar"], argv([])),
                                   (["--comprobar", "--servicio"],
                                    argv(["--settings", json.dumps(ruta, sort_keys=True)]))):
                with self.subTest(modo=modo):
                    registro.unlink(missing_ok=True)
                    proceso = subprocess.run([sys.executable, "-I", "-B", s.__file__, *modo], env=env,
                                             cwd=raiz, capture_output=True, timeout=10)
                    self.assertEqual((proceso.returncode, proceso.stderr), (0, b""), proceso.stdout)
                    self.assertEqual([json.loads(linea) for linea in registro.read_text().splitlines()],
                                     [esperado])
            self.assertEqual(sorted(p.relative_to(hogar) for p in hogar.rglob("*")), antes)

    def test_seleccion_y_errores_locales(self):
        self.consultar(g.ResultadoAgente("proceso", 0, respuesta()))
        self.which.assert_called_once_with()
        self.which.return_value = None
        with patch.object(g, "lanzar_agente") as lanzar:
            self.assertEqual(s.comprobar()["resultado"], "ausente")
            lanzar.assert_not_called()
        self.which.side_effect = OSError("PRIVADO")
        informe = s.comprobar()
        self.assertEqual(informe["resultado"], "lanzamiento")
        self.assertNotIn("PRIVADO", str(informe))

    def test_reloj_invalido_no_lanza(self):
        with patch.object(s.time, "monotonic", return_value=float("nan")), \
                patch.object(g, "lanzar_agente", return_value=g.ResultadoAgente("proceso", 0, "1.2.3")) as lanzar:
            informe = s.comprobar()
            self.assertEqual(informe["resultado"], "juicio-pendiente")
            json.dumps(informe, allow_nan=False)
            lanzar.assert_not_called()

    def test_ambiguedad_en_json(self):
        propuesta = json.loads(respuesta())["result"].splitlines()[-1]
        doble = '{"accion":"escalar",' + propuesta[1:]
        for salida in (doble, json.dumps(dict(result=doble)),
                       '{"result":"otra",' + respuesta()[1:]):
            self.assertEqual(g.leer_respuesta(salida), json.loads(propuesta))
            self.assertEqual(self.consultar(g.ResultadoAgente("proceso", 0, salida)), "respuesta-invalida")

    def test_indicador_sin_texto_libre(self):
        self.assertEqual(self.consultar(g.ResultadoAgente("proceso", 1, stderr="PRIVADO")), "salida-1")
