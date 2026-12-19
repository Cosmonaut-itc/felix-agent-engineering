"""SEN-9726 U1: decisión pura de la continuación de un diagnóstico apartado."""
from dataclasses import fields, replace
import hashlib
from itertools import product
import json
from pathlib import Path
import random
import sys
import unittest

RAIZ = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(RAIZ))
from atribucion import id_reproduccion, planificar
from dominio import (LIMITE_CONTINUACIONES, Admitido, Candidato, Cerrar,
                     Certificado, Continuacion, Continuar, Diagnosticando, Entrada, Entrega,
                     Estado, Evidencia, Expediente, Fallo, Intento, IntentoContinuacion,
                     Observacion, Pausa, PreviaContinuacion, Repeticion, Reproduccion, Retener,
                     Terminal, Tren, UnidadRepetida, VistaPR, abrir_continuacion,
                     aplicar_continuacion, cerrar_intento, clave, costo_atribucion, datos,
                     decidir_continuacion, desde_datos, evidencia_vigente, gasto_propio,
                     huella_continuacion, id_continuacion, id_fila_continuacion, paso,
                     sembrar_reanudacion)
from ledger import codificar

REPO = "example/project"
POLITICA = "identidad-politica"
PRESUPUESTO = 600.0
ORIGEN = "sha256-de-la-suite"


def sha(*partes):
    return hashlib.sha1(json.dumps(partes).encode()).hexdigest()


def fallo(n=1, firma="firma"):
    return Fallo(f"unidad-{n}", firma, "solo-candidato", check="tests", parte="hasito",
                 duracion_s=5)


def evidencia(candidato, falla, objetivo="C", veredicto="falla", costo=20.0,
              origen=ORIGEN, base=None):
    unidad = UnidadRepetida(falla.check, falla.unidad, falla.parte, "definición", tuple(
        Intento(i, veredicto, falla.firma, costo / 2) for i in (1, 2)))
    commit = candidato.C if objetivo == "C" else candidato.B
    return Evidencia(Reproduccion(id_reproduccion(falla, objetivo, ()), falla, objetivo, (), costo),
                     Repeticion(commit, candidato.C, base or candidato.B, origen, (unidad,)))


def miembros(n=2, ronda=0):
    return tuple(Entrega(REPO, 100 + i, sha("head", i, ronda), "apto", "dirigida")
                 for i in range(n))


def candidato(base, entregas, ronda=0):
    eslabones = tuple((e.pr, e.head, sha("eslabon", base, e.pr, ronda)) for e in entregas)
    return Candidato(base, eslabones, sha("C", base, ronda), sha("arbol", base, ronda))


def diagnostico(c, fallos=(fallo(),), evidencias=(), **kw):
    return Diagnosticando(c, fallos, "suite.json", presupuesto_s=PRESUPUESTO,
                          evidencias=evidencias, origen_sha256=ORIGEN, **kw)


def expediente(fase, entregas, tren="original", admitidas=None):
    admitidas = admitidas or tuple(10.0 + i for i in range(len(entregas)))
    entradas = tuple(Entrada(e, 1.0 + i, Admitido(), admitidas[i], tren=tren)
                     for i, e in enumerate(entregas))
    lote = Tren(tren, tuple(e.recibo for e in entregas), fase)
    return Expediente(lote, entradas, Pausa("necesita-juicio", detalle="presupuesto-agotado:u"),
                      ORIGEN, 1.0, 2.0, "apartar-diagnosticos/v1", POLITICA,
                      conjunto=clave("conjunto", sorted((e.pr, e.head) for e in entregas)))


def previa(base, **kw):
    valores = dict(base=base, candidato_verificable=True, ci_vigente=True, conjunto_vigente=True,
                   autorizado=True, ventana=False, destino_listo=True)
    valores.update(kw)
    return PreviaContinuacion(**valores)


def apartado(base="b" * 40, evidencias=1, clase_fin="producto"):
    entregas = miembros()
    c = candidato(base, entregas)
    fase = diagnostico(c, evidencias=tuple(evidencia(c, fallo(), o)
                                           for o in ("C", "B")[:evidencias]))
    exp = expediente(fase, entregas)
    return abrir_continuacion(REPO, exp, False, clase_fin, vuelta=0), exp


def reapartar(fila, exp, decision, fallos=(fallo(),), clase_fin="producto", nuevas=1, gasto=None,
              veredicto="falla"):
    """Cierra el intento abierto con un nuevo APARTADO del lote de la continuación."""
    anterior = exp.tren.fase
    entregas = tuple(e.entrega for e in exp.entradas)
    if decision.modo == "reanudar":
        fase = sembrar_reanudacion(exp, decision, False)
    else:
        c = candidato(decision.base, entregas, ronda=decision.numero)
        fase = Diagnosticando(c, anterior.fallos, "suite.json", presupuesto_s=decision.presupuesto_s,
                              origen_sha256=ORIGEN)
    fase = replace(fase, fallos=fallos, evidencias=fase.evidencias + tuple(
        evidencia(fase.candidato, fallo(90 + n + 10 * decision.numero), costo=10.0,
                  veredicto=veredicto)
        for n in range(nuevas)))
    nuevo = replace(exp, tren=Tren(decision.tren, exp.tren.recibos, fase),
                    entradas=tuple(replace(e, tren=decision.tren) for e in exp.entradas))
    gastado = gasto_propio(fase, False) if gasto is None else gasto
    return cerrar_intento(fila, "apartado", clase_fin, gastado, fallos), nuevo


def resultado(decision):
    if decision is None:
        return None
    if isinstance(decision, Continuar):
        return decision.modo
    return (type(decision).__name__, decision.motivo)


