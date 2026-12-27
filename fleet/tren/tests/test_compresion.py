"""La compresión de lo entregado sólo quita un original cuya copia releyó igual."""
import hashlib
import json
import os
import subprocess
from unittest import skipUnless
from unittest.mock import Mock, patch

from test_tren import Aislado, BASE, REPO
import archivables
import compresion
from compresion import buscar_zstd
from dominio import Congelado, Estado, Terminal, Tren


@skipUnless(buscar_zstd(), "requiere zstd")
class CompresionTests(Aislado):
    def setUp(self):
        super().setUp()
        self.db = self.ledger()
        self.entrega = self.db.directorio.resolve() / "archivables"

    def paquete(self, carpeta="viejo", nombre="evidencia-desk.tar"):
        ruta = self.entrega / "example__project" / carpeta / "evidencia" / nombre
        ruta.parent.mkdir(parents=True, exist_ok=True)
        ruta.write_text(carpeta * 5000)
        ruta.chmod(0o640)
        os.utime(ruta, (1e9, 1e9))
        return ruta

    def pasada(self, ocupadas=(), seco=False):
        return archivables.pasada(inspeccionar=lambda ruta: ruta in ocupadas, seco=seco)["compresion"]

    def comprimido(self, ruta):
        return ruta.with_name(ruta.name + ".zst")

    def contenido(self, ruta):
        return subprocess.run([buscar_zstd(), "-dc", str(ruta)], capture_output=True, check=True).stdout

    def test_sustituye_el_paquete_y_anota_su_suma(self):
        paquete = self.paquete()
        original = paquete.read_bytes()
        informe = self.pasada()
        copia = self.comprimido(paquete)
        self.assertFalse(paquete.exists())
        self.assertEqual(self.contenido(copia), original)
        self.assertEqual((copia.stat().st_mode & 0o777, copia.stat().st_mtime), (0o640, 1e9))
        self.assertEqual(informe["comprimir"], {"cantidad": 1, "bytes": len(original)})
        self.assertEqual(informe["bytes_despues"], copia.stat().st_size)
        registro = (paquete.parents[1] / ".pao-tren-comprimidos.tsv").read_text()
        self.assertEqual(registro, "\t".join((
            hashlib.sha256(original).hexdigest(), str(len(original)),
            hashlib.sha256(copia.read_bytes()).hexdigest(), str(copia.stat().st_size),
            "evidencia/evidencia-desk.tar")) + "\n")
        self.assertEqual(self.pasada()["comprimir"]["cantidad"], 0)
        self.assertTrue(copia.is_file())

    def test_solo_toca_paquetes_ya_entregados(self):
        ajenos = [self.paquete(nombre=n) for n in ("otra.tar", "evidencia-desk.tar.gz")]
        en_uso = self.db.directorio.resolve() / "hasito/lote/evidencia-desk.tar"
        en_uso.parent.mkdir(parents=True)
        en_uso.write_text("en uso")
        enlazado = self.paquete("con-enlace-duro")
        os.link(enlazado, enlazado.with_name("segundo"))
        fuera = self.db.directorio.resolve() / "fuera/evidencia"
        fuera.mkdir(parents=True)
        (fuera / "evidencia-desk.tar").write_text("fuera")
        (self.entrega / "example__project/enlace").symlink_to(fuera.parent)
        self.assertEqual(self.pasada()["comprimir"]["cantidad"], 0)
        self.assertTrue(all(p.is_file() for p in
                            (*ajenos, en_uso, enlazado, fuera / "evidencia-desk.tar")))

    def test_desacuerdo_conserva_el_original_y_para(self):
        primero, segundo = self.paquete("a"), self.paquete("b")
        self.comprimido(primero).write_bytes(
            subprocess.run([buscar_zstd(), "-c"], input=b"otra cosa", capture_output=True).stdout)
        informe = self.pasada()
        self.assertEqual((informe["omitida"], informe["razon"]), ("original-conservado", "copia-distinta"))
        self.assertTrue(informe["ruta"].endswith("a/evidencia/evidencia-desk.tar"))
        self.assertTrue(primero.is_file() and segundo.is_file())
        self.assertFalse(self.comprimido(segundo).exists())

    def test_original_cambiado_a_media_compresion_se_conserva(self):
        paquete = self.paquete()

        def cambiar(ruta):
            with paquete.open("a") as salida:
                salida.write("!")

        with patch.object(compresion, "sacar_de_memoria", cambiar):
            self.assertEqual(self.pasada()["razon"], "original-en-uso")
        self.assertTrue(paquete.read_text().endswith("!"))
        self.assertFalse(self.comprimido(paquete).exists())

    def test_original_abierto_se_salta_y_los_demas_siguen(self):
        abierto, libre = self.paquete("a"), self.paquete("b")
        informe = self.pasada(ocupadas=(abierto,))
        self.assertEqual([informe[k]["cantidad"] for k in ("ocupado", "comprimir")], [1, 1])
        self.assertTrue(abierto.is_file())
        self.assertFalse(libre.exists())

    def test_retoma_una_pasada_cortada(self):
        antes_de_renombrar, antes_de_quitar = self.paquete("a"), self.paquete("b")
        original = antes_de_renombrar.read_bytes()
        antes_de_renombrar.with_name("evidencia-desk.tar.zst.parcial").write_text("a medias")
        with patch("compresion.Path.unlink", side_effect=OSError):
            comprimir = compresion.comprimir
            with self.assertRaises(OSError):
                comprimir(antes_de_quitar, antes_de_quitar.parents[1], buscar_zstd(), lambda ruta: False)
        self.assertTrue(antes_de_quitar.is_file() and self.comprimido(antes_de_quitar).is_file())
        self.assertEqual(self.pasada()["comprimir"]["cantidad"], 2)
        self.assertEqual(self.contenido(self.comprimido(antes_de_renombrar)), original)
        self.assertEqual([p.name for p in self.entrega.rglob("evidencia-*")],
                         ["evidencia-desk.tar.zst"] * 2)

    def test_espera_a_que_no_haya_trenes_y_respeta_el_limite(self):
        paquetes = [self.paquete("a"), self.paquete("b")]
        self.db.guardar_paso(Estado(REPO, trenes=(Tren("vivo", (), Congelado(BASE)),)), (), 1)
        self.assertEqual(self.pasada()["omitida"], "tren-en-marcha")
        self.assertTrue(all(p.is_file() for p in paquetes))
        self.db.guardar_paso(Estado(REPO, trenes=(Tren("vivo", (), Terminal("ABORTADO")),)), (), 2)
        # El límite se mira antes de cada paquete: el que ya empezó termina.
        with patch("compresion.time", Mock(monotonic=Mock(side_effect=(0, 119, 120)))):
            informe = self.pasada()
        self.assertEqual((informe["omitida"], informe["comprimir"]["cantidad"]), ("limite-de-tiempo", 1))
        self.assertEqual([p.exists() for p in paquetes], [False, True])

    def test_seco_no_escribe_y_sin_zstd_el_resto_sigue(self):
        paquete = self.paquete()
        antes = {p: p.stat().st_mtime_ns for p in self.entrega.rglob("*")}
        self.assertEqual(self.pasada(seco=True)["comprimir"]["cantidad"], 1)
        self.assertEqual(antes, {p: p.stat().st_mtime_ns for p in self.entrega.rglob("*")})
        with patch("compresion.buscar_zstd", return_value=None):
            self.assertEqual(self.pasada()["omitida"], "sin-zstd")
        self.assertTrue(paquete.is_file())

    def test_comprime_con_el_candado_del_repositorio_libre(self):
        self.paquete()
        (self.db.directorio / "config.json").write_text(json.dumps({"repos": {REPO: {}}}))
        self.db.guardar_paso(Estado(REPO, trenes=(Tren("viejo", (), Terminal("ABORTADO")),)), (), 1)
        tomados = []

        def tomar(ruta):
            with self.db.candado(REPO):
                tomados.append(ruta.name)

        with patch.object(compresion, "sacar_de_memoria", tomar):
            self.assertEqual(self.pasada()["comprimir"]["cantidad"], 1)
        self.assertEqual(tomados, ["evidencia-desk.tar.zst.parcial"])
