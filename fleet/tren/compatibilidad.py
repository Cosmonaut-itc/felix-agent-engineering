"""¿Puede una versión del motor convivir con ticks de la anterior? Sin declararlo, no."""
import ast
import re
import subprocess

DECLARACIONES = "fleet/tren/convive/"
# Lo que un tick puede cargar. guardia-playbook.md también: lo lee el agente de la guardia.
MOTOR = ("fleet/tren", ":(exclude,glob)fleet/tren/tests/**", ":(exclude,glob)fleet/tren/convive/*.md",
         ":(exclude)fleet/tren/README.md")
# Definen los tipos guardados y eligen qué campos de un resultado quedan en el ledger.
FORMATO = ("fleet/tren/dominio.py", "fleet/tren/operativo.py")
# Su instalador sustituye el paquete activo, y las reservas de un tick vivo dependen de él.
POOL = ("fleet/boat-pool", ":(exclude,glob)fleet/boat-pool/tests/**", ":(exclude,glob)fleet/boat-pool/*.md")
EJECUTORES = {"execute", "executemany", "executescript"}
LECTURA = re.compile(r"\s*(SELECT|EXPLAIN)\b", re.I)
ESCRITURA = re.compile(r"\b(INSERT|REPLACE|UPDATE|DELETE|CREATE|ALTER|DROP)\b"
                       r"|(?i:\b(insert\s+(or|into)|replace\s+into"
                       r"|update\s+\S+\s+set|delete\s+from|(create|alter|drop)\s+(temp|table|view|index|unique|trigger|virtual))\b)")


def escribe(codigo):
    """Si un módulo puede escribir en el ledger o fijar su esquema. Ante la duda, sí."""
    try:
        nodos = list(ast.walk(ast.parse(codigo)))
    except (SyntaxError, ValueError):
        return True
    lecturas = {id(n.func) for n in nodos if isinstance(n, ast.Call) and n.args
                and isinstance(n.args[0], ast.Constant) and LECTURA.match(str(n.args[0].value))}
    return any(isinstance(n, ast.Attribute) and n.attr in EJECUTORES and id(n) not in lecturas
               or isinstance(n, ast.Constant) and isinstance(n.value, str)
               and (n.value in EJECUTORES or ESCRITURA.search(n.value)) for n in nodos)


def exclusiva(checkout, desde, hasta):
    """Motivo por el que pasar de desde a hasta excluye a los ticks; None si puede convivir."""
    def salida(*argv):
        return subprocess.run(["git", "-C", str(checkout), *argv], check=True, capture_output=True).stdout

    def git(*argv):
        return salida(*argv).decode()

    # Desde el head de un PR, --first-parent se saltaría lo que ese PR cambió después.
    if git("rev-parse", desde).strip() not in git("rev-list", "--first-parent", hasta).split():
        return "no es un avance directo"
    # Cada versión intermedia cuenta: lo que una cambia y otra deshace no se ve entre los extremos.
    for commit in git("rev-list", "--reverse", "--first-parent", "%s..%s" % (desde, hasta), "--", *MOTOR, *POOL).split():
        tramo = (commit + "^1", commit, "--")
        if git("diff", "--name-only", *tramo, *POOL):
            return "cambia el pool de Boat"
        cambios = git("diff", "--raw", "--no-abbrev", "--no-renames", "-z", *tramo, *MOTOR).split("\0")
        for cambio, ruta in zip(cambios[::2], cambios[1::2]):
            *modos, antes, despues, _ = cambio.lstrip(":").split()
            # Un enlace o un submódulo no dice aquí qué código carga.
            if (ruta in FORMATO or not {"000000", "100644", "100755"}.issuperset(modos)
                    or any(escribe(salida("cat-file", "blob", b)) for b in (antes, despues) if b.strip("0"))):
                return "%s puede cambiar lo guardado" % ruta
        if not git("diff", "--diff-filter=A", "--name-only", *tramo, DECLARACIONES):
            return "%s no declara que convive" % commit[:12]
    return None
