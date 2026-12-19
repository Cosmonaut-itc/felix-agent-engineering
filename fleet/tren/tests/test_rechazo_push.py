"""Único lector del rechazo de push: sólo la fila porcelain de la ref exacta cuenta."""
from subprocess import CompletedProcess
import unittest

import test_tren  # noqa: F401 (pone la raíz del tren en sys.path)
from git_ops import rechazo_push

C = "c" * 40


def salida(rc, stdout):
    return CompletedProcess(["git", "push"], rc, stdout, "")


class RechazoPush(unittest.TestCase):
    def test_acepta_rechazo_local_y_remoto(self):
        for motivo in ("[rejected] (fetch first)", "[remote rejected] (pre-receive hook declined)",
                       "[rejected] (non-fast-forward)"):
            with self.subTest(motivo=motivo):
                texto = f"To file:///origen\n!\t{C}:refs/heads/main\t{motivo}\nDone\n"
                self.assertTrue(rechazo_push(salida(1, texto), C))

    def test_no_es_rechazo(self):
        otro = "d" * 40
        casos = {
            "sin-resultado": None,
            "exito": salida(0, f"!\t{C}:refs/heads/main\t[rejected]\n"),
            "transporte": salida(128, "fatal: unable to access\n"),
            "otra-ref": salida(1, f"!\t{C}:refs/heads/otra\t[rejected]\n"),
            "otro-candidato": salida(1, f"!\t{otro}:refs/heads/main\t[rejected]\n"),
            "dos-filas": salida(1, f"!\t{C}:refs/heads/main\t[rejected]\n"
                                   f"!\t{C}:refs/heads/main\t[remote rejected]\n"),
            "motivo-desconocido": salida(1, f"!\t{C}:refs/heads/main\t[remote failure]\n"),
            "sin-marca": salida(1, f" \t{C}:refs/heads/main\t[rejected]\n"),
            "stdout-vacio": salida(1, None),
        }
        for nombre, resultado in casos.items():
            with self.subTest(nombre):
                self.assertFalse(rechazo_push(resultado, C))


if __name__ == "__main__":
    unittest.main()
