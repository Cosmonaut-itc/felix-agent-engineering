"""R1 U16: solicitud vigente y preparación de runner; sólo host remoto."""
from dataclasses import replace
from datetime import datetime, timezone
import json
import subprocess
import unittest
from unittest.mock import patch

import test_activo as activo
from test_u16 import ContextoCI, REPO
from adaptadores.hasito import ResultadoInvalido
from dominio import (
    PLAZO_CI, Admitido, Armado, Candidato, Certificado, Corriendo, Entrada, Entrega,
    EsperandoCI, Estado, Observacion, Pausa, Terminal, Tren, VistaPR, paso, rama_ci, recibo_ci,
)
from git_ops import ErrorGit
from observador import GitHubGit


def check(conclusion, suite=1, identidad=90, actions=False):
    valor = {'id': identidad, 'name': 'gate de integración', 'head_sha': 'a' * 40,
             'status': 'completed', 'conclusion': conclusion, 'check_suite': {'id': suite}}
    if actions:
        valor.update(app={'slug': 'github-actions'}, details_url=
            'https://github.com/' + REPO + '/actions/runs/10/job/20')
    return valor


def status(estado, instante):
    return {'context': 'Vercel', 'state': estado,
            'created_at': datetime.fromtimestamp(instante, timezone.utc).isoformat()}


def job(head='a' * 40):
    # Forma observada de un runner que falla y fabrica fallos posteriores.
    pasos = [('Set up job', 'success'), ('Set up runner', 'failure'),
             ('Checkout', 'skipped'), ('Instalar dependencias', 'skipped'),
             ('Lint', 'failure'), ('Tipos', 'failure'), ('Complete job', 'success')]
    return {'head_sha': head, 'check_run_url':
            'https://api.github.com/repos/{}/check-runs/90'.format(REPO),
            'steps': [dict(number=n, name=nombre, status='completed', conclusion=conclusion)
                      for n, (nombre, conclusion) in enumerate(pasos, 1)]}


class ContextoR1(activo.Contexto):
    """Fixture durable: un proceso nuevo observa la misma respuesta de GitHub."""
    def __init__(self, ruta):
        super().__init__(ruta)
        original = self.observador.ejecutar
        def transporte(argv, **kwargs):
            evidencia = self.raiz / 'ci-r1.json'
            if argv[0] == 'gh' and evidencia.exists():
                datos = json.loads(evidencia.read_text())
                endpoint = argv[4]
                candidato = '/commits/' + datos['head'] + '/'
                respuesta = None
                if candidato in endpoint:
                    if '/check-runs?' in endpoint:
                        respuesta = [{'check_runs': datos['checks']}]
                    elif '/check-suites?' in endpoint:
                        respuesta = [{'check_suites': datos.get('suites', [])}]
                    elif '/statuses?' in endpoint:
                        respuesta = [datos.get('statuses', [])]
                elif '/actions/jobs/' in endpoint:
                    if datos.get('job_error'):
                        raise subprocess.CalledProcessError(1, argv)
                    respuesta = datos['job']
                if respuesta is not None:
                    self.log('ci-r1-lecturas.log', endpoint)
                    return subprocess.CompletedProcess(argv, 0, json.dumps(respuesta), '')
            return original(argv, **kwargs)
        self.observador.ejecutar = transporte


