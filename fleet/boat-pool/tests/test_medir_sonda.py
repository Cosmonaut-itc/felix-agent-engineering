import json
from pathlib import Path
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import medir_sonda


def probe(vm, run, verdict, ms, repair, *, cause=None, mode='sombra', moment='2026-12-01T10:00:00Z'):
    event = {'evento': 'sonda', 'en': moment, 'vm': vm, 'veredicto': verdict, 'ms': ms,
             'modo': mode, 'reparar': repair, 'corrida': run}
    if cause is not None:
        event['causa'] = cause
    return event


class MedirSonda(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        base = Path(temp.name)
        self.state, self.runs = base / 'boat-pool', base / 'runs'

    def journal(self, vm, *items):
        folder = self.state / 'vms' / vm
        folder.mkdir(parents=True)
        events = [json.dumps(item) + '\n' for item in items]
        (folder / 'eventos.jsonl').write_text(''.join(events) + '{"evento": "sonda", "incompleto"')

    def result(self, run, **fields):
        (self.runs / run).mkdir(parents=True)
        (self.runs / run / 'result.json').write_text(json.dumps(fields))

    def test_resume_latencias_veredictos_y_falsos_positivos(self):
        self.journal(
            'vm-1',
            probe('vm-1', 'vieja', 'sana', 9000, True, moment='2026-11-30T23:59:59Z'),
            probe('vm-1', 'r1', 'sana', 300, True),
            probe('vm-1', 'r2', 'enferma', 100, True, cause='contenedor-no-arranca'),
            probe('vm-1', 'r3', 'enferma', 20, False, cause='docker-sin-respuesta'),
            {'evento': 'concedido', 'en': '2026-12-01T10:00:01Z', 'vm': 'vm-1', 'corrida': 'r1'},
        )
        self.journal(
            'vm-2',
            probe('vm-2', 'r4', 'enferma', 200, True, cause='contenedor-no-arranca'),
            probe('vm-2', 'r5', 'indeterminada', 10, False, cause='plazo'),
            probe('vm-2', 'r6', 'enferma', 30, False, cause='broker-ausente', mode='activa'),
            probe('vm-2', '../r2', 'enferma', 40, False, cause='broker-ausente'),
        )
        self.result('r2', host='boat', vm='vm-1', code=0)
        self.result('r3', host='boat', vm='vm-1', code=1)
        self.result('r4', host='boat', vm='vm-1', code=0)

        rows = medir_sonda.summary(self.state, self.runs, '2026-12-01')
        self.assertEqual(rows, [
            ('sondas', 7),
            ('ms', 'reparar', 3, 200, 300, 300),
            ('ms', 'sin-reparar', 4, 20, 40, 40),
            ('veredicto', 'enferma', 5),
            ('veredicto', 'indeterminada', 1),
            ('veredicto', 'sana', 1),
            ('indeterminada', 'plazo', 1),
            ('sombra-enferma', 'falso-positivo', 1),
            ('sombra-enferma', 'corrida-roja', 1),
            ('sombra-enferma', 'sin-resultado', 2),
            ('falso-positivo', 'vm-1', 'r2', 'contenedor-no-arranca', '2026-12-01T10:00:00Z'),
        ])

    def test_sin_sondas_da_na(self):
        self.assertEqual(medir_sonda.summary(self.state, self.runs)[:3], [
            ('sondas', 0), ('ms', 'reparar', 0, 'NA', 'NA', 'NA'), ('ms', 'sin-reparar', 0, 'NA', 'NA', 'NA'),
        ])


if __name__ == '__main__':
    unittest.main()
