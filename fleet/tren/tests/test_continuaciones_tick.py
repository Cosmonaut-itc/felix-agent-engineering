"""SEN-9726 U3: el gancho de continuaciones en el tick real. Git temporal y dobles locales.

La fixture parte de la de apartados con un solo fallo y un presupuesto de
30 s por intento (costo_suite_sana_s = 60): cada repetición cuesta 20 s, así
que cada intento junta una evidencia más y vuelve a apartarse por
presupuesto. La repetición falla en C y pasa en B, como el lanzador falso.
"""
from dataclasses import replace
import json
from pathlib import Path
import unittest
from unittest.mock import patch

import test_activo as activo
import test_apartados
import test_hasito
from test_activo import REPO
from adaptadores.hasito import Hasito
import continuaciones
from dominio import (LIMITE_CONTINUACIONES, RESULTADOS_CUSTODIA, Terminal, clave, continuaciones_usadas,
                     desde_datos, sin_saldo)

HOLGURA = 1e-9


def filas_de(ledger):
    if not ledger.existe_tabla("continuaciones"):
        return []
    return [desde_datos(json.loads(r[0])) for r in ledger.db.execute(
        "SELECT payload FROM continuaciones ORDER BY rowid")]


class Base(unittest.TestCase):
    comando, commit = test_apartados.Apartados.comando, test_apartados.Apartados.commit
    push, remoto = test_apartados.Apartados.push, test_apartados.Apartados.remoto
    ledger, estado = test_apartados.Apartados.ledger, test_apartados.Apartados.estado
    agregar = test_apartados.Apartados.agregar
    eventos = test_apartados.Apartados.eventos
    lineas = activo.ActivoTests.lineas
    cobro_por_corrido = True

    def setUp(self):
        test_apartados.Apartados.setUp(self)
        self.fallos = (activo.F,)
        self.ctx.config.update(continuar_diagnosticos=True, costo_suite_sana_s=60)
        # El lanzador falso decide rojo o verde; la fixture de apartados lo fuerza a pasar.
        real = activo.Contexto.lanzador

        def lanzador(ctx, argv, **kwargs):
            # El falso corre la repetición sobre config["base"]; la real, sobre la
            # base de su origen. Con main movido conviven lotes de las dos bases.
            if "--repetir" in argv and "--base" not in argv:
                fuente = json.loads(Path(argv[argv.index("--repetir") + 1]).read_text())
                with patch.dict(ctx.config, base=fuente["base"]):
                    return real(ctx, argv, **kwargs)
            return real(ctx, argv, **kwargs)
        for objeto, nombre, valor in ((activo, "repeticion_fixture", test_hasito.repeticion_fixture),
                                      (activo.Contexto, "lanzador", lanzador)):
            parche = patch.object(objeto, nombre, valor)
            parche.start()
            self.addCleanup(parche.stop)
        # El adaptador guarda el lanzador del contexto al construirse: uno nuevo, con la config de apartados.
        self.ruta_contexto.write_text(json.dumps(self.ctx.config))
        self.ctx = self.contexto = activo.Contexto(self.ruta_contexto)
        self.ahora = 90
        self.gastos = {}
        # (conjunto, vuelta) de filas escritas por la prueba con un lote que este ledger no tiene.
        self.ajenas = set()
        self.mains = 0
        # C-U3-2: lo que el gancho vio y decidió en el tick, (filas, acción) por llamada.
        # Sólo se junta dentro de tick(); quietos cuenta los ticks en que el gancho no actuó.
        self.gancho, self.quietos = None, 0
        real_preparar, prueba = continuaciones.preparar, self

        def preparar(ledger, repo, estado, observacion, filas, *args, **kwargs):
            accion = real_preparar(ledger, repo, estado, observacion, filas, *args, **kwargs)
            if prueba.gancho is not None:
                prueba.gancho.append((tuple(filas), accion))
            return accion
        parche = patch.object(continuaciones, "preparar", preparar)
        parche.start()
        self.addCleanup(parche.stop)

    def filas(self):
        with self.ledger() as ledger:
            return filas_de(ledger)

    def avanzar_main(self):
        self.mains += 1
        # Un aterrizaje deja en el origen un main que la fuente no tiene.
        self.comando(self.fuente, "fetch", "--quiet", str(self.origen), "+refs/heads/main:refs/remotes/origen/main")
        main = self.commit({"comun": "base\n", f"ajeno-{self.mains}": "cambio\n"}, (self.remoto(),))
        self.push(main, "refs/heads/main")
        # El lanzador falso corre sobre config["base"] cuando el argv no la trae.
        self.ctx.config["base"] = main
        self.ruta_contexto.write_text(json.dumps(self.ctx.config))
        return main

    def tick(self):
        self.ahora += 10
        self.gancho = []
        try:
            self.ctx.tick(self.ahora)
            self.invariantes()
        finally:
            self.gancho = None

    def hasta(self, condicion, maximo=80):
        for _ in range(maximo):
            self.tick()
            if condicion(self.estado(), self.filas()):
                return
        self.fail("no se llegó a la condición: " + repr(self.filas()))

    def invariantes(self):
        """§1.8 sobre el ledger real tras cada tick."""
        estado, filas = self.estado(), self.filas()
        # C-U3-2: un tick en que el gancho decidió y no actuó no deja apartada una fila
        # agotada. Con un CI pendiente las lecturas son inciertas y se espera.
        for vistas, accion in self.gancho or ():
            if (accion is not None or (self.raiz / "ci-pendiente").exists()
                    or any(f.estado == "en-curso" for f in vistas)):
                continue
            agotadas = [f for f in vistas if f.estado == "apartada" and (
                continuaciones_usadas(f) >= LIMITE_CONTINUACIONES or sin_saldo(f.tope_s - f.gastado_s, f.tope_s))]
            self.assertEqual(agotadas, [], "fila agotada apartada sin motivo tras un tick del gancho")
            self.quietos += 1
        trenes = {t.id: t for t in estado.trenes}
        abiertas = [f for f in filas if f.estado != "cerrada"]
        self.assertEqual(len({(f.repo, f.conjunto) for f in abiertas}), len(abiertas), filas)
        self.assertLessEqual(sum(f.estado == "en-curso" for f in filas), 1, filas)
        for f in filas:
            cadena = f.previos + f.intentos
            self.assertAlmostEqual(f.gastado_s, sum(i.gastado_s for i in cadena), delta=HOLGURA * f.tope_s)
            self.assertLessEqual(f.gastado_s, f.tope_s * (1 + HOLGURA), f)
            llave = (f.conjunto, f.vuelta)
            self.assertGreaterEqual(f.gastado_s, self.gastos.get(llave, 0), f)
            self.gastos[llave] = f.gastado_s
            if llave in self.ajenas:
                continue
            # La custodia sigue a la fila: la cadena anterior queda en CONTINUADO
            # mientras la fila vive y la suelta al cerrarse.
            for i in f.intentos[:-1]:
                resultado = trenes[i.tren].fase.resultado
                self.assertEqual(resultado, "CONTINUADO" if f.estado != "cerrada" else "LIBERADO", f)
            ultimo = trenes.get(f.intentos[-1].tren)
            self.assertIsNotNone(ultimo, f)
            if f.estado == "en-curso":
                self.assertNotIsInstance(ultimo.fase, Terminal, f)
            elif f.estado in ("apartada", "retenida"):
                self.assertEqual(ultimo.fase.resultado, "APARTADO", f)
            else:
                self.assertFalse(isinstance(ultimo.fase, Terminal)
                                 and ultimo.fase.resultado in RESULTADOS_CUSTODIA, f)
        # FB-03: lo cobrado a un intento que cerró por producto es lo que corrió su lote.
        # Con repeticiones en paralelo cada tanda cuesta su máximo: lo comprueba Paralelo.
        corrido = self.corrido() if self.cobro_por_corrido else {}
        for f in filas:
            if (f.conjunto, f.vuelta) in self.ajenas or not self.cobro_por_corrido:
                continue
            for i in f.intentos:
                if i.fin in ("apartado", "certificado", "devuelto"):
                    self.assertAlmostEqual(i.gastado_s, corrido.get(i.tren, 0.0), delta=HOLGURA * f.tope_s,
                                           msg=(i, corrido))
        con_fila = {i.tren for f in filas for i in f.intentos}
        for t in estado.trenes:
            if isinstance(t.fase, Terminal) and t.fase.resultado == "CONTINUADO":
                self.assertIn(t.id, con_fila)
        # Un miembro está en un solo lote: el vivo o el APARTADO que lo custodia.
        for e in estado.entradas:
            if e.tren is not None and e.tren in trenes:
                fase = trenes[e.tren].fase
                self.assertTrue(not isinstance(fase, Terminal) or fase.resultado != "CONTINUADO",
                                (e, fase))

    def corrido(self):
        """Lo que corrió de verdad cada lote: sus repeticiones con resultado, como las cobra main.

        Cada una cuesta lo que pidió atribucion.planificar (dos veces la duración
        del fallo, F dura 10 s) o lo que duraron sus intentos, si es más. Las
        heredadas corrieron con el lote anterior y cuentan allí.
        """
        por_lote = {}
        with self.ledger() as ledger:
            for efecto, resultado in ledger.db.execute(
                    "SELECT e.payload, r.payload FROM effects e JOIN effect_results r USING(clave) "
                    "WHERE json_extract(e.payload, '$.tipo') = 'repetir'"):
                repeticion = desde_datos(json.loads(resultado)["observacion"]["repeticion"])
                if type(repeticion).__name__ != "Repeticion":
                    continue
                lote = json.loads(efecto)["datos"][0]
                duracion = sum(i.duracion_s for u in repeticion.unidades for i in u.intentos)
                por_lote[lote] = por_lote.get(lote, 0.0) + max(2 * activo.F.duracion_s, duracion)
        return por_lote

    def contabilidad(self):
        """Con todo cerrado: cada trabajo remoto es una suite de un lote armado o una evidencia propia.

        El nombre remoto no lleva el lote (como en main), así que dos lotes
        pueden repetir nombre; un lanzamiento doble deja una línea de más.
        """
        suites = evidencias = 0
        for t in self.estado().trenes:
            fase = t.fase
            self.assertIsInstance(fase, Terminal)
            diagnostico = fase.expediente.tren.fase
            suites += diagnostico.continua is None
            evidencias += len(diagnostico.evidencias) - diagnostico.heredadas
        trabajos = self.lineas("trabajos.log")
        self.assertEqual(sum(t.startswith("suite-") for t in trabajos), suites, trabajos)
        self.assertEqual(sum(not t.startswith("suite-") for t in trabajos), evidencias, trabajos)

    def resumen(self, fila):
        return [(i.numero, i.modo, i.fin, i.gastado_s, i.presupuesto_s) for i in fila.intentos]