class DecisionTests(unittest.TestCase):
    def test_tabla_de_todas_las_combinaciones(self):
        dimensiones = ("base_igual", "verificable", "ci", "miembro_cambiado",
                       "autorizacion_retirada", "huella_usada", "limite", "saldo_agotado",
                       "ventana")
        for valores in product((False, True), repeat=len(dimensiones)):
            caso = dict(zip(dimensiones, valores))
            with self.subTest(**caso):
                fila, exp = apartado()
                base = exp.tren.fase.candidato.B if caso["base_igual"] else "e" * 40
                if caso["huella_usada"]:
                    usada = huella_continuacion(base, exp.tren.fase, fila.recibos, POLITICA, None)
                    fila = replace(fila, huellas=fila.huellas + (usada,))
                if caso["limite"]:
                    extra = tuple(replace(fila.intentos[0], numero=n, base=sha("base", n),
                                          fallos=((str(n),) * 4,))
                                  for n in range(1, LIMITE_CONTINUACIONES + 1))
                    fila = replace(fila, intentos=fila.intentos + extra)
                    exp = replace(exp, tren=replace(exp.tren, id=extra[-1].tren))
                if caso["saldo_agotado"]:
                    fila = replace(fila, gastado_s=fila.tope_s)
                obs = previa(base, candidato_verificable=caso["verificable"],
                             ci_vigente=caso["ci"], conjunto_vigente=not caso["miembro_cambiado"],
                             autorizado=not caso["autorizacion_retirada"],
                             ventana=caso["ventana"])
                self.assertEqual(resultado(decidir_continuacion(fila, exp, obs, PRESUPUESTO)),
                                 self.esperado(caso))

    @staticmethod
    def esperado(caso):
        """La tabla de §2.2 en orden de precedencia."""
        if caso["miembro_cambiado"]:
            return ("Cerrar", "conjunto-cambiado")
        if caso["autorizacion_retirada"]:
            return ("Cerrar", "autorizacion-retirada")
        if caso["limite"]:
            return ("Retener", "continuaciones-agotadas")
        if caso["saldo_agotado"]:
            return ("Retener", "presupuesto-de-conjunto-agotado")
        if caso["ventana"]:
            return None
        if caso["huella_usada"]:
            return ("Retener", "sin-informacion-nueva")
        if caso["base_igual"] and caso["verificable"] and caso["ci"]:
            return "reanudar"
        return "rearmar"

    def test_motivos_restantes_y_filas_sin_decision(self):
        fila, exp = apartado()
        base = exp.tren.fase.candidato.B
        # La ventana espera sin tocar la fila; al cerrarse, la misma fila continúa.
        self.assertIsNone(decidir_continuacion(fila, exp, previa(base, ventana=True), PRESUPUESTO))
        self.assertEqual(resultado(decidir_continuacion(fila, exp, previa(base), PRESUPUESTO)),
                         "reanudar")
        # S05 de A: sin costo de suite sana en la política se espera, como en el tren.
        for sin_presupuesto in (0, -1.0, float("nan")):
            self.assertIsNone(decidir_continuacion(fila, exp, previa(base), sin_presupuesto))
        self.assertEqual(resultado(decidir_continuacion(replace(fila, gastado_s=fila.tope_s), exp,
                                                        previa(base), 0)),
                         ("Retener", "presupuesto-de-conjunto-agotado"))
        for estado in ("en-curso", "retenida", "cerrada"):
            self.assertIsNone(decidir_continuacion(replace(fila, estado=estado), exp,
                                                   previa(base), PRESUPUESTO))
        no_verificable = ("Retener", "candidato-no-verificable")
        ajenos = (replace(fila, version=2), replace(fila, intentos=()),
                  replace(fila, conjunto="otro"), replace(fila, recibos=fila.recibos[:1]),
                  replace(fila, intentos=(replace(fila.intentos[0], fin=None),)),
                  replace(fila, intentos=(replace(fila.intentos[0], fin="devuelto"),
                                          replace(fila.intentos[0], numero=1))),
                  replace(fila, intentos=(replace(fila.intentos[0], numero=1),)))
        for ajena in ajenos:
            self.assertEqual(resultado(decidir_continuacion(ajena, exp, previa(base),
                                                            PRESUPUESTO)), no_verificable)
        for otro in (replace(exp, tren=replace(exp.tren, id="otro")),
                     replace(exp, tren=replace(exp.tren, fase=Terminal("APARTADO")))):
            self.assertEqual(resultado(decidir_continuacion(fila, otro, previa(base),
                                                            PRESUPUESTO)), no_verificable)

    def test_fallo_persistente_exige_otra_base(self):
        fila, exp = apartado()
        b0 = exp.tren.fase.candidato.B
        decision = decidir_continuacion(fila, exp, previa("e" * 40), PRESUPUESTO)
        self.assertEqual(decision.modo, "rearmar")
        fila, exp = reapartar(aplicar_continuacion(fila, decision, 5.0), exp, decision)
        self.assertEqual(resultado(decidir_continuacion(fila, exp, previa("f" * 40), PRESUPUESTO)),
                         ("Retener", "fallo-persistente"))
        # Otros fallos tras el cambio de base sí son información nueva.
        fila2, exp2 = apartado()
        fila2 = aplicar_continuacion(fila2, decision, 5.0)
        fila2, exp2 = reapartar(fila2, exp2, decision, fallos=(fallo(7),))
        self.assertEqual(decidir_continuacion(fila2, exp2, previa("f" * 40), PRESUPUESTO).modo,
                         "rearmar")
        # Los mismos fallos sobre la misma base no son persistencia: deciden la huella.
        fila3, exp3 = apartado()
        misma = decidir_continuacion(fila3, exp3, previa(b0), PRESUPUESTO)
        fila3, exp3 = reapartar(aplicar_continuacion(fila3, misma, 5.0), exp3, misma)
        self.assertEqual(decidir_continuacion(fila3, exp3, previa(b0), PRESUPUESTO).modo,
                         "reanudar")

    def test_fallo_persistente_cuenta_cierres_por_infraestructura(self):
        persistente = ("Retener", "fallo-persistente")
        # S01 de A: el intento 0 cerró por infraestructura y el 1 repite sus fallos en otra base.
        fila, exp = apartado(clase_fin="infraestructura")
        d1 = decidir_continuacion(fila, exp, previa("e" * 40), PRESUPUESTO)
        fila1, exp1 = reapartar(aplicar_continuacion(fila, d1, 1.0), exp, d1, gasto=10.0)
        self.assertEqual(resultado(decidir_continuacion(fila1, exp1, previa("f" * 40), PRESUPUESTO)),
                         persistente)
        # S02 de A y S08 de B: el último cierra por infraestructura con los fallos de otra base.
        fila, exp = apartado()
        d1 = decidir_continuacion(fila, exp, previa("e" * 40), PRESUPUESTO)
        fila2, exp2 = reapartar(aplicar_continuacion(fila, d1, 1.0), exp, d1,
                                clase_fin="infraestructura", nuevas=0, gasto=10.0)
        self.assertEqual(resultado(decidir_continuacion(fila2, exp2, previa("e" * 40), PRESUPUESTO)),
                         persistente)
        # Sin fallos no hay nada que persista.
        vacia = replace(fila, intentos=(replace(fila.intentos[0], fallos=()),))
        d1 = decidir_continuacion(vacia, exp, previa("e" * 40), PRESUPUESTO)
        fila3, exp3 = reapartar(aplicar_continuacion(vacia, d1, 1.0), exp, d1, fallos=(),
                                clase_fin="infraestructura", nuevas=0, gasto=10.0)
        self.assertEqual(resultado(decidir_continuacion(fila3, exp3, previa("e" * 40), PRESUPUESTO)),
                         "reanudar")

    def test_lectura_incierta_espera_sin_cerrar(self):
        fila, exp = apartado()
        base = exp.tren.fase.candidato.B
        agotada = replace(fila, gastado_s=fila.tope_s)
        for conjunto, autorizado in product((True, False, "incierto"), repeat=2):
            with self.subTest(conjunto=conjunto, autorizado=autorizado):
                obs = previa(base, conjunto_vigente=conjunto, autorizado=autorizado)
                if conjunto is False:
                    esperado = ("Cerrar", "conjunto-cambiado")
                elif autorizado is False:
                    esperado = ("Cerrar", "autorizacion-retirada")
                elif "incierto" in (conjunto, autorizado):
                    esperado = None
                else:
                    esperado = "reanudar"
                self.assertEqual(resultado(decidir_continuacion(fila, exp, obs, PRESUPUESTO)), esperado)
                # Tampoco retiene: una lectura incierta no es motivo de juicio.
                if esperado is None:
                    self.assertIsNone(decidir_continuacion(agotada, exp, obs, PRESUPUESTO))
        for ajena in (None, 1, 0, "otro"):
            with self.assertRaises(ValueError):
                previa(base, conjunto_vigente=ajena)
            with self.assertRaises(ValueError):
                previa(base, autorizado=ajena)

    def test_el_id_del_intento_distingue_repo_y_lote_de_origen(self):
        fila, exp = apartado()
        base = exp.tren.fase.candidato.B
        primera = decidir_continuacion(fila, exp, previa(base), PRESUPUESTO)
        entregas = tuple(e.entrega for e in exp.entradas)
        otro_origen = expediente(exp.tren.fase, entregas, tren="otro-origen")
        fila_otra = abrir_continuacion(REPO, otro_origen, False, "producto", vuelta=0)
        self.assertEqual(fila_otra.conjunto, fila.conjunto)
        self.assertNotEqual(decidir_continuacion(fila_otra, otro_origen, previa(base),
                                                 PRESUPUESTO).tren, primera.tren)
        self.assertNotEqual(decidir_continuacion(replace(fila, repo="otro/repo"), exp, previa(base),
                                                 PRESUPUESTO).tren, primera.tren)
        cero = fila.intentos[0]
        variantes = (fila, replace(fila, repo="otro/repo"), replace(fila, conjunto="k2"),
                     replace(fila, intentos=(replace(cero, tren="o2"),)),
                     replace(fila, vuelta=1))
        self.assertEqual(len({id_fila_continuacion(f) for f in variantes}), 5)
        ids = {id_continuacion(f, n) for f in variantes for n in (1, 2)}
        self.assertEqual(len(ids), 10)
        self.assertEqual(primera.tren, id_continuacion(fila, 1))
        with self.assertRaises(ValueError):
            aplicar_continuacion(fila, replace(primera, tren=id_continuacion(
                replace(fila, repo="otro/repo"), 1)), 5.0)

    def test_reabrir_tras_autorizacion_retirada_da_otra_identidad(self):
        fila, exp = apartado()
        base = exp.tren.fase.candidato.B
        antes = decidir_continuacion(fila, exp, previa(base), PRESUPUESTO)
        retiro = decidir_continuacion(fila, exp, previa(base, autorizado=False), PRESUPUESTO)
        cerrada = aplicar_continuacion(fila, retiro, 5.0)
        self.assertEqual((cerrada.estado, cerrada.motivo), ("cerrada", "autorizacion-retirada"))
        # Vuelve la autorización y el mismo APARTADO sigue en custodia.
        nueva = abrir_continuacion(REPO, exp, False, "producto", vuelta=1)
        self.assertEqual(nueva.intentos[0].tren, cerrada.intentos[0].tren)
        self.assertEqual(id_fila_continuacion(cerrada), id_fila_continuacion(fila))
        self.assertNotEqual(id_fila_continuacion(nueva), id_fila_continuacion(cerrada))
        self.assertEqual(desde_datos(json.loads(codificar(nueva))), nueva)
        decision = decidir_continuacion(nueva, exp, previa(base), PRESUPUESTO)
        self.assertEqual(decision.modo, "reanudar")
        self.assertNotEqual(decision.tren, antes.tren)
        self.assertEqual(aplicar_continuacion(nueva, decision, 6.0).estado, "en-curso")
        with self.assertRaises(ValueError):
            aplicar_continuacion(nueva, antes, 6.0)
        with self.assertRaises(ValueError):
            aplicar_continuacion(cerrada, decision, 6.0)

    def test_politica_vigente_distinta_rearma_con_otra_huella(self):
        fila, exp = apartado()
        base = exp.tren.fase.candidato.B
        misma = decidir_continuacion(fila, exp, previa(base), PRESUPUESTO, POLITICA)
        self.assertEqual(misma, decidir_continuacion(fila, exp, previa(base), PRESUPUESTO))
        otra = decidir_continuacion(fila, exp, previa(base), PRESUPUESTO, "otra-politica")
        self.assertEqual((misma.modo, otra.modo), ("reanudar", "rearmar"))
        self.assertEqual(otra.huella, huella_continuacion(base, exp.tren.fase, fila.recibos,
                                                          "otra-politica", None))
        # La huella usada con la política de antes no impide continuar con la nueva.
        usada = replace(fila, huellas=fila.huellas + (misma.huella,))
        self.assertEqual(resultado(decidir_continuacion(usada, exp, previa(base), PRESUPUESTO)),
                         ("Retener", "sin-informacion-nueva"))
        self.assertEqual(resultado(decidir_continuacion(usada, exp, previa(base), PRESUPUESTO,
                                                        "otra-politica")), "rearmar")

    def test_cierre_por_infraestructura_habilita_un_intento_si_el_destino_esta_listo(self):
        fila, exp = apartado()
        base = exp.tren.fase.candidato.B
        decision = decidir_continuacion(fila, exp, previa(base), PRESUPUESTO)
        fila, exp = reapartar(aplicar_continuacion(fila, decision, 5.0), exp, decision,
                              clase_fin="infraestructura", nuevas=0)
        self.assertIsNone(decidir_continuacion(fila, exp, previa(base, destino_listo=False),
                                               PRESUPUESTO))
        otra = decidir_continuacion(fila, exp, previa(base), PRESUPUESTO)
        self.assertEqual((otra.modo, otra.numero), ("reanudar", 2))
        sin_infra = huella_continuacion(base, exp.tren.fase, fila.recibos, POLITICA, None)
        self.assertEqual(sin_infra, decision.huella)
        self.assertEqual(otra.huella, huella_continuacion(base, exp.tren.fase, fila.recibos,
                                                          POLITICA, ("tras-infra", 1)))
        # La misma información de un cierre de producto no abre nada.
        por_producto = replace(fila, intentos=fila.intentos[:-1] + (
            replace(fila.intentos[-1], clase_fin="producto"),))
        self.assertEqual(resultado(decidir_continuacion(por_producto, exp, previa(base),
                                                        PRESUPUESTO)),
                         ("Retener", "sin-informacion-nueva"))

    def test_doble_despertar_decide_lo_mismo_y_reserva_una_vez(self):
        fila, exp = apartado()
        obs = previa(exp.tren.fase.candidato.B)
        primera = decidir_continuacion(fila, exp, obs, PRESUPUESTO)
        self.assertEqual(primera, decidir_continuacion(fila, exp, obs, PRESUPUESTO))
        self.assertEqual(primera.tren, id_continuacion(fila, 1))
        reservada = aplicar_continuacion(fila, primera, 5.0)
        self.assertEqual(reservada, aplicar_continuacion(fila, primera, 5.0))
        with self.assertRaises(ValueError):
            aplicar_continuacion(reservada, primera, 6.0)
        with self.assertRaises(ValueError):
            aplicar_continuacion(replace(reservada, estado="apartada"), primera, 6.0)
        with self.assertRaises(TypeError):
            aplicar_continuacion(fila, None, 5.0)
        for ajena in (replace(primera, numero=2), replace(primera, tren="otro"),
                      replace(primera, presupuesto_s=0),
                      replace(primera, presupuesto_s=fila.tope_s)):
            with self.assertRaises(ValueError):
                aplicar_continuacion(fila, ajena, 5.0)

    def test_reservar_rechaza_huella_usada_y_numero_fuera_de_limite(self):
        fila, exp = apartado()
        base = exp.tren.fase.candidato.B
        primera = decidir_continuacion(fila, exp, previa(base), PRESUPUESTO)
        fila, exp = reapartar(aplicar_continuacion(fila, primera, 5.0), exp, primera)
        segunda = decidir_continuacion(fila, exp, previa(base), PRESUPUESTO)
        self.assertEqual((segunda.modo, segunda.numero), ("reanudar", 2))
        with self.assertRaises(ValueError):
            aplicar_continuacion(fila, replace(segunda, huella=primera.huella), 6.0)
        fila, exp = reapartar(aplicar_continuacion(fila, segunda, 6.0), exp, segunda)
        tercera = replace(segunda, numero=3, tren=id_continuacion(fila, 3),
                          huella="sin-usar")
        with self.assertRaises(ValueError):
            aplicar_continuacion(fila, tercera, 7.0)

    def test_retener_y_cerrar(self):
        fila, exp = apartado()
        retenida = aplicar_continuacion(fila, Retener("sin-informacion-nueva"), 9.0)
        self.assertEqual((retenida.estado, retenida.motivo, retenida.retenida_desde),
                         ("retenida", "sin-informacion-nueva", 9.0))
        cerrada = aplicar_continuacion(fila, Cerrar("conjunto-cambiado"), 9.0)
        self.assertEqual((cerrada.estado, cerrada.motivo), ("cerrada", "conjunto-cambiado"))
        for ajena in (Retener("otro"), Retener("ventana"), Cerrar("otro"), replace(
                decidir_continuacion(fila, exp, previa("e" * 40), PRESUPUESTO), modo="otro")):
            with self.assertRaises(ValueError):
                aplicar_continuacion(fila, ajena, 9.0)
        for terminal in (retenida, cerrada):
            with self.assertRaises(ValueError):
                aplicar_continuacion(terminal, Retener("sin-informacion-nueva"), 10.0)


