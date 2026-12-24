"""U4: sólo fixtures, runner falso y orígenes git locales. No ejecutar en la MacBook."""
from copy import deepcopy
from dataclasses import replace
import hashlib
from itertools import chain, count
import json
import os
from pathlib import Path
import shlex
import subprocess
import tempfile
import unittest
from unittest.mock import Mock, patch

import test_aterrizaje as git_fixtures
from test_tren import Aislado
from adaptadores import seleccionar
from adaptadores.hasito import (ErrorResultado, Hasito, ResultadoInvalido,
                                leer_repeticion, leer_suite)
from atribucion import planificar
from dominio import (LIMITE_LOTE, PLAZO_CI, Admitido, Candidato, Certificado, Completo, Congelado, Corriendo,
                     Decision, Diagnosticando, Efecto, Entrada, Entrega, EsperandoCI, Estado,
                     Evidencia, Fallo, Incompleto, Intento, Observacion, Repeticion,
                     Terminal, Tren, UnidadRepetida, VistaPR, clave, datos, desde_datos, paso,
                     recibo_ci, siguiente_lote)
from efectos import EfectoFallido, ejecutar
from git_ops import Publicado
from observador import Falso

B, C, T = "b" * 40, "c" * 40, "d" * 40
F = Fallo("tests/test_producto.py::test_caso[a, b=1]", "AssertionError: valor", "solo-candidato",
          "prueba", "validar", "parte-1", 10)
CANDIDATO = Candidato(B, tuple((i, str(i) * 40, str(i + 3) * 40) for i in (1, 2, 3)), C, T)


def suite_fixture(candidato=CANDIDATO, codigo=1, fallos=(F,), restantes=()):
    filas = [dict(unidad=f.unidad, check=f.check, etapa=f.etapa, parte=f.parte,
                  clase=f.clase, firma=f.firma, detalle=f.firma) for f in fallos]
    parte = dict(esquema="suite-resultado@1", sha=candidato.C, base=candidato.B,
        origen="parte-1", destino="destino-1", huella_plan="e" * 64,
        veredicto=codigo, etapas=[dict(id="validar", estado="producto" if codigo == 1 else "verde",
            checks=[dict(id="prueba", segundos=10, estado="producto" if codigo == 1 else "verde")])],
        solo_candidato=filas if codigo == 1 else [], tambien_base=filas if codigo == 0 else [],
        sospecha_arnes=[], restantes=list(restantes))
    return dict(esquema="suite-resultado@1", sha=candidato.C, base=candidato.B,
        veredicto=codigo, partes=[parte], solo_candidato=parte["solo_candidato"],
        tambien_base=parte["tambien_base"], sospecha_arnes=[], restantes=list(restantes), reanudar=None)


def suite_con_caso(check_s, testigos, fallo=F):
    """El check entero dura `check_s`; `testigos` son sus rondas, como las publica el candidato."""
    r = suite_fixture(fallos=(fallo,))
    r["partes"][0]["etapas"][0]["checks"][0].update(
        segundos=check_s, corridas=dict(candidato=dict(testigos=testigos)))
    return r


def suite_cortada_fixture():
    """El rojo de una parte cortó a la otra: veredicto 1, parte en 75, interrupción en arnés."""
    r = suite_fixture(restantes=("check-pendiente",))
    cortada = dict(deepcopy(r["partes"][0]), origen="parte-2", destino="destino-2", veredicto=75,
        etapas=[dict(id="estaticos", estado="arnés",
                     checks=[dict(id="lint", segundos=7, estado="verde")])],
        solo_candidato=[])
    r["partes"].append(cortada)
    r["sospecha_arnes"] = [
        dict(check="", unidad="", etapa="", motivo="interrumpido", detalle="SIGTERM"),
        dict(check=None, motivo="transporte", detalle="wait salió con 130")]
    cortada["sospecha_arnes"] = r["sospecha_arnes"][:1]
    return r


def repeticion_fixture(origen, commit, candidato=CANDIDATO, fallo=F, valores=("falla", "falla"),
                       *, testigo="junit", protocolo=None):
    cobertura = dict(pedidos=2, observados=2, testigo=testigo, completa=True)
    if protocolo is not None:
        cobertura["protocolo"] = protocolo
    return dict(esquema="suite-repeticion@1", sha=commit,
        origen=dict(ruta=str(origen), sha256=hashlib.sha256(Path(origen).read_bytes()).hexdigest(),
                    sha=candidato.C, base=candidato.B), veces=2, nombre="diag-fixture", veredicto=
                    1 if "falla" in valores else 0, completa=True, reanudar=None,
        unidades=[dict(unidad=fallo.unidad, check=fallo.check, etapa=fallo.etapa, parte=fallo.parte,
            firma_origen=fallo.firma, definicion="f" * 64,
            cobertura=cobertura,
            intentos=[dict(n=n, veredicto=v, firma=fallo.firma if v == "falla" else "", duracion_s=3,
                parte=fallo.parte, destino="destino-1", huella_entorno="a" * 64, motivo="", ensayo=str(n) * 16)
                for n, v in enumerate(valores, 1)])])


class GitFalso:
    procedencia = False  # Sin recuperar_main, como GitTren de N.

    def __init__(self, raiz):
        self.raiz = raiz
        self.armados = []
        self.commits = {}

    def worktree(self, commit):
        return self.raiz / "worktrees" / commit

    def publicar(self, tren_id, commit):
        return Publicado("refs/heads/tren/" + tren_id, commit)

    def armar(self, base, miembros):
        miembros = tuple(miembros)
        self.armados.append(miembros)
        commit = clave("subconjunto", base, miembros)[:40]
        self.commits[commit] = tuple(pr for pr, _ in miembros)
        return Candidato(base, tuple((pr, head, commit) for pr, head in miembros), commit, T)


class RunnerFalso:
    """Ninguna rama alcanza run.sh, red ni Pueue."""
    def __init__(self, raiz, candidato=CANDIDATO):
        self.raiz = raiz
        self.candidato = candidato
        self.llamadas = []
        self.responder = lambda argv: suite_fixture(candidato, 0, ())

    def __call__(self, argv, **kwargs):
        self.llamadas.append(tuple(argv))
        r = self.responder(argv)
        if r["veredicto"] == 64:
            return subprocess.CompletedProcess(argv, 64, "rechazo de política\n", "detalle del rechazo\n")
        if r["veredicto"] == 3:
            return subprocess.CompletedProcess(argv, 3, "SUITE cancelada fuera del lanzador\n", "")
        rep = "--repetir" in argv
        carpeta = self.raiz / clave(argv[argv.index("--evidencia") + 1], rep)
        carpeta.mkdir(exist_ok=True)
        archivo = carpeta / ("repeticion.json" if rep else "resultado.json")
        if r["veredicto"] == 75:
            r["reanudar"] = shlex.join([a for a in argv if a != "--reanudar"] + ["--reanudar"])
        archivo.write_text(json.dumps(r), encoding="utf-8")
        etiqueta, campo = ("REPETICION", "repeticion") if rep else ("SUITE", "resultado")
        return subprocess.CompletedProcess(argv, r["veredicto"],
            "{} veredicto={} {}={}\n".format(etiqueta, r["veredicto"], campo, archivo), "")