def apartada(estado, filas):
    return any(f.estado == "apartada" for f in filas)


def en_curso(estado, filas):
    return any(f.estado == "en-curso" for f in filas)


def retenida(estado, filas):
    return any(f.estado == "retenida" for f in filas)


class Escenarios(Base):
    def test_reanuda_hasta_agotar_las_continuaciones(self):
        """§4.5 escenario 4 sin cambio de base: el mismo rojo en cada intento."""
        self.hasta(retenida)
        fila, = self.filas()
        self.assertEqual((fila.vuelta, fila.estado, fila.motivo), (0, "retenida", "continuaciones-agotadas"))
        self.assertEqual(self.resumen(fila), [(0, None, "apartado", 20, 30.0),
                                              (1, "reanudar", "apartado", 20, 30.0),
                                              (2, "reanudar", "apartado", 20, 30.0)])
        self.assertEqual((fila.tope_s, fila.gastado_s), (90.0, 60))
        self.assertIsNotNone(fila.retenida_desde)
        estado = self.estado()
        self.assertEqual([t.fase.resultado for t in estado.trenes], ["CONTINUADO", "CONTINUADO", "APARTADO"])
        self.assertEqual([t.id for t in estado.trenes], [i.tren for i in fila.intentos])
        ultimo = estado.trenes[-1]
        self.assertEqual({e.tren for e in estado.entradas}, {ultimo.id})
        # Cada intento hereda lo pagado y cobra aparte sólo lo suyo.
        fase = ultimo.fase.expediente.tren.fase
        self.assertEqual((len(fase.evidencias), fase.heredadas, fase.continua),
                         (3, 2, estado.trenes[1].id))
        # Retenida no sale sola (P4): más ticks no cambian nada.
        antes = self.filas(), self.estado()
        for _ in range(5):
            self.tick()
        self.assertEqual((self.filas(), self.estado()), antes)
        self.assertEqual(len(self.eventos("diagnostico-apartado")), 3)
        self.contabilidad()

    def test_diario_encadenado(self):
        """§4.3: el lote que reanuda vuelve a apartarse y su diario sigue continua.

        El diario sólo se puede juzgar en el paso que aparta, con el ACK sin
        consumir: se intercepta ahí y se prueban también diarios alterados.
        """
        import apartados
        real = apartados.diario
        vistos = []

        def con_suite_propia(db, repo, tren, consumido):
            """El diario de la reanudación con la suite del CONTINUADO copiada como propia."""
            from dominio import Efecto, clave, datos
            suya = clave("suite", tren.id)
            fila = db.execute("SELECT e.payload, r.payload FROM effects e JOIN effect_results r USING(clave) "
                              "WHERE e.clave=?", (clave("suite", tren.fase.continua),)).fetchone()
            self.assertIsNotNone(fila)
            efecto = desde_datos(json.loads(fila[0]))
            resultado = json.loads(fila[1])
            resultado["observacion"]["tren_id"] = tren.id
            db.execute("SAVEPOINT suite_propia")
            try:
                db.execute("INSERT INTO effects VALUES (?, ?, ?)", (suya, repo, json.dumps(datos(
                    Efecto(suya, efecto.tipo, (tren.id,) + tuple(efecto.datos[1:]))))))
                db.execute("INSERT INTO outbox VALUES (?, 'completo')", (suya,))
                db.execute("INSERT INTO effect_results VALUES (?, ?)", (suya, json.dumps(resultado)))
                return real(db, repo, tren, consumido)
            finally:
                db.execute("ROLLBACK TO suite_propia")
                db.execute("RELEASE suite_propia")

        def diario(db, repo, tren, consumido):
            origen = real(db, repo, tren, consumido)
            if tren.fase.continua is not None:
                heredada = tren.fase.evidencias[0]
                ajena = replace(heredada, resultado=replace(heredada.resultado, comando=("ajeno",)))
                alterados = [real(db, repo, replace(tren, fase=replace(tren.fase, **cambio)), consumido)
                             for cambio in (dict(continua=tren.id), dict(continua="otro"),
                                            dict(heredadas=0),
                                            dict(evidencias=tren.fase.evidencias[1:2] + tren.fase.evidencias[:1]
                                                 + tren.fase.evidencias[2:]),
                                            # Una heredada que el CONTINUADO no tenía: la suya con otro comando.
                                            dict(evidencias=(ajena,) + tren.fase.evidencias[1:]))]
                # Un diario de continuación sólo tiene repeticiones: una suite propia no casa.
                alterados.append(con_suite_propia(db, repo, tren, consumido))
                vistos.append((tren, origen, alterados))
            return origen
        with patch.object(apartados, "diario", diario):
            self.hasta(lambda e, f: bool(f) and len(f[0].intentos) == 2)
            self.hasta(apartada)
        estado = self.estado()
        continuado, apartado = estado.trenes
        validos = [v for v in vistos if v[1] is not None]
        self.assertTrue(validos)
        # Otro origen, ninguna heredada, una heredada que el CONTINUADO no tenía o un
        # efecto que no es una repetición, no casan.
        self.assertTrue(all(alterados == [None] * 6 for _, _, alterados in validos), validos)
        tren, origen, _ = validos[-1]
        self.assertEqual(apartado.fase.expediente.tren, tren)
        self.assertEqual(tren.fase.continua, continuado.id)
        self.assertEqual((origen["presupuesto_s"], origen["detectado"], origen["sha256"]),
                         (tren.fase.presupuesto_s, continuado.fase.expediente.detectado,
                          continuado.fase.expediente.sha256))

    def test_main_avanza_antes_de_continuar(self):
        """§4.5 escenario 3: con otra base, la continuación rearma y guarda la base y el candidato reales."""
        self.hasta(apartada)
        main = self.avanzar_main()
        self.hasta(en_curso)
        fila, = self.filas()
        intento = fila.intentos[-1]
        self.assertEqual((intento.modo, intento.base, intento.candidato), ("rearmar", main, None))
        self.hasta(lambda e, f: f[0].intentos[-1].candidato is not None)
        fila, = self.filas()
        lote = next(t for t in self.estado().trenes if t.id == fila.intentos[-1].tren)
        self.assertEqual((fila.intentos[-1].base, fila.intentos[-1].candidato),
                         (lote.fase.candidato.B, lote.fase.candidato.C))
        self.assertEqual(lote.fase.candidato.B, main)
        self.hasta(lambda e, f: f[0].estado != "en-curso")
        fila, = self.filas()
        # El rearmado corrió la suite: el rojo volvió y se diagnosticó de cero,
        # con el presupuesto del intento y no con el saldo de la fila abierta.
        self.assertEqual((fila.intentos[-1].fin, fila.estado), ("apartado", "apartada"))
        lote = next(t for t in self.estado().trenes if t.id == fila.intentos[-1].tren)
        self.assertEqual(lote.fase.expediente.tren.fase.presupuesto_s, fila.intentos[-1].presupuesto_s)
        self.assertGreater(fila.intentos[-1].presupuesto_s, 0)
        self.contabilidad()

    def test_main_avanza_durante_la_continuacion(self):
        """§4.5 escenario 3: el intento en curso sigue con su candidato.

        Como en main, un diagnóstico cuya base se movió no se aparta: se pausa
        para juicio y la fila sigue en curso con su lote vivo. El juicio que
        aborta el lote cierra el intento en el mismo paso y la cadena suelta
        la custodia (pendiente 9).
        """
        from test_juicio import JuicioTests
        self.hasta(en_curso)
        self.avanzar_main()
        self.hasta(lambda e, f: e.pausa is not None)
        estado, (fila,) = self.estado(), self.filas()
        self.assertTrue(estado.pausa.detalle.startswith("presupuesto-agotado:"), estado.pausa)
        self.assertEqual(fila.estado, "en-curso")
        continuado, lote = estado.trenes
        self.assertEqual(continuado.fase.resultado, "CONTINUADO")
        for _ in range(3):
            self.tick()
        self.assertEqual(self.filas(), [fila])
        self.ahora += 10
        codigo, salida = JuicioTests.cli(self, "juicio", "--decision", "abortar", "--motivo", "prueba",
                                         "--tren", lote.id, ahora=self.ahora)
        self.assertEqual(codigo, 0, salida)
        self.tick()
        fila, = self.filas()
        self.assertEqual((fila.estado, fila.intentos[-1].fin, fila.intentos[-1].clase_fin),
                         ("cerrada", "cancelado", "infraestructura"))
        estado = self.estado()
        self.assertEqual(estado.trenes[0].fase.resultado, "LIBERADO")
        self.assertEqual(estado.trenes[0].fase.expediente, continuado.fase.expediente)
        from dominio import apartados as custodia
        self.assertEqual(custodia(estado), ())
        # Los miembros vuelven a la cola y el tren sigue: el conjunto forma otro lote.
        for _ in range(10):
            self.tick()

    def test_fallo_persistente_con_cambio_de_base(self):
        """§4.5 escenario 4 con cambio de base: cada intento rearma y el rojo vuelve."""
        for _ in range(3):
            self.hasta(lambda e, f: bool(f) and f[0].estado in ("apartada", "retenida"))
            if self.filas()[0].estado == "retenida":
                break
            self.avanzar_main()
            self.hasta(lambda e, f: f[0].estado != "apartada")
        self.hasta(retenida)
        fila, = self.filas()
        # El mismo rojo en otra base retiene antes de gastar la segunda continuación.
        self.assertEqual(fila.motivo, "fallo-persistente", self.resumen(fila))
        self.assertEqual([(i.numero, i.modo, i.fin) for i in fila.intentos],
                         [(0, None, "apartado"), (1, "rearmar", "apartado")])
        primero, segundo = fila.intentos
        self.assertTrue(primero.fallos)
        self.assertEqual(segundo.fallos, primero.fallos)
        self.assertNotEqual(segundo.base, primero.base)
        self.contabilidad()


