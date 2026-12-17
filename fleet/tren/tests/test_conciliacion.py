"""Fronteras durables entre el escritor, el juicio y el transporte."""
import json
import os
import subprocess
import sys
import time
import unittest
from unittest.mock import patch

import test_barrera_ci as b
import test_u16_r1 as u16
from test_obligaciones import certificado, escenario, respuestas
from compactacion_ledger import compactar
import obligaciones
from dominio import EsperandoCI, Motivo, Promoviendo, Rechazado, Terminal, clave
from git_ops import FalloGit
from ledger import CandadoOcupado
from observador import LimiteGitHub


def esperar(ruta):
    limite = time.monotonic() + 30
    while not ruta.exists():
        if time.monotonic() > limite:
            raise AssertionError("no alcanzó " + ruta.name)
        time.sleep(0.01)


def retener_git(ruta):
    """El hijo sobrevive al proceso del tick y ejecuta el push real al recibir la señal."""
    ctx = b.ContextoR1(ruta)
    ejecutar = ctx.git.ejecutar

    def interceptar(argv, **kw):
        if "push" not in argv or not argv[-1].endswith(":refs/heads/main"):
            return ejecutar(argv, **kw)
        subprocess.Popen([sys.executable, "-IB", "-c", """
import os, sys, time
from pathlib import Path
d = Path(sys.argv[1])
(d/'vivo').touch()
fin = time.monotonic() + 45
while not (d/'continuar').exists():
    if time.monotonic() >= fin:
        sys.exit(2)
    time.sleep(0.01)
os.execvp('git', sys.argv[2:])
""", str(ctx.raiz), *argv], pass_fds=kw.get("pass_fds", ()), env=kw["env"],
                         stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        esperar(ctx.raiz / "vivo")
        os._exit(78)

    ctx.git.ejecutar = interceptar
    ctx.tick(400)


class Ascendencia(unittest.TestCase):
    def mover(self, a, c, padre, profundidad=1, anterior=None):
        y = a.comando(a.origen, "-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid",
                      "commit-tree", c.arbol, "-p", padre, "-m", "otro")
        a.comando(a.origen, "update-ref", "refs/heads/main", y, anterior or c.B)
        copia = a.ctx.git.ruta
        a.comando(copia, "fetch", f"--depth={profundidad}", a.origen.as_uri(), "main")
        self.assertEqual(a.comando(copia, "rev-parse", "--is-shallow-repository"), "true")
        for ruta, esperado in ((a.origen, padre == c.C), (copia, profundidad > 1 and padre == c.C)):
            prueba = subprocess.run(["git", "-C", str(ruta), "merge-base", "--is-ancestor", c.C, y],
                                    timeout=30)
            self.assertEqual(prueba.returncode, 0 if esperado else 1)
        return y

    def pendiente(self, a, tren):
        self.assertIsInstance(a.original(tren.id).fase, Promoviendo)
        self.assertFalse(a.avisos("avisar-aterrizaje") + a.avisos("avisar-caducidad") + a.avisos("devolver"))
        with a.ledger() as l:
            self.assertTrue(any(json.loads(f["payload"])["tipo"] == "promover" for f in l.outbox(b.REPO)))
            return obligaciones.pendientes(l.db, b.REPO)

    def completar(self, a, tren):
        a.comando(a.ctx.git.ruta, "fetch", "--unshallow", a.origen.as_uri(), "main")
        for t in (760, 880, 1000):
            a.reiniciar()
            a.ctx.tick(t)
        with a.ledger() as l:
            self.assertFalse(obligaciones.pendientes(l.db, b.REPO))
            self.assertFalse(l.db.execute("SELECT 1 FROM pre_aterrizajes WHERE pendiente").fetchone())
        self.assertEqual(len(a.comando(a.origen, "reflog", "show", "main").splitlines()), 1)
        return a.original(tren.id).fase

    def test_rechazo_propio_y_punta_de_tercero(self):
        for custodia in (True, False):
            for llega in (True, False):
                with self.subTest(custodia=custodia, llega=llega), escenario() as a:
                    c = certificado(a, custodia)
                    tren = a.estado().trenes[-1]
                    a.ctx.config.update(apartar_diagnosticos=custodia,
                                        pre_aterrizaje=dict(comando=[sys.executable], plazo_s=10))
                    hook = a.origen / "hooks/pre-receive"
                    hook.write_text("#!/bin/sh\ncat >> ../rechazos\nexit 1\n")
                    hook.chmod(0o700)
                    a.cortar(400, "envio-terminado")
                    y = self.mover(a, c, c.C if llega else c.B)
                    with patch("preaterrizaje.invocar", return_value="cancelado") as gancho:
                        for t in (520, 640):
                            a.reiniciar()
                            with respuestas(a, lambda i, d: None) as vistas:
                                a.ctx.tick(t)
                            self.assertEqual(vistas[0]["merged"], llega)
                            gancho.assert_not_called()
                            hechos = self.pendiente(a, tren)
                            self.assertEqual(hechos["envio", tren.id]["estado"], "rechazado")
                            self.assertEqual(hechos["movimiento", tren.id]["punta"], y)
                            if llega:
                                self.assertEqual(hechos["rechazo", tren.recibos[0]]["motivo"], Motivo.CERRADO.value)
                            with a.ledger() as l:
                                fila, = l.db.execute("SELECT payload FROM pre_aterrizajes WHERE pendiente")
                                self.assertTrue(json.loads(fila[0])["cancelacion_requerida"])
                        self.assertEqual(compactar()[0], 0)
                        fase = self.completar(a, tren)
                        self.assertEqual([x.args[-1] for x in gancho.call_args_list], [] if llega else ["cancelar"])
                    self.assertEqual(fase, Terminal("ATERRIZADO" if llega else "REARMAR"))
                    if not llega:
                        self.assertEqual(a.estado().pausa.motivo, "escritor-externo")
                    self.assertEqual(len(a.avisos("avisar-aterrizaje")), int(llega))
                    self.assertFalse(a.avisos("avisar-caducidad"))
                    self.assertEqual((a.raiz / "rechazos").read_text().splitlines(),
                                     [f"{c.B} {c.C} refs/heads/main"])
                    self.assertEqual(sum(p.endswith(":refs/heads/main") for p in
                                         b.activo.ActivoTests.lineas(a, "pushes.log")), 1)

    def test_rojo_o_rechazo_sin_gancho(self):
        for rojo in (True, False):
            with self.subTest(rojo=rojo), escenario() as a:
                c = a.certificar()
                tren = a.estado().trenes[-1]
                if rojo:
                    a.cortar(400, lectura="rojo")
                else:
                    (a.raiz / "rechazar-push").touch()
                    a.cortar(400, "efecto-ejecutado")
                self.mover(a, c, c.C)
                for t in (520, 640):
                    a.reiniciar()
                    a.ctx.tick(t)
                    hechos = self.pendiente(a, tren)
                    self.assertIn(("rojo" if rojo else "envio", tren.id), hechos)
                self.assertEqual(self.completar(a, tren), Terminal("ATERRIZADO"))
                self.assertEqual(len(a.avisos("avisar-aterrizaje")), 1)
                self.assertFalse(a.avisos("avisar-caducidad") + a.avisos("devolver"))

    def test_cambio_entre_observacion_y_efecto(self):
        with escenario() as a:
            c = certificado(a, False)
            a.ctx.config["apartar_diagnosticos"] = False
            tren = a.estado().trenes[-1]

            def cambiar(nombre, efecto):
                if nombre == "antes-ejecutar" and efecto.tipo == "promover":
                    self.mover(a, c, c.C)

            a.ctx.tick(400, frontera=cambiar)
            self.assertNotEqual(a.remoto(), c.B)
            a.reiniciar()
            a.ctx.tick(520)
            self.pendiente(a, tren)
            self.assertEqual(self.completar(a, tren), Terminal("ATERRIZADO"))
            self.assertFalse(any(p.endswith(":refs/heads/main") for p in
                                 b.activo.ActivoTests.lineas(a, "pushes.log")))

    def test_sucesor_tras_resultado_guardado(self):
        for profundidad in (1, 3):
            with self.subTest(profundidad=profundidad), escenario() as a:
                c = a.certificar()
                tren = a.estado().trenes[-1]
                a.ctx.tick(400)
                with a.ledger() as l:
                    fila, = l.outbox(b.REPO)
                    self.assertEqual(fila["estado"], "resultado")
                self.mover(a, c, c.C, profundidad, anterior=c.C)
                a.reiniciar()
                a.ctx.tick(520)
                if profundidad == 1:
                    self.pendiente(a, tren)
                    a.comando(a.ctx.git.ruta, "fetch", "--unshallow", a.origen.as_uri(), "main")
                else:
                    self.assertEqual(a.original(tren.id).fase, Terminal("ATERRIZADO"))
                for t in (640, 760, 880):
                    a.reiniciar()
                    a.ctx.tick(t)
                self.assertEqual(a.original(tren.id).fase, Terminal("ATERRIZADO"))
                self.assertEqual(len(a.avisos("avisar-aterrizaje")), 1)
                self.assertFalse(a.avisos("avisar-caducidad"))

    def test_bloqueo_guardado_y_punta_incompleta(self):
        with escenario() as a:
            c = certificado(a, False)
            tren = a.estado().trenes[-1]
            a.ctx.config["pre_aterrizaje"] = dict(comando=[sys.executable], plazo_s=10)
            with patch("preaterrizaje.invocar", side_effect=["pausar", "cancelado"]):
                a.ctx.tick(400)
            with a.ledger() as l:
                fila, = l.outbox(b.REPO)
                self.assertEqual(json.loads(fila["resultado"])["observacion"]["main"]["_tipo"], "BloqueoPrevia")
            self.mover(a, c, c.B)
            a.reiniciar()
            a.ctx.tick(520)
            self.pendiente(a, tren)
            self.assertIsNone(a.estado().pausa)
            self.assertEqual(self.completar(a, tren), Terminal("REARMAR"))
            self.assertEqual(a.estado().pausa.motivo, "escritor-externo")

    def test_prueba_ilegible(self):
        for error in ("historia", "ilegible", "ascendencia", "descarga", "otra-punta"):
            with self.subTest(error=error), escenario() as a:
                c = certificado(a, False)
                tren = a.estado().trenes[-1]
                a.cortar(400, "antes-ejecutar")
                y = self.mover(a, c, c.B)
                a.reiniciar()
                git = a.ctx.git.git
                alcanzado = []

                def fallar(*args, **kw):
                    if error == "otra-punta" and args == ("rev-parse", "--verify", "FETCH_HEAD^{commit}"):
                        alcanzado.append(args)
                        return subprocess.CompletedProcess(args, 0, c.B, "")
                    if ((error == "descarga" and args[0] == "fetch" and args[-1] == y) or
                            (error == "ascendencia" and args == ("merge-base", "--is-ancestor", c.C, y)) or
                            (error in ("historia", "ilegible") and args == ("rev-parse", "--is-shallow-repository"))):
                        alcanzado.append(args)
                        if error == "ilegible":
                            return subprocess.CompletedProcess(args, 0, "?", "")
                        return subprocess.CompletedProcess(args, 128, "false", "")
                    return git(*args, **kw)

                with patch.object(a.ctx.git, "git", fallar):
                    a.ctx.tick(520)
                self.assertTrue(alcanzado)
                self.pendiente(a, tren)
                self.assertEqual(self.completar(a, tren), Terminal("REARMAR"))
                self.assertEqual(a.estado().pausa.motivo, "escritor-externo")


class Conciliacion(unittest.TestCase):
    def test_escritor_huerfano(self):
        with escenario() as a:
            c = a.certificar()
            a.reiniciar()
            hijo = b.activo.ActivoTests.hijo(a, "from test_conciliacion import retener_git; retener_git(sys.argv[3])")
            out, err = hijo.communicate(timeout=60)
            try:
                self.assertEqual(hijo.returncode, 78, out + err)
                self.assertEqual(a.remoto(), c.B)
                with a.ledger() as diario, self.assertRaises(CandadoOcupado), diario.candado(b.REPO, 0):
                    self.fail("otro ejecutor pudo adquirir el carril")
            finally:
                (a.raiz / "continuar").touch()
                with a.ledger() as diario, diario.candado(b.REPO, 45):
                    pass
            self.assertEqual(a.remoto(), c.C)
            for t in (520, 640):
                a.ctx.tick(t)
            self.assertEqual(len(a.comando(a.origen, "reflog", "show", "main").splitlines()), 1)
            self.assertEqual(len(a.avisos("avisar-aterrizaje")), 1)
            self.assertFalse(a.avisos("avisar-caducidad"))

    def test_desconexion_y_llegada(self):
        with escenario() as a:
            c = a.certificar()
            a.ctx.config["pre_aterrizaje"] = dict(comando=[sys.executable], plazo_s=10)
            git = a.ctx.git.git
            envios = []

            def perder(*args, **kwargs):
                if args[0] == "push" and args[-1].endswith(":refs/heads/main"):
                    envios.append(args[-1])
                    raise FalloGit("transporte-push")
                return git(*args, **kwargs)

            with patch("preaterrizaje.invocar", return_value="seguir") as gancho:
                with patch.object(a.ctx.git, "git", perder):
                    a.ctx.tick(400)
                for t in (520, 640):
                    a.reiniciar()
                    a.ctx.tick(t)
                    self.assertEqual(a.remoto(), c.B)
                self.assertEqual(envios, [c.C + ":refs/heads/main"])
                self.assertEqual([x.args[-1] for x in gancho.call_args_list], ["verificar"])
                a.comando(a.origen, "update-ref", "refs/heads/main", c.C, c.B)
                for t in (760, 880):
                    a.ctx.tick(t)
                self.assertEqual(len(a.avisos("avisar-aterrizaje")), 1)
                self.assertEqual(gancho.call_count, 1)

    def test_tras_acuse(self):
        for destino in ("sucesor", "B"):
            with self.subTest(destino=destino), escenario() as a:
                c = a.certificar()
                tren = a.estado().trenes[-1]
                a.ctx.tick(400)
                self.assertEqual(a.remoto(), c.C)
                self.assertIsInstance(a.estado().trenes[-1].fase, Promoviendo)
                y = c.B
                if destino == "sucesor":
                    y = a.comando(a.origen, "-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid",
                                  "commit-tree", c.arbol, "-p", c.C, "-m", "posterior")
                a.comando(a.origen, "update-ref", "refs/heads/main", y, c.C)
                a.reiniciar()
                if destino == "sucesor":
                    with patch.object(a.ctx.git, "traer", side_effect=FalloGit("incierto")):
                        a.ctx.tick(520)
                    self.assertIsInstance(a.original(tren.id).fase, Promoviendo)
                a.ctx.tick(640)
                self.assertEqual(a.remoto(), y)
                self.assertEqual(len(a.avisos("avisar-aterrizaje")), int(y != c.B))
                if y == c.B:
                    self.assertEqual(a.estado().pausa.motivo, "escritor-externo")
                else:
                    self.assertFalse(a.avisos("avisar-caducidad"))
                    self.assertEqual(a.original(tren.id).fase, Terminal("ATERRIZADO"))

    def test_cuota_dos_rechazos_y_llegada(self):
        for lectores in (1, 8):
            with self.subTest(lectores=lectores), escenario() as a:
                c = a.certificar()
                a.cortar(400, "antes-ejecutar")
                otro = a.agregar(10)
                a.agregar(11)
                a.reiniciar()
                a.ctx.observador.paralelas = lectores
                api = a.ctx.observador.api
                observados = []

                def consultar(endpoint, *args, **kwargs):
                    if endpoint.endswith("/pulls/11"):
                        raise LimiteGitHub("core", 700)
                    doc = api(endpoint, *args, **kwargs)
                    if endpoint.endswith(("/pulls/9", "/pulls/10")):
                        doc["base"]["ref"] = "release"
                        observados.append(doc["number"])
                    return doc

                with patch.object(a.ctx.observador, "api", consultar), self.assertRaises(LimiteGitHub):
                    a.ctx.tick(520)
                self.assertEqual(sorted(observados), [9, 10])
                self.assertFalse(a.avisos("avisar-caducidad"))
                a.comando(a.origen, "update-ref", "refs/heads/main", c.C, c.B)
                a.reiniciar()
                for t in (760, 880):
                    a.ctx.tick(t)
                recibo = clave("entrega", b.REPO, 10, otro)
                entrada = next(e for e in a.estado().entradas if e.entrega.recibo == recibo)
                self.assertEqual(entrada.admision, Rechazado(Motivo.BASE))
                self.assertEqual(a.avisos("avisar-caducidad"), [clave("caduca", recibo)])
                self.assertEqual(len(a.avisos("avisar-aterrizaje")), 1)
                a.sin_envio(c.C)

    def test_corte_de_evidencia_y_cancelacion(self):
        for punto in ("antes-evidencia", "evidencia-guardada"):
            with self.subTest(punto=punto), escenario() as a:
                c = a.certificar()
                tren = a.estado().trenes[-1]
                a.ctx.config["pre_aterrizaje"] = dict(comando=[sys.executable], plazo_s=10)
                a.cortar(400, punto, lectura="rojo")
                a.ctx.config.pop("pre_aterrizaje")
                a.reiniciar()
                with patch("preaterrizaje.invocar", side_effect=["error", "cancelado"]) as gancho:
                    a.ctx.tick(520)
                    self.assertEqual(a.remoto(), c.B)
                    self.assertEqual(gancho.call_count, 1)
                    a.reiniciar()
                    a.ctx.tick(640)
                    self.assertEqual([x.args[-1] for x in gancho.call_args_list], ["cancelar"] * 2)
                    self.assertEqual(gancho.call_args_list[0].args[1], gancho.call_args_list[1].args[1])
                a.ctx.tick(760)
                self.assertEqual(a.original(tren.id).fase, Terminal(
                    "ATERRIZADO" if punto == "antes-evidencia" else "REARMAR"))

    def test_ventana_despues_del_commit(self):
        for aparece in (False, True):
            with self.subTest(aparece=aparece), escenario() as a:
                c = a.certificar()
                head = a.estado().entradas[-1].entrega.head
                ventana = [dict(head=head, ventana=dict(inicio="2026-01-01T00:00:00Z",
                                                       fin="2026-01-01T01:00:00Z"))]
                ahora = [1767225600]
                vistos = []
                if not aparece:
                    a.ctx.config["heads_autorizados"] = ventana

                def corte(nombre, efecto):
                    if nombre == "envio-guardado":
                        vistos.append(nombre)
                        ahora[0] += 3600

                def cambiar(i, doc):
                    if aparece and i == 2:
                        a.ctx.config["heads_autorizados"] = ventana

                with patch("preaterrizaje.time.time", side_effect=lambda: ahora[0]), respuestas(a, cambiar) as vistas:
                    a.ctx.tick(400, frontera=corte)
                self.assertEqual(len(vistas), 4)
                self.assertEqual(len(vistos), int(not aparece))
                self.assertEqual(a.remoto(), c.B)
                a.comprobar_envios(0)

    def test_rojo_anterior_al_juicio(self):
        a = u16.CasosCI()
        self.addCleanup(a.doCleanups)
        a.setUp()
        estado = a.individual()
        tren = estado.trenes[0]
        a.guardar_pausa_historica(estado, 9000)
        a.contexto = b.ContextoR1(a.ruta_contexto)
        head = tren.fase.candidato.C
        a.guardar_ci(dict(head=head, checks=[dict(b.check("failure"), head_sha=head)],
                          suites=[dict(id=1, head_sha=head, head_branch="tren/" + tren.id)]))
        a.contexto.tick(9100)
        self.assertIsInstance(a.estado().trenes[0].fase, EsperandoCI)
        a.juicio("reanudar")
        a.guardar_ci(dict(head=head, checks=[dict(b.check("success"), head_sha=head)]))
        a.contexto.tick(9100)
        self.assertEqual(a.estado().trenes[0].fase, Terminal("REARMAR"))
        with a.ledger() as diario:
            self.assertEqual(diario.decisiones(b.REPO)[-1]["estado"], "rechazada")
        self.assertEqual(a.remoto(), a.B)

    def test_pausa_con_avance_y_retorno_a_base(self):
        with escenario() as a:
            c = a.certificar()
            tren = a.estado().trenes[-1]
            a.cortar(1300, lectura="rojo")
            a.orden(1370, "pausa", "--minutos", "1")
            y = a.avanzar_main(tren)
            with patch.object(a.ctx.git, "reconciliar", side_effect=AssertionError):
                a.ctx.tick(1420)
            self.assertEqual(a.estado().pausa.hasta, 1480)
            a.comando(a.origen, "update-ref", "refs/heads/main", c.B, y)
            a.reiniciar()
            a.ctx.tick(1480)
            pausa = a.estado().pausa
            self.assertIsNotNone(pausa)
            self.assertEqual((pausa.motivo, pausa.main, pausa.tren_externo), ("escritor-externo", y, tren.id))
            self.assertEqual(a.estado().entradas[-1].rearme_ci, tren.id)
            self.assertEqual(a.remoto(), c.B)
            envios = b.activo.ActivoTests.lineas(a, "pushes.log")
            self.assertFalse([p for p in envios if p.endswith(":refs/heads/main")])
            movimientos = a.comando(a.origen, "reflog", "show", "--format=%H", "main")
            self.assertEqual(movimientos.splitlines(), [c.B, y])

    def test_dos_pares_y_alto_riesgo(self):
        for caso in ("individual", "lote", "entre-pares", "id"):
            with self.subTest(caso=caso), escenario() as a:
                if caso == "lote":
                    a.preparar()
                    a.agregar(8)
                    a.agregar(9)
                    for t in (300, 420, 540, 660, 780, 900):
                        a.ctx.tick(t)
                else:
                    a.certificar()
                tren = a.estado().trenes[-1]
                self.assertEqual(len(tren.recibos), 2 if caso == "lote" else 1)
                ruta = a.raiz / "apto-9.json"
                doc = json.loads(ruta.read_text())
                ruta.write_text(json.dumps(dict(doc, verificado="Verificado")))
                a.ctx.config["heads_autorizados"] = [doc["head"]]

                def mutar(i, pr):
                    pr["head"]["repo"] = dict(full_name="fork/proyecto")
                    if caso == "id":
                        if i >= 3:
                            pr["id"] += 1
                    elif caso != "entre-pares" or i >= 3:
                        pr["labels"] = [dict(name="alto-riesgo")]

                log = a.raiz / "github.log"
                desde = len(log.read_text().splitlines())
                with respuestas(a, mutar) as vistas:
                    a.ctx.tick(1000)
                consultas = log.read_text().splitlines()[desde:]
                checks = [q for q in consultas if tren.fase.C in q and "/check-runs?" in q]
                print("lecturas", caso, len(vistas), "CI candidato", len(checks), consultas)
                self.assertEqual(len(vistas), dict(lote=2, individual=4, id=3).get(caso, 3))
                self.assertEqual(len(checks), 1 if caso == "lote" else 3)
                self.assertFalse(a.avisos("avisar-caducidad"))
                a.comprobar_envios(int(caso == "individual"))
                if caso == "lote":
                    self.assertEqual(a.original(tren.id).fase, Terminal("REARMAR"))

    def test_muerte_antes_del_transporte_o_despues_de_rechazo(self):
        for punto in ("antes-envio", "envio-guardado", "envio-terminado"):
            with self.subTest(punto=punto), escenario() as a:
                c = a.certificar()
                if punto == "envio-terminado":
                    (a.raiz / "rechazar-push").touch()
                a.cortar(400, punto)
                a.reiniciar()
                if punto == "envio-terminado":
                    (a.raiz / "rechazar-push").rename(a.raiz / "fin")
                for t in (520, 640, 760, 880):
                    a.ctx.tick(t)
                self.assertEqual(a.remoto(), c.C)
                a.comprobar_envios(1)
                self.assertEqual(len(a.avisos("avisar-aterrizaje")), 1)
                intentos = [e["intento"] for e in a.eventos("obligacion")
                            if e["tipo"] == "envio" and e["estado"] == "aceptado"]
                self.assertEqual(intentos, [2 if punto == "envio-terminado" else 1])

    def test_cuota_despues_del_check_rojo(self):
        for posicion in (1, 2, 3):
            with self.subTest(posicion=posicion), escenario() as a:
                c = a.certificar()
                tren = a.estado().trenes[-1]
                api = a.ctx.observador.api
                consultas = []
                if posicion == 1:
                    a.orden(390, "pausa", "--minutos", "1")

                def consultar(endpoint, *args, **kwargs):
                    doc = api(endpoint, *args, **kwargs)
                    if "/commits/" + c.C + "/" in endpoint:
                        if "/check-runs?" in endpoint:
                            consultas.append(endpoint)
                            if len(consultas) == posicion:
                                doc[0]["check_runs"][0]["conclusion"] = "failure"
                        if "/statuses?" in endpoint and len(consultas) == posicion:
                            raise LimiteGitHub("core", 500)
                    return doc

                with patch.object(a.ctx.observador, "api", consultar), self.assertRaises(LimiteGitHub):
                    a.ctx.tick(400)
                self.assertEqual(len(consultas), posicion)
                if posicion == 1:
                    with a.ledger() as l:
                        self.assertIsNotNone(l.siguiente_decision(b.REPO))
                    self.assertEqual(a.estado().trenes[-1], tren)
                a.reiniciar()
                for t in (520, 640):
                    a.ctx.tick(t)
                self.assertEqual(a.original(tren.id).fase, Terminal("REARMAR"))
                self.assertEqual(a.estado().entradas[-1].rearme_ci, tren.id)
                a.comprobar_envios(0)