class HuellaTests(unittest.TestCase):
    def setUp(self):
        self.fila, self.exp = apartado(evidencias=2)
        self.fase = self.exp.tren.fase
        self.base = self.fase.candidato.B

    def huella(self, fase=None, base=None, recibos=None, politica=POLITICA, disponible=None):
        return huella_continuacion(base or self.base, fase or self.fase,
                                   recibos or self.fila.recibos, politica, disponible)

    def test_cambia_con_cada_componente(self):
        c = self.fase.candidato
        variantes = {
            "base": self.huella(base="e" * 40),
            "candidato": self.huella(replace(self.fase, candidato=replace(c, C="f" * 40))),
            "arbol": self.huella(replace(self.fase, candidato=replace(c, arbol="f" * 40))),
            "recibos": self.huella(recibos=self.fila.recibos[:1]),
            "fallos": self.huella(replace(self.fase, fallos=(fallo(2),))),
            "firma": self.huella(replace(self.fase, fallos=(fallo(firma="otra"),))),
            "evidencias": self.huella(replace(self.fase, evidencias=self.fase.evidencias[:1])),
            "otras-evidencias": self.huella(replace(self.fase, evidencias=(
                self.fase.evidencias[0], evidencia(self.fase.candidato, fallo(5), "B")))),
            "politica": self.huella(politica="otra"),
            "disponibilidad": self.huella(disponible=("tras-infra", 0)),
            "otro-cierre": self.huella(disponible=("tras-infra", 1)),
        }
        todas = [self.huella()] + list(variantes.values())
        self.assertEqual(len(set(todas)), len(todas), variantes)

    def test_no_cambia_con_datos_ajenos(self):
        f = self.fase
        ajenos = (
            replace(f, reanudaciones=3, reintentos_lanzador=2, esperar_hasta=99.0,
                    costo_infra_s=40.0, presupuesto_s=1.0, suite="otra.json", continua="x"),
            replace(f, evidencias=tuple(reversed(f.evidencias))),
            replace(f, fallos=tuple(replace(x, duracion_s=99, etapa="e") for x in f.fallos)),
            replace(f, fallos=f.fallos + f.fallos),
        )
        for fase in ajenos:
            self.assertEqual(self.huella(fase), self.huella())
        otro_lote = replace(self.exp, tren=replace(self.exp.tren, id="otro"), detectado=99.0,
                            inconcluso=100.0)
        self.assertEqual(self.huella(otro_lote.tren.fase), self.huella())


