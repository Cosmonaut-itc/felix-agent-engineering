"""El instalador con un HOME temporal y un launchctl simulado."""
from __future__ import annotations

import os
from pathlib import Path
import plistlib
import subprocess
import sys
import tempfile
import unittest

INSTALAR = Path(__file__).resolve().parents[1] / 'instalar.sh'
LAUNCHCTL = '''#!/bin/sh
echo "$1" >> "$FALSO/llamadas"
case "$1" in
  print) [ -e "$FALSO/cargado" ] ;;
  bootout) rm "$FALSO/cargado" ;;
  bootstrap) [ -f "$3" ] && [ ! -e "$FALSO/cargado" ] && touch "$FALSO/cargado" ;;
esac
'''


@unittest.skipUnless(sys.platform == 'darwin', 'sólo macOS')
class InstalarTests(unittest.TestCase):
    def setUp(self):
        temporal = tempfile.TemporaryDirectory()
        self.addCleanup(temporal.cleanup)
        # Un HOME con espacio y & comprueba las comillas y el XML.
        self.home = Path(temporal.name) / 'casa & cia'
        self.home.mkdir()
        self.falso = Path(temporal.name) / 'falso'
        self.falso.mkdir()
        launchctl = self.falso / 'launchctl'
        launchctl.write_text(LAUNCHCTL)
        launchctl.chmod(0o755)
        self.programa = self.home / '.local/lib/pao-git-memoria/vigilante.py'
        self.plist = self.home / 'Library/LaunchAgents/local.pao.git-memoria.plist'

    def correr(self, *args):
        entorno = dict(os.environ, HOME=str(self.home), FALSO=str(self.falso),
                       PATH=f'{self.falso}:/usr/bin:/bin:/usr/sbin:/sbin')
        return subprocess.run(['/bin/bash', str(INSTALAR), *args], env=entorno,
                              stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, timeout=60)

    def acciones(self):
        registro = self.falso / 'llamadas'
        lineas = registro.read_text().split() if registro.exists() else []
        registro.write_text('')
        return [x for x in lineas if x != 'print']

    def test_instala_repite_cambia_y_desinstala(self):
        r = self.correr()
        self.assertEqual(r.returncode, 0, r.stdout)
        self.assertEqual(self.acciones(), ['bootstrap'])
        self.assertEqual(self.programa.read_bytes(), INSTALAR.with_name('vigilante.py').read_bytes())
        unidad = plistlib.loads(self.plist.read_bytes())
        self.assertEqual(unidad['Label'], 'local.pao.git-memoria')
        self.assertEqual(unidad['ProgramArguments'], ['/usr/bin/python3', '-I', str(self.programa)])
        self.assertIs(unidad['KeepAlive'], True)
        self.assertIs(unidad['RunAtLoad'], True)
        self.assertTrue(Path(unidad['StandardOutPath']).parent.is_dir())

        self.assertEqual(self.correr().returncode, 0)
        self.assertEqual(self.acciones(), [])

        self.assertEqual(self.correr('--umbral-gb', '4', '--seco').returncode, 0)
        self.assertEqual(self.acciones(), ['bootout', 'bootstrap'])
        self.assertEqual(plistlib.loads(self.plist.read_bytes())['ProgramArguments'][3:],
                         ['--umbral-gb', '4', '--seco'])

        for esperado in (['bootout'], []):
            r = self.correr('--desinstalar')
            self.assertEqual(r.returncode, 0, r.stdout)
            self.assertEqual(self.acciones(), esperado)
            self.assertFalse(self.plist.exists())
            self.assertFalse(self.programa.exists())

    def test_vuelve_a_cargar_si_el_servicio_no_esta(self):
        self.correr()
        (self.falso / 'cargado').unlink()
        self.acciones()
        self.assertEqual(self.correr().returncode, 0)
        self.assertEqual(self.acciones(), ['bootstrap'])

    def test_opcion_invalida_no_instala(self):
        for args in (['--umbral-gb', '0'], ['--otra'], ['--una-vez'], ['--desinstalar', '--seco']):
            self.assertNotEqual(self.correr(*args).returncode, 0, args)
            self.assertFalse(self.plist.exists())
            self.assertFalse(self.programa.exists())
        self.assertEqual(self.acciones(), [])


if __name__ == '__main__':
    unittest.main()
