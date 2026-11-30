"""pao-tren resumen: un día UTC por repo, sobre un ledger sintético."""
from dataclasses import replace
from datetime import datetime, timezone
import json
import os
from unittest.mock import patch

from test_tren import Aislado, BASE, REPO, entrega, vista

from dominio import (Admitido, Congelado, Entrada, Entrega, Estado, Motivo, Pausa, Retenido,
                     Terminal, Tren)

HORA = 3600
DIA = "2026-11-29"
DIA0 = datetime(2026, 11, 29, tzinfo=timezone.utc).timestamp()
SOMBRA = "example/sombra"


class ResumenTests(Aislado):
    def setUp(self):
        super().setUp()
        entorno = patch.dict(os.environ, {"XDG_CONFIG_HOME": str(self.home / ".config")})
        entorno.start()
        self.addCleanup(entorno.stop)
        config = self.home / ".config/pao-tren"
        config.mkdir(parents=True)
        (config / "inscritos").write_text(f"{REPO} activo\n{SOMBRA} sombra\n", encoding="utf-8")
        self.db = self.ledger()

    def admitir(self, pr, instante):
        nueva = entrega(pr)
        self.db.entregar(nueva, instante)
        return Entrada(nueva, instante, Admitido())

    def paso(self, instante, entradas, trenes=(), pausa=None):
        self.db.guardar_paso(Estado(REPO, entradas, trenes, pausa), (), instante)

    def evento(self, tipo, instante, payload):
        with self.db.transaccion():
            self.db.evento(REPO, tipo, instante, payload)

    def dia_tipico(self):
        """Dos lotes (uno aterriza, otro se absuelve), dos pausas resueltas, una abierta."""
        primero, segundo, tercero = (self.admitir(1, DIA0 - HORA), self.admitir(2, DIA0 - HORA),
                                     self.admitir(3, DIA0 + HORA))
        verde = Tren("verde", (primero.entrega.recibo,), Congelado("base"))
        gris = Tren("gris", (segundo.entrega.recibo,), Congelado("base"))
        todas = (primero, segundo, tercero)
        self.paso(DIA0, todas)
        self.paso(DIA0 + HORA, todas, (verde, gris))
        verde = replace(verde, fase=Terminal("ATERRIZADO"))
        gris = replace(gris, fase=Terminal("ABSUELTO"))
        primero = replace(primero, terminal=verde.fase)
        segundo = replace(segundo, terminal=gris.fase)
        self.paso(DIA0 + 2 * HORA, (primero, segundo, tercero), (verde, gris))
        juicio = Pausa("necesita-juicio", detalle="presupuesto-agotado")
        self.paso(DIA0 + 4 * HORA, (primero, segundo, tercero), (verde, gris), juicio)
        self.evento("juicio-registrado", DIA0 + 4.5 * HORA, {"decision": "reanudar"})
        self.paso(DIA0 + 5 * HORA, (primero, segundo, tercero), (verde, gris))
        infra = Pausa("infraestructura", detalle="salida-sin-recibo")
        self.paso(DIA0 + 6 * HORA, (primero, segundo, tercero), (verde, gris), infra)
        self.paso(DIA0 + 7 * HORA, (primero, segundo, tercero), (verde, gris))
        self.evento("relanzamiento-automatico", DIA0 + 7 * HORA, {"unidad": "x"})
        tercero = replace(tercero, admision=Retenido(Motivo.CONFLICTO))
        self.paso(DIA0 + 23 * HORA, (primero, segundo, tercero), (verde, gris), Pausa("manual"))
        self.db.entregar(Entrega(SOMBRA, 9, "c" * 40, "/a", "/d"), DIA0 + HORA)

    def resumen(self, *extra):
        salida = self.cli("resumen", "--dia", DIA, *extra)
        self.assertEqual(salida.returncode, 0, salida.stdout + salida.stderr)
        return json.loads(salida.stdout)

    def test_cuenta_lotes_pausas_juicios_automaticos_y_retenidas(self):
        self.dia_tipico()
        informe = self.resumen()
        activo, sombra = informe["repos"]
        self.assertEqual((activo["repo"], activo["modo"]), (REPO, "activo"))
        self.assertEqual(activo["lotes"], {"ABSUELTO": 1, "ATERRIZADO": 1})
        self.assertEqual(activo["prs_aterrizados"], [1])
        self.assertEqual(activo["juicios"], {"reanudar": 1})
        self.assertEqual(activo["automaticos"], {"relanzamiento-automatico": 1})
        juicio = activo["pausas"]["juicio: presupuesto-agotado"]
        self.assertEqual((juicio["n"], juicio["minutos"], juicio["sesion"]), (1, 60.0, 1))
        infra = activo["pausas"]["infra: salida sin recibo del lanzador"]
        self.assertEqual((infra["minutos"], infra["regla"]), (60.0, 1))
        manual = activo["pausas"]["pausa manual"]
        self.assertEqual((manual["abierta"], manual["minutos"]), (1, 60.0))
        self.assertEqual(activo["pausas_abiertas"], [{"clase": "pausa manual", "pr": None, "minutos": 60.0}])
        self.assertEqual(activo["retenidas"], [{"pr": 3, "motivo": "conflicto"}])
        espera = activo["espera_tren_h"]
        self.assertEqual(espera["n"], 1)
        self.assertTrue(0 < espera["p50"] <= 3 and 0 < espera["p90"] <= 3)
        self.assertEqual((sombra["repo"], sombra["modo"], sombra["entregas"]), (SOMBRA, "sombra", 1))
        self.assertEqual(sombra["nota"], "sombra: sin lotes reales")
        self.assertIsNone(informe["archivo"])

    def test_dia_sin_actividad_da_ceros_y_repo_filtra(self):
        self.dia_tipico()
        informe = self.resumen("--repo", REPO)
        self.assertEqual([r["repo"] for r in informe["repos"]], [REPO])
        vacio = self.cli("resumen", "--dia", "2026-11-28", "--repo", REPO)
        activo, = json.loads(vacio.stdout)["repos"]
        self.assertEqual((activo["lotes"], activo["pausas"], activo["juicios"], activo["retenidas"]),
                         ({}, {}, {}, []))
        self.assertEqual(activo["prs_aterrizados"], [])

    def test_escribir_es_idempotente_y_legible(self):
        self.dia_tipico()
        ruta = self.raiz / f"state/pao-tren/resumen/{DIA}.md"
        informe = self.resumen("--repo", REPO, "--escribir")
        self.assertEqual(informe["archivo"], str(ruta))
        primero = ruta.read_text(encoding="utf-8")
        self.resumen("--repo", REPO, "--escribir")
        self.assertEqual(ruta.read_text(encoding="utf-8"), primero)
        for esperado in (f"# Tren — resumen del {DIA} (UTC)", f"## {REPO} (activo)",
                         "- Lotes cerrados: ABSUELTO 1, ATERRIZADO 1", "- PRs aterrizados: #1",
                         "- Juicios manuales (debe ser 0): 1 (reanudar 1)",
                         "- Eventos automáticos: relanzamiento-automatico 1",
                         "| juicio: presupuesto-agotado | 1 | 60.0 | 1 | 0 | 0 | 0 |",
                         "| #3 | conflicto |"):
            self.assertIn(esperado, primero)

    def test_sombra_se_marca_en_el_archivo(self):
        self.dia_tipico()
        self.resumen("--escribir")
        texto = (self.raiz / f"state/pao-tren/resumen/{DIA}.md").read_text(encoding="utf-8")
        self.assertIn(f"## {SOMBRA} (sombra)", texto)
        self.assertIn("sombra: sin lotes reales (1 entregas ese día)", texto)

    def test_repo_no_inscrito_y_dia_invalido_salen_con_2(self):
        self.dia_tipico()
        self.assertEqual(self.cli("resumen", "--dia", DIA, "--repo", "otro/repo").returncode, 2)
        self.assertEqual(self.cli("resumen", "--dia", "29-11-2026").returncode, 2)
        self.assertEqual(self.cli("resumen", "--dia", "2999-01-01").returncode, 2)