class Certifica(Base):
    """FB-03: el intento cierra al certificar su lote, con lo que ese lote corrió."""

    def cerrado(self, lote, vistas):
        def listo(estado, filas):
            vistas.append(next(t for t in estado.trenes if t.id == lote).fase)
            return filas[0].intentos[-1].fin is not None
        return listo

    def test_el_rearmado_que_certifica_cierra_su_intento_antes_de_aterrizar(self):
        """Main avanza y el rojo ya no está: la continuación rearma, certifica y cierra la fila."""
        from dominio import Certificado, Promoviendo
        self.hasta(apartada)
        (self.raiz / "producto-rojo").unlink()
        main = self.avanzar_main()
        self.hasta(en_curso)
        fila, = self.filas()
        lote = fila.intentos[-1].tren
        self.assertEqual((fila.intentos[-1].modo, fila.intentos[-1].base), ("rearmar", main))
        vistas = []
        self.hasta(self.cerrado(lote, vistas))
        fila, = self.filas()
        ultimo = fila.intentos[-1]
        self.assertEqual((fila.estado, ultimo.numero, ultimo.fin, ultimo.clase_fin),
                         ("cerrada", 1, "certificado", "producto"))
        # El rearmado pasó la suite sin repetir nada: no gastó nada propio.
        self.assertEqual((ultimo.gastado_s, self.corrido().get(lote, 0.0)), (0.0, 0.0))
        self.assertEqual(fila.gastado_s, fila.intentos[0].gastado_s)
        # Cierra al certificar, no al aterrizar: el lote aún no es terminal.
        self.assertIsInstance(vistas[-1], (Certificado, Promoviendo), vistas[-1])
        self.assertEqual(self.estado().trenes[0].fase.resultado, "LIBERADO")
        self.hasta(lambda e, f: isinstance(next(t for t in e.trenes if t.id == lote).fase, Terminal))
        aterrizado = next(t for t in self.estado().trenes if t.id == lote)
        self.assertEqual(aterrizado.fase.resultado, "ATERRIZADO")
        self.assertEqual(self.filas(), [fila])

    def test_al_vencer_el_plazo_el_intento_cierra_en_ese_tick(self):
        """FA-03: el camino del plazo vencido cierra el intento desde lo que el tick juntó.

        En la fixture el lanzador es síncrono: ninguna llegada espera en el outbox
        y el lote sale RELEGADO sin repetición propia. El cobro desde lo juntado,
        con una llegada que cierra, lo prueba Cobro en test_continuaciones_gancho;
        aquí, que este camino da el paso con su estado y su llegada.
        """
        import continuaciones
        import operativo
        from dominio import Diagnosticando, Observacion
        self.hasta(apartada)
        (self.raiz / "producto-rojo").unlink()
        self.hasta(en_curso)
        fila, = self.filas()
        lote = fila.intentos[-1].tren
        self.assertEqual(fila.intentos[-1].modo, "reanudar")
        real_plazo, vencidos = operativo.plazo_progreso_vencido, []
        real_paso, previos = continuaciones.Seguimiento.paso, []

        def plazo(estado, tren, observacion, *args, **kwargs):
            resultado = real_plazo(estado, tren, observacion, *args, **kwargs)
            vencidos.append((tren.id, resultado))
            return resultado

        def paso(seguimiento, nuevo, observacion, previo=None):
            previos.append(previo)
            return real_paso(seguimiento, nuevo, observacion, previo)
        self.ahora += 100000
        with patch.object(operativo, "plazo_progreso_vencido", plazo), \
                patch.object(continuaciones.Seguimiento, "paso", paso):
            self.tick()
        self.assertIn((lote, True), vencidos)
        fila, = self.filas()
        ultimo = fila.intentos[-1]
        self.assertEqual((fila.estado, ultimo.numero, ultimo.fin, ultimo.clase_fin),
                         ("cerrada", 1, "cancelado", "infraestructura"))
        self.assertEqual(next(t for t in self.estado().trenes if t.id == lote).fase, Terminal("RELEGADO"))
        self.assertEqual((ultimo.gastado_s, self.corrido().get(lote, 0.0)), (0.0, 0.0))
        self.assertEqual(self.estado().trenes[0].fase.resultado, "LIBERADO")
        estado, llegada = next(p for p in previos if p is not None)
        self.assertIsInstance(next(t for t in estado.trenes if t.id == lote).fase, Diagnosticando)
        self.assertIsInstance(llegada, Observacion)


