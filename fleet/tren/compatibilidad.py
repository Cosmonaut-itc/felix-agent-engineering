"""¿Puede una versión del motor convivir con ticks de la anterior? Sin declararlo, no."""
import ast
from contextlib import closing
from dataclasses import fields
import json
from pathlib import Path
import re
import subprocess
import sys
import tempfile

RESUMEN = "fleet/tren/formato_guardado.json"
DECLARACIONES = "fleet/tren/convive/"
# Lo que un tick puede cargar.
MOTOR = ("fleet/tren/pao-tren", ":(glob)fleet/tren/**/*.py", ":(exclude,glob)fleet/tren/tests/**")
# Su instalador sustituye el paquete activo, y las reservas de un tick vivo dependen de él.
POOL = ("fleet/boat-pool", ":(exclude,glob)fleet/boat-pool/tests/**", ":(exclude,glob)fleet/boat-pool/*.md")
TABLA = re.compile(r"CREATE (TABLE|VIEW)|ALTER TABLE")


def tablas():
    """Las sentencias del código, porque algunas tablas sólo se crean cuando un tick las necesita."""
    raiz = Path(__file__).resolve().parent
    textos = (n.value for ruta in raiz.rglob("*.py") if "tests" not in ruta.relative_to(raiz).parts
              for n in ast.walk(ast.parse(ruta.read_text())) if isinstance(n, ast.Constant) and isinstance(n.value, str))
    return sorted({" ".join(t.split()) for t in textos if TABLA.match(t.lstrip())})


def disparadores():
    """Las reglas de escritura que un tick deja en el ledger, con todas las capacidades encendidas."""
    from ledger import CONTINUACIONES, RECUPERACION, Ledger, actualizar_escritor
    with tempfile.TemporaryDirectory() as directorio:
        with closing(Ledger(directorio)) as ledger:
            version = ledger.db.execute("PRAGMA user_version").fetchone()[0]
            actualizar_escritor(ledger.db, version, CONTINUACIONES | RECUPERACION)
            return {n: sql for n, sql in ledger.db.execute(
                "SELECT name, sql FROM sqlite_master WHERE type='trigger' ORDER BY name")}


def formato_guardado():
    """Tipos, campos, motivos, tablas, disparadores y versiones que un tick escribe y otro lee."""
    import dominio
    from ledger import Ledger
    return {"tipos": {n: [f.name for f in fields(t)] for n, t in sorted(dominio._TIPOS.items())},
            "motivos": sorted(m.value for m in dominio.Motivo),
            "tablas": tablas(),
            "disparadores": disparadores(),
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
    if git("diff", "--name-only", desde, hasta, "--", *POOL):
        return "cambia el pool de Boat"
    for commit in git("rev-list", "--first-parent", "%s..%s" % (desde, hasta), "--", *MOTOR).split():
        if not git("diff", "--diff-filter=A", "--name-only", commit + "^1", commit, "--", DECLARACIONES):
            return "%s no declara que convive" % commit[:12]
    return None


if __name__ == "__main__":
    # Reescribe el resumen: python3 -I fleet/tren/compatibilidad.py
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    texto = json.dumps(formato_guardado(), indent=1, ensure_ascii=False) + "\n"
    Path(__file__).with_name("formato_guardado.json").write_text(texto)