def verificar_rechazo(caso, tipo, configurar, recuperacion=False, decision="reanudar", codigo=64,
                      detalle=None, relanzamientos_previos=0):
    """Contrato operativo compartido: cada adaptador conserva su productor falso."""
    from dominio import Decision, intento_suite
    from coordinadores import ejecutar_tick
    from ledger import Ledger
    from observador import Falso
    from operativo import tick
    ejecutar_resultado = getattr(caso, "ejecutar_hasta_resultado",
                                 lambda llamar, *args: llamar(*args))
    entradas = tuple(Entrada(Entrega("example/project", pr, head, "apto", "dirigida"), pr,
                             Admitido(), pr, tren="lote")
                     for pr, head, _ in CANDIDATO.eslabones)
    inicial = Estado("example/project", entradas,
        (Tren("lote", tuple(e.entrega.recibo for e in entradas), EsperandoCI(CANDIDATO)),))
    obs = Observacion(100, B, tuple(VistaPR(e.entrega.pr, e.entrega.head,
        apto=True, hallazgos=0, dirigida=True, ci="verde", conflicto=False) for e in entradas),
        ci_candidato="verde", costo_suite_sana_s=10000, ci_recibo="recibo-ci")
    actual, efectos = paso(inicial, obs)
    efecto = efectos[0]
    if tipo != "iniciar-suite":
        configurar("75" if tipo == "reanudar-suite" else "rojo")
        llegada = ejecutar_resultado(ejecutar, efecto, actual, obs, caso.git, caso.adaptador)
        actual, efectos = paso(actual, llegada.observacion)
        if tipo == "reanudar-suite":
            obs = replace(obs, ahora=actual.trenes[0].fase.esperar_hasta)
            actual, efectos = paso(actual, obs)
        efecto = efectos[0]
        caso.assertEqual(efecto.tipo, tipo)
    anterior = actual.trenes[0].fase
    if detalle is None:
        detalle = "lanzador-rechazo" if codigo == 64 else "salida-sin-recibo"
    if relanzamientos_previos:
        actual = replace(actual, trenes=(replace(actual.trenes[0],
            relanzamientos_automaticos=relanzamientos_previos),))
    reengancha = detalle == "salida-sin-recibo" and decision == "reanudar"
    automatico = relanzamientos_previos == 0 and reengancha
    configurar(str(codigo))
    ledger = Ledger(caso.raiz / ("ledger-" + tipo))
    caso.addCleanup(ledger.close)
    for entrada in entradas:
        ledger.entregar(entrada.entrega, entrada.recibida)
    ledger.guardar_paso(actual, (efecto,), obs.ahora)
    if recuperacion:
        # Simula el estado instalado anterior: outbox fallido y salida durable.
        try:
            ejecutar_resultado(ejecutar, efecto, actual, obs, caso.git, caso.adaptador)
        except EfectoFallido:
            pass
        ledger.registrar_efecto(actual.repo, efecto, obs.ahora,
            {"error": {"codigo": "jale-paro-64" if codigo == 64 else detalle}}, False)
    else:
        llegada = ejecutar_resultado(ejecutar, efecto, actual, obs, caso.git, caso.adaptador)
        caso.assertTrue(llegada.completo)
        from operativo import resultado_observacion
        ledger.registrar_efecto(actual.repo, efecto, obs.ahora,
            {"observacion": resultado_observacion(efecto, llegada.observacion)}, True)
    def invocaciones():
        return (caso.invocaciones() if hasattr(caso, "invocaciones") else
                caso.runner.llamadas)
    rechazados = {ruta: ruta.read_bytes() for patron in ("codigo.json", "recibo.json")
                  for ruta in caso.adaptador.estado.rglob(patron)
                  if (json.loads(ruta.read_text()) == codigo if ruta.name == "codigo.json" else
                      json.loads(ruta.read_text()).get("codigo") == codigo)}
    caso.assertTrue(rechazados)
    invocaciones_antes = list(invocaciones())
    observador = Falso(obs)
    if automatico:
        configurar("verde")
        ejecutar_tick(tick, ledger, actual.repo, observador, obs.ahora + 1, caso.git, adaptador=caso.adaptador)
        resuelto = ledger.estado(actual.repo, operativo=True)
        caso.assertEqual(resuelto.trenes[0].relanzamientos_automaticos, 1)
        evidencia = next(r for r in ledger.ultimos_eventos(actual.repo)
                         if r["tipo"] == "relanzamiento-automatico")
        log = json.loads(evidencia["payload"])["evidencia"]
        caso.assertTrue(Path(log).is_file())
        if reengancha:
            caso.assertEqual(resuelto.trenes[0].fase.registro_reenganche, log)
    elif decision == "reanudar":
        escritor = Mock()
        escritor.ejecutar_feedback.return_value = {"comentario_url": "aviso", "status_sha": None}
        ejecutar_tick(tick, ledger, actual.repo, observador, obs.ahora + 1, caso.git, adaptador=caso.adaptador,
             escritor=escritor)
        relegado = ledger.estado(actual.repo, operativo=True)
        caso.assertIsNone(relegado.pausa)
        caso.assertEqual(relegado.trenes[0].fase, Terminal("RELEGADO"))
        caso.assertTrue(all(e.tren is None and e.relegada_en_base == B for e in relegado.entradas))
        caso.assertEqual(invocaciones(), invocaciones_antes)
        evento = next(r for r in ledger.ultimos_eventos(actual.repo) if r["tipo"] == "lote-relegado")
        evidencia = json.loads(evento["payload"])
        caso.assertEqual(evidencia["motivo"], detalle)
        caso.assertTrue(all(Path(r).is_file() for r in evidencia["archivos"]))
        caso.assertEqual({r: r.read_bytes() for r in rechazados}, rechazados)
        return
    else:
        # Conserva la cobertura de juicios ya registrados sobre snapshots antiguos.
        with patch("juicios.resolver_pausa_automatica", side_effect=lambda estado: (estado, ())):
            ejecutar_tick(tick, ledger, actual.repo, observador, obs.ahora + 1, caso.git, adaptador=caso.adaptador)
        pausado = ledger.estado(actual.repo, operativo=True)
        caso.assertIsNotNone(pausado.pausa)
        caso.assertEqual((pausado.pausa.motivo, pausado.pausa.detalle),
                         ("infraestructura", detalle))
        caso.assertEqual(invocaciones(), invocaciones_antes)
        caso.assertTrue(pausado.pausa.archivos)
        caso.assertTrue(all(Path(r).is_file() for r in pausado.pausa.archivos))
        caso.assertEqual(pausado.trenes[0].fase.reanudaciones,
                         getattr(anterior, "reanudaciones", 0))
        if tipo == "repetir":
            caso.assertIsInstance(anterior, Diagnosticando)
            fase = pausado.trenes[0].fase
            caso.assertIsInstance(fase, Diagnosticando)
            caso.assertEqual((fase.costo_infra_s, fase.evidencias, fase.pendiente),
                             (anterior.costo_infra_s, anterior.evidencias, anterior.pendiente))
        caso.assertFalse(ledger.outbox(actual.repo))
        caso.assertEqual(desde_datos(datos(pausado)), pausado)
        # La proyección del CLI muestra motivo, evidencia y decisiones admitidas.
        from test_tren import cli
        with patch.object(cli, "activacion", return_value="activo"), \
             patch.object(cli, "Ledger", return_value=ledger):
            args = cli.parser().parse_args(["estado", "--repo", actual.repo, "--juicio"])
            _, visible = cli.ejecutar(args)
        caso.assertEqual(visible["estado"]["pausa"]["detalle"], detalle)
        admitidas = {"reanudar", "abortar"}
        if detalle == "salida-sin-recibo":
            admitidas.add("absolver")
        caso.assertEqual({d["decision"] for d in visible["juicio"]["admitidas"]}, admitidas)
        # El CLI cierra el ledger: reabrir para continuar la decisión real.
        ledger = Ledger(caso.raiz / ("ledger-" + tipo))
        caso.addCleanup(ledger.close)
        d = Decision("resolver-" + str(codigo), actual.repo, "lote", decision, None,
                     "infraestructura corregida", obs.ahora + 2,
                     ledger.pausa_id(actual.repo), pausado.pausa)
        ledger.registrar_decision(d)
        configurar("verde")
        ejecutar_tick(tick, ledger, actual.repo, observador, obs.ahora + 2, caso.git, adaptador=caso.adaptador)
        resuelto = ledger.estado(actual.repo, operativo=True)
    caso.assertIsNone(resuelto.pausa)
    conservados = {
        (ruta.with_name("codigo-reenganche-1.json") if reengancha
         else ruta): contenido for ruta, contenido in rechazados.items()
    }
    caso.assertEqual({ruta: ruta.read_bytes() for ruta in conservados}, conservados)
    if decision == "abortar":
        caso.assertEqual(resuelto.trenes[0].fase, Terminal("ABORTADO"))
        caso.assertTrue(all(e.tren is None and e.terminal is None for e in resuelto.entradas))
        caso.assertFalse(ledger.outbox(actual.repo))
        caso.assertEqual(invocaciones(), invocaciones_antes)
        return
    fase = resuelto.trenes[0].fase
    caso.assertEqual(fase.reanudaciones, getattr(anterior, "reanudaciones", 0))
    intento_anterior = intento_suite(anterior) if isinstance(anterior, (Corriendo, Diagnosticando)) else 0
    reintentos_anteriores = getattr(anterior, "reintentos_lanzador", 0)
    if reengancha:
        caso.assertEqual(fase.reenganches, 1)
        caso.assertEqual(fase.reintentos_lanzador, reintentos_anteriores)
        caso.assertEqual(intento_suite(fase), intento_anterior)
    else:
        caso.assertEqual(fase.reintentos_lanzador, reintentos_anteriores + 1)
        caso.assertEqual(intento_suite(fase), intento_anterior + 1)
    filas = ledger.outbox(actual.repo)
    caso.assertEqual(len(filas), 1)
    nuevo = desde_datos(json.loads(filas[0]["payload"]))
    caso.assertNotEqual(nuevo.clave, efecto.clave)
    if filas[0]["estado"] == "ejecutando":
        from adaptadores.jale import EN_CURSO

        class ResultadoGuardado(Exception):
            pass

        def detener(nombre, efecto):
            if nombre == "resultado-guardado" and efecto == nuevo:
                raise ResultadoGuardado()

        def sondear():
            try:
                tick(ledger, actual.repo, observador, obs.ahora + 3, caso.git,
                     caso.adaptador, frontera=detener)
            except ResultadoGuardado:
                return
            return EN_CURSO

        ejecutar_resultado(sondear)
        filas = ledger.outbox(actual.repo)
    caso.assertEqual(filas[0]["estado"], "resultado")
    caso.assertGreater(len(invocaciones()), len(invocaciones_antes))
    if hasattr(caso, "invocaciones"):
        viejas = {i["clave"] for i in invocaciones_antes}
        nuevas = invocaciones()[len(invocaciones_antes):]
        mismos = {i["log"]: i["clave"] for i in invocaciones_antes
                  if Path(i["log"]).with_name("codigo.json") in rechazados}
        reenganchadas = [(i["log"], i["clave"]) for i in nuevas if i["log"] in mismos]
        caso.assertEqual(reenganchadas, list(mismos.items()) if reengancha else [])
        caso.assertTrue(all(i["clave"] not in viejas for i in nuevas if i["log"] not in mismos))
    tick(ledger, actual.repo, observador, obs.ahora + 3, caso.git, caso.adaptador)
    final = ledger.estado(actual.repo, operativo=True)
    caso.assertIsNone(final.pausa)
    if tipo != "repetir":
        caso.assertIsInstance(final.trenes[0].fase, Certificado)
    else:
        caso.assertEqual(len(final.trenes[0].fase.evidencias), 1)
        caso.assertEqual(final.trenes[0].fase.costo_infra_s, anterior.costo_infra_s)
    caso.assertFalse(any(desde_datos(json.loads(f["payload"])).tipo == "devolver"
                         for f in ledger.db.execute("SELECT payload FROM effects")))