class PresupuestoTests(unittest.TestCase):
    def test_fila_inicial(self):
        fila, exp = apartado(evidencias=2)
        fase = exp.tren.fase
        cero = fila.intentos[0]
        self.assertIsInstance(fila, Continuacion)
        self.assertEqual((fila.version, fila.estado, fila.repo, fila.conjunto),
                         (1, "apartada", REPO, exp.conjunto))
        self.assertEqual(fila.tope_s, 3 * fase.presupuesto_s)
        self.assertEqual(fila.gastado_s, costo_atribucion(fase.evidencias))
        self.assertEqual((cero.numero, cero.tren, cero.modo, cero.fin, cero.gastado_s),
                         (0, "original", None, "apartado", fila.gastado_s))
        self.assertEqual(fila.huellas, (cero.huella,))
        self.assertEqual(fila.antiguedad, 10.0)
        with self.assertRaises(ValueError):
            abrir_continuacion(REPO, replace(exp, conjunto=""), False, "producto", vuelta=0)
        with self.assertRaises(ValueError):
            abrir_continuacion(REPO, exp, False, "otra", vuelta=0)
        sin_admitir = replace(exp, entradas=tuple(replace(e, admitida=None) for e in exp.entradas))
        self.assertEqual(abrir_continuacion(REPO, sin_admitir, False, "producto",
                                            vuelta=0).antiguedad, 1.0)
        self.assertEqual(fila.vuelta, 0)
        for vuelta in (-1, True, 1.0, None):
            with self.assertRaises(ValueError):
                abrir_continuacion(REPO, exp, False, "producto", vuelta=vuelta)
        with self.assertRaises(TypeError):
            abrir_continuacion(REPO, exp, False, "producto")

    def test_saldo_es_el_minimo_de_politica_y_resto_del_conjunto(self):
        fila, exp = apartado()
        obs = previa("e" * 40)
        self.assertEqual(decidir_continuacion(fila, exp, obs, 100).presupuesto_s, 100)
        casi = replace(fila, gastado_s=fila.tope_s - 30)
        self.assertEqual(decidir_continuacion(casi, exp, obs, PRESUPUESTO).presupuesto_s, 30)

    def test_el_presupuesto_sobrevive_al_cambio_de_base_y_de_lote(self):
        fila, exp = apartado()
        decision = decidir_continuacion(fila, exp, previa("e" * 40), PRESUPUESTO)
        abierta = aplicar_continuacion(fila, decision, 5.0)
        self.assertNotEqual(decision.tren, exp.tren.id)
        self.assertEqual((abierta.tope_s, abierta.gastado_s, abierta.antiguedad),
                         (fila.tope_s, fila.gastado_s, fila.antiguedad))
        cerrada, nuevo = reapartar(abierta, exp, decision, fallos=(fallo(3),), gasto=250.0)
        self.assertEqual(cerrada.gastado_s, fila.gastado_s + 250.0)
        siguiente = decidir_continuacion(cerrada, nuevo, previa("f" * 40), PRESUPUESTO)
        self.assertEqual(siguiente.presupuesto_s,
                         min(PRESUPUESTO, fila.tope_s - fila.gastado_s - 250.0))

    def test_el_gasto_no_baja(self):
        fila, exp = apartado()
        decision = decidir_continuacion(fila, exp, previa("e" * 40), PRESUPUESTO)
        abierta = aplicar_continuacion(fila, decision, 5.0)
        for gasto in (-1, float("nan")):
            with self.assertRaises(ValueError):
                cerrar_intento(abierta, "apartado", "producto", gasto, ())
        with self.assertRaises(ValueError):
            cerrar_intento(abierta, "perdido", "producto", 0, ())
        with self.assertRaises(ValueError):
            cerrar_intento(abierta, "apartado", "otra", 0, ())
        cerrada = cerrar_intento(abierta, "devuelto", "producto", 0, ())
        self.assertEqual(cerrada.estado, "cerrada")
        with self.assertRaises(ValueError):
            cerrar_intento(cerrada, "apartado", "producto", 0, ())


    def test_intento_sin_gasto_propio_cierra_con_cero_exacto(self):
        # S7 de B: costos con decimales e infraestructura heredada.
        rng = random.Random(7)
        cerrados = 0
        for _ in range(3000):
            entregas = miembros()
            c = candidato("b" * 40, entregas)
            evs = tuple(evidencia(c, fallo(n), "C", costo=round(rng.uniform(5, 200), 1))
                        for n in range(rng.randint(1, 4)))
            fase = diagnostico(c, evidencias=evs, costo_infra_s=rng.choice((0.0, 12.5, 30.0)))
            exp = expediente(fase, entregas)
            paralelo = rng.random() < 0.5
            fila = abrir_continuacion(REPO, exp, paralelo, "producto", vuelta=0)
            if rng.random() < 0.5:
                fila = replace(fila, gastado_s=fila.tope_s - round(rng.uniform(1, 1200), 1))
            decision = decidir_continuacion(fila, exp, previa(c.B), PRESUPUESTO)
            if not isinstance(decision, Continuar):
                continue
            abierta = aplicar_continuacion(fila, decision, 0.0)
            sembrada = sembrar_reanudacion(exp, decision, paralelo)
            self.assertEqual(gasto_propio(sembrada, paralelo), 0)
            cerrada = cerrar_intento(abierta, "apartado", "infraestructura",
                                     gasto_propio(sembrada, paralelo), sembrada.fallos)
            self.assertEqual(cerrada.gastado_s, fila.gastado_s)
            cerrados += 1
        self.assertGreater(cerrados, 1000)


