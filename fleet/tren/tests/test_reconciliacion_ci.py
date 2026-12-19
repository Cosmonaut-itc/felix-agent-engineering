"""Evidencia de una promoción interrumpida y de su solicitud de CI."""
import json
import unittest
from unittest.mock import patch

import test_activo as activo
import marcas_envio
import test_u16_r1 as ci
import test_vigencia
from dominio import Certificado, Motivo, Rechazado, Retenido, Terminal, efecto_promover, recibo_ci
from git_ops import FalloGit
from test_recuperacion_main import comprobar_ack, corte_tick


class ReconciliacionTests(unittest.TestCase):
    fixture = test_vigencia.LecturasTests
    setUp = fixture.setUp
    cli = fixture.cli
    comando = fixture.comando
    commit = fixture.commit
    push = fixture.push
    remoto = fixture.remoto
    ledger = fixture.ledger
    estado = fixture.estado
    hasta_fase = fixture.hasta_fase
    lineas = fixture.lineas
    avisos = fixture.avisos
    desviar = fixture.desviar
    espera = fixture.espera
    avance = fixture.avance
    final = fixture.final
    certificar = fixture.certificar

    def envios(self):
        return sum(p.endswith(":refs/heads/main") for p in self.lineas("pushes.log"))

    def rechazo(self, avance):
        tren = self.hasta_fase(Certificado).trenes[0]
        llave = efecto_promover(tren.id, 1).clave
        hook = self.origen / "hooks/pre-receive"
        hook.write_text("#!/bin/sh\nexit 1\n")
        hook.chmod(0o700)
        corte_tick(self, 1300, "antes-registrar", "promover")
        hook.rename(self.raiz / "apartado")
        comprobar_ack(self, llave, 0)
        with self.ledger() as ledger:
            fila = ledger.db.execute("SELECT estado FROM outbox WHERE clave=?", (llave,)).fetchone()
            self.assertEqual((dict(marcas_envio.marcas(ledger, activo.REPO))[llave], fila[0]),
                             ("rechazado", "ejecutando"))
        destino = self.avance() if avance else self.B
        self.desviar(1420, segunda=True)
        for hora in (1540, 1780, 2260):
            self.c.tick(hora)
        self.assertEqual(self.estado().entradas[0].admision, Rechazado(Motivo.BASE))
        self.assertEqual(self.avisos("avisar-caducidad"), [[tren.recibos[0]]])
        self.assertEqual((self.envios(), self.remoto()), (1, destino))
        comprobar_ack(self, llave)
        if avance:
            self.assertEqual(self.estado().pausa.main, destino)

    def test_rechazo_sin_acuse_y_caducidad(self):
        self.rechazo(False)

    def test_rechazo_sin_acuse_y_escritor(self):
        self.c.config["recuperar_main"] = False
        self.rechazo(True)

    def numerada(self, individual):
        if individual:
            for pr in (2, 3):
                (self.raiz / f"pr-cerrado-{pr}").touch()
            self.c.tick(100)
            self.certificar(3700, self.B)
        else:
            self.hasta_fase(Certificado)
        self.final(5200, activo.ResultadoCI("rojo", ("check",)))
        self.c.tick(5320)
        self.certificar(5440, self.B)
        tren = self.estado().trenes[-1]
        rama = "tren/" + tren.id + "-ci-1"
        self.assertEqual(recibo_ci(tren), "github:" + tren.fase.C + ":" + rama)
        self.assertEqual(self.c.git.leer_ref("refs/heads/" + rama), tren.fase.C)
        return tren, rama

    def reincidir(self, individual):
        tren, rama = self.numerada(individual)
        candidato = tren.fase.C
        y = self.avance()
        self.c.config["base"] = y
        for pr, _ in self.miembros:
            apto = self.raiz / f"apto-{pr}.json"
            apto.write_text(json.dumps(dict(json.loads(apto.read_text()), dependencias={"base": y})))
        self.ruta_contexto.write_text(json.dumps(self.c.config))
        evidencia = self.raiz / "ci-r1.json"
        evidencia.write_text(json.dumps(dict(head=candidato,
            checks=[dict(ci.check("failure"), head_sha=candidato)],
            suites=[dict(id=1, head_sha=candidato, head_branch=rama)])))
        contexto = ci.ContextoR1(self.ruta_contexto)
        with patch.object(contexto.observador, "ci", wraps=contexto.observador.ci) as leer:
            contexto.tick(7000)
        leer.assert_any_call(activo.REPO, candidato, rama)
        evidencia.rename(self.raiz / "anterior")
        activo.Contexto(self.ruta_contexto).tick(7120)
        self.assertEqual(self.estado().trenes[1].fase, Terminal("DEVUELTO" if individual else "PARTIDO"))
        self.assertEqual(len(self.avisos("devolver")), int(individual))
        self.assertEqual((self.remoto(), self.envios()), (y, 0))

    def test_segundo_rojo_propio_al_cambiar_base(self):
        self.reincidir(True)

    def test_segundo_rojo_de_lote_al_cambiar_base(self):
        self.reincidir(False)

    def restriccion(self, cambio):
        tren = self.hasta_fase(Certificado).trenes[0]
        self.c.config["heads_autorizados"] = [self.miembros[0][1]]
        api = self.o.api
        hora = 1300
        for turno in (1, 2):
            vistas = []

            def respuesta(ruta, *args, **kw):
                d = api(ruta, *args, **kw)
                if ruta.endswith("/pulls/1"):
                    vistas.append(ruta)
                    d["head"]["repo"] = {"full_name": "fork/project"}
                    if len(vistas) == turno:
                        d.update(cambio)
                return d

            with patch.object(self.o, "api", respuesta):
                self.c.tick(hora)
            self.assertEqual((len(vistas), self.envios()), (2, 0))
            self.assertFalse(self.avisos("avisar-caducidad"))
            hora += 120
        self.c.tick(hora)
        self.assertEqual(self.remoto(), tren.fase.C)

    def test_fusion_incierta(self):
        self.restriccion(dict(mergeable=None))

    def test_conflicto(self):
        self.restriccion(dict(mergeable=False))

    def test_falta_verificado(self):
        self.restriccion(dict(labels=[dict(name="alto-riesgo")]))

    def test_riesgo_final_con_verificacion_y_permiso_del_head(self):
        self.riesgo_verificado(True)

    def test_riesgo_final_exige_viaje_individual_sin_permiso_de_lote(self):
        self.riesgo_verificado(False)

    def test_identidad_de_pr_distinta_entre_lecturas_no_envia(self):
        # D6: el validador de N (`observador.identidad_pr`) compara el id del PR
        # con el de la lectura anterior; un PR que cambia de identidad no envía.
        self.hasta_fase(Certificado)
        api = self.o.api
        vistas = []

        def respuesta(ruta, *args, **kw):
            d = api(ruta, *args, **kw)
            if ruta.endswith("/pulls/1"):
                if vistas:
                    d = dict(d, id=d["id"] + 1000)
                vistas.append(ruta)
            return d

        with patch.object(self.o, "api", respuesta):
            self.c.tick(1300)
        self.assertGreater(len(vistas), 1)
        self.assertEqual((self.envios(), self.remoto()), (0, self.B))
        self.assertEqual(self.estado().entradas[0].admision, Retenido(Motivo.INCIERTO))

    def riesgo_verificado(self, en_lote):
        tren = self.hasta_fase(Certificado).trenes[0]
        self.assertGreater(len(tren.recibos), 1)
        apto = self.raiz / "apto-1.json"
        apto.write_text(json.dumps(dict(json.loads(apto.read_text()), verificado="Verificado")))
        self.c.config.update(heads_autorizados=[self.miembros[0][1]], alto_riesgo_en_lote=en_lote)
        api = self.o.api
        vistas = []

        def respuesta(ruta, *args, **kw):
            d = api(ruta, *args, **kw)
            if ruta.endswith("/pulls/1"):
                if vistas:
                    d["labels"] = [{"name": "alto-riesgo"}]
                vistas.append(ruta)
            return d

        # N compara los controles de la primera y la última lectura de una
        # misma admisión: la etiqueta que aparece entre ambas deja la vista
        # incompleta, y el miembro queda Retenido(INCIERTO) sin CAS.
        with patch.object(self.o, "api", respuesta):
            self.c.tick(1300)
        self.assertEqual((len(vistas), self.envios(), self.remoto()), (2, 0, self.B))
        self.assertEqual(self.estado().entradas[0].admision, Retenido(Motivo.INCIERTO))
        self.assertFalse(self.avisos("avisar-caducidad"))
        hora = 1420
        if not en_lote:
            # Con la etiqueta estable, el lote no lleva alto riesgo sin permiso:
            # se rearma sin envío.
            with patch.object(self.o, "api", respuesta):
                self.c.tick(hora)
            self.assertEqual((self.envios(), self.remoto()), (0, self.B))
            self.assertFalse(self.avisos("avisar-caducidad"))
            trenes = self.estado().trenes
            self.assertEqual(trenes[0].fase, Terminal("REARMAR"))
            return
        with patch.object(self.o, "api", respuesta):
            self.c.tick(hora)
        self.assertEqual((self.envios(), self.remoto()), (1, tren.fase.C))

    def perder_almacen(self, tren):
        self.c.git.ruta.rename(self.raiz / "anterior")
        self.ruta_contexto.write_text(json.dumps(self.c.config))
        self.c = activo.Contexto(self.ruta_contexto)
        self.assertFalse(self.c.git.ruta.exists())
        return efecto_promover(tren.id, 1).clave

    def comprobar_llegada(self, tren, llave):
        for hora in (1540, 1780, 2260):
            activo.Contexto(self.ruta_contexto).tick(hora)
        self.assertIsNone(self.espera())
        self.assertEqual(self.estado().trenes[-1].fase, Terminal("ATERRIZADO"))
        self.assertEqual((self.envios(), self.remoto()), (1, tren.fase.C))
        comprobar_ack(self, llave)

    def test_bare_ausente_con_certificado(self):
        tren = self.hasta_fase(Certificado).trenes[0]
        llave = self.perder_almacen(tren)
        self.c.tick(1420)
        self.comprobar_llegada(tren, llave)

    def test_bare_ausente_con_acuse(self):
        tren = self.hasta_fase(Certificado).trenes[0]
        self.c.tick(1300)
        llave = self.perder_almacen(tren)
        self.c.tick(1420)
        self.comprobar_llegada(tren, llave)

    def test_bare_ausente_con_respuesta_perdida(self):
        tren = self.hasta_fase(Certificado).trenes[0]
        corte_tick(self, 1300, "antes-registrar", "promover")
        llave = self.perder_almacen(tren)
        comprobar_ack(self, llave, 0)
        self.c.tick(1420)
        self.comprobar_llegada(tren, llave)

    def test_falta_ref_numerada_aunque_la_inicial_conserve_c(self):
        tren, rama = self.numerada(True)
        self.perder_almacen(tren)
        ref = "refs/heads/" + rama

        def mover(punto, efecto):
            if punto == "antes-ejecutar" and efecto.tipo == "promover":
                self.comando(self.origen, "update-ref", ref, self.B, tren.fase.C)

        self.c.tick(7000, mover)
        self.assertEqual(self.c.git.leer_ref(ref), self.B)
        self.assertEqual(self.envios(), 0)
        self.assertEqual(self.espera()["proxima"], 7120)
        self.comando(self.origen, "update-ref", ref, tren.fase.C, self.B)
        activo.Contexto(self.ruta_contexto).tick(7120)
        self.assertEqual((self.envios(), self.remoto()), (1, tren.fase.C))

    def test_padre_del_bare_enlazado(self):
        tren = self.hasta_fase(Certificado).trenes[0]
        self.perder_almacen(tren)
        padre = self.c.git.ruta.parent
        ajeno = self.raiz / "ajeno"
        padre.rename(ajeno)
        padre.symlink_to(ajeno)
        self.c.tick(1420)
        self.assertFalse(self.c.git.ruta.exists())
        self.assertEqual(self.envios(), 0)

    def test_presupuesto_de_recuperacion_del_candidato(self):
        tren = self.hasta_fase(Certificado).trenes[0]
        self.perder_almacen(tren)
        traer = self.c.git.traer
        intentos = []

        def fallo(ref, **kw):
            if ref == tren.fase.C or ref.startswith("refs/heads/tren/"):
                intentos.append(ref)
                raise FalloGit("lectura-remota-fallida")
            return traer(ref, **kw)

        with patch.object(self.c.git, "traer", fallo):
            for hora in (1420, 1539, 1540, 1780, 2260, 3400):
                self.c.tick(hora)
        self.assertEqual(len(intentos), 4)
        self.assertTrue(self.espera()["retenida"])
        self.assertEqual(self.envios(), 0)

    def observar_rojo(self, *, pausa=False, cuota=None, lote=False, final=False,
                      ajena=False, caduca=False, ordinaria=False):
        from observador import LimiteGitHub

        if ordinaria:
            tren = self.hasta_fase(Certificado).trenes[0]
            rama = None
        else:
            tren, rama = self.numerada(not lote)
        candidato = tren.fase.C
        # N avisa a los miembros que numerada cerró del primer lote (CERRADO).
        previos = self.avisos("avisar-caducidad")
        self.ruta_contexto.write_text(json.dumps(self.c.config))
        contexto = ci.ContextoR1(self.ruta_contexto)
        if pausa:
            self.assertEqual(self.cli("pausa", "--motivo", "local", "--minutos", "1",
                                      ahora=6970)[0], 0)
        checks = [dict(ci.check("failure"), head_sha=candidato)]
        if cuota == "job":
            checks.insert(0, dict(ci.check("failure", identidad=1, actions=True),
                                  head_sha=candidato, name="otro"))
        evidencia = self.raiz / "ci-r1.json"
        evidencia.write_text(json.dumps(dict(head=candidato, checks=checks,
            suites=[dict(id=1, head_sha=candidato, head_branch="tren/otra" if ajena else rama)])))
        api = contexto.observador.api
        lecturas = []
        if caduca:
            self.push(self.B, "refs/heads/release")

        def consultar(ruta, *args, **kw):
            if candidato in ruta or "/actions/jobs/" in ruta:
                lecturas.append(ruta)
                if cuota and ("/" + cuota in ruta):
                    raise LimiteGitHub("core", 7300)
            valor = api(ruta, *args, **kw)
            if caduca and ruta.endswith("/pulls/1"):
                valor["base"]["ref"] = "release"
            return valor

        def frontera(punto, efecto):
            if final and punto == "antes-ejecutar" and efecto.tipo == "promover":
                temporal.rename(evidencia)

        temporal = self.raiz / "oculta"
        if final:
            evidencia.rename(temporal)
        with patch.object(contexto.observador, "api", consultar):
            if cuota:
                with self.assertRaises(LimiteGitHub) as limite:
                    contexto.tick(7000, frontera)
                self.assertEqual(activo.cli.error_limite(limite.exception)[0], 75)
                if self.c.config["recuperar_main"]:
                    self.assertEqual(self.espera()["cuota_hasta"], 7300)
                else:
                    self.assertIsNone(self.espera())
            else:
                contexto.tick(7000, frontera)
        self.assertTrue(any(candidato + "/check-runs" in r for r in lecturas))
        if pausa:
            self.assertEqual(self.estado().pausa.hasta, 7060)
        evidencia.rename(temporal)
        for hora in range(7300, 8020, 120):
            activo.Contexto(self.ruta_contexto).tick(hora)
        if ajena or cuota == "check-suites":
            self.assertEqual(self.remoto(), candidato)
            self.assertFalse(self.avisos("devolver"))
            return
        fase = "REARMAR" if ordinaria else "PARTIDO" if lote else "DEVUELTO"
        self.assertEqual(self.estado().trenes[int(not ordinaria)].fase, Terminal(fase))
        self.assertEqual(len(self.avisos("devolver")), int(fase == "DEVUELTO"))
        if caduca:
            self.assertEqual(self.avisos("avisar-caducidad")[len(previos):], [[tren.recibos[0]]])
        if fase == "DEVUELTO":
            self.assertEqual((self.remoto(), self.envios()), (self.B, 0))
            aviso, = self.avisos("devolver")
            self.assertEqual(aviso[:2], [tren.id, tren.recibos[0]])
            self.assertEqual(json.loads(aviso[2])["ci_rojos"], ["gate de integración"])

    def test_pausa_con_segundo_rojo(self):
        self.observar_rojo(pausa=True)

    def test_pausa_con_rojo_de_lote(self):
        self.c.config["recuperar_main"] = False
        self.observar_rojo(pausa=True, lote=True)

    def test_pausa_con_rojo_y_caducidad(self):
        self.observar_rojo(pausa=True, caduca=True)

    def test_cuota_despues_del_check_propio(self):
        self.observar_rojo(cuota="statuses", pausa=True)

    def test_cuota_durante_otro_job(self):
        self.c.config["recuperar_main"] = False
        self.observar_rojo(cuota="job")

    def test_cuota_durante_lectura_final(self):
        self.observar_rojo(cuota="job", final=True)

    def test_cuota_en_solicitud_inicial(self):
        self.observar_rojo(cuota="statuses", ordinaria=True)

    def test_cuota_antes_de_acreditar_la_ref(self):
        self.observar_rojo(cuota="check-suites")

    def test_cuota_con_rojo_ajeno(self):
        self.observar_rojo(cuota="statuses", ajena=True)

    def sustituir(self, momento, *, empaquetada=False, misma=False, espejo=False, etiqueta=False):
        import shutil
        tren = self.hasta_fase(Certificado).trenes[0]
        ruta = self.c.git.ruta
        anterior = self.raiz / "propio"
        huella = {}

        def contenido():
            return {p.relative_to(ruta): p.read_bytes() for p in ruta.rglob("*") if p.is_file()}

        # Sin mantenimiento en segundo plano, que el fetch y el receive-pack lanzan desacoplado
        # y cuyo maintenance.lock pasajero rompería la huella; sin tocar la config del bare.
        recibir = "--receive-pack=git -c receive.autogc=false receive-pack"

        def sustituir():
            ruta.rename(anterior)
            if espejo:
                self.comando(self.fuente, "init", "--bare", str(ruta))
                C = tren.fase.C
                self.comando(ruta, "fetch", "--no-auto-maintenance", str(self.origen),
                             C + ":refs/tren/candidatos/" + C)
                if etiqueta:
                    ajeno = self.commit({"otro": "independiente"})
                    self.comando(self.fuente, "push", recibir, str(ruta), ajeno + ":refs/tags/archivo")
            elif misma:
                shutil.copytree(anterior, ruta)
            else:
                ajeno = self.commit({"otro": "independiente"})
                self.comando(self.fuente, "init", "--bare", str(ruta))
                self.comando(self.fuente, "push", recibir, str(ruta), ajeno + ":refs/heads/main")
                self.comando(ruta, "symbolic-ref", "HEAD", "refs/heads/main")
            if empaquetada:
                self.comando(ruta, "pack-refs", "--all")
            huella.update(contenido())

        def frontera(punto, efecto):
            if punto == momento and efecto.tipo == "promover":
                sustituir()

        if momento == "llegada":
            self.c.tick(1300)
        if momento in ("admision", "llegada"):
            sustituir()
        self.c.tick(1420, frontera)
        self.ruta_contexto.write_text(json.dumps(self.c.config))
        activo.Contexto(self.ruta_contexto).tick(1540)
        if not self.c.config["recuperar_main"]:
            # Apagada, como N: la copia sustituida se usa sin acreditar su procedencia.
            self.assertEqual((self.envios(), self.remoto()), (1, tren.fase.C))
            return
        self.assertTrue(huella)
        self.assertEqual(set(contenido()), set(huella))
        self.assertEqual(contenido(), huella)
        self.assertEqual(self.envios(), int(momento == "llegada"))
        if momento == "llegada":
            self.assertIsInstance(self.estado().trenes[-1].fase, activo.Promoviendo)
        else:
            self.assertEqual(self.remoto(), self.B)
        if self.c.config["recuperar_main"]:
            self.assertIsNotNone(self.espera())

    def test_mismo_candidato_descargado(self):
        self.sustituir("admision", espejo=True)

    def test_mismo_candidato_con_etiqueta_ajena(self):
        self.sustituir("antes-ejecutar", espejo=True, etiqueta=True, empaquetada=True)

    def test_mismo_candidato_antes_del_acuse(self):
        self.sustituir("llegada", espejo=True, empaquetada=True)

    def test_mismo_candidato_sin_recuperacion(self):
        self.c.config["recuperar_main"] = False
        self.sustituir("admision", espejo=True, etiqueta=True)

    def test_mismo_candidato_con_etiqueta_tardia(self):
        self.c.git.refs_origen = True
        self.push(self.B, "refs/tags/herramienta/base")
        self.hasta_fase(Certificado)
        ruta = self.c.git.ruta
        (ruta / "pao-tren").rename(self.raiz / "marca")
        ref = "refs/tags/herramienta/nueva"

        def agregar(punto, efecto):
            if punto == "antes-envio":
                self.comando(ruta, "update-ref", ref, self.B)

        # N: el fallo del transporte dentro de promover es incierto y se
        # relee main. El almacén ocupado se retiene en el tick siguiente.
        self.c.tick(1420, agregar)
        self.assertEqual(self.comando(ruta, "rev-parse", ref), self.B)
        self.assertEqual((self.envios(), self.remoto()), (0, self.B))
        self.c.tick(1540)
        self.assertEqual(self.comando(ruta, "rev-parse", ref), self.B)
        self.assertEqual((self.envios(), self.remoto()), (0, self.B))
        espera = self.espera()
        self.assertTrue(espera["retenida"])
        # La espera retenida conserva primero el transporte pendiente; el
        # almacén ocupado va en `otras`.
        self.assertIn("almacen-ocupado",
                      [espera["causa"]] + [o["causa"] for o in espera.get("otras", [])])

    def test_bare_ajeno_en_admision(self):
        self.sustituir("admision")

    def test_bare_ajeno_antes_de_ejecutar(self):
        self.sustituir("antes-ejecutar", empaquetada=True)

    def test_bare_copiado_antes_de_enviar(self):
        self.c.config["recuperar_main"] = False
        self.sustituir("antes-envio", misma=True)

    def test_bare_ajeno_con_llegada_pendiente(self):
        self.sustituir("llegada")

    def rojo_en_promocion(self, llega):
        tren, rama = self.numerada(True)
        llave = efecto_promover(tren.id, 1).clave
        candidato = tren.fase.C
        corte_tick(self, 6880, "envio-guardado", "promover")
        self.assertEqual(self.envios(), 0)
        self.assertEqual(self.cli("pausa", "--motivo", "local", "--minutos", "1",
                                  ahora=6970)[0], 0)
        self.ruta_contexto.write_text(json.dumps(self.c.config))
        evidencia = self.raiz / "ci-r1.json"
        evidencia.write_text(json.dumps(dict(head=candidato,
            checks=[dict(ci.check("failure"), head_sha=candidato)],
            suites=[dict(id=1, head_sha=candidato, head_branch=rama)])))
        ci.ContextoR1(self.ruta_contexto).tick(7000)
        self.assertEqual(self.estado().pausa.hasta, 7060)
        evidencia.rename(self.raiz / "anterior")
        self.assertEqual(self.cli("pausa", "--levantar", "--motivo", "local", ahora=7010)[0], 0)
        # N (U2): la marca posible se resuelve como no llegada con main en B
        # y el rojo devuelve el tren sin esperar la llegada.
        for hora in (7020, 7120):
            activo.Contexto(self.ruta_contexto).tick(hora)
        self.assertEqual(self.estado().trenes[-1].fase, Terminal("DEVUELTO"))
        self.assertEqual(len(self.avisos("devolver")), 1)
        self.assertEqual((self.envios(), self.remoto()), (0, self.B))
        comprobar_ack(self, llave, 0)
        if llega:
            self.comando(self.origen, "update-ref", "refs/heads/main", candidato, self.B)
            destino = candidato
        else:
            destino = self.avance()
        for hora in (7240, 7480, 7960):
            activo.Contexto(self.ruta_contexto).tick(hora)
        self.assertEqual(self.estado().trenes[-1].fase, Terminal("DEVUELTO"))
        self.assertEqual(len(self.avisos("devolver")), 1)
        self.assertEqual((self.envios(), self.remoto()), (0, destino))
        comprobar_ack(self, llave, 0)

    def test_pausa_con_rojo_y_llegada_posible(self):
        self.rojo_en_promocion(True)

    def test_pausa_con_rojo_y_avance_externo(self):
        self.rojo_en_promocion(False)

    def test_bare_sin_referencias_del_tren_aunque_tenga_el_mismo_c(self):
        tren = self.hasta_fase(Certificado).trenes[0]
        ruta = self.c.git.ruta
        ruta.rename(self.raiz / "original")
        self.comando(self.fuente, "init", "--bare", str(ruta))
        self.comando(ruta, "fetch", str(self.origen), tren.fase.C)
        with self.assertRaisesRegex(FalloGit, "almacen-ocupado"):
            self.c.git.preparar()
        self.assertFalse((ruta / "pao-tren").exists())
        self.c.tick(1420)
        self.assertTrue(self.espera()["retenida"])
        self.assertEqual((self.envios(), self.remoto()), (0, self.B))
