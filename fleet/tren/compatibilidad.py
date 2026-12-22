"""¿Puede una versión del motor convivir con ticks de la anterior? Sin declararlo, no."""
import ast
from dataclasses import fields
import json
from pathlib import Path
import re
import subprocess
import sys

RESUMEN = "fleet/tren/formato_guardado.json"
DECLARACIONES = "fleet/tren/convive/"
# Lo que un tick puede cargar y el pool de Boat, que se instala con él y al que le pide reservas.
MOTOR = ("fleet/tren/pao-tren", ":(glob)fleet/tren/**/*.py", ":(exclude,glob)fleet/tren/tests/**",
         "fleet/boat-pool/boat-pool", ":(glob)fleet/boat-pool/*.py")
TABLA = re.compile(r"CREATE (TABLE|VIEW)|ALTER TABLE")


def tablas():
    """Las sentencias del código, porque algunas tablas sólo se crean cuando un tick las necesita."""
    raiz = Path(__file__).resolve().parent
    textos = (n.value for ruta in raiz.rglob("*.py") if "tests" not in ruta.relative_to(raiz).parts
              for n in ast.walk(ast.parse(ruta.read_text())) if isinstance(n, ast.Constant) and isinstance(n.value, str))
    return sorted({" ".join(t.split()) for t in textos if TABLA.match(t.lstrip())})


def formato_guardado():
    """Tipos, campos, motivos, tablas y versiones que un tick escribe y otro lee."""
    import dominio
    from ledger import Ledger
    return {"tipos": {n: [f.name for f in fields(t)] for n, t in sorted(dominio._TIPOS.items())},
            "motivos": sorted(m.value for m in dominio.Motivo),
            "tablas": tablas(),
            "versiones": list(Ledger.VERSIONES)}


def exclusiva(checkout, desde, hasta):
    """Motivo por el que pasar de desde a hasta excluye a los ticks; None si puede convivir."""
    def git(*argv):
        return subprocess.run(["git", "-C", str(checkout), *argv], check=True, capture_output=True, text=True).stdout

    def resumen(commit):
        return git("ls-tree", commit, "--", RESUMEN)

    # Desde el head de un PR, --first-parent se saltaría lo que ese PR cambió después.
    if git("rev-parse", desde).strip() not in git("rev-list", "--first-parent", hasta).split():
        return "no es un avance directo"
    if not resumen(hasta) or resumen(desde) != resumen(hasta):
        return "cambia el formato guardado"
    for commit in git("rev-list", "--first-parent", "%s..%s" % (desde, hasta), "--", *MOTOR).split():
        if not git("diff", "--diff-filter=A", "--name-only", commit + "^1", commit, "--", DECLARACIONES):
            return "%s no declara que convive" % commit[:12]
    return None


if __name__ == "__main__":
    # Reescribe el resumen: python3 -I fleet/tren/compatibilidad.py
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    texto = json.dumps(formato_guardado(), indent=1, ensure_ascii=False) + "\n"
    Path(__file__).with_name("formato_guardado.json").write_text(texto)