class CasosCI(ContextoCI):
    def guardar_ci(self, datos):
        (self.raiz / 'ci-r1.json').write_text(json.dumps(datos))

    def guardar_pausa_historica(self, estado, ahora):
        with self.ledger() as ledger:
            ledger.guardar_paso(replace(estado, pausa=Pausa(
                'infraestructura', detalle='ci-sin-resultado')), (), ahora)

    def anterior(self, conclusion, individual=True):
        antes = self.individual() if individual else self.hasta_fase(EsperandoCI)
        fase, tren = antes.trenes[0].fase, antes.trenes[0]
        self.guardar_pausa_historica(antes, fase.desde + 3600)
        self.contexto = ContextoR1(self.ruta_contexto)
        viejo = check(conclusion)
        viejo['head_sha'] = fase.candidato.C
        datos = {'head': fase.candidato.C, 'checks': [viejo], 'suites': [
            {'id': 1, 'head_sha': fase.candidato.C, 'head_branch': 'tren/' + tren.id}],
            'statuses': [{'context': 'legacy', 'state': 'success'}]}
        self.guardar_ci(datos)
        self.juicio('reanudar')
        return antes, datos, fase.desde + 4000

    def sin_feedback(self):
        self.assertIsInstance(self.estado().trenes[0].fase, EsperandoCI)
        self.assertEqual(self.posts('/comments'), [])
        self.assertFalse(any(p['payload']['state'] == 'failure' for p in self.posts('/statuses/')))
        self.assertEqual(self.lineas('trabajos.log'), [])
        self.assertEqual(self.remoto(), self.B)

    def relegado_sin_feedback_rojo(self):
        self.assertIsNone(self.estado().pausa)
        self.assertEqual(self.estado().trenes[-1].fase, Terminal('RELEGADO'))
        self.assertFalse(any(p['payload']['state'] == 'failure' for p in self.posts('/statuses/')))
        self.assertEqual(self.remoto(), self.B)

    def nueva(self, datos, tren, conclusion):
        # El check viejo tiene mayor id: filtrar la solicitud ANTES de agrupar.
        nuevo = check(conclusion, suite=2, identidad=2)
        nuevo['head_sha'] = datos['head']
        datos['checks'].append(nuevo)
        datos['suites'].append({'id': 2, 'head_sha': datos['head'],
                               'head_branch': 'tren/' + tren.id + '-ci-1'})
        self.guardar_ci(datos)


