"""Política de pausas y decisiones puras; sin reloj, ledger ni transporte."""
from dataclasses import replace
import json
import shlex

from dominio import (LIMITE_RELEGACIONES_SIN_ATRIBUCION, MAX_MINUTOS_PAUSA, Admitido, Armado, Congelado, Corriendo, Diagnosticando,
                     Efecto, EsperandoCI, Hueco, Pausa, Promoviendo, Rechazado, Terminal, Tren,
                     admision_entrada, argv_reproduccion, cambiar_fase, cambiar_plazo_ci_promocion, certificado_de,
                     clave, datos, efecto_diagnostico, efecto_promover, efecto_reanudar_suite,
                     efectos_status, lectura_ci, nuevo_intento_lanzador, reenganchar_lanzador,
                     base_vieja, parte_publica, rearmar, relegar, separar_devueltos)


# Motivo/detalle -> decisión -> operación. Los prefijos terminan en ':' y
# admiten sólo el nombre de unidad que agrega el planificador D5.
ROJO = {"absolver": "suite-nueva", "expulsar": "devolver", "abortar": "abortar"}
POLITICA = {
    ("etapa-1", ""): {"reanudar": "continuar"},
    ("certificado-sin-base", ""): {"abortar": "abortar"},
    ("escritor-externo", ""): {"reanudar": "continuar"},
    ("infraestructura", "tres-reanudaciones-agotadas"):
        {"reanudar": "infraestructura", "absolver": "suite-nueva", "abortar": "abortar",
         "automatica": "relegar"},
    ("infraestructura", "recibo-malformado"):
        {"reanudar": "lanzador-nuevo", "abortar": "abortar"},
    ("infraestructura", "suite-cancelada"):
        {"reanudar": "lanzador-nuevo", "abortar": "abortar"},
    ("infraestructura", "lanzador-rechazo"):
        {"reanudar": "lanzador-nuevo", "abortar": "abortar", "automatica": "relegar"},
    ("infraestructura", "corrida-interrumpida"):
        {"reanudar": "lanzador-nuevo", "abortar": "abortar", "automatica": "relegar"},
    ("infraestructura", "cobertura-parcial-boat"):
        {"reanudar": "lanzador-nuevo", "abortar": "abortar", "automatica": "relegar"},
    ("infraestructura", "salida-sin-recibo"):
        {"reanudar": "reenganchar", "absolver": "lanzador-nuevo", "abortar": "abortar",
         "automatica": "relegar"},
    ("infraestructura", "checkout-operador:"):
        {"reanudar": "continuar", "abortar": "abortar"},
    ("infraestructura", "ci-sin-resultado"):
        {"reanudar": "ci-nuevo", "abortar": "abortar", "automatica": "relegar"},
    ("infraestructura", "pre-aterrizaje:ci-sin-resultado"):
        {"reanudar": "reiniciar-ci-promocion", "abortar": "abortar", "automatica": "relegar"},
    ("infraestructura", "pre-aterrizaje:"):
        {"reanudar": "promover", "abortar": "abortar"},
    ("infraestructura", "cancelacion-pre-aterrizaje"):
        {"reanudar": "continuar", "abortar": "abortar"},
    ("rama-tren-ocupada", ""): {"reanudar": "publicar", "abortar": "abortar"},
    ("conflicto-en-cadena", ""): {"expulsar": "devolver", "abortar": "abortar"},
    ("candidato-no-corresponde", ""): {"reanudar": "armar", "abortar": "abortar"},
    ("head-cambiado-en-tren", ""): {"expulsar": "devolver", "abortar": "abortar"},
    ("promocion-rechazada", ""): {"reanudar": "promover", "abortar": "abortar"},
    ("manual", ""): {"levantar": "continuar"},
}
for _detalle in (
        "incompleto-invalido", "resultado-desconocido", "verde-incoherente",
        "subconjunto-no-corresponde", "conflicto-en-subconjunto",
        "repeticion-no-corresponde", "origen-distinto",
        "presupuesto-agotado-en-reanudacion", "suite-incompleta",
        "tamano-de-lote-no-soportado", "sin-costo-de-suite-sana",
        "sin-duracion:", "presupuesto-agotado:", "confirmacion-candidato:",
        "definicion-distinta:", "confirmacion-base:", "reproduccion-incierta:",
        "intermitente-reincidente:"):
    POLITICA[("necesita-juicio", _detalle)] = ROJO