class ParaleloTests(unittest.TestCase):
    """Con repeticiones_paralelas > 1 lo heredado de otro intento no absorbe tandas nuevas."""

    def test_s1_el_intento_paga_sus_repeticiones(self):
        entregas = miembros()
        c = candidato("b" * 40, entregas)
        fase = diagnostico(c, evidencias=(evidencia(c, fallo(), "C", costo=500.0),))
        exp = expediente(fase, entregas)
        fila = abrir_continuacion(REPO, exp, True, "producto", vuelta=0)
        decision = decidir_continuacion(fila, exp, previa(c.B), PRESUPUESTO)
        sembrada = sembrar_reanudacion(exp, decision, True)
        self.assertEqual((sembrada.heredadas, sembrada.presupuesto_s), (1, 500.0 + 600.0))
        nuevas = tuple(evidencia(c, fallo(n), "C", costo=400.0) for n in range(2, 6))
        final = replace(sembrada, evidencias=sembrada.evidencias + nuevas)
        # Una tanda propia de cuatro: 400 s en paralelo, después de los 500 s heredados.
        self.assertEqual(gasto_propio(final, True), 400.0)
        self.assertEqual(gasto_propio(final, False), 1600.0)
        self.assertEqual(costo_atribucion(final.evidencias, True, heredadas=1), 900.0)
        self.assertEqual(costo_atribucion(final.evidencias, True), 500.0)
        cerrada = cerrar_intento(aplicar_continuacion(fila, decision, 1.0), "apartado", "producto",
                                 gasto_propio(final, True), final.fallos)
        self.assertEqual(cerrada.gastado_s, 900.0)

    def test_el_reductor_no_absorbe_la_tanda_nueva_en_la_heredada(self):
        entrega = Entrega(REPO, 5, "a" * 40, "apto", "dirigida")
        vista = VistaPR(5, "a" * 40, apto=True, hallazgos=0, dirigida=True, ci="verde",
                        conflicto=False)
        c = Candidato("b" * 40, ((5, "a" * 40, "c" * 40),), "c" * 40, "d" * 40)
        f = Fallo("unidad", "firma", "solo-candidato", duracion_s=1)
        unidad = UnidadRepetida("", f.unidad, "", "definición", tuple(
            Intento(i, "falla", f.firma, 250) for i in (1, 2)))
        heredada = Evidencia(Reproduccion(id_reproduccion(f, "C", ()), f, "C", (), 500),
                             Repeticion(c.C, c.C, c.B, ORIGEN, (unidad,)))
        fase = Diagnosticando(c, (f,), "suite", presupuesto_s=PRESUPUESTO, evidencias=(heredada,),
                              origen_sha256=ORIGEN)
        exp = Expediente(Tren("origen", (entrega.recibo,), fase),
                         (Entrada(entrega, 0, Admitido(), 0, tren="origen"),),
                         Pausa("necesita-juicio"), ORIGEN, 0, 0, "", POLITICA, conjunto="conjunto")
        fila = abrir_continuacion(REPO, exp, True, "producto", vuelta=0)
        en_b = Reproduccion(id_reproduccion(f, "B", ()), f, "B", (), 500)

        def pasar(sembrada, tren, paralelo):
            estado = Estado(REPO, (Entrada(entrega, 0, Admitido(), 0, tren=tren),),
                            (Tren(tren, (entrega.recibo,), sembrada, fase_desde=1),))
            return paso(estado, Observacion(5, c.B, (vista,), tren_id=tren,
                                            repeticiones_en_paralelo=paralelo))

        for saldo, pendiente in ((300.0, False), (PRESUPUESTO, True)):
            decision = decidir_continuacion(fila, exp, previa(c.B), saldo)
            sembrada = sembrar_reanudacion(exp, decision, True)
            for paralelo in (True, False):
                with self.subTest(saldo=saldo, paralelo=paralelo):
                    nuevo, efectos = pasar(sembrada, decision.tren, paralelo)
                    # La confirmación en B cuesta 500 s; con 300 s de saldo no cabe.
                    final = nuevo.trenes[-1].fase
                    if pendiente:
                        self.assertEqual((final.pendiente, nuevo.pausa), (en_b, None))
                    else:
                        self.assertEqual(nuevo.pausa, Pausa("necesita-juicio",
                                                            detalle="presupuesto-agotado:unidad"))
                        self.assertEqual(efectos, ())
        # Relanzar B tras un corte de infraestructura cuesta su lanzamiento y el nuevo: 1000 s.
        for saldo, cabe in ((PRESUPUESTO, False), (1100.0, True)):
            decision = decidir_continuacion(fila, exp, previa(c.B), saldo)
            cortada = replace(sembrar_reanudacion(exp, decision, True), pendiente=en_b,
                              esperar_hasta=0.0)
            for paralelo in (True, False):
                with self.subTest(saldo=saldo, paralelo=paralelo, reanudacion=True):
                    nuevo, _ = pasar(cortada, decision.tren, paralelo)
                    self.assertEqual(nuevo.pausa, None if cabe else Pausa(
                        "necesita-juicio", detalle="presupuesto-agotado-en-reanudacion"))

    def test_los_adelantos_no_absorben_la_tanda_nueva(self):
        from efectos import pedidos_adelantados

        class Adaptador:
            repeticiones_paralelas = 4

            def adelanto(self, candidato, tren, solicitud):
                return None

        entregas = miembros()
        c = candidato("b" * 40, entregas)
        nuevo = replace(fallo(2), duracion_s=200)
        # 500 s heredados de otro fallo; confirmar el nuevo en C y en B cuesta 400 s cada uno.
        fase = diagnostico(c, fallos=(nuevo,), evidencias=(evidencia(c, fallo(), "C", costo=500.0),))
        exp = expediente(fase, entregas)
        fila = abrir_continuacion(REPO, exp, True, "producto", vuelta=0)
        for saldo, adelantos in ((300.0, []), (PRESUPUESTO, [("B", c.B)])):
            with self.subTest(saldo=saldo):
                decision = decidir_continuacion(fila, exp, previa(c.B), saldo)
                sembrada = sembrar_reanudacion(exp, decision, True)
                en_c = Reproduccion(id_reproduccion(nuevo, "C", ()), nuevo, "C", (), 400.0)
                pedidos = pedidos_adelantados(replace(sembrada, pendiente=en_c), None, Adaptador(),
                                              decision.tren)
                self.assertEqual([(s.objetivo, commit) for s, commit in pedidos], adelantos)

    def test_s6_el_gasto_real_del_conjunto_no_pasa_del_tope(self):
        for paralelo in (False, True):
            rng = random.Random(9726 + paralelo)
            for semilla in range(300):
                entregas = miembros(rng.randint(1, 3), ronda=semilla)
                c = candidato("b" * 40, entregas, ronda=semilla)

                def llenar(evs, heredadas, presupuesto, primero):
                    # Lanza lo que el reductor admite: costo con la siguiente dentro del presupuesto.
                    for k in range(20):
                        e = evidencia(c, fallo(primero + k), rng.choice("CB"),
                                      costo=rng.uniform(20, 200))
                        if costo_atribucion(evs + (e,), paralelo, heredadas=heredadas) > presupuesto:
                            break
                        evs += (e,)
                    return evs

                evs = llenar((), 0, PRESUPUESTO, 1)
                exp = expediente(diagnostico(c, evidencias=evs), entregas)
                fila = abrir_continuacion(REPO, exp, paralelo, "producto", vuelta=0)
                real = costo_atribucion(evs, paralelo)
                for _ in range(LIMITE_CONTINUACIONES + 1):
                    decision = decidir_continuacion(fila, exp, previa(c.B), PRESUPUESTO)
                    if not isinstance(decision, Continuar):
                        break
                    fila = aplicar_continuacion(fila, decision, 0.0)
                    sembrada = sembrar_reanudacion(exp, decision, paralelo)
                    evs = llenar(sembrada.evidencias, sembrada.heredadas,
                                 sembrada.presupuesto_s - sembrada.costo_infra_s,
                                 100 * decision.numero)
                    # Los intentos corren uno tras otro; dentro de cada uno rigen sus tandas.
                    propio = costo_atribucion(evs[sembrada.heredadas:], paralelo)
                    self.assertLessEqual(propio, decision.presupuesto_s + 1e-9)
                    real += propio
                    final = replace(sembrada, evidencias=evs,
                                    fallos=(fallo(100 * decision.numero + 7),))
                    self.assertEqual(gasto_propio(final, paralelo), propio)
                    fila = cerrar_intento(fila, "apartado", "producto", gasto_propio(final, paralelo),
                                          final.fallos)
                    exp = replace(exp, tren=replace(exp.tren, id=decision.tren, fase=final))
                self.assertLessEqual(real, fila.tope_s + 1e-9)
                self.assertAlmostEqual(fila.gastado_s, real)