class RearmeCIRefTests(CasosCI):
    def test_dos_runners_sin_ejecutar_workflow(self):
        self.contexto = ContextoR1(self.ruta_contexto)
        aptos = {pr: self.raiz / f"apto-{pr}.json" for pr, _ in self.miembros}
        originales = {pr: ruta.read_text() for pr, ruta in aptos.items()}

        def habilitar(elegido):
            for pr, ruta in aptos.items():
                ruta.write_text(originales[pr] if pr == elegido else "{}")

        def avanzar(instante, coincide):
            for _ in range(20):
                self.contexto.tick(instante)
                estado = self.estado()
                if coincide(estado.trenes[-1].fase):
                    return instante, estado
                instante += 120
            self.fail(f"no converge: {estado.trenes[-1].fase!r}")

        ahora = 100
        for intento in (1, 2):
            habilitar(1)
            ahora, estado = avanzar(ahora, lambda fase: isinstance(fase, EsperandoCI))
            tren = estado.trenes[-1]
            C = tren.fase.candidato.C
            self.guardar_ci({"head": C, "checks": [dict(check("failure", actions=True), head_sha=C)],
                             "suites": [{"id": 1, "head_sha": C, "head_branch": "tren/" + rama_ci(tren)}], "job": job(C)})
            _, ci = self.contexto.observador.ci_candidato(estado)
            self.assertEqual(ci.estado, "infraestructura")
            ahora = tren.fase.desde + PLAZO_CI
            self.contexto.tick(ahora)
            estado = self.estado()
            entrada = next(e for e in estado.entradas if e.entrega.pr == 1)
            fallos = [p for p in self.posts("/statuses/") if p["payload"]["state"] == "failure"]

            self.assertEqual(estado.trenes[-1].fase, Terminal("RELEGADO"))
            self.assertEqual((entrada.relegaciones, entrada.ultimo_atasco, fallos), (0, None, []))
            self.assertEqual(sum("El tren relegó" in p["payload"]["body"] for p in self.posts("/comments")), intento)
            if intento == 1:
                habilitar(2)
                ahora, otro = avanzar(ahora + 120, lambda fase: fase == Terminal("ATERRIZADO"))
                self.assertEqual(tuple(e.entrega.pr for e in otro.entradas
                                       if e.entrega.recibo in otro.trenes[-1].recibos), (2,))

                ahora += 120

    def rearmar_con_rojo(self):
        estado = self.hasta_fase(EsperandoCI)
        anterior = estado.trenes[0]
        c = anterior.fase.candidato.C
        viejo = dict(check('failure'), head_sha=c)
        datos = {'head': c, 'checks': [viejo], 'suites': [
            {'id': 1, 'head_sha': c, 'head_branch': 'tren/' + anterior.id}]}
        self.guardar_ci(datos)
        self.contexto = ContextoR1(self.ruta_contexto)
        self.contexto.tick(1000)
        self.assertEqual(self.estado().trenes[0].fase, Terminal('REARMAR'))
        estado = self.siguiente_hasta(lambda e: isinstance(e.trenes[-1].fase, EsperandoCI), 1001)
        return anterior, estado.trenes[-1], datos

    def test_rearmado_filtra_rojo_anterior_aunque_c_sea_el_mismo(self):
        anterior, nuevo, datos = self.rearmar_con_rojo()
        c = datos['head']
        self.assertNotEqual(nuevo.id, anterior.id)
        self.assertEqual(nuevo.fase.candidato.C, c)
        self.assertEqual(nuevo.fase.solicitud, 1)
        self.assertEqual(self.remoto('refs/heads/tren/' + nuevo.id + '-ci-1'), c)
        self.contexto.tick(1020)
        self.assertEqual(self.estado().trenes[-1], nuevo)
        self.assertEqual(self.lineas('trabajos.log'), [])

        self.nueva(datos, nuevo, 'success')
        certificado = self.siguiente_hasta(lambda e: isinstance(e.trenes[-1].fase, Certificado), 1021)
        self.assertTrue(all(e.rearme_ci == anterior.id for e in certificado.entradas))
        self.assertEqual(certificado.trenes[-1].fase.ci, 'github:' + c + ':tren/' + nuevo.id + '-ci-1')
        aterrizado = self.siguiente_hasta(lambda e: e.trenes[-1].fase == Terminal('ATERRIZADO'), 1030)
        self.assertTrue(all(e.rearme_ci is None for e in aterrizado.entradas))
        self.assertEqual(len(self.lineas('trabajos.log')), 1)

    def test_status_no_verde_bloquea_el_lanzamiento_sin_partir(self):
        _, nuevo, datos = self.rearmar_con_rojo()
        datos['statuses'] = [status('pending', 1019)]
        self.nueva(datos, nuevo, 'success')
        self.contexto.tick(1020)
        self.assertEqual(self.estado().trenes[-1], nuevo)
        self.assertEqual(self.lineas('trabajos.log'), [])
        datos['statuses'].insert(0, status('failure', 1021))
        self.guardar_ci(datos)
        self.contexto.tick(1021)
        self.assertEqual(self.estado().trenes[-1].fase, nuevo.fase)
        self.assertEqual(self.remoto(), self.B)

    def test_suite_terminada_espera_verde_fresco_y_check_rojo_parte(self):
        _, nuevo, datos = self.rearmar_con_rojo()
        self.nueva(datos, nuevo, 'success')
        self.contexto.tick(1020)
        self.assertEqual(len(self.lineas('trabajos.log')), 1)
        esperando = replace(nuevo, fase=replace(nuevo.fase, suite_solicitada=True), fase_desde=1020)
        datos['statuses'] = [status('pending', 1021)]
        self.guardar_ci(datos)
        self.contexto.tick(1021)
        self.assertEqual(self.estado().trenes[-1], esperando)
        datos['statuses'].insert(0, status('failure', 1022))
        self.guardar_ci(datos)
        self.contexto.tick(1022)
        self.assertEqual(self.estado().trenes[-1], esperando)
        datos['checks'][1]['conclusion'] = 'failure'
        self.guardar_ci(datos)
        self.contexto.tick(1023)
        self.assertEqual(self.estado().trenes[-1].fase, Terminal('PARTIDO'))
        self.assertEqual(self.remoto(), self.B)

    def test_suite_terminada_con_status_bloqueante_vence_el_plazo_de_ci(self):
        _, nuevo, datos = self.rearmar_con_rojo()
        self.nueva(datos, nuevo, 'success')
        self.contexto.tick(1020)
        self.assertEqual(len(self.lineas('trabajos.log')), 1)
        datos['statuses'] = [status('failure', 1021)]
        self.guardar_ci(datos)
        vence = nuevo.fase.desde + 3600
        self.contexto.tick(vence - 1)
        self.assertIsNone(self.estado().pausa)
        self.contexto.tick(vence)
        self.relegado_sin_feedback_rojo()
        self.assertEqual(self.remoto(), self.B)

    def perder_ack_suite(self):
        class Corte(Exception):
            pass

        def cortar(nombre, efecto):
            if nombre == 'efecto-ejecutado' and efecto.tipo == 'iniciar-suite':
                raise Corte

        _, nuevo, datos = self.rearmar_con_rojo()
        self.nueva(datos, nuevo, 'success')
        with self.assertRaises(Corte):
            self.contexto.tick(1020, cortar)
        self.assertEqual(len(self.lineas('trabajos.log')), 1)
        datos['checks'][1].update(status='in_progress', conclusion=None)
        self.guardar_ci(datos)
        return nuevo, datos, nuevo.fase.desde + 3600

    def test_fallo_transitorio_al_leer_recibo_se_recupera_sin_juicio(self):
        _, datos, vencimiento = self.perder_ack_suite()
        with patch.object(self.contexto.hasito, 'suite',
                          side_effect=ResultadoInvalido('resultado-ilegible')):
            self.contexto.tick(vencimiento)
        self.assertIsNone(self.estado().pausa)
        datos['checks'][1].update(status='completed', conclusion='success')
        self.guardar_ci(datos)
        self.contexto.tick(vencimiento + 120)
        self.assertIsInstance(self.estado().trenes[-1].fase, Certificado)
        self.assertIsNone(self.estado().pausa)
        self.assertEqual(len(self.lineas('trabajos.log')), 1)

    def test_suite_recuperada_de_la_solicitud_uno_no_tapa_el_rojo_de_la_dos(self):
        nuevo, datos, vencimiento = self.perder_ack_suite()
        with patch.object(self.contexto.hasito, 'suite',
                          side_effect=ResultadoInvalido('resultado-ilegible')):
            self.contexto.tick(vencimiento - 1)
        self.guardar_pausa_historica(self.estado(), vencimiento)
        self.juicio('reanudar')
        self.contexto.tick(vencimiento + 1)
        self.assertEqual(self.estado().trenes[-1].fase.solicitud, 2)
        c = datos['head']
        datos['checks'].append(dict(check('failure', suite=3, identidad=3), head_sha=c))
        datos['suites'].append({'id': 3, 'head_sha': c, 'head_branch': 'tren/' + nuevo.id + '-ci-2'})
        self.guardar_ci(datos)
        self.assertEqual(self.contexto.observador.ci_candidato(self.estado())[1].estado, 'rojo')
        self.contexto.tick(vencimiento + 2)
        self.assertEqual(self.estado().trenes[-1].fase, Terminal('PARTIDO'))
        self.assertEqual(self.remoto(), self.B)