def pausa_resuelta(estado, tren):
    p = estado.pausa
    return bool(p and tren_pausado(estado) == tren and (
        p.motivo in ("promocion-rechazada", "head-cambiado-en-tren") or
        p.motivo == "infraestructura" and p.detalle == "pre-aterrizaje:ci-sin-resultado"))


def liberar_pausa(estado):
    return replace(estado, pausa=estado.pausa_diferida, pausa_diferida=None, aparicion=None,
                   tren_pausa=estado.tren_pausa if estado.pausa_diferida else None)


def tren_pausado(estado):
    if not estado.pausa or estado.pausa.motivo in ("manual", "etapa-1"):
        return None
    if estado.tren_pausa:
        return next((t for t in estado.trenes if t.id == estado.tren_pausa), None)
    if estado.pausa.motivo == "escritor-externo":
        if estado.pausa.tren_externo:
            return next((t for t in estado.trenes if t.id == estado.pausa.tren_externo), None)
        return next((t for t in reversed(estado.trenes)
                     if t.fase == Terminal("REARMAR")), None)
    vigente = next((t for t in estado.trenes if not isinstance(t.fase, Terminal)), None)
    return vigente


def operacion_pausa(estado, tren, accion):
    operacion = politica(estado.pausa).get(accion)
    if not estado.recuperar_main:
        return operacion
    if (operacion in ("ci-nuevo", "reiniciar-ci-promocion", "promover", "publicar") and tren
            and estado.tren_pausa == tren.id
            and tren.fase in (Terminal("DEVUELTO"), Terminal("PARTIDO"), Terminal("REARMAR"))):
        return "continuar"
    if operacion == "promover" and tren and tren.fase in (Terminal("ATERRIZADO"), Terminal("REARMAR")):
        return "continuar"
    return operacion


def politica(pausa):
    if pausa is None:
        return {}
    if pausa.motivo == "manual":
        return POLITICA[("manual", "")]
    exacta = POLITICA.get((pausa.motivo, pausa.detalle))
    if exacta is not None:
        return exacta
    return next((acciones for (motivo, detalle), acciones in POLITICA.items()
                 if motivo == pausa.motivo and detalle.endswith(":") and
                 pausa.detalle.startswith(detalle) and len(pausa.detalle) > len(detalle)), {})


def resolver_pausa_automatica(estado):
    pausa = estado.pausa
    if pausa and pausa.relegable and politica(pausa).get("automatica") == "relegar":
        tren = tren_pausado(estado)
        if tren is not None:
            return relegar(estado, tren, pausa.detalle, pausa.archivos)
    return estado, ()


def candidato_de(tren):
    return getattr(tren.fase, "candidato", None) if tren else None


def base_y_commit(tren):
    fase = tren.fase
    evidencia = candidato_de(tren) or (fase.certificado if isinstance(fase, Promoviendo) else fase)
    return getattr(evidencia, "B", ""), getattr(evidencia, "C", "")


def juicio_de_retencion(estado, decision):
    return (decision.tren is None and decision.pr is not None and
            dict(estado.relegaciones_sin_atribucion).get(decision.pr, 0)
            >= LIMITE_RELEGACIONES_SIN_ATRIBUCION)


