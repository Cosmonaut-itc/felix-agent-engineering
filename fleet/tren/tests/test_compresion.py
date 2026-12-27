"""La compresión de lo entregado sólo quita un original cuya copia releyó igual."""
import ctypes
import hashlib
import json
import mmap
import os
import subprocess
import sys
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
        self.taller = self.entrega.with_name("comprimiendo")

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
        informe = self.pasada()
        self.assertEqual(informe["comprimir"]["cantidad"], 0)
        self.assertNotIn("omitida", informe)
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

    def test_original_abierto_a_media_compresion_se_conserva(self):
        paquete = self.paquete()
        abiertas = iter((False, True))
        informe = archivables.pasada(inspeccionar=lambda ruta: next(abiertas))["compresion"]
        self.assertEqual(informe["razon"], "original-en-uso")
        self.assertTrue(paquete.is_file())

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

    def previa(self, paquete, ruta=None):
        """Un .zst bueno, como el que deja una pasada cortada antes de quitar el original."""
        ruta = ruta or self.comprimido(paquete)
        ruta.write_bytes(subprocess.run([buscar_zstd(), "-c", str(paquete)],
                                        capture_output=True, check=True).stdout)
        return ruta

    def test_un_original_cambiado_tarde_se_conserva_y_se_rehace(self):
        def crecer(paquete):
            paquete.write_text("nuevo")

        def mismo_largo_y_fecha(paquete):
            info = paquete.stat()
            paquete.write_bytes(b"!" * info.st_size)
            os.utime(paquete, ns=(info.st_atime_ns, info.st_mtime_ns))

        def sustituir(paquete):
            paquete.with_name("otro").write_text("nuevo")
            paquete.with_name("otro").replace(paquete)

        registrar = compresion.registrar
        for cambio in (crecer, mismo_largo_y_fecha, sustituir):
            paquete = self.paquete(cambio.__name__)

            def tarde(*argumentos):
                registrar(*argumentos)
                cambio(paquete)

            with patch.object(compresion, "registrar", tarde):
                self.assertEqual(self.pasada()["razon"], "original-en-uso")
            nuevo = paquete.read_bytes()
            self.assertEqual(self.pasada()["comprimir"]["cantidad"], 1)
            self.assertEqual(self.contenido(self.comprimido(paquete)), nuevo)

    def test_un_original_nuevo_no_se_pisa_al_devolver_el_retirado(self):
        paquete = self.paquete()
        viejo, retirado = paquete.read_bytes(), self.taller / "original.tar"
        aviso = iter((False, True))

        def aparece(ruta):
            ocupado = next(aviso)
            if ocupado:
                paquete.write_text("nuevo")
            return ocupado

        informe = archivables.pasada(inspeccionar=aparece)["compresion"]
        self.assertEqual(informe["razon"], "destino-repetido")
        self.assertEqual((paquete.read_text(), retirado.read_bytes()), ("nuevo", viejo))
        informe = self.pasada()
        self.assertEqual((informe["razon"], informe["ruta"]),
                         ("destino-repetido", "comprimiendo/original.tar"))
        self.assertEqual((paquete.read_text(), retirado.read_bytes()), ("nuevo", viejo))

    def test_un_archivo_nuevo_con_el_nombre_del_original_sobrevive(self):
        paquete = self.paquete()
        avisos = iter((False, True))

        def aparece(ruta):
            if next(avisos):
                paquete.write_text("nuevo")
            return False

        self.assertEqual(archivables.pasada(inspeccionar=aparece)["compresion"]["comprimir"]["cantidad"], 1)
        self.assertEqual(self.contenido(self.comprimido(paquete)), b"viejo" * 5000)
        self.assertEqual(self.pasada()["razon"], "copia-distinta")
        self.assertEqual(paquete.read_text(), "nuevo")

    def test_retoma_un_original_retirado(self):
        retirado = self.taller / "original.tar"
        for enlazado in (False, True):
            paquete = self.paquete(str(enlazado))
            original = paquete.read_bytes()
            self.previa(paquete)
            self.taller.mkdir(exist_ok=True)
            (self.taller / "origen").write_text(str(paquete.relative_to(self.entrega)))
            paquete.rename(retirado)
            if enlazado:
                os.link(retirado, paquete)
            self.pasada(seco=True)
            self.assertTrue(retirado.is_file())
            self.assertEqual(self.pasada()["comprimir"]["cantidad"], 1)
            self.assertFalse(paquete.exists() or retirado.exists())
            self.assertEqual(self.contenido(self.comprimido(paquete)), original)

    def test_un_original_retirado_sin_su_carpeta_se_conserva(self):
        otro = self.paquete()
        self.taller.mkdir()
        (self.taller / "origen").write_text("example__project/ida/evidencia-desk.tar")
        (self.taller / "original.tar").write_text("retirado")
        self.assertEqual(self.pasada()["omitida"], "original-conservado")
        self.assertEqual((self.taller / "original.tar").read_text(), "retirado")
        self.assertTrue(otro.is_file())

    def test_una_copia_cambiada_despues_de_verificarla_conserva_el_original(self):
        paquete, copia = self.paquete(), None
        registrar = compresion.registrar

        def estropear(*argumentos):
            registrar(*argumentos)
            info = copia.stat()
            copia.write_bytes(b"!" * info.st_size)
            os.utime(copia, ns=(info.st_atime_ns, info.st_mtime_ns))

        copia = self.comprimido(paquete)
        with patch.object(compresion, "registrar", estropear):
            self.assertEqual(self.pasada()["razon"], "copia-distinta")
        self.assertTrue(paquete.is_file())
        self.assertEqual(self.pasada()["comprimir"]["cantidad"], 1)

    def test_una_copia_cambiada_mientras_se_comprueba_conserva_el_original(self):
        paquete = self.paquete()
        descomprimida = compresion.huella_descomprimida

        def antes_de_publicar(zstd, copia):
            resultado = descomprimida(zstd, copia)
            os.pwrite(copia.fileno(), b"roto", 0)
            return resultado

        with patch.object(compresion, "huella_descomprimida", antes_de_publicar):
            self.assertEqual(self.pasada()["razon"], "copia-distinta")
        self.assertTrue(paquete.is_file())
        self.assertFalse(self.comprimido(paquete).exists())

        def al_inspeccionar(ruta):
            if ruta.parent == self.taller:
                self.comprimido(paquete).write_bytes(b"roto")
            return False

        self.assertEqual(archivables.pasada(inspeccionar=al_inspeccionar)["compresion"]["razon"],
                         "copia-distinta")
        self.assertTrue(paquete.is_file())
        self.assertEqual(self.pasada()["comprimir"]["cantidad"], 1)

    def test_no_escribe_a_traves_de_un_enlace(self):
        ajeno = self.db.directorio.resolve() / "hasito/evidencia-ajena"
        ajeno.parent.mkdir(parents=True)
        ajeno.write_text("en uso")
        antes = ajeno.stat().st_mtime_ns
        paquete = self.paquete()
        self.taller.mkdir()
        for nombre in ("copia.zst", "filas.tsv", "origen"):
            (self.taller / nombre).symlink_to(ajeno)
        self.assertEqual(self.pasada()["comprimir"]["cantidad"], 1)
        self.assertEqual((ajeno.read_text(), ajeno.stat().st_mtime_ns), ("en uso", antes))
        self.assertEqual(self.taller.stat().st_mode & 0o777, 0o700)

        paquete, real = self.paquete(), compresion.Carpeta.info

        def cambiar_despues_de_mirar(carpeta, nombre):
            info = real(carpeta, nombre)
            if nombre == paquete.name and not paquete.is_symlink():
                paquete.unlink()
                paquete.symlink_to(ajeno)
            return info

        self.comprimido(paquete).unlink()
        with patch.object(compresion.Carpeta, "info", cambiar_despues_de_mirar):
            self.assertEqual(self.pasada()["razon"], "OSError")
        self.assertFalse(self.comprimido(paquete).exists())

    @skipUnless(sys.platform == "darwin", "en Linux es sólo un ruego")
    def test_la_relectura_no_sale_de_la_memoria(self):
        paquete = self.paquete()
        libc = ctypes.CDLL(None)
        libc.mincore.argtypes = [ctypes.c_void_p, ctypes.c_size_t, ctypes.c_char_p]

        def residentes(archivo):
            largo = os.fstat(archivo.fileno()).st_size
            with mmap.mmap(archivo.fileno(), largo, mmap.MAP_SHARED, mmap.PROT_READ | mmap.PROT_WRITE) as mapa:
                paginas = ctypes.create_string_buffer(largo // mmap.PAGESIZE + 1)
                libc.mincore(ctypes.addressof(ctypes.c_char.from_buffer(mapa)), largo, paginas)
                return sum(p & 1 for p in paginas.raw)

        with paquete.open("r+b", 0) as archivo:
            compresion.huella(archivo)
            self.assertGreater(residentes(archivo), 0)
            compresion.asentar(archivo.fileno())
            compresion.sacar_de_memoria(archivo)
            self.assertEqual(residentes(archivo), 0)

    def test_una_carpeta_que_se_vuelve_enlace_no_lleva_a_otra_parte(self):
        paquete = self.paquete()
        hasito = self.db.directorio.resolve() / "hasito"
        hasito.mkdir()
        (hasito / paquete.name).write_text("en uso")

        def mover(ruta):
            paquete.parent.rename(paquete.parent.with_name("movida"))
            paquete.parent.symlink_to(hasito)
            return False

        self.assertEqual(archivables.pasada(inspeccionar=mover)["compresion"]["omitida"],
                         "original-conservado")
        self.assertEqual([p.name for p in hasito.iterdir()], [paquete.name])
        self.assertTrue((paquete.parents[1] / "movida" / paquete.name).is_file())

    def test_un_final_ajeno_conserva_el_original(self):
        for enlazar in (os.symlink, os.link):
            paquete = self.paquete(enlazar.__name__)
            enlazar(self.previa(paquete, paquete.with_name("real")), self.comprimido(paquete))
            self.assertEqual(self.pasada()["razon"], "copia-no-regular")
            self.assertTrue(paquete.is_file())
            paquete.unlink()

    def test_un_registro_enlazado_conserva_el_original_y_no_se_escribe(self):
        for enlazar in (os.symlink, os.link):
            paquete = self.paquete(enlazar.__name__)
            ajeno = paquete.with_name("ajeno")
            ajeno.write_text("en uso")
            enlazar(ajeno, paquete.parents[1] / ".pao-tren-comprimidos.tsv")
            self.assertEqual(self.pasada()["razon"], "registro-no-regular")
            self.assertTrue(paquete.is_file())
            self.assertEqual(ajeno.read_text(), "en uso")
            paquete.unlink()

    def test_el_registro_guarda_rutas_raras_y_salta_las_que_no_caben(self):
        raro = self.paquete()
        raro.parent.rename(raro.parent.with_name("con\rretorno"))
        self.assertEqual(self.pasada()["comprimir"]["cantidad"], 1)
        self.paquete()
        cortado = self.paquete()
        cortado.parent.rename(cortado.parent.with_name("con\nsalto"))
        self.paquete()
        self.assertEqual(self.pasada()["comprimir"]["cantidad"], 1)
        filas = (raro.parents[1] / ".pao-tren-comprimidos.tsv").read_bytes().split(b"\n")
        self.assertEqual([fila.split(b"\t")[4:] for fila in filas],
                         [[b"con\rretorno/evidencia-desk.tar"], [b"evidencia/evidencia-desk.tar"], []])
        self.assertTrue((raro.parents[1] / "con\nsalto/evidencia-desk.tar").is_file())

    def test_la_copia_queda_en_disco_antes_de_quitar_el_original(self):
        for previa in (False, True):
            paquete = self.paquete(str(previa))
            if previa:
                self.previa(paquete)
            asentados, carpetas = {}, {}

            def anotar(real, donde):
                def paso(descriptor):
                    real(descriptor)
                    donde[os.fstat(descriptor).st_ino] = paquete.exists()
                return paso

            with patch.object(compresion, "asentar", anotar(compresion.asentar, asentados)), \
                    patch("compresion.os.fsync", anotar(os.fsync, carpetas)):
                self.assertEqual(self.pasada()["comprimir"]["cantidad"], 1)
            registro = paquete.parents[1] / ".pao-tren-comprimidos.tsv"
            self.assertEqual([asentados.get(p.stat().st_ino) for p in
                              (self.comprimido(paquete), registro)], [True] * 2)
            self.assertEqual([carpetas.get(p.stat().st_ino) for p in
                              (paquete.parent, registro.parent)], [True] * 2)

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
        informe = self.pasada()
        self.assertEqual(informe["comprimir"]["cantidad"], 0)
        self.assertNotIn("omitida", informe)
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
        with compresion.Taller(self.taller) as taller, patch.object(compresion, "retirar", side_effect=OSError):
            with self.assertRaises(OSError):
                compresion.comprimir(self.entrega, antes_de_quitar, taller, buscar_zstd(), lambda ruta: False)
        (self.taller / "copia.zst").write_text("a medias")
        self.assertTrue(antes_de_quitar.is_file() and self.comprimido(antes_de_quitar).is_file())
        self.assertEqual(self.pasada()["comprimir"]["cantidad"], 2)
        self.assertEqual(self.contenido(self.comprimido(antes_de_renombrar)), original)
        self.assertEqual([p.name for p in self.entrega.rglob("evidencia-*")],
                         ["evidencia-desk.tar.zst"] * 2)

    def test_un_corte_al_publicar_no_bloquea_la_siguiente(self):
        paquete = self.paquete()
        self.taller.mkdir()
        os.link(self.previa(paquete), self.taller / "copia.zst")
        self.assertEqual(self.pasada()["comprimir"]["cantidad"], 1)
        self.assertEqual(self.contenido(self.comprimido(paquete)), b"viejo" * 5000)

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
        self.assertFalse(self.taller.exists())
        with patch("compresion.buscar_zstd", return_value=None):
            self.assertEqual(self.pasada()["omitida"], "sin-zstd")
        self.assertTrue(paquete.is_file())

    def test_comprime_con_el_candado_del_repositorio_libre(self):
        self.paquete()
        (self.db.directorio / "config.json").write_text(json.dumps({"repos": {REPO: {}}}))
        self.db.guardar_paso(Estado(REPO, trenes=(Tren("viejo", (), Terminal("ABORTADO")),)), (), 1)
        tomados = []

        def tomar(archivo):
            with self.db.candado(REPO):
                tomados.append(os.fstat(archivo.fileno()).st_size > 0)

        with patch.object(compresion, "sacar_de_memoria", tomar):
            self.assertEqual(self.pasada()["comprimir"]["cantidad"], 1)
        self.assertEqual(tomados, [True])