class BaseVieja(Base):
    """FA-01: con APTO que declaran su base (lo que pide el README con apartados), main avanza."""

    def declarar(self, base, **cambios):
        for ruta in sorted(self.raiz.glob("apto-*.json")):
            apto = json.loads(ruta.read_text())
            apto.update(dependencias=dict(base=base, completa=True, directas=[]), **cambios)
            ruta.write_text(json.dumps(apto))

    def test_apto_de_la_base_anterior_espera_y_rearma(self):
        self.hasta(apartada)
        self.declarar(self.remoto())
        fila, = self.filas()
        main = self.avanzar_main()
        # Sin recertificar, la fila espera con la custodia: el APTO no se retiró.
        for _ in range(6):
            self.tick()
        self.assertEqual(self.filas(), [fila])
        apartado, = self.estado().trenes
        self.assertEqual(apartado.fase.resultado, "APARTADO")
        self.assertEqual({e.tren for e in self.estado().entradas}, {apartado.id})
        self.declarar(main)
        self.hasta(en_curso)
        fila, = self.filas()
        self.assertEqual((fila.intentos[-1].modo, fila.intentos[-1].base), ("rearmar", main))
        self.assertEqual(self.estado().trenes[0].fase.resultado, "CONTINUADO")

    def test_no_apto_retira_el_conjunto(self):
        self.hasta(apartada)
        recibidas = {e.entrega.recibo: (e.recibida, e.admitida) for e in self.estado().entradas}
        self.assertTrue(all(a is not None for _, a in recibidas.values()), recibidas)
        self.declarar(self.remoto(), veredicto="NO APTO")
        self.tick()
        fila, = self.filas()
        self.assertEqual((fila.estado, fila.motivo), ("cerrada", "autorizacion-retirada"))
        estado = self.estado()
        self.assertEqual(estado.trenes[0].fase.resultado, "LIBERADO")
        # Vuelven a la cola FIFO con su recibida y su admitida (§2.2, criterio 3).
        self.assertEqual({e.entrega.recibo: (e.recibida, e.admitida) for e in estado.entradas}, recibidas)
        self.assertTrue(all(e.tren is None for e in estado.entradas))

    def test_no_apto_en_otra_base_tambien_retira(self):
        self.hasta(apartada)
        self.declarar(self.remoto(), veredicto="NO APTO")
        self.avanzar_main()
        self.tick()
        fila, = self.filas()
        self.assertEqual((fila.estado, fila.motivo), ("cerrada", "autorizacion-retirada"))

    def test_apto_de_otro_head_en_otra_base_retira(self):
        """Un APTO de otro head no autoriza al miembro, aunque también haya quedado en la base anterior."""
        self.hasta(apartada)
        self.declarar(self.remoto(), head="0" * 40)
        self.avanzar_main()
        self.tick()
        fila, = self.filas()
        self.assertEqual((fila.estado, fila.motivo), ("cerrada", "autorizacion-retirada"))

    def test_agotado_se_retiene_aunque_el_apto_sea_de_la_base_anterior(self):
        """C-U3-2 (FA-01 de A, FB-01 de B, ronda 2): sin continuaciones, retiene; no espera la recertificación."""
        def a_punto(estado, filas):
            return bool(filas) and filas[0].estado == "apartada" and len(filas[0].intentos) == 3
        self.hasta(a_punto, 160)
        self.declarar(self.remoto())
        self.avanzar_main()
        for _ in range(6):
            self.tick()
        fila, = self.filas()
        self.assertEqual((fila.estado, fila.motivo), ("retenida", "continuaciones-agotadas"))
        # Retenida conserva la custodia: el conjunto no vuelve a la cola.
        self.assertEqual(self.estado().trenes[-1].fase.resultado, "APARTADO")
        self.assertTrue(all(e.tren is not None for e in self.estado().entradas))

    def test_apto_con_base_de_primer_nivel_en_la_anterior_espera(self):
        """MR03 (FA-03 de A, ronda 2): un APTO sin dependencias, con base en la anterior, también espera."""
        def con_base(base):
            for ruta in sorted(self.raiz.glob("apto-*.json")):
                apto = json.loads(ruta.read_text())
                apto.pop("dependencias", None)
                apto["base"] = base
                ruta.write_text(json.dumps(apto))
        self.hasta(apartada)
        con_base(self.remoto())
        fila, = self.filas()
        main = self.avanzar_main()
        for _ in range(6):
            self.tick()
        self.assertEqual(self.filas(), [fila])
        con_base(main)
        self.hasta(en_curso)
        fila, = self.filas()
        self.assertEqual((fila.intentos[-1].modo, fila.intentos[-1].base), ("rearmar", main))


