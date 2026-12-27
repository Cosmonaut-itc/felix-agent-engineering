"""La compresión de lo entregado sólo quita un original cuya copia releyó igual."""
import ctypes
import hashlib
import json
import mmap
import os
import shutil
import subprocess
import sys
from unittest import skipUnless
from unittest.mock import Mock, patch

from cortes import Corte, banco, vigilar
from test_tren import Aislado, BASE, REPO
import archivables
import compresion
import disco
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

    def test_el_registro_conserva_lo_ajeno_y_no_repite_ni_mezcla_filas(self):
        paquete = self.paquete()
        registro = paquete.parents[1] / ".pao-tren-comprimidos.tsv"
        suma = "a" * 64
        ajena = f"{suma}\t1\t{suma}\t2\tevidencia/evidencia-otra.tar\n"
        repetida = f"{suma}\t1\t{suma}\t2\tevidencia/evidencia-desk.tar\n"
        registro.write_text(ajena + repetida)
        self.assertEqual(self.pasada()["comprimir"]["cantidad"], 1)
        filas = registro.read_text().splitlines(keepends=True)
        self.assertEqual((filas[0], len(filas)), (ajena, 2))
        self.assertEqual(filas[1].split("\t")[2],
                         hashlib.sha256(self.comprimido(paquete).read_bytes()).hexdigest())

    def test_un_registro_que_no_es_nuestro_no_se_toca_ni_se_comprime_el_paquete(self):
        paquete = self.paquete()
        original = paquete.read_bytes()
        registro = paquete.parents[1] / compresion.REGISTRO
        suma = b"a" * 64
        buena = b"\t".join((suma, b"1", suma, b"2", b"evidencia/evidencia-otra.tar")) + b"\n"
        for ajeno in (b"nota sin salto final", b"nota\n", buena[:-1], buena + b"cortada\t12", buena + b"\n",
                      buena.replace(b"a" * 64, b"g" * 64, 1), buena.replace(b"a" * 64, b"a" * 63, 1),
                      buena.replace(b"\t2\t", b"\tdos\t"), buena.replace(b"\tevidencia/", b"\tmi\tnota/"),
                      buena[:buena.rindex(b"\t") + 1] + b"\n"):
            with self.subTest(ajeno):
                registro.write_bytes(ajeno)
                informe = self.pasada()
                self.assertEqual((informe["omitida"], informe["razon"], informe["comprimir"]["cantidad"]),
                                 ("original-conservado", "registro-ajeno", 0))
                self.assertEqual((registro.read_bytes(), paquete.read_bytes()), (ajeno, original))
                self.assertFalse(self.comprimido(paquete).exists())

    def test_un_registro_que_cambia_mientras_se_comprime_no_se_reemplaza(self):
        real = compresion.registrar, compresion.asentar
        suma = "a" * 64
        for cuando, nota, razon in (("al leer", "nota", "registro-ajeno"),
                                    ("al escribir", f"{suma}\t1\t{suma}\t2\totra.tar\n", "archivo-en-uso")):
            with self.subTest(cuando):
                paquete = self.paquete(cuando)
                registro = self.taller / paquete.parents[1].relative_to(self.entrega) / compresion.REGISTRO
                registrando = []

                def registrar(*args):
                    registrando.append(True)
                    if cuando == "al leer":
                        registro.write_text(nota)
                    real[0](*args)

                def asentar(fd):
                    if registrando and cuando == "al escribir":
                        registro.write_text(nota)
                    real[1](fd)

                with patch.object(compresion, "registrar", registrar), patch.object(compresion, "asentar", asentar):
                    self.assertEqual(self.pasada()["razon"], razon)
                self.assertEqual((paquete.parents[1] / compresion.REGISTRO).read_text(), nota)
                self.assertTrue(paquete.is_file())
                shutil.rmtree(paquete.parents[1])

    def fila(self, nombre):
        return f"{'a' * 64}\t1\t{'a' * 64}\t2\t{nombre}\n".encode()

    def con_registro(self, paquete, previo):
        """Deja el registro previo en la entrega y da la ruta que tendrá en el taller."""
        registro = paquete.parents[1] / compresion.REGISTRO
        if previo is not None:
            registro.write_bytes(previo)
        return self.taller / registro.relative_to(self.entrega)

    def al_publicar(self, registro, escribir, luego=lambda evento: None):
        """Escribe tras la última lectura y llama a luego en cada operación posterior."""
        escrito = []

        def vigia(evento, args):
            if escrito == [True]:
                luego(evento)
            elif not escrito and evento in ("mover", "os.rename") and str(args[1]).startswith(registro.name):
                escrito.append(False)
                escribir(registro)
                escrito[0] = True

        return vigilar(vigia)

    def sustituir(self, ruta, datos):
        nuevo = self.raiz / "otra"
        nuevo.write_bytes(datos)
        nuevo.rename(ruta)

    def test_lo_que_otro_escribe_al_publicar_el_registro_no_se_pierde(self):
        previo = self.fila("otra.tar")
        for caso, antes, escribir in (
                ("ausente", None, lambda r, nota: r.write_bytes(nota)),
                ("sustituido", previo, self.sustituir),
                ("reescrito", previo, lambda r, nota: r.write_bytes(nota))):
            for nota in (b"nota unica", self.fila("ajena.tar")):
                with self.subTest(caso, nota=nota):
                    paquete = self.paquete(caso)
                    original = paquete.read_bytes()
                    registro = self.con_registro(paquete, antes)
                    with self.al_publicar(registro, lambda r: escribir(r, nota)):
                        informe = self.pasada()
                    self.assertEqual((paquete.parents[1] / registro.name).read_bytes(), nota)
                    self.assertEqual((informe["omitida"], informe["razon"]), ("original-conservado", "archivo-en-uso"))
                    self.assertEqual(paquete.read_bytes(), original)
                    self.assertEqual(self.contenido(self.comprimido(paquete)), original)
                    self.assertEqual(len(list(paquete.parents[1].iterdir())), 2)
                    shutil.rmtree(paquete.parents[1])

    def test_lo_que_otro_escribe_en_el_registro_publicado_no_pierde_las_sumas(self):
        previo = self.fila("otra.tar")
        # Con la fila ya anotada, lo publicado y lo anterior tienen los mismos bytes.
        for caso, antes in (("ausente", None), ("presente", previo), ("repetido", previo)):
            for escribir in (lambda r, nota: r.write_bytes(nota), self.sustituir):
                for nota in (b"nota unica", self.fila("ajena.tar")):
                    with self.subTest(caso, nota=nota):
                        shutil.rmtree(self.entrega, ignore_errors=True)
                        paquete = self.paquete(caso)
                        original = paquete.read_bytes()
                        registro = self.con_registro(paquete, antes)
                        entregado = paquete.parents[1] / registro.name
                        if caso == "repetido":
                            self.pasada()
                            self.paquete(caso)
                        sumas = entregado.read_bytes() if antes else None
                        inode = entregado.stat().st_ino if antes else None
                        escrito = []

                        def asentar(fd, real=disco.asentar):
                            if not escrito and registro.exists() and registro.stat().st_ino != inode:
                                escrito.append(True)
                                escribir(registro, nota)
                            real(fd)

                        with patch("disco.asentar", asentar):
                            informe = self.pasada()
                        self.assertEqual(escrito, [True])
                        self.assertEqual((informe.get("omitida"), informe.get("razon")),
                                         ("original-conservado", "archivo-en-uso"))
                        self.assertEqual(entregado.read_bytes(), nota)
                        self.assertEqual([r.read_bytes() for r in entregado.parent.glob(registro.name + "-*")],
                                         [sumas] if antes else [])
                        self.assertEqual(paquete.read_bytes(), original)
                        self.assertEqual(self.contenido(self.comprimido(paquete)), original)

    def test_un_registro_quitado_al_publicar_no_se_repone(self):
        paquete = self.paquete()
        registro = self.con_registro(paquete, self.fila("otra.tar"))
        with self.al_publicar(registro, os.unlink):
            self.assertEqual(self.pasada().get("razon"), "archivo-en-uso")
        self.assertTrue(paquete.is_file() and self.comprimido(paquete).is_file())
        self.assertEqual([p.name for p in paquete.parents[1].iterdir()], ["evidencia"])

    def test_lo_que_llega_mientras_se_devuelve_lo_ajeno_tampoco_se_pierde(self):
        for segunda in (b"segunda", None):
            with self.subTest(segunda):
                paquete = self.paquete()
                registro = self.con_registro(paquete, self.fila("otra.tar"))
                llegadas = []

                def llegar(_):
                    if not llegadas and registro.read_bytes() != b"primera":
                        llegadas.append(True)
                        if segunda:
                            self.sustituir(registro, segunda)
                        else:
                            registro.unlink()

                with self.al_publicar(registro, lambda r: r.write_bytes(b"primera"), llegar):
                    informe = self.pasada()
                self.assertEqual((informe.get("razon"), llegadas), ("archivo-en-uso", [True]))
                self.assertTrue(paquete.is_file() and self.comprimido(paquete).is_file())
                quedan = {p.read_bytes() for p in paquete.parents[1].iterdir() if p.is_file()}
                self.assertEqual(quedan, {b"primera", segunda} - {None})
                shutil.rmtree(paquete.parents[1])

    def test_un_corte_al_publicar_no_deja_borrar_lo_ajeno(self):
        nota = self.fila("ajena.tar")
        for corte in range(1, 100):
            paquete = self.paquete()
            carpeta = paquete.parents[1]
            original = paquete.read_bytes()
            registro = self.con_registro(paquete, self.fila("otra.tar"))
            pasos = []

            def cortar(_):
                pasos.append(True)
                if len(pasos) >= corte:
                    raise Corte

            with self.subTest(corte=corte):
                try:
                    with self.al_publicar(registro, lambda r: self.sustituir(r, nota), cortar):
                        self.pasada()
                except Corte:
                    pass
                for _ in range(2):
                    self.pasada()
                archivos = [p.read_bytes() for p in carpeta.iterdir() if p.is_file()]
                self.assertTrue(any(nota in datos for datos in archivos))
                self.assertEqual(self.contenido(self.comprimido(paquete)), original)
                self.assertEqual(list(self.taller.iterdir()), [])
            shutil.rmtree(carpeta)
            if len(pasos) < corte:
                break
        self.assertGreater(corte, 3)
        self.assertLess(corte, 99)

    def test_un_registro_vacio_se_completa(self):
        paquete = self.paquete()
        registro = self.con_registro(paquete, b"")
        self.assertEqual(self.pasada()["comprimir"]["cantidad"], 1)
        self.assertEqual(len((paquete.parents[1] / registro.name).read_bytes().splitlines()), 1)
        self.assertEqual(len(list(paquete.parents[1].iterdir())), 2)

    def test_otro_escritor_junto_a_cada_comprobacion_deja_una_copia_buena(self):
        def reemplazar(ruta):
            nuevo = self.raiz / "otra"
            nuevo.write_bytes(b"ajena")
            nuevo.rename(ruta)

        def en_el_taller(patron):
            (ruta,) = self.taller.rglob(patron)
            return ruta

        for funcion, patron, razon in (("sacar_de_memoria", "*.parcial", "copia-distinta"),
                                       ("registrar", "*.zst", "archivo-en-uso"),
                                       ("registrar", "*.tar", "archivo-en-uso")):
            with self.subTest(patron):
                paquete = self.paquete()
                original = paquete.read_bytes()
                real = getattr(compresion, funcion)

                def con_otro(*args):
                    real(*args)
                    reemplazar(en_el_taller(patron))

                with patch.object(compresion, funcion, con_otro):
                    informe = self.pasada()
                self.assertEqual((informe.get("omitida"), informe.get("razon")), ("original-conservado", razon))
                if patron == "*.tar":
                    self.assertEqual(paquete.read_bytes(), b"ajena")
                    self.assertEqual(self.contenido(self.comprimido(paquete)), original)
                else:
                    self.assertEqual(paquete.read_bytes(), original)
                shutil.rmtree(paquete.parents[1])

    def test_un_lote_abierto_durante_la_inspeccion_para_la_pasada(self):
        paquete = self.paquete()

        def abrir(ruta):
            self.db.guardar_paso(Estado(REPO, trenes=(Tren("vivo", (), Congelado(BASE)),)), (), 1)
            return False

        informe = archivables.pasada(inspeccionar=abrir)["compresion"]
        self.assertEqual(informe["omitida"], "tren-en-marcha")
        self.assertTrue(paquete.is_file())

    def previa(self, paquete, ruta=None):
        """Un .zst bueno, como el que deja una pasada cortada antes de quitar el original."""
        ruta = ruta or self.comprimido(paquete)
        ruta.write_bytes(subprocess.run([buscar_zstd(), "-c", str(paquete)],
                                        capture_output=True, check=True).stdout)
        return ruta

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
            if self.taller in ruta.parents:
                return False
            paquete.parent.rename(paquete.parent.with_name("movida"))
            paquete.parent.symlink_to(hasito)
            return False

        self.assertEqual(archivables.pasada(inspeccionar=mover)["compresion"]["comprimir"]["cantidad"], 1)
        self.assertEqual([p.name for p in hasito.iterdir()], [paquete.name])
        self.assertTrue((paquete.parents[1] / "movida" / self.comprimido(paquete).name).is_file())

    def test_un_final_ajeno_conserva_el_original(self):
        for enlazar in (os.symlink, os.link):
            paquete = self.paquete(enlazar.__name__)
            enlazar(self.previa(paquete, paquete.with_name("real")), self.comprimido(paquete))
            self.assertEqual(self.pasada()["omitida"], "original-conservado")
            self.assertTrue(paquete.is_file())
            paquete.unlink()

    def test_un_registro_enlazado_conserva_el_original_y_no_se_escribe(self):
        for enlazar in (os.symlink, os.link):
            paquete = self.paquete(enlazar.__name__)
            ajeno = paquete.with_name("ajeno")
            ajeno.write_text("en uso")
            enlazar(ajeno, paquete.parents[1] / ".pao-tren-comprimidos.tsv")
            self.assertEqual(self.pasada()["omitida"], "original-conservado")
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
        informe = self.pasada(ocupadas=(abierto.parents[1],))
        self.assertEqual([informe[k]["cantidad"] for k in ("ocupado", "comprimir")], [1, 1])
        self.assertTrue(abierto.is_file())
        self.assertFalse(libre.exists())

    def test_espera_a_que_no_haya_trenes_y_respeta_el_limite(self):
        paquetes = [self.paquete("a"), self.paquete("b")]
        self.db.guardar_paso(Estado(REPO, trenes=(Tren("vivo", (), Congelado(BASE)),)), (), 1)
        self.assertEqual(self.pasada()["omitida"], "tren-en-marcha")
        self.assertTrue(all(p.is_file() for p in paquetes))
        self.db.guardar_paso(Estado(REPO, trenes=(Tren("vivo", (), Terminal("ABORTADO")),)), (), 2)
        # El límite se mira antes de cada paquete: el que ya empezó termina.
        with patch("compresion.time", Mock(monotonic=Mock(side_effect=(0, 118, 119, 120)))):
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

    def test_una_entrega_desaparece_y_las_demas_siguen(self):
        ido, libre = self.paquete("a"), self.paquete("b")

        def llevar(ruta):
            if ruta == ido.parents[1]:
                ruta.rename(self.raiz / "fuera")
            return False

        informe = archivables.pasada(inspeccionar=llevar)["compresion"]
        self.assertEqual(informe["comprimir"]["cantidad"], 1)
        self.assertFalse(libre.exists())
        self.assertTrue((self.raiz / "fuera/evidencia" / ido.name).is_file())

    def test_toma_solo_la_carpeta_que_inspecciono(self):
        paquete = self.paquete()

        def sustituir(ruta):
            if ruta == paquete.parents[1]:
                ruta.rename(self.raiz / "otra")
                self.paquete()
            return False

        informe = archivables.pasada(inspeccionar=sustituir)["compresion"]
        self.assertEqual(informe["razon"], "entrega-sustituida")
        self.assertTrue(paquete.is_file())

    def test_recupera_incluso_sin_zstd_o_con_tren_y_no_pisa(self):
        for causa in ("sin-zstd", "tren-en-marcha"):
            paquete = self.paquete(causa)
            carpeta = paquete.parents[1]
            destino = self.taller / carpeta.relative_to(self.entrega)
            destino.parent.mkdir(parents=True, exist_ok=True)
            carpeta.rename(destino)

            def ocupar(evento, args):
                if evento == "mover" and args[1] == causa:
                    carpeta.mkdir(exist_ok=True)

            if causa == "tren-en-marcha":
                self.db.guardar_paso(Estado("example/other", trenes=(Tren("vivo", (), Congelado(BASE)),)), (), 1)
            zstd = None if causa == "sin-zstd" else buscar_zstd()
            with vigilar(ocupar), patch("compresion.buscar_zstd", return_value=zstd):
                self.assertEqual(self.pasada()["omitida"], causa)
            self.assertEqual(list(carpeta.iterdir()), [])
            self.assertTrue((carpeta.with_name(causa + "-devuelta-1") / "evidencia" / paquete.name).is_file())

    def test_sin_movimiento_exclusivo_no_se_toma_nada(self):
        paquete = self.paquete()
        with patch("disco.ctypes.CDLL", return_value=object()):
            informe = self.pasada()
        self.assertIn("omitida", informe)
        self.assertTrue(paquete.is_file())
        self.assertFalse(list(self.taller.rglob("evidencia-*")))

    def test_una_entrega_que_no_vuelve_se_informa_y_vuelve_despues(self):
        paquete = self.paquete()
        real = compresion.devolver
        with patch.object(compresion, "devolver", side_effect=OSError):
            informe = self.pasada()
        self.assertEqual(informe["comprimir"]["cantidad"], 1)
        self.assertEqual(informe["entregas_pendientes"],
                         [{"razon": "OSError", "ruta": "comprimiendo/example__project/viejo"}])
        self.assertTrue((self.taller / self.comprimido(paquete).relative_to(self.entrega)).exists())
        self.assertIs(compresion.devolver, real)
        self.assertEqual(self.pasada()["entregas_pendientes"], [])
        self.assertTrue(self.comprimido(paquete).exists())

    def test_una_entrega_atascada_no_frena_a_las_demas(self):
        paquete = self.paquete()
        for grupo in ("a", "z"):
            for lote in ("uno", "dos"):
                nota = self.taller / grupo / lote / "nota"
                nota.parent.mkdir(parents=True)
                nota.write_text(lote)
        (self.entrega / "a").write_text("ajeno")
        for _ in range(2):
            informe = self.pasada()
            self.assertNotIn("omitida", informe)
            self.assertEqual([p["ruta"] for p in informe["entregas_pendientes"]],
                             ["comprimiendo/a/dos", "comprimiendo/a/uno"])
        self.assertFalse(paquete.exists())
        self.assertEqual({p.parent.name for p in (self.entrega / "z").rglob("nota")}, {"uno", "dos"})
        (self.entrega / "a").unlink()
        self.assertEqual(self.pasada()["entregas_pendientes"], [])
        self.assertTrue((self.entrega / "a/uno/nota").is_file())

    def test_un_par_sin_comprobar_en_el_taller_para_la_compresion(self):
        paquete, atascado = self.paquete(), self.paquete("atascado")
        self.comprimido(atascado).write_bytes(b"otra cosa")
        (self.taller / "a").mkdir(parents=True)
        atascado.parents[1].rename(self.taller / "a/lote")
        (self.entrega / "a").write_text("ajeno")
        self.assertEqual(self.pasada()["razon"], "copia-sin-comprobar")
        self.assertTrue(paquete.is_file())
        (self.entrega / "a").unlink()
        self.assertEqual(self.pasada()["razon"], "copia-distinta")

    def test_el_nombre_alternativo_cabe_aunque_el_original_sea_largo(self):
        for nombre in ("y" * 252, "y" + "ñ" * 126):
            paquete = self.paquete(nombre)

            def ocupar(ruta):
                if self.taller in ruta.parents:
                    paquete.parents[1].mkdir(exist_ok=True)
                return False

            informe = archivables.pasada(inspeccionar=ocupar)["compresion"]
            self.assertNotIn("omitida", informe)
            self.assertEqual(informe["entregas_pendientes"], [])
            (vuelta,) = paquete.parents[2].glob(nombre[:100] + "*-devuelta-1")
            self.assertLessEqual(len(os.fsencode(vuelta.name)), 255)
            self.assertTrue((vuelta / "evidencia" / self.comprimido(paquete).name).is_file())

    def test_el_hijo_anterior_no_escribe_en_el_nuevo_parcial(self):
        paquete = self.paquete()
        self.taller.mkdir()
        with (self.taller / ("a" * 32 + ".parcial")).open("wb") as previo:
            self.assertEqual(self.pasada()["comprimir"]["cantidad"], 1)
            previo.write(b"tarde")
        self.assertEqual(self.contenido(self.comprimido(paquete)), b"viejo" * 5000)

    def test_disco_y_sumas_antes_de_quitar_el_original(self):
        for previa in (False, True):
            paquete = self.paquete(str(previa))
            if previa:
                self.previa(paquete)
            tar = self.taller / paquete.relative_to(self.entrega)
            copia = self.comprimido(tar)
            registro = tar.parents[1] / compresion.REGISTRO
            asentados, leidas, quitados = set(), [], []
            real = compresion.sacar_de_memoria

            def vigia(evento, args):
                if evento in ("fsync", "fcntl.fcntl"):
                    asentados.add(os.fstat(args[0]).st_ino)
                if evento == "os.remove" and args[0] == tar.name:
                    self.assertTrue(tar.exists())
                    for ruta in (copia, registro, copia.parent, registro.parent):
                        self.assertIn(ruta.stat().st_ino, asentados)
                    self.assertEqual(leidas, [copia.stat().st_ino])
                    quitados.append(tar)

            def expulsar(archivo):
                leidas.append(os.fstat(archivo.fileno()).st_ino)
                self.assertIn(leidas[-1], asentados)
                real(archivo)

            with vigilar(vigia), patch.object(compresion, "sacar_de_memoria", expulsar):
                self.assertEqual(self.pasada()["comprimir"]["cantidad"], 1)
            self.assertEqual(quitados, [tar])

    def test_error_al_asentar_conserva_el_original_y_para(self):
        primero, segundo = self.paquete("a"), self.paquete("b")
        with patch("compresion.asentar", side_effect=OSError):
            self.assertEqual(self.pasada()["omitida"], "original-conservado")
        self.assertTrue(primero.exists() and segundo.exists())
        self.assertEqual(self.pasada()["comprimir"]["cantidad"], 2)

    def test_prioridad_baja_y_busqueda(self):
        ruta = buscar_zstd()
        with patch("shutil.which", side_effect=[None, ruta]) as buscar:
            self.assertEqual(buscar_zstd(), ruta)
            self.assertEqual([c.args[0] for c in buscar.call_args_list], ["zstd", "/opt/homebrew/bin/zstd"])
        self.paquete()
        with patch("subprocess.Popen", wraps=subprocess.Popen) as procesos:
            self.assertEqual(self.pasada()["comprimir"]["cantidad"], 1)
        self.assertEqual([c.args[0][:4] for c in procesos.call_args_list], [["nice", "-n", "15", ruta]] * 2)

    @skipUnless(shutil.which("lsof"), "requiere lsof")
    def test_descriptor_abierto_entre_inspeccion_y_traslado(self):
        paquete = self.paquete()
        abiertos = []

        def inspeccionar(ruta):
            if ruta == paquete.parents[1]:
                archivo = paquete.open()
                self.addCleanup(archivo.close)
                abiertos.append(archivo)
                return False
            return archivables.ocupado(ruta)

        informe = archivables.pasada(inspeccionar=inspeccionar)["compresion"]
        self.assertEqual(informe["ocupado"]["cantidad"], 1)
        self.assertTrue(paquete.is_file())

    # Simulamos muerte del proceso en cada barrera. El orden y el vaciado real se prueban aparte.
    @patch("disco.fcntl", object())
    @patch("os.fsync", lambda fd: None)
    def test_cortes_y_terceros(self):
        def preparar():
            for ruta in (self.entrega, self.taller):
                if ruta.exists():
                    shutil.rmtree(ruta)
            self.paquete()

        def comprimir():
            return compresion.comprimir_entregados(self.entrega, self.taller, seco=False,
                                                   inspeccionar=lambda ruta: False, tren_en_marcha=lambda: False)

        paquete = self.paquete()
        original = paquete.read_bytes()
        copia = self.comprimido(paquete)
        carpeta = paquete.parents[1]
        total = banco(comprimir)
        self.assertTrue(copia.is_file())
        for paso in range(1, total + 1):
            with self.subTest(corte=paso):
                preparar()
                banco(comprimir, paso)
                tar = paquete if carpeta.exists() else self.taller / paquete.relative_to(self.entrega)
                self.assertEqual(tar.read_bytes() if tar.exists() else self.contenido(self.comprimido(tar)), original)
                comprimir()
                comprimir()
                self.assertEqual(self.contenido(copia), original)
                self.assertFalse(paquete.exists())
                self.assertEqual(len((carpeta / compresion.REGISTRO).read_bytes().splitlines()), 1)
                self.assertFalse(list(self.taller.iterdir()))

        def sustituir(*_):
            if paquete.exists():
                nuevo = paquete.parent / "otra"
                nuevo.write_bytes(b"ajena")
                nuevo.rename(copia)

        def recrear(*_):
            if not carpeta.exists():
                carpeta.mkdir()
                (carpeta / "nota").write_bytes(b"ajena")

        for tercero in (sustituir, recrear):
            for paso in range(1, total + 1):
                with self.subTest(tercero=tercero, paso=paso):
                    preparar()
                    banco(comprimir, paso, tercero)
                    if copia.exists() and copia.read_bytes() == b"ajena":
                        comprimir()
                        self.assertEqual(copia.read_bytes(), b"ajena")
                        self.assertEqual(paquete.read_bytes(), original)
                    else:
                        (final,) = self.entrega.rglob(copia.name)
                        self.assertEqual(self.contenido(final), original)
                        if carpeta != final.parents[1]:
                            self.assertEqual((carpeta / "nota").read_bytes(), b"ajena")

    def test_cada_intento_usa_un_nombre_nuevo_y_exclusivo(self):
        self.paquete()
        temporales = []

        def vigia(evento, args):
            if evento == "open" and str(args[0]).endswith(".parcial"):
                self.assertTrue(args[2] & os.O_EXCL)
                temporales.append(args[0])

        with vigilar(vigia), patch("compresion.asentar", side_effect=OSError):
            self.pasada()
            self.pasada()
        self.assertEqual(len(set(temporales)), 2)

    def test_entre_paquetes_de_la_misma_carpeta_vuelve_a_mirar_el_tren(self):
        primero, segundo = self.paquete(), self.paquete(nombre="evidencia-otro.tar")

        def arrancar(evento, args):
            if evento == "os.remove" and args[0] == primero.name:
                self.db.guardar_paso(Estado("example/other", trenes=(Tren("vivo", (), Congelado(BASE)),)), (), 1)

        with vigilar(arrancar):
            informe = self.pasada()
        self.assertEqual(informe["omitida"], "tren-en-marcha")
        self.assertFalse(primero.exists())
        self.assertTrue(segundo.exists())

    def test_un_grupo_sustituido_por_enlace_no_desvia_la_pasada(self):
        paquete = self.paquete()
        fuera = self.entrega.parent / "hasito"
        fuera.mkdir()
        ajeno = fuera / paquete.parents[1].name / paquete.name
        ajeno.parent.mkdir()
        ajeno.write_bytes(b"en uso")

        def cambiar(ruta):
            ruta.parent.rename(self.raiz / "otro")
            ruta.parent.symlink_to(fuera)
            return False

        self.assertIn("omitida", archivables.pasada(inspeccionar=cambiar)["compresion"])
        self.assertEqual(ajeno.read_bytes(), b"en uso")
        self.assertEqual(list(ajeno.parent.iterdir()), [ajeno])
