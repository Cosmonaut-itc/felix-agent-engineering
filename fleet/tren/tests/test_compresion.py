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

    def test_original_cambiado_justo_antes_de_quitarlo_se_conserva(self):
        paquete = self.paquete()
        asentar, veces = compresion.asentar, []

        def cambiar_al_anotar(descriptor):
            asentar(descriptor)
            veces.append(descriptor)
            if len(veces) == 2:
                with paquete.open("a") as salida:
                    salida.write("!")

        with patch.object(compresion, "asentar", cambiar_al_anotar):
            self.assertEqual(self.pasada()["razon"], "original-en-uso")
        self.assertTrue(paquete.read_text().endswith("!"))

    def test_original_abierto_a_media_compresion_se_conserva(self):
        paquete = self.paquete()
        abiertas = iter((False, True))
        informe = archivables.pasada(inspeccionar=lambda ruta: next(abiertas))["compresion"]
        self.assertEqual(informe["razon"], "original-en-uso")
        self.assertTrue(paquete.is_file())

    def test_no_escribe_a_traves_de_un_enlace(self):
        ajeno = self.db.directorio.resolve() / "hasito/evidencia-ajena"
        ajeno.parent.mkdir(parents=True)
        ajeno.write_text("en uso")
        for destino in (ajeno, None):
            paquete = self.paquete(str(bool(destino)))
            original = paquete.read_bytes()
            paquete.with_name("evidencia-desk.tar.zst.parcial").symlink_to(destino or paquete)
            self.assertEqual(self.pasada()["comprimir"]["cantidad"], 1)
            self.assertEqual(self.contenido(self.comprimido(paquete)), original)
        self.assertEqual(ajeno.read_text(), "en uso")

    def test_un_registro_enlazado_conserva_el_original_y_no_se_escribe(self):
        for clase in ("simbolico", "duro"):
            paquete = self.paquete(clase)
            copia, registro = self.comprimido(paquete), paquete.parents[1] / ".pao-tren-comprimidos.tsv"
            copia.write_bytes(subprocess.run([buscar_zstd(), "-c", str(paquete)],
                                             capture_output=True, check=True).stdout)
            antes = copia.read_bytes()
            (registro.symlink_to if clase == "simbolico" else lambda p: os.link(p, registro))(copia)
            self.assertEqual(self.pasada()["razon"], "registro-no-regular")
            self.assertTrue(paquete.is_file())
            self.assertEqual(copia.read_bytes(), antes)
            registro.unlink()
            paquete.unlink()

    def test_el_registro_conserva_lo_ajeno_y_no_repite_ni_mezcla_filas(self):
        paquete = self.paquete()
        registro = paquete.parents[1] / ".pao-tren-comprimidos.tsv"
        ajena = "a\t1\tb\t2\tevidencia/evidencia-otra.tar\n"
        repetida = "a\t1\tb\t2\tevidencia/evidencia-desk.tar\n"
        registro.write_text(ajena + repetida + "cortada\t12")
        self.assertEqual(self.pasada()["comprimir"]["cantidad"], 1)
        filas = registro.read_text().splitlines(keepends=True)
        self.assertEqual((filas[0], len(filas)), (ajena, 2))
        self.assertEqual(filas[1].split("\t")[2],
                         hashlib.sha256(self.comprimido(paquete).read_bytes()).hexdigest())

    def test_copia_cambiada_despues_de_verificarla_conserva_el_original(self):
        paquete = self.paquete()
        registrar = compresion.registrar

        def estropear(*argumentos):
            registrar(*argumentos)
            with self.comprimido(paquete).open("ab") as salida:
                salida.write(b"!")

        with patch.object(compresion, "registrar", estropear):
            self.assertEqual(self.pasada()["razon"], "copia-distinta")
        self.assertTrue(paquete.is_file())

    def test_un_lote_abierto_durante_la_inspeccion_para_la_pasada(self):
        paquete = self.paquete()

        def abrir(ruta):
            self.db.guardar_paso(Estado(REPO, trenes=(Tren("vivo", (), Congelado(BASE)),)), (), 1)
            return False

        informe = archivables.pasada(inspeccionar=abrir)["compresion"]
        self.assertEqual(informe["omitida"], "tren-en-marcha")
        self.assertTrue(paquete.is_file())

    def test_un_paquete_que_desaparece_no_frena_a_los_demas(self):
        ido, libre = self.paquete("a"), self.paquete("b")
        lstat = type(ido).lstat

        def llevarse(ruta):
            if ruta == ido:
                raise FileNotFoundError(str(ruta))
            return lstat(ruta)

        with patch("compresion.Path.lstat", llevarse):
            self.assertEqual(self.pasada()["comprimir"]["cantidad"], 1)
        self.assertFalse(libre.exists())
        with patch.object(compresion, "paquetes", side_effect=PermissionError):
            informe = self.pasada()
        self.assertEqual((informe["omitida"], informe["razon"]),
                         ("entrega-no-verificable", "PermissionError"))

    def test_un_final_que_no_es_archivo_conserva_el_original(self):
        paquete = self.paquete()
        real = paquete.with_name("real")
        real.write_bytes(subprocess.run([buscar_zstd(), "-c", str(paquete)],
                                        capture_output=True, check=True).stdout)
        self.comprimido(paquete).symlink_to(real)
        self.assertEqual(self.pasada()["razon"], "copia-no-regular")
        self.assertTrue(paquete.is_file())

    def test_la_copia_queda_en_disco_antes_de_quitar_el_original(self):
        for previa in (False, True):
            paquete = self.paquete(str(previa))
            if previa:
                self.comprimido(paquete).write_bytes(subprocess.run(
                    [buscar_zstd(), "-c", str(paquete)], capture_output=True, check=True).stdout)
            asentados, asentar, fsync = {}, compresion.asentar, os.fsync

            def anotar(real):
                def paso(descriptor):
                    real(descriptor)
                    asentados[os.fstat(descriptor).st_ino] = paquete.exists()
                return paso

            with patch.object(compresion, "asentar", anotar(asentar)), \
                    patch("compresion.os.fsync", anotar(fsync)):
                self.assertEqual(self.pasada()["comprimir"]["cantidad"], 1)
            registro = paquete.parents[1] / ".pao-tren-comprimidos.tsv"
            self.assertEqual([asentados.get(p.stat().st_ino) for p in
                              (self.comprimido(paquete), registro, paquete.parent,
                               registro.parent)], [True] * 4)

    def test_ledger_ilegible_cuenta_como_tren_en_marcha(self):
        paquete = self.paquete()
        (self.db.directorio / "ledger.sqlite3").write_bytes(b"roto" * 2000)
        self.assertEqual(self.pasada()["omitida"], "tren-en-marcha")
        self.assertTrue(paquete.is_file())

    def test_no_sigue_una_entrega_ni_un_paquete_enlazados(self):
        paquete = self.paquete()
        fuera = self.db.directorio.resolve() / "fuera"
        self.entrega.rename(fuera)
        self.entrega.symlink_to(fuera)
        self.assertEqual(self.pasada()["comprimir"]["cantidad"], 0)
        self.entrega.unlink()
        self.paquete("otro").unlink()
        self.paquete("otro").with_name("evidencia-enlace.tar").symlink_to(
            fuera / paquete.relative_to(self.entrega))
        (self.entrega / "grupo").symlink_to(fuera / "example__project")
        informe = self.pasada()
        self.assertEqual(informe["comprimir"]["cantidad"], 1)
        self.assertNotIn("omitida", informe)
        self.assertTrue((fuera / paquete.relative_to(self.entrega)).is_file())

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