class SiembraTests(unittest.TestCase):
    def test_reanudar_conserva_el_diagnostico_y_reinicia_contadores(self):
        entregas = miembros()
        c = candidato("b" * 40, entregas)
        validas = (evidencia(c, fallo(), "C"), evidencia(c, fallo(), "B"))
        ajena = evidencia(c, fallo(2), "C", origen="otro-origen")
        subconjunto = candidato("b" * 40, entregas[:1], ronda=9)
        fase = diagnostico(c, fallos=(fallo(), fallo(2)), evidencias=validas + (ajena,),
                           subconjunto=subconjunto, restantes=("check-b",), reanudaciones=2,
                           reintentos_lanzador=1, reenganches=1, registro_reenganche="r",
                           registro_absuelto="a", reanudar="x", costo_infra_s=15.0)
        exp = expediente(fase, entregas)
        fila = abrir_continuacion(REPO, exp, False, "producto", vuelta=0)
        decision = decidir_continuacion(fila, exp, previa(c.B), PRESUPUESTO)
        self.assertEqual(decision.modo, "reanudar")
        self.assertEqual(decision.invalidados, ("evidencia:" + ajena.solicitud.id,))
        sembrada = sembrar_reanudacion(exp, decision, False)
        self.assertEqual((sembrada.candidato, sembrada.fallos, sembrada.evidencias,
                          sembrada.subconjunto, sembrada.restantes, sembrada.origen_sha256,
                          sembrada.suite, sembrada.ci, sembrada.costo_infra_s, sembrada.heredadas),
                         (c, fase.fallos, validas, subconjunto, ("check-b",), ORIGEN,
                          fase.suite, fase.ci, 0, 2))
        self.assertEqual((sembrada.pendiente, sembrada.reanudaciones, sembrada.reintentos_lanzador,
                          sembrada.esperar_hasta, sembrada.reenganches, sembrada.registro_reenganche,
                          sembrada.registro_absuelto, sembrada.reanudar, sembrada.continua),
                         (None, 0, 0, None, 0, "", "", "", exp.tren.id))
        # La infraestructura de antes ya está en fila.gastado_s; lo heredado no se vuelve a cobrar.
        self.assertEqual(fila.gastado_s, costo_atribucion(fase.evidencias) + 15.0)
        self.assertEqual(sembrada.presupuesto_s, costo_atribucion(validas) + decision.presupuesto_s)
        self.assertEqual(gasto_propio(sembrada, False), 0)
        nueva = evidencia(c, fallo(3), costo=40.0)
        mas = replace(sembrada, evidencias=sembrada.evidencias + (nueva,), costo_infra_s=7.5)
        self.assertEqual(gasto_propio(mas, False), costo_atribucion((nueva,)) + 7.5)
        with self.assertRaises(ValueError):
            sembrar_reanudacion(exp, replace(decision, modo="rearmar"), False)

    def test_rearmar_invalida_suite_candidato_y_evidencias(self):
        fila, exp = apartado(evidencias=2)
        fase = exp.tren.fase
        decision = decidir_continuacion(fila, exp, previa(fase.candidato.B, ci_vigente=False),
                                        PRESUPUESTO)
        self.assertEqual((decision.modo, decision.candidato), ("rearmar", None))
        self.assertEqual(decision.invalidados,
                         ("suite:" + ORIGEN, "candidato:" + fase.candidato.C)
                         + tuple("evidencia:" + e.solicitud.id for e in fase.evidencias))

    def test_evidencia_vigente_compara_base_candidato_y_origen(self):
        _, exp = apartado()
        fase = exp.tren.fase
        e = fase.evidencias[0]
        self.assertTrue(evidencia_vigente(e, fase))
        for cambio in (dict(base="e" * 40), dict(origen_sha="e" * 40),
                       dict(origen_sha256="otro")):
            self.assertFalse(evidencia_vigente(
                replace(e, resultado=replace(e.resultado, **cambio)), fase))


