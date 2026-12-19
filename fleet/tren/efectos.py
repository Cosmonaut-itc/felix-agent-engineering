"""Ejecutor del outbox activo, repetible sobre la misma instantánea.

La observación devuelta conserva las vistas de admisión del llamador. Publicar
la rama solicita CI, pero nunca declara CI verde: eso requiere otra lectura.
"""
from dataclasses import dataclass, replace
import subprocess
from typing import Optional

from dominio import (Admitido, Armado, Candidato, ConflictoCadena, Congelado,
                     Corriendo, Diagnosticando, Efecto, EnBase, EsperandoCI, Incierto,
                     BloqueoPrevia, EsperaPrevia,
                     Observacion, Promoviendo, RamaOcupada, ResultadoCI, admision_entrada,
                     caducidades_promocion, clave, efecto_diagnostico, efecto_promover, efecto_reanudar_suite,
                     exigir_custodia, intento_suite, lectura_ci, rama_ci, recibo_ci, solo_por_vista)
from atribucion import planificar
from git_ops import FalloGit, Publicado
from adaptadores.hasito import ResultadoInvalido
from adaptadores.jale import EN_CURSO
from observador import LimiteGitHub
from operador import FalloSnapshot
from preaterrizaje import Envio, punta_sin_verificar


class EfectoFallido(Exception):
    def __init__(self, resultado):
        super().__init__(type(resultado).__name__)
        self.resultado = resultado


@dataclass(frozen=True)
class Ejecucion:
    observacion: Observacion
    completo: bool
    aviso: Optional[dict] = None
    en_curso: bool = False


def lote_admitido(estado, tren, observacion):
    observacion = exigir_custodia(estado, observacion)
    vistas = {v.recibo or str(v.pr): v for v in observacion.prs}
    entradas = {e.entrega.recibo: e for e in estado.entradas}
    return all(isinstance(admision_entrada(entradas[r], vistas, observacion), Admitido)
               and (len(tren.recibos) == 1 or not solo_por_vista(
                   vistas.get(r, vistas.get(str(entradas[r].entrega.pr)))))
               for r in tren.recibos)


def suite_autorizada(estado, tren, observacion):
    """iniciar-suite sólo lanza con el lote admitido y el verde de la solicitud vigente."""
    return (lote_admitido(estado, tren, observacion) and observacion.ci_candidato == "verde" and
            (not tren.fase.solicitud or (observacion.tren_id == tren.id and
                                         observacion.ci_recibo == recibo_ci(tren))))


def aviso_prelanzamiento(tren, exc):
    clase = type(exc).__name__
    motivo = (exc.resultado.codigo if isinstance(exc, ResultadoInvalido) else
              str(exc) if isinstance(exc, FalloSnapshot) else clase)
    return {"tren": tren, "motivo": motivo, "clase": clase}


def prelanzar_ci(adaptador, tren, observacion):
    prelanzar = getattr(adaptador, "prelanzar", None)
    fase = tren.fase
    # El rojo de una solicitud anterior no cuenta al publicar otra.
    rojo = (isinstance(fase, EsperandoCI) and observacion.ci_candidato == "rojo" and
            observacion.tren_id == tren.id and observacion.ci_recibo == recibo_ci(tren))
    if prelanzar is not None and not rojo and lectura_ci(tren, observacion) != "ilegible":
        try:
            prelanzar(fase.candidato, tren.id)
        except (ResultadoInvalido, FalloSnapshot, OSError, subprocess.SubprocessError) as exc:
            return aviso_prelanzamiento(tren.id, exc)


def pedidos_adelantados(fase, git, adaptador, tren):
    c = fase.candidato
    prs = tuple(pr for pr, _, _ in c.eslabones)
    plan = planificar(fase.fallos, prs, fase.evidencias,
                      fase.presupuesto_s - fase.costo_infra_s, en_paralelo=True,
                      heredadas=fase.heredadas)
    demas = [(s, adaptador.adelanto(c, tren, s)) for s in plan.tanda
             if s.id != fase.pendiente.id]
    cupo = adaptador.repeticiones_paralelas - 1 - sum(a == "vivo" for _, a in demas)
    for solicitud, adelanto in demas:
        if cupo <= 0:
            return
        if adelanto:
            continue
        commit = c.C if solicitud.objetivo == "C" else c.B
        if solicitud.objetivo == "subconjunto":
            miembros = tuple((pr, head) for pr, head, _ in c.eslabones if pr in solicitud.prs)
            subconjunto = git.armar(c.B, miembros)
            if not isinstance(subconjunto, Candidato):
                continue
            commit = subconjunto.C
        cupo -= 1
        yield solicitud, commit


