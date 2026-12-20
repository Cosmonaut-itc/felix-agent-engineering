"""SEN-9726 U3: las invariantes de §1.8 como propiedad sobre el tick real.

Cada semilla corre una cadena al azar de pasos contra el código real (git,
ledger, gancho y lanzador falso): ticks, cambios de main, de resultado, de CI,
de conjunto (un PR que se cierra o se reabre, PR nuevos), de política, APTO que se
vuelven a declarar sobre el main nuevo, cortes en cada punto de escritura y
juicios que abortan una pausa. Tras cada paso se
comprueban las invariantes de Base.invariantes. Un disparador que rechace un
paso legítimo sale como sqlite3.IntegrityError y tumba la prueba.

PAO_U3_PASOS fija el total de pasos repartido entre las semillas (300 por
omisión, para la suite; la corrida dirigida usa 10 000 o más).
"""
import json
import os
import random
import unittest
from unittest.mock import patch

import test_activo as activo
from test_activo import REPO
from test_continuaciones_tick import Base
import continuaciones
from dominio import LIMITE_CONTINUACIONES, Terminal, continuaciones_usadas, sin_saldo
from ledger import Ledger

SEMILLAS = 10
PASOS = int(os.environ.get("PAO_U3_PASOS", "300"))
PUNTOS = ("fila-antes", "fila-dentro", "fila-commit", "decision-reducida", "paso-guardado",
          "antes-ejecutar", "efecto-ejecutado", "antes-registrar", "resultado-guardado")


class Corte(BaseException):
    """Simula la muerte del proceso: nada del código del tren la atrapa."""