class RegresionesTests(CasosCI):
    def test_rojo_anterior_no_devuelve_y_rojo_vigente_si(self):
        antes, datos, ahora = self.anterior('failure')
        self.contexto.tick(ahora)
        self.contexto.tick(ahora + 1)
        self.contexto.tick(ahora + 59 * 60)
        self.sin_feedback()
        self.assertIsNone(self.estado().pausa)
        self.assertEqual(self.estado().trenes[0].fase.desde, ahora)
        self.nueva(datos, antes.trenes[0], 'failure')
        self.contexto.tick(ahora + 3599)
        # SEN-8296: el primer rojo vigente rearma al individual sin feedback rojo.
        self.assertEqual(self.estado().trenes[0].fase, Terminal('REARMAR'))
        self.assertEqual(self.posts('/comments'), [])
        nuevo = self.siguiente_hasta(lambda e: isinstance(e.trenes[-1].fase, EsperandoCI),
                                     ahora + 3600).trenes[-1]
        self.assertEqual(nuevo.fase.solicitud, 1)
        c = datos['head']
        datos['checks'].append(dict(check('failure', suite=3, identidad=3), head_sha=c))
        datos['suites'].append({'id': 3, 'head_sha': c, 'head_branch': 'tren/' + nuevo.id + '-ci-1'})
        self.guardar_ci(datos)
        self.contexto.tick(ahora + 3700)
        self.verificar_devolucion(antes.trenes[0].fase.candidato)

    def test_verde_anterior_no_lanza_suite_y_verde_vigente_si(self):
        antes, datos, ahora = self.anterior('success', individual=False)
        self.contexto.tick(ahora)
        self.contexto.tick(ahora + 1)
        self.sin_feedback()
        self.nueva(datos, antes.trenes[0], 'success')
        self.contexto.tick(ahora + 2)
        self.assertEqual(len(self.lineas('trabajos.log')), 1)
        self.contexto.tick(ahora + 3)
        self.assertIsInstance(self.estado().trenes[0].fase, Certificado)
        self.assertIn(':tren/' + antes.trenes[0].id + '-ci-1', self.estado().trenes[0].fase.ci)

    def test_muerte_tras_publicar_conserva_solicitud_y_plazo(self):
        antes, datos, ahora = self.anterior('failure')
        codigo = '''
from test_u16_r1 import ContextoR1
import os
def frontera(nombre, efecto):
    if nombre == 'efecto-ejecutado' and efecto.tipo == 'solicitar-ci':
        os._exit(77)
ContextoR1(sys.argv[3]).tick(int(sys.argv[4]), frontera)
'''
        hijo = self.hijo(codigo, str(ahora))
        salida, error = hijo.communicate(timeout=60)
        self.assertEqual(hijo.returncode, 77, salida + error)
        self.assertEqual(self.remoto('refs/heads/tren/' + antes.trenes[0].id + '-ci-1'), datos['head'])
        self.contexto = ContextoR1(self.ruta_contexto)
        self.contexto.tick(ahora + 1)
        self.contexto.tick(ahora + 3599)
        self.sin_feedback()
        self.assertEqual(self.estado().trenes[0].fase.solicitud, 1)
        self.assertEqual(self.estado().trenes[0].fase.desde, ahora)
        self.contexto.tick(ahora + 3600)
        self.relegado_sin_feedback_rojo()
        self.assertEqual(self.lineas('trabajos.log'), [])

    def test_fallo_runner_espera_sin_devolver_ni_partir(self):
        antes = self.hasta_fase(EsperandoCI)
        fase = antes.trenes[0].fase
        self.contexto = ContextoR1(self.ruta_contexto)
        rojo = check('failure', actions=True)
        rojo['head_sha'] = fase.candidato.C
        self.guardar_ci({'head': fase.candidato.C, 'checks': [rojo], 'job': job(fase.candidato.C)})
        self.contexto.tick(fase.desde + 1)
        self.sin_feedback()
        self.contexto.tick(fase.desde + 3600)
        self.relegado_sin_feedback_rojo()
        self.assertEqual(self.lineas('trabajos.log'), [])
        self.assertEqual(len(self.estado().trenes), 1)
        self.assertEqual(len([p for p in self.lineas('ci-r1-lecturas.log') if '/actions/jobs/' in p]), 2)


