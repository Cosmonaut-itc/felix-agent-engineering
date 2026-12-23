"""El tren real con un lanzador local que converge por evidencia y SHA."""
from dataclasses import replace
from itertools import count
import json
import os
from pathlib import Path
import shlex
import subprocess
import sys
import time
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import test_activo as activo
from test_hasito import CANDIDATO, GitFalso, RunnerFalso, suite_fixture
from test_tren import Aislado

from adaptadores import seleccionar
from adaptadores.hasito import Hasito, ResultadoInvalido
from dominio import Certificado, Decision, EsperandoCI, Pausa, ResultadoCI, Terminal, clave
from operador import Snapshots, lanzamiento_activo


PRODUCTOR = r'''
import json
from pathlib import Path
import sys
import time

raiz = Path(sys.argv[1])
argv = sys.argv[2:]
op, commit = argv[:2]

def valor(clave):
    return argv[argv.index(clave) + 1]

def registrar(nombre, valor):
    with (raiz / nombre).open('a') as archivo:
        archivo.write(json.dumps(valor) + '\n')

def esperar(predicado):
    limite = time.monotonic() + 15
    while not predicado():
        if time.monotonic() >= limite:
            sys.exit(2)
        time.sleep(.01)

evidencia = Path(valor('--evidencia')) / commit
evidencia.mkdir(parents=True, exist_ok=True)
cancelada = evidencia / 'cancelada'
if op == '--cancelar-suite':
    registrar('cancelaciones', argv)
    esperar(lambda: not (raiz / 'retener-cancelacion').exists())
    if (raiz / 'cancelacion-75').exists():
        sys.exit(75)
    cancelada.touch()
    print('SUITE cancelada despachos=1 tareas=1')
    sys.exit(0)

registrar('invocaciones', argv)
fallo = raiz / 'fallar-adelanto'
if fallo.exists():
    codigo = int(fallo.read_text())
    fallo.rename(raiz / 'adelanto-fallo')
    sys.exit(codigo)

try:
    (evidencia / 'unico').mkdir()
except FileExistsError:
    pass
else:
    registrar('despachos', argv)
esperar(lambda: (raiz / 'verde').exists() or cancelada.exists())
if cancelada.exists():
    sys.exit(3)
resultado = evidencia / 'resultado.json'
try:
    (evidencia / 'publicado').mkdir()
except FileExistsError:
    esperar(resultado.exists)
else:
    plantilla = json.loads((raiz / 'plantilla.json').read_text())
    for dato in [plantilla, *plantilla['partes']]:
        dato.update(sha=commit, base=valor('--base'))
    temporal = resultado.with_suffix('.tmp')
    temporal.write_text(json.dumps(plantilla))
    temporal.rename(resultado)
print(f'SUITE veredicto=0 resultado={resultado}')
'''


class Lanzador:
    def instalar(self):
        programa = self.raiz / "productor.py"
        programa.write_text(PRODUCTOR)
        self.lanzador = self.raiz / "run.sh"
        comando = shlex.join([sys.executable, str(programa), str(self.raiz)])
        self.lanzador.write_text('#!/bin/bash\nexec ' + comando + ' "$@"\n')
        (self.raiz / "plantilla.json").write_text(json.dumps(suite_fixture(CANDIDATO, 0, ())))
        self.procesos = []
        self.addCleanup(self.recoger)

    def recoger(self):
        (self.raiz / "retener-cancelacion").unlink(missing_ok=True)
        (self.raiz / "verde").touch()
        for proceso in self.procesos:
            try:
                proceso.wait(timeout=20)
            except subprocess.TimeoutExpired:
                proceso.kill()
                proceso.wait()
                self.fail("el lanzador de prueba no terminó")

    def leer(self, nombre):
        ruta = self.raiz / nombre
        return [json.loads(linea) for linea in ruta.read_text().splitlines()] if ruta.exists() else []

    def esperar(self, condicion):
        limite = time.monotonic() + 7
        while not condicion() and time.monotonic() < limite:
            time.sleep(.01)
        self.assertTrue(condicion())

    def adaptador(self, git, **config):
        adaptador = seleccionar({"lanzador": str(self.lanzador), **config}, git)
        adaptador.procesos = self.procesos
        return adaptador