class Propiedad(Base):
    escrituras = {}

    @classmethod
    def tearDownClass(cls):
        super().tearDownClass()
        # La cadena tiene que ejercitar el gancho, no sólo pasar ticks vacíos.
        if PASOS >= 1000 and len(cls.escrituras) == SEMILLAS:
            print("PROPIEDAD escrituras por semilla", json.dumps(cls.escrituras, sort_keys=True))
            if sum(n > 0 for n in cls.escrituras.values()) < SEMILLAS // 2:
                raise AssertionError(f"menos de la mitad de las semillas escribió filas: {cls.escrituras}")

    def setUp(self):
        super().setUp()
        self.guardar_config()
        self.cuenta = {}
        self.corte = None
        self.prs = 0
        self.retiradas = set()
        real_continuacion, real_paso = Ledger.guardar_continuacion, Ledger.guardar_paso
        prueba = self

        def continuacion(ledger, *args, **kwargs):
            prueba.contar("escritura-fila")
            if prueba.corte == "fila-antes":
                raise Corte()
            resultado = real_continuacion(ledger, *args, **kwargs)
            if prueba.corte == "fila-dentro":
                raise Corte()
            if prueba.corte == "fila-commit":
                prueba.corte = "tras-commit"
            return resultado

        def paso(ledger, *args, **kwargs):
            resultado = real_paso(ledger, *args, **kwargs)
            if prueba.corte == "tras-commit":
                raise Corte()
            return resultado
        for nombre, fn in (("guardar_continuacion", continuacion), ("guardar_paso", paso)):
            parche = patch.object(Ledger, nombre, fn)
            parche.start()
            self.addCleanup(parche.stop)
        # Lo que el gancho vio y decidió en el tick: (filas, acción) por llamada.
        self.gancho = []
        real_preparar = continuaciones.preparar

        def preparar(ledger, repo, estado, observacion, filas, *args, **kwargs):
            accion = real_preparar(ledger, repo, estado, observacion, filas, *args, **kwargs)
            if prueba.gancho is not None:
                prueba.gancho.append((tuple(filas), accion))
            return accion
        parche = patch.object(continuaciones, "preparar", preparar)
        parche.start()
        self.addCleanup(parche.stop)

    def contar(self, clave):
        self.cuenta[clave] = self.cuenta.get(clave, 0) + 1

    def guardar_config(self):
        self.ruta_contexto.write_text(json.dumps(self.ctx.config))

    def frontera(self, nombre, efecto):
        if self.corte == nombre:
            raise Corte()

    def tick(self):
        self.ahora += 10
        self.gancho = []
        try:
            self.ctx.tick(self.ahora, frontera=self.frontera)
        except Corte:
            self.contar("corte:" + str(self.corte))
            # Un proceso nuevo: sin cachés ni objetos del anterior.
            self.ctx = self.contexto = activo.Contexto(self.ruta_contexto)
            # Un tick cortado no dice qué habría decidido el gancho.
            self.gancho = None
        self.corte = None
        self.invariantes()

    def alternar(self, nombre):
        ruta = self.raiz / nombre
        if ruta.exists():
            ruta.unlink()
        else:
            ruta.touch()
        self.contar("alternar:" + nombre.split("-")[0])

    def juicio(self):
        from test_juicio import JuicioTests
        vivos = [t for t in self.estado().trenes if not isinstance(t.fase, Terminal)]
        if not vivos:
            return
        self.ahora += 1
        codigo, _ = JuicioTests.cli(self, "juicio", "--decision", "abortar", "--motivo", "propiedad",
                                    "--tren", vivos[-1].id, ahora=self.ahora)
        self.contar("juicio:" + str(codigo))

    def correr(self, semilla, pasos):
        azar = random.Random(semilla)
        miembros = [pr for pr, _ in self.miembros]
        acciones = (
            (60, self.tick),
            (6, lambda: setattr(self, "corte", azar.choice(PUNTOS)) or self.tick()),
            (2, lambda: self.avanzar_main() and self.contar("main")),
            (3, self.recertificar),
            (1, lambda: self.retirar(azar.choice(miembros))),
            (3, lambda: self.alternar("producto-rojo")),
            (2, lambda: self.alternar("ci-pendiente")),
            (2, lambda: self.alternar(f"pr-cerrado-{azar.choice(miembros)}")),
            (2, self.nuevo_pr),
            (2, lambda: self.politica(azar.choice((60, 100, 0, 60)))),
            (4, lambda: self.estado().pausa is not None and self.juicio()),
        )
        pesos = [p for p, _ in acciones]
        for _ in range(pasos):
            azar.choices(acciones, pesos)[0][1]()
        # Sin cortes ni cambios: el tren converge y las invariantes siguen.
        for nombre in ("ci-pendiente",):
            (self.raiz / nombre).unlink(missing_ok=True)
        for _ in range(20):
            self.tick()
        # C-U3-2: los APTO declaran el main de hoy y main avanza sin recertificar. Toda
        # fila agotada se retiene igual; las demás esperan con la custodia.
        self.declarar(self.remoto())
        self.avanzar_main() and self.contar("main-final")
        for _ in range(20):
            self.tick()
        filas = self.filas()
        resumen = dict(sorted(self.cuenta.items()), filas={e: sum(f.estado == e for f in filas)
                       for e in ("apartada", "en-curso", "retenida", "cerrada")},
                       intentos=sum(len(f.intentos) for f in filas), lotes=len(self.estado().trenes),
                       pausa=getattr(self.estado().pausa, "detalle", None))
        with self.ledger() as ledger:
            resumen["obligaciones"] = sorted(t for t, in ledger.db.execute("SELECT tipo FROM obligaciones"))
            resumen["fases"] = [type(t.fase).__name__ + ":" + str(getattr(t.fase, "resultado", ""))
                                for t in ledger.estado(REPO).trenes]
        print("PROPIEDAD", semilla, pasos, json.dumps(resumen, sort_keys=True))
        return resumen

    def invariantes(self):
        super().invariantes()
        # C-U3-2: un tick en que el gancho decidió y no actuó no deja una fila apartada
        # agotada sin motivo. Con un CI pendiente las lecturas son inciertas y se espera.
        if self.gancho and not (self.raiz / "ci-pendiente").exists():
            for filas, accion in self.gancho:
                if accion is not None or any(f.estado == "en-curso" for f in filas):
                    continue
                agotadas = [f for f in filas if f.estado == "apartada" and (
                    continuaciones_usadas(f) >= LIMITE_CONTINUACIONES or sin_saldo(f.tope_s - f.gastado_s, f.tope_s))]
                self.assertEqual(agotadas, [], "fila agotada apartada sin motivo tras un tick del gancho")
                self.contar("gancho-quieto")
        # FA-01: sólo un APTO retirado de verdad cierra por autorizacion-retirada; uno
        # que quedó en la base anterior espera a recertificarse, que aquí puede tardar.
        trenes = {t.id: t for t in self.estado().trenes}
        for f in self.filas():
            llave = (f.conjunto, f.vuelta)
            if f.motivo != "autorizacion-retirada" or llave in self.retiradas:
                continue
            lote = trenes[f.intentos[-1].tren]
            rutas = [self.raiz / f"apto-{e.entrega.pr}.json" for e in lote.fase.expediente.entradas]
            vistos = [json.loads(r.read_text()).get("veredicto") if r.exists() else None for r in rutas]
            self.assertTrue(any(v != "APTO" for v in vistos), (f, vistos))
            self.retiradas.add(llave)

    def declarar(self, base):
        """Cada APTO declara su base, como pide el README con apartados."""
        for ruta in sorted(self.raiz.glob("apto-*.json")):
            apto = json.loads(ruta.read_text())
            apto["dependencias"] = dict(apto.get("dependencias") or dict(completa=True, directas=[]), base=base)
            ruta.write_text(json.dumps(apto))

    def retirar(self, pr):
        """Un revisor cambia de veredicto: NO APTO, o vuelve a APTO."""
        ruta = self.raiz / f"apto-{pr}.json"
        apto = json.loads(ruta.read_text())
        apto["veredicto"] = "NO APTO" if apto.get("veredicto") == "APTO" else "APTO"
        ruta.write_text(json.dumps(apto))
        self.contar("veredicto:" + apto["veredicto"])

    def recertificar(self):
        """Los autores vuelven a declarar su APTO sobre el main de hoy; sin esto, un main nuevo los retiene a todos."""
        main = self.remoto()
        for ruta in sorted(self.raiz.glob("apto-*.json")):
            apto = json.loads(ruta.read_text())
            if isinstance(apto.get("dependencias"), dict):
                apto["dependencias"]["base"] = main
            if "base" in apto:
                apto["base"] = main
            ruta.write_text(json.dumps(apto))
        self.contar("recertificar")

    def nuevo_pr(self):
        if self.prs >= 6:
            return
        self.prs += 1
        self.agregar(4 + self.prs)
        self.guardar_config()
        self.contar("pr-nuevo")

    def politica(self, costo):
        self.ctx.config["costo_suite_sana_s"] = costo
        self.guardar_config()
        self.contar(f"politica:{costo}")


def prueba(semilla):
    def probar(self):
        resumen = self.correr(semilla, max(1, PASOS // SEMILLAS))
        type(self).escrituras[semilla] = resumen.get("escritura-fila", 0)
    return probar


for semilla in range(SEMILLAS):
    setattr(Propiedad, f"test_semilla_{semilla}", prueba(semilla))


if __name__ == "__main__":
    unittest.main()
