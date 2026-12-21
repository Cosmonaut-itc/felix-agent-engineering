"""SEN-9726 U3: pendientes 1–11 del gancho, cada uno con su prueba.

Los que piden el tick real usan la fixture de test_continuaciones_tick; los
de una sola función se prueban sobre ella, con el ledger real.
"""
from contextlib import closing
from dataclasses import replace
import json
import sqlite3
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import test_activo as activo
from test_activo import REPO
from test_continuaciones_tick import Base, apartada, en_curso, retenida
import continuaciones
import ledger as modulo_ledger
import operativo
from dominio import (APTO_EN_OTRA_BASE, INCIERTO, MOTIVOS_CIERRE, RESULTADOS_CUSTODIA, Continuar, LIBERADO,
                     Retener, Terminal,
                     apartados, cerrar_por_juicio, clave, clave_aviso_continuacion, sin_saldo,
                     vuelta_cerrada_valida)
from ledger import Ledger


def version(db):
    return db.execute("PRAGMA user_version").fetchone()[0]


class Apertura(Base):
    def apartado_sin_fila(self):
        self.hasta(lambda e, f: bool(e.trenes) and isinstance(e.trenes[0].fase, Terminal))
        estado = self.estado()
        self.assertEqual([t.fase.resultado for t in estado.trenes], ["APARTADO"])
        self.assertEqual(self.filas(), [])
        evento, = self.eventos("continuacion-sin-fila")
        self.assertEqual(evento["tren"], estado.trenes[0].id)
        self.assertEqual(evento["conjunto"], estado.trenes[0].fase.expediente.conjunto)
        # Sin fila, el APARTADO conserva la custodia y el gancho no lo reintenta.
        antes = self.estado()
        for _ in range(5):
            self.tick()
        self.assertEqual((self.estado(), self.filas()), (antes, []))
        self.assertEqual(len(self.eventos("continuacion-sin-fila")), 1)
        return evento, estado.trenes[0]

    def test_apertura_en_la_transaccion_del_apartado(self):
        """Pendiente 1: un fallo al escribir la fila deshace también el APARTADO."""
        real = Ledger.guardar_continuacion

        def fallar(self, repo, anterior, nueva):
            real(self, repo, anterior, nueva)
            raise sqlite3.OperationalError("corte simulado")
        with patch.object(Ledger, "guardar_continuacion", fallar):
            with self.assertRaises(sqlite3.OperationalError):
                self.hasta(lambda e, f: False)
        estado = self.estado()
        self.assertTrue(all(not isinstance(t.fase, Terminal) for t in estado.trenes))
        self.assertEqual(self.filas(), [])
        self.assertFalse(self.eventos("diagnostico-apartado"))
        self.hasta(apartada)
        fila, = self.filas()
        self.assertEqual(fila.intentos[0].tren, self.estado().trenes[0].id)

    def test_y3_apertura_rechazada_no_sube_al_tick(self):
        """Pendiente 2: un ValueError de abrir_continuacion se registra y no sale del tick."""
        with patch.object(modulo_ledger, "abrir_continuacion", side_effect=ValueError("presupuesto no cabe")):
            evento, _ = self.apartado_sin_fila()
        self.assertEqual(evento["motivo"], "apertura-rechazada: presupuesto no cabe")

    def test_politica_sin_presupuesto(self):
        """Pendiente 4: con presupuesto 0 el lote se aparta sin evidencia y se retiene con registro."""
        self.ctx.config["costo_suite_sana_s"] = 0
        evento, apartado = self.apartado_sin_fila()
        self.assertEqual(evento["motivo"], "diagnostico-sin-presupuesto")
        fase = apartado.fase.expediente.tren.fase
        self.assertEqual((fase.presupuesto_s, fase.evidencias), (0, ()))
        self.assertEqual(apartado.fase.expediente.pausa.detalle, "sin-costo-de-suite-sana")

    def test_politica_sin_presupuesto_apagada_es_main(self):
        self.ctx.config.update(costo_suite_sana_s=0, continuar_diagnosticos=False)
        self.sin_presupuesto_es_main()

    def test_politica_sin_presupuesto_con_la_opcion_omitida_es_main(self):
        """RA01: omitida es apagada, como en main; sólo True aparta sin evidencia."""
        self.ctx.config.update(costo_suite_sana_s=0)
        self.ctx.config.pop("continuar_diagnosticos")
        self.sin_presupuesto_es_main()

    def sin_presupuesto_es_main(self):
        self.hasta(lambda e, f: e.pausa is not None)
        estado = self.estado()
        self.assertEqual(estado.pausa.detalle, "sin-costo-de-suite-sana")
        self.assertFalse(any(isinstance(t.fase, Terminal) for t in estado.trenes))

    def anterior(self, gastado_s, estado="cerrada"):
        """Una fila del conjunto del lote, como si una vuelta anterior de otro lote lo hubiera gastado.

        Los id de lote salen de los recibos y los commits de la fixture llevan
        la hora en segundos: dos fixtures del mismo segundo dan el mismo lote.
        La fila lleva otro lote, y cerrada es una que vuelta_cerrada_valida acepta.
        """
        self.hasta(apartada)
        fila, = self.filas()
        intento = replace(fila.intentos[-1], tren="lote-de-otra-vuelta", gastado_s=gastado_s)
        fila = replace(fila, estado=estado, intentos=(intento,), gastado_s=gastado_s)
        if estado == "cerrada":
            fila = replace(fila, motivo=sorted(MOTIVOS_CIERRE)[0], retenida_desde=None)
            self.assertTrue(vuelta_cerrada_valida(fila))
        return fila

    def con_anterior(self, anterior):
        """El lote siguiente ve anterior como la última fila de su conjunto."""
        real = Ledger.apertura

        def apertura(self_, repo, conjunto):
            # Otra fixture, otros commits: la fila anterior lleva el conjunto del lote nuevo.
            vuelta, fila = real(self_, repo, conjunto)
            return (1, replace(anterior, conjunto=conjunto)) if fila is None else (vuelta, fila)
        parche = patch.object(Ledger, "apertura", apertura)
        parche.start()
        self.addCleanup(parche.stop)

    def con_fila_real(self, anterior):
        """La fila anterior, escrita en el ledger nuevo por guardar_continuacion, antes de sembrar.

        La vuelta 1 pasa por el disparador de alta, que cuenta y compara con
        las filas guardadas: la de la vuelta 0 tiene que existir de verdad.
        """
        self.hasta(lambda e, f: bool(e.trenes))
        estado = self.estado()
        fila = replace(anterior, conjunto=continuaciones.conjunto_de(estado, estado.trenes[0]))
        apartada = replace(fila, estado="apartada", motivo=None)
        self.ajenas.add((fila.conjunto, fila.vuelta))
        with closing(Ledger()) as l, l.transaccion():
            l.guardar_continuacion(REPO, None, apartada)
            l.guardar_continuacion(REPO, apartada, fila)
        self.assertEqual(self.filas(), [fila])

    def reiniciar(self):
        """Otra fixture limpia, con el mismo conjunto: mismos commits y PR."""
        self.doCleanups()
        self.setUp()

    def test_conjunto_en_su_tope(self):
        """Pendiente 4: saldo 0 con el tope agotado; quien aparta retiene sin insertar."""
        anterior = self.anterior(gastado_s=90.0)
        self.reiniciar()
        self.con_anterior(anterior)
        evento, apartado = self.apartado_sin_fila()
        self.assertEqual(evento["motivo"], "presupuesto-de-conjunto-agotado")
        self.assertEqual(apartado.fase.expediente.tren.fase.presupuesto_s, 0.0)

    def test_resto_de_un_ulp_es_saldo_cero(self):
        """Pendiente 11: tope − gastado ≈ 2e-13 no siembra ni abre fila."""
        anterior = self.anterior(gastado_s=90.0 - 2e-13)
        self.assertTrue(sin_saldo(anterior.tope_s - anterior.gastado_s, anterior.tope_s))
        self.reiniciar()
        self.con_anterior(anterior)
        evento, apartado = self.apartado_sin_fila()
        self.assertEqual(evento["motivo"], "presupuesto-de-conjunto-agotado")
        self.assertEqual(apartado.fase.expediente.tren.fase.presupuesto_s, 0.0)

    def test_saldo_del_conjunto_cerrado(self):
        """E6: el lote de un conjunto con fila cerrada diagnostica con lo que queda del tope."""
        anterior = self.anterior(gastado_s=80.0)
        self.reiniciar()
        self.con_fila_real(anterior)
        self.hasta(lambda e, f: any(x.vuelta == 1 for x in f))
        cerrada, fila = sorted(self.filas(), key=lambda x: x.vuelta)
        self.assertEqual(cerrada.estado, "cerrada")
        self.assertEqual((fila.estado, fila.intentos[0].presupuesto_s, fila.tope_s), ("apartada", 10.0, 90.0))
        self.assertEqual(fila.previos, cerrada.intentos)

    def test_dos_lotes_contra_una_fila_abierta(self):
        """Pendiente 5: un conjunto con fila no cerrada no abre otra; se retiene con registro."""
        abierta = self.anterior(20.0, estado="apartada")
        self.reiniciar()
        self.con_anterior(abierta)
        evento, apartado = self.apartado_sin_fila()
        self.assertEqual(evento["motivo"], "conjunto-con-fila-abierta")
        # saldo_deteccion siembra 0 a un lote con la fila de su conjunto abierta.
        self.assertEqual(apartado.fase.expediente.tren.fase.presupuesto_s, 0.0)