class Flujos(Lanzador, unittest.TestCase):
    comando = activo.ActivoTests.comando
    commit = activo.ActivoTests.commit
    push = activo.ActivoTests.push
    ledger = activo.ActivoTests.ledger
    estado = activo.ActivoTests.estado

    def setUp(self):
        activo.ActivoTests.setUp(self)
        self.instalar()
        self.reloj = count(100)
        self.ci = "pendiente"
        original = self.contexto.observador.ci
        heads = {head for _, head in self.miembros}
        self.contexto.observador.ci = lambda repo, commit, rama=None: (
            original(repo, commit, rama) if commit in heads else
            ResultadoCI(self.ci, ("check",) if self.ci == "rojo" else ()))
        self.configurar(prelanzar=True)

    def configurar(self, **config):
        self.contexto.hasito = self.adaptador(self.contexto.git, **config)

    def tick(self):
        codigo, datos = self.contexto.tick(next(self.reloj))
        self.assertEqual(codigo, 0, datos)
        return datos

    def pedir_ci(self):
        for _ in range(8):
            datos = self.tick()
            trenes = self.estado().trenes
            if trenes and isinstance(trenes[0].fase, EsperandoCI):
                self.assertTrue(any(row["efecto"]["tipo"] == "solicitar-ci"
                                    and row["estado"] == "resultado" for row in datos["outbox"]))
                return trenes[0]
        self.fail("no se publicó el CI")

    def verde(self):
        self.ci = "verde"
        (self.raiz / "verde").touch()
        for _ in range(5):
            self.tick()
            fase = self.estado().trenes[0].fase
            if isinstance(fase, Certificado):
                return fase
        self.fail("no se certificó el lote")

    def confirmar_cancelacion(self, argv):
        estado = self.contexto.hasito.estado
        self.esperar(lambda: any(estado.glob("adelantos/*/*/*/cancelacion.json")))
        llamadas = self.leer("cancelaciones")
        self.assertTrue(llamadas)
        self.assertTrue(all(c == ["--cancelar-suite", *argv[1:]] for c in llamadas))

    def test_sin_clave_solicitar_ci_no_lanza_y_suite_conserva_argv(self):
        self.configurar()
        tren = self.pedir_ci()
        self.assertEqual(self.leer("invocaciones"), [])
        self.verde()
        c = tren.fase.candidato
        evidencia = self.contexto.hasito.estado / clave("suite", tren.id) / "evidencia"
        self.assertEqual(self.leer("invocaciones"), [
            ["--suite", c.C, "--perfil", "final", "--base", c.B, "--worktree",
             str(self.contexto.git.worktree(c.C)), "--evidencia", str(evidencia),
             "--nombre", "suite-" + tren.id]])

    def test_verde_despues_de_recrear_adaptador_reengancha_mismo_despacho(self):
        tren = self.pedir_ci()
        self.esperar(lambda: bool(self.leer("despachos")))
        argv, = self.leer("invocaciones")
        self.assertEqual(argv[:2], ["--suite", tren.fase.candidato.C])
        self.assertIn("--adelantar", argv)
        self.configurar(prelanzar=True)
        # Repetir la publicación tras recrear el adaptador encuentra el candado durable.
        with self.ledger() as ledger:
            adaptador = self.contexto.hasito
            adaptador.operador = Snapshots(ledger, activo.REPO, self.contexto.git, {})
            adaptador.prelanzar(tren.fase.candidato, tren.id)
        self.assertEqual(self.leer("invocaciones"), [argv])
        fase = self.verde()
        self.assertEqual(self.leer("invocaciones"), [argv, argv])
        self.assertEqual(self.leer("despachos"), [argv])
        evidencia = Path(argv[argv.index("--evidencia") + 1])
        self.assertEqual(Path(fase.suite), evidencia / tren.fase.candidato.C / "resultado.json")

    def test_ci_rojo_cancela_con_argv_guardado(self):
        self.pedir_ci()
        self.esperar(lambda: bool(self.leer("despachos")))
        argv, = self.leer("invocaciones")
        self.ci = "rojo"
        self.tick()
        self.assertIsInstance(self.estado().trenes[0].fase, Terminal)
        self.confirmar_cancelacion(argv)

    def test_la_cancelacion_no_lee_el_checkout(self):
        self.pedir_ci()
        self.esperar(lambda: bool(self.leer("despachos")))
        argv, = self.leer("invocaciones")
        self.ci = "rojo"
        with patch("adaptadores.hasito.__file__", "/no/existe/hasito.py"):
            self.tick()
        self.confirmar_cancelacion(argv)

    def test_ci_rojo_cierra_aunque_cancelacion_siga_trabajando_y_75_se_reintenta(self):
        self.pedir_ci()
        self.esperar(lambda: bool(self.leer("despachos")))
        argv, = self.leer("invocaciones")
        (self.raiz / "retener-cancelacion").touch()
        (self.raiz / "cancelacion-75").touch()
        self.ci = "rojo"
        self.tick()
        self.assertIsInstance(self.estado().trenes[0].fase, Terminal)
        self.esperar(lambda: bool(self.leer("cancelaciones")))
        estado = self.contexto.hasito.estado
        pedido, = estado.glob("adelantos/*/*/*/cancelar.json")
        acuse = pedido.with_name("cancelacion.json")
        self.assertFalse(acuse.exists())
        (self.raiz / "retener-cancelacion").unlink()
        self.esperar(lambda: not lanzamiento_activo(pedido.with_name("cancelando")))
        self.assertFalse(acuse.exists())
        (self.raiz / "cancelacion-75").unlink()
        self.configurar(prelanzar=True)
        self.tick()
        self.confirmar_cancelacion(argv)
        self.assertGreaterEqual(len(self.leer("cancelaciones")), 2)

    def test_apagar_la_clave_no_abandona_una_cancelacion_pendiente(self):
        self.pedir_ci()
        self.esperar(lambda: bool(self.leer("despachos")))
        argv, = self.leer("invocaciones")
        (self.raiz / "cancelacion-75").touch()
        self.ci = "rojo"
        self.tick()
        self.assertIsInstance(self.estado().trenes[0].fase, Terminal)
        self.esperar(lambda: bool(self.leer("cancelaciones")))
        pedido, = self.contexto.hasito.estado.glob("adelantos/*/*/*/cancelar.json")
        self.esperar(lambda: not lanzamiento_activo(pedido.with_name("cancelando")))
        self.assertFalse(pedido.with_name("cancelacion.json").exists())
        (self.raiz / "cancelacion-75").unlink()
        self.configurar(prelanzar=False)
        self.tick()
        self.confirmar_cancelacion(argv)
        self.assertGreaterEqual(len(self.leer("cancelaciones")), 2)
        self.esperar(lambda: not lanzamiento_activo(pedido.with_name("prelanzando")))

    def test_apagar_la_clave_antes_del_cierre_cancela_el_adelanto(self):
        self.pedir_ci()
        self.esperar(lambda: bool(self.leer("despachos")))
        argv, = self.leer("invocaciones")
        self.configurar(prelanzar=False)
        self.ci = "rojo"
        self.tick()
        self.assertIsInstance(self.estado().trenes[0].fase, Terminal)
        self.confirmar_cancelacion(argv)

    def test_apagar_la_clave_con_adelanto_vivo_confirma_el_mismo_despacho(self):
        self.pedir_ci()
        self.esperar(lambda: bool(self.leer("despachos")))
        argv, = self.leer("invocaciones")
        self.configurar(prelanzar=False)
        self.verde()
        self.assertEqual(self.leer("invocaciones"), [argv, argv])
        self.assertEqual(self.leer("despachos"), [argv])
        self.assertEqual(self.leer("cancelaciones"), [])

    def test_cancelacion_pendiente_conserva_snapshot_de_lote_terminal(self):
        commit = self.commit({"comun": "base\n", "run.sh": self.lanzador.read_text()},
                             padres=(self.B,))
        self.push(commit, "refs/heads/main")
        checkout = self.raiz / "operador"
        self.comando(self.origen, "worktree", "add", "--detach", str(checkout), commit)
        config = {"lanzador": str(checkout / "run.sh"), "checkout_operador": str(checkout),
                  "prelanzar": True}
        self.contexto.observador.config.update(config)
        self.configurar(**config)
        self.pedir_ci()
        self.esperar(lambda: bool(self.leer("despachos")))
        argv, = self.leer("invocaciones")
        (self.raiz / "cancelacion-75").touch()
        self.ci = "rojo"
        self.tick()
        cerrado = self.estado()
        self.assertIsInstance(cerrado.trenes[0].fase, Terminal)
        estado = self.contexto.hasito.estado
        registro, = (r.parent for r in estado.glob("adelantos/*/*/*/cancelar.json"))
        anterior = Path(json.loads((registro / "solicitud.json").read_text())["argv"][1]).parent
        (self.raiz / "verde").touch()
        self.esperar(lambda: not lanzamiento_activo(registro / "candado"))

        siguiente = self.commit({"comun": "base\n", "run.sh": self.lanzador.read_text()},
                                padres=(commit,))
        self.push(siguiente, "refs/heads/main")
        with self.ledger() as ledger:
            plazo_vencido = 100 + 2 * 24 * 60 * 60
            gestor = Snapshots(ledger, activo.REPO, self.contexto.git, config)
            gestor.preparar(siguiente)
            self.contexto.hasito.operador = gestor
            self.esperar(lambda: not lanzamiento_activo(registro / "candado"))
            gestor.limpiar(cerrado, (), plazo_vencido)
            self.assertTrue(anterior.is_dir())

            (self.raiz / "cancelacion-75").unlink()
            self.contexto.hasito.operador = Snapshots(ledger, activo.REPO, self.contexto.git, config)
            self.confirmar_cancelacion(argv)
            self.esperar(lambda: not lanzamiento_activo(registro / "candado"))
            gestor = Snapshots(ledger, activo.REPO, self.contexto.git, config)
            gestor.limpiar(cerrado, (), plazo_vencido)
            self.assertFalse(anterior.exists())

    def test_abortar_antes_del_ci_cancela(self):
        tren = self.pedir_ci()
        self.esperar(lambda: bool(self.leer("despachos")))
        argv, = self.leer("invocaciones")
        ahora = next(self.reloj)
        pausa = Pausa("infraestructura", detalle="ci-sin-resultado")
        estado = replace(self.estado(), pausa=pausa)
        with self.ledger() as ledger:
            ledger.guardar_paso(estado, (), ahora)
            ledger.registrar_decision(Decision("abortar", activo.REPO, tren.id, "abortar",
                                               None, "prueba", ahora,
                                               ledger.pausa_id(activo.REPO, estado), pausa))
        self.tick()
        self.assertEqual(self.estado().trenes[0].fase, Terminal("ABORTADO"))
        self.confirmar_cancelacion(argv)

    def verificar_fallo(self, codigo):
        (self.raiz / "fallar-adelanto").write_text(str(codigo))
        self.pedir_ci()
        self.esperar(lambda: (self.raiz / "adelanto-fallo").exists())
        self.assertIsInstance(self.estado().trenes[0].fase, EsperandoCI)
        self.assertIsNone(self.estado().pausa)
        self.verde()
        primero, segundo = self.leer("invocaciones")
        self.assertEqual(primero, segundo)
        self.assertEqual(self.leer("despachos"), [segundo])

    def test_prelanzador_75_no_pausa_el_lote(self):
        self.verificar_fallo(75)

    def test_prelanzador_64_no_pausa_el_lote(self):
        self.verificar_fallo(64)

    def test_prelanzador_no_pudo_arrancar_y_el_ci_se_publica(self):
        with patch.object(Hasito, "proceso_duradero", side_effect=OSError("sin proceso")):
            self.pedir_ci()
        self.assertEqual(self.leer("invocaciones"), [])
        self.verde()
        self.assertEqual(len(self.leer("despachos")), 1)