def ejecutar(efecto, estado, observacion, git, adaptador=None, previo=None, *, leer_ci=None, refrescar=None,
             solo_recibos=False, registrar=None):
    """Repetible sobre la misma instantánea; los leases hacen converger el IO.

    Devuelve Ejecucion; sólo completo=True permite cerrar el efecto del outbox.
    Incierto queda pendiente. Otros errores de IO quedan en EfectoFallido.
    """
    observacion = exigir_custodia(estado, observacion)
    if not efecto.datos:
        raise ValueError("efecto sin tren")
    tren = next(t for t in estado.trenes if t.id == efecto.datos[0])
    fase = tren.fase
    limpia = replace(observacion, candidato=None, conflicto_cadena=None, main=None,
                     tren_id=tren.id, intento_promocion=0, rama_ocupada=None,
                     resultado_suite=None, repeticion=None, reproduccion_id="",
                     suite=None, suite_intento=0)
    if efecto.tipo in ("iniciar-suite", "reanudar-suite", "repetir", "armar-subconjunto"):
        permitir_lanzar = not solo_recibos and lote_admitido(estado, tren, observacion)
        if efecto.tipo == "armar-subconjunto" and isinstance(fase, Diagnosticando):
            if fase.pendiente is None or efecto != efecto_diagnostico(tren, fase):
                raise ValueError("subconjunto obsoleto")
            if not permitir_lanzar:
                return Ejecucion(limpia, False)
            miembros = tuple((pr, head) for pr, head, _ in fase.candidato.eslabones
                             if pr in fase.pendiente.prs)
            resultado = git.armar(fase.candidato.B, miembros)
            llegada = replace(limpia, reproduccion_id=fase.pendiente.id)
            if isinstance(resultado, Candidato):
                return Ejecucion(replace(llegada, candidato=resultado), True)
            if isinstance(resultado, ConflictoCadena):
                return Ejecucion(replace(llegada, conflicto_cadena=resultado), True)
            raise EfectoFallido(resultado)
        if adaptador is None:
            if not permitir_lanzar:
                return Ejecucion(limpia, False)
            raise ValueError("falta adaptador de suite")
        try:
            opciones = {"permitir_lanzar": permitir_lanzar}
            if solo_recibos:
                opciones["solo_recibos"] = True
            if isinstance(fase, (Corriendo, Diagnosticando)):
                if fase.reenganches:
                    opciones["reenganche"] = (fase.reenganches, fase.registro_reenganche)
                if fase.registro_absuelto:
                    opciones["registro_absuelto"] = fase.registro_absuelto
            if efecto.tipo == "iniciar-suite" and isinstance(fase, EsperandoCI):
                if efecto != Efecto(clave("suite", tren.id), "iniciar-suite", (tren.id,)):
                    raise ValueError("suite obsoleta")
                opciones["permitir_lanzar"] = not solo_recibos and suite_autorizada(
                    estado, tren, observacion)
                recibo = adaptador.suite(fase.candidato, tren.id, **opciones)
                if recibo is EN_CURSO:
                    return Ejecucion(limpia, False, en_curso=True)
                if recibo is None:
                    return Ejecucion(limpia, False)
                ruta, resultado = recibo
                llegada = replace(limpia, suite=ruta, resultado_suite=resultado)
                # La solicitud inicial conserva el contrato histórico de recuperación.
                if not fase.solicitud:
                    llegada = replace(llegada, ci_candidato="verde",
                        ci_recibo=observacion.ci_recibo if observacion.ci_candidato == "verde"
                        else recibo_ci(tren))
                return Ejecucion(llegada, True)
            if efecto.tipo == "reanudar-suite" and isinstance(fase, Corriendo):
                esperado = efecto_reanudar_suite(tren, fase)
                if efecto != esperado or fase.esperar_hasta is not None:
                    raise ValueError("reanudación obsoleta")
                recibo = adaptador.suite(fase.candidato, tren.id,
                    intento_suite(fase), fase.reanudar, **opciones)
                if recibo is EN_CURSO:
                    return Ejecucion(limpia, False, en_curso=True)
                if recibo is None:
                    return Ejecucion(limpia, False)
                ruta, resultado = recibo
                return Ejecucion(replace(limpia, suite=ruta, resultado_suite=resultado,
                                         suite_intento=intento_suite(fase)), True)
            if efecto.tipo == "repetir" and isinstance(fase, Diagnosticando):
                if (fase.pendiente is None or fase.esperar_hasta is not None or
                        efecto != efecto_diagnostico(tren, fase)):
                    raise ValueError("repetición obsoleta")
                s = fase.pendiente
                commit = (fase.candidato.C if s.objetivo == "C" else fase.candidato.B
                          if s.objetivo == "B" else fase.subconjunto.C)
                aviso = None
                adelantar = getattr(adaptador, "adelantar_repeticiones", None)
                if (permitir_lanzar and not estado.pausa and adelantar is not None and
                        getattr(adaptador, "repeticiones_paralelas", 1) > 1):
                    try:
                        pedidos = tuple(pedidos_adelantados(fase, git, adaptador, tren.id))
                        adelantar(fase.candidato, fase.suite, pedidos, tren.id)
                    except (ResultadoInvalido, FalloSnapshot, FalloGit, OSError,
                            subprocess.SubprocessError) as exc:
                        aviso = aviso_prelanzamiento(tren.id, exc)
                resultado = adaptador.repetir(fase.candidato, fase.suite, s, commit,
                                          tren.id, intento_suite(fase), fase.reanudar,
                                          **opciones)
                if resultado is EN_CURSO:
                    return Ejecucion(limpia, False, aviso, en_curso=True)
                if resultado is None:
                    return Ejecucion(limpia, False, aviso)
                return Ejecucion(replace(limpia, repeticion=resultado, reproduccion_id=s.id,
                                         suite_intento=intento_suite(fase)), True, aviso)
        except ResultadoInvalido as exc:
            if solo_recibos and isinstance(exc.__cause__, OSError):
                raise exc.__cause__
            raise EfectoFallido(exc.resultado) from None
        raise ValueError("efecto de suite incompatible con fase")
    if efecto.tipo == "armar-candidato" and isinstance(fase, Congelado):
        entradas = {e.entrega.recibo: e for e in estado.entradas}
        miembros = tuple((entradas[r].entrega.pr, entradas[r].entrega.head)
                         for r in tren.recibos)
        opciones = {"lectura_main": efecto.clave} if previo and previo.config.get("recuperar_main") else {}
        resultado = git.armar(fase.B, miembros, **opciones)
        if isinstance(resultado, Candidato):
            return Ejecucion(replace(limpia, candidato=resultado), True)
        if isinstance(resultado, ConflictoCadena):
            return Ejecucion(replace(limpia, conflicto_cadena=resultado), True)
        raise EfectoFallido(resultado)
    if efecto.tipo == "solicitar-ci" and isinstance(fase, (Armado, EsperandoCI)):
        resultado = git.publicar(rama_ci(tren), fase.candidato.C)
        if isinstance(resultado, RamaOcupada):
            return Ejecucion(replace(limpia, rama_ocupada=resultado,
                                    ci_candidato="pendiente", suite=None), True)
        if not isinstance(resultado, Publicado):
            raise EfectoFallido(resultado)
        aviso = prelanzar_ci(adaptador, tren, observacion)
        return Ejecucion(replace(limpia, ci_candidato="pendiente", suite=None), True, aviso)
    if efecto.tipo == "promover" and isinstance(fase, Promoviendo):
        if efecto != efecto_promover(tren.id, fase.intentos):
            raise ValueError("intento de promoción obsoleto")
        cert = fase.certificado
        entradas = {e.entrega.recibo: e for e in estado.entradas}
        heads = tuple(entradas[r].entrega.head for r in tren.recibos)
        lector = previo or git
        lectura = lector.reconciliar(cert.B, cert.C, cert.arbol, heads)
        requiere_previa = previo is not None and previo.necesario(tren, observacion)
        envio = Envio(previo, tren, efecto, observacion) if previo else None

        def cancelar():
            if previo:
                previo.resolver(estado, tren, None)

        def antes_push():
            if requiere_previa:
                impedimento = previo.verificar(estado, tren, observacion, efecto)
                if impedimento is not None:
                    return impedimento
            try:
                candidato_ci = leer_ci(estado) if leer_ci is not None else None
                ci = (candidato_ci[1] if candidato_ci and candidato_ci[0] == tren
                      else ResultadoCI("ilegible"))
                if ci.estado != "verde":
                    if registrar:
                        registrar(replace(observacion, tren_id=tren.id, ci_recibo=recibo_ci(tren),
                                          ci_candidato=ci.estado, ci_rojos=ci.rojos))
                    cancelar()
                    return EsperaPrevia(cert.B, cert.C, ci)
                actual = observacion
                if observacion.custodia:
                    fresca = refrescar() if refrescar else None
                    if fresca:
                        fresca = exigir_custodia(estado, fresca)
                    impedir = (not fresca or fresca.base != cert.B or lectura_ci(tren, fresca) != "verde"
                            or not lote_admitido(estado, tren, fresca)
                            or any(v not in observacion.prs for v in fresca.prs if v.recibo in tren.recibos))
                    if fresca and registrar:
                        registrar(fresca, cancelar=impedir)
                    if impedir:
                        cancelar()
                        ci = (ResultadoCI(lectura_ci(tren, fresca), fresca.ci_rojos)
                              if fresca and fresca.tren_id == tren.id
                              and fresca.ci_recibo == recibo_ci(tren) else None)
                        rechazos = caducidades_promocion(estado, tren, fresca) if fresca else ()
                        return EsperaPrevia(cert.B, cert.C, ci, rechazos)
                    actual = fresca
                if envio:
                    envio.obs = actual
                    ventana = previo.ventana(tren, actual)
                    if ventana != "seguir":
                        cancelar()
                        return (EsperaPrevia(cert.B, cert.C, ci) if ventana == "esperar" else
                                BloqueoPrevia(cert.B, cert.C, ventana, ci))
            except (LimiteGitHub, FalloGit, OSError, ValueError, subprocess.SubprocessError) as exc:
                if isinstance(exc, LimiteGitHub) and exc.solicitud and registrar:
                    registrar(replace(observacion, tren_id=tren.id, ci_recibo=exc.solicitud,
                                      ci_candidato="rojo", ci_rojos=exc.rojos))
                if isinstance(exc, LimiteGitHub) and previo is not None and previo.al_cuota:
                    previo.al_cuota(exc)
                cancelar()
                raise

        pendiente = previo and previo.retenido(cert.B, cert.C)
        marca = previo.envios.get(tren.id) if previo else None
        terminado = (marca and marca["clave"] == efecto.clave and marca["intento"] == fase.intentos and
                     marca["estado"] in ("rechazado", "aceptado"))
        if (not pendiente and not terminado and not fase.caducidades and lote_admitido(estado, tren, observacion)
                and isinstance(lectura, (EnBase, Incierto))):
            # El CAS sin custodia tolera un fallo al leer main, pero no una
            # punta distinta ya observada que podría contener el candidato.
            # Con recuperar_main (escritor v3) una lectura incierta tampoco
            # autoriza el CAS: queda preparada y el reintento reserva la relectura.
            recuperar = bool(previo and previo.config.get("recuperar_main"))
            if punta_sin_verificar(lectura) or ((observacion.custodia or recuperar)
                                                and isinstance(lectura, Incierto)):
                return Ejecucion(replace(limpia, main=lectura, intento_promocion=fase.intentos), False)
            if lectura_ci(tren, observacion) != "verde":
                if isinstance(lectura, EnBase):
                    if previo is not None:
                        previo.resolver(estado, tren, lectura)
                    lectura = EsperaPrevia(cert.B, cert.C)
            elif requiere_previa and isinstance(lectura, Incierto):
                if (previo.operador is not None and previo.operador.checkout is not None
                        and "pre_aterrizaje" in previo.config):
                    raise FalloSnapshot("main-no-disponible")
                lectura = BloqueoPrevia(cert.B, cert.C, "base-incierta")
            elif observacion.base == cert.B:
                opciones = previo.recuperacion(cert.B, cert.C, cert.arbol, heads) if previo else {}
                lectura = git.promover(cert.B, cert.C, cert.arbol, heads, antes_push=antes_push,
                                       envio=envio, **opciones)
                if previo:
                    lectura = previo.reconciliar(cert.B, cert.C, cert.arbol, heads, lectura)
        if previo is not None and not pendiente:
            lectura = previo.resolver(estado, tren, lectura)
        completo = not isinstance(lectura, (Incierto, EsperaPrevia))
        if completo and previo is not None and previo.config.get("recuperar_main") and isinstance(lectura, EnBase):
            # F1 (opción B): sin envío abierto para esta clave, EnBase no prueba
            # un intento. La clave sigue viva y su reintento no la cuenta.
            abierta = previo.envios.get(tren.id)
            if not (abierta and abierta["clave"] == efecto.clave and abierta["intento"] == fase.intentos):
                completo = False
        return Ejecucion(replace(limpia, main=lectura, intento_promocion=fase.intentos), completo)
    raise ValueError("efecto o fase no soportados")
