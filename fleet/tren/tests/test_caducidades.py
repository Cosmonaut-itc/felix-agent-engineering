"""Hechos de admisión que coinciden con el final de otra operación."""
from threading import Barrier
import unittest
from unittest.mock import patch

import test_activo as activo
import marcas_envio
import test_recuperacion_main as recuperacion
import test_u18
import test_vigencia
from dominio import Certificado, Motivo, Rechazado, Terminal, efecto_promover
from git_ops import FalloGit
from observador import LimiteGitHub


def lectura_con_cuota(c, candidato, otro, segunda):
    api = c.observador.api
    barrera = Barrier(2, timeout=5)
    consultas = {1: 0, 2: 0}

    def leer(ruta, *args, **kw):
        if not otro and candidato in ruta:
            raise LimiteGitHub("core", 1600)
        d = api(ruta, *args, **kw)
        for pr in consultas:
            if ruta.endswith(f"/pulls/{pr}"):
                consultas[pr] += 1
                if consultas[pr] == (2 if segunda else 1):
                    if otro:
                        barrera.wait()
                        if pr == 2:
                            raise LimiteGitHub("core", 1600)
                    if pr == 1:
                        d["base"]["ref"] = "release"
        return d

    return leer, consultas


def inyectar_cuota(c, *args):
    c.observador.api, _ = lectura_con_cuota(c, *args)