class Reglas(Base):
    def test_rearmado_guarda_base_y_candidato_una_vez(self):
        """Pendiente 7: la regla de cambio abre sólo null → texto del candidato del intento vivo."""
        self.hasta(apartada)
        self.avanzar_main()
        self.hasta(en_curso)
        fila, = self.filas()
        ultimo = fila.intentos[-1]
        self.assertIsNone(ultimo.candidato)

        def con(fila, **cambios):
            return replace(fila, intentos=fila.intentos[:-1] + (replace(fila.intentos[-1], **cambios),))

        with closing(Ledger()) as l:
            def escribir(anterior, nueva):
                with l.transaccion():
                    l.guardar_continuacion(REPO, anterior, nueva)
            # Base sin candidato, otro presupuesto, un candidato que no es texto o un intento cerrado.
            for ilegal in (con(fila, base="e" * 40), con(fila, presupuesto_s=31.0),
                           con(fila, base="e" * 40, candidato=5), con(fila, base="e" * 40, candidato=["f" * 40]),
                           # FB-04: base y candidato de texto no vacío.
                           con(fila, base=5, candidato="f" * 40), con(fila, base=None, candidato="f" * 40),
                           con(fila, base="", candidato="f" * 40), con(fila, base="e" * 40, candidato=""),
                           replace(fila, intentos=(replace(fila.intentos[0], base="e" * 40),) + fila.intentos[1:])):
                with self.assertRaises(sqlite3.IntegrityError):
                    escribir(fila, ilegal)
            armada = con(fila, base="e" * 40, candidato="f" * 40)
            escribir(fila, armada)
            for ilegal in (con(armada, candidato="a" * 40), con(armada, base="a" * 40),
                           con(armada, candidato=None)):
                with self.assertRaises(sqlite3.IntegrityError):
                    escribir(armada, ilegal)

    def test_cierre_por_juicio_limpia_retenida_desde(self):
        """Pendiente 8: la función que usará U6 y su regla en el ledger."""
        self.hasta(retenida)
        fila, = self.filas()
        self.assertIsNotNone(fila.retenida_desde)
        for motivo in sorted(MOTIVOS_CIERRE):
            cerrada = cerrar_por_juicio(fila, motivo)
            self.assertEqual((cerrada.estado, cerrada.motivo, cerrada.retenida_desde),
                             ("cerrada", motivo, None))
        with self.assertRaises(ValueError):
            cerrar_por_juicio(fila, "otro")
        with self.assertRaises(ValueError):
            cerrar_por_juicio(replace(fila, estado="en-curso"), sorted(MOTIVOS_CIERRE)[0])
        cerrada = cerrar_por_juicio(fila, sorted(MOTIVOS_CIERRE)[0])
        with closing(Ledger()) as l:
            with l.transaccion():
                l.guardar_continuacion(REPO, fila, cerrada)
            vuelta, anterior = l.apertura(REPO, fila.conjunto)
        self.assertEqual((vuelta, anterior), (1, cerrada))

    def test_continuado_sale_de_la_custodia_al_liberarse(self):
        """Pendiente 9: LIBERADO no está en la custodia de ningún consumidor."""
        import archivables
        import archivo_foto
        import operador
        import panel
        for modulo in (archivables, archivo_foto, operador, panel, modulo_ledger):
            self.assertIs(modulo.RESULTADOS_CUSTODIA, RESULTADOS_CUSTODIA)
        self.assertEqual(RESULTADOS_CUSTODIA, {"APARTADO", "CONTINUADO"})
        self.assertNotIn(LIBERADO, RESULTADOS_CUSTODIA)

    def test_clave_del_aviso_por_lote(self):
        """Pendiente 10: dos vueltas repiten el número del intento; la clave usa el lote."""
        claves = {clave_aviso_continuacion(REPO, "c", tren, "retenida") for tren in ("t1", "t2")}
        self.assertEqual(len(claves), 2)
        self.assertEqual(clave_aviso_continuacion(REPO, "c", "t1", "retenida"),
                         clave_aviso_continuacion(REPO, "c", "t1", "retenida"))
        self.assertNotEqual(clave_aviso_continuacion(REPO, "c", "t1", "retenida"),
                            clave_aviso_continuacion(REPO, "c", "t1", "cerrada"))

    def test_resto_de_un_ulp_no_continua(self):
        """Pendiente 11: un Continuar de U1 con un resto de ulp se vuelve retención."""
        self.hasta(apartada)
        fila, = self.filas()
        for resto, esperado in ((2e-13, Retener("presupuesto-de-conjunto-agotado")), (0.0, None)):
            continuar = Continuar("reanudar", 1, "t", "b" * 40, "c" * 40, "h", resto, ())
            with patch.object(continuaciones, "decidir_continuacion", return_value=continuar):
                decision = continuaciones.decidir(fila, None, None, 30.0, "p")
            self.assertEqual(decision, esperado or Retener("presupuesto-de-conjunto-agotado"))
        continuar = Continuar("reanudar", 1, "t", "b" * 40, "c" * 40, "h", 1e-3, ())
        with patch.object(continuaciones, "decidir_continuacion", return_value=continuar):
            self.assertEqual(continuaciones.decidir(fila, None, None, 30.0, "p"), continuar)
        self.assertTrue(sin_saldo(float("nan"), 90.0))
        self.assertTrue(sin_saldo(-1.0, 90.0))
        self.assertFalse(sin_saldo(1e-6, 90.0))

    def test_limite_de_continuaciones(self):
        """Pendiente 6: el límite lo vigila continuaciones_usadas (P1 = 2), no el disparador."""
        from dominio import continuaciones_usadas
        self.hasta(retenida)
        fila, = self.filas()
        self.assertEqual((continuaciones_usadas(fila), fila.motivo), (2, "continuaciones-agotadas"))
        self.assertEqual(len(fila.intentos), 3)