def error_decision(estado, decision, pausa_id):
    """También valida el CLI; el reductor repite la validación al consumir."""
    if decision.repo != estado.repo or not decision.motivo.strip():
        return "repo-o-motivo-invalido"
    accion = decision.decision
    ahora = decision.instante
    if accion in ("pausar", "abrir-hueco"):
        minutos = decision.minutos
        if minutos is not None and (type(minutos) is not int or not 1 <= minutos <= MAX_MINUTOS_PAUSA):
            return "minutos-invalidos"
    if accion in ("abrir-hueco", "cerrar-hueco"):
        if decision.tren is not None or decision.pr is not None:
            return "alcance-invalido"
        vigente = estado.promocion_retenida(ahora)
        if accion == "abrir-hueco":
            if any(isinstance(t.fase, Promoviendo) for t in estado.trenes):
                return "push-a-main-en-curso"
            return "hueco-ya-abierto" if vigente else ""
        return "" if vigente else "hueco-no-vigente"
    pausa = estado.pausa
    if accion == "levantar" and pausa and pausa.hasta is not None and ahora >= pausa.hasta:
        return "pausa-no-vigente"
    if (accion == "levantar" and pausa and pausa.motivo == "manual" and
            decision.pausa and decision.pausa.hasta is None):
        # Una decisión anterior al vencimiento añadido conserva su identidad.
        pausa = replace(pausa, hasta=None)
    if decision.pausa_id != pausa_id or decision.pausa != pausa:
        return "pausa-no-vigente"
    if juicio_de_retencion(estado, decision):
        return "" if decision.decision in ("reanudar", "absolver", "expulsar") else "decision-no-admitida"
    if decision.decision == "pausar":
        return "carril-ya-pausado" if estado.pausa else (
            "alcance-invalido" if decision.tren is not None or decision.pr is not None else "")
    tren = tren_pausado(estado)
    if decision.tren != (tren.id if tren else None):
        return "tren-no-corresponde"
    operacion = operacion_pausa(estado, tren, decision.decision)
    if operacion is None or decision.decision == "automatica":
        return "decision-no-admitida"
    if tren is None and operacion != "continuar":
        return "tren-no-vigente"
    if tren and isinstance(tren.fase, Terminal) and (operacion != "continuar" or (
            not estado.recuperar_main and estado.pausa.motivo != "escritor-externo")):
        return "tren-terminal"
    if decision.decision == "expulsar":
        miembros = {e.entrega.pr for e in estado.entradas if e.entrega.recibo in tren.recibos}
        if decision.pr not in miembros:
            return "pr-no-miembro"
        if estado.pausa.motivo == "conflicto-en-cadena" and decision.pr != estado.pausa.pr:
            return "pr-no-es-conflicto"
        if not base_y_commit(tren)[0]:
            return "sin-base"
    elif decision.pr is not None:
        return "pr-solo-para-expulsar"
    fase = tren.fase if tren else None
    if operacion == "suite-nueva":
        if not isinstance(fase, (Corriendo, Diagnosticando)):
            return "fase-no-corresponde"
        if candidato_de(tren) is None:
            return "sin-candidato"
        if any(isinstance(e.admision, Rechazado) for e in estado.entradas
               if e.entrega.recibo in tren.recibos):
            return "miembro-rechazado"
    if operacion in ("lanzador-nuevo", "reenganchar") and not isinstance(fase, (Corriendo, Diagnosticando)):
        return "fase-no-corresponde"
    if operacion == "reenganchar" and not estado.pausa.archivos:
        return "sin-registro-para-reenganchar"
    if operacion == "infraestructura" and (
            not isinstance(fase, (Corriendo, Diagnosticando)) or not fase.reanudar):
        return "sin-reanudacion"
    if operacion == "infraestructura" and isinstance(fase, Diagnosticando):
        gastado = sum(max(e.solicitud.costo_s,
            sum(i.duracion_s for u in e.resultado.unidades for i in u.intentos))
            for e in fase.evidencias)
        if fase.pendiente is None:
            return "sin-reproduccion"
        if gastado + fase.costo_infra_s + 2 * fase.pendiente.costo_s > fase.presupuesto_s:
            return "presupuesto-de-diagnostico-agotado"
    if operacion == "publicar" and not isinstance(fase, (Armado, EsperandoCI)):
        return "fase-no-corresponde"
    if operacion == "ci-nuevo" and not isinstance(fase, EsperandoCI):
        return "fase-no-corresponde"
    if operacion == "reiniciar-ci-promocion" and certificado_de(fase) is None:
        return "fase-no-corresponde"
    if operacion == "armar" and not isinstance(fase, Congelado):
        return "fase-no-corresponde"
    if operacion == "promover" and not isinstance(fase, Promoviendo):
        return "fase-no-corresponde"
    return ""