# Claves de Diagnosticando en cdef1dc3, sin los campos que se omiten vacíos.
CLAVES_DIAGNOSTICANDO = ["_tipo", "candidato", "fallos", "suite", "ci", "presupuesto_s",
                         "evidencias", "pendiente", "subconjunto", "reanudaciones",
                         "esperar_hasta", "reanudar", "costo_infra_s", "restantes",
                         "reintentos_lanzador", "reenganches", "registro_reenganche"]


class SerializacionTests(unittest.TestCase):
    def test_diagnostico_sin_continua_codifica_como_antes(self):
        c = Candidato("b" * 40, ((1, "a" * 40, "c" * 40),), "c" * 40, "d" * 40)
        fase = Diagnosticando(c, (Fallo("u", "f", "solo-candidato"),))
        self.assertEqual(list(datos(fase)), CLAVES_DIAGNOSTICANDO)
        self.assertEqual(list(datos(replace(fase, origen_sha256="o", registro_absuelto="r"))),
                         CLAVES_DIAGNOSTICANDO + ["registro_absuelto", "origen_sha256"])
        esperado = ('{"_tipo": "Diagnosticando", "candidato": {"B": "' + "b" * 40 + '", "C": "'
                    + "c" * 40 + '", "_tipo": "Candidato", "arbol": "' + "d" * 40
                    + '", "eslabones": [[1, "' + "a" * 40 + '", "' + "c" * 40 + '"]]}, "ci": '
                    '"verde", "costo_infra_s": 0, "esperar_hasta": null, "evidencias": [], '
                    '"fallos": [{"_tipo": "Fallo", "check": "", "clase": "solo-candidato", '
                    '"duracion_s": 0, "etapa": "", "firma": "f", "parte": "", "unidad": "u"}], '
                    '"pendiente": null, "presupuesto_s": 0, "reanudaciones": 0, "reanudar": "", '
                    '"reenganches": 0, "registro_reenganche": "", "reintentos_lanzador": 0, '
                    '"restantes": [], "subconjunto": null, "suite": ""}')
        self.assertEqual(codificar(fase), esperado)
        con = replace(fase, continua="lote-origen", heredadas=1)
        self.assertEqual(list(datos(con)), CLAVES_DIAGNOSTICANDO + ["continua", "heredadas"])
        self.assertEqual(desde_datos(json.loads(codificar(con))), con)
        self.assertEqual(desde_datos(json.loads(codificar(fase))), fase)

    def test_estado_apartado_sin_continuacion_no_menciona_campos_nuevos(self):
        fila, exp = apartado(evidencias=2)
        estado = Estado(REPO, exp.entradas, (Tren(exp.tren.id, exp.tren.recibos,
                                                  Terminal("APARTADO", exp)),))
        texto = codificar(estado)
        self.assertNotIn('"continua"', texto)
        self.assertEqual(desde_datos(json.loads(texto)), estado)
        self.assertEqual(codificar(desde_datos(json.loads(texto))), texto)

    def test_continuacion_ida_y_vuelta(self):
        fila, exp = apartado(evidencias=2)
        decision = decidir_continuacion(fila, exp, previa("e" * 40), PRESUPUESTO)
        fila, _ = reapartar(aplicar_continuacion(fila, decision, 5.0), exp, decision)
        fila = aplicar_continuacion(fila, Retener("sin-informacion-nueva"), 7.0)
        crudo = json.loads(codificar(fila))
        self.assertEqual((crudo["_tipo"], crudo["version"]), ("Continuacion", 1))
        self.assertEqual(desde_datos(crudo), fila)
        self.assertEqual(sorted(crudo["intentos"][0]),
                         sorted(["_tipo"] + [f.name for f in fields(IntentoContinuacion)]))


