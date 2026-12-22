"""¿Puede una versión del motor convivir con ticks de la anterior? Sin declararlo, no."""
from dataclasses import fields
import json
from pathlib import Path
import subprocess
import sys

RESUMEN = "fleet/tren/formato_guardado.json"
DECLARACIONES = "fleet/tren/convive/"
# Lo que un tick puede cargar.
MOTOR = ("fleet/tren/pao-tren", ":(glob)fleet/tren/**/*.py", ":(exclude,glob)fleet/tren/tests/**")


def formato_guardado(db):
    """Tipos, campos, motivos, tablas y versiones que un tick escribe y otro lee."""
    import dominio
    from ledger import Ledger
    tablas = [n for n, in db.execute("SELECT name FROM sqlite_master WHERE type='table' ORDER BY name")]
    return {"tipos": {n: [f.name for f in fields(t)] for n, t in sorted(dominio._TIPOS.items())},
            "motivos": sorted(m.value for m in dominio.Motivo),
            "tablas": {t: [c[1] for c in db.execute(f'PRAGMA table_info("{t}")')] for t in tablas},
            "versiones": list(Ledger.VERSIONES)}


def exclusiva(checkout, desde, hasta):
    """Motivo por el que pasar de desde a hasta excluye a los ticks; None si puede convivir."""
    def git(*argv):
        return subprocess.run(["git", "-C", str(checkout), *argv], check=True, capture_output=True, text=True).stdout

    def resumen(commit):
        return git("ls-tree", commit, "--", RESUMEN)

    if git("rev-list", "-1", "%s..%s" % (hasta, desde)):
        return "no es un avance directo"
    if not resumen(hasta) or resumen(desde) != resumen(hasta):
        return "cambia el formato guardado"
    for commit in git("rev-list", "--first-parent", "%s..%s" % (desde, hasta), "--", *MOTOR).split():
        if not git("diff", "--diff-filter=A", "--name-only", commit + "^1", commit, "--", DECLARACIONES):
            return "%s no declara que convive" % commit[:12]
    return None


if __name__ == "__main__":
    # Reescribe el resumen: python3 -I fleet/tren/compatibilidad.py
    import os
    import tempfile
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    with tempfile.TemporaryDirectory() as estado:
        os.environ["XDG_STATE_HOME"] = estado
        from ledger import Ledger
        ledger = Ledger()
        try:
            texto = json.dumps(formato_guardado(ledger.db), indent=1, ensure_ascii=False) + "\n"
        finally:
            ledger.close()
    Path(__file__).with_name("formato_guardado.json").write_text(texto)