def resolver(estado, observacion):
    decision = observacion.decision
    error = error_decision(estado, decision, observacion.pausa_id)
    resultado = Efecto(clave("resolver-juicio", decision.id), "resolver-juicio",
        (decision.id, "rechazada" if error else "aplicada", error))
    if error:
        return estado, (resultado,)
    if juicio_de_retencion(estado, decision):
        cuentas = tuple(par for par in estado.relegaciones_sin_atribucion if par[0] != decision.pr)
        estado = replace(estado, relegaciones_sin_atribucion=cuentas)
        if decision.decision != "expulsar":
            return estado, (resultado,)
        entradas = []
        efectos = [resultado]
        for entrada in estado.entradas:
            entrega = entrada.entrega
            if entrega.pr == decision.pr and entrada.tren is None and not isinstance(entrada.admision, Rechazado):
                lote = next(t for t in reversed(estado.trenes) if t.fase == Terminal("RELEGADO")
                            and any(e.entrega.pr == entrega.pr and e.entrega.recibo in t.recibos
                                    for e in estado.entradas))
                payload = {"lote": lote.id, "B": entrada.relegada_en_base, "C": "",
                           "pr": entrega.pr, "head": entrega.head, "fallos": [],
                           "juicio": {"motivo": decision.motivo, "pausa": None}}
                efectos.append(Efecto(clave("devolver", lote.id, entrega.recibo), "devolver",
                               (lote.id, entrega.recibo, json.dumps(payload, sort_keys=True))))
                entrada = replace(entrada, tren=lote.id, terminal=Terminal("DEVUELTO"),
                                  rearme_ci=None, ci_ref_nueva=False)
            entradas.append(entrada)
        return replace(estado, entradas=tuple(entradas)), tuple(efectos)
    if decision.decision == "pausar":
        pausa = Pausa("manual", detalle=decision.motivo, hasta=decision.vencimiento(observacion.ahora))
        return replace(estado, pausa=pausa), (resultado,)
    if decision.decision == "abrir-hueco":
        hueco = Hueco(decision.vencimiento(observacion.ahora), decision.motivo)
        return replace(estado, hueco=hueco), (resultado,)
    if decision.decision == "cerrar-hueco":
        return replace(estado, hueco=None), (resultado,)
    tren = tren_pausado(estado)
    # El detalle manual es texto humano; no es una clave de política.
    operacion = operacion_pausa(estado, tren, decision.decision)
    estado = liberar_pausa(estado)
    efectos = ()
    if operacion == "abortar":
        # Un candidato ya publicado pudo terminar su CI después de este juicio.
        pudo_probarse = isinstance(tren.fase, (EsperandoCI, Corriendo, Diagnosticando)) or (
            certificado_de(tren.fase) is not None)
        estado = cambiar_fase(estado, tren, Terminal("ABORTADO"))
        estado = replace(estado, entradas=tuple(
            replace(e, tren=None, ci_ref_nueva=(e.ci_ref_nueva or pudo_probarse)
                    and not isinstance(e.admision, Rechazado))
            if e.entrega.recibo in tren.recibos else e
            for e in estado.entradas))
    elif operacion == "suite-nueva":
        # Otro espacio de recibos evita que el adaptador reutilice el rojo.
        # Se conserva C exacto y se vuelve a exigir CI antes de la suite.
        estado = cambiar_fase(estado, tren, Terminal("ABSUELTO"))
        nuevo = Tren(clave("juicio-suite", tren.id, decision.id), tren.recibos,
                     Armado(candidato_de(tren)))
        estado = replace(estado, trenes=estado.trenes + (nuevo,), entradas=tuple(
            replace(e, tren=nuevo.id, ci_ref_nueva=not isinstance(e.admision, Rechazado))
            if e.entrega.recibo in tren.recibos else e
            for e in estado.entradas))
        efectos = efectos_status(nuevo, "avisar-en-tren")
    elif operacion == "devolver":
        base, commit = base_y_commit(tren)
        entrada = next(e for e in estado.entradas
                       if e.entrega.recibo in tren.recibos and e.entrega.pr == decision.pr)
        fallos = []
        for f in getattr(tren.fase, "fallos", ()):
            fallos.append({"unidad": f.unidad, "check": f.check, "firma": f.firma,
                "conjunto_causal": (decision.pr,),
                "comando": shlex.join(argv_reproduccion(f, commit)), **parte_publica(f)})
        payload = json.dumps({"lote": tren.id, "B": base, "C": commit,
            "pr": decision.pr, "head": entrada.entrega.head, "fallos": fallos,
            "juicio": {"motivo": decision.motivo, "pausa": datos(decision.pausa)}}, sort_keys=True)
        efecto = Efecto(clave("devolver", tren.id, entrada.entrega.recibo), "devolver",
                        (tren.id, entrada.entrega.recibo, payload))
        # Con rojo propio los supervivientes vuelven a la fila por U16.
        # No emitir armado ni avisos de un lote que quizá haya que partir.
        estado, efectos = separar_devueltos(estado, tren, base, {decision.pr}, (efecto,),
                                            reagrupar=lectura_ci(tren, observacion) != "rojo")
    elif operacion == "ci-nuevo":
        fase = replace(tren.fase, desde=observacion.ahora,
                       solicitud=tren.fase.solicitud + 1, suite_solicitada=False)
        estado = cambiar_fase(estado, tren, fase)
        efectos = (Efecto(clave("ci", tren.id, fase.solicitud),
                          "solicitar-ci", (tren.id,)),)
    elif operacion == "reiniciar-ci-promocion":
        estado = cambiar_plazo_ci_promocion(estado, tren, observacion.ahora)
    elif operacion == "publicar" and estado.recuperar_main and base_vieja(tren.fase, observacion):
        estado = rearmar(estado, tren, temprano=True)
    elif operacion in ("armar", "publicar"):
        tipo = "armar-candidato" if operacion == "armar" else "solicitar-ci"
        efectos = (Efecto(clave(tipo, tren.id, decision.id), tipo, (tren.id,)),)
    elif operacion in ("lanzador-nuevo", "reenganchar"):
        if operacion == "reenganchar":
            fase = reenganchar_lanzador(tren.fase, decision.pausa.archivos[0])
        else:
            registro_absuelto = (next(iter(decision.pausa.archivos), "")
                                 if decision.decision == "absolver" else "")
            fase = nuevo_intento_lanzador(tren.fase, registro_absuelto)
        estado = cambiar_fase(estado, tren, fase)
        efectos = ((efecto_reanudar_suite(tren, fase),) if isinstance(fase, Corriendo)
                   else (efecto_diagnostico(tren, fase),))
    elif operacion == "infraestructura":
        fase = replace(tren.fase, reanudaciones=tren.fase.reanudaciones + 1,
                       esperar_hasta=None, reenganches=0, registro_reenganche="")
        if isinstance(fase, Diagnosticando):
            fase = replace(fase, costo_infra_s=fase.costo_infra_s + fase.pendiente.costo_s)
        estado = cambiar_fase(estado, tren, fase)
        efectos = ((efecto_reanudar_suite(tren, fase),)
            if isinstance(fase, Corriendo) else (efecto_diagnostico(tren, fase),))
    elif operacion == "promover":
        vistas = {v.recibo or str(v.pr): v for v in observacion.prs}
        admitido = not estado.recuperar_main or (
            not tren.fase.caducidades and
            all(isinstance(admision_entrada(e, vistas, observacion), Admitido)
                for e in estado.entradas if e.entrega.recibo in tren.recibos))
        if admitido and lectura_ci(tren, observacion) == "verde":
            fase = replace(tren.fase, intentos=tren.fase.intentos + 1, reintento_pendiente=False,
                           reintento_autorizado=False)
            estado = cambiar_fase(estado, tren, fase)
            efectos = (efecto_promover(tren.id, fase.intentos),)
        else:
            fase = replace(tren.fase, reintento_pendiente=True, reintento_autorizado=True)
            estado = cambiar_fase(estado, tren, fase)
    return estado, (resultado,) + efectos