class Guardas(Base):
    """Cuándo el gancho no actúa: cada guarda del carril libre, con su prueba."""

    def control(self, *argv):
        args = activo.cli.parser().parse_args([argv[0], "--repo", REPO, "--motivo", "prueba", *argv[1:]])
        codigo, respuesta = activo.cli.ejecutar(args, ahora=self.ahora + 1)
        self.assertEqual(codigo, 0, respuesta)

    def quieto(self, ticks=4):
        """Ningún tick cambia la fila ni crea un lote."""
        filas, trenes = self.filas(), [t.id for t in self.estado().trenes]
        sin_fila = self.eventos("continuacion-sin-fila")
        for _ in range(ticks):
            self.tick()
            self.assertEqual((self.filas(), [t.id for t in self.estado().trenes]), (filas, trenes))
        # Una fila que espera no deja que su APARTADO se adopte como si no la tuviera.
        self.assertEqual(self.eventos("continuacion-sin-fila"), sin_fila)

    def test_espera_con_pausa_y_no_actua_en_el_tick_de_una_orden(self):
        self.hasta(apartada)
        self.control("pausa")
        self.quieto()
        self.control("pausa", "--levantar")
        # El tick que aplica la orden no lanza: el gancho actúa en el siguiente.
        self.tick()
        self.assertTrue(apartada(self.estado(), self.filas()))
        self.tick()
        self.assertTrue(en_curso(self.estado(), self.filas()))

    def test_no_cierra_en_el_tick_de_una_orden(self):
        """El paso con una orden es del control: el gancho no decide en él, aunque fuera para cerrar."""
        self.hasta(apartada)
        (self.raiz / f"pr-cerrado-{self.miembros[0][0]}").touch()
        self.control("pausa")
        self.quieto(1)
        self.assertIsNotNone(self.estado().pausa)
        self.control("pausa", "--levantar")
        self.quieto(1)
        self.assertIsNone(self.estado().pausa)
        self.hasta(lambda e, f: f[0].estado == "cerrada", maximo=2)
        self.assertEqual(self.filas()[0].motivo, "conjunto-cambiado")

    def test_ci_pendiente_de_un_miembro_espera(self):
        """Un CI del PR que vuelve a correr es incierto: la fila espera y después continúa."""
        self.hasta(apartada)
        (self.raiz / "ci-pendiente").touch()
        self.quieto()
        (self.raiz / "ci-pendiente").unlink()
        self.hasta(en_curso, maximo=3)

    def test_apagar_deja_las_filas_en_espera(self):
        """Al apagar la opción las filas apartada esperan; al encenderla siguen (diseño, «reversible»)."""
        self.hasta(apartada)
        self.ctx.config["continuar_diagnosticos"] = False
        self.quieto()
        self.ctx.config["continuar_diagnosticos"] = True
        self.hasta(en_curso, maximo=3)

    def test_espera_mientras_vive_otro_lote(self):
        """Con un lote vivo el gancho no actúa: ni lanza ni cierra. Sigue cuando todos terminan."""
        self.hasta(apartada)
        self.ctx.config["continuar_diagnosticos"] = False
        self.agregar(4)
        self.hasta(lambda e, f: any(not isinstance(t.fase, Terminal) for t in e.trenes))
        self.ctx.config["continuar_diagnosticos"] = True
        # Un miembro cerrado: con el carril libre, la fila se cerraría en este tick.
        (self.raiz / f"pr-cerrado-{self.miembros[0][0]}").touch()
        filas, vivos = self.filas(), 0
        for _ in range(40):
            self.tick()
            estado = self.estado()
            if all(isinstance(t.fase, Terminal) for t in estado.trenes):
                break
            vivos += 1
            self.assertEqual(self.filas(), filas)
            self.assertEqual(sum(not isinstance(t.fase, Terminal) for t in estado.trenes), 1)
        else:
            self.fail("el lote del PR nuevo no terminó")
        self.assertGreater(vivos, 0)
        self.hasta(lambda e, f: f[0].estado != "apartada", maximo=3)
        self.assertEqual((self.filas()[0].estado, self.filas()[0].motivo), ("cerrada", "conjunto-cambiado"))

    def test_espera_con_una_preparacion_sin_cancelar(self):
        """Un pre-aterrizaje pendiente del lote apartado es asunto de otro tick: la fila espera."""
        import sys
        self.hasta(apartada)
        apartado = self.estado().trenes[-1]
        # Como la de un lote que llegó a promover con pre-aterrizaje: su C no está en main.
        C = self.miembros[0][1]
        registro = {"solicitud": {"id": "previo-u3", "tren": apartado.id, "B": self.remoto(), "C": C},
                    "arbol": self.comando(self.origen, "rev-parse", C + "^{tree}"), "heads": [C],
                    "gancho": {"comando": [sys.executable], "plazo_s": 10}}
        with closing(Ledger()) as l, l.transaccion():
            l.db.execute("INSERT INTO pre_aterrizajes VALUES (?, ?, ?, 1)",
                         ("previo-u3", REPO, json.dumps(registro)))
        acciones = []

        def invocar(config, solicitud, accion):
            acciones.append(accion)
            return "fallo"
        with patch("preaterrizaje.invocar", side_effect=invocar):
            self.quieto()
        self.assertIn("cancelar", acciones)
        with patch("preaterrizaje.invocar", return_value="cancelado"):
            self.hasta(en_curso, maximo=3)
        with closing(Ledger()) as l:
            self.assertFalse(l.db.execute("SELECT 1 FROM pre_aterrizajes WHERE pendiente").fetchone())

    def test_continuacion_que_no_paga_una_repeticion_se_retiene(self):
        """El dominio no lanza un intento sin nada que pedir; el tick retiene con su motivo y no deja pausa."""
        self.hasta(apartada)
        trenes = [t.id for t in self.estado().trenes]
        real = continuaciones.decidir_continuacion

        def decidir(*args, **kwargs):
            # Como un saldo del conjunto de 5 s: más que un ulp, menos que una repetición (20 s).
            decision = real(*args, **kwargs)
            return replace(decision, presupuesto_s=5.0) if isinstance(decision, Continuar) else decision
        with patch.object(continuaciones, "decidir_continuacion", decidir):
            self.hasta(retenida, maximo=3)
        fila, = self.filas()
        self.assertEqual((fila.motivo, len(fila.intentos)), ("presupuesto-de-conjunto-agotado", 1))
        estado = self.estado()
        self.assertEqual(([t.id for t in estado.trenes], estado.pausa), (trenes, None))

    def leer_miembros(self, error=None, **cambio):
        """Sólo la lectura de los miembros de un lote terminal, la del gancho, falla o cambia."""
        real = self.ctx.observador.refrescar

        def refrescar(foto, ahora):
            if foto.trenes:
                return real(foto, ahora)
            if error is not None:
                raise error
            return replace(real(foto, ahora), **cambio)
        return patch.object(self.ctx.observador, "refrescar", side_effect=refrescar)

    def test_lectura_incierta_espera(self):
        self.hasta(apartada)
        with self.leer_miembros(lectura_incierta=True):
            self.quieto(ticks=2)
        self.hasta(en_curso, maximo=3)

    def test_lectura_sobre_otro_main_espera(self):
        """Main se movió entre la observación del tick y la de los miembros: no se juzga con dos bases."""
        self.hasta(apartada)
        with self.leer_miembros(base="0" * 40):
            self.quieto(ticks=2)
        self.hasta(en_curso, maximo=3)

    def test_un_limite_de_github_en_la_lectura_sube_al_tick(self):
        from observador import LimiteGitHub
        self.hasta(apartada)
        filas = self.filas()
        with self.leer_miembros(LimiteGitHub("core", self.ahora + 3600)):
            self.ahora += 10
            with self.assertRaises(LimiteGitHub):
                self.ctx.tick(self.ahora)
        self.assertEqual(self.filas(), filas)
        self.hasta(en_curso, maximo=3)

    def test_una_lectura_fallida_espera(self):
        self.hasta(apartada)
        with self.leer_miembros(OSError("red")):
            self.quieto(ticks=2)
        self.hasta(en_curso, maximo=3)

    def test_decide_primero_la_fila_mas_antigua(self):
        """P7: con dos filas apartadas decide la de miembros más antiguos, no la primera escrita."""
        self.hasta(apartada)
        real, = self.filas()
        otra = replace(real, conjunto="c" * 64, antiguedad=real.antiguedad - 1,
                       intentos=(replace(real.intentos[0], tren="lote-de-otro-conjunto"),))
        self.ajenas.add((otra.conjunto, otra.vuelta))
        with closing(Ledger()) as l, l.transaccion():
            l.guardar_continuacion(REPO, None, otra)
        self.tick()
        filas = {f.conjunto: f for f in self.filas()}
        # Su lote no está en el ledger: se retiene, y la del lote real espera su turno.
        self.assertEqual((filas[otra.conjunto].estado, filas[otra.conjunto].motivo),
                         ("retenida", "candidato-no-verificable"))
        self.assertEqual(filas[real.conjunto], real)
        self.tick()
        self.assertEqual({f.conjunto: f.estado for f in self.filas()}[real.conjunto], "en-curso")

    def test_cabeza_fifo_mas_antigua_gana_y_la_fila_no_se_escribe(self):
        """P7 en el paso: si la cabeza FIFO es más antigua arma su lote, y la fila sigue apartada."""
        self.hasta(apartada)
        filas = self.filas()
        real = continuaciones.preparar

        def preparar(*args, **kwargs):
            # Como un conjunto más nuevo que el PR que acaba de entrar.
            accion = real(*args, **kwargs)
            if accion is not None and accion.lanzamiento is not None:
                accion = replace(accion, lanzamiento=replace(accion.lanzamiento, antiguedad=float("inf")))
            return accion
        self.agregar(4)
        with patch.object(continuaciones, "preparar", preparar):
            self.tick()
        vivo, = [t for t in self.estado().trenes if not isinstance(t.fase, Terminal)]
        self.assertEqual(len(vivo.recibos), 1)
        self.assertEqual(self.filas(), filas)

    def test_cabeza_fifo_de_varias_entradas_compite_por_la_mas_antigua(self):
        """MR06 (FA-02 de A, ronda 2): P7 compara con la entrada más antigua de la cabeza, no con la más nueva."""
        self.hasta(apartada)
        filas = self.filas()
        recibos = {clave("entrega", REPO, pr, self.agregar(pr)): admitida for pr, admitida in ((4, 4.0), (5, 6.0))}
        real_paso, real_preparar = operativo.paso, continuaciones.preparar

        def paso(estado, observacion):
            # Una cabeza de dos entradas admitidas en ticks distintos, como las que esperan tras otro lote.
            return real_paso(replace(estado, entradas=tuple(
                replace(e, admitida=recibos[e.entrega.recibo]) if e.entrega.recibo in recibos else e
                for e in estado.entradas)), observacion)

        def preparar(*args, **kwargs):
            # Una continuación más nueva que la cabeza y más vieja que su última entrada.
            accion = real_preparar(*args, **kwargs)
            if accion is not None and accion.lanzamiento is not None:
                accion = replace(accion, lanzamiento=replace(accion.lanzamiento, antiguedad=5.0))
            return accion
        with patch.object(operativo, "paso", paso), patch.object(continuaciones, "preparar", preparar):
            self.tick()
        vivo, = [t for t in self.estado().trenes if not isinstance(t.fase, Terminal)]
        self.assertEqual(set(vivo.recibos), set(recibos))
        self.assertEqual(sorted(e.admitida for e in self.estado().entradas if e.entrega.recibo in recibos),
                         [4.0, 6.0])
        self.assertEqual(self.filas(), filas)

    def test_miembro_cerrado_deshace_el_conjunto(self):
        """Un PR del conjunto cerrado sin merge: la fila se cierra y la custodia vuelve a la cola."""
        self.hasta(apartada)
        (self.raiz / f"pr-cerrado-{self.miembros[0][0]}").touch()
        self.hasta(lambda e, f: f[0].estado == "cerrada", maximo=5)
        fila, = self.filas()
        self.assertEqual(fila.motivo, "conjunto-cambiado")
        estado = self.estado()
        self.assertEqual(estado.trenes[0].fase.resultado, LIBERADO)
        self.assertEqual(apartados(estado), ())
        # Los miembros vuelven a la cola, sin lote.
        self.assertEqual([e for e in estado.entradas if e.tren == estado.trenes[0].id], [])

    def test_continuar_lote_exige_la_custodia_y_la_base(self):
        """El lote se continúa sólo con la custodia entera del APARTADO y sobre la base de la decisión."""
        import operativo
        from dominio import paso
        self.hasta(apartada)
        capturas = []
        real = operativo.continuar_lote

        def continuar_lote(*args):
            capturas.append(args)
            return real(*args)
        with patch.object(operativo, "continuar_lote", continuar_lote):
            self.hasta(en_curso, maximo=3)
        estado, observacion, lanzamiento = capturas[-1]
        miembros = [e for e in estado.entradas if e.tren == lanzamiento.apartado]
        self.assertGreater(len(miembros), 1)
        self.assertIsNotNone(real(estado, observacion, lanzamiento)[0])
        for entradas in (tuple(e for e in estado.entradas if e is not miembros[0]),
                         tuple(replace(e, tren=None) if e is miembros[0] else e for e in estado.entradas)):
            self.assertEqual(real(replace(estado, entradas=entradas), observacion, lanzamiento),
                             (None, "candidato-no-verificable"))
        nuevo, _ = paso(estado, observacion)
        self.assertIn(lanzamiento.decision.tren, {t.id for t in nuevo.trenes})
        otro, _ = paso(estado, replace(observacion, base="0" * 40))
        self.assertNotIn(lanzamiento.decision.tren, {t.id for t in otro.trenes})

    def test_el_seguimiento_parte_de_lo_guardado(self):
        """Un tick con orden da dos pasos: el segundo compara con la fila que guardó el primero."""
        self.hasta(en_curso)
        fila, = self.filas()
        estado = self.estado()
        seguimiento = continuaciones.Seguimiento([fila], (), False)
        ultimo = fila.intentos[-1]
        nueva = replace(fila, intentos=fila.intentos[:-1] + (replace(ultimo, gastado_s=ultimo.gastado_s + 1),))
        seguimiento.guardado(estado, (fila, nueva))
        self.assertEqual((seguimiento.fila, seguimiento.trenes), (nueva, estado.trenes))
        seguimiento.guardado(estado, None)
        self.assertEqual(seguimiento.fila, nueva)
        seguimiento.guardado(estado, (nueva, replace(nueva, estado="retenida")))
        self.assertIsNone(seguimiento.fila)

    def sin_su_paso(self, hecho, antes=lambda: None):
        """hecho() con un Seguimiento que no cierra: el lote de la fila en curso termina sin su paso."""
        self.hasta(en_curso)
        antes()
        fila, = self.filas()
        with patch.object(continuaciones.Seguimiento, "paso", lambda self_, nuevo, obs, previo=None: (nuevo, None)):
            hecho()
            for _ in range(40):
                if isinstance({t.id: t for t in self.estado().trenes}[fila.intentos[-1].tren].fase, Terminal):
                    break
                self.ahora += 10
                self.ctx.tick(self.ahora)
            else:
                self.fail("el lote no terminó")
        self.assertEqual(self.filas()[0].estado, "en-curso")
        return fila

    def test_no_reconcilia_en_el_tick_de_una_orden(self):
        """El tick que aplica una orden es del control: el gancho espera al siguiente (E10)."""
        fila = self.sin_su_paso(lambda: None)

        def crudo():
            # Sin invariantes: la fila en curso de un lote terminado es el estado que se reconcilia.
            self.ahora += 10
            self.ctx.tick(self.ahora)
        self.control("pausa")
        crudo()
        self.assertIsNotNone(self.estado().pausa)
        self.assertEqual((self.filas(), self.eventos(continuaciones.EVENTO_RECONCILIADA)), ([fila], []))
        self.control("pausa", "--levantar")
        crudo()
        self.assertEqual(self.eventos(continuaciones.EVENTO_RECONCILIADA), [])
        self.tick()
        evento, = self.eventos(continuaciones.EVENTO_RECONCILIADA)
        self.assertEqual(evento["tren"], fila.intentos[-1].tren)

    def forzar(self, hecho, antes=lambda: None):
        fila = self.sin_su_paso(hecho, antes)
        self.tick()
        evento, = self.eventos(continuaciones.EVENTO_RECONCILIADA)
        nueva, = self.filas()
        return fila.intentos[-1], evento, nueva.intentos[len(fila.intentos) - 1]

    def test_reconcilia_el_intento_de_un_lote_apartado_sin_su_paso(self):
        intento, evento, cerrado = self.forzar(lambda: None)
        self.assertEqual((evento["tren"], evento["fin"], cerrado.fin), (intento.tren, "apartado", "apartado"))
        self.assertEqual((evento["gastado_s"], cerrado.gastado_s), (20.0, 20.0))
        self.hasta(retenida)

    def test_reconcilia_un_lote_cancelado_cobrando_lo_concedido(self):
        """Un lote cerrado sin su paso se cobra por lo concedido, nunca por menos."""
        from test_juicio import JuicioTests

        def pausar():
            # Como en §4.5 escenario 3: main se mueve y el diagnóstico queda en pausa para juicio.
            self.avanzar_main()
            self.hasta(lambda e, f: e.pausa is not None)

        def abortar():
            lote = next(t for t in self.estado().trenes if not isinstance(t.fase, Terminal))
            codigo, salida = JuicioTests.cli(self, "juicio", "--decision", "abortar", "--motivo", "prueba",
                                             "--tren", lote.id, ahora=self.ahora + 1)
            self.assertEqual(codigo, 0, salida)
        intento, evento, cerrado = self.forzar(abortar, pausar)
        self.assertEqual((evento["fin"], cerrado.fin, cerrado.clase_fin), ("cancelado", "cancelado", "infraestructura"))
        self.assertEqual(cerrado.gastado_s, max(intento.gastado_s, intento.presupuesto_s))
        self.assertEqual(cerrado.gastado_s, 30.0)


