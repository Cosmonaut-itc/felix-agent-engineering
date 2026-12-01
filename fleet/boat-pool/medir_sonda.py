"""Resume los eventos `sonda` del pool para decidir si la sonda pasa de `sombra` a `activa`.

Uso: /usr/bin/python3 -I -B medir_sonda.py [--estado DIR] [--corridas DIR] [--desde AAAA-MM-DD]
"""
from __future__ import annotations

import argparse
from collections import Counter
import csv
import json
import math
import os
from pathlib import Path
import sys


def events(path):
    with path.open('rb') as stream:
        return [json.loads(line) for line in stream if line.endswith(b'\n')]


def percentile(values, fraction):
    ordered = sorted(values)
    return ordered[max(0, math.ceil(fraction * len(ordered)) - 1)]


def read_result(runs, run):
    if not isinstance(run, str) or Path(run).name != run or run in ('', '.', '..'):
        return None
    try:
        with (runs / run / 'result.json').open(encoding='utf-8') as stream:
            result = json.load(stream)
    except (OSError, ValueError):
        return None
    return result if isinstance(result, dict) else None


def summary(state, runs, since=''):
    probes = [item for journal in sorted((state / 'vms').glob('*/eventos.jsonl'))
              for item in events(journal) if item.get('evento') == 'sonda' and item['en'] >= since]
    rows = [('sondas', len(probes))]
    for repair, name in ((True, 'reparar'), (False, 'sin-reparar')):
        values = [item['ms'] for item in probes if item['reparar'] is repair]
        if values:
            rows.append(('ms', name, len(values), percentile(values, 0.5), percentile(values, 0.95), max(values)))
        else:
            rows.append(('ms', name, 0, 'NA', 'NA', 'NA'))
    rows.extend(('veredicto', verdict, count)
                for verdict, count in sorted(Counter(item['veredicto'] for item in probes).items()))
    rows.extend(('indeterminada', cause, count) for cause, count in sorted(Counter(
        item['causa'] for item in probes if item['veredicto'] == 'indeterminada').items()))
    outcomes = Counter()
    false_positives = []
    for item in probes:
        if item['veredicto'] != 'enferma' or item['modo'] != 'sombra':
            continue
        result = read_result(runs, item['corrida'])
        if result is None or result.get('host') != 'boat' or result.get('vm') != item['vm']:
            outcomes['sin-resultado'] += 1
        elif result.get('code') == 0:
            outcomes['falso-positivo'] += 1
            false_positives.append(item)
        else:
            outcomes['corrida-roja'] += 1
    rows.extend(('sombra-enferma', outcome, outcomes[outcome])
                for outcome in ('falso-positivo', 'corrida-roja', 'sin-resultado'))
    rows.extend(('falso-positivo', item['vm'], item['corrida'], item['causa'], item['en']) for item in false_positives)
    return rows


def main(argv=None):
    state_home = Path(os.environ.get('XDG_STATE_HOME') or Path.home() / '.local/state')
    jale = Path(os.environ.get('SEN_BOAT_STATE') or Path.home() / '.local/state/jale/boat')
    cli = argparse.ArgumentParser(prog='medir_sonda')
    cli.add_argument('--estado', type=Path, default=state_home / 'boat-pool')
    cli.add_argument('--corridas', type=Path, default=jale / 'runs')
    cli.add_argument('--desde', default='')
    args = cli.parse_args(argv)
    writer = csv.writer(sys.stdout, delimiter='\t', lineterminator='\n')
    writer.writerows(summary(args.estado, args.corridas, args.desde))
    return 0


if __name__ == '__main__':
    sys.exit(main())
