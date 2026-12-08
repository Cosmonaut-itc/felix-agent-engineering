"""SEN-8955: retiro por carril y continuidad de los lectores."""

from contextlib import closing
from dataclasses import replace
import json
import os
from pathlib import Path
from unittest.mock import patch

from test_tren import Aislado, BASE, REPO, cli, entrega, observacion, vista
from dominio import (Admitido, Congelado, Efecto, Entrada, Estado, Motivo, Pausa,
                     Rechazado, Terminal, Tren, clave, datos, paso, rearmar)
from ledger import Ledger, directorio_estado
from observador import Falso
from sombra import paso_sombra


DIA_S = 86400
ORIGEN = 1735689600
CUT = ORIGEN + DIA_S


def cerrados(cantidad):
    entradas = tuple(Entrada(entrega(pr), ORIGEN - 10, Admitido(), ORIGEN - 9,
                             tren=clave("cerrado", pr)) for pr in range(1, cantidad + 1))
    trenes = tuple(Tren(e.tren, (e.entrega.recibo,), Terminal("ATERRIZADO")) for e in entradas)
    return Estado(REPO, entradas, trenes)


def payload(ledger, tipo="operativo"):
    fila, = ledger.db.execute(
        "SELECT payload FROM events WHERE repo=? AND tipo=? ORDER BY seq DESC LIMIT 1",
        (REPO, tipo)).fetchone()
    return fila


class FotoCompactaTests(Aislado):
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


def salidas_lectores(destino):
    """Fixture común a la base y al candidato, ejecutado en el mismo directorio."""
    from test_ledger_compactar import AHORA, INICIO, CompactarLedgerTests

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
    for lector, salida in CompactarLedgerTests("lectores").lectores().items():
        (destino / (lector + ".json")).write_bytes(salida)