def duraciones(prueba, duracion_s):
    """Cada intento de la repetición dura duracion_s: dos intentos cuestan max(20, 2 × duracion_s)."""
    real = test_hasito.repeticion_fixture

    def larga(*args, **kwargs):
        resultado = real(*args, **kwargs)
        for unidad in resultado["unidades"]:
            for intento in unidad["intentos"]:
                intento["duracion_s"] = duracion_s
        return resultado
    parche = patch.object(test_hasito, "repeticion_fixture", larga)
    parche.start()
    prueba.addCleanup(parche.stop)


class TopeConBaseVieja(Base):
    """C-U3-2: el tope del conjunto se agota y main avanza con un APTO de la base anterior."""
    declarar = BaseVieja.declarar

    def setUp(self):
        # Antes de la fixture, que fija el lanzador falso con la repetición de test_hasito.
        duraciones(self, 15)
        super().setUp()

    def test_tope_agotado_se_retiene_aunque_el_apto_sea_de_la_base_anterior(self):
        from dominio import LIMITE_CONTINUACIONES, continuaciones_usadas
        self.hasta(apartada)
        # Otra política rearma con el saldo del tope (90 − 30): dos repeticiones de 30 s lo agotan.
        self.ctx.config["costo_suite_sana_s"] = 120
        self.ruta_contexto.write_text(json.dumps(self.ctx.config))
        self.hasta(lambda e, f: f[0].estado == "apartada" and len(f[0].intentos) == 2)
        fila, = self.filas()
        self.assertEqual((fila.gastado_s, fila.tope_s), (90.0, 90.0))
        self.assertEqual(fila.intentos[-1].modo, "rearmar")
        self.assertLess(continuaciones_usadas(fila), LIMITE_CONTINUACIONES)
        self.declarar(self.remoto())
        self.avanzar_main()
        for _ in range(6):
            self.tick()
        fila, = self.filas()
        self.assertEqual((fila.estado, fila.motivo), ("retenida", "presupuesto-de-conjunto-agotado"))


