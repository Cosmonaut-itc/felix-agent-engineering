"""SEN-9726 U3: pendientes 1–11 del gancho, cada uno con su prueba.

Los que piden el tick real usan la fixture de test_continuaciones_tick; los
de una sola función se prueban sobre ella, con el ledger real.
"""
from contextlib import closing
from dataclasses import replace
import json
import sqlite3
import unittest
from unittest.mock import patch

import test_activo as activo
from test_activo import REPO
from test_continuaciones_tick import Base, apartada, en_curso, retenida
import continuaciones
import ledger as modulo_ledger
from dominio import (MOTIVOS_CIERRE, RESULTADOS_CUSTODIA, Continuar, LIBERADO, Retener, Terminal,
                     apartados, cerrar_por_juicio, clave_aviso_continuacion, sin_saldo,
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
            for ilegal in (con(fila, base="e" * 40), con(fila, presupuesto_s=31.0),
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
        for _ in range(ticks):
            self.tick()
            self.assertEqual((self.filas(), [t.id for t in self.estado().trenes]), (filas, trenes))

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

    def forzar(self, hecho, antes=lambda: None):
        """hecho() con un Seguimiento que no cierra: el lote de la fila en curso termina sin su paso."""
        self.hasta(en_curso)
        antes()
        fila, = self.filas()
        with patch.object(continuaciones.Seguimiento, "paso", lambda self_, nuevo, obs: (nuevo, None)):
            hecho()
            for _ in range(40):
                if isinstance({t.id: t for t in self.estado().trenes}[fila.intentos[-1].tren].fase, Terminal):
                    break
                self.ahora += 10
                self.ctx.tick(self.ahora)
            else:
                self.fail("el lote no terminó")
        self.assertEqual(self.filas()[0].estado, "en-curso")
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


if __name__ == "__main__":
    unittest.main()