class Vigencia(unittest.TestCase):
    def test_una_negativa_incompleta_es_cierta(self):
        """El observador marca incompleta la vista de un PR cerrado, movido o con otra base; lo leído vale."""
        from dominio import VistaPR
        entrada = SimpleNamespace(entrega=SimpleNamespace(pr=7, head="h"))
        lectura = SimpleNamespace(lectura_incierta=False, base="b")
        casos = ((VistaPR(7, "h"), True), (VistaPR(7, "h", completa=False), continuaciones.INCIERTO),
                 (None, continuaciones.INCIERTO), (VistaPR(7, "otro", completa=False), False),
                 (VistaPR(7, "h", abierto=False, completa=False), False),
                 (VistaPR(7, "h", base="otra", completa=False), False))
        for vista, esperado in casos:
            with self.subTest(vista=vista):
                self.assertEqual(continuaciones._miembro_vigente(entrada, vista, lectura, "b"), esperado)
        for cambio in ({"lectura_incierta": True}, {"base": "otra"}):
            self.assertEqual(continuaciones._miembro_vigente(entrada, VistaPR(7, "otro"),
                                                             SimpleNamespace(**{**vars(lectura), **cambio}), "b"),
                             continuaciones.INCIERTO)

    def test_apto_en_otra_base_espera(self):
        """FA-01: sólo un APTO vigente salvo por la base espera; el NO APTO o la falta de APTO retiran.

        C-U3-2: esa espera tiene su valor, distinto de INCIERTO: no impide retener lo agotado.
        """
        from dominio import VistaPR
        observacion = SimpleNamespace(excluir_alto_riesgo=True)
        lista = dict(apto=True, hallazgos=0, dirigida=True, ci="verde", conflicto=False)
        casos = ((VistaPR(7, "h", **lista), True), (VistaPR(7, "h"), False),
                 (VistaPR(7, "h", apto_en_otra_base=True), continuaciones.APTO_EN_OTRA_BASE),
                 (VistaPR(7, "h", **{**lista, "hallazgos": 2}), False),
                 (VistaPR(7, "h", **{**lista, "ci": "pendiente"}), continuaciones.INCIERTO),
                 (VistaPR(7, "h", **{**lista, "ci": "rojo"}), False))
        for vista, esperado in casos:
            with self.subTest(vista=vista):
                self.assertEqual(continuaciones._miembro_autorizado(vista, observacion), esperado)

    def test_gana_la_lectura_mas_fuerte(self):
        """S21 (FB-03 de B, ronda 2) y C-U3-2: False > INCIERTO > APTO_EN_OTRA_BASE > True."""
        from itertools import permutations
        otra, incierto = continuaciones.APTO_EN_OTRA_BASE, continuaciones.INCIERTO
        for lecturas, esperado in (((True, True), True), ((True, otra), otra), ((otra, incierto), incierto),
                                   ((incierto, False), False), ((otra, incierto, False, True), False), ((), True)):
            for orden in permutations(lecturas):
                with self.subTest(orden=orden):
                    self.assertEqual(continuaciones._combinar(iter(orden)), esperado)

    def test_la_marca_no_cambia_los_bytes(self):
        from dominio import VistaPR, datos
        self.assertNotIn("apto_en_otra_base", datos(VistaPR(7, "h")))
        self.assertIs(datos(VistaPR(7, "h", apto_en_otra_base=True))["apto_en_otra_base"], True)


