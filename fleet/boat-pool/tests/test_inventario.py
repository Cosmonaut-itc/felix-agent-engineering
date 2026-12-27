"""La puerta lee las máquinas sin `deletedCost`; con varias páginas vuelve a cotejarlo como los reportes."""
import unittest
from urllib.parse import parse_qs, urlsplit

import test_cobertura as base
import test_escenarios as esc
from authority import Denied

NOW, pool = base.NOW, base.pool


class Inventario(esc.Escenario):
    def setUp(self):
        super().setUp()
        self.reads, self.on_read = [], lambda query: None
        transport = self.h.api.transport

        def listing(method, path, headers, body, timeout):
            url = urlsplit(path)
            if url.path != '/sandboxes':
                return transport(method, path, headers, body, timeout)
            query = {key: value for key, (value,) in parse_qs(url.query).items()}
            self.reads.append((query['include'], query.get('cursor')))
            self.on_read(query)
            result = transport(method, path, headers, body, timeout)
            if 'deletedCost' not in query['include']:
                result.pop('deletedCost', None)
            return result
        self.h.api.transport = listing
        self.h.api.deleted = {'seconds': 0, 'dollars': 0}
        self.inaugurate()
        self.at(180)

    def sample(self):
        self.reads.clear()
        return self.authority_pool()[0].authority.sample()

    def slow_deleted(self):
        def fail(query):
            if 'deletedCost' in query['include']:
                raise TimeoutError
        self.on_read = fail

    def test_una_pagina_no_pide_deleted_cost(self):
        self.slow_deleted()
        _, _, observed = self.sample()
        self.assertEqual({vm['id'] for vm in observed}, {base.VM, esc.DOS})
        self.assertEqual(self.reads, [('cost', None)])
        for args in (('--seco',), ()):
            self.reads.clear()
            code, _, errors = self.inside('cobertura', *args)
            self.assertEqual(code, 0, errors)
            self.assertEqual(set(self.reads), {('cost', None)})
        self.assertEqual(self.published()['corte'], NOW + 180)

    def test_los_reportes_lo_siguen_pidiendo_y_sin_el_no_dan_cero(self):
        self.slow_deleted()
        self.reads.clear()
        code, output, errors = self.h.run_cli('reporte', '--dia', '2026-11-23')
        self.assertEqual(code, 0, errors)
        self.assertEqual(self.reads, [('cost,deletedCost', None)])
        self.assertEqual(output.split()[7:], ['NA', 'NA'])

    def test_dos_paginas_estables_se_leen_con_deleted_cost(self):
        self.h.api.page_size = 1
        _, _, observed = self.sample()
        self.assertEqual({vm['id'] for vm in observed}, {base.VM, esc.DOS})
        self.assertEqual(self.reads, [('cost', None)] + [('cost,deletedCost', None), ('cost,deletedCost', '1')] * 2)
        self.passed()

    def test_un_cambio_entre_paginas_niega(self):
        self.h.api.page_size = 1

        def deleted_changes(query):
            if query.get('cursor'):
                self.h.api.deleted = {'seconds': len(self.reads), 'dollars': 0}

        def cost_changes(query):
            self.h.api.sandbox(base.VM, cost={'seconds': len(self.reads), 'dollars': 0})

        def fits_in_one_page(query):
            self.h.api.page_size = 2 if 'deletedCost' in query['include'] else 1

        before = self.proof.read_bytes(), self.book()
        for change in (deleted_changes, cost_changes, fits_in_one_page):
            with self.subTest(change=change.__name__):
                self.on_read = change
                with self.assertRaisesRegex(Denied, 'faltan límites o comprobante'):
                    self.sample()
                self.assertEqual(self.reads[0], ('cost', None))
                self.assertEqual({include for include, _ in self.reads[1:]}, {'cost,deletedCost'})
                code, _, _ = self.inside('cobertura')
                self.assertEqual(code, 75)
                self.assertEqual((self.proof.read_bytes(), self.book()), before)


def load_tests(loader, tests, pattern):
    """Sólo las pruebas propias: las del generador ya corren en test_cobertura."""
    return unittest.TestSuite(Inventario(name) for name in loader.getTestCaseNames(Inventario) if name in vars(Inventario))


if __name__ == '__main__':
    unittest.main()
