"""imagenes.py con un docker falso en PATH. Se mira qué imágenes quedan, qué se le pidió a Docker y el registro."""
import datetime
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

GUION = Path(__file__).resolve().parents[1] / 'imagenes.py'
ARRANQUE = """
import importlib.util, sys
spec = importlib.util.spec_from_file_location('imagenes', sys.argv[1])
m = importlib.util.module_from_spec(spec)
spec.loader.exec_module(m)
m.PRESION, m.PS_S = sys.argv[2], 1
sys.exit(m.main())
"""
DOCKER = '''#!/usr/bin/env python3
import json, os, sys, time
base = os.environ['FALSO']
estado = json.load(open(base + '/docker.json'))
args = sys.argv[1:]
with open(base + '/ordenes', 'a') as f:
    f.write(' '.join(args) + '\\n')
imagenes = estado['imagenes']
if estado.get('caido'):
    sys.exit('Cannot connect to the Docker daemon')
if args[:2] == ['image', 'ls']:
    for i, x in imagenes.items():
        for etiqueta in x['RepoTags']:
            print(etiqueta.rsplit(':', 1)[0], i)
elif args[:2] == ['image', 'inspect']:
    print(json.dumps([imagenes[args[2]]]))
elif args[0] == 'ps':
    if estado.get('ps_falla'):
        sys.exit('Error response from daemon')
    time.sleep(estado.get('ps_tarda', 0))
    if imagenes[args[-1].split('=')[1]].get('en_uso'):
        print('abc123')
elif args[:2] == ['image', 'rm']:
    if imagenes[args[2]].get('se_niega'):
        sys.exit('Error response from daemon: conflict: unable to delete')
    del imagenes[args[2]]
    json.dump(estado, open(base + '/docker.json', 'w'))
    for ruta, texto in estado.get('al_borrar', {}).items():
        open(ruta, 'w').write(texto)
'''


def hace(dias):
    cuando = datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(days=dias)
    return cuando.strftime('%Y-%m-%dT%H:%M:%S.123456789Z')


def imagen(*etiquetas, creada=30, etiquetada=30, **mas):
    return dict(RepoTags=list(etiquetas), RepoDigests=[], Created=hace(creada),
                Metadata={'LastTagTime': hace(etiquetada)}, **mas)