class AdmisionTests(unittest.TestCase):
    fixture = test_vigencia.LecturasTests
    setUp = fixture.setUp
    comando = fixture.comando
    commit = fixture.commit
    push = fixture.push
    remoto = fixture.remoto
    ledger = fixture.ledger
    estado = fixture.estado
    hasta_fase = fixture.hasta_fase
    lineas = fixture.lineas
    cli = fixture.cli
    avisos = fixture.avisos
    desviar = fixture.desviar
    comprobar_desvio = fixture.comprobar_desvio
    espera = fixture.espera
    avance = fixture.avance
    final = fixture.final

    def pausa(self, hora=1370):
        self.assertEqual(self.cli("pausa", "--motivo", "local", "--minutos", "1", ahora=hora)[0], 0)

    def comprobar_pausa(self):
        with self.ledger() as ledger:
            self.assertIsNone(ledger.siguiente_decision(activo.REPO))
        self.assertEqual(self.estado().pausa.hasta, 1480)
        self.assertEqual(self.remoto(), self.B)

    def test_orden_antes_de_api_indisponible(self):
        self.hasta_fase(Certificado)
        self.pausa()
        with patch.object(self.o, "api", side_effect=OSError("sin API")) as api:
            self.c.tick(1420)
        api.assert_called_once()
        self.comprobar_pausa()
        self.assertEqual(self.espera()["proxima"], 1540)

    def test_orden_antes_de_cuota(self):
        self.hasta_fase(Certificado)
        self.pausa()
        with patch.object(self.o, "api", side_effect=LimiteGitHub("core", 2400)):
            with self.assertRaises(LimiteGitHub):
                self.c.tick(1420)
        self.comprobar_pausa()
        self.assertEqual(self.espera()["cuota_hasta"], 2400)

    def test_orden_con_destino_final(self):
        tren = self.hasta_fase(Certificado).trenes[0]
        self.pausa()
        self.desviar(1420, segunda=True)
        self.comprobar_pausa()
        self.comprobar_desvio(tren.recibos[0])

    def test_orden_con_otra_base_y_descarga_fallida(self):
        self.c.tick(100)
        tren = self.estado().trenes[0]
        self.pausa(150)
        y = self.avance()
        with patch.object(self.c.git, "traer", side_effect=FalloGit("sin transporte")) as traer:
            self.desviar(220)
        traer.assert_called_once()
        self.assertEqual(self.estado().pausa.hasta, 280)
        self.assertEqual((self.espera()["identidad"], self.espera()["proxima"]), (y, 340))
        # K5: la pausa congela reducir; el tren no se rearma durante ella.
        self.assertEqual(self.estado().trenes[0].fase, tren.fase)
        self.comando(self.origen, "update-ref", "refs/heads/main", self.B, y)
        self.c.tick(340)
        # K5: con main de vuelta en B el mismo tren sigue; sólo caduca el desviado.
        self.assertEqual([t.id for t in self.estado().trenes], [tren.id])
        self.comprobar_desvio(tren.recibos[0])

    def test_orden_con_base_estable(self):
        self.c.tick(100)
        tren = self.estado().trenes[0]
        self.pausa(150)
        self.c.tick(220)
        self.c.tick(340)
        self.assertEqual(self.estado().trenes[-1].id, tren.id)

    def test_identidad_en_ambas_consultas(self):
        self.hasta_fase(Certificado)
        estado = self.estado()
        api = self.o.api
        for lectores in (1, 8):
            self.o.paralelas = lectores
            for turno in (1, 2):
                for cambio in ({"number": True}, {"state": "unknown"}, {"head": {"sha": "x"}},
                               {"base": {"ref": "release", "sha": self.B, "repo": {"full_name": "a/b"}}},
                               {"base": {"ref": "release", "sha": "x"}},
                               {"base": {"ref": "release"}}, {"base": {"ref": "bad..ref", "sha": self.B}},
                               *([{"id": 2}] if turno == 2 else [])):
                    with self.subTest(lectores=lectores, turno=turno, cambio=cambio):
                        consultas = []

                        def leer(ruta, *args, **kw):
                            d = api(ruta, *args, **kw)
                            if ruta.endswith("/pulls/1"):
                                consultas.append(ruta)
                                d.update(number=1, id=1)
                                d["base"]["repo"] = {"full_name": activo.REPO}
                                if len(consultas) == turno:
                                    d["base"]["ref"] = "release"
                                    d.update(cambio)
                            return d

                        with patch.object(self.o, "api", leer):
                            vista = self.o.observar(estado, 1420).prs[0]
                        self.assertEqual(len(consultas), turno)
                        self.assertFalse(vista.completa)
                        self.assertEqual((vista.base, vista.head), ("main", self.miembros[0][1]))

    def test_cierre_en_relectura(self):
        self.hasta_fase(Certificado)
        self.desviar(1420, segunda=True, invalido={
            "base": {"ref": "main", "sha": self.B, "repo": {"full_name": activo.REPO}}, "state": "closed"})
        self.assertEqual(self.estado().entradas[0].admision, Rechazado(Motivo.CERRADO))

    def cuota(self, *, rojo=False, otro=False, segunda=True, corte=False):
        tren = self.hasta_fase(Certificado).trenes[0]
        if rojo:
            self.final(1300, activo.ResultadoCI("rojo", ("check",)))
        args = (tren.fase.C, otro, segunda)
        if corte:
            recuperacion.corte_tick(self, 1420, "evidencia-guardada",
                                     preparar=(inyectar_cuota, *args))
        else:
            leer, consultas = lectura_con_cuota(self.c, *args)
            with patch.object(self.o, "api", leer), self.assertRaises(LimiteGitHub):
                self.c.tick(1420)
            self.assertEqual(consultas[1], 2 if segunda else 1)
        self.assertEqual(self.espera()["cuota_hasta"], 1600)
        with patch.object(self.o, "api", side_effect=AssertionError("cuota vigente")):
            self.c.tick(1599)
        self.comprobar_desvio(tren.recibos[0])

    def test_cuota_ci(self):
        self.o.paralelas = 1
        self.cuota()

    def test_cuota_ci_con_rojo(self):
        self.cuota(rojo=True)

    def test_corte_al_guardar_cuota_y_caducidad(self):
        self.cuota(rojo=True, corte=True)

    def test_cuota_en_otra_lectura(self):
        self.cuota(otro=True, segunda=False)

    def test_cuota_en_otra_relectura(self):
        self.cuota(otro=True)

    def test_marca_posible_y_dos_caidas(self):
        tren = self.hasta_fase(Certificado).trenes[0]
        llave = efecto_promover(tren.id, 1).clave
        recuperacion.corte_tick(self, 1300, "envio-guardado", "promover")
        self.desviar(1420, segunda=True)
        self.assertFalse(self.avisos("avisar-caducidad"))
        self.assertEqual(self.remoto(), self.B)
        y = self.avance()
        # K3: N no reejecuta el promover tras la marca posible. Con main en y la
        # lectura es de escritor externo: el CAS con lease sobre B ya no puede
        # llegar, el tren se rearma, pausa con y y caduca el PR desviado.
        self.c.tick(1660)
        estado = self.estado()
        self.assertEqual(estado.trenes[0].fase, Terminal("REARMAR"))
        self.assertEqual(estado.pausa.main, y)
        self.assertEqual(estado.entradas[0].admision, Rechazado(Motivo.BASE))
        self.assertEqual(self.avisos("avisar-caducidad"), [[tren.recibos[0]]])
        self.assertEqual(self.remoto(), y)
        self.assertFalse(any(p.endswith(":refs/heads/main") for p in self.lineas("pushes.log")))
        with self.ledger() as ledger:
            self.assertEqual(marcas_envio.promovidas(ledger, activo.REPO), [llave])

    def test_llegada_tras_cambio_de_destino_con_marca_posible(self):
        tren = self.hasta_fase(Certificado).trenes[0]
        self.comando(self.origen, "config", "core.logAllRefUpdates", "true")
        recuperacion.corte_tick(self, 1300, "envio-guardado", "promover")
        with patch.object(self.c.git, "leer_ref", side_effect=FalloGit("sin transporte")):
            self.desviar(1420, segunda=True)
        self.assertEqual(self.estado().trenes[0].fase.caducidades,
                         ((tren.recibos[0], Rechazado(Motivo.BASE)),))
        self.c.tick(1540)
        # K3 (U2): con main en B y el carril bajo el mismo flock, la marca posible
        # del tick muerto no puede seguir enviando: se resuelve como no llegada,
        # la barrera cierra y el PR desviado caduca.
        self.assertEqual(self.remoto(), self.B)
        self.assertEqual(self.estado().trenes[0].fase, Terminal("REARMAR"))
        self.assertEqual(self.avisos("avisar-caducidad"), [[tren.recibos[0]]])
        self.comando(self.fuente, "fetch", str(self.origen), tren.fase.C)
        self.push(tren.fase.C, "refs/heads/main")
        self.c.tick(1780)
        # C llega después sólo por otro escritor: el tren no la reclama ni reenvía.
        self.assertEqual(self.estado().trenes[0].fase, Terminal("REARMAR"))
        self.assertFalse(any(p.endswith(":refs/heads/main") for p in self.lineas("pushes.log")))
        self.assertEqual(self.comando(self.origen, "reflog", "show", "--format=%H", "main"), tren.fase.C)

    def test_rechazo_y_referencia_ilegible_antes_de_consumir(self):
        tren = self.hasta_fase(Certificado).trenes[0]
        self.comando(self.origen, "config", "core.logAllRefUpdates", "true")
        hook = self.origen / "hooks/pre-receive"
        hook.write_text("#!/bin/sh\nexit 1\n")
        hook.chmod(0o700)
        self.c.tick(1300)
        hook.rename(self.raiz / "apartado")
        with patch.object(self.c.git, "leer_ref", side_effect=FalloGit("sin transporte")):
            self.desviar(1420, segunda=True)
        self.assertFalse(self.avisos("avisar-caducidad"))
        self.comprobar_desvio(tren.recibos[0])
        recuperacion.comprobar_ack(self, efecto_promover(tren.id, 1).clave)
        # Q contaba todo envío a main. Bajo N el lote siguiente (sin el PR
        # desviado) aterriza dentro de la ventana: C se envió una sola vez, el
        # gancho lo rechazó y main nunca apuntó a C.
        a_main = [p for p in self.lineas("pushes.log") if p.endswith(":refs/heads/main")]
        self.assertEqual(a_main.count(tren.fase.C + ":refs/heads/main"), 1)
        self.assertEqual(len(a_main), len(set(a_main)))
        self.assertNotIn(tren.fase.C, self.comando(self.origen, "reflog", "show", "--format=%H", "main").split())


