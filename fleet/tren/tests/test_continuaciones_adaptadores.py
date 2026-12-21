"""SEN-9726 U4: un lote que continúa a otro mira la suite del primero de la cadena (§4.4).

continua es el predecesor inmediato; la suite y sus adelantos son del lote
que no continúa a nadie. Se prueba en el tick real con Hasito y con Jale, a
profundidad 1 y 2, y se espía la consulta del paso que aparta: en ese mismo
instante, con los archivos que dejó el lanzador falso, se evalúan las
variantes ajenas (el predecesor, otra cadena del mismo PR, otro conjunto).
"""
from dataclasses import replace
import json
from pathlib import Path
import shlex
import subprocess
import sys
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import test_activo as activo
import test_continuaciones_tick as tick
import test_hasito
import test_jale
import apartados
from adaptadores.jale import Jale
from dominio import Candidato, clave

OTRO_CONJUNTO = "lote-de-otro-conjunto"

# El productor falso de Jale con el rojo del falso de Hasito: falla si el commit
# contiene el head del miembro «2» y existe producto-rojo. La suite da una unidad
# de 10 s; la repetición falla o pasa según el commit.
ROJO_POR_COMMIT = r'''
if (raiz / 'causal.json').exists():
    import subprocess
    datos = json.loads((raiz / 'causal.json').read_text())
    rojo = (raiz / 'producto-rojo').exists() and subprocess.run(
        ['git', '--git-dir=' + datos['git'], 'merge-base', '--is-ancestor', datos['head'], sha],
        capture_output=True).returncode == 0
    roja = (raiz / 'unidad-roja').read_text() if (raiz / 'unidad-roja').exists() else 'src/u0.contract.test.ts'
    if filtros:
        f = dict(estados=['falla' if rojo and u == roja else 'pasa' for u in filtros])
    elif rojo:
        f = dict(estados=['falla'], cambiar=dict(unidades=[dict(
            unidad=roja, resultado='falla', duracion_s=10, firma='sha256:' + 'a' * 64, fallidas=1)]))
    else:
        f = {}
'''


class Espia:
    """Mezcla para Base: espía sin_adelantos_pendientes del adaptador del contexto."""

    def espiar(self):
        clase = type(self.ctx.hasito)
        real = clase.sin_adelantos_pendientes
        self.consultas, self.ajenos, prueba = [], {}, self

        def espia(adaptador, tren, intentos=None, **cadena):
            resultado = real(adaptador, tren, intentos, **cadena)
            origen = cadena.get("origen")
            if origen is not None:
                variantes = prueba.variantes(adaptador, real, tren, intentos, origen)
            else:
                # Sin continuación, un origen no se admite aunque nada lo contradiga.
                variantes = {"origen-sin-continuacion": real(adaptador, tren, None, origen="lote-inexistente")}
            prueba.consultas.append((tren, dict(cadena), resultado, variantes))
            return resultado
        parche = patch.object(clase, "sin_adelantos_pendientes", espia)
        parche.start()
        self.addCleanup(parche.stop)

    def variantes(self, adaptador, real, tren, intentos, origen):
        fase = tren.fase
        con_suite = lambda ruta: replace(tren, fase=replace(fase, suite=ruta))
        variantes = {
            "sin-origen": real(adaptador, tren, intentos),
            "propio": real(adaptador, tren, intentos, origen=tren.id),
            "otra-ruta": real(adaptador, con_suite(fase.suite + ".otra"), intentos, origen=origen),
        }
        if fase.continua != origen:
            variantes["predecesor"] = real(adaptador, tren, intentos, origen=fase.continua)
        for nombre, (lote, suite) in self.ajenos.items():
            variantes[nombre + ":origen"] = real(adaptador, tren, intentos, origen=lote)
            variantes[nombre + ":suite"] = real(adaptador, con_suite(suite), intentos, origen=origen)
            variantes[nombre + ":ambos"] = real(adaptador, con_suite(suite), intentos, origen=lote)
        # Lo que la cadena no puede tener: el lote que reanuda, una suite o adelantos
        # propios, o un registro propio de una heredada; el origen, lo que su
        # adaptador rechaza.
        for nombre, (ruta, crear) in self.prohibidos(adaptador, tren, origen).items():
            variantes[nombre] = con_ruta(ruta, crear, lambda: real(adaptador, tren, intentos, origen=origen))
        variantes.update(self.extra(adaptador, real, tren, intentos, origen))
        return variantes

    def extra(self, adaptador, real, tren, intentos, origen):
        return {}

    def comprobar_cadena(self, consultas, cadena, origen):
        """Cada lote de cadena tras el primero se consultó con origen y lo aceptó; las variantes no."""
        por_lote = {}
        for tren, kwargs, resultado, variantes in consultas:
            por_lote.setdefault(tren.id, []).append((tren, kwargs, resultado, variantes))
        primero = por_lote[cadena[0]]
        self.assertEqual({tuple(k) for _, k, _, _ in primero}, {()}, primero)
        self.assertIs(primero[-1][2], True)
        for profundidad, lote in enumerate(cadena[1:], 1):
            vistas = por_lote[lote]
            tren = vistas[-1][0]
            self.assertEqual(tren.fase.continua, cadena[profundidad - 1])
            self.assertEqual([k for _, k, _, _ in vistas], [{"origen": origen}] * len(vistas))
            self.assertIs(vistas[-1][2], True, vistas)
            yield profundidad, vistas[-1][3]
        for tren, _, _, variantes in consultas:
            self.assertTrue(variantes)
            self.assertEqual({n: v for n, v in variantes.items() if v is not (n in ACEPTADAS)}, {},
                             (tren.id, variantes))