def expediente(ledger, repo, ahora=0, estado=None, pausa_id=None, *, lecturas=None):
    """Proyección local del expediente; nunca lee recibos ni consulta GitHub.

    Quien ya leyó el estado o la identidad de la pausa puede pasarlos y ahorrar la relectura.
    """
    from dominio import Decision
    estado = estado or ledger.estado(repo, operativo=True)
    tren = tren_pausado(estado)
    if pausa_id is None:
        pausa_id = ledger.pausa_id(repo, estado)
    admitidas = []
    miembros = [e.entrega for e in estado.entradas if tren and e.entrega.recibo in tren.recibos]
    for accion in politica(estado.pausa):
        prs = [e.pr for e in miembros] if accion == "expulsar" else [None]
        for pr in prs:
            decision = Decision("expediente", repo, tren.id if tren else None,
                                accion, pr, "<motivo>", ahora, pausa_id, estado.pausa)
            if error_decision(estado, decision, pausa_id):
                continue
            argv = ["pao-tren", "pausa" if accion == "levantar" else "juicio", "--repo", repo]
            if accion == "levantar":
                argv += ["--levantar"]
            else:
                if tren:
                    argv += ["--tren", tren.id]
                argv += ["--decision", accion]
                if pr is not None:
                    argv += ["--pr", str(pr)]
            argv += ["--motivo", "<motivo>"]
            admitidas.append({"decision": accion, "pr": pr, "comando": shlex.join(argv)})
    contexto = tren or next((t for t in estado.trenes if not isinstance(t.fase, Terminal)), None)
    miembros = [e.entrega for e in estado.entradas
                if contexto and e.entrega.recibo in contexto.recibos]
    resultados, decisiones = (capturar_expediente(ledger, repo, estado)
                              if lecturas is None else lecturas)
    return {"pausa_id": pausa_id, "pausa": datos(estado.pausa),
            "tren": contexto.id if contexto else None,
            "fase": datos(contexto.fase) if contexto else None,
            "miembros": [{"pr": e.pr, "head": e.head} for e in miembros],
            "resultados": resultados, "admitidas": admitidas,
            "decisiones": decisiones}


def capturar_expediente(ledger, repo, estado):
    contexto = tren_pausado(estado) or next(
        (t for t in estado.trenes if not isinstance(t.fase, Terminal)), None)
    resultados = []
    if contexto:
        # El LIKE descarta sin leer los resultados (los pesados) de los efectos de otros trenes.
        for fila in ledger.db.execute(
                "SELECT e.payload, r.payload AS resultado FROM effects e JOIN effect_results r "
                "ON e.clave=r.clave WHERE e.repo=? AND e.payload LIKE ? ORDER BY e.rowid",
                (repo, "%" + json.dumps(contexto.id) + "%")):
            efecto = json.loads(fila["payload"])
            resultado = json.loads(fila["resultado"])
            if efecto["datos"] and efecto["datos"][0] == contexto.id and (
                    resultado.get("observacion", {}).get("resultado_suite") is not None or
                    resultado.get("observacion", {}).get("repeticion") is not None):
                resultados.append({"efecto": efecto, "resultado": resultado})
    return resultados, ledger.decisiones(repo)