class GanchoTests(test_u18.ContextoU18):
    avisos = AdmisionTests.avisos
    desviar = AdmisionTests.desviar
    avance = AdmisionTests.avance
    espera = AdmisionTests.espera

    def iniciar(self, modo, activa):
        self.o = self.contexto.observador
        self.c = self.contexto
        self.config["recuperar_main"] = activa
        self.preparar()
        self.modo(modo)
        self.c.tick(5120)
        self.c.tick(5240)
        return self.estado().trenes[0]

    def test_abortar_con_caducidad_guardada(self):
        tren = self.iniciar("pausar", True)
        self.modo("seguir")
        self.desviar(5360, segunda=True)
        rechazo = Rechazado(Motivo.BASE)
        # N guarda el rechazo observado en pausa como obligación `rechazo`
        # (Q: `fase.caducidades`). La pausa no reduce la fase.
        with self.ledger() as ledger:
            guardados = [r for r, in ledger.db.execute(
                "SELECT identidad FROM obligaciones WHERE repo=? AND tipo='rechazo'", (activo.REPO,))]
        self.assertEqual(guardados, [tren.recibos[0]])
        self.assertEqual(self.cli("juicio", "--decision", "abortar", "--tren", tren.id,
                                  "--motivo", "revisado", ahora=5410)[0], 0)
        self.c.tick(5480)
        # D4: el juicio lee main; con main en B y una caducidad, cerrar_barrera
        # cierra la promoción (Q: ABORTADO). Aviso y rechazo, iguales.
        self.assertEqual(self.estado().trenes[0].fase, Terminal("REARMAR"))
        self.assertEqual(self.estado().entradas[0].admision, rechazo)
        self.assertEqual(self.avisos("avisar-caducidad"), [[tren.recibos[0]]])

    def limpiar(self, activa):
        tren = self.iniciar("esperar", activa)
        self.config.pop("pre_aterrizaje")
        y = self.avance()
        cuentas = []
        with patch.object(self.c.git, "traer", side_effect=FalloGit("sin transporte")) as traer:
            for hora in (5360, 5480, 5720, 6200, 7200):
                self.c.tick(hora)
                cuentas.append(traer.call_count)
            self.assertEqual(cuentas, [1, 2, 3, 4, 4 if activa else 5])
            self.assertEqual([llamada.args[0] for llamada in traer.call_args_list], [y] * cuentas[-1])
        if not activa:
            self.assertIsNone(self.espera())
            with patch.object(self.c.git, "traer", wraps=self.c.git.traer) as traer:
                self.c.tick(7320)
                traer.assert_called_once_with(y)
                self.assertEqual(self.estado().trenes[0].fase, tren.fase)
                self.c.tick(7440)
                self.assertEqual([llamada.args[0] for llamada in traer.call_args_list], [y, y])
            self.assertEqual(self.estado().pausa.main, y)

    def test_descargas_con_recuperacion(self):
        self.limpiar(True)

    def test_descargas_sin_recuperacion(self):
        self.limpiar(False)