class Adaptador(Lanzador, Aislado):
    def setUp(self):
        super().setUp()
        self.instalar()
        self.git = GitFalso(self.raiz)
        self.hasito = self.adaptador(self.git, prelanzar=True)

    def test_reserva_boat_activa_en_prelanzamiento_y_confirmacion_con_snapshot(self):
        self.hasito = self.adaptador(self.git, prelanzar=True, reserva_boat=True)
        fijado = self.raiz / "snapshot" / "run.sh"
        entorno = {"PYTHONDONTWRITEBYTECODE": "1", "OTRA_VARIABLE": "valor"}
        self.hasito.operador = SimpleNamespace(repo="example/project", checkout=self.raiz,
            lanzador=Mock(return_value=str(fijado)), validar_guardado=Mock(),
            entorno_lanzador=Mock(return_value=entorno))
        with patch("adaptadores.hasito.subprocess.Popen") as popen:
            self.hasito.prelanzar(CANDIDATO, "lote")
        popen.assert_called_once()
        self.hasito.runner = Mock(side_effect=RunnerFalso(self.raiz))
        self.hasito.suite(CANDIDATO, "lote")
        self.hasito.runner.assert_called_once()
        esperado = dict(entorno, SEN_BOAT_PRIORIDAD="tren", SEN_BOAT_ESPERAR="180")
        for llamada in (popen.call_args, self.hasito.runner.call_args):
            self.assertEqual(llamada.args[0][1], str(fijado))
            self.assertEqual(llamada.kwargs["env"], esperado)
            self.assertTrue(llamada.kwargs["pass_fds"])
        self.assertEqual(entorno, {"PYTHONDONTWRITEBYTECODE": "1", "OTRA_VARIABLE": "valor"})

    def test_candidato_distinto_cancela_anterior_y_lanza_el_nuevo(self):
        nuevo = replace(CANDIDATO, C="e" * 40)
        self.hasito.prelanzar(CANDIDATO, "lote")
        self.esperar(lambda: bool(self.leer("despachos")))
        self.hasito.prelanzar(nuevo, "lote")
        self.esperar(lambda: len(self.leer("despachos")) == 2)
        self.assertEqual([args[1] for args in self.leer("despachos")], [CANDIDATO.C, nuevo.C])
        self.esperar(lambda: bool(self.leer("cancelaciones")))
        self.assertTrue(all(args[1] == CANDIDATO.C for args in self.leer("cancelaciones")))

    def test_repetir_prelanzar_y_cancelar_converge(self):
        self.hasito.prelanzar(CANDIDATO, "lote")
        self.hasito.prelanzar(CANDIDATO, "lote")
        self.esperar(lambda: bool(self.leer("despachos")))
        self.assertEqual(len(self.procesos), 1)
        tren = SimpleNamespace(id="lote")
        self.hasito.cancelar_corridas((tren,), ())
        self.esperar(lambda: any(self.hasito.estado.glob("adelantos/*/*/*/cancelacion.json")))
        previas = self.leer("cancelaciones")
        self.hasito.cancelar_corridas((tren,), ())
        self.hasito.prelanzar(CANDIDATO, "lote")
        self.assertEqual(self.leer("cancelaciones"), previas)
        self.assertEqual(len(self.leer("invocaciones")), 1)

    def test_confirma_con_mismo_lanzador_entorno_y_candado_del_snapshot(self):
        fijado = self.raiz / "fijado.sh"
        fijado.write_text(self.lanzador.read_text())
        entorno = dict(os.environ, PYTHONDONTWRITEBYTECODE="1")
        snapshot = SimpleNamespace(repo="example/project", checkout=self.raiz,
                                   lanzador=Mock(return_value=str(fijado)),
                                   validar_guardado=Mock(), entorno_lanzador=Mock(return_value=entorno))
        self.hasito.operador = snapshot
        self.hasito.prelanzar(CANDIDATO, "lote")
        self.esperar(lambda: bool(self.leer("despachos")))
        candado, = self.hasito.estado.glob("adelantos/*/*/*/candado")
        self.assertTrue(lanzamiento_activo(candado))

        def correr(argv, **opciones):
            self.assertEqual(argv[1], str(fijado))
            self.assertEqual(opciones["env"], entorno)
            fd, = opciones["pass_fds"]
            self.assertTrue(os.path.samestat(os.fstat(fd), candado.stat()))
            return subprocess.run(argv, **opciones)

        self.hasito.runner = correr
        (self.raiz / "verde").touch()
        _, resultado = self.hasito.suite(CANDIDATO, "lote")
        self.assertEqual(resultado.veredicto, "verde")
        snapshot.lanzador.assert_called_once()

    def test_reanudacion_conserva_adelantar_y_valida_el_recibo(self):
        argv = self.hasito.argv_suite(CANDIDATO, self.raiz, self.raiz, "suite-lote")
        orden = shlex.join([*argv, "--reanudar"])
        self.assertEqual(self.hasito.reanudacion(orden, argv, argv), (*argv, "--reanudar"))
        with self.assertRaises(ResultadoInvalido):
            self.hasito.reanudacion(orden, argv[:-1], argv[:-1])

    def test_reanudacion_admite_el_comando_que_emite_el_lanzador_con_espera_ci(self):
        argv = self.hasito.argv_suite(CANDIDATO, self.raiz, self.raiz, "suite-lote")
        orden = ["bash", "/otro/run.sh", "--suite", CANDIDATO.C, "--worktree", str(self.raiz),
                 "--base", CANDIDATO.B, "--perfil", "final", "--hosts", "auto",
                 "--nombre", "suite-lote", "--evidencia", str(self.raiz),
                 "--reanudar", "--adelantar", "--espera-ci", "15"]
        nuevo = self.hasito.reanudacion(shlex.join(orden), argv, argv)
        self.assertEqual(nuevo, (*argv[:2], *orden[2:]))
        for cambio in (orden[:-1] + ["x"], orden[:-3] + orden[-2:]):
            with self.assertRaises(ResultadoInvalido):
                self.hasito.reanudacion(shlex.join(cambio), argv, argv)

    def test_un_75_sin_linea_de_suite_es_un_aplazamiento_y_el_tick_siguiente_repite_el_comando(self):
        aviso = "suite: el despacho anterior no confirmó su parada; no se despacha de nuevo hasta confirmarla\n"
        normal = RunnerFalso(self.raiz)
        aplazados = [subprocess.CompletedProcess([], 75, "", aviso)]
        llamadas = []

        def runner(argv, **opciones):
            llamadas.append(tuple(argv))
            return aplazados.pop() if aplazados else normal(argv, **opciones)

        hasito = Hasito(self.raiz / "run.sh", self.git, runner)
        with self.assertRaises(ResultadoInvalido) as error:
            hasito.suite(CANDIDATO, "lote")
        self.assertEqual(error.exception.resultado.codigo, "despacho-aplazado")
        [registro] = hasito.estado.glob("*/intento-0")
        self.assertFalse((registro / "recibo.json").exists())
        self.assertEqual((registro / "lanzador.log").read_text(encoding="utf-8"), aviso)
        _, resultado = hasito.suite(CANDIDATO, "lote")
        self.assertEqual(resultado.veredicto, "verde")
        self.assertEqual(llamadas[0], llamadas[1])
        self.assertTrue((registro / "recibo.json").exists())

    def test_configuracion_acepta_solo_booleanos_y_caja_no_usa_la_clave(self):
        for invalido in ("true", 1, None):
            with self.subTest(valor=invalido), self.assertRaisesRegex(ValueError, "prelanzar-invalido"):
                self.adaptador(self.git, prelanzar=invalido)
        for config in ({"prelanzar": False}, {"adaptador": "caja", "prelanzar": True}):
            self.adaptador(self.git, **config).prelanzar(CANDIDATO, "lote")
        self.assertEqual(self.procesos, [])