# Las variantes que deben aceptarse; las demás deben rechazarse.
ACEPTADAS = {"adelanto-del-origen"}


def con_ruta(ruta, crear, consulta):
    """consulta() con ruta creada (crear: "directorio" o "archivo"); la deja como estaba."""
    creadas = [p for p in (ruta, *ruta.parents) if not p.exists()]
    if crear == "archivo":
        ruta.parent.mkdir(parents=True, exist_ok=True)
        ruta.write_text("{}")
    else:
        ruta.mkdir(parents=True)
    try:
        return consulta()
    finally:
        for p in creadas:
            p.unlink() if p.is_file() else p.rmdir()


class Comun(Espia):
    def lotes(self):
        fila, = self.filas()
        return [i.tren for i in fila.intentos]

    def diagnostico(self, lote):
        tren = next(t for t in self.estado().trenes if t.id == lote)
        return tren.fase.expediente.tren

    def test_profundidad_1_y_2(self):
        """La suite del origen vale a profundidad 1 y 2; el predecesor, el propio y los ajenos no."""
        self.espiar()
        self.hasta(tick.apartada)
        self.ajenos[OTRO_CONJUNTO] = self.otro_conjunto()
        self.hasta(tick.retenida)
        fila, = self.filas()
        self.assertEqual((fila.motivo, [i.modo for i in fila.intentos]),
                         ("continuaciones-agotadas", [None, "reanudar", "reanudar"]))
        cadena = self.lotes()
        vistas = dict(self.comprobar_cadena(self.consultas, cadena, cadena[0]))
        self.assertEqual(sorted(vistas), [1, 2])
        # A profundidad 2 el predecesor es otro lote que el origen, y no tiene la suite (MA33).
        self.assertIn("predecesor", vistas[2])
        self.assertNotIn("predecesor", vistas[1])
        self.assertIn(OTRO_CONJUNTO + ":ambos", vistas[1])
        with self.ledger() as ledger:
            ultimo = self.diagnostico(cadena[2])
            self.assertEqual(apartados.origen_cadena(ledger.db, activo.REPO, ultimo), cadena[0])
            for continua in ("otro", OTRO_CONJUNTO, ultimo.id):
                ajeno = replace(ultimo, fase=replace(ultimo.fase, continua=continua))
                self.assertIsNone(apartados.origen_cadena(ledger.db, activo.REPO, ajeno), continua)
            # Una heredada que el predecesor no tenía rompe la cadena aunque continua sea él.
            heredada = ultimo.fase.evidencias[0]
            ajena = replace(heredada, resultado=replace(heredada.resultado, comando=("ajeno",)))
            otra = replace(ultimo, fase=replace(ultimo.fase, evidencias=(ajena,) + ultimo.fase.evidencias[1:]))
            self.assertIsNone(apartados.origen_cadena(ledger.db, activo.REPO, otra))

    def test_otra_cadena_del_mismo_pr(self):
        """Main avanza: el rearmado abre otra suite y la reanudación sigue a esa, no a la primera."""
        self.espiar()
        self.hasta(tick.apartada)
        primero, = self.lotes()
        self.ajenos["cadena-anterior"] = (primero, self.diagnostico(primero).fase.suite)
        self.avanzar_main()
        self.otra_unidad()
        self.hasta(tick.retenida)
        fila, = self.filas()
        self.assertEqual((fila.motivo, [i.modo for i in fila.intentos]),
                         ("continuaciones-agotadas", [None, "rearmar", "reanudar"]), fila)
        _, rearmado, reanudado = self.lotes()
        self.assertIsNone(self.diagnostico(rearmado).fase.continua)
        vistas = dict(self.comprobar_cadena(self.consultas, [rearmado, reanudado], rearmado))
        self.assertIn("cadena-anterior:ambos", vistas[1])

    def test_sin_origen_no_aparta(self):
        """Si la cadena no casa, apartar no consulta al adaptador y no aparta: el lote espera juicio, como en main."""
        self.espiar()
        self.hasta(tick.apartada)
        with patch.object(apartados, "origen_cadena", return_value=None) as origen:
            self.hasta(lambda e, f: e.pausa is not None)
        self.assertTrue(origen.called)
        estado, (fila,) = self.estado(), self.filas()
        self.assertEqual(fila.estado, "en-curso")
        self.assertTrue(estado.pausa.detalle.startswith("presupuesto-agotado:"), estado.pausa)
        self.assertEqual([k for _, k, _, _ in self.consultas], [{}] * len(self.consultas))
        self.assertEqual({t.id for t, _, _, _ in self.consultas}, {fila.intentos[0].tren})