@unittest.skipIf(os.name == 'nt', 'corre en el desk')
class Imagenes(unittest.TestCase):
    def setUp(self):
        temporal = tempfile.TemporaryDirectory()
        self.addCleanup(temporal.cleanup)
        self.base = Path(temporal.name)
        self.estado = self.base / '.local/state/pao/imagenes'
        self.estado.mkdir(parents=True)
        self.presion = self.base / 'io'
        self.presion.write_text(self.psi(1))
        (self.base / 'docker').write_text(DOCKER)
        (self.base / 'docker').chmod(0o755)
        self.env = dict(HOME=str(self.base), FALSO=str(self.base), PATH=f"{self.base}:{os.environ['PATH']}")

    def psi(self, avg10):
        return f'some avg10={avg10}.00 avg60=0.00 avg300=0.00 total=1\n'

    def docker(self, *imagenes, **mas):
        datos = {f'sha256:{n}': x for n, x in enumerate(imagenes)}
        (self.base / 'docker.json').write_text(json.dumps(dict(imagenes=datos, **mas)))

    def quedan(self):
        datos = json.loads((self.base / 'docker.json').read_text())['imagenes']
        return [int(i.split(':')[1]) for i in datos]

    def ordenes(self):
        ruta = self.base / 'ordenes'
        return ruta.read_text().splitlines() if ruta.exists() else []

    def registro(self):
        ruta = self.estado / 'registro.tsv'
        return [l.split('\t')[1:] for l in ruta.read_text().splitlines()] if ruta.exists() else []

    def pasar(self, codigo=0):
        r = subprocess.run([sys.executable, '-I', '-B', '-c', ARRANQUE, str(GUION), str(self.presion)],
                           env=self.env, capture_output=True, text=True)
        self.assertEqual(r.returncode, codigo, r.stderr)

    def test_borra_solo_las_viejas_sin_uso_de_los_dos_repositorios(self):
        otro_digest = imagen('jale-r2-probe:d')
        otro_digest['RepoDigests'] = ['registro.example.com/otra@sha256:1']
        sin_fecha = imagen('jale-r2-probe:e')
        del sin_fecha['Created']
        sin_fecha['Metadata']['LastTagTime'] = '0001-01-01T00:00:00Z'
        self.docker(
            imagen('jale-r2-probe:a'),
            imagen('hasito-tool-origin-p:a', 'hasito-tool-origin-p:b', creada=8, etiquetada=8),
            imagen('jale-r2-probe-x:a'),
            imagen('hasito-tool-origin-p2:a'),
            imagen('registro.example.com/jale-r2-probe:a'),
            imagen('jale-r2-probe:b', 'otra:latest'),
            imagen('jale-r2-probe:c', 'hasito-tool-origin-p:c'),
            otro_digest,
            sin_fecha,
            imagen('jale-r2-probe:f', creada=6),
            imagen('jale-r2-probe:g', etiquetada=6),
            imagen('jale-r2-probe:h', en_uso=True),
            imagen('jale-r2-probe:i', se_niega=True),
        )
        self.pasar()
        self.assertEqual(self.quedan(), list(range(2, 13)))
        rm = [o for o in self.ordenes() if o.startswith('image rm')]
        self.assertEqual(rm, ['image rm sha256:0', 'image rm sha256:1', 'image rm sha256:12'])
        self.assertFalse([o for o in self.ordenes() if 'prune' in o or ' -f' in o])
        # Los detenidos también cuentan.
        self.assertIn('ps -aq --no-trunc --filter ancestor=sha256:11', self.ordenes())
        motivos = {l[1]: l[2] for l in self.registro() if l[0] == 'saltada'}
        self.assertEqual(motivos['jale-r2-probe:b,otra:latest'], 'tiene otro nombre')
        self.assertEqual(motivos['jale-r2-probe:e'], 'sin fecha')
        self.assertEqual(motivos['jale-r2-probe:h'], 'la usa un contenedor')
        self.assertIn('Docker se negó', motivos['jale-r2-probe:i'])
        self.assertEqual([l[0] for l in self.registro()].count('borrada'), 2)

    def test_apagado(self):
        self.docker(imagen('jale-r2-probe:a'))
        (self.estado / 'apagado').touch()
        self.pasar()
        self.assertEqual(self.ordenes(), [])

    def test_apagado_a_la_mitad(self):
        self.docker(imagen('jale-r2-probe:a'), imagen('jale-r2-probe:b'),
                    al_borrar={str(self.estado / 'apagado'): ''})
        self.pasar()
        self.assertEqual(self.quedan(), [1])

    def test_sin_docker_no_borra(self):
        self.docker(imagen('jale-r2-probe:a'), caido=True)
        self.pasar(codigo=3)
        self.assertEqual(self.quedan(), [0])
        self.assertEqual(self.registro()[0][0], 'parada')

    def test_para_si_docker_ps_falla(self):
        self.docker(imagen('jale-r2-probe:a'), ps_falla=True)
        self.pasar(codigo=3)
        self.assertEqual(self.quedan(), [0])

    def test_para_si_docker_ps_tarda(self):
        self.docker(imagen('jale-r2-probe:a'), imagen('jale-r2-probe:b'), ps_tarda=3)
        self.pasar(codigo=3)
        self.assertEqual(self.quedan(), [0, 1])

    def test_para_con_presion_de_disco_tambien_a_la_mitad(self):
        self.docker(imagen('jale-r2-probe:a'), imagen('jale-r2-probe:b'),
                    al_borrar={str(self.presion): self.psi(21)})
        self.pasar(codigo=3)
        self.assertEqual(self.quedan(), [1])
        self.assertEqual(self.registro()[-1], ['parada', '', 'io some avg10 en 21.0'])

    def test_sin_poder_leer_la_presion_no_borra(self):
        self.docker(imagen('jale-r2-probe:a'))
        self.presion.unlink()
        self.pasar(codigo=3)
        self.assertEqual(self.quedan(), [0])

    def test_el_registro_tiene_tope(self):
        self.docker()
        (self.estado / 'registro.tsv').write_text('vieja\n' * 200000)
        self.pasar()
        self.assertLess((self.estado / 'registro.tsv').stat().st_size, 1 << 20)
        self.assertEqual(self.registro()[-1][0], 'pasada')


if __name__ == '__main__':
    unittest.main()