class Orden(unittest.TestCase):
    """P7 en preparar, con dobles: qué fila o APARTADO decide primero."""

    def preparar(self, filas, trenes, leer):
        ledger = SimpleNamespace(sin_fila=lambda repo: set())
        estado = SimpleNamespace(trenes=tuple(trenes), costo_suite_sana_s=60)
        observacion = SimpleNamespace(ahora=1.0, base="b" * 40)
        return continuaciones.preparar(ledger, REPO, estado, observacion, filas,
                                       {"costo_suite_sana_s": 60}, None, None, False, leer)

    @staticmethod
    def apartado(ident, *entradas):
        miembros = tuple(SimpleNamespace(recibida=r, admitida=a) for r, a in entradas)
        return SimpleNamespace(id=ident, fase=Terminal("APARTADO", SimpleNamespace(entradas=miembros)))

    @staticmethod
    def fila(antiguedad, tren):
        return SimpleNamespace(estado="apartada", antiguedad=antiguedad, intentos=(SimpleNamespace(tren=tren),))

    def test_un_apartado_sin_fila_compite_con_su_entrega_mas_antigua(self):
        """FA-09 (RA08): la antigüedad de un APARTADO sin fila es la de su entrega más antigua."""
        sin_fila = self.apartado("sin-fila", (5, 10), (6, 100), (70, None))
        self.assertEqual(continuaciones.antiguedad_de(sin_fila.fase.expediente), 10)
        accion = self.preparar([self.fila(50, "otro")], [sin_fila], leer=None)
        self.assertEqual(accion.apertura, (sin_fila.fase.expediente, False))

    def test_autorizaciones_ilegibles_detienen_todo_el_gancho(self):
        """MR16 (ronda 2 de A): unas autorizaciones ilegibles valen para todas las filas, no sólo para la que se lee.

        Una lectura fallida sólo salta su fila (FA-04); la configuración ilegible
        tampoco deja abrir la fila de un APARTADO más joven.
        """
        vieja, joven = self.apartado("a-vieja", (1, 1)), self.apartado("a-joven", (2, 2))
        for error in (ValueError("ventana"), TypeError("lista")):
            with self.subTest(error=type(error).__name__), \
                    patch.object(continuaciones, "previa", side_effect=error) as previa:
                self.assertIsNone(self.preparar([self.fila(1, "a-vieja")], [vieja, joven], lambda exp: "lectura"))
                previa.assert_called_once()

    def test_una_fila_que_no_se_lee_no_detiene_a_las_demas(self):
        """FA-04: la lectura de la más antigua falla siempre; la siguiente decide."""
        vieja, joven = self.apartado("a-vieja", (1, 1)), self.apartado("a-joven", (2, 2))
        decision = Continuar("reanudar", 1, "lote-nuevo", "b" * 40, "c" * 40, "h", 10.0, ())

        def leer(exp):
            if exp is vieja.fase.expediente:
                raise continuaciones.LecturaFallida("siempre")
            return "lectura"
        with patch.object(continuaciones, "previa", return_value="previa") as previa, \
                patch.object(continuaciones, "decidir", return_value=decision):
            accion = self.preparar([self.fila(1, "a-vieja"), self.fila(2, "a-joven")], [vieja, joven], leer)
        self.assertEqual((accion.lanzamiento.apartado, accion.lanzamiento.antiguedad), ("a-joven", 2))
        self.assertEqual(previa.call_count, 1)
        # Sin otra fila, la que no se lee espera: no se retiene ni se cierra.
        with patch.object(continuaciones, "previa") as previa:
            self.assertIsNone(self.preparar([self.fila(1, "a-vieja")], [vieja], leer))
        previa.assert_not_called()

    def test_una_fila_que_espera_no_detiene_a_las_demas(self):
        """FA-03 de la ronda 3 de U3 (MX18, MX19): la más antigua espera; la siguiente decide (P7).

        Espera por un APTO de la base anterior o por una lectura incierta: en los
        dos casos su decisión es None y el gancho pasa a la fila siguiente.
        """
        vieja, joven = self.apartado("a-vieja", (1, 1)), self.apartado("a-joven", (2, 2))
        decision = Continuar("reanudar", 1, "lote-nuevo", "b" * 40, "c" * 40, "h", 10.0, ())

        def decidir(fila, exp, lectura, *args):
            return decision if lectura.autorizado is True else None
        for espera in (APTO_EN_OTRA_BASE, INCIERTO):
            previas = {id(vieja.fase.expediente): SimpleNamespace(autorizado=espera),
                       id(joven.fase.expediente): SimpleNamespace(autorizado=True)}
            with self.subTest(espera=espera), \
                    patch.object(continuaciones, "previa", lambda exp, *a: previas[id(exp)]), \
                    patch.object(continuaciones, "decidir", decidir):
                accion = self.preparar([self.fila(1, "a-vieja"), self.fila(2, "a-joven")], [vieja, joven],
                                       lambda exp: "lectura")
                self.assertEqual((accion.lanzamiento.apartado, accion.lanzamiento.antiguedad), ("a-joven", 2))
                # Sola, la que espera no hace nada.
                self.assertIsNone(self.preparar([self.fila(1, "a-vieja")], [vieja], lambda exp: "lectura"))