class SoloParalelo(Hasito):
    """El Hasito falso con repeticiones_paralelas = 2 y sin adelantos: cada tanda cuesta su máximo."""
    repeticiones_paralelas = 2


class AdelantosParalelos(SoloParalelo):
    """Además corre en el acto las adelantadas de la tanda, tras la vigente y con su intento de suite.

    Su recibo queda en el registro del adaptador, como el de una repetición
    prelanzada: el bucle del vencimiento lo lee con solo_recibos.
    """

    def adelanto(self, candidato, tren_id, solicitud):
        raiz = self.estado / clave("repetir", tren_id, solicitud.id)
        return "terminado" if any(raiz.glob("intento-*/recibo.json")) else ""

    def adelantar_repeticiones(self, candidato, suite, pedidos, tren_id):
        self.pedidos = (candidato, suite, tuple(pedidos), tren_id)

    def repetir(self, candidato, suite, solicitud, commit, tren_id, intento=0, reanudar="",
                permitir_lanzar=True, *, solo_recibos=False):
        resultado = super().repetir(candidato, suite, solicitud, commit, tren_id, intento, reanudar,
                                    permitir_lanzar, solo_recibos=solo_recibos)
        pedidos, self.pedidos = getattr(self, "pedidos", None), None
        if pedidos and permitir_lanzar and not solo_recibos:
            c, s, lista, t = pedidos
            for otra, otro_commit in lista:
                super().repetir(c, s, otra, otro_commit, t, intento)
        return resultado


