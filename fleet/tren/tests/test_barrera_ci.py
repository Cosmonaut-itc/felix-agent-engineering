"""Recuperación de la última lectura y admisión con Git local y API sintética."""
from dataclasses import replace
import json
import os
import sys
import unittest
from unittest.mock import patch

import test_activo as activo
import test_apartados as fixtures
from test_activo import REPO
from test_u16_r1 import ContextoR1, check
from dominio import (Certificado, EsperandoCI, Incierto, Motivo, Promoviendo,
                     Rechazado, Retenido, Terminal, admision_entrada, clave, recibo_ci)
from observador import LimiteGitHub


def proceso(ruta, cuando, punto, tipo, lectura):
    """Intérprete nuevo incluso al cortar dentro del COMMIT de recuperación."""
    import ledger
    ctx = ContextoR1(ruta)
    if punto == "durante-promover":
        ctx.muerte = punto
    if punto in ("guardar_foto", "guardar_paso"):
        objeto = ledger if punto == "guardar_foto" else ledger.Ledger
        guardar = getattr(objeto, punto)

        def morir(*args, **kwargs):
            guardar(*args, **kwargs)
            os._exit(78)

        setattr(objeto, punto, morir)

    def frontera(nombre, efecto):
        if nombre == punto and efecto and efecto.tipo == tipo:
            os._exit(78)

    refrescar = ctx.observador.refrescar

    def final(estado, ahora):
        if lectura == "checks":
            ruta_ci = ctx.raiz / "ci-r1.json"
            doc = json.loads(ruta_ci.read_text())
            doc["checks"].append(dict(check("failure", 2, 2), head_sha=doc["head"]))
            ruta_ci.write_text(json.dumps(doc))
            obs = refrescar(estado, ahora)
            assert obs.ci_recibo == recibo_ci(estado.trenes[-1]) and obs.ci_candidato == "rojo"
            print("CI", obs.ci_recibo, obs.ci_rojos, flush=True)
            return obs
        return replace(refrescar(estado, ahora), ci_candidato=lectura,
                       ci_rojos=("gate",) if lectura == "rojo" else ())

    if lectura:
        ctx.observador.refrescar = final
    with patch("preaterrizaje.invocar", side_effect=["seguir", "cancelado"]):
        ctx.tick(int(cuando), frontera=frontera)