class Subida(Base):
    def subir(self, recuperacion):
        self.ctx.config.update(continuar_diagnosticos=False, recuperar_main=recuperacion)
        self.hasta(lambda e, f: bool(e.trenes) and isinstance(e.trenes[0].fase, Terminal))
        with closing(Ledger()) as l:
            self.assertEqual(version(l.db), 34 if recuperacion else 24)
            self.assertFalse(l.existe_tabla("continuaciones"))
        apartado, = self.estado().trenes
        self.ctx.config["continuar_diagnosticos"] = True
        self.tick()
        with closing(Ledger()) as l:
            self.assertEqual(version(l.db), 54 if recuperacion else 44)
        fila, = self.filas()
        self.assertEqual((fila.estado, fila.intentos[0].tren), ("apartada", apartado.id))
        self.hasta(retenida)

    def test_primer_tick_sobre_24(self):
        self.subir(False)

    def test_primer_tick_sobre_34(self):
        self.subir(True)


class Cobro(unittest.TestCase):
    """FB-03 y FA-03: lo que cobra el intento que cierra sin expediente (Certificado, DEVUELTO, cancelado).

    La fixture del tick no saca un lote de Diagnosticando sin apartarlo; estas
    van sobre el dominio con los ayudantes de test_continuaciones.
    """

    def setUp(self):
        import test_continuaciones as u1
        from dominio import Observacion, aplicar_continuacion, decidir_continuacion, sembrar_reanudacion
        self.u1 = u1
        fila, exp = u1.apartado()
        c = exp.tren.fase.candidato
        decision = decidir_continuacion(fila, exp, u1.previa(c.B), u1.PRESUPUESTO)
        self.assertEqual(decision.modo, "reanudar")
        self.fila = aplicar_continuacion(fila, decision, 5.0)
        self.lote, self.recibos = decision.tren, exp.tren.recibos
        self.sembrada = sembrar_reanudacion(exp, decision, False)
        self.e1 = u1.evidencia(c, u1.fallo(2), costo=30.0)
        self.e2 = u1.evidencia(c, u1.fallo(3), costo=40.0)

        def llegada(e, **kw):
            valores = dict(ahora=1.0, base=c.B, prs=(), tren_id=self.lote,
                           reproduccion_id=e.solicitud.id, suite_intento=0, repeticion=e.resultado)
            valores.update(kw)
            return Observacion(**valores)
        self.llegada = llegada

    def estado(self, fase):
        from dominio import Estado, Tren
        return Estado(self.u1.REPO, trenes=(Tren(self.lote, self.recibos, fase),))

    def test_cobra_la_repeticion_que_consume_el_paso_que_cierra(self):
        from dominio import Certificado
        fase = replace(self.sembrada, evidencias=self.sembrada.evidencias + (self.e1,),
                       pendiente=self.e2.solicitud)
        self.assertEqual(self.sembrada.heredadas, 1)
        self.assertEqual(continuaciones.gasto_al_cerrar(fase, self.llegada(self.e2), self.lote), 70.0)
        # Sólo la repetición pendiente de ese lote, en ese intento de la suite y sin espera.
        for otra in (self.llegada(self.e2, tren_id="otro"), self.llegada(self.e1),
                     self.llegada(self.e2, suite_intento=1), self.llegada(self.e2, repeticion=None)):
            self.assertEqual(continuaciones.gasto_al_cerrar(fase, otra, self.lote), 30.0)
        self.assertEqual(continuaciones.gasto_al_cerrar(replace(fase, esperar_hasta=9.0),
                                                        self.llegada(self.e2), self.lote), 30.0)
        self.assertEqual(continuaciones.gasto_al_cerrar(Certificado("c", "a", "s", "verde"),
                                                        self.llegada(self.e2), self.lote), 0.0)

    def test_al_vencer_cobra_desde_lo_que_junto_el_tick(self):
        """El tick avanzó el lote sin guardarlo: el paso cobra desde ahí y con la llegada que cierra."""
        from dominio import Terminal
        inicio = replace(self.sembrada, pendiente=self.e1.solicitud)
        juntado = replace(self.sembrada, evidencias=self.sembrada.evidencias + (self.e1,),
                          pendiente=self.e2.solicitud)
        nuevo = self.estado(Terminal("DEVUELTO"))

        def cierre(previo):
            seguimiento = continuaciones.Seguimiento([self.fila], self.estado(inicio).trenes, False)
            _, (anterior, nueva) = seguimiento.paso(nuevo, self.llegada(self.e1), previo)
            self.assertEqual(anterior, self.fila)
            ultimo = nueva.intentos[-1]
            self.assertEqual((nueva.estado, ultimo.fin, ultimo.clase_fin), ("cerrada", "devuelto", "producto"))
            return ultimo.gastado_s
        # Sin previo cobra sólo la repetición de la observación del tick: 30 de 70.
        self.assertEqual(cierre(None), 30.0)
        self.assertEqual(cierre((self.estado(juntado), self.llegada(self.e2))), 70.0)