class HasitoTests(Aislado):
    def setUp(self):
        super().setUp()
        self.git = GitFalso(self.raiz)
        self.runner = RunnerFalso(self.raiz)
        self.adaptador = Hasito(self.raiz / "run.sh", self.git, self.runner)
        entradas = tuple(Entrada(Entrega("example/project", pr, head, "apto", "dirigida"), pr,
                                 Admitido(), pr, tren="lote")
                         for pr, head, _ in CANDIDATO.eslabones)
        self.estado = Estado("example/project", entradas,
            (Tren("lote", tuple(e.entrega.recibo for e in entradas), EsperandoCI(CANDIDATO)),))
        self.obs = Observacion(100, B, tuple(VistaPR(e.entrega.pr, e.entrega.head,
            apto=True, hallazgos=0, dirigida=True, ci="verde", conflicto=False) for e in entradas),
            ci_candidato="verde", costo_suite_sana_s=10000, ci_recibo="recibo-ci")

    def configurar_rechazo(self, respuesta):
        if respuesta in ("3", "64"):
            self.runner.responder = lambda argv: {"veredicto": int(respuesta)}
        elif respuesta == "75":
            self.runner.responder = lambda argv: suite_fixture(codigo=75, fallos=())
        elif respuesta == "rojo":
            self.runner.responder = lambda argv: suite_fixture()
        else:
            self.runner.responder = lambda argv: (repeticion_fixture(
                Path(argv[argv.index("--repetir") + 1]), argv[argv.index("--sha") + 1],
                valores=("pasa", "pasa")) if "--repetir" in argv else
                suite_fixture(codigo=0, fallos=()))

    def test_sen7030_iniciar(self):
        verificar_rechazo(self, "iniciar-suite", self.configurar_rechazo)

    def test_sen7030_reanudar(self):
        verificar_rechazo(self, "reanudar-suite", self.configurar_rechazo)

    def test_sen7030_repetir(self):
        verificar_rechazo(self, "repetir", self.configurar_rechazo)

    def test_sen7030_recuperar(self):
        verificar_rechazo(self, "iniciar-suite", self.configurar_rechazo, recuperacion=True)

    def test_sen7030_abortar(self):
        verificar_rechazo(self, "iniciar-suite", self.configurar_rechazo, decision="abortar")

    def tick_tras_cancelar(self, caso):
        """Dos ticks sobre una suite que sale con 3; devuelve el siguiente tick y el ledger."""
        from ledger import Ledger
        from operativo import tick
        obs = replace(self.obs, tren_id="lote", ci_recibo=recibo_ci(self.estado.trenes[0]))
        estado, efectos = paso(self.estado, obs)
        if caso == "tras-75":
            self.configurar_rechazo("75")
            llegada = ejecutar(efectos[0], estado, obs, self.git, self.adaptador)
            estado, _ = paso(estado, llegada.observacion)
            obs = replace(obs, ahora=estado.trenes[0].fase.esperar_hasta)
            estado, efectos = paso(estado, obs)
        self.configurar_rechazo("3")
        self.runner.llamadas.clear()
        ledger = Ledger(self.raiz / "ledger")
        self.addCleanup(ledger.close)
        for entrada in estado.entradas:
            ledger.entregar(entrada.entrega, entrada.recibida)
        ledger.guardar_paso(estado, efectos, obs.ahora)
        # El primer tick lanza; con el plazo vencido, el segundo ya lee tarde el 3.
        plazo = 2 * obs.costo_suite_sana_s + PLAZO_CI if caso == "plazo-vencido" else 0
        instantes = chain([obs.ahora + 1], count(obs.ahora + plazo + 2))

        def siguiente():
            tick(ledger, estado.repo, Falso(obs), next(instantes), self.git, self.adaptador)
            return ledger.estado(estado.repo, operativo=True)

        siguiente()
        siguiente()
        return siguiente, ledger

    def test_suite_cancelada_pausa_sin_relanzar_ni_relegar(self):
        for caso in ("inicial", "tras-75", "plazo-vencido"):
            with self.subTest(caso=caso):
                self.setUp()
                siguiente, _ = self.tick_tras_cancelar(caso)
                estado = siguiente()
                self.assertEqual(len(self.runner.llamadas), 1)
                pausa = estado.pausa
                self.assertEqual((pausa.motivo, pausa.detalle, pausa.relegable),
                                 ("infraestructura", "suite-cancelada", False))
                self.assertIn("SUITE cancelada", Path(pausa.archivos[0]).read_text(encoding="utf-8"))
                self.assertIsInstance(estado.trenes[0].fase, Corriendo)
                self.assertTrue(all(e.tren == "lote" for e in estado.entradas))

    def test_suite_cancelada_reanudar_lanza_un_intento_nuevo(self):
        for caso in ("inicial", "tras-75", "plazo-vencido"):
            with self.subTest(caso=caso):
                self.setUp()
                siguiente, ledger = self.tick_tras_cancelar(caso)
                pausado = ledger.estado("example/project", operativo=True)
                cancelado, = (r for r in self.adaptador.estado.rglob("recibo.json")
                              if json.loads(r.read_text())["codigo"] == 3)
                ledger.registrar_decision(Decision(
                    "reanudar-cancelada", pausado.repo, "lote", "reanudar", None, "se puede correr",
                    self.obs.ahora, ledger.pausa_id(pausado.repo), pausado.pausa))
                self.configurar_rechazo("verde")
                for _ in range(2):
                    estado = siguiente()
                self.assertIsNone(estado.pausa)
                self.assertIsInstance(estado.trenes[0].fase, Certificado)
                self.assertEqual(len(self.runner.llamadas), 2)
                self.assertEqual("--reanudar" in self.runner.llamadas[1], caso == "tras-75")
                self.assertEqual(json.loads(cancelado.read_text())["codigo"], 3)

    def test_suite_cancelada_abortar(self):
        for tipo in ("iniciar-suite", "reanudar-suite"):
            with self.subTest(tipo=tipo):
                self.setUp()
                verificar_rechazo(self, tipo, self.configurar_rechazo, decision="abortar", codigo=3,
                                  detalle="suite-cancelada")

    def test_repeticion_con_3_sigue_siendo_salida_no_utilizable(self):
        estado, efectos, _ = self.iniciar()
        self.assertEqual(efectos[0].tipo, "repetir")
        self.configurar_rechazo("3")
        for _ in range(2):
            with self.assertRaises(EfectoFallido) as fallo:
                ejecutar(efectos[0], estado, self.obs, self.git, self.adaptador)
            self.assertEqual(fallo.exception.resultado.codigo, "salida-no-utilizable")

    def test_mitote_y_caja_no_leen_el_3_como_cancelacion(self):
        for nombre in ("mitote", "caja"):
            with self.subTest(adaptador=nombre):
                adaptador = self.seleccionar_hasito(adaptador=nombre)
                self.configurar_rechazo("3")
                with self.assertRaisesRegex(ResultadoInvalido, "salida-no-utilizable"):
                    adaptador.suite(CANDIDATO, "lote")

    def seleccionar_hasito(self, **config):
        adaptador = seleccionar(dict(lanzador=str(self.raiz / "run.sh"), **config), self.git)
        adaptador.runner = Mock(side_effect=self.runner)
        return adaptador

    def test_reserva_boat_apagada_conserva_argv_y_entorno_heredado(self):
        for indice, config in enumerate(({}, {"reserva_boat": False},
                                         {"reserva_boat": False, "boat_esperar_s": None})):
            with self.subTest(config=config):
                adaptador = self.seleccionar_hasito(**config)
                lote = f"lote-{indice}"
                adaptador.suite(CANDIDATO, lote)
                argv = ["bash", adaptador.lanzador, "--suite", C, "--perfil", "final",
                        "--base", B, "--worktree", str(self.git.worktree(C)), "--evidencia",
                        str(adaptador.estado / clave("suite", lote) / "evidencia"),
                        "--nombre", "suite-" + lote]
                adaptador.runner.assert_called_once_with(argv, capture_output=True,
                                                        text=True, check=False)
                self.assertEqual(adaptador.clases_boat, ())

    def test_reserva_boat_activa_inicia_y_reanuda_la_suite(self):
        adaptador = self.seleccionar_hasito(reserva_boat=True)
        self.runner.responder = lambda argv: suite_fixture(codigo=75, fallos=())
        with patch.dict(os.environ, {"SEN_BOAT_PRIORIDAD": "suite", "SEN_BOAT_ESPERAR": "0"}):
            entorno = dict(os.environ, SEN_BOAT_PRIORIDAD="tren", SEN_BOAT_ESPERAR="180")
            _, resultado = adaptador.suite(CANDIDATO, "lote")
            adaptador.suite(CANDIDATO, "lote", intento=1, reanudar=resultado.reanudar)
            inicio, reanudacion = adaptador.runner.call_args_list
            self.assertTrue(inicio.kwargs.get("env") == entorno, "entorno de inicio incorrecto")
            self.assertTrue(reanudacion.kwargs.get("env") == entorno, "entorno de reanudación incorrecto")
            self.assertEqual(reanudacion.args[0], [*inicio.args[0], "--reanudar"])
            self.assertEqual(os.environ["SEN_BOAT_PRIORIDAD"], "suite")
        self.assertEqual(adaptador.clases_boat, ("suite-linux",))

    def test_reserva_boat_activa_relanzamiento_de_suite_con_espera_configurada(self):
        adaptador = self.seleccionar_hasito(reserva_boat=True, boat_esperar_s=600)
        adaptador.runner.side_effect = None
        adaptador.runner.return_value = subprocess.CompletedProcess([], 75, "", "despacho en curso")
        with self.assertRaisesRegex(ResultadoInvalido, "despacho-aplazado"):
            adaptador.suite(CANDIDATO, "lote")
        adaptador.runner.side_effect = self.runner
        _, resultado = adaptador.suite(CANDIDATO, "lote")
        self.assertEqual(resultado.veredicto, "verde")
        inicio, relanzamiento = adaptador.runner.call_args_list
        self.assertEqual(inicio.args[0], relanzamiento.args[0])
        for llamada in (inicio, relanzamiento):
            entorno = dict(os.environ, SEN_BOAT_PRIORIDAD="tren", SEN_BOAT_ESPERAR="600")
            self.assertTrue(llamada.kwargs.get("env") == entorno, "entorno de suite incorrecto")

    def test_reserva_boat_activa_da_prioridad_de_tren_a_la_repeticion(self):
        self.adaptador = self.seleccionar_hasito(reserva_boat=True)
        estado, efectos, _ = self.iniciar()
        self.assertEqual(efectos[0].tipo, "repetir")
        self.runner.responder = lambda argv: repeticion_fixture(
            Path(argv[argv.index("--repetir") + 1]), argv[argv.index("--sha") + 1])
        entorno = dict(os.environ, SEN_BOAT_PRIORIDAD="tren", SEN_BOAT_ESPERAR="180")
        ejecutar(efectos[0], estado, self.obs, self.git, self.adaptador)
        repeticion = self.adaptador.runner.call_args
        self.assertIn("--repetir", repeticion.args[0])
        self.assertTrue(repeticion.kwargs.get("env") == entorno, "entorno de repetición incorrecto")

    def test_reserva_boat_rechaza_tipos_invalidos_y_caja_no_usa_la_clave(self):
        for valor in ("true", 1, None):
            with self.subTest(valor=valor), self.assertRaisesRegex(ValueError, "reserva-boat-invalida"):
                self.seleccionar_hasito(reserva_boat=valor)
        for espera in (True, "180", -1, 601):
            with self.subTest(espera=espera), self.assertRaisesRegex(ValueError, "boat-esperar-invalido"):
                self.seleccionar_hasito(reserva_boat=True, boat_esperar_s=espera)
        self.assertEqual(self.seleccionar_hasito(adaptador="caja", reserva_boat=True).clases_boat, ())

    def test_sen7030_recuperar_reanudar(self):
        verificar_rechazo(self, "reanudar-suite", self.configurar_rechazo, recuperacion=True)

    def test_sen7030_recuperar_repetir(self):
        verificar_rechazo(self, "repetir", self.configurar_rechazo, recuperacion=True)

    def iniciar(self, codigo=1, restantes=(), suite=None):
        self.runner.responder = lambda argv: suite or suite_fixture(
            codigo=codigo, fallos=(F,) if codigo == 1 else (), restantes=restantes)
        esperando, efectos = paso(self.estado, self.obs)
        llegada = ejecutar(efectos[0], esperando, self.obs, self.git, self.adaptador)
        self.assertTrue(llegada.completo)
        estado, efectos = paso(esperando, llegada.observacion)
        return estado, efectos, llegada.observacion

    def diagnosticar(self, funcion, restantes=(), suite=None, *, fallo=F, testigo="junit",
                     protocolo=None):
        estado, efectos, obs = self.iniciar(restantes=restantes, suite=suite)
        original = estado
        solicitudes = []
        def responder(argv):
            origen = Path(argv[argv.index("--repetir") + 1])
            commit = argv[argv.index("--sha") + 1]
            objetivo = "C" if commit == C else "B" if commit == B else self.git.commits[commit]
            solicitudes.append(objetivo)
            return repeticion_fixture(origen, commit, fallo=fallo, valores=funcion(objetivo),
                                      testigo=testigo, protocolo=protocolo)
        self.runner.responder = responder
        for _ in range(40):
            if estado.pausa or isinstance(estado.trenes[0].fase, (Certificado, Terminal)):
                break
            self.assertTrue(efectos)
            e = efectos[0]
            llegada = ejecutar(e, estado, obs, self.git, self.adaptador)
            anterior = estado
            estado, efectos = paso(estado, llegada.observacion)
            self.assertEqual(paso(anterior, llegada.observacion), (estado, efectos))
            estado = desde_datos(datos(estado))
            obs = replace(self.obs, ahora=obs.ahora + 1)
        else:
            self.fail("el diagnóstico no converge")
        self.assertIsInstance(original.trenes[0].fase, Diagnosticando)
        return estado, efectos, solicitudes

    def test_suite_verde_certifica_y_captura_base_arbol_suite_ci(self):
        estado, efectos, obs = self.iniciar(0)
        cert = estado.trenes[0].fase
        self.assertIsInstance(cert, Certificado)
        self.assertEqual((cert.B, cert.C, cert.arbol, cert.ci), (B, C, T, "recibo-ci"))
        self.assertTrue(Path(cert.suite).is_file())
        self.assertEqual(estado.costo_suite_sana_s, 10)
        self.assertFalse(any(e.tipo == "devolver" for e in efectos))
        self.assertIn(("--suite", C), tuple(zip(self.runner.llamadas[0], self.runner.llamadas[0][1:])))

    def test_verde_contra_base_directo_certifica(self):
        r = suite_fixture(codigo=0, fallos=(replace(F, clase="también-base"),))
        resultado = leer_suite(r, C, B)
        self.assertEqual(resultado.veredicto, "verde-contra-base")
        estado = replace(self.estado, trenes=(replace(self.estado.trenes[0], fase=Corriendo(CANDIDATO, "suite")),))
        final, efectos = paso(estado, replace(self.obs, tren_id="lote", suite="suite", resultado_suite=resultado))
        self.assertIsInstance(final.trenes[0].fase, Certificado)
        self.assertEqual(efectos, ())

    def test_preexistente_confirmado_no_culpa_y_certifica(self):
        estado, efectos, solicitudes = self.diagnosticar(lambda _: ("falla", "falla"))
        self.assertEqual(solicitudes, ["C", "B"])
        self.assertIsInstance(estado.trenes[0].fase, Certificado)
        self.assertEqual(efectos, ())
        self.assertFalse(self.git.armados)

    def test_preexistente_con_checks_sin_correr_pausa_sin_certificar(self):
        estado, efectos, solicitudes = self.diagnosticar(lambda _: ("falla", "falla"),
                                                         restantes=("gate-pendiente",))
        self.assertEqual(solicitudes, ["C", "B"])
        self.assertIsInstance(estado.trenes[0].fase, Diagnosticando)
        self.assertEqual(estado.trenes[0].fase.restantes, ("gate-pendiente",))
        self.assertEqual((estado.pausa.motivo, estado.pausa.detalle), ("necesita-juicio", "suite-incompleta"))
        self.assertEqual(efectos, ())
        self.assertEqual(paso(estado, self.obs)[1], ())

    def test_rojo_unico_dos_mas_dos_devuelve_y_sobreviven_dos(self):
        estado, efectos, solicitudes = self.diagnosticar(lambda objetivo:
            ("falla", "falla") if objetivo in ("C", (2,)) else ("pasa", "pasa"))
        self.assertEqual(solicitudes, ["C", "B", (1,), (2,), (3,)])
        self.assertEqual(estado.trenes[0].fase, Terminal("DEVUELTO"))
        self.assertEqual(estado.entradas[1].terminal, Terminal("DEVUELTO"))
        self.assertEqual(estado.trenes[1].recibos, tuple(estado.entradas[i].entrega.recibo for i in (0, 2)))
        self.assertEqual(estado.trenes[1].fase, Congelado(B))
        devoluciones = [e for e in efectos if e.tipo == "devolver"]
        self.assertEqual(len(devoluciones), 1)
        payload = json.loads(devoluciones[0].datos[2])
        self.assertEqual((payload["B"], payload["C"], payload["pr"]), (B, C, 2))
        self.assertEqual(payload["fallos"][0]["conjunto_causal"], [2])
        self.assertIn("--unidad", shlex.split(payload["fallos"][0]["comando"]))
        self.assertEqual([e.tipo for e in efectos if e.tipo != "devolver"],
                         ["armar-candidato", "avisar-en-tren", "avisar-en-tren"])

    def usar_lote(self, n):
        candidato = Candidato(B, tuple((i, str(i) * 40, str(i + 4) * 40) for i in range(1, n + 1)), C, T)
        entradas = tuple(Entrada(Entrega("example/project", pr, head, "apto", "dirigida"), pr,
                                 Admitido(), pr, tren="lote")
                         for pr, head, _ in candidato.eslabones)
        self.estado = Estado("example/project", entradas,
            (Tren("lote", tuple(e.entrega.recibo for e in entradas), EsperandoCI(candidato)),))
        self.obs = replace(self.obs, prs=tuple(VistaPR(e.entrega.pr, e.entrega.head,
            apto=True, hallazgos=0, dirigida=True, ci="verde", conflicto=False) for e in entradas))

    def lote_rojo_hasta_el_limite_repite_y_atribuye(self, n):
        self.usar_lote(n)
        estado, efectos, solicitudes = self.diagnosticar(lambda objetivo:
            ("falla", "falla") if objetivo in ("C", (n,)) else ("pasa", "pasa"))
        self.assertEqual(solicitudes, ["C", "B"] + [(pr,) for pr in range(1, n + 1)])
        self.assertIsNone(estado.pausa)
        self.assertEqual(estado.trenes[0].fase, Terminal("DEVUELTO"))
        self.assertEqual(estado.entradas[n - 1].terminal, Terminal("DEVUELTO"))
        self.assertEqual(estado.trenes[1].recibos,
                         tuple(estado.entradas[i].entrega.recibo for i in range(n - 1)))

    def test_lote_rojo_de_4_repite_en_c_y_b_sin_pausar_por_tamano(self):
        self.lote_rojo_hasta_el_limite_repite_y_atribuye(4)

    def test_lote_rojo_de_5_repite_en_c_y_b_sin_pausar_por_tamano(self):
        self.assertEqual(LIMITE_LOTE, 5)
        self.lote_rojo_hasta_el_limite_repite_y_atribuye(5)

    def test_puro_atribucion_acepta_el_lote_mas_grande_que_forma_el_tren(self):
        fila = tuple(Entrada(Entrega("example/project", pr, str(pr) * 40, "apto", "dirigida"),
                             pr, Admitido(), pr) for pr in range(1, LIMITE_LOTE + 2))
        prs = tuple(e.entrega.pr for e in siguiente_lote(fila))
        self.assertEqual(len(prs), LIMITE_LOTE)
        self.assertEqual(planificar((F,), prs, (), 3600).siguiente.objetivo, "C")
        self.assertEqual(planificar((F,), prs + (LIMITE_LOTE + 1,), (), 3600).incierto,
                         "tamano-de-lote-no-soportado")

    def test_puro_lote_de_5_busca_pares_cuando_ningun_ticket_solo_reproduce(self):
        evidencias = []
        orden = []
        for _ in range(30):
            plan = planificar((F,), (1, 2, 3, 4, 5), tuple(evidencias), 3600)
            if plan.terminado:
                self.assertEqual(plan.causas[0].minimos, ((2, 4),))
                break
            self.assertFalse(plan.incierto)
            s = plan.siguiente
            orden.append(s.prs)
            valores = ("falla", "falla") if s.objetivo == "C" or set(s.prs) >= {2, 4} else ("pasa", "pasa")
            evidencias.append(self.evidencia_pura(s, valores))
        else:
            self.fail("no encontró el mínimo")
        self.assertEqual(orden[:7], [(), (), (1,), (2,), (3,), (4,), (5,)])
        self.assertIn((2, 4), orden)
        self.assertNotIn((1, 2, 4), orden)

    def test_intermitente_pausa_sin_devolver(self):
        estado, efectos, solicitudes = self.diagnosticar(lambda objetivo:
            ("falla", "pasa") if objetivo == "C" else ("pasa", "pasa"))
        self.assertEqual(estado.pausa.motivo, "necesita-juicio")
        self.assertIn("confirmacion-candidato", estado.pausa.detalle)
        self.assertEqual(solicitudes, ["C", "B"])
        self.assertEqual(efectos, ())

    def test_cuatro_pases_junit_del_caso_absuelven_y_certifican_la_suite(self):
        self.obs = replace(self.obs, archivos_lote=("producto.py",))
        estado, efectos, solicitudes = self.diagnosticar(lambda _: ("pasa", "pasa"),
                                                          protocolo="pytest-fases")
        self.assertEqual(solicitudes, ["C", "B"])
        self.assertIsNone(estado.pausa)
        self.assertIsInstance(estado.trenes[0].fase, Certificado)
        self.assertEqual([e.tipo for e in efectos], ["registrar-absolucion"])
        payload = json.loads(efectos[0].datos[1])
        self.assertEqual((payload["caso"], payload["unidad"]), (1, F.unidad))
        self.assertEqual(len(self.runner.llamadas), 3)

    def verificar_pausa_sin_pases_acreditados(self, testigo, fallo, en_c, acreditados,
                                             *, protocolo=None):
        self.obs = replace(self.obs, archivos_lote=("producto.py",))
        estado, efectos, solicitudes = self.diagnosticar(
            lambda objetivo: en_c if objetivo == "C" else ("pasa", "pasa"),
            suite=suite_fixture(fallos=(fallo,)), fallo=fallo, testigo=testigo,
            protocolo=protocolo)
        self.assertEqual(solicitudes, ["C", "B"])
        self.assertIsNotNone(estado.pausa)
        self.assertEqual(estado.pausa.motivo, "necesita-juicio")
        self.assertEqual(estado.pausa.detalle, "confirmacion-candidato:" + fallo.unidad)
        self.assertEqual(efectos, ())
        evidencias = estado.trenes[0].fase.evidencias
        self.assertEqual(tuple(i.caso_ejecutado for e in evidencias
                               for i in e.resultado.unidades[0].intentos), acreditados)

    def test_testigo_codigo_conserva_la_pausa(self):
        self.verificar_pausa_sin_pases_acreditados(
            "codigo", F, ("pasa", "pasa"), (False, False, False, False),
            protocolo="pytest-fases")

    def test_cuatro_pases_junit_sin_protocolo_conservan_la_pausa(self):
        self.verificar_pausa_sin_pases_acreditados(
            "junit", F, ("pasa", "pasa"), (False, False, False, False))

    def test_cuatro_pases_junit_con_otro_protocolo_conservan_la_pausa(self):
        self.verificar_pausa_sin_pases_acreditados(
            "junit", F, ("pasa", "pasa"), (False, False, False, False),
            protocolo="otro")

    def test_junit_de_archivo_conserva_la_pausa(self):
        archivo = replace(F, unidad=F.unidad.split("::", 1)[0])
        self.verificar_pausa_sin_pases_acreditados(
            "junit", archivo, ("pasa", "pasa"), (False, False, False, False),
            protocolo="pytest-fases")

    def test_intento_omitido_conserva_la_pausa(self):
        self.verificar_pausa_sin_pases_acreditados(
            "junit", F, ("pasa", "omitida"), (True, False, True, True),
            protocolo="pytest-fases")

    def test_intento_ausente_conserva_la_pausa(self):
        self.verificar_pausa_sin_pases_acreditados(
            "junit", F, ("pasa", "ausente"), (True, False, True, True),
            protocolo="pytest-fases")

    def test_interaccion_ab_devuelve_a_ambos_y_c_sobrevive(self):
        estado, efectos, solicitudes = self.diagnosticar(lambda objetivo:
            ("falla", "falla") if objetivo in ("C", (1, 2)) else ("pasa", "pasa"))
        self.assertEqual(solicitudes, ["C", "B", (1,), (2,), (3,), (1, 2), (1, 3), (2, 3)])
        self.assertEqual(estado.trenes[1].recibos, (estado.entradas[2].entrega.recibo,))
        self.assertEqual(len([e for e in efectos if e.tipo == "devolver"]), 2)
        for efecto in (e for e in efectos if e.tipo == "devolver"):
            self.assertEqual(json.loads(efecto.datos[2])["fallos"][0]["conjunto_causal"], [1, 2])

    def test_presupuesto_no_despacha_si_no_cabe(self):
        self.obs = replace(self.obs, costo_suite_sana_s=30)
        estado, efectos, _ = self.iniciar()
        self.assertEqual(estado.pausa.motivo, "necesita-juicio")
        self.assertIn("presupuesto", estado.pausa.detalle)
        self.assertEqual(efectos, ())
        self.assertEqual(len(self.runner.llamadas), 1)

    def test_sin_medicion_sana_no_inventa_presupuesto(self):
        self.obs = replace(self.obs, costo_suite_sana_s=0)
        estado, efectos, _ = self.iniciar()
        self.assertEqual(estado.pausa.detalle, "sin-costo-de-suite-sana")
        self.assertEqual(efectos, ())

    def test_75_tres_reanudaciones_esperas_y_relegacion(self):
        self.runner.responder = lambda argv: suite_fixture(codigo=75, fallos=())
        estado, efectos = paso(self.estado, self.obs)
        obs = ejecutar(efectos[0], estado, self.obs, self.git, self.adaptador).observacion
        estado, efectos = paso(estado, obs)
        self.assertIsInstance(estado.trenes[0].fase, Corriendo)
        claves = set()
        for intento, espera in enumerate((300, 900, 3600), 1):
            fase = estado.trenes[0].fase
            self.assertEqual(fase.esperar_hasta, obs.ahora + espera)
            antes = replace(self.obs, ahora=fase.esperar_hasta - 1)
            self.assertEqual(paso(estado, antes)[1], ())
            estado, efectos = paso(estado, replace(antes, ahora=fase.esperar_hasta))
            self.assertEqual(efectos[0].tipo, "reanudar-suite")
            self.assertNotIn(efectos[0].clave, claves)
            claves.add(efectos[0].clave)
            obs = ejecutar(efectos[0], estado, replace(self.obs, ahora=fase.esperar_hasta), self.git,
                           self.adaptador).observacion
            self.assertEqual(obs.suite_intento, intento)
            estado, efectos = paso(estado, obs)
        self.assertIsNone(estado.pausa)
        self.assertEqual(estado.trenes[0].fase, Terminal("RELEGADO"))
        registro = next(e for e in efectos if e.tipo == "lote-relegado")
        self.assertEqual(json.loads(registro.datos[1])["motivo"], "tres-reanudaciones-agotadas")
        self.assertEqual(len(self.runner.llamadas), 4)
        self.assertTrue(all("--reanudar" in a for a in self.runner.llamadas[1:]))
        self.assertFalse(any(e.terminal for e in estado.entradas))

    def test_75_repeticion_no_es_evidencia_y_reanuda(self):
        estado, efectos, obs = self.iniciar()
        def responder(argv):
            r = repeticion_fixture(Path(argv[argv.index("--repetir") + 1]), C)
            r.update(veredicto=75, completa=False)
            return r
        self.runner.responder = responder
        llegada = ejecutar(efectos[0], estado, self.obs, self.git, self.adaptador)
        estado, efectos = paso(estado, llegada.observacion)
        fase = estado.trenes[0].fase
        self.assertEqual(fase.evidencias, ())
        self.assertEqual(fase.esperar_hasta, 400)
        self.assertEqual(efectos, ())
        estado, efectos = paso(estado, replace(self.obs, ahora=400))
        self.assertEqual(efectos[0].tipo, "repetir")
        llegada = ejecutar(efectos[0], estado, replace(self.obs, ahora=400), self.git, self.adaptador)
        self.assertIsInstance(llegada.observacion.repeticion, Incompleto)
        self.assertIn("--reanudar", self.runner.llamadas[-1])

    def test_formatos_y_repeticiones_incompletas_nunca_evidencia(self):
        origen = self.raiz / "origen.json"
        origen.write_text(json.dumps(suite_fixture()))
        correcto = repeticion_fixture(origen, C)
        mutaciones = [lambda r: r.update(esquema="suite-repeticion@99"),
            lambda r: r.update(completa=False),
            lambda r: r["unidades"][0]["cobertura"].update(completa=False),
            lambda r: r["unidades"][0]["intentos"][0].update(veredicto="sin-observacion"),
            lambda r: r["unidades"][0]["intentos"][1].update(n=1),
            lambda r: r["origen"].update(sha256="0" * 64)]
        for mutar in mutaciones:
            r = deepcopy(correcto)
            mutar(r)
            with self.assertRaises(ResultadoInvalido):
                leer_repeticion(r, C, origen, C, B, F)
        for r in (dict(esquema="desconocido"), dict(suite_fixture(), veredicto=2),
                  dict(suite_fixture(codigo=0, fallos=()), partes=[])):
            with self.assertRaises(ResultadoInvalido):
                leer_suite(r, C, B)
        estado, efectos = paso(self.estado, self.obs)
        self.runner.responder = lambda argv: dict(suite_fixture(), esquema="otro@1")
        with self.assertRaises(EfectoFallido) as error:
            ejecutar(efectos[0], estado, self.obs, self.git, self.adaptador)
        self.assertIsInstance(error.exception.resultado, ErrorResultado)

    def test_recibo_idempotente_y_unidad_literal_y_reanudar_validado(self):
        ruta, resultado = self.adaptador.suite(CANDIDATO, "lote")
        self.assertEqual(self.adaptador.suite(CANDIDATO, "lote"), (ruta, resultado))
        self.assertEqual(len(self.runner.llamadas), 1)
        argv = self.adaptador.argv_repetir(ruta, B, self.git.worktree(B), self.raiz, "repro-caso", F)
        self.assertIn(F.check + "=" + F.unidad, argv)
        valido = shlex.join(list(argv) + ["--hosts", "mini", "--reanudar"])
        self.assertEqual(self.adaptador.reanudacion(valido, argv), tuple(shlex.split(valido)))
        for comando in (valido + "; echo rojo", valido.replace(B, C), "bash /otro --reanudar"):
            with self.assertRaises(ResultadoInvalido):
                self.adaptador.reanudacion(comando, argv)

    def test_firmas_legacy_sin_firma_sigue_leyendo_detalle(self):
        r = suite_fixture()
        r["solo_candidato"][0].pop("firma")
        self.assertEqual(leer_suite(r, C, B).fallos[0].firma, F.firma)

    def test_duracion_del_fallo_sale_de_su_parte_aunque_no_coincida_con_el_origen(self):
        for id_parte in ("parte-1-gate", None):
            with self.subTest(id_parte=id_parte):
                r = suite_fixture()
                if id_parte is not None:
                    r["partes"][0]["id_parte"] = id_parte
                    r["solo_candidato"][0]["parte"] = id_parte
                fallo, = leer_suite(r, C, B).fallos
                self.assertEqual(fallo.duracion_s, 10)
                self.assertEqual(planificar((fallo,), (1, 2, 3), (), 3600).siguiente.objetivo, "C")

    def test_duracion_del_fallo_es_la_de_su_caso_con_un_minimo_de_arranque(self):
        otro = "tests/test_producto.py::test_otro"
        for nombre, check_s, testigos, esperado in (
                ("caso largo", 1124, {"0": {F.unidad: ["ejecutada", 200.5], otro: ["ejecutada", 900]}}, 200.5),
                ("caso corto", 1124, {"0": {F.unidad: ["ejecutada", 0.699]}}, 60),
                ("caso en cero", 1124, {"0": {F.unidad: ["ejecutada", 0]}}, 60),
                ("la ronda más lenta", 1124, {"0": {F.unidad: ["ejecutada", 70]},
                                             "1": {F.unidad: ["ejecutada", 90]}}, 90),
                ("no pasa del check", 10, {"0": {F.unidad: ["ejecutada", 0.7]}}, 10),
                ("check sin medidas", 664, {"0": None}, 60),
                ("caso ausente", 664, {"0": {otro: ["ejecutada", 1]}}, 60),
                ("caso sin tiempo", 664, {"0": {F.unidad: ["ejecutada"]}}, 60),
                ("tiempo ilegible", 664, {"0": {F.unidad: ["ejecutada", None]}}, 60),
                ("testigos ausentes", 664, None, 60)):
            with self.subTest(nombre):
                resultado = leer_suite(suite_con_caso(check_s, testigos), C, B)
                self.assertEqual(resultado.fallos[0].duracion_s, esperado)
                self.assertEqual(resultado.costo_s, check_s)

    def test_fallo_sin_caso_de_pytest_ni_medida_reserva_el_check(self):
        for unidad in (F.check, "tests/test_producto.py", "tests/a.test.ts", "tests/a.test.ts::caso"):
            with self.subTest(unidad=unidad):
                r = suite_con_caso(664, {"0": None}, replace(F, unidad=unidad))
                self.assertEqual(leer_suite(r, C, B).fallos[0].duracion_s, 664)

    def test_fallo_que_se_repite_con_el_check_entero_reserva_el_check(self):
        for unidad, motivo, esperado in (("tests/a.vitest.ts", "solo-en-completa", 635),
                                         ("tests/a.vitest.ts", "", 60),
                                         (F.unidad, "solo-en-completa", 60)):
            with self.subTest(unidad=unidad, motivo=motivo):
                r = suite_con_caso(635, {"0": {unidad: ["ejecutada", 8.4]}}, replace(F, unidad=unidad))
                r["solo_candidato"][0]["motivo"] = motivo
                self.assertEqual(leer_suite(r, C, B).fallos[0].duracion_s, esperado)

    def test_caso_corto_de_un_check_largo_se_repite_y_si_no_falla_pausa(self):
        self.obs = replace(self.obs, costo_suite_sana_s=2000, archivos_lote=("producto.py",))
        estado, efectos, solicitudes = self.diagnosticar(
            lambda _: ("pasa", "pasa"),
            suite=suite_con_caso(1124, {"0": {F.unidad: ["ejecutada", 0.699]}}))
        self.assertEqual(solicitudes, ["C", "B"])
        self.assertEqual(estado.pausa.detalle, "confirmacion-candidato:" + F.unidad)
        self.assertIsInstance(estado.trenes[0].fase, Diagnosticando)
        self.assertEqual(efectos, ())

    def test_check_largo_sin_casos_agota_el_presupuesto_y_pausa(self):
        self.obs = replace(self.obs, costo_suite_sana_s=2000)
        estado, efectos, _ = self.iniciar(
            suite=suite_con_caso(1124, {"0": None}, replace(F, unidad=F.check)))
        self.assertEqual(estado.pausa.detalle, "presupuesto-agotado:" + F.check)
        self.assertEqual(efectos, ())

    def repetir_cortado(self, *duraciones, observados=0):
        """Repite un caso sin medida cuyos intentos corren `duraciones`; los primeros `observados` pasan
        y los demás se cortan. Devuelve el reintento."""
        self.obs = replace(self.obs, costo_suite_sana_s=2000)
        estado, efectos, _ = self.iniciar(suite=suite_con_caso(1124, {"0": None}))
        self.assertEqual(estado.trenes[0].fase.pendiente.costo_s, 120)

        def cortar(argv):
            r = repeticion_fixture(Path(argv[argv.index("--repetir") + 1]), C)
            r.update(veredicto=75, completa=False)
            for intento, duracion in zip(r["unidades"][0]["intentos"], duraciones):
                intento.update(veredicto="sin-observacion", motivo="vencida", firma="", duracion_s=duracion)
            for intento in r["unidades"][0]["intentos"][:observados]:
                intento.update(veredicto="pasa", motivo="")
            return r
        self.runner.responder = cortar
        obs = ejecutar(efectos[0], estado, self.obs, self.git, self.adaptador).observacion
        estado, efectos = paso(estado, obs)
        self.assertEqual(efectos, ())
        espera = estado.trenes[0].fase.esperar_hasta
        return paso(estado, replace(self.obs, ahora=espera))

    def test_caso_colgado_descuenta_lo_que_corrio_y_no_se_relanza(self):
        estado, efectos = self.repetir_cortado(900, 0)
        self.assertEqual(estado.pausa.detalle, "presupuesto-agotado-en-reanudacion")
        self.assertEqual(estado.trenes[0].fase.costo_infra_s, 780)
        self.assertEqual(efectos, ())

    def test_corte_dentro_de_la_reserva_la_cobra_una_vez_y_reanuda(self):
        estado, efectos = self.repetir_cortado(50, 0)
        self.assertIsNone(estado.pausa)
        self.assertEqual(estado.trenes[0].fase.costo_infra_s, 120)
        self.assertEqual([e.tipo for e in efectos], ["repetir"])

    def test_corte_sobre_la_reserva_cobra_lo_gastado_una_vez_y_reanuda(self):
        estado, efectos = self.repetir_cortado(300, 40)
        self.assertEqual(estado.trenes[0].fase.costo_infra_s, 340)
        self.assertEqual([e.tipo for e in efectos], ["repetir"])

    def test_intento_observado_se_cobra_al_terminar_y_no_en_el_corte(self):
        estado, efectos = self.repetir_cortado(300, 200, observados=1)
        self.assertEqual(estado.trenes[0].fase.costo_infra_s, 200)
        self.assertEqual([e.tipo for e in efectos], ["repetir"])

    def test_corte_con_duracion_imposible_no_es_un_recibo(self):
        with tempfile.TemporaryDirectory() as carpeta:
            origen = Path(carpeta) / "suite.json"
            origen.write_text("{}")

            def leer(duracion):
                r = repeticion_fixture(origen, C)
                r.update(veredicto=75, completa=False, reanudar="--reanudar x")
                r["unidades"][0]["intentos"][1]["duracion_s"] = duracion
                return leer_repeticion(r, C, origen, C, B, F)

            self.assertEqual(leer(30).codigo, 75)
            for duracion in (-1, float("nan"), float("inf"), "30", True, None):
                with self.subTest(duracion=duracion), self.assertRaises(ResultadoInvalido):
                    leer(duracion)

    def test_resultados_ajenos_no_cambian_estado(self):
        estado, _, obs = self.iniciar()
        llegada = replace(obs, tren_id="ajeno", resultado_suite=Completo("verde"))
        self.assertEqual(paso(estado, llegada), (estado, ()))

    def test_eventos_u1_u2_con_defaults_siguen_leyendo(self):
        r = datos(Corriendo(CANDIDATO, "suite"))
        for k in ("ci", "reanudaciones", "esperar_hasta", "reanudar"):
            r.pop(k)
        self.assertEqual(desde_datos(r), Corriendo(CANDIDATO, "suite"))
        self.assertEqual(desde_datos({"_tipo": "Fallo", "unidad": "u", "firma": "f", "clase": "c"}),
                         Fallo("u", "f", "c"))

    def evidencia_pura(self, solicitud, valores, firma=None, duracion=3):
        fallo = solicitud.fallo
        u = UnidadRepetida(fallo.check, fallo.unidad, fallo.parte, "f" * 64,
            tuple(Intento(n, v, (fallo.firma if firma is None else firma) if v == "falla" else "", duracion)
                  for n, v in enumerate(valores, 1)))
        return Evidencia(solicitud, Repeticion(C, C, B, "a" * 64, (u,)))

    def test_puro_archivos_solo_ordenan_no_deciden_culpa(self):
        evidencias = []
        orden = []
        for _ in range(10):
            plan = planificar((F,), (1, 2, 3), tuple(evidencias), 3600,
                              ((3, ("tests/test_producto.py",)),))
            self.assertEqual(plan, planificar((F,), (1, 2, 3), tuple(evidencias), 3600,
                              ((3, ("tests/test_producto.py",)),)))
            if plan.terminado:
                self.assertEqual(plan.causas[0].minimos, ((2,),))
                break
            self.assertFalse(plan.incierto)
            s = plan.siguiente
            orden.append((s.objetivo, s.prs))
            valores = ("falla", "falla") if s.objetivo == "C" or s.prs == (2,) else ("pasa", "pasa")
            evidencias.append(self.evidencia_pura(s, valores))
        self.assertEqual(orden[2:], [("subconjunto", (3,)), ("subconjunto", (1,)), ("subconjunto", (2,))])

    def test_minimo_triple_y_varios_minimos_sin_atajos_por_archivos(self):
        for fallan in (((1, 2), (1, 3)), ()):
            evidencias = []
            for _ in range(12):
                plan = planificar((F,), (1, 2, 3), tuple(evidencias), 3600)
                if plan.terminado:
                    esperados = fallan or ((1, 2, 3),)
                    self.assertEqual(plan.causas[0].minimos, esperados)
                    break
                s = plan.siguiente
                valores = ("falla", "falla") if s.objetivo == "C" or s.prs in fallan else ("pasa", "pasa")
                evidencias.append(self.evidencia_pura(s, valores))
            else:
                self.fail("no encontró todos los mínimos")

    def test_duracion_actual_aumenta_estimacion_y_presupuesto_limita_siguiente(self):
        primero = planificar((F,), (1, 2, 3), (), 60)
        self.assertEqual(primero.siguiente.costo_s, 20)
        evidencia = self.evidencia_pura(primero.siguiente, ("falla", "falla"), duracion=20)
        siguiente = planificar((F,), (1, 2, 3), (evidencia,), 60)
        self.assertIsNone(siguiente.siguiente)
        self.assertIn("presupuesto-agotado", siguiente.incierto)
        exacto = planificar((F,), (1, 2, 3), (evidencia,), 80)
        self.assertEqual(exacto.siguiente.costo_s, 40)

    def test_ausente_omitida_firma_distinta_y_base_mixta_pasan_a_juicio(self):
        c = planificar((F,), (1, 2, 3), (), 3600).siguiente
        ec = self.evidencia_pura(c, ("falla", "falla"))
        b = planificar((F,), (1, 2, 3), (ec,), 3600).siguiente
        for valores, firma in ((("ausente", "ausente"), None), (("omitida", "omitida"), None),
                               (("falla", "pasa"), None), (("falla", "falla"), "otra firma")):
            plan = planificar((F,), (1, 2, 3), (ec, self.evidencia_pura(b, valores, firma)), 3600)
            self.assertTrue(plan.incierto)
            self.assertFalse(plan.terminado)

    def test_firma_origen_vacia_usa_confirmacion_y_no_atribuye_firma_vacia(self):
        f = replace(F, firma="")
        c = planificar((f,), (1,), (), 3600).siguiente
        ec = self.evidencia_pura(c, ("falla", "falla"), firma="firma-nueva")
        b = planificar((f,), (1,), (ec,), 3600).siguiente
        plan = planificar((f,), (1,), (ec, self.evidencia_pura(b, ("pasa", "pasa"))), 3600)
        self.assertEqual(plan.causas[0].fallo.firma, "firma-nueva")
        self.assertEqual(plan.causas[0].minimos, ((1,),))

    def test_observacion_incompleta_guarda_resultado_y_retiene_efectos(self):
        esperando, efectos = paso(self.estado, self.obs)
        self.runner.responder = lambda argv: suite_fixture()
        llegada = ejecutar(efectos[0], esperando, self.obs, self.git, self.adaptador).observacion
        incompleta = replace(llegada, prs=(replace(self.obs.prs[0], completa=False),) + self.obs.prs[1:])
        # El recibo completo llega con la admisión retenida.
        diagnosticando, efectos = paso(esperando, incompleta)
        self.assertIsInstance(diagnosticando.trenes[0].fase, Diagnosticando)
        self.assertEqual(efectos, ())
        recuperado, efectos = paso(diagnosticando, self.obs)
        self.assertEqual(efectos[0].tipo, "repetir")
        self.assertEqual(len(self.runner.llamadas), 1)

    def test_reanudar_puede_cambiar_carpeta_por_traslado_sin_perder_resultado(self):
        fase = Corriendo(CANDIDATO, "recibo-anterior", reanudaciones=1, reanudar="comando")
        estado = replace(self.estado, trenes=(replace(self.estado.trenes[0], fase=fase),))
        final, _ = paso(estado, replace(self.obs, tren_id="lote", suite_intento=1,
                         suite="recibo-trasladado", resultado_suite=Completo("verde")))
        self.assertIsInstance(final.trenes[0].fase, Certificado)
        self.assertEqual(final.trenes[0].fase.suite, "recibo-trasladado")

    def test_sobrevivientes_no_agregan_ticket_nuevo_y_reciben_suite_completa(self):
        extra = Entrada(Entrega("example/project", 4, "9" * 40, "apto", "dirigida"), 4)
        self.estado = replace(self.estado, entradas=self.estado.entradas + (extra,))
        self.obs = replace(self.obs, prs=self.obs.prs + (VistaPR(4, "9" * 40, apto=True,
                           hallazgos=0, dirigida=True, ci="verde", conflicto=False),))
        estado, efectos, _ = self.diagnosticar(lambda objetivo:
            ("falla", "falla") if objetivo in ("C", (2,)) else ("pasa", "pasa"))
        self.assertIsNone(estado.entradas[3].tren)
        for _ in range(4):
            efecto = next(e for e in efectos if e.tipo != "devolver")
            if efecto.tipo == "iniciar-suite":
                break
            llegada = ejecutar(efecto, estado, self.obs, self.git, self.adaptador)
            estado, efectos = paso(estado, llegada.observacion)
            if not efectos:  # Armado conserva el resultado antes de solicitar CI.
                estado, efectos = paso(estado, self.obs)
        else:
            self.fail("no llegó a la suite completa")
        candidato = estado.trenes[1].fase.candidato
        self.runner.responder = lambda argv: suite_fixture(candidato, 0, ())
        llegada = ejecutar(efecto, estado, self.obs, self.git, self.adaptador)
        final, _ = paso(estado, llegada.observacion)
        self.assertIsInstance(final.trenes[1].fase, Certificado)
        self.assertEqual(final.trenes[1].recibos, estado.trenes[1].recibos)
        self.assertIsNone(final.entradas[3].tren)
        self.assertIn("--suite", self.runner.llamadas[-1])
        self.assertIn("final", self.runner.llamadas[-1])


    def test_rojo_con_restantes_fail_fast_sigue_siendo_rojo(self):
        r = suite_fixture()
        r["restantes"] = ["check-pendiente", {"parte": "parte-2", "motivo": "no-corrida"}]
        self.assertEqual(leer_suite(r, C, B).veredicto, "rojo")
        self.assertEqual(leer_suite(r, C, B).restantes,
                         ("check-pendiente", '{"motivo": "no-corrida", "parte": "parte-2"}'))
        r["veredicto"] = 0
        r["solo_candidato"] = []
        with self.assertRaises(ResultadoInvalido):
            leer_suite(r, C, B)

    def test_rojo_con_otra_parte_cortada_por_fail_fast_es_rojo_y_no_acredita_lo_cortado(self):
        r = suite_cortada_fixture()
        resultado = leer_suite(r, C, B)
        self.assertEqual((resultado.veredicto, resultado.fallos), ("rojo", (F,)))
        self.assertEqual(resultado.restantes, ("check-pendiente",) + tuple(
            json.dumps(f, sort_keys=True) for f in r["sospecha_arnes"]))
        def verde_con_parte_cortada(r):
            r.update(veredicto=0, solo_candidato=[], restantes=[], sospecha_arnes=[])
            r["partes"][0].update(veredicto=0, solo_candidato=[])
        # Sin rojo de producto, una parte en 75 o una sospecha de arnés siguen siendo inválidas;
        # con rojo, una parte en 75 exige que el corte esté declarado.
        for mutar, codigo in (
                (lambda r: r.update(veredicto=0, solo_candidato=[], restantes=[]), "arnes-sin-75"),
                (verde_con_parte_cortada, "parte-incompleta"),
                (lambda r: r.update(restantes=[], sospecha_arnes=[]), "parte-incompleta")):
            roto = deepcopy(r)
            mutar(roto)
            with self.assertRaises(ResultadoInvalido) as error:
                leer_suite(roto, C, B)
            self.assertEqual(error.exception.resultado.codigo, codigo)

    def test_preexistente_con_parte_cortada_no_certifica_lo_cortado(self):
        r = suite_cortada_fixture()
        r["restantes"] = []
        estado, efectos, solicitudes = self.diagnosticar(lambda _: ("falla", "falla"), suite=r)
        self.assertEqual(solicitudes, ["C", "B"])
        self.assertIsInstance(estado.trenes[0].fase, Diagnosticando)
        self.assertEqual((estado.pausa.motivo, estado.pausa.detalle), ("necesita-juicio", "suite-incompleta"))
        self.assertEqual(efectos, ())

    def test_rojo_con_parte_cortada_diagnostica_y_devuelve_al_culpable(self):
        estado, efectos, solicitudes = self.diagnosticar(lambda objetivo:
            ("falla", "falla") if objetivo in ("C", (2,)) else ("pasa", "pasa"),
            suite=suite_cortada_fixture())
        self.assertEqual(solicitudes, ["C", "B", (1,), (2,), (3,)])
        self.assertEqual(estado.trenes[0].fase, Terminal("DEVUELTO"))
        self.assertEqual(estado.entradas[1].terminal, Terminal("DEVUELTO"))
        self.assertEqual(estado.trenes[1].fase, Congelado(B))

    def test_presupuesto_se_agota_despues_de_confirmar_sin_armar_subconjuntos(self):
        self.obs = replace(self.obs, costo_suite_sana_s=110)  # 55: C20 + B20, no cabe otro20.
        estado, efectos, solicitudes = self.diagnosticar(lambda objetivo:
            ("falla", "falla") if objetivo == "C" else ("pasa", "pasa"))
        self.assertEqual(solicitudes, ["C", "B"])
        self.assertFalse(self.git.armados)
        self.assertEqual(estado.pausa.motivo, "necesita-juicio")
        self.assertIn("presupuesto", estado.pausa.detalle)
        self.assertEqual(efectos, ())

    def test_repeticion_no_se_ejecuta_antes_de_espera_ni_sin_presupuesto(self):
        self.obs = replace(self.obs, costo_suite_sana_s=60)
        estado, efectos, _ = self.iniciar()
        original = efectos[0]
        def responder(argv):
            r = repeticion_fixture(Path(argv[argv.index("--repetir") + 1]), C)
            r.update(veredicto=75, completa=False)
            return r
        self.runner.responder = responder
        llegada = ejecutar(original, estado, self.obs, self.git, self.adaptador)
        estado, _ = paso(estado, llegada.observacion)
        with self.assertRaises(ValueError):
            ejecutar(original, estado, self.obs, self.git, self.adaptador)
        final, efectos = paso(estado, replace(self.obs, ahora=400))
        self.assertEqual(final.pausa.motivo, "necesita-juicio")
        self.assertIn("presupuesto", final.pausa.detalle)
        self.assertEqual(efectos, ())
        self.assertEqual(len(self.runner.llamadas), 2)

    def test_varias_unidades_agregan_una_devolucion_por_pr_con_comando_concreto(self):
        f2 = replace(F, unidad="tests/test_otro.py::test_otro", firma="ValueError: otro")
        self.runner.responder = lambda argv: suite_fixture(fallos=(F, f2))
        estado, efectos = paso(self.estado, self.obs)
        llegada = ejecutar(efectos[0], estado, self.obs, self.git, self.adaptador)
        estado, efectos = paso(estado, llegada.observacion)
        def responder(argv):
            origen = Path(argv[argv.index("--repetir") + 1])
            commit = argv[argv.index("--sha") + 1]
            unidad = argv[argv.index("--unidad") + 1].split("=", 1)[1]
            f = F if unidad == F.unidad else f2
            grupo = self.git.commits.get(commit, ())
            valores = ("falla", "falla") if commit == C or grupo == (1,) else ("pasa", "pasa")
            return repeticion_fixture(origen, commit, fallo=f, valores=valores)
        self.runner.responder = responder
        for _ in range(30):
            if isinstance(estado.trenes[0].fase, Terminal):
                break
            llegada = ejecutar(efectos[0], estado, self.obs, self.git, self.adaptador)
            estado, efectos = paso(estado, llegada.observacion)
        else:
            self.fail("no concluyó el diagnóstico de dos unidades")
        devoluciones = [e for e in efectos if e.tipo == "devolver"]
        self.assertEqual(len(devoluciones), 1)
        detalles = json.loads(devoluciones[0].datos[2])["fallos"]
        self.assertEqual({f["unidad"] for f in detalles}, {F.unidad, f2.unidad})
        for f in detalles:
            argv = shlex.split(f["comando"])
            wt = argv[argv.index("--worktree") + 1]
            self.assertEqual(wt, str(self.git.worktree(argv[argv.index("--sha") + 1])))
            self.assertNotIn("<", wt)
            self.assertEqual(f["conjunto_causal"], [1])

    def test_iniciar_suite_retiene_si_ci_candidato_no_es_verde(self):
        estado, efectos = paso(self.estado, self.obs)
        llegada = ejecutar(efectos[0], estado, replace(self.obs, ci_candidato="pendiente"),
                           self.git, self.adaptador)
        self.assertFalse(llegada.completo)
        self.assertEqual(self.runner.llamadas, [])

    def test_caja_usa_el_contrato_de_hasito_con_estado_propio(self):
        from adaptadores import seleccionar
        lanzador = str(self.raiz / "run.sh")
        caja = seleccionar({"adaptador": "caja", "lanzador": lanzador}, self.git)
        hasito = seleccionar({"lanzador_hasito": lanzador}, self.git)
        self.assertIsInstance(caja, Hasito)
        self.assertEqual(caja.estado, (self.raiz / "state" / "pao-tren" / "caja").resolve())
        caja.runner = self.runner
        self.adaptador = caja
        estado, _, _ = self.iniciar(0)
        self.assertIsInstance(estado.trenes[0].fase, Certificado)
        self.assertTrue(any(caja.estado.iterdir()))
        self.assertFalse(hasito.estado.exists())
        for config in ({"adaptador": "caja"}, {"adaptador": "caja", "lanzador_hasito": lanzador},
                       {"adaptador": "caja", "lanzador": "relativo"}):
            with self.subTest(config=config), self.assertRaises(ValueError):
                seleccionar(config, self.git)

    def test_mitote_usa_el_contrato_de_hasito_con_estado_propio(self):
        from adaptadores import seleccionar
        lanzador = str(self.raiz / "run.sh")
        mitote = seleccionar({"adaptador": "mitote", "lanzador": lanzador, "prelanzar": True,
                              "reserva_boat": True}, self.git)
        self.assertIsInstance(mitote, Hasito)
        self.assertEqual(mitote.estado, (self.raiz / "state" / "pao-tren" / "mitote").resolve())
        self.assertEqual(mitote.clases_boat, ())
        mitote.runner = self.runner
        self.adaptador = mitote
        estado, _, _ = self.iniciar(0)
        self.assertIsInstance(estado.trenes[0].fase, Certificado)
        self.assertTrue(any(mitote.estado.iterdir()))
        for config in ({"adaptador": "mitote"}, {"adaptador": "mitote", "lanzador_hasito": lanzador},
                       {"adaptador": "mitote", "lanzador": "relativo"}):
            with self.subTest(config=config), self.assertRaises(ValueError):
                seleccionar(config, self.git)


