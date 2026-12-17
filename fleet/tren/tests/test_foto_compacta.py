"""SEN-8955: retiro por carril y continuidad de los lectores."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from dataclasses import replace
import json
import os
from pathlib import Path
import shutil
from threading import Event, current_thread
from unittest.mock import patch

from test_tren import Aislado, BASE, REPO, cli, entrega, observacion, vista
from dominio import (Admitido, Congelado, Efecto, Entrada, Estado, Motivo, Pausa,
                     Rechazado, Terminal, Tren, clave, datos, paso, rearmar)
from git_ops import GitTren
from ledger import Ledger, directorio_estado, filas_latencia, filas_medicion, lectura_medicion
from observador import Falso
from sombra import paso_sombra


DIA_S = 86400
ORIGEN = 1735689600
CUT = ORIGEN + DIA_S


def cerrados(cantidad, resultado="ATERRIZADO"):
    entradas = tuple(Entrada(entrega(pr), ORIGEN - 10, Admitido(), ORIGEN - 9,
                             tren=clave("cerrado", pr)) for pr in range(1, cantidad + 1))
    trenes = tuple(Tren(e.tren, (e.entrega.recibo,), Terminal(resultado)) for e in entradas)
    return Estado(REPO, entradas, trenes)


def payload(ledger, tipo="operativo"):
    fila, = ledger.db.execute(
        "SELECT payload FROM events WHERE repo=? AND tipo=? ORDER BY seq DESC LIMIT 1",
        (REPO, tipo)).fetchone()
    return fila


class FotoCompactaTests(Aislado):
    @patch("ledger.TRAMO_EVENTOS", 1)
    def test_los_tramos_conservan_el_payload_de_la_vista(self):
        ledger = self.ledger()
        for valor in ("é" * 64, b"\xff" * 64, "", b"", "é" * 64):
            ledger.db.execute("INSERT INTO events(repo,tipo,instante,payload) VALUES (?,?,?,?)",
                              (REPO, "prueba", ORIGEN, valor))
        originales = [dict(fila) for fila in ledger.db.execute("SELECT * FROM events ORDER BY seq")]
        self.assertEqual(list(filas_medicion(REPO)[1]), originales)

    def test_ledger_nuevo_guarda_fotos_compactas_en_v4(self):
        ledger = self.ledger()
        estado = cerrados(1)
        ledger.guardar_paso(estado, (), ORIGEN)
        ledger.guardar_paso(estado, (), CUT + 1)
        self.assertTrue(json.loads(payload(ledger))["foto_compacta"])
        self.assertEqual(ledger.db.execute("PRAGMA user_version").fetchone()[0], Ledger.VERSION)

    def test_ledger_v3_se_actualiza_antes_de_guardar_una_foto_compacta(self):
        estado = cerrados(1)
        with closing(Ledger()) as ledger:
            ledger.db.execute("PRAGMA user_version=3")
            ledger.guardar_paso(estado, (), ORIGEN)
            self.assertNotIn("foto_compacta", json.loads(payload(ledger)))
        ruta = directorio_estado() / "ledger.sqlite3"
        antes = ruta.read_bytes()
        with lectura_medicion() as db:
            self.assertEqual(db.execute("PRAGMA user_version").fetchone()[0], 3)
        self.assertEqual(ruta.read_bytes(), antes)

        with closing(Ledger()) as ledger:
            self.assertEqual(ledger.db.execute("PRAGMA user_version").fetchone()[0], Ledger.VERSION)
            ledger.guardar_paso(estado, (), CUT + 1)
            self.assertTrue(json.loads(payload(ledger))["foto_compacta"])
            self.assertEqual(ledger.estado(REPO, historia=True), estado)

    def test_compactar_v3_solo_eleva_la_version(self):
        from compactacion_ledger import compactar

        with closing(Ledger()) as ledger:
            ledger.db.execute("PRAGMA user_version=3")
            ledger.guardar_paso(cerrados(1), (), ORIGEN)
            tablas = list(ledger.db.iterdump())
        estimacion = compactar(seco=True)
        self.assertEqual(compactar(), (0, {"estado": "compactado"}))
        with lectura_medicion() as db:
            self.assertEqual(db.execute("PRAGMA user_version").fetchone()[0], Ledger.VERSION)
            self.assertEqual(list(db.iterdump()), tablas)
        self.assertEqual(compactar(seco=True), estimacion)
        self.assertEqual(compactar(), (0, {"estado": "ya-compactado"}))

    def test_retiro_no_reimporta_custodia_ni_acepta_otra_evidencia(self):
        ledger = self.ledger()
        estado = cerrados(1)
        e, = estado.entradas
        ledger.entregar(e.entrega, e.recibida)
        ledger.guardar_paso(estado, (), ORIGEN)
        ledger.guardar_paso(estado, (), CUT)
        self.assertEqual(json.loads(payload(ledger))["estado"], datos(estado))
        ledger.guardar_paso(estado, (), CUT + 1)
        self.assertEqual(json.loads(payload(ledger))["estado"], datos(Estado(REPO)))

        nueva = entrega(2)
        ledger.entregar(nueva, CUT + 2)
        with closing(Ledger()) as reabierto:
            self.assertEqual(reabierto.estado(REPO, operativo=True).entradas,
                             (Entrada(nueva, CUT + 2),))
            self.assertEqual(reabierto.estado(REPO, operativo=True, historia=True).entradas,
                             (*estado.entradas, Entrada(nueva, CUT + 2)))
            self.assertEqual(reabierto.estado_operativo_hasta(REPO, CUT + 1), estado)
            eventos = reabierto.ultimos_eventos(REPO)
            self.assertEqual(reabierto.entregar(e.entrega, CUT + 3), e.entrega.recibo)
            with self.assertRaisesRegex(ValueError, "referencias distintas"):
                reabierto.entregar(replace(e.entrega, apto="/evidencia/distinta"), CUT + 3)
            self.assertEqual(reabierto.ultimos_eventos(REPO), eventos)

    def test_rearmar_misma_base_y_recibo_no_reutiliza_lote_ni_efecto(self):
        ledger = self.ledger()
        entrega_original = entrega()
        ledger.entregar(entrega_original, ORIGEN - 1)
        armado, efectos = paso(ledger.estado(REPO), observacion(ahora=ORIGEN))
        primero, = armado.trenes
        rearmado = rearmar(armado, primero)
        ledger.sombra(rearmado, (), ORIGEN)
        ledger.sombra(rearmado, (), CUT + 1)
        self.assertEqual(json.loads(payload(ledger, "sombra"))["estado"]["trenes"], [])

        args = cli.parser().parse_args(("tick", "--repo", REPO, "--seco"))
        codigo, respuesta = cli.ejecutar(args, Falso(observacion()), CUT + 2)
        self.assertEqual(codigo, 0)
        plan = respuesta["plan"]
        recibos = [entrega_original.recibo]
        self.assertEqual(plan["estado"]["trenes"][-1]["id"],
                         clave("tren", REPO, BASE, tuple(recibos), 1))
        self.assertEqual(plan["estado"]["trenes"][-1]["recibos"], recibos)
        self.assertTrue({e["clave"] for e in plan["efectos"]}.isdisjoint(
            e.clave for e in efectos))

    def test_tick_activo_continua_desde_foto_compacta(self):
        ledger = self.ledger()
        estado = cerrados(3)
        for entrada in estado.entradas:
            ledger.entregar(entrada.entrega, entrada.recibida)
        ledger.guardar_paso(estado, (), ORIGEN)
        ledger.guardar_paso(estado, (), CUT + 1)
        self.assertTrue(json.loads(payload(ledger))["foto_compacta"])
        self.assertEqual(ledger.estado(REPO), Estado(REPO))

        config = self.raiz / "config"
        inscritos = config / "pao-tren/inscritos"
        inscritos.parent.mkdir(parents=True)
        inscritos.write_text(f"{REPO} activo\n")
        args = cli.parser().parse_args(("tick", "--repo", REPO))
        instante = CUT + 2
        with patch.dict(os.environ, XDG_CONFIG_HOME=str(config)):
            codigo, respuesta = cli.ejecutar(args, Falso(observacion(0, ahora=instante)),
                                             instante, GitTren(str(self.raiz / "git")),
                                             adaptador=object())
        self.assertEqual(codigo, 0, respuesta)
        self.assertTrue(json.loads(payload(ledger))["foto_compacta"])
        self.assertEqual(ledger.estado(REPO, historia=True), estado)
        instante_guardado, = ledger.db.execute(
            "SELECT max(instante) FROM events WHERE repo=? AND tipo='operativo'", (REPO,)).fetchone()
        self.assertEqual(instante_guardado, instante)
        primera = estado.entradas[0].entrega
        eventos = ledger.ultimos_eventos(REPO)
        self.assertEqual(ledger.entregar(primera, CUT + 3), primera.recibo)
        self.assertEqual(ledger.ultimos_eventos(REPO), eventos)

    def test_foto_del_mismo_tamano_con_mas_historia_terminal(self):
        ledger = self.ledger()
        fotos = []
        for instante, cantidad in ((ORIGEN, 30), (ORIGEN + 2 * DIA_S, 300)):
            estado = cerrados(cantidad)
            ledger.guardar_paso(estado, (), instante)
            ledger.guardar_paso(estado, (), instante + DIA_S + 1)
            fotos.append(payload(ledger))
            self.assertEqual(ledger.estado_operativo_hasta(REPO, instante + DIA_S + 1), estado)
        self.assertEqual(fotos[0], fotos[1])

    def test_pausa_y_feedback_retienen_referencias_activas(self):
        ledger = self.ledger()
        estado = cerrados(3)
        primero, citado, otros = estado.trenes
        citado = replace(citado, fase=Terminal("REARMAR"))
        estado = replace(estado, trenes=(primero, citado, otros), pausa=Pausa("escritor-externo"))
        efecto = Efecto("aviso", "avisar-aterrizaje", (primero.id, *primero.recibos))
        ledger.guardar_paso(estado, (efecto,), ORIGEN)
        pausa = ledger.origen_pausa(REPO)
        ledger.guardar_paso(estado, (), CUT + 1)
        compacto = ledger.estado(REPO)
        self.assertEqual(compacto.trenes, (primero, citado))
        self.assertEqual(compacto.entradas, estado.entradas[:2])
        self.assertEqual(ledger.origen_pausa(REPO), pausa)

        ledger.registrar_efecto(REPO, efecto, CUT + 2, {}, completo=True, sin_consumo=True)
        sin_pausa = replace(estado, pausa=None)
        ledger.guardar_paso(sin_pausa, (), CUT + 3)
        self.assertEqual(ledger.estado(REPO), Estado(REPO))
        self.assertEqual(ledger.estado_operativo_hasta(REPO, CUT + 1), estado)

    def test_doble_camino_reproyecta_las_admisiones_retiradas(self):
        ledger = self.ledger()
        entrada = Entrada(entrega(), ORIGEN - 10, Admitido(), ORIGEN - 9)
        ledger.entregar(entrada.entrega, entrada.recibida, entrada)
        estado, _ = paso_sombra(Estado(REPO, (entrada,)), observacion(ahora=ORIGEN))
        ledger.sombra(estado, (), ORIGEN, doble_camino=True)
        ledger.sombra(estado, (), CUT + 1, doble_camino=True)
        self.assertEqual(ledger.estado(REPO, sombra=True, doble_camino=True), Estado(REPO))

        inscripcion = self.raiz / "config/pao-tren/inscritos"
        inscripcion.parent.mkdir(parents=True)
        inscripcion.write_text(f"{REPO} sombra\n")
        args = cli.parser().parse_args(("tick", "--repo", REPO, "--seco"))
        obs = replace(observacion(ahora=CUT + 2), prs=(vista(abierto=False, mergeado=True),))
        with patch.dict(os.environ, XDG_CONFIG_HOME=str(self.raiz / "config")):
            codigo, respuesta = cli.ejecutar(args, Falso(obs), CUT + 2)
        esperado, _ = paso_sombra(estado, obs)
        self.assertEqual(codigo, 0)
        self.assertEqual(respuesta["plan"]["estado"], datos(esperado))
        self.assertEqual(ledger.estado(REPO, sombra=True, doble_camino=True, historia=True), esperado)

    @patch("ledger.TRAMO_EVENTOS", 1)
    def test_lectores_reconstruyen_fuera_de_la_transaccion(self):
        import archivo_foto

        ledger = self.ledger()
        estado = cerrados(1, resultado="REARMAR")
        visible = replace(estado, pausa=Pausa("escritor-externo"))
        ledger.guardar_paso(estado, (), ORIGEN)
        ledger.guardar_paso(estado, (), CUT + 1)
        self.assertTrue(json.loads(payload(ledger))["foto_compacta"])
        self.assertEqual(ledger.db.execute("PRAGMA journal_mode").fetchone()[0], "delete")
        ledger.db.execute("PRAGMA busy_timeout=500")

        def medicion():
            return list(filas_medicion(REPO)[1])

        def latencia():
            with filas_latencia(REPO, CUT + 10) as (_, eventos, _):
                return list(eventos)

        escritor = current_thread()
        for instante, leer in zip((CUT + 3, CUT + 5), (medicion, latencia)):
            with self.subTest(lector=leer.__name__):
                ledger.guardar_paso(estado, (), instante - 1)
                reconstruyendo, escribio = Event(), Event()

                def demorar(volcado, **opciones):
                    if current_thread() is not escritor and not reconstruyendo.is_set():
                        reconstruyendo.set()
                        self.assertTrue(escribio.wait(5), "el escritor no terminó")
                    return json.dumps(volcado, **opciones)

                with patch.object(archivo_foto, "json", wraps=json) as codec:
                    codec.dumps.side_effect = demorar
                    with ThreadPoolExecutor(max_workers=1) as ejecutor:
                        lectura = ejecutor.submit(leer)
                        try:
                            self.assertTrue(reconstruyendo.wait(5), "el lector no reconstruyó")
                            # Cierra un intervalo mientras aún quedan tramos
                            # por leer. La fecha anterior al corte es elegible,
                            # pero su secuencia queda fuera del prefijo.
                            ledger.guardar_paso(visible, (), instante)
                        finally:
                            escribio.set()
                        eventos = lectura.result(timeout=5)
                self.assertEqual(eventos[-1]["instante"], instante - 1)
                self.assertEqual(json.loads(eventos[-1]["payload"])["estado"], datos(estado))

    @patch("ledger.TRAMO_EVENTOS", 1)
    def test_historia_reconstruye_intervalos_y_posiciones_por_carril(self):
        ledger = self.ledger()
        estado = cerrados(3)
        rearmado = replace(estado.trenes[1], fase=Terminal("REARMAR"))
        estado = replace(estado, trenes=(estado.trenes[0], rearmado, estado.trenes[2]))
        visible = replace(estado, pausa=Pausa("escritor-externo"))
        invertido = replace(estado, trenes=estado.trenes[::-1], entradas=estado.entradas[::-1])
        versiones = ((ORIGEN, estado), (CUT + 1, estado), (CUT + 20, visible),
                     (CUT + 2, estado), (CUT + 3, invertido))
        tipos = ("operativo", "sombra", "sombra-doble-camino")
        for instante, version in versiones:
            ledger.guardar_paso(version, (), instante)
            ledger.sombra(version, (), instante)
            ledger.sombra(version, (), instante, doble_camino=True)

        def estados(eventos):
            planes = [json.loads(evento["payload"]) for evento in eventos]
            self.assertTrue(all("foto_compacta" not in plan for plan in planes))
            return [plan["estado"] for plan in planes]

        _, eventos = filas_medicion(REPO)
        eventos = list(eventos)
        self.assertEqual([evento["tipo"] for evento in eventos], list(tipos) * len(versiones))
        esperados = [datos(version) for _, version in versiones for _ in tipos]
        self.assertEqual(estados(eventos), esperados)
        self.assertEqual(estados(ledger.ultimos_eventos(REPO)), esperados[-10:][::-1])
        with filas_latencia(REPO, CUT + 4) as (_, prefijo, _):
            self.assertEqual(estados(prefijo), [datos(estado)] * 3 + [datos(invertido)])

    def test_diez_lectores_coinciden_con_y_sin_retiro(self):
        config = self.raiz / "config"
        with patch.dict(os.environ, XDG_CONFIG_HOME=str(config)):
            with patch("archivo_foto.separar_foto", side_effect=lambda estado, *_: (estado, {})):
                completas = salidas_lectores()
            shutil.rmtree(directorio_estado())
            compactas = salidas_lectores()
            with closing(Ledger()) as ledger:
                self.assertTrue(json.loads(payload(ledger))["foto_compacta"])
        self.assertEqual(len(completas), 10)
        self.assertEqual(completas, compactas)


def salidas_lectores():
    """Fixture común a la base y al candidato, ejecutado en el mismo directorio."""
    from test_ledger_compactar import AHORA, INICIO, CompactarLedgerV1Tests

    inscritos = Path(os.environ["XDG_CONFIG_HOME"]) / "pao-tren/inscritos"
    inscritos.parent.mkdir(parents=True, exist_ok=True)
    inscritos.write_text(f"{REPO} activo\n")
    carpeta = directorio_estado()
    historia = cerrados(120)
    rechazo = Entrada(entrega(121), INICIO - 7 * DIA_S, Rechazado(Motivo.BASE))
    historia = replace(historia, entradas=(*historia.entradas, rechazo))
    activo = Entrada(entrega(122), INICIO + 20, Admitido(), INICIO + 21,
                    tren=clave("reciente"))
    tren = Tren(activo.tren, (activo.entrega.recibo,), Congelado(BASE))
    reciente = replace(historia, entradas=(*historia.entradas, activo),
                       trenes=(*historia.trenes, tren))

    with closing(Ledger()) as ledger:
        for e in historia.entradas:
            ledger.entregar(e.entrega, INICIO - 8 * DIA_S)
        ledger.sombra(historia, (), INICIO - 7 * DIA_S)
        ledger.guardar_paso(historia, (), INICIO - 7 * DIA_S)
        ledger.sombra(historia, (), INICIO + 10)
        ledger.entregar(activo.entrega, activo.recibida)
        ledger.guardar_paso(reciente, (), INICIO + 30)
        ledger.guardar_paso(replace(reciente, pausa=Pausa("conflicto-en-cadena", pr=122)),
                            (), INICIO + 45)
        ledger.guardar_paso(reciente, (), AHORA - 1)

    (carpeta / "config.json").write_text(json.dumps({"repos": {REPO: {}}}))
    evidencia = carpeta / "hasito" / clave("suite", historia.trenes[0].id)
    evidencia.mkdir(parents=True)
    (evidencia / "evidencia").write_text("lote cerrado")
    return CompactarLedgerV1Tests("lectores").lectores()