class AptoEnOtraBase(unittest.TestCase):
    """C-U3-2 (FA-01 de A, FB-01 de B, ronda 2): el APTO de la base anterior no impide retener lo agotado."""

    def setUp(self):
        import test_continuaciones as u1
        self.u1 = u1

    def decisiones(self, fila, exp, base, **kw):
        """(decidir_continuacion, continuaciones.decidir) con el APTO en la base anterior."""
        from dominio import APTO_EN_OTRA_BASE, decidir_continuacion
        previa = self.u1.previa(base, autorizado=APTO_EN_OTRA_BASE, **kw)
        return (self.u1.resultado(decidir_continuacion(fila, exp, previa, self.u1.PRESUPUESTO)),
                self.u1.resultado(continuaciones.decidir(fila, exp, previa, self.u1.PRESUPUESTO, None)))

    def test_lo_agotado_se_retiene(self):
        from dominio import aplicar_continuacion, decidir_continuacion
        u1 = self.u1
        fila, exp = u1.apartado()
        d = decidir_continuacion(fila, exp, u1.previa("e" * 40), u1.PRESUPUESTO)
        persistente, pexp = u1.reapartar(aplicar_continuacion(fila, d, 1.0), exp, d)
        d2 = decidir_continuacion(fila, exp, u1.previa("b" * 40), u1.PRESUPUESTO)
        uno, uexp = u1.reapartar(aplicar_continuacion(fila, d2, 1.0), exp, d2, fallos=(u1.fallo(2),))
        d3 = decidir_continuacion(uno, uexp, u1.previa("f" * 40), u1.PRESUPUESTO)
        limite, lexp = u1.reapartar(aplicar_continuacion(uno, d3, 2.0), uexp, d3, fallos=(u1.fallo(3),))
        casos = ((persistente, pexp, "f" * 40, "fallo-persistente"),
                 (limite, lexp, "9" * 40, "continuaciones-agotadas"),
                 (u1.con_gasto(fila, fila.tope_s), exp, "e" * 40, "presupuesto-de-conjunto-agotado"))
        for agotada, aexp, base, motivo in casos:
            with self.subTest(motivo=motivo):
                self.assertEqual(self.decisiones(agotada, aexp, base), (("Retener", motivo),) * 2)
                # El conjunto cambiado cierra igual; una lectura incierta del conjunto espera.
                self.assertEqual(self.decisiones(agotada, aexp, base, conjunto_vigente=False),
                                 (("Cerrar", "conjunto-cambiado"),) * 2)
                self.assertEqual(self.decisiones(agotada, aexp, base, conjunto_vigente=u1.INCIERTO),
                                 (None, None))

    def test_sin_nada_agotado_espera(self):
        from dominio import decidir_continuacion
        u1 = self.u1
        fila, exp = u1.apartado()
        for base in (exp.tren.fase.candidato.B, "e" * 40):
            with self.subTest(base=base):
                self.assertEqual(self.decisiones(fila, exp, base), (None, None))
                # Con el APTO al día, la misma fila continúa.
                self.assertIn(u1.resultado(decidir_continuacion(fila, exp, u1.previa(base), u1.PRESUPUESTO)),
                              ("reanudar", "rearmar"))
        # Tampoco retiene por lo que sólo se sabría con el APTO al día: sin información nueva espera.
        d = decidir_continuacion(fila, exp, u1.previa("e" * 40), u1.PRESUPUESTO)
        sabida = replace(fila, huellas=fila.huellas + (d.huella,))
        self.assertEqual(u1.resultado(decidir_continuacion(sabida, exp, u1.previa("e" * 40), u1.PRESUPUESTO)),
                         ("Retener", "sin-informacion-nueva"))
        self.assertEqual(self.decisiones(sabida, exp, "e" * 40), (None, None))

    def test_un_resto_de_ulp_del_tope_es_tope_agotado(self):
        """Pendiente 11 con el APTO en la base anterior: el resto de un ulp retiene igual."""
        u1 = self.u1
        fila, exp = u1.apartado()
        resto = u1.con_gasto(fila, fila.tope_s * (1 - 1e-12))
        self.assertGreater(resto.tope_s - resto.gastado_s, 0)
        self.assertEqual(self.decisiones(resto, exp, "e" * 40),
                         (None, ("Retener", "presupuesto-de-conjunto-agotado")))

    def test_solo_la_autorizacion_lo_admite(self):
        from dominio import APTO_EN_OTRA_BASE
        with self.assertRaises(ValueError):
            self.u1.previa("e" * 40, conjunto_vigente=APTO_EN_OTRA_BASE)
        self.assertEqual(self.u1.previa("e" * 40, autorizado=APTO_EN_OTRA_BASE).autorizado, APTO_EN_OTRA_BASE)