class OrigenCadena(unittest.TestCase):
    """origen_cadena con expediente_continuado doble: hasta el lote que no continúa a nadie."""

    def lote(self, ident, continua=None):
        return SimpleNamespace(id=ident, fase=SimpleNamespace(continua=continua))

    def origen(self, tren, trenes=None, error=None):
        llamadas = []

        def expediente(db, repo, t):
            llamadas.append(t.id)
            if len(llamadas) > 10:
                raise RuntimeError("la cadena no termina")
            if error is not None:
                raise error
            anterior = (trenes or {}).get(t.fase.continua)
            return None if anterior is None else SimpleNamespace(tren=anterior)
        with patch.object(apartados, "expediente_continuado", expediente):
            return apartados.origen_cadena(None, activo.REPO, tren), llamadas

    def test_sigue_continua_hasta_el_primero(self):
        a = self.lote("a")
        b = self.lote("b", "a")
        c = self.lote("c", "b")
        trenes = {"a": a, "b": b}
        self.assertEqual(self.origen(a, trenes), ("a", []))
        self.assertEqual(self.origen(b, trenes), ("a", ["b"]))
        self.assertEqual(self.origen(c, trenes), ("a", ["c", "b"]))

    def test_lo_que_no_casa_da_none(self):
        self.assertEqual(self.origen(self.lote("c", "b"), {}), (None, ["c"]))
        x, y = self.lote("x", "y"), self.lote("y", "x")
        self.assertEqual(self.origen(x, {"x": x, "y": y}), (None, ["x", "y"]))
        self.assertEqual(self.origen(x, {"x": x, "y": x})[0], None)
        for error in (ValueError("ilegible"), KeyError("campo"), TypeError("tipo"), IndexError("fila"),
                      AttributeError("fase")):
            with self.subTest(error=type(error).__name__):
                self.assertEqual(self.origen(self.lote("c", "b"), error=error), (None, ["c"]))


class Hasito(Comun, tick.Base):
    def setUp(self):
        super().setUp()

        def repeticion(origen, commit, candidato, fallo, valores):
            # La unidad la pone la suite que se repite, como en el lanzador real.
            fila = json.loads(Path(origen).read_text())["solo_candidato"][0]
            return test_hasito.repeticion_fixture(origen, commit, candidato,
                                                  replace(fallo, unidad=fila["unidad"]), valores)
        parche = patch.object(activo, "repeticion_fixture", repeticion)
        parche.start()
        self.addCleanup(parche.stop)

    def prohibidos(self, adaptador, tren, origen):
        return {"suite-propia": (adaptador.estado / clave("suite", tren.id), "directorio"),
                "adelantos-propios": (adaptador.adelantos(tren.id), "directorio"),
                "intento-no-decimal": (adaptador.estado / clave("suite", origen) / "intento-x", "directorio")}

    def extra(self, adaptador, real, tren, intentos, origen):
        """Un adelanto de la suite del origen, confirmado por ella: se acepta; de otro lote, no.

        Como test_apartados.test_hasito_recibo_adelantado: la suite del origen
        pasa a haber corrido con --adelantar el tiempo de la consulta.
        """
        c = tren.fase.candidato
        cero = adaptador.estado / clave("suite", origen) / "intento-0"
        guardados = {n: (cero / n).read_bytes() for n in ("solicitud.json", "recibo.json")}
        recibo = json.loads(guardados["recibo.json"])
        argv = recibo["argv"] + ["--adelantar"]
        carpeta = adaptador.adelantos(origen) / clave(c.B, c.C)
        creadas = [p for p in (carpeta, *carpeta.parents) if not p.exists()]
        variantes = {}
        try:
            (cero / "solicitud.json").write_text(json.dumps(argv))
            (cero / "recibo.json").write_text(json.dumps(dict(recibo, argv=argv)))
            carpeta.mkdir(parents=True)
            for nombre, lote in (("adelanto-del-origen", origen), ("adelanto-de-otro-lote", tren.id)):
                (carpeta / "solicitud.json").write_text(json.dumps(dict(tren=lote, B=c.B, C=c.C, argv=argv)))
                variantes[nombre] = real(adaptador, tren, intentos, origen=origen)
        finally:
            for n, contenido in guardados.items():
                (cero / n).write_bytes(contenido)
            (carpeta / "solicitud.json").unlink(missing_ok=True)
            for p in creadas:
                p.rmdir()
        return variantes

    def otro_conjunto(self):
        """La suite roja de otro lote, de otro candidato, corrida con el lanzador falso."""
        causal = dict(self.ctx.config["miembros"])["2"]
        ruta, resultado = self.ctx.hasito.suite(Candidato(self.B, (), causal, "d" * 40), OTRO_CONJUNTO)
        self.assertEqual(resultado.veredicto, "rojo")
        return OTRO_CONJUNTO, ruta

    def otra_unidad(self):
        self.fallos = (replace(activo.F, unidad="unidad-otra"),)