class PropiedadesTests(unittest.TestCase):
    """Trazas generadas de cierres, cambios de base y cambios de head."""
    TRAMO = 60.0
    SEMILLAS = range(400)

    def traza(self, semilla, persistente=False):
        rng = random.Random(semilla)
        filas, expedientes, historia = {}, {}, {}
        main = sha("main", semilla, 0)
        for n in range(rng.randint(1, 3)):
            entregas = miembros(rng.randint(1, 3), ronda=(semilla, n))
            c = candidato(main, entregas, ronda=n)
            fase = diagnostico(c, evidencias=tuple(evidencia(c, fallo(), o)
                                                   for o in ("C", "B")[:rng.randint(0, 2)]))
            exp = expediente(fase, entregas, tren=sha("lote", semilla, n),
                             admitidas=tuple(rng.uniform(0, 100) for _ in entregas))
            fila = abrir_continuacion(REPO, exp, False, "producto", vuelta=0)
            filas[fila.conjunto], expedientes[fila.conjunto] = fila, exp
            historia[fila.conjunto] = [fila]
        for paso_traza in range(40):
            abiertas = [k for k, f in filas.items() if f.estado == "en-curso"]
            self.assertLessEqual(len(abiertas), 1)
            evento = rng.random()
            if persistente or evento < 0.3:
                main = sha("main", semilla, paso_traza + 1)
            if abiertas:
                k = abiertas[0]
                fila, exp = filas[k], expedientes[k]
                decision = self.decisiones[k]
                cierre = rng.choice(("producto-rojo", "75-sin-resultado", "79-vencido",
                                     "verde-parcial", "certificado", "devuelto"))
                if persistente:
                    cierre = "producto-rojo"
                gasto = rng.uniform(0, decision.presupuesto_s + self.TRAMO)
                if cierre in ("certificado", "devuelto"):
                    filas[k] = cerrar_intento(fila, cierre, "producto", gasto, ())
                else:
                    infra = cierre in ("75-sin-resultado", "79-vencido")
                    fallos = ((fallo(),) if persistente or infra or rng.random() < 0.5
                              else (fallo(rng.randint(2, 4)),))
                    filas[k], expedientes[k] = reapartar(
                        fila, exp, decision, fallos=fallos,
                        clase_fin="infraestructura" if infra else "producto",
                        nuevas=0 if infra else rng.randint(0, 2), gasto=gasto,
                        veredicto="pasa" if cierre == "verde-parcial" else "falla")
            else:
                pendientes = sorted((f.antiguedad, k) for k, f in filas.items()
                                    if f.estado == "apartada")
                if not pendientes:
                    break
                k = pendientes[0][1]
                fila, exp = filas[k], expedientes[k]
                obs = previa(main, candidato_verificable=rng.random() < 0.8,
                             ci_vigente=rng.random() < 0.8,
                             conjunto_vigente=persistente or rng.random() < 0.95,
                             autorizado=persistente or rng.random() < 0.97,
                             ventana=not persistente and rng.random() < 0.05,
                             destino_listo=rng.random() < 0.7)
                decision = decidir_continuacion(fila, exp, obs, PRESUPUESTO)
                # Doble despertar: el segundo ve la misma fila y decide lo mismo.
                self.assertEqual(decision, decidir_continuacion(fila, exp, obs, PRESUPUESTO))
                if obs.ventana:
                    self.assertNotIsInstance(decision, Continuar)
                    self.ventanas += decision is None
                if decision is None:
                    continue
                filas[k] = aplicar_continuacion(fila, decision, float(paso_traza))
                if isinstance(decision, Continuar):
                    self.decisiones[k] = decision
                    with self.assertRaises(ValueError):
                        aplicar_continuacion(filas[k], decision, float(paso_traza))
            historia[k].append(filas[k])
        return filas, historia

    def setUp(self):
        self.decisiones = {}
        self.ventanas = 0

    def comprobar(self, historia):
        for k, filas in historia.items():
            primera = filas[0]
            for anterior, fila in zip(filas, filas[1:]):
                self.assertGreaterEqual(fila.gastado_s, anterior.gastado_s)
                self.assertGreaterEqual(len(fila.intentos), len(anterior.intentos))
                self.assertEqual(fila.intentos[:len(anterior.intentos) - 1],
                                 anterior.intentos[:-1])
            for fila in filas:
                self.assertEqual((fila.antiguedad, fila.tope_s, fila.recibos),
                                 (primera.antiguedad, primera.tope_s, primera.recibos))
                self.assertLessEqual(fila.intentos[-1].numero, LIMITE_CONTINUACIONES)
                self.assertLessEqual(fila.gastado_s, fila.tope_s + self.TRAMO)
                self.assertEqual(len(set(fila.huellas)), len(fila.huellas))
                self.assertEqual(tuple(i.numero for i in fila.intentos),
                                 tuple(range(len(fila.intentos))))
                self.assertEqual(len({i.tren for i in fila.intentos}), len(fila.intentos))
                acumulado = 0
                for intento in fila.intentos:
                    # sum() compensa el redondeo desde 3.12; la fila suma de uno en uno.
                    acumulado += intento.gastado_s
                self.assertEqual(fila.gastado_s, acumulado)
                self.assertEqual(id_fila_continuacion(fila), id_fila_continuacion(primera))
                self.assertTrue(all(i.tren == id_continuacion(primera, i.numero)
                                    for i in fila.intentos[1:]))

    def test_trazas_generadas(self):
        estados = set()
        for semilla in self.SEMILLAS:
            with self.subTest(semilla=semilla):
                self.decisiones = {}
                filas, historia = self.traza(semilla)
                self.comprobar(historia)
                estados.update((f.estado, f.motivo) for f in filas.values())
        # Las trazas recorren los finales que importan.
        for esperado in (("cerrada", None), ("cerrada", "conjunto-cambiado"),
                         ("retenida", "continuaciones-agotadas"),
                         ("retenida", "sin-informacion-nueva"), ("retenida", "fallo-persistente")):
            self.assertIn(esperado, estados)
        # Ninguna fila queda retenida por ventana, y las trazas sí esperan por ella.
        self.assertNotIn("ventana", {m for _, m in estados})
        self.assertGreater(self.ventanas, 0)

    def test_fallo_persistente_termina_retenido(self):
        for semilla in self.SEMILLAS:
            with self.subTest(semilla=semilla):
                self.decisiones = {}
                filas, historia = self.traza(semilla, persistente=True)
                self.comprobar(historia)
                for fila in filas.values():
                    self.assertEqual(fila.estado, "retenida")
                    self.assertIn(fila.motivo, ("fallo-persistente", "continuaciones-agotadas"))


class InerciaTests(unittest.TestCase):
    """Con U1 sólo, `continua` no abre ninguna vía de certificación en el reductor."""

    def test_el_reductor_trata_igual_un_diagnostico_sembrado(self):
        rng = random.Random(9726)
        entrega = Entrega(REPO, 5, "a" * 40, "apto", "dirigida")
        vista = VistaPR(5, "a" * 40, apto=True, hallazgos=0, dirigida=True, ci="verde",
                        conflicto=False)
        c = Candidato("b" * 40, ((5, "a" * 40, "c" * 40),), "c" * 40, "d" * 40)
        f = Fallo("unidad", "firma", "solo-candidato", duracion_s=1)
        opciones = [None, "pasa", "falla"]
        vistos = set()
        for _ in range(200):
            evidencias = []
            for objetivo, sha_objetivo in (("C", c.C), ("B", c.B)):
                veredicto = rng.choice(opciones)
                if veredicto is None:
                    continue
                unidad = UnidadRepetida("", f.unidad, "", "definición", tuple(
                    Intento(i, veredicto, f.firma, 1) for i in (1, 2)))
                evidencias.append(Evidencia(Reproduccion(id_reproduccion(f, objetivo, ()), f,
                                                         objetivo, (), 2),
                                            Repeticion(sha_objetivo, c.C, c.B, ORIGEN, (unidad,))))
            fase = Diagnosticando(c, (f,), "suite", presupuesto_s=rng.choice((0, 3, 10)),
                                  evidencias=tuple(evidencias), origen_sha256=ORIGEN,
                                  restantes=rng.choice(((), ("check",))))
            exp = Expediente(Tren("origen", (entrega.recibo,), fase), (), Pausa("necesita-juicio"),
                             ORIGEN, 0, 0, "", POLITICA, conjunto="conjunto")
            decision = Continuar("reanudar", 1, "continuacion", c.B, c.C, "h",
                                 rng.choice((0.5, 5, 50)), ())
            sembrada = sembrar_reanudacion(exp, decision, False)
            salidas = []
            for variante in (sembrada, replace(sembrada, continua=None)):
                estado = Estado(REPO, (Entrada(entrega, 0, Admitido(), 0, tren="continuacion"),),
                                (Tren("continuacion", (entrega.recibo,), variante, fase_desde=1),))
                nuevo, efectos = paso(estado, Observacion(5, c.B, (vista,),
                                                          tren_id="continuacion"))
                salidas.append((replace(nuevo, trenes=tuple(
                    replace(t, fase=replace(t.fase, continua=None))
                    if isinstance(t.fase, Diagnosticando) else t for t in nuevo.trenes)), efectos))
                final = nuevo.trenes[-1].fase
                vistos.add(type(final).__name__ if not isinstance(final, Terminal)
                           else final.resultado)
                if isinstance(final, Certificado):
                    plan = planificar(variante.fallos, (5,), variante.evidencias,
                                      variante.presupuesto_s - variante.costo_infra_s,
                                      heredadas=variante.heredadas)
                    self.assertTrue(plan.terminado and not plan.causas and not variante.restantes)
            self.assertEqual(salidas[0], salidas[1])
        self.assertTrue({"Certificado", "Diagnosticando"} <= vistos, vistos)


if __name__ == "__main__":
    unittest.main()