class RestoDeUlp(unittest.TestCase):
    """FA-02 de la ronda 3 de U3 (= FB-01): un resto de ulp del tope se decide como el tope exacto.

    El dominio puro sigue viendo el resto como saldo; continuaciones.decidir lo
    lleva a 0 y deja que decidir_continuacion aplique su orden.
    """

    def setUp(self):
        import test_continuaciones as u1
        self.u1 = u1
        self.fila, self.exp = u1.apartado()
        self.base = self.exp.tren.fase.candidato.B
        self.resto = u1.con_gasto(self.fila, self.fila.tope_s * (1 - 1e-12))
        self.exacto = u1.con_gasto(self.fila, self.fila.tope_s)
        self.assertGreater(self.resto.tope_s - self.resto.gastado_s, 0)

    def decisiones(self, fila, **kw):
        """(decidir_continuacion, continuaciones.decidir) con la previa de kw."""
        from dominio import decidir_continuacion
        u1, previa = self.u1, self.u1.previa(self.base, **kw)
        return (u1.resultado(decidir_continuacion(fila, self.exp, previa, u1.PRESUPUESTO)),
                u1.resultado(continuaciones.decidir(fila, self.exp, previa, u1.PRESUPUESTO, None)))

    def test_sin_apto_retiene_por_tope_agotado(self):
        agotado = ("Retener", "presupuesto-de-conjunto-agotado")
        self.assertEqual(self.decisiones(self.exacto, autorizado=False), (agotado, agotado))
        # El dominio puro llega a la autorización con el resto; decidir no.
        self.assertEqual(self.decisiones(self.resto, autorizado=False),
                         (("Cerrar", "autorizacion-retirada"), agotado))

    def test_el_resto_sigue_el_orden_del_tope_exacto(self):
        """Conjunto cambiado cierra; incierto espera antes de lo agotado (MA30); lo demás retiene."""
        u1 = self.u1
        casos = (dict(conjunto_vigente=False), dict(conjunto_vigente=False, autorizado=False),
                 dict(conjunto_vigente=u1.INCIERTO, autorizado=False),
                 dict(conjunto_vigente=u1.INCIERTO), dict(), dict(ventana=True))
        for kw in casos:
            with self.subTest(**{k: str(v) for k, v in kw.items()}):
                self.assertEqual(self.decisiones(self.resto, **kw)[1], self.decisiones(self.exacto, **kw)[1])
        self.assertEqual(self.decisiones(self.resto, conjunto_vigente=False)[1], ("Cerrar", "conjunto-cambiado"))
        self.assertIsNone(self.decisiones(self.resto, conjunto_vigente=u1.INCIERTO, autorizado=False)[1])

    def test_autorizacion_incierta_espera(self):
        """FA-01 de la ronda 3 de U3 (MX07): con el resto de ulp y la autorización incierta, la fila espera.

        Sólo un APTO de la base anterior se mira como al día; una lectura
        incierta no, aunque con ella al día el tope estaría agotado.
        """
        u1 = self.u1
        for fila in (self.resto, self.exacto):
            with self.subTest(gastado=fila.gastado_s):
                self.assertEqual(self.decisiones(fila, autorizado=INCIERTO), (None, None))
                agotado = ("Retener", "presupuesto-de-conjunto-agotado")
                self.assertEqual(self.decisiones(fila, autorizado=APTO_EN_OTRA_BASE)[1], agotado)

        # Un presupuesto de política de un ulp, con saldo de sobra: igual.
        def diminuto(**kw):
            previa = u1.previa(self.base, **kw)
            return u1.resultado(continuaciones.decidir(self.fila, self.exp, previa, 1e-12, None))
        self.assertIsNone(diminuto(autorizado=INCIERTO))
        self.assertEqual(diminuto(), ("Retener", "presupuesto-de-conjunto-agotado"))
        self.assertEqual(diminuto(autorizado=APTO_EN_OTRA_BASE), ("Retener", "presupuesto-de-conjunto-agotado"))

    def test_con_saldo_no_cambia(self):
        """Un saldo de verdad, por chico que sea, no es un resto: decide el dominio tal cual."""
        u1 = self.u1
        chico = u1.con_gasto(self.fila, self.fila.tope_s - 1e-3)
        for kw in (dict(autorizado=False), dict(), dict(conjunto_vigente=u1.INCIERTO)):
            with self.subTest(**{k: str(v) for k, v in kw.items()}):
                pura, decidida = self.decisiones(chico, **kw)
                self.assertEqual(decidida, pura)

    def test_con_el_apto_viejo_solo_se_toma_el_tope_agotado(self):
        """De la segunda decisión, la del APTO al día, sólo vale la retención por tope agotado."""
        from dominio import APTO_EN_OTRA_BASE, Cerrar
        u1 = self.u1
        previa = u1.previa(self.base, autorizado=APTO_EN_OTRA_BASE)
        agotado = Retener("presupuesto-de-conjunto-agotado")
        for segunda, esperada in ((agotado, agotado), (Retener("sin-informacion-nueva"), None),
                                  (Cerrar("conjunto-cambiado"), None), (None, None)):
            with self.subTest(segunda=segunda), \
                    patch.object(continuaciones, "decidir_continuacion", side_effect=[None, segunda]) as decidir:
                self.assertEqual(continuaciones.decidir(self.fila, self.exp, previa, u1.PRESUPUESTO, None), esperada)
                self.assertIs(decidir.call_args_list[1].args[2].autorizado, True)


class Previa(unittest.TestCase):
    """FB-02: la previa del gancho con dobles de git y adaptador, sobre un expediente de U1."""

    def setUp(self):
        import test_continuaciones as u1
        from dominio import Observacion
        self.u1 = u1
        _, self.exp = u1.apartado()
        self.base = self.exp.tren.fase.candidato.B
        self.lectura = Observacion(ahora=1.0, base=self.base, prs=())
        self.git = SimpleNamespace(verificar=lambda *a: None)

    def previa(self, exp=None, config=None, integro=True):
        with patch.object(continuaciones, "integro", lambda suite, sha: integro):
            return continuaciones.previa(exp or self.exp, self.base, self.lectura, config or {},
                                         self.git, SimpleNamespace())

    def test_una_ventana_del_head_detiene_la_continuacion(self):
        """Un head con ventana de preaterrizaje es del control, como en la cola (§2.2)."""
        self.assertFalse(self.previa().ventana)
        head = self.exp.entradas[1].entrega.head
        ventana = {"inicio": "2026-12-20T00:00:00Z", "fin": "2026-12-21T00:00:00Z"}
        self.assertTrue(self.previa(config={"heads_autorizados": [{"head": head, "ventana": ventana}]}).ventana)
        self.assertFalse(self.previa(config={"heads_autorizados": [head]}).ventana)

    def vistas(self, *cambios):
        """Una vista por miembro del expediente, con cambios[i] aplicados al i-ésimo (None: sin vista)."""
        from dominio import VistaPR, Observacion
        vistas = []
        for entrada, cambio in zip(self.exp.entradas, cambios):
            if cambio is not None:
                e = entrada.entrega
                vistas.append(replace(VistaPR(e.pr, e.head, recibo=e.recibo), **cambio))
        self.lectura = Observacion(ahora=1.0, base=self.base, prs=tuple(vistas))

    def test_un_miembro_cambiado_cierra_aunque_otro_sea_incierto(self):
        """S21 (FB-03 de B, ronda 2): un head movido junto a una lectura incierta cierra, no espera."""
        movido = dict(head="0" * 40, completa=False)
        for cambios, esperado in ((({}, {}), True), (({}, None), continuaciones.INCIERTO),
                                  ((movido, None), False), ((None, movido), False),
                                  ((movido, dict(completa=False)), False)):
            with self.subTest(cambios=cambios):
                self.vistas(*cambios)
                self.assertEqual(self.previa().conjunto_vigente, esperado)

    def test_un_destino_que_no_se_lee_no_esta_listo(self):
        """S12 (FB-03 de B, ronda 2): tras un cierre por infraestructura sólo vale un destino que dice True."""
        def lanza(error):
            def destino():
                raise error
            return destino
        casos = ((lambda: True, True), (lambda: "si", False), (lambda: False, False),
                 (lanza(OSError("ssh")), False), (lanza(ValueError("json")), False))
        for destino, esperado in casos:
            with self.subTest(esperado=esperado), \
                    patch.object(continuaciones, "integro", lambda suite, sha: True):
                previa = continuaciones.previa(self.exp, self.base, self.lectura, {}, self.git,
                                               SimpleNamespace(destino_listo=destino))
                self.assertIs(previa.destino_listo, esperado)
        # Un adaptador sin la consulta no tiene destino que esperar.
        self.assertIs(self.previa().destino_listo, True)

    def test_el_ci_vigente_exige_el_ci_del_candidato(self):
        """S11 (FB-03 de B, ronda 2): sin CI del candidato no se reanuda, aunque la base sea la suya."""
        fase = self.exp.tren.fase
        self.assertTrue(fase.ci)
        self.assertTrue(self.previa().ci_vigente)
        sin_ci = replace(self.exp, tren=replace(self.exp.tren, fase=replace(fase, ci="")))
        self.assertFalse(self.previa(exp=sin_ci).ci_vigente)
        self.base = "0" * 40
        self.assertFalse(self.previa().ci_vigente)

    def test_el_candidato_se_verifica_contra_la_suite_y_el_sha(self):
        """Sin el sha de la suite apartada, o con la suite cambiada, el candidato no es verificable."""
        self.assertTrue(self.previa().candidato_verificable)
        self.assertFalse(self.previa(integro=False).candidato_verificable)
        self.assertFalse(self.previa(exp=replace(self.exp, sha256="otro")).candidato_verificable)

        def falla(*a):
            raise continuaciones.FalloGit("sin el candidato")
        self.git = SimpleNamespace(verificar=falla)
        self.assertFalse(self.previa().candidato_verificable)


if __name__ == "__main__":
    unittest.main()