class Jales(Comun, tick.Base):
    """El mismo tick con el adaptador Jale y su productor falso; los nombres test_jale_ dan las unidades."""
    cobro_por_corrido = False

    def setUp(self):
        super().setUp()
        # Como test_apartados con los test_jale_, y con los padres por posición de avanzar_main.
        commit, archivos = tick.Base.commit, {f"src/u{n}.contract.test.ts": "fixture" for n in range(10)}
        self.commit = lambda otros, *args, **kw: commit(self, {**archivos, **otros}, *args, **kw)
        ancla = "rutas = filtros or ("
        self.assertEqual(test_jale.PRODUCTOR.count(ancla), 1)
        productor = self.raiz / "productor.py"
        productor.write_text(test_jale.PRODUCTOR.replace(ancla, ROJO_POR_COMMIT + ancla))
        lanzador = self.raiz / "local.sh"
        lanzador.write_text("exec " + shlex.join([sys.executable, str(productor), str(self.raiz)])
                            + ' "$@"\n')
        (self.raiz / "plan.json").write_text("[{}]")
        (self.raiz / "causal.json").write_text(json.dumps(dict(
            git=str(self.ctx.git.ruta), head=dict(self.ctx.config["miembros"])["2"])))
        self.ctx.config.update(adaptador="jale", repeticiones_paralelas=1,
                               pre_aterrizaje={"comando": [sys.executable], "plazo_s": 10})
        self.ruta_contexto.write_text(json.dumps(self.ctx.config))
        gancho = patch("preaterrizaje.invocar", return_value="seguir")
        gancho.start()
        self.addCleanup(gancho.stop)
        self.ctx.hasito = Jale(lanzador, git=self.ctx.git, modos=("contract",), host="desktop",
                               repeticiones_paralelas=1)
        self.procesos = []
        iniciar = subprocess.Popen

        def conservar(*args, **kwargs):
            proceso = iniciar(*args, **kwargs)
            self.procesos.append(proceso)
            self.addCleanup(proceso.wait, timeout=30)
            return proceso
        procesos = patch("subprocess.Popen", side_effect=conservar)
        procesos.start()
        self.addCleanup(procesos.stop)

    def esperar(self):
        for proceso in self.procesos:
            proceso.wait(timeout=30)

    def tick(self):
        # El productor corre aparte: cada tick ve terminado lo que lanzó el anterior.
        self.esperar()
        super().tick()

    def prohibidos(self, adaptador, tren, origen):
        heredada = tren.fase.evidencias[0].solicitud
        return {"suite-propia": (adaptador.estado / clave("suite", tren.id), "directorio"),
                "heredada-con-registro-propio": (adaptador.estado / clave("repetir", tren.id, heredada.id),
                                                 "directorio"),
                "aplazado-del-origen": (adaptador.archivo_prelanzamiento_aplazado(origen), "archivo")}

    def otro_conjunto(self):
        causal = dict(self.ctx.config["miembros"])["2"]
        candidato = Candidato(self.B, (), causal, "d" * 40)
        for _ in range(50):
            recibo = self.ctx.hasito.suite(candidato, OTRO_CONJUNTO)
            if isinstance(recibo, tuple):
                break
            self.esperar()
            time.sleep(0.05)
        ruta, resultado = recibo
        self.assertEqual(resultado.veredicto, "rojo")
        return OTRO_CONJUNTO, ruta

    def otra_unidad(self):
        (self.raiz / "unidad-roja").write_text("src/u1.contract.test.ts")

    def test_jale_profundidad_1_y_2(self):
        Comun.test_profundidad_1_y_2(self)

    def test_jale_otra_cadena_del_mismo_pr(self):
        Comun.test_otra_cadena_del_mismo_pr(self)

    def test_jale_sin_origen_no_aparta(self):
        Comun.test_sin_origen_no_aparta(self)

    # Sin el prefijo test_jale_ los commits no traen las unidades de Jale.
    test_profundidad_1_y_2 = test_otra_cadena_del_mismo_pr = test_sin_origen_no_aparta = None