class Paralelo(Base):
    """MR14 (FA-05 de A) y S05 (FB-02 de B), ronda 2: el cobro con repeticiones en paralelo en el tick."""
    cobro_por_corrido = False
    adaptador = SoloParalelo

    def setUp(self):
        super().setUp()
        self.ctx.config.update(repeticiones_paralelas=2)
        self.ruta_contexto.write_text(json.dumps(self.ctx.config))
        self.nuevo_contexto()

    def nuevo_contexto(self):
        self.ctx = self.contexto = activo.Contexto(self.ruta_contexto)
        self.ctx.hasito.__class__ = self.adaptador

    def test_el_apartado_cobra_la_tanda_por_su_maximo(self):
        from dominio import costo_atribucion
        self.hasta(apartada)
        fila, = self.filas()
        evidencias = self.estado().trenes[0].fase.expediente.tren.fase.evidencias
        self.assertEqual([e.solicitud.objetivo for e in evidencias], ["C", "B"])
        # C y B son una tanda: 20 s en paralelo, no los 40 s de la suma.
        self.assertEqual((costo_atribucion(evidencias, True), costo_atribucion(evidencias, False)), (20.0, 40.0))
        self.assertEqual((fila.gastado_s, fila.intentos[0].gastado_s), (20.0, 20.0))
        self.hasta(lambda e, f: f[0].estado == "cerrada")
        fila, = self.filas()
        self.assertEqual(self.resumen(fila)[-1], (1, "reanudar", "devuelto", 20.0, 30.0))

    def test_al_vencer_el_bucle_junta_la_tanda_y_cobra_lo_juntado(self):
        """S05: el bucle del vencimiento lee C del outbox y B adelantada, y el mismo paso certifica.

        Main avanza y la continuación rearma. Desde ahí la repetición también
        falla en B: el fallo es de la base y el diagnóstico certifica tras la
        tanda C y B. C dura 30 s y B 20 s: la tanda cuesta 30 s. Si el paso
        partiera del estado de antes de leer, su pendiente sería C, la llegada
        de B no la consumiría y el intento cerraría con 0 s.
        """
        import continuaciones
        from dominio import Certificado, Promoviendo, costo_atribucion
        self.adaptador = AdelantosParalelos
        self.nuevo_contexto()
        self.hasta(apartada)
        real = activo.repeticion_fixture

        def roja(origen, commit, candidato, fallo, valores, **kwargs):
            resultado = real(origen, commit, candidato, fallo, ("falla", "falla"), **kwargs)
            if commit == candidato.C:
                for unidad in resultado["unidades"]:
                    for intento in unidad["intentos"]:
                        intento["duracion_s"] = 15
            return resultado
        parche = patch.object(activo, "repeticion_fixture", roja)
        parche.start()
        self.addCleanup(parche.stop)
        main = self.avanzar_main()
        self.hasta(en_curso)
        fila, = self.filas()
        lote = fila.intentos[-1].tren
        self.assertEqual((fila.intentos[-1].modo, fila.intentos[-1].base), ("rearmar", main))

        class Corte(BaseException):
            pass

        def frontera(nombre, efecto):
            # La primera repetición del lote rearmado es la de C; su efecto adelanta B.
            if (nombre == "resultado-guardado" and getattr(efecto, "tipo", None) == "repetir"
                    and efecto.datos[0] == lote):
                raise Corte()
        for _ in range(20):
            self.ahora += 10
            try:
                self.ctx.tick(self.ahora, frontera=frontera)
            except Corte:
                break
            self.invariantes()
        else:
            self.fail("la repetición de C no llegó al outbox")
        self.nuevo_contexto()
        with self.ledger() as ledger:
            self.assertIn("resultado", [f["estado"] for f in ledger.outbox(REPO)])
        fase = next(t for t in self.estado().trenes if t.id == lote).fase
        self.assertEqual((fase.pendiente.objetivo, fase.evidencias[fase.heredadas:]), ("C", ()))
        real_paso, previos = continuaciones.Seguimiento.paso, []

        def paso(seguimiento, nuevo, observacion, previo=None):
            previos.append(previo)
            return real_paso(seguimiento, nuevo, observacion, previo)
        self.ahora += 100000
        with patch.object(continuaciones.Seguimiento, "paso", paso):
            self.ctx.tick(self.ahora)
        self.invariantes()
        fila, = self.filas()
        ultimo = fila.intentos[-1]
        self.assertEqual((fila.estado, ultimo.fin, ultimo.clase_fin), ("cerrada", "certificado", "producto"))
        self.assertIsInstance(next(t for t in self.estado().trenes if t.id == lote).fase,
                              (Certificado, Promoviendo))
        self.assertEqual(ultimo.gastado_s, 30.0)
        # El paso parte de lo que juntó el bucle: C del outbox, con B por llegar.
        estado, llegada = next(p for p in previos if p is not None)
        juntado = next(t for t in estado.trenes if t.id == lote).fase
        self.assertEqual([e.solicitud.objetivo for e in juntado.evidencias[juntado.heredadas:]], ["C"])
        self.assertEqual(juntado.pendiente.objetivo, "B")
        self.assertEqual(costo_atribucion(juntado.evidencias[juntado.heredadas:]), 30.0)