class Barrera(unittest.TestCase):
    caso = fixtures.Apartados
    comando, commit, push, remoto = caso.comando, caso.commit, caso.push, caso.remoto
    ledger, estado, eventos = caso.ledger, caso.estado, caso.eventos
    preparar, agregar, certificar = caso.preparar, caso.agregar, caso.certificar

    def setUp(self):
        self.caso.setUp(self)
        self.comando(self.origen, "config", "core.logAllRefUpdates", "true")

    def reiniciar(self):
        self.ruta_contexto.write_text(json.dumps(self.ctx.config))
        self.ctx = ContextoR1(self.ruta_contexto)

    def cortar(self, cuando, punto="resultado-guardado", tipo="promover", lectura=""):
        self.ruta_contexto.write_text(json.dumps(self.ctx.config))
        hijo = activo.ActivoTests.hijo(self, "from test_barrera_ci import proceso; proceso(*sys.argv[3:])",
                                       str(cuando), punto, tipo, lectura)
        self.addCleanup(lambda: hijo.poll() is None and hijo.kill())
        salida, error = hijo.communicate(timeout=60)
        print(salida, end="")
        self.assertEqual(hijo.returncode, 77 if punto == "durante-promover" else 78, error)
        with self.ledger() as ledger:
            filas = ledger.outbox(REPO)
            print("corte", cuando, punto, [(f["estado"], f["clave"]) for f in filas])
        if punto != "durante-promover":
            self.assertEqual(self.remoto(), self.B)

    def comprobar_envios(self, cantidad):
        pushes = activo.ActivoTests.lineas(self, "pushes.log")
        self.assertEqual(sum(p.endswith(":refs/heads/main") for p in pushes), cantidad)
        reflog = self.comando(self.origen, "reflog", "show", "main")
        self.assertEqual(len(reflog.splitlines()), cantidad)

    def original(self, identificador):
        with self.ledger() as ledger:
            return next(t for t in ledger.estado(REPO, historia=True).trenes if t.id == identificador)

    def certificar_numerada(self):
        self.preparar()
        self.agregar(4)
        for t in (300, 420, 540, 660):
            self.ctx.tick(t)
        viejo = self.estado().trenes[-1]
        apto = self.raiz / "apto-4.json"
        copia = apto.rename(self.raiz / "retirado")
        self.ctx.tick(780)
        copia.rename(apto)
        for t in (900, 1020, 1140, 1260, 1380):
            self.ctx.tick(t)
        nuevo = self.estado().trenes[-1]
        self.assertNotEqual(nuevo.id, viejo.id)
        self.assertEqual(nuevo.fase.C, viejo.fase.candidato.C)
        return nuevo.fase

    def rojo(self, numerada=False, recuperar=False, retirar=False, corte=True):
        cert = self.certificar_numerada() if numerada else self.certificar()
        tren = self.estado().trenes[-1]
        ref = "tren/" + tren.id + ("-ci-1" if numerada else "")
        self.assertEqual(self.ctx.git.leer_ref("refs/heads/" + ref), cert.C)
        self.assertEqual(recibo_ci(tren), "github:" + cert.C + (":" + ref if numerada else ""))
        self.reiniciar()
        cuando = 2000 if numerada else 1000
        if recuperar:
            self.cortar(cuando - 120, "antes-ejecutar")
            self.reiniciar()

        def checks(*estados):
            doc = dict(head=cert.C, checks=[dict(check(x, 2, i), head_sha=cert.C)
                                            for i, x in enumerate(estados, 1)],
                       suites=[dict(id=2, head_sha=cert.C, head_branch=ref)])
            (self.raiz / "ci-r1.json").write_text(json.dumps(doc))

        checks("success")
        refrescar = self.ctx.observador.refrescar

        def final(*args):
            checks("success", "failure")
            obs = refrescar(*args)
            self.assertEqual((obs.ci_recibo, obs.ci_candidato), (recibo_ci(tren), "rojo"))
            return obs

        if corte:
            self.cortar(cuando, lectura="checks")
        else:
            with patch.object(self.ctx.observador, "refrescar", side_effect=final):
                self.ctx.tick(cuando)
        fallo = self.eventos("efecto-fallido")[-1]["resultado"]["observacion"]
        self.assertEqual(fallo["main"]["ci"]["estado"], "rojo")
        self.assertEqual((fallo["tren_id"], fallo["intento_promocion"]), (tren.id, 1))
        checks("success", "failure", "success")
        apto = self.raiz / "apto-9.json"
        if retirar:
            copia = apto.rename(self.raiz / "retirado")
        for t in (cuando + 120, cuando + 240):
            self.reiniciar()
            self.ctx.tick(t)
            if retirar and t == cuando + 120:
                copia.rename(apto)
            with self.subTest(instante=t):
                self.comprobar_envios(0)
                self.assertEqual(self.original(tren.id).fase, Terminal("REARMAR"))
                self.assertEqual(self.estado().entradas[-1].rearme_ci, tren.id)
                self.assertEqual(self.estado().trenes[0].fase.resultado, "APARTADO")
        self.assertEqual(self.remoto(), self.B)
        # El verde de la generación cerrada no habilita la siguiente.
        antes = (self.raiz / "trabajos.log").read_bytes()
        for t in range(cuando + 360, cuando + 960, 120):
            self.ctx.tick(t)
        nuevo = self.estado().trenes[-1]
        self.assertNotEqual(nuevo.id, tren.id)
        self.assertIsInstance(nuevo.fase, EsperandoCI)
        self.assertEqual(nuevo.fase.solicitud, 1)
        self.assertEqual((self.raiz / "trabajos.log").read_bytes(), antes)
        self.comprobar_envios(0)
        ref = "tren/" + nuevo.id + "-ci-1"
        checks("success")
        for t in range(cuando + 960, cuando + 1440, 120):
            self.ctx.tick(t)
        self.assertEqual(self.original(nuevo.id).fase, Terminal("ATERRIZADO"))
        self.assertEqual(self.remoto(), cert.C)
        self.assertEqual(len((self.raiz / "trabajos.log").read_bytes().splitlines()),
                         len(antes.splitlines()) + 1)
        self.comprobar_envios(1)

    def test_rojo(self):
        self.rojo()

    def test_rojo_recuperacion(self):
        self.rojo(recuperar=True, retirar=True)

    def test_rojo_numerada(self):
        self.rojo(numerada=True)

    def test_rojo_numerada_sin_corte(self):
        self.rojo(numerada=True, corte=False)

    def reloj(self, inicio, ilegible=False, corte=True):
        self.certificar()
        self.ctx.config["pre_aterrizaje"] = {"comando": [sys.executable], "plazo_s": 10}
        self.reiniciar()
        if not ilegible:
            with patch("preaterrizaje.invocar", side_effect=["seguir", "cancelado"]) as gancho, \
                    patch.object(self.ctx.observador, "refrescar", side_effect=LimiteGitHub("core", inicio)):
                with self.assertRaises(LimiteGitHub):
                    self.ctx.tick(inicio - 120)
                self.assertEqual([c.args[-1] for c in gancho.call_args_list], ["verificar", "cancelar"])
        instante = inicio + 100 if ilegible else inicio
        limite = 9300 if ilegible else inicio + 3600
        for t in (([inicio] if ilegible else []) +
                  [instante, 5800 if ilegible else inicio + 120, limite - 1, limite]):
            self.reiniciar()
            refrescar = self.ctx.observador.refrescar
            lectura = "ilegible" if ilegible and t == instante else "pendiente"

            def final(*args):
                return replace(refrescar(*args), ci_candidato=lectura)

            with patch("preaterrizaje.invocar", side_effect=["seguir", "cancelado"]), \
                    patch.object(self.ctx.observador, "refrescar", side_effect=final):
                if t == instante and corte:
                    self.cortar(t, lectura=lectura)
                elif inicio == 1000 and t > inicio:
                    (self.raiz / "ci-pendiente").touch()
                    self.ctx.tick(t)
                else:
                    self.ctx.tick(t)
            with self.ledger() as ledger:
                self.assertFalse(ledger.db.execute("SELECT 1 FROM pre_aterrizajes WHERE pendiente").fetchone())
            self.comprobar_envios(0)
            if t == instante:
                self.assertEqual(self.eventos("efecto-fallido")[-1]["resultado"]
                                 ["observacion"]["main"]["ci"]["estado"], lectura)
            if t > instante:
                estado = self.estado()
                cert = estado.trenes[-1].fase.certificado
                print("reloj", t, cert.ci_pendiente_desde, cert.ci_ilegible_desde, estado.pausa)
                with self.subTest(t=t):
                    self.assertEqual(estado.pausa and estado.pausa.detalle,
                                     "pre-aterrizaje:ci-sin-resultado" if t == limite else None)
                    self.assertEqual((cert.ci_pendiente_desde, cert.ci_ilegible_desde),
                                     (limite - 3600, None))

    def test_pendiente_persistente(self):
        self.reloj(1000)

    def test_pendiente_cuota(self):
        self.reloj(2000)

    def test_ilegible(self):
        self.reloj(2000, ilegible=True)

    def test_pendiente_cuota_sin_corte(self):
        self.reloj(2000, corte=False)

    def test_ilegible_sin_corte(self):
        self.reloj(2000, ilegible=True, corte=False)

    def destino(self, rama, custodia=True):
        import panel
        from test_panel import contrato
        if custodia:
            self.preparar()
            self.ctx.tick(300)
        else:
            for pr, _ in self.miembros:
                (self.raiz / f"apto-{pr}.json").rename(self.raiz / f"sin-{pr}")
        head = self.agregar(4)
        self.push(self.B, "refs/heads/" + rama)
        for t in (420, 540, 660):
            self.ctx.tick(t)
        entrada = self.estado().entradas[-1]
        tren = self.original(entrada.tren)
        self.assertIsInstance(tren.fase, EsperandoCI)
        api = self.ctx.observador.api

        def cambiar(endpoint, *args, **kwargs):
            doc = api(endpoint, *args, **kwargs)
            if endpoint.endswith("/pulls/4"):
                doc["base"]["ref"] = rama
            return doc

        with patch.object(self.ctx.observador, "api", side_effect=cambiar):
            obs = self.ctx.observador.observar(self.estado(), 780)
            vista = next(v for v in obs.prs if v.pr == 4)
            self.assertEqual((vista.head, vista.abierto, vista.base), (head, True, rama))
            self.ctx.tick(780)
        motivo = Rechazado(Motivo.BASE)
        with self.subTest(entrada="vista"):
            self.assertEqual(admision_entrada(entrada, {vista.recibo: vista}, obs), motivo)
        if custodia:
            self.assertEqual(self.original(tren.id).fase, Terminal("REARMAR"))
            doc = panel.publicar(REPO, 780)
            contrato.valid_tren(doc, (REPO,), 780)
            with self.subTest(entrada="panel"):
                self.assertIn(("caducado", "base-no-main"), [(r["etapa"], r["motivo"])
                              for r in doc["repos"][0]["espera"] if r["pr"] == 4])
        else:
            self.assertEqual(self.estado().pausa.motivo, "head-cambiado-en-tren")
        for t in range(900, 2100, 120):
            self.reiniciar()
            self.ctx.tick(t)
        self.comprobar_envios(0)
        self.assertEqual(self.estado().entradas[-1].admision, motivo)
        avisos = [e["clave"] for p in self.eventos("operativo") for e in p["efectos"]
                  if e["tipo"] == "avisar-caducidad"]
        self.assertEqual(avisos, [clave("caduca", entrada.entrega.recibo)])
        if custodia:
            self.agregar(4, archivo="otra-entrega", padre=head)
            for t in range(2100, 2940, 120):
                self.ctx.tick(t)
            nuevo = self.estado().trenes[-1]
            self.assertEqual(nuevo.fase, Terminal("ATERRIZADO"))
            self.assertNotIn(entrada.entrega.recibo, nuevo.recibos)
            self.comprobar_envios(1)

    def test_destino_develop(self):
        self.destino("develop")

    def test_destino_release(self):
        self.destino("release")

    def test_destino_sin_custodia(self):
        self.destino("release", custodia=False)

    def ocupada(self, avance, corte):
        self.ctx.config.pop("apartar_diagnosticos")
        for t in (100, 110):
            self.ctx.tick(t)
        tren = self.estado().trenes[0]
        ref = "refs/heads/tren/" + tren.id
        self.push(self.B, ref)
        if corte:
            self.cortar(120, "efecto-ejecutado", "solicitar-ci")
        else:
            self.ctx.tick(120)
        if avance:
            base = self.commit({"comun": "base\n", "avance": "nuevo\n"}, (self.B,))
            self.push(base, "refs/heads/main")
            self.ctx.config["base"] = base
        self.reiniciar()
        with patch.object(self.ctx.git, "publicar", wraps=self.ctx.git.publicar) as publicar:
            self.ctx.tick(130)
            if avance:
                publicar.assert_not_called()
        self.assertEqual(self.ctx.git.leer_ref(ref), self.B)
        if not avance:
            self.assertEqual(self.estado().pausa.motivo, "rama-tren-ocupada")
            return
        self.assertIsNone(self.estado().pausa)
        self.assertEqual(self.original(tren.id).fase, Terminal("REARMAR"))
        self.assertEqual([e.admitida for e in self.estado().entradas], [100] * 3)
        self.ctx.tick(250)
        nuevo = self.estado().trenes[-1]
        self.assertEqual((nuevo.recibos, nuevo.fase.B), (tren.recibos, base))
        self.assertEqual(self.ctx.git.leer_ref(ref), self.B)

    def test_ocupada_obsoleta(self):
        self.ocupada(True, False)

    def test_ocupada_obsoleta_sin_ack(self):
        self.ocupada(True, True)

    def test_ocupada_vigente(self):
        self.ocupada(False, False)

    def test_ocupada_vigente_sin_ack(self):
        self.ocupada(False, True)

    def segundo_rojo(self, lote):
        self.preparar()
        self.agregar(4)
        if lote:
            self.agregar(5)
        for t in (300, 420, 540, 660, 780, 900):
            self.ctx.tick(t)
        primero = self.estado().trenes[-1]
        self.assertIsInstance(primero.fase, Certificado)

        def rojo(*args):
            return replace(refrescar(*args), ci_candidato="rojo", ci_rojos=("gate",))

        refrescar = self.ctx.observador.refrescar
        with patch.object(self.ctx.observador, "refrescar", side_effect=rojo):
            self.ctx.tick(1000)
        self.assertEqual(self.original(primero.id).fase, Terminal("REARMAR"))
        for t in (1120, 1240, 1360, 1480, 1600):
            self.ctx.tick(t)
        tren = self.estado().trenes[-1]
        self.assertEqual(tren.recibos, primero.recibos)
        self.assertEqual(recibo_ci(tren), "github:" + tren.fase.C + ":tren/" + tren.id + "-ci-1")
        self.cortar(1720, lectura="rojo")
        for t in (1840, 1960):
            self.reiniciar()
            self.ctx.tick(t)
            self.comprobar_envios(0)
            self.assertEqual(self.original(tren.id).fase, Terminal("PARTIDO" if lote else "DEVUELTO"))
        avisos = [e["clave"] for p in self.eventos("operativo") for e in p["efectos"]
                  if e["tipo"] == "devolver"]
        self.assertEqual(avisos, [] if lote else [clave("devolver", tren.id, tren.recibos[0])])

    def test_segundo_rojo_individual(self):
        self.segundo_rojo(False)

    def test_segundo_rojo_lote(self):
        self.segundo_rojo(True)

    def test_vista_incompleta_y_causas_definitivas(self):
        self.certificar()
        entrada = self.estado().entradas[-1]
        obs = self.ctx.observador.observar(self.estado(), 400)
        vista = next(v for v in obs.prs if v.pr == 9)
        obs = replace(obs, independencia=())
        for cambios, motivo in (({}, Retenido(Motivo.INCIERTO)),
                                (dict(completa=False), Retenido(Motivo.INCIERTO)),
                                (dict(base="", completa=False), Retenido(Motivo.INCIERTO)),
                                (dict(apto=False), Retenido(Motivo.INCIERTO)),
                                (dict(head="f" * 40), Rechazado(Motivo.HEAD)),
                                (dict(abierto=False), Rechazado(Motivo.CERRADO)),
                                (dict(base="release"), Rechazado(Motivo.BASE))):
            self.assertEqual(admision_entrada(entrada, {vista.recibo: replace(vista, **cambios)}, obs),
                             motivo)

    def test_push_posible_prevalece_sobre_caducidad(self):
        cert = self.certificar()
        self.reiniciar()
        self.cortar(400, "durante-promover")
        self.reiniciar()
        self.assertEqual(self.remoto(), cert.C)
        api = self.ctx.observador.api

        def destino(endpoint, *args, **kwargs):
            doc = api(endpoint, *args, **kwargs)
            if endpoint.endswith("/pulls/9"):
                doc["base"]["ref"] = "release"
                doc["state"] = "open"
            return doc

        with patch.object(self.ctx.observador, "api", side_effect=destino), \
                patch.object(self.ctx.git, "promover", side_effect=AssertionError):
            with patch.object(self.ctx.git, "reconciliar", return_value=Incierto(cert.B, cert.C, "lectura")):
                self.ctx.tick(520)
            self.assertIsInstance(self.estado().trenes[-1].fase, Promoviendo)
            self.ctx.tick(640)
            self.ctx.tick(760)
        self.assertEqual(self.estado().trenes[-1].fase, Terminal("ATERRIZADO"))
        self.assertFalse(any(e["tipo"] == "avisar-caducidad"
                             for p in self.eventos("operativo") for e in p["efectos"]))
        self.assertEqual(self.comando(self.origen, "reflog", "show", "main").count("push"), 1)

    def test_recuperacion_del_rojo_cortada_a_ambos_lados_del_commit(self):
        cert = self.certificar()
        tren = self.estado().trenes[-1]
        self.cortar(400, lectura="rojo")
        self.reiniciar()
        with patch.object(self.ctx.git, "reconciliar", return_value=Incierto(cert.B, cert.C, "lectura")), \
                patch.object(self.ctx.git, "promover", side_effect=AssertionError):
            self.ctx.tick(520)
        self.assertIsInstance(self.original(tren.id).fase, Promoviendo)

        for t, nombre in ((640, "guardar_foto"), (760, "guardar_paso")):
            self.reiniciar()
            self.cortar(t, nombre)
            fase = self.original(tren.id).fase
            if nombre == "guardar_foto":
                self.assertIsInstance(fase, Promoviendo)
                with self.ledger() as diario:
                    fila, = diario.outbox(REPO)
                    lectura = json.loads(fila["resultado"])["observacion"]["main"]
                    self.assertEqual(lectura["_tipo"], "EsperaPrevia")
                    self.assertEqual(lectura["ci"]["estado"], "rojo")
            else:
                self.assertEqual(fase, Terminal("REARMAR"))
        self.reiniciar()
        self.ctx.tick(880)
        self.assertEqual(self.estado().entradas[-1].rearme_ci, tren.id)
        self.assertEqual(len(self.eventos("efectos-cancelados")), 1)
        self.comprobar_envios(0)

    def orden(self, t, *args, codigo=0):
        orden = activo.cli.parser().parse_args([*args, "--repo", REPO, "--motivo", "prueba"])
        rc, resultado = activo.cli.ejecutar(orden, ahora=t)
        self.assertEqual(rc, codigo, resultado)

    def avisos(self, tipo):
        return [e["clave"] for p in self.eventos("operativo") for e in p["efectos"]
                if e["tipo"] == tipo]

    def avanzar_main(self, tren):
        base = self.commit({"comun": "base\n", "avance": "externo\n"}, (self.B,))
        self.push(base, "refs/heads/main")
        self.ctx.config["base"] = base
        for entrada in self.estado().entradas:
            if entrada.entrega.recibo in tren.recibos:
                ruta = self.raiz / f"apto-{entrada.entrega.pr}.json"
                doc = json.loads(ruta.read_text())
                doc["dependencias"]["base"] = base
                ruta.write_text(json.dumps(doc))
        self.reiniciar()
        return base

    def sin_envio(self, base):
        self.assertEqual(self.remoto(), base)
        envios = activo.ActivoTests.lineas(self, "pushes.log")
        self.assertFalse([p for p in envios if p.endswith(":refs/heads/main")])
        log = self.comando(self.origen, "reflog", "show", "--format=%H", "main")
        self.assertEqual(log.splitlines(), [] if base == self.B else [base])

    def ultimo_rojo(self, t, cortar=True):
        tren = self.estado().trenes[-1]
        self.assertIsInstance(tren.fase, Certificado)
        ref = "tren/" + tren.id + ("-ci-1" if self.estado().entradas[-1].rearme_ci else "")
        self.assertEqual(self.ctx.git.leer_ref("refs/heads/" + ref), tren.fase.C)
        ruta = self.raiz / "ci-r1.json"

        def checks(*estados):
            head = tren.fase.C
            ruta.write_text(json.dumps(dict(head=head, checks=[
                dict(check(x, 2, i), head_sha=head) for i, x in enumerate(estados, 1)],
                suites=[dict(id=2, head_sha=head, head_branch=ref)])))

        checks("success")
        if cortar:
            self.cortar(t, lectura="checks")
        else:
            refrescar = self.ctx.observador.refrescar

            def final(*args):
                checks("success", "failure")
                return refrescar(*args)

            with patch.object(self.ctx.observador, "refrescar", side_effect=final):
                self.ctx.tick(t)
        obs = self.eventos("efecto-fallido")[-1]["resultado"]["observacion"]
        self.assertEqual((obs["tren_id"], obs["ci_recibo"], obs["main"]["ci"]["estado"]),
                         (tren.id, recibo_ci(tren), "rojo"))
        print("rojo", t, obs["ci_recibo"], tren.id)
        checks("success", "failure", "success")
        self.reiniciar()
        return tren

    def externo(self, lote=False, segundo=True, corte=True):
        from juicios import tren_pausado
        if lote:
            self.preparar()
            self.agregar(8)
            self.agregar(9)
            for t in range(180, 300, 10):
                self.ctx.tick(t)
                if isinstance(self.estado().trenes[-1].fase, Certificado):
                    break
        else:
            self.certificar()
        self.reiniciar()
        if segundo:
            primero = self.ultimo_rojo(400, False)
            self.assertEqual(self.original(primero.id).fase, Terminal("REARMAR"))
            (self.raiz / "ci-r1.json").rename(self.raiz / "anterior")
            for t in range(520, 1120, 120):
                self.ctx.tick(t)
            self.assertEqual(self.estado().entradas[-1].rearme_ci, primero.id)
        tren = self.ultimo_rojo(1240, corte)
        base = self.avanzar_main(tren)
        if corte:
            with patch.object(self.ctx.git, "reconciliar",
                              return_value=Incierto(self.B, tren.fase.C, "lectura")), \
                    patch.object(self.ctx.git, "promover", side_effect=AssertionError):
                self.ctx.tick(1280)
            self.assertIsInstance(self.original(tren.id).fase, Promoviendo)
            for t, punto in ((1320, "guardar_foto"), (1360, "guardar_paso")):
                self.corte_paso(t, punto)
                if punto == "guardar_foto":
                    self.assertIsInstance(self.original(tren.id).fase, Promoviendo)
            self.assertEqual(self.estado().pausa.main, base)
            self.assertEqual(tren_pausado(self.estado()).id, tren.id)
        else:
            self.ctx.tick(1360)
        resultado = ("PARTIDO" if lote else "DEVUELTO") if segundo else "REARMAR"
        self.assertEqual(self.original(tren.id).fase, Terminal(resultado))
        if corte:
            self.orden(1400, "juicio", "--decision", "reanudar", "--tren", tren.id)
            self.ctx.tick(1420)
            self.assertIsNone(self.estado().pausa)
        if not segundo:
            self.assertEqual(self.estado().entradas[-1].rearme_ci, tren.id)
            for t in (1480, 1600, 1720):
                self.ctx.tick(t)
            nuevo = self.estado().trenes[-1]
            self.assertNotEqual(nuevo.id, tren.id)
            self.assertEqual(nuevo.fase.solicitud, 1)
            self.assertEqual(nuevo.fase.candidato.B, base)
        elif lote:
            self.assertEqual(len(tren.recibos), 2)
            self.assertTrue(all(e.particion == tren.id for e in self.estado().entradas[-2:]))
        else:
            for t in range(1480, 2600, 120):
                self.reiniciar()
                self.ctx.tick(t)
            self.assertEqual(self.estado().entradas[-1].terminal, Terminal("DEVUELTO"))
            self.assertEqual(self.avisos("devolver"), [clave("devolver", tren.id, tren.recibos[0])])
        self.sin_envio(base)

    def corte_paso(self, t, punto, destino=""):
        self.ruta_contexto.write_text(json.dumps(self.ctx.config))
        hijo = activo.ActivoTests.hijo(self, """
from test_barrera_ci import proceso, cambiar_destino, ContextoR1
from unittest.mock import patch
original = ContextoR1.__init__
def iniciar(ctx, ruta):
    original(ctx, ruta)
    if sys.argv[6]:
        cambiar_destino(ctx, sys.argv[6], 2)
with patch.object(ContextoR1, "__init__", iniciar):
    proceso(sys.argv[3], sys.argv[4], sys.argv[5], "promover", "")
""", str(t), punto, destino)
        self.addCleanup(lambda: hijo.poll() is None and hijo.kill())
        salida, error = hijo.communicate(timeout=60)
        self.assertEqual(hijo.returncode, 78, salida + error)
        print("muerte", t, punto, hijo.returncode)
        self.reiniciar()

    def test_r3_externo_reincidencia(self):
        self.externo()

    def test_r3_externo_sin_corte(self):
        self.externo(corte=False)

    def test_r3_externo_primer_rojo(self):
        self.externo(segundo=False)

    def test_r3_externo_lote(self):
        self.externo(lote=True)

    def caduca(self, caso, destino="release", motivo=Motivo.BASE):
        cert = self.certificar()
        tren = self.estado().trenes[-1]
        self.reiniciar()
        if caso in ("pendiente", "rojo", "incierto"):
            self.cortar(400, lectura="pendiente" if caso == "pendiente" else "rojo")
        if caso == "muerte":
            self.ctx.config["pre_aterrizaje"] = {"comando": [sys.executable], "plazo_s": 10}
            self.corte_paso(520, "resultado-guardado", destino)
            with self.ledger() as diario:
                self.assertFalse(diario.db.execute("SELECT 1 FROM pre_aterrizajes WHERE pendiente").fetchone())
            self.ctx.config.pop("pre_aterrizaje")
        else:
            cambiar_destino(self.ctx, destino, 2 if caso == "final" else 0)
            if caso == "incierto":
                with patch.object(self.ctx.git, "reconciliar",
                                  return_value=Incierto(cert.B, cert.C, "lectura")):
                    self.ctx.tick(520)
                self.assertFalse(self.avisos("avisar-caducidad"))
            else:
                self.ctx.tick(520)
                self.assertEqual(self.estado().entradas[-1].admision, Rechazado(motivo))
        self.reiniciar()
        for t in range(640, 2100, 120):
            self.ctx.tick(t)
        self.sin_envio(cert.B)
        self.assertEqual(self.original(tren.id).fase, Terminal("REARMAR"))
        self.assertEqual(self.estado().entradas[-1].admision, Rechazado(motivo))
        self.assertEqual(self.avisos("avisar-caducidad"), [clave("caduca", tren.recibos[0])])
        if caso == "muerte":
            import panel
            from test_panel import contrato
            doc = panel.publicar(REPO, 2100)
            contrato.valid_tren(doc, (REPO,), 2100)
            self.assertIn(("caducado", "base-no-main"), [(e["etapa"], e["motivo"])
                          for e in doc["repos"][0]["espera"] if e["pr"] == 9])
            self.agregar(9, archivo="nuevo", padre=self.estado().entradas[-1].entrega.head)
            for t in range(2200, 3160, 120):
                self.ctx.tick(t)
            self.assertEqual(self.estado().trenes[-1].fase, Terminal("ATERRIZADO"))
            self.assertNotIn(tren.recibos[0], self.estado().trenes[-1].recibos)
            self.comprobar_envios(1)

    def test_r3_destino_final(self):
        self.caduca("final")

    def test_r3_destino_muerte(self):
        self.caduca("muerte")

    def test_r3_destino_rojo(self):
        self.caduca("rojo")

    def test_r3_destino_incierto(self):
        self.caduca("incierto")

    def test_r3_destino_pendiente(self):
        self.caduca("pendiente")

    def test_r3_cierre_final(self):
        self.caduca("final", "cerrado", Motivo.CERRADO)

    def test_r3_head_final(self):
        self.caduca("final", "head", Motivo.HEAD)

    def test_r3_incompleta(self):
        cert = self.certificar()
        tren = self.estado().trenes[-1]
        cambiar_destino(self.ctx, "", 1)
        self.ctx.tick(520)
        self.assertEqual(self.estado().entradas[-1].admision, Retenido(Motivo.INCIERTO))
        self.assertFalse(self.avisos("avisar-caducidad"))
        self.assertEqual(self.original(tren.id).fase, Terminal("REARMAR"))
        self.sin_envio(cert.B)
        self.reiniciar()
        for t in range(640, 2100, 120):
            self.ctx.tick(t)
        nuevo = self.estado().trenes[-1]
        self.assertEqual(nuevo.recibos, tren.recibos)
        self.assertEqual(nuevo.fase, Terminal("ATERRIZADO"))
        self.assertFalse(self.avisos("avisar-caducidad"))
        self.comprobar_envios(1)

    def relectura(self, caso, motivo=Motivo.BASE, paralelas=1):
        cert = self.certificar()
        tren = self.estado().trenes[-1]
        entrada = self.estado().entradas[-1]
        recibo, = tren.recibos
        punta = cert.B
        if paralelas == 8:
            punta = self.commit({"otra": "rama\n"}, (cert.B,))
        self.push(punta, "refs/heads/release")
        if caso == "rojo":
            self.ultimo_rojo(400)
        elif caso == "llegada":
            self.cortar(400, "durante-promover")
            self.reiniciar()
            self.assertEqual(self.remoto(), cert.C)
        self.ctx.observador.paralelas = paralelas
        api = self.ctx.observador.api
        lecturas = []
        ultima = 4 if caso == "final" else 2

        def cambiar(endpoint, *args, **kwargs):
            doc = api(endpoint, *args, **kwargs)
            if endpoint.endswith("/pulls/9"):
                doc["number"] = 9
                if caso == "llegada" and not lecturas:
                    # Git recibió C pero la API aún muestra abierto el PR.
                    doc.update(state="open", merged=False)
                if len(lecturas) + 1 == ultima:
                    if motivo == Motivo.BASE:
                        doc["base"].update(ref="release", sha=punta)
                    elif motivo == Motivo.HEAD:
                        doc["head"]["sha"] = "f" * 40
                    else:
                        doc["state"] = "closed"
                lecturas.append(doc)
            return doc

        with patch.object(self.ctx.observador, "api", side_effect=cambiar):
            if caso == "llegada":
                with patch.object(self.ctx.git, "reconciliar",
                                  return_value=Incierto(cert.B, cert.C, "lectura")):
                    self.ctx.tick(520)
                self.assertFalse(self.avisos("avisar-caducidad"))
                fase = self.original(tren.id).fase
                self.assertIsInstance(fase, Promoviendo)
                self.assertEqual(fase.caducidades, ((recibo, Rechazado(motivo)),))
            else:
                self.ctx.tick(520)
        self.assertEqual(len(lecturas), ultima)
        self.assertEqual(lecturas[-2]["base"]["ref"], "main")
        self.assertEqual(lecturas[-2]["state"], "open")
        self.assertEqual(lecturas[-2]["head"]["sha"], entrada.entrega.head)
        print(caso, paralelas, tren.id, recibo, lecturas[-2:])
        self.reiniciar()
        if caso == "llegada":
            self.ctx.tick(640)
            self.assertEqual(self.original(tren.id).fase, Terminal("ATERRIZADO"))
            self.assertFalse(self.avisos("avisar-caducidad"))
            self.comprobar_envios(1)
            return
        self.sin_envio(cert.B)
        self.assertEqual(self.estado().entradas[-1].admision, Rechazado(motivo))
        if caso == "rojo":
            self.assertEqual(self.estado().entradas[-1].rearme_ci, tren.id)
        apto = self.raiz / "apto-9.json"
        anterior = apto.rename(self.raiz / "anterior-9")
        self.ctx.tick(640)
        apto.write_text(anterior.read_text())
        self.reiniciar()
        for t in range(760, 2100, 120):
            self.ctx.tick(t)
        self.sin_envio(cert.B)
        self.assertEqual(self.original(tren.id).fase, Terminal("REARMAR"))
        self.assertEqual(self.estado().entradas[-1].admision, Rechazado(motivo))
        self.assertEqual(self.avisos("avisar-caducidad"), [clave("caduca", recibo)])
        if caso == "certificado":
            head = self.agregar(9, archivo="nuevo", padre=entrada.entrega.head)
            for t in range(2200, 3400, 120):
                self.ctx.tick(t)
            nuevo = self.estado().trenes[-1]
            self.assertEqual(nuevo.fase, Terminal("ATERRIZADO"))
            self.assertNotIn(recibo, nuevo.recibos)
            self.assertEqual(self.comando(self.origen, "merge-base", head, self.remoto()), head)
            self.comprobar_envios(1)

    def test_relectura_certificado(self):
        self.relectura("certificado")

    def test_relectura_final(self):
        self.relectura("final", paralelas=8)

    def test_relectura_final_head(self):
        self.relectura("final", Motivo.HEAD)

    def test_relectura_final_cierre(self):
        self.relectura("final", Motivo.CERRADO)

    def test_relectura_rojo(self):
        self.relectura("rojo", paralelas=8)

    def test_relectura_llegada(self):
        self.relectura("llegada", Motivo.CERRADO, paralelas=8)

    def test_relectura_sin_custodia(self):
        self.ctx.config.pop("apartar_diagnosticos")
        self.ctx.observador.paralelas = 8
        self.push(self.B, "refs/heads/release")
        for pr, _ in self.miembros:
            (self.raiz / f"apto-{pr}.json").rename(self.raiz / f"sin-{pr}")
        self.agregar(9)
        for t in (100, 110, 120):
            self.ctx.tick(t)
        entrada = self.estado().entradas[-1]
        self.assertIsInstance(self.original(entrada.tren).fase, EsperandoCI)
        cambiar_destino(self.ctx, "release", 1)
        self.ctx.tick(130)
        self.reiniciar()
        self.ctx.tick(220)
        self.assertEqual(self.estado().entradas[-1].admision, Rechazado(Motivo.BASE))
        self.assertEqual(self.avisos("avisar-caducidad"), [clave("caduca", entrada.entrega.recibo)])
        self.sin_envio(self.B)

    def test_relectura_incierta(self):
        self.certificar()
        estado = self.estado()
        entrada = estado.entradas[-1]
        observador = self.ctx.observador
        api = observador.api

        def cambiar(endpoint, *args, **kwargs):
            doc = api(endpoint, *args, **kwargs)
            if endpoint.endswith("/pulls/9"):
                lecturas.append(doc)
                if len(lecturas) == 2:
                    if caso == "timeout":
                        raise TimeoutError()
                    doc.update(cambio)
            return doc

        release = dict(ref="release", sha=self.B)
        for caso, cambio in (
                ("timeout", {}), ("head", dict(head={"sha": None})),
                ("base", dict(base=dict(release, sha="mal"))),
                ("estado", dict(base=release, state="unknown")),
                ("pr", dict(base=release, number=8)),
                ("id", dict(base=release, id=123)),
                ("repo", dict(base=dict(release, repo={"full_name": "otro/proyecto"}))),
                ("vacio", dict(base=dict(release, ref=""))),
                ("rama", dict(base=dict(release, ref="rele..ase"))),
                ("punta", dict(base=dict(ref="main", sha="f" * 40)))):
            with self.subTest(caso=caso), patch.object(observador, "api", side_effect=cambiar):
                lecturas = []
                obs = observador.observar(estado, 520)
                self.assertEqual(len(lecturas), 2)
                vista, = [v for v in obs.prs if v.pr == 9]
                self.assertFalse(vista.completa)
                self.assertEqual(admision_entrada(entrada, {vista.recibo: vista}, obs),
                                 Retenido(Motivo.INCIERTO))

    def test_r3_vacia(self):
        self.certificar()
        cambiar_destino(self.ctx, "", 2)
        self.ctx.tick(520)
        self.assertFalse(self.avisos("avisar-caducidad"))
        self.assertNotIsInstance(self.estado().entradas[-1].admision, Rechazado)
        self.comprobar_envios(0)

    def pausa_rojo(self, levantar, combinar=False):
        self.certificar()
        tren = self.estado().trenes[-1]
        self.cortar(1300, lectura="rojo")
        self.reiniciar()
        args = () if levantar else ("--minutos", "1")
        self.orden(1370, "pausa", *args)
        if combinar:
            self.avanzar_main(tren)
            cambiar_destino(self.ctx, "release", 0)
        with patch.object(self.ctx.git, "reconciliar", side_effect=AssertionError), \
                patch.object(self.ctx.git, "promover", side_effect=AssertionError):
            self.ctx.tick(1420)
            self.reiniciar()
        with self.ledger() as diario:
            self.assertIsNone(diario.siguiente_decision(REPO))
            self.assertEqual([f["estado"] for f in diario.outbox(REPO)], ["fallido"])
        self.assertEqual(self.estado().pausa.hasta, 8620 if levantar else 1480)
        self.assertEqual(self.estado().pausa.motivo, "manual")
        self.assertIsInstance(self.original(tren.id).fase, Promoviendo)
        if levantar:
            self.orden(1440, "pausa", "--levantar")
            self.corte_paso(1460, "guardar_paso")
            self.assertIsNone(self.estado().pausa)
        else:
            self.ctx.tick(1479)
            self.assertEqual(self.estado().pausa.hasta, 1480)
        with patch.object(self.ctx.git, "promover", side_effect=AssertionError):
            self.ctx.tick(1480)
        self.assertEqual(self.original(tren.id).fase, Terminal("REARMAR"))
        self.assertEqual(self.estado().entradas[-1].rearme_ci, tren.id)
        if combinar:
            self.assertEqual(self.estado().pausa.motivo, "escritor-externo")
            self.assertEqual(self.estado().entradas[-1].admision, Rechazado(Motivo.BASE))
            self.assertEqual(self.avisos("avisar-caducidad"), [clave("caduca", tren.recibos[0])])
        else:
            self.assertIsNone(self.estado().pausa)
            self.comprobar_envios(0)

    def test_r3_pausa(self):
        self.pausa_rojo(False)

    def test_r3_levantar(self):
        self.pausa_rojo(True)

    def test_r3_pausa_externo_y_caducidad(self):
        self.pausa_rojo(False, combinar=True)

    def test_r3_juicio_ajeno(self):
        from dominio import Decision
        self.certificar()
        tren = self.estado().trenes[-1]
        self.cortar(1300, lectura="rojo")
        with self.ledger() as diario:
            diario.registrar_decision(Decision("ajena", REPO, "otro", "reanudar",
                                                None, "prueba", 1370, "", None))
        self.reiniciar()
        with patch.object(self.ctx.git, "promover", side_effect=AssertionError):
            self.ctx.tick(1420)
            with self.ledger() as diario:
                self.assertEqual(diario.decisiones(REPO)[-1]["estado"], "rechazada")
            self.assertIsInstance(self.original(tren.id).fase, Promoviendo)
            self.ctx.tick(1540)
        self.assertEqual(self.original(tren.id).fase, Terminal("REARMAR"))
        self.comprobar_envios(0)

    def test_r3_llegada_con_ack(self):
        from dominio import efecto_promover
        cert = self.certificar()
        tren = self.estado().trenes[-1]
        self.ctx.tick(520)
        self.assertEqual(self.remoto(), cert.C)
        self.reiniciar()
        self.ctx.tick(640)
        self.assertEqual(self.original(tren.id).fase, Terminal("ATERRIZADO"))
        self.assertEqual(self.eventos("operativo")[-1]["consumido"], efecto_promover(tren.id, 1).clave)
        self.assertFalse(self.avisos("avisar-caducidad"))
        self.comprobar_envios(1)

    def test_r3_llegada_con_rojo_y_cierre(self):
        cert = self.certificar()
        tren = self.estado().trenes[-1]
        self.cortar(400, lectura="rojo")
        self.comando(self.origen, "update-ref", "refs/heads/main", cert.C, cert.B)
        self.reiniciar()
        with patch.object(self.ctx.git, "promover", side_effect=AssertionError):
            self.ctx.tick(520)
        self.assertEqual(self.original(tren.id).fase, Terminal("ATERRIZADO"))
        self.assertFalse(self.avisos("avisar-caducidad"))
        self.assertFalse(self.avisos("devolver"))
        self.sin_envio(cert.C)

    def test_r3_lote_destino_y_rojo(self):
        self.preparar()
        self.agregar(8)
        self.agregar(9)
        for t in (300, 420, 540, 660, 780, 900):
            self.ctx.tick(t)
        tren = self.estado().trenes[-1]
        self.assertEqual(len(tren.recibos), 2)
        self.cortar(1000, lectura="rojo")
        self.reiniciar()
        cambiar_destino(self.ctx, "release", 0)
        self.ctx.tick(1120)
        self.assertEqual(self.original(tren.id).fase, Terminal("REARMAR"))
        self.assertEqual(self.estado().entradas[-1].admision, Rechazado(Motivo.BASE))
        self.assertEqual(self.estado().entradas[-2].rearme_ci, tren.id)
        self.assertEqual(self.avisos("avisar-caducidad"), [clave("caduca", tren.recibos[-1])])
        self.comprobar_envios(0)

    def test_r3_corte_previo_al_guardado(self):
        self.certificar()
        tren = self.estado().trenes[-1]
        self.corte_paso(520, "antes-registrar", "release")
        self.assertFalse(self.eventos("efecto-fallido"))
        self.comprobar_envios(0)
        self.ctx.tick(640)
        self.assertEqual(self.original(tren.id).fase, Terminal("ATERRIZADO"))
        self.assertFalse(self.avisos("avisar-caducidad"))
        self.comprobar_envios(1)

    def test_r3_cancelacion_y_pausa(self):
        self.certificar()
        tren = self.estado().trenes[-1]
        self.ctx.config["pre_aterrizaje"] = {"comando": [sys.executable], "plazo_s": 10}
        refrescar = self.ctx.observador.refrescar

        def rojo(*args):
            return replace(refrescar(*args), ci_candidato="rojo", ci_rojos=("gate",))

        def morir(nombre, efecto):
            if nombre == "resultado-guardado" and efecto.tipo == "promover":
                raise InterruptedError()

        with patch("preaterrizaje.invocar", side_effect=["seguir", "fallo"]), \
                patch.object(self.ctx.observador, "refrescar", side_effect=rojo), \
                self.assertRaises(InterruptedError):
            self.ctx.tick(1300, frontera=morir)
        self.orden(1370, "pausa", "--minutos", "1")
        self.reiniciar()

        def incierto(*args):
            with self.ledger() as diario:
                self.assertIsNone(diario.siguiente_decision(REPO))
            return Incierto(self.B, tren.fase.C, "ref")

        with patch.object(self.ctx.git, "reconciliar", side_effect=incierto):
            self.ctx.tick(1420)
        self.assertIsNotNone(self.estado().pausa)
        self.assertEqual(self.estado().pausa.hasta, 1480)
        with self.ledger() as diario:
            self.assertTrue(diario.db.execute("SELECT 1 FROM pre_aterrizajes WHERE pendiente").fetchone())
        self.reiniciar()
        with patch("preaterrizaje.invocar", return_value="cancelado") as gancho:
            self.ctx.tick(1480)
        self.assertEqual([c.args[-1] for c in gancho.call_args_list], ["cancelar"])
        self.assertEqual(self.original(tren.id).fase, Terminal("REARMAR"))
        self.comprobar_envios(0)


def cambiar_destino(ctx, destino, despues):
    api = ctx.observador.api
    lecturas = []

    def cambiar(endpoint, *args, **kwargs):
        doc = api(endpoint, *args, **kwargs)
        if endpoint.endswith("/pulls/9"):
            if len(lecturas) >= despues:
                if destino == "head":
                    doc["head"]["sha"] = "f" * 40
                elif destino == "cerrado":
                    doc["state"] = "closed"
                else:
                    doc["base"]["ref"] = destino
            lecturas.append(doc["base"]["ref"])
        return doc

    ctx.observador.api = cambiar