class ContratoTests(CasosCI):
    def test_status_anterior_a_la_solicitud_espera_hasta_que_el_contexto_publica_verde(self):
        anterior, datos, ahora = self.anterior('success')
        datos['statuses'] = [status('failure', ahora - 1)]
        self.guardar_ci(datos)
        self.contexto.tick(ahora)
        self.nueva(datos, anterior.trenes[0], 'success')
        self.contexto.tick(ahora + 1)
        self.contexto.tick(ahora + 2)
        self.assertIsInstance(self.estado().trenes[-1].fase, EsperandoCI)
        self.assertEqual(self.lineas('trabajos.log'), [])
        self.assertEqual(self.posts('/comments'), [])
        datos['statuses'].insert(0, status('success', ahora + 3))
        self.guardar_ci(datos)
        self.contexto.tick(ahora + 3)
        self.contexto.tick(ahora + 4)
        self.assertIsInstance(self.estado().trenes[-1].fase, Certificado)

    def test_status_tardio_con_ref_aun_sin_publicar_no_devuelve_el_individual(self):
        anterior, datos, ahora = self.anterior('success')
        ref = 'refs/heads/tren/' + anterior.trenes[0].id + '-ci-1'
        with patch.object(self.contexto.git, 'publicar',
                          return_value=ErrorGit('publicacion-rechazada')) as publicar:
            self.contexto.tick(ahora)
            publicar.assert_called_once()
        self.assertFalse(self.contexto.git.leer_ref(ref))
        datos['statuses'] = [status('failure', ahora + 1)]
        self.guardar_ci(datos)
        self.contexto.tick(ahora + 2)
        self.assertIsInstance(self.estado().trenes[-1].fase, EsperandoCI)
        self.assertEqual(self.posts('/comments'), [])
        self.assertEqual(self.remoto(), self.B)

    def test_recibo_antiguo_no_autoriza_verde_en_reductor_ni_ejecutor(self):
        from efectos import ejecutar
        from dominio import Efecto, clave
        antes, datos, ahora = self.anterior('success')
        self.contexto.tick(ahora)
        self.nueva(datos, antes.trenes[0], 'success')
        estado = self.estado()
        tren = estado.trenes[0]
        obs = self.contexto.observador.observar(estado, ahora + 1)
        self.assertEqual(obs.ci_candidato, 'verde')
        self.assertEqual(obs.ci_recibo, 'github:' + datos['head'] + ':tren/' + tren.id + '-ci-1')
        vieja = replace(obs, ci_recibo='github:' + datos['head'])
        _, efectos = paso(estado, vieja)
        self.assertFalse(any(e.tipo == 'iniciar-suite' for e in efectos))
        efecto = Efecto(clave('suite', tren.id), 'iniciar-suite', (tren.id,))
        llegada = ejecutar(efecto, estado, vieja, self.contexto.git, self.contexto.hasito)
        self.assertFalse(llegada.completo)
        self.assertEqual(self.lineas('trabajos.log'), [])

    def test_error_api_jobs_no_se_convierte_en_rojo(self):
        antes = self.individual()
        fase = antes.trenes[0].fase
        self.contexto = ContextoR1(self.ruta_contexto)
        rojo = check('failure', actions=True)
        rojo['head_sha'] = fase.candidato.C
        self.guardar_ci({'head': fase.candidato.C, 'checks': [rojo], 'job_error': True})
        self.contexto.tick(fase.desde + 1)
        self.sin_feedback()
        self.contexto.tick(fase.desde + 3600)
        self.sin_feedback()
        self.contexto.tick(fase.desde + 7201)
        self.relegado_sin_feedback_rojo()
        entrada = self.estado().entradas[0]
        self.assertEqual((entrada.relegaciones, entrada.ultimo_atasco), (0, None))
        self.assertEqual(self.lineas('trabajos.log'), [])