class Apagada(Base):
    def test_apagada_no_crea_la_tabla_ni_continua(self):
        self.ctx.config["continuar_diagnosticos"] = False
        for _ in range(40):
            self.tick()
        self.assertEqual([t.fase.resultado for t in self.estado().trenes], ["APARTADO"])
        with self.ledger() as ledger:
            self.assertFalse(ledger.existe_tabla("continuaciones"))
        self.assertFalse(self.eventos("continuacion-sin-fila"))

    def test_omitida_es_apagada(self):
        del self.ctx.config["continuar_diagnosticos"]
        for _ in range(40):
            self.tick()
        with self.ledger() as ledger:
            self.assertFalse(ledger.existe_tabla("continuaciones"))

    def test_apartado_previo_se_adopta_al_encender(self):
        """Un APARTADO de antes de encender abre su fila por el camino de apartar, con su tope."""
        self.ctx.config["continuar_diagnosticos"] = False
        for _ in range(40):
            self.tick()
        apartado, = self.estado().trenes
        presupuesto = apartado.fase.expediente.tren.fase.presupuesto_s
        self.ctx.config.update(continuar_diagnosticos=True, costo_suite_sana_s=600)
        self.tick()
        fila, = self.filas()
        # El tope es el de la política que acotó el diagnóstico (pendiente 3), no la vigente.
        self.assertEqual((fila.estado, fila.tope_s, fila.intentos[0].presupuesto_s),
                         ("apartada", 3 * presupuesto, presupuesto))
        self.assertEqual(fila.intentos[0].tren, apartado.id)

    def test_continuar_sin_apartar_no_enciende_el_gancho(self):
        """MR15 (A, ronda 2): continuar_diagnosticos sin apartar_diagnosticos no continúa nada."""
        self.hasta(apartada)
        filas = self.filas()
        self.ctx.config["apartar_diagnosticos"] = False
        self.ruta_contexto.write_text(json.dumps(self.ctx.config))
        for _ in range(6):
            self.tick()
        self.assertEqual(self.filas(), filas)
        self.assertEqual([t.fase.resultado for t in self.estado().trenes], ["APARTADO"])


if __name__ == "__main__":
    unittest.main()