class IntegracionGitTests(git_fixtures.AterrizajeTests):
    def test_verde_adaptador_hasta_cas_aterrizado_y_worktrees_durables(self):
        estado, candidato, obs = self.armar()
        estado, _ = paso(estado, obs)
        obs = replace(obs, ci_candidato="verde", ci_recibo="ci-real")
        estado, efectos = paso(estado, obs)
        runner = RunnerFalso(self.raiz, candidato)
        hasito = Hasito(self.raiz / "run.sh", self.git, runner)
        llegada = ejecutar(efectos[0], estado, obs, self.git, hasito)
        estado, _ = paso(estado, llegada.observacion)
        self.assertIsInstance(estado.trenes[0].fase, Certificado)
        wt = self.git.worktree(candidato.C)
        self.assertTrue(wt.is_dir())
        self.assertEqual(self.git.worktree(candidato.C), wt)
        self.assertEqual(self.comando(wt, "rev-parse", "HEAD"), candidato.C)
        self.assertEqual(self.comando(wt, "rev-parse", "--abbrev-ref", "HEAD"), "HEAD")
        # macOS puede devolver /private/var donde tempfile usó su alias /var.
        self.assertEqual(Path(self.comando(wt, "rev-parse", "--git-common-dir")).resolve(),
                         self.git.ruta.resolve())
        self.assertTrue(self.git.worktree(candidato.B).is_dir())
        estado, efectos = paso(estado, self.ci_verde(estado, obs))
        llegada = self.promover(efectos[0], estado, obs)
        final, _ = paso(estado, llegada.observacion)
        self.assertEqual(final.trenes[0].fase, Terminal("ATERRIZADO"))
        self.assertEqual(self.remoto(), candidato.C)
        self.assertTrue(wt.is_dir())


def load_tests(loader, tests, pattern):
    return unittest.TestSuite([loader.loadTestsFromTestCase(HasitoTests),
        unittest.TestSuite(IntegracionGitTests(n) for n in sorted(IntegracionGitTests.__dict__)
                          if n.startswith("test_"))])