class LecturaActionsTests(unittest.TestCase):
    def test_solicitud_filtra_ref_y_c_antes_de_agrupar_en_todas_las_paginas(self):
        lector = GitHubGit({'checks_esperados': ['gate de integración']}, activo=True)
        viejo, nuevo = check('failure'), check('success', suite=2, identidad=2)
        ajeno = check('failure', suite=2, identidad=100)
        ajeno['head_sha'] = 'b' * 40
        def api(endpoint, paginado=False):
            self.assertTrue(paginado)
            if '/check-runs?' in endpoint:
                self.assertIn('&filter=all', endpoint)
                return [{'check_runs': [viejo, ajeno]}, {'check_runs': [nuevo]}]
            if '/check-suites?' in endpoint:
                return [{'check_suites': [{'id': 1, 'head_sha': 'a' * 40,
                                          'head_branch': 'tren/otra'}]},
                        {'check_suites': [{'id': 2, 'head_sha': 'a' * 40,
                                          'head_branch': 'tren/actual-ci-1'}]}]
            return [[{'context': 'legacy', 'state': 'success'}]]
        lector.api = api
        self.assertEqual(lector.ci(REPO, 'a' * 40, 'tren/actual-ci-1').estado, 'verde')

    def test_status_solo_no_autoriza_solicitud_salvo_con_ci_configurado_vacio(self):
        for esperados, estado, lectura in (
                (None, 'success', 'pendiente'), (['gate'], 'success', 'pendiente'),
                ([], 'success', 'verde'), ([], 'pending', 'pendiente'), ([], None, 'verde')):
            with self.subTest(esperados=esperados, estado=estado):
                lector = GitHubGit({'checks_esperados': esperados} if esperados is not None else {},
                                   activo=True)
                lector.api = lambda endpoint, paginado=False: (
                    [{'check_runs': []}] if '/check-runs?' in endpoint else
                    [{'check_suites': []}] if '/check-suites?' in endpoint else
                    [[status(estado, 101)] if estado else []])
                self.assertEqual(lector.ci(REPO, 'a' * 40, 'tren/actual-ci-1').estado, lectura)

    def test_ci_vacio_rearmado_tras_el_plazo_de_suite_vuelve_a_la_suite(self):
        # mitote no tiene workflows: la ref numerada del rearme nunca trae checks.
        b, c = 'a' * 40, 'b' * 40
        candidato = Candidato(b, ((5, c, c),), c, 'd' * 40)
        entrega = Entrega(REPO, 5, c, 'apto', 'dirigida')
        fase = Corriendo(candidato, 'recibo')
        estado = Estado(REPO, (Entrada(entrega, 0, Admitido(), 0, tren='precedente'),),
                        (Tren('precedente', (entrega.recibo,), fase, fase_desde=1,
                              infraestructura_en_fase=True),))
        obs = Observacion(5000, b, (VistaPR(5, c, apto=True, hallazgos=0, dirigida=True,
                                            ci='verde', conflicto=False),))
        relegado, _ = paso(estado, obs)
        self.assertTrue(relegado.entradas[0].ci_ref_nueva)
        rearme, _ = paso(relegado, replace(obs, ahora=5001))
        nuevo = rearme.trenes[-1]
        armado = replace(rearme, trenes=(*rearme.trenes[:-1], replace(nuevo, fase=Armado(candidato))))
        en_ci, efectos = paso(armado, replace(obs, ahora=5002))
        nuevo = en_ci.trenes[-1]
        self.assertEqual((nuevo.fase.solicitud, [e.tipo for e in efectos]), (1, ['solicitar-ci']))
        lector = GitHubGit({'checks_esperados': []}, activo=True)
        lector.api = lambda endpoint, paginado=False: (
            [{'check_runs': []}] if '/check-runs' in endpoint else
            [{'check_suites': []}] if '/check-suites' in endpoint else
            [[{'context': 'Vercel – mitote-diseno', 'state': 'success'}]])
        ident, ci = lector.ci_candidato(en_ci)
        self.assertEqual((ident, ci.estado), (nuevo, 'verde'))
        _, efectos = paso(en_ci, replace(obs, ahora=5003, tren_id=nuevo.id,
                                         ci_recibo=recibo_ci(nuevo), ci_candidato=ci.estado))
        self.assertIn('iniciar-suite', [e.tipo for e in efectos])
        self.assertNotIn('lote-relegado', [e.tipo for e in efectos])

    def test_ultimo_status_de_cada_contexto_puede_bloquear_la_ref_sin_dar_rojo(self):
        rama = 'tren/actual-ci-1'
        head = 'a' * 40
        lector = GitHubGit({}, activo=True)
        for estado, por_sha, por_ref in (
                ('failure', 'rojo', 'pendiente'), ('error', 'pendiente', 'pendiente'),
                ('success', 'verde', 'verde'), ('pending', 'pendiente', 'pendiente'),
                ('desconocido', 'pendiente', 'pendiente')):
            with self.subTest(estado=estado):
                def api(endpoint, paginado=False):
                    if '/check-runs?' in endpoint:
                        return [{'check_runs': [check('success')]}]
                    if '/check-suites?' in endpoint:
                        return [{'check_suites': [{'id': 1, 'head_sha': head, 'head_branch': rama}]}]
                    return [[status(estado, 102), status('failure', 101)]]
                lector.api = api
                resultado = lector.ci(REPO, head, rama)
                self.assertEqual(resultado.estado, por_ref)
                self.assertEqual(resultado.rojos, ())
                self.assertEqual(lector.ci(REPO, head).estado, por_sha)

    def test_status_negativo_sin_fecha_bloquea_checks_verdes_de_la_ref(self):
        rama = 'tren/actual-ci-1'
        head = 'a' * 40
        lector = GitHubGit({}, activo=True)
        lector.api = lambda endpoint, paginado=False: (
            [{'check_runs': [check('success')]}] if '/check-runs?' in endpoint else
            [{'check_suites': [{'id': 1, 'head_sha': head, 'head_branch': rama}]}]
            if '/check-suites?' in endpoint else [[{'context': 'Vercel', 'state': 'failure'}]])
        resultado = lector.ci(REPO, head, rama)
        self.assertEqual((resultado.estado, resultado.rojos), ('pendiente', ()))

    def leer(self, checks, datos=None, error=None):
        llamadas = []
        lector = GitHubGit({}, activo=True)
        def api(endpoint, paginado=False):
            llamadas.append(endpoint)
            if '/check-runs?' in endpoint:
                return [{'check_runs': checks}]
            if '/statuses?' in endpoint:
                return [[]]
            self.assertIn('/actions/jobs/20', endpoint)
            if error:
                raise error
            return datos
        lector.api = api
        resultado = lector.ci(REPO, 'a' * 40)
        return resultado, [e for e in llamadas if '/actions/jobs/' in e]

    def test_workflow_fallido_sigue_rojo_con_una_consulta(self):
        datos = job()
        datos['steps'][1]['conclusion'] = 'success'
        datos['steps'][2]['conclusion'] = 'success'
        resultado, llamadas = self.leer([check('failure', actions=True)], datos)
        self.assertEqual(resultado.estado, 'rojo')
        self.assertEqual(resultado.rojos, ('gate de integración',))
        self.assertEqual(len(llamadas), 1)

    def test_fallo_preparacion_y_evidencia_incierta_son_pendientes(self):
        variantes = [job(), {'head_sha': 'a' * 40}, job('b' * 40)]
        sin_pasos = job()
        sin_pasos['steps'] = []
        variantes.append(sin_pasos)
        setup_job = job()
        setup_job['steps'][0]['conclusion'] = 'failure'
        variantes.append(setup_job)
        for datos in variantes:
            with self.subTest(datos=datos):
                resultado, llamadas = self.leer([check('failure', actions=True)], datos)
                self.assertEqual(resultado.estado, 'pendiente')
                self.assertEqual(len(llamadas), 1)
        for error in (OSError(), ValueError(), subprocess.TimeoutExpired('gh', 60)):
            with self.subTest(error=type(error).__name__):
                resultado, llamadas = self.leer([check('failure', actions=True)], error=error)
                self.assertEqual(resultado.estado, 'pendiente')
                self.assertEqual(len(llamadas), 1)

    def test_solo_failure_de_actions_consulta_jobs_y_sombra_no_cambia(self):
        for conclusion in ('success', 'skipped', 'neutral', 'cancelled', 'timed_out'):
            with self.subTest(conclusion=conclusion):
                resultado, llamadas = self.leer([check(conclusion, actions=True)])
                self.assertEqual(llamadas, [])
        resultado, llamadas = self.leer([check('failure')])
        self.assertEqual(resultado.estado, 'rojo')
        self.assertEqual(llamadas, [])
        for activo_flag, sombra in ((False, True), (False, False)):
            lector = GitHubGit({}, activo=activo_flag, sombra=sombra)
            lector.api = lambda endpoint, paginado=False: (
                [{'check_runs': [check('failure', actions=True)]}]
                if '/check-runs?' in endpoint else [[]])
            self.assertEqual(lector.ci(REPO, 'a' * 40).estado, 'pendiente')

    def test_no_asume_que_job_id_sea_el_check_id(self):
        rojo = check('failure', actions=True)
        rojo['details_url'] = 'https://example.invalid/actions/runs/10/job/20'
        resultado, llamadas = self.leer([rojo])
        self.assertEqual(resultado.estado, 'pendiente')
        self.assertEqual(llamadas, [])
        datos = job()
        datos['check_run_url'] = datos['check_run_url'].replace('/90', '/91')
        resultado, llamadas = self.leer([check('failure', actions=True)], datos)
        self.assertEqual(resultado.estado, 'pendiente')
        self.assertEqual(len(llamadas), 1)


if __name__ == '__main__':
    unittest.main()
