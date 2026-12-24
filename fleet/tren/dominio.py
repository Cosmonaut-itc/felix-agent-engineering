"""Contrato de datos del tren. Sin reloj, IO ni ejecución de efectos."""
from functools import cached_property
from dataclasses import dataclass, field, replace
from enum import Enum
import hashlib
import json
import math
from typing import Literal, Optional, Tuple, Union, get_args


def clave(*partes):
    return hashlib.sha256(json.dumps(partes, ensure_ascii=True,
                                    sort_keys=True).encode()).hexdigest()


class Motivo(str, Enum):
    CUSTODIA = "custodia"
    HEAD = "head-cambiado"
    BASE = "base-no-main"
    CERRADO = "pr-no-abierto"
    APTO = "apto-no-vigente"
    HALLAZGOS = "hallazgos-abiertos"
    DIRIGIDA = "dirigida-no-limpia"
    CI = "ci-no-verde"
    CONFLICTO = "conflicto"
    INCIERTO = "observacion-incompleta"
    VERIFICADO = "falta-verificado"
    PILOTO = "alto-riesgo-excluido-del-piloto"
    MERGE_READY = "merge-ready"
    INFRAESTRUCTURA = "infraestructura-reincidente"


@dataclass(frozen=True)
class Entrega:
    repo: str
    pr: int
    head: str
    apto: str
    dirigida: str

    @property
    def recibo(self):
        return clave("entrega", self.repo, self.pr, self.head)


@dataclass(frozen=True)
class Admitido:
    pass


@dataclass(frozen=True)
class Retenido:
    motivo: Motivo


@dataclass(frozen=True)
class Rechazado:
    motivo: Motivo


Admision = Union[Admitido, Retenido, Rechazado]


@dataclass(frozen=True)
class Atasco:
    lote: str
    B: str
    C: str
    motivo: str
    referencia: str
    archivos: Tuple[str, ...] = ()


@dataclass(frozen=True)
class Entrada:
    entrega: Entrega
    recibida: float
    admision: Admision = Retenido(Motivo.CUSTODIA)
    admitida: Optional[float] = None
    solo: bool = False
    tren: Optional[str] = None
    terminal: Optional['Terminal'] = None
    # Sólo doble camino: instante observado de caducidad, sin borrar admisión.
    caducada: Optional[float] = None
    # Ligada al recibo: conserva el aislamiento mientras se busca al culpable.
    partida: bool = False
    # Liberada por rearme temprano o al resolver una partición: conserva su
    # FIFO hasta entrar al lote siguiente.
    rearmada: bool = False
    particion: Optional[str] = None
    rearme_ci: Optional[str] = None
    ci_ref_nueva: bool = False
    # Sin prefijo espera otra base. Con prefijo evita repetir la combinación.
    aplazada_en_base: str = ""
    prefijo_en_conflicto: Tuple[str, ...] = ()
    relegada_en_base: str = ""
    relegaciones: int = 0
    ultimo_atasco: Optional[Atasco] = None
    solo_por_atasco: bool = False


@dataclass(frozen=True)
class Pausa:
    motivo: str
    pr: Optional[int] = None
    main: str = ""
    archivos: Tuple[str, ...] = ()
    detalle: str = ""
    relegable: bool = True
    hasta: Optional[float] = None
    tren_externo: Optional[str] = None


MAX_MINUTOS_PAUSA = 120


@dataclass(frozen=True)
class Hueco:
    hasta: float
    motivo: str


@dataclass(frozen=True)
class Decision:
    id: str
    repo: str
    tren: Optional[str]
    decision: str
    pr: Optional[int]
    motivo: str
    instante: float
    pausa_id: str
    pausa: Optional[Pausa]
    minutos: Optional[int] = None

    def vencimiento(self, aplicacion):
        defecto = 60 if self.decision == "abrir-hueco" else MAX_MINUTOS_PAUSA
        return aplicacion + 60 * (defecto if self.minutos is None else self.minutos)


@dataclass(frozen=True)
class Candidato:
    B: str
    eslabones: Tuple[Tuple[int, str, str], ...]
    C: str
    arbol: str


@dataclass(frozen=True)
class ConflictoCadena:
    pr: int
    archivos: Tuple[str, ...]


@dataclass(frozen=True)
class RamaOcupada:
    ref: str
    esperado: str
    actual: str


@dataclass(frozen=True)
class Aterrizado:
    B: str
    C: str
    arbol: str


@dataclass(frozen=True)
class EnBase:
    B: str
    C: str


@dataclass(frozen=True)
class NoLlegado:
    """Main sigue en B y se acreditó el fin del emisor previo sin respuesta."""
    B: str
    C: str


@dataclass(frozen=True)
class EscritorExterno:
    B: str
    C: str
    main: str


@dataclass(frozen=True)
class EsperaPrevia:
    B: str
    C: str
    ci: Optional['ResultadoCI'] = None
    caducidades: Tuple[Tuple[str, Rechazado], ...] = ()


@dataclass(frozen=True)
class BloqueoPrevia:
    B: str
    C: str
    motivo: str
    ci: Optional['ResultadoCI'] = None


@dataclass(frozen=True)
class VentanaAutorizada:
    inicio: float
    fin: float


@dataclass(frozen=True)
class Incierto:
    B: str
    C: str
    motivo: str


Reconciliacion = Union[Aterrizado, EnBase, NoLlegado, EscritorExterno, Incierto,
                       EsperaPrevia, BloqueoPrevia]


@dataclass(frozen=True)
class Fallo:
    unidad: str
    firma: str
    clase: str
    check: str = ""
    etapa: str = ""
    parte: str = ""
    duracion_s: float = 0


LANZADOR_JALE = "scripts/test-hosts/run-remote.sh"
# Partes cuyo lanzador propio habla el contrato de Hasito y exige evidencia y nombre.
LANZADOR_DE_PARTE = {"caja-desk": "scripts/tren/lanzador", "mitote-desk": "scripts/tren/lanzador"}


def argv_reproduccion(fallo, commit, origen="<resultado.json>", worktree="<worktree>"):
    if fallo.parte == "jale":
        return ["bash", LANZADOR_JALE, "auto", "<log>", fallo.check, commit, fallo.unidad]
    return argv_repetir_publico(fallo.parte, fallo.check, fallo.unidad, commit, origen, worktree)


def argv_repetir_publico(parte, check, unidad, commit, origen, worktree):
    """Plantilla de repetición con el contrato de Hasito; caja y mitote exigen evidencia y nombre."""
    args = ["--repetir", origen, "--sha", commit, "--worktree", worktree, "--veces", "2",
            "--unidad", check + "=" + unidad]
    if parte in LANZADOR_DE_PARTE:
        return ["bash", LANZADOR_DE_PARTE[parte], *args, "--evidencia", "<evidencia>", "--nombre", "<nombre>"]
    return ["bash", "scripts/mini/run.sh", *args]


def parte_publica(fallo):
    """Sólo caja y mitote viajan con su parte: los payloads guardados de Hasito y Jale no cambian."""
    return {"parte": fallo.parte} if fallo.parte in LANZADOR_DE_PARTE else {}


@dataclass(frozen=True)
class Completo:
    veredicto: str
    fallos: Tuple[Fallo, ...] = ()
    costo_s: float = 0
    restantes: Tuple[str, ...] = ()


@dataclass(frozen=True)
class Incompleto:
    codigo: int = 75
    reanudar: str = ""
    gastado_s: float = 0  # lo que corrieron sus intentos antes del corte


@dataclass(frozen=True)
class RechazoLanzador:
    evidencia: str
    detalle: str = "lanzador-rechazo"
    relanzable: bool = True


@dataclass(frozen=True)
class Intento:
    n: int
    veredicto: str
    firma: str
    duracion_s: float
    ensayo: str = ""
    huella_entorno: str = ""
    caso_ejecutado: bool = False


@dataclass(frozen=True)
class UnidadRepetida:
    check: str
    unidad: str
    parte: str
    definicion: str
    intentos: Tuple[Intento, ...]
    existe: bool = True


@dataclass(frozen=True)
class Repeticion:
    sha: str
    origen_sha: str
    base: str
    origen_sha256: str
    unidades: Tuple[UnidadRepetida, ...]
    comando: Tuple[str, ...] = ()


@dataclass(frozen=True)
class Reproduccion:
    id: str
    fallo: Fallo
    objetivo: str
    prs: Tuple[int, ...] = ()
    costo_s: float = 0


@dataclass(frozen=True)
class Evidencia:
    solicitud: Reproduccion
    resultado: Repeticion


def costo_atribucion(evidencias, en_paralelo=False, *, siguiente=None, heredadas=0):
    if heredadas:
        # Las heredadas de otro intento corrieron antes: no absorben una tanda nueva.
        evidencias = tuple(evidencias)
        return (costo_atribucion(evidencias[:heredadas], en_paralelo)
                + costo_atribucion(evidencias[heredadas:], en_paralelo, siguiente=siguiente))
    costos = [(e.solicitud, max(e.solicitud.costo_s,
        sum(i.duracion_s for u in e.resultado.unidades for i in u.intentos)))
        for e in evidencias]
    if siguiente is not None:
        costos.append((siguiente, siguiente.costo_s))
    if not en_paralelo:
        return sum(costo for _, costo in costos)
    tandas = {}
    for solicitud, costo in costos:
        grupo = len(solicitud.prs) if solicitud.objetivo == "subconjunto" else 0
        tandas[grupo] = max(tandas.get(grupo, 0), costo)
    return sum(tandas.values())


@dataclass(frozen=True)
class Causa:
    fallo: Fallo
    minimos: Tuple[Tuple[int, ...], ...]


ResultadoSuite = Union[Completo, Incompleto, RechazoLanzador]


@dataclass(frozen=True)
class Atribucion:
    minimos: Tuple[Tuple[int, ...], ...]


@dataclass(frozen=True)
class Congelado:
    B: str


@dataclass(frozen=True)
class Armado:
    candidato: Candidato


@dataclass(frozen=True)
class EsperandoCI:
    candidato: Candidato
    desde: Optional[float] = None
    solicitud: int = 0
    suite_solicitada: bool = False


@dataclass(frozen=True)
class ResultadoCI:
    estado: str
    rojos: Tuple[str, ...] = ()
    ilegible: bool = False
    infraestructura: bool = False


@dataclass(frozen=True)
class Corriendo:
    candidato: Candidato
    suite: str
    ci: str = "verde"
    reanudaciones: int = 0
    esperar_hasta: Optional[float] = None
    reanudar: str = ""
    reintentos_lanzador: int = 0
    reenganches: int = 0
    registro_reenganche: str = ""
    registro_absuelto: str = ""


@dataclass(frozen=True)
class Certificado:
    C: str
    arbol: str
    suite: str
    ci: str
    # Defaults keep snapshots/events written by U1 readable.
    B: str = ""
    ci_pendiente_desde: Optional[float] = None
    ci_ilegible_desde: Optional[float] = None


@dataclass(frozen=True)
class Diagnosticando:
    candidato: Candidato
    fallos: Tuple[Fallo, ...]
    suite: str = ""
    ci: str = "verde"
    presupuesto_s: float = 0
    evidencias: Tuple[Evidencia, ...] = ()
    pendiente: Optional[Reproduccion] = None
    subconjunto: Optional[Candidato] = None
    reanudaciones: int = 0
    esperar_hasta: Optional[float] = None
    reanudar: str = ""
    costo_infra_s: float = 0
    restantes: Tuple[str, ...] = ()
    reintentos_lanzador: int = 0
    reenganches: int = 0
    registro_reenganche: str = ""
    registro_absuelto: str = ""
    origen_sha256: str = ""
    # Lote apartado cuyo diagnóstico retoma esta continuación (SEN-9726).
    continua: Optional[str] = None
    heredadas: int = 0  # prefijo de evidencias que otro intento ya pagó


@dataclass(frozen=True)
class Promoviendo:
    certificado: Certificado
    intentos: int = 1
    # EnBase ya recibido; la admisión puede diferir el siguiente intento.
    reintento_pendiente: bool = False
    reintento_autorizado: bool = False
    # Pendientes de descartar que nuestro envío cerrase el PR.
    caducidades: Tuple[Tuple[str, Rechazado], ...] = ()


@dataclass(frozen=True)
class Expediente:
    tren: "Tren"
    entradas: Tuple[Entrada, ...]
    pausa: Pausa
    sha256: str
    detectado: float
    inconcluso: float
    politica: str
    identidad_politica: str
    conjunto: str = ""
    oferta: str = "desconocida"
    reingreso: str = "resolver-todos-los-fallos-y-revalidar-en-base-vigente"


@dataclass(frozen=True)
class Terminal:
    resultado: str
    expediente: Optional[Expediente] = None


Fase = Union[Congelado, Armado, EsperandoCI, Corriendo, Certificado,
             Diagnosticando, Promoviendo, Terminal]


@dataclass(frozen=True)
class Tren:
    id: str
    recibos: Tuple[str, ...]
    fase: Fase
    relanzamientos_automaticos: int = 0
    # Ancla del progreso del lote. Conserva el nombre del snapshot de esquema 1.
    fase_desde: Optional[float] = None
    ancla_margen_ci: Optional[float] = None
    infraestructura_en_fase: bool = False


@dataclass(frozen=True)
class Estado:
    repo: str
    entradas: Tuple[Entrada, ...] = ()
    trenes: Tuple[Tren, ...] = ()
    pausa: Optional[Pausa] = None
    costo_suite_sana_s: float = 0
    relegaciones_sin_atribucion: Tuple[Tuple[int, int], ...] = ()
    hueco: Optional[Hueco] = None
    tren_pausa: Optional[str] = None
    pausa_diferida: Optional[Pausa] = None
    aparicion: Optional[Tuple[str, int]] = None
    # Transitorio: Ledger.estado lo fija con la opción recuperar_main del repo.
    # No se guarda; apagado, el reductor se comporta como main.
    recuperar_main: bool = field(default=False, compare=False, repr=False)

    def promocion_retenida(self, ahora):
        return self.hueco is not None and ahora < self.hueco.hasta


NACEN_EN_PAUSA = frozenset({"jale", "mitote"})


def inicial(repo):
    return Estado(repo, pausa=Pausa("etapa-1")
                  if repo.rsplit("/", 1)[-1].lower() in NACEN_EN_PAUSA else None)


@dataclass(frozen=True)
class VistaPR:
    pr: int
    head: str
    base: str = "main"
    abierto: bool = True
    apto: bool = False
    hallazgos: Optional[int] = None
    dirigida: bool = False
    ci: str = "pendiente"
    conflicto: Optional[bool] = None
    sensible: bool = False
    alto_riesgo: bool = False
    verificado: bool = False
    autorizado: bool = False
    completa: bool = True
    # A bound view cannot be reused for a new delivery of the same PR.
    recibo: str = ""
    # Sólo la sombra interpreta un merge externo; default compatible con U1.
    mergeado: bool = False
    ventana: Optional[VentanaAutorizada] = None
    sensible_en_lote: bool = False
    alto_riesgo_en_lote: bool = False
    dependencias: Optional[Tuple[Tuple[int, str], ...]] = None
    base_dependencias: str = ""
    apto_en_otra_base: bool = False

    @property
    def requiere_solo(self):
        return ((self.alto_riesgo and not self.alto_riesgo_en_lote)
                or (self.sensible and not self.sensible_en_lote))


@dataclass(frozen=True)
class Observacion:
    ahora: float
    base: str
    prs: Tuple[VistaPR, ...]
    excluir_alto_riesgo: bool = True
    candidato: Optional[Candidato] = None
    ci_candidato: str = "pendiente"
    suite: Optional[str] = None
    conflicto_cadena: Optional[ConflictoCadena] = None
    main: Optional[Reconciliacion] = None
    tren_id: str = ""
    intento_promocion: int = 0
    rama_ocupada: Optional[RamaOcupada] = None
    resultado_suite: Optional[ResultadoSuite] = None
    suite_intento: int = 0
    repeticion: Optional[Union[Repeticion, Incompleto, RechazoLanzador]] = None
    reproduccion_id: str = ""
    costo_suite_sana_s: float = 0
    ci_recibo: str = "verde"
    decision: Optional[Decision] = None
    pausa_id: str = ""
    ci_rojos: Tuple[str, ...] = ()
    absoluciones_recientes: Tuple[Tuple[str, int], ...] = ()
    archivos_lote: Optional[Tuple[str, ...]] = None
    firma_distingue_fallo: bool = False
    repeticiones_en_paralelo: bool = False
    # El efecto iniciar-suite del tren activo ya empezó su IO en algún tick.
    suite_iniciada: bool = False
    # Ese IO empezó con la solicitud de CI vigente: su plazo ya no aplica.
    suite_de_ci_vigente: bool = False
    lectura_incierta: bool = False
    recibo_invalido: bool = False
    custodia: Tuple[str, ...] = ()
    independencia: Tuple[Tuple[str, Optional[bool]], ...] = ()
    base_independencia: str = ""
    origen_sha256: str = ""
    presupuesto_rojo: Optional[float] = None
    rechazos: Tuple[Tuple[str, Rechazado], ...] = ()
    # Rechazos de envío del lote, derivados del historial de la obligación.
    rechazos_push: Optional[int] = None
    # Lanzamiento de una continuación (SEN-9726): sólo lo pasa el tick con la
    # opción encendida, y reducir lo aplica en la rama sin tren activo.
    continuacion: Optional[object] = None

    @cached_property
    def rechazados(self):
        return dict(self.rechazos)

    @cached_property
    def acreditaciones(self):
        return dict(self.independencia)

    def independiente(self, recibo):
        return not self.custodia or (self.base_independencia == self.base and
                                     self.acreditaciones.get(recibo) is True)


@dataclass(frozen=True)
class Efecto:
    clave: str
    tipo: str
    datos: Tuple[str, ...]


def admision(vista, observacion):
    if not vista.abierto:
        return Rechazado(Motivo.CERRADO)
    if not isinstance(vista.base, str) or not vista.base.strip():
        return Retenido(Motivo.INCIERTO)
    if vista.base != "main":
        return Rechazado(Motivo.BASE)
    if not vista.completa:
        return Retenido(Motivo.INCIERTO)
    if not vista.apto:
        return Retenido(Motivo.APTO)
    if vista.hallazgos != 0:
        return Retenido(Motivo.HALLAZGOS)
    if not vista.dirigida:
        return Retenido(Motivo.DIRIGIDA)
    if vista.ci != "verde":
        return Retenido(Motivo.CI)
    if vista.conflicto is None:
        return Retenido(Motivo.INCIERTO)
    if vista.conflicto:
        return Retenido(Motivo.CONFLICTO)
    if vista.sensible and not vista.autorizado:
        return Retenido(Motivo.MERGE_READY)
    if vista.alto_riesgo and not vista.verificado:
        return Retenido(Motivo.VERIFICADO)
    # merge.md: Felix's per-head authorization admits high risk, even in the pilot.
    if vista.alto_riesgo and not vista.autorizado:
        return Retenido(Motivo.PILOTO if observacion.excluir_alto_riesgo
                        else Motivo.MERGE_READY)
    return Admitido()


# Terminales cuya evidencia sigue viva: ni se cancela su outbox ni se archiva.
# CONTINUADO es un APARTADO que cedió sus miembros a su continuación (SEN-9726).
RESULTADOS_CUSTODIA = frozenset({"APARTADO", "CONTINUADO"})


def apartados(estado):
    # Sólo APARTADO retiene miembros: un CONTINUADO no los tiene, y en la
    # custodia haría fallar la acreditación de independencia de todo el carril.
    return tuple(t for t in estado.trenes if isinstance(t.fase, Terminal)
                 and t.fase.resultado == "APARTADO")


def exigir_custodia(estado, observacion):
    ids = tuple(t.id for t in apartados(estado))
    if ids and ids != observacion.custodia:
        return replace(observacion, custodia=ids, independencia=())
    return observacion


def admision_entrada(entrada, vistas, observacion):
    """Misma regla para el reductor y la barrera previa al push."""
    if isinstance(entrada.admision, Rechazado):
        return entrada.admision
    entrega = entrada.entrega
    if entrega.recibo in observacion.rechazados:
        return observacion.rechazados[entrega.recibo]
    vista = vistas.get(entrega.recibo, vistas.get(str(entrega.pr)))
    if vista is None:
        return Retenido(Motivo.INCIERTO)
    if vista.head != entrega.head:
        return Rechazado(Motivo.HEAD)
    decision = admision(vista, observacion)
    if not isinstance(decision, Rechazado) and not observacion.independiente(entrega.recibo):
        return Retenido(Motivo.INCIERTO)
    return decision


def caducidades_promocion(estado, tren, observacion):
    """Sólo identidades de la entrega observada y motivos definitivos."""
    if observacion.tren_id != tren.id or observacion.ci_recibo != recibo_ci(tren):
        return ()
    vistas = {v.recibo: v for v in observacion.prs if v.recibo}
    rechazos = []
    for entrada in estado.entradas:
        entrega = entrada.entrega
        vista = vistas.get(entrega.recibo)
        if (entrega.recibo not in tren.recibos or entrada.tren != tren.id or
                not vista or vista.pr != entrega.pr or
                isinstance(entrada.admision, Rechazado)):
            continue
        # La relectura puede acreditar head, cierre o destino sin validar
        # los demás controles. La mera falta de controles sólo retiene.
        decision = admision_entrada(entrada, vistas, observacion)
        if isinstance(decision, Rechazado):
            rechazos.append((entrega.recibo, decision))
    return tuple(rechazos)


def cerrar_barrera(estado, tren, observacion, lectura, caducidades):
    """El rojo se decide con las marcas originales, aun si el recibo caduca."""
    cert = tren.fase.certificado
    if (lectura.B, lectura.C) != (cert.B, cert.C):
        return estado, ()
    if not isinstance(lectura, (EnBase, NoLlegado, EscritorExterno)):
        return aterrizaje(estado, tren, replace(observacion, main=lectura,
            tren_id=tren.id, intento_promocion=tren.fase.intentos))
    anterior = estado
    if lectura_ci(tren, observacion) == "rojo":
        estado, efectos, _ = avanzar_ci_promocion(estado, tren, observacion)
    else:
        estado, efectos = rearmar(estado, tren, temprano=True), ()
    if isinstance(lectura, EscritorExterno):
        estado = pausar_externo(estado, anterior, tren, Pausa("escritor-externo", main=lectura.main,
                                                    tren_externo=tren.id))
    return caducar(estado, tren, caducidades, efectos)


def pausar_externo(estado, anterior, tren, pausa):
    """Una pausa sin resolver se conserva y la del escritor espera detrás."""
    from juicios import pausa_resuelta
    if not anterior.recuperar_main:
        return replace(estado, pausa=pausa)
    if anterior.pausa and not pausa_resuelta(anterior, tren):
        return replace(estado, pausa=anterior.pausa, pausa_diferida=pausa, tren_pausa=tren.id)
    return replace(estado, pausa=pausa, tren_pausa=tren.id)


def caducar(estado, tren, caducidades, efectos):
    """Único cierre de caducidades por recibo: barrera, llegada o juicio."""
    if not caducidades:
        return estado, efectos
    rechazadas = []
    entradas = []
    for entrada in estado.entradas:
        recibo = entrada.entrega.recibo
        if recibo in tren.recibos and recibo in caducidades:
            entrada = replace(entrada, admision=caducidades[recibo], ci_ref_nueva=False)
            rechazadas.append(entrada)
            efectos += (Efecto(clave("caduca", recibo), "avisar-caducidad", (recibo,)),)
        entradas.append(entrada)
    return liberar_particiones(replace(estado, entradas=tuple(entradas)), rechazadas), efectos


LIMITE_PROMOCION = 3


def efecto_promover(tren_id, intentos):
    return Efecto(clave("promover", tren_id, intentos), "promover",
                  (tren_id, str(intentos)))


def efectos_status(tren, tipo):
    """Una señal durable por entrega y generación, sin IO ni comentario."""
    return tuple(Efecto(clave(tipo, tren.id, recibo), tipo, (tren.id, recibo))
                 for recibo in tren.recibos)


def pausar_previa(estado, motivo):
    return replace(estado, pausa=Pausa("infraestructura", detalle="pre-aterrizaje:" + motivo))


def aterrizaje(estado, tren, observacion):
    """Promover tras admisión; reconciliar antes, pues el PR puede estar cerrado."""
    fase = tren.fase
    efectos = ()
    if isinstance(fase, Certificado):
        if not fase.B:
            return replace(estado, pausa=Pausa("certificado-sin-base")), ()
        # Sin push todavía: un main que avanzó (p. ej. un merge por fuera en un
        # hueco) sólo rearma el lote, como base_vieja antes de la suite.
        if observacion.base and observacion.base != fase.B:
            return rearmar(estado, tren, temprano=True), ()
        if estado.promocion_retenida(observacion.ahora):
            return estado, ()
        fase = Promoviendo(fase)
        efectos = (efecto_promover(tren.id, fase.intentos),)
    else:
        cert = fase.certificado
        lectura = observacion.main
        # A delayed observation must not consume another attempt/train's result.
        if (observacion.tren_id != tren.id or
                observacion.intento_promocion != fase.intentos or
                lectura is None or (lectura.B, lectura.C) != (cert.B, cert.C)):
            return estado, ()
        if isinstance(lectura, Aterrizado) and lectura.arbol == cert.arbol:
            from juicios import pausa_resuelta
            if estado.recuperar_main and pausa_resuelta(estado, tren):
                estado = replace(estado, pausa=None, tren_pausa=None, aparicion=None)
            elif estado.recuperar_main and estado.pausa and estado.pausa.motivo not in ("manual", "etapa-1"):
                estado = replace(estado, tren_pausa=tren.id)
            fase = Terminal("ATERRIZADO")
            efectos = efectos_status(tren, "avisar-aterrizaje")
            miembros = tuple(e for e in estado.entradas if e.entrega.recibo in tren.recibos)
            aterrizados = {e.entrega.pr for e in miembros}
            estado = replace(estado, relegaciones_sin_atribucion=tuple(
                par for par in estado.relegaciones_sin_atribucion if par[0] not in aterrizados))
            estado = replace(estado, entradas=tuple(
                replace(e, rearme_ci=None, ci_ref_nueva=False) if e in miembros
                else e for e in estado.entradas))
            estado = cambiar_fase(estado, tren, fase)
            return liberar_particiones(estado, miembros), efectos
        elif isinstance(lectura, BloqueoPrevia):
            if lectura.ci and lectura.ci.estado == "verde":
                estado = cambiar_plazo_ci_promocion(estado, tren, None)
            return pausar_previa(estado, lectura.motivo), ()
        elif isinstance(lectura, EnBase):
            fase = replace(fase, reintento_pendiente=True)
        elif isinstance(lectura, NoLlegado):
            # Sin reutilizar C ni su certificado: otra generación sobre main.
            return rearmar(estado, tren, temprano=True), ()
        elif isinstance(lectura, EscritorExterno):
            return pausar_externo(rearmar(estado, tren), estado, tren,
                                  Pausa("escritor-externo", main=lectura.main)), ()
        else:
            return estado, ()
    return replace(estado, trenes=tuple(replace(t, fase=fase) if t.id == tren.id
                                       else t for t in estado.trenes)), efectos


def rearmar(estado, tren, temprano=False, rojo_ci=False):
    """Cierra el tren y devuelve sus miembros a la fila.

    Las fechas FIFO no cambian; el reductor congela el lote siguiente sobre main.
    """
    nueva_ref = bool(apartados(estado)) and isinstance(
        tren.fase, (EsperandoCI, Corriendo, Diagnosticando, Certificado, Promoviendo))
    if estado.recuperar_main and estado.pausa == Pausa("rama-tren-ocupada") and not estado.tren_pausa:
        estado = replace(estado, tren_pausa=tren.id)
    return replace(estado,
        trenes=tuple(replace(t, fase=Terminal("REARMAR")) if t.id == tren.id else t
                     for t in estado.trenes),
        entradas=tuple(replace(e, tren=None, rearmada=temprano or e.rearmada,
                               ci_ref_nueva=(e.ci_ref_nueva or nueva_ref)
                               and not isinstance(e.admision, Rechazado),
                               rearme_ci=tren.id if rojo_ci else e.rearme_ci)
                       if e.entrega.recibo in tren.recibos
                       else e for e in estado.entradas))


FASES_CON_PLAZO_DE_PROGRESO = (Congelado, Armado, EsperandoCI, Corriendo, Diagnosticando)


def registrar_atasco(tren, motivo, archivos):
    fase = tren.fase
    candidato = getattr(fase, "candidato", fase)
    if isinstance(fase, Diagnosticando) and fase.pendiente is not None:
        referencia = efecto_diagnostico(tren, fase).clave
    elif isinstance(fase, Corriendo) and (intento_suite(fase) or fase.reenganches):
        referencia = efecto_reanudar_suite(tren, fase).clave
    elif isinstance(fase, (Congelado, Armado)):
        referencia = clave("armar", tren.id)
    elif motivo in ("ci-sin-resultado", "pre-aterrizaje:ci-sin-resultado"):
        referencia = recibo_ci(tren)
    else:
        referencia = clave("suite", tren.id)
    ruta = getattr(fase, "suite", "")
    return Atasco(tren.id, candidato.B, getattr(candidato, "C", ""), motivo, referencia,
                  archivos or ((ruta,) if ruta else ()))


def aterrizaje_entre_atascos(trenes, entrada):
    aterrizo_otro = False
    recibo = entrada.entrega.recibo
    for anterior in reversed(trenes):
        if anterior.id == entrada.ultimo_atasco.lote:
            return aterrizo_otro
        if anterior.fase == Terminal("ATERRIZADO") and recibo not in anterior.recibos:
            aterrizo_otro = True
    return False


LECTURA_INCIERTA = "plazo-progreso:lectura-incierta"
LIMITE_RELEGACIONES_SIN_ATRIBUCION = 2


ATASCOS_ATRIBUIBLES = {"ci-sin-resultado", "pre-aterrizaje:ci-sin-resultado"} | {
    "plazo-progreso:" + fase.__name__ for fase in FASES_CON_PLAZO_DE_PROGRESO}


def vencimiento_atribuible(tren, motivo):
    """El plazo de CI mide pendiente legible; el de progreso exige una fase limpia."""
    fase = tren.fase
    if motivo == "pre-aterrizaje:ci-sin-resultado":
        return (isinstance(fase, Certificado) and fase.ci_pendiente_desde is not None
                and fase.ci_ilegible_desde is None)
    if tren.infraestructura_en_fase:
        return False
    if motivo == "ci-sin-resultado":
        return isinstance(fase, EsperandoCI) and fase.desde is not None
    return (isinstance(fase, FASES_CON_PLAZO_DE_PROGRESO)
            and motivo == "plazo-progreso:" + type(fase).__name__)


def relegar(estado, tren, motivo, archivos=()):
    fase = tren.fase
    if not isinstance(fase, (*FASES_CON_PLAZO_DE_PROGRESO, Certificado)):
        return estado, ()
    atasco = registrar_atasco(tren, motivo, archivos)
    if not atasco.B:
        return estado, ()
    miembros = [e for e in estado.entradas if e.entrega.recibo in tren.recibos
                and not isinstance(e.admision, Rechazado)]
    # Un snapshot anterior puede haber contado el fallo de un host como atasco.
    miembros = [replace(e, ultimo_atasco=None, relegaciones=0, solo_por_atasco=False)
                if e.ultimo_atasco and e.ultimo_atasco.motivo not in ATASCOS_ATRIBUIBLES else e
                for e in miembros]
    atribuible = vencimiento_atribuible(tren, motivo)
    reincidentes = {e.entrega.recibo for e in miembros if atribuible and e.ultimo_atasco is not None
                    and aterrizaje_entre_atascos(estado.trenes, e)}
    lotes_reincidentes = {e.ultimo_atasco.lote for e in miembros
                          if e.entrega.recibo in reincidentes}
    estado = replace(estado, pausa=None)
    if len(tren.recibos) == 1 and any(
            anterior.recibos == tren.recibos and anterior.id in lotes_reincidentes
            for anterior in estado.trenes):
        entrada, = miembros
        entrega = entrada.entrega
        payload = json.dumps({"lote": tren.id, "B": atasco.B, "C": atasco.C,
                              "pr": entrega.pr, "head": entrega.head, "fallos": [],
                              "motivo": "atasco-reincidente",
                              "atascos": datos((entrada.ultimo_atasco, atasco))}, sort_keys=True)
        efecto = Efecto(clave("devolver", tren.id, entrega.recibo), "devolver",
                        (tren.id, entrega.recibo, payload))
        return separar_devueltos(estado, tren, atasco.B, {entrega.pr}, (efecto,))

    pudo_probarse = isinstance(fase, (EsperandoCI, Corriendo, Diagnosticando, Certificado))
    efectos = []
    actualizadas = {}
    sin_aterrizaje = []
    cuentas = dict(estado.relegaciones_sin_atribucion)
    if not atribuible:
        for pr in {e.entrega.pr for e in miembros}:
            cuentas[pr] = cuentas.get(pr, 0) + 1
        estado = replace(estado, relegaciones_sin_atribucion=tuple(sorted(cuentas.items())))
    for entrada in miembros:
        recibo = entrada.entrega.recibo
        cuenta = atribuible and (entrada.ultimo_atasco is None or recibo in reincidentes)
        if atribuible and not cuenta:
            sin_aterrizaje.append(entrada.entrega.pr)
        actualizadas[recibo] = replace(entrada, tren=None, relegada_en_base=atasco.B,
            ci_ref_nueva=entrada.ci_ref_nueva or pudo_probarse,
            relegaciones=entrada.relegaciones + cuenta,
            ultimo_atasco=atasco if atribuible else entrada.ultimo_atasco,
            solo_por_atasco=entrada.solo_por_atasco or recibo in reincidentes)
        aviso = datos(atasco)
        if cuentas.get(entrada.entrega.pr, 0) >= LIMITE_RELEGACIONES_SIN_ATRIBUCION:
            actualizadas[recibo] = replace(actualizadas[recibo], admision=Retenido(Motivo.INFRAESTRUCTURA))
            aviso["requiere_juicio"] = True
        efectos.append(Efecto(clave("avisar-relegacion", tren.id, recibo), "avisar-relegacion",
                              (tren.id, recibo, json.dumps(aviso, sort_keys=True))))
    actualizadas.update((e.entrega.recibo, replace(e, tren=None)) for e in estado.entradas
                         if e.entrega.recibo in tren.recibos and isinstance(e.admision, Rechazado))
    entradas = tuple(actualizadas.get(e.entrega.recibo, e) for e in estado.entradas)
    estado = cambiar_fase(replace(estado, entradas=entradas), tren, Terminal("RELEGADO"))
    detalle = {"tren": tren.id, "B": atasco.B, "C": atasco.C, "motivo": motivo,
               "referencia": atasco.referencia, "archivos": atasco.archivos,
               "prs": [e.entrega.pr for e in miembros]}
    efectos.append(Efecto(clave("lote-relegado", tren.id), "lote-relegado",
                          (tren.id, json.dumps(detalle, sort_keys=True))))
    if sin_aterrizaje:
        detalle["prs"] = sin_aterrizaje
        efectos.append(Efecto(clave("atasco-sin-aterrizaje", tren.id), "atasco-sin-aterrizaje",
                              (tren.id, json.dumps(detalle, sort_keys=True))))
    return estado, tuple(efectos)


def sin_acreditacion(tren, observacion):
    """Una declaración renovada para main no cubre el trabajo de la B anterior."""
    if not observacion.custodia:
        return False
    candidato = getattr(tren.fase, "candidato", None)
    return ((candidato is not None and candidato.B != observacion.base)
            or any(not observacion.independiente(r) for r in tren.recibos))


def base_vieja(fase, observacion):
    """main ya no es la B de un tren cuya suite aún no empezó.

    Una suite iniciada puede tener coordinadores vivos aunque la fase siga en
    EsperandoCI; cerrar el tren los dejaría sin dueño.
    """
    if isinstance(fase, Congelado):
        base = fase.B
    elif isinstance(fase, Armado) or (isinstance(fase, EsperandoCI) and
                                      not observacion.suite_iniciada):
        base = fase.candidato.B
    else:
        return False
    return bool(observacion.base) and observacion.base != base


ESPERAS_SUITE = (300, 900, 3600)


def cambiar_fase(estado, tren, fase):
    return replace(estado, trenes=tuple(replace(t, fase=fase) if t.id == tren.id else t
                                       for t in estado.trenes))


def actualizar_tren(estado, tren):
    return replace(estado, trenes=tuple(tren if t.id == tren.id else t for t in estado.trenes))


def rama_ci(tren):
    """Otra solicitud manual publica otra ref sin modificar el C probado."""
    solicitud = getattr(tren.fase, "solicitud", 0)
    return tren.id + ("-ci-" + str(solicitud) if solicitud else "")


def recibo_ci(tren):
    """Identidad durable de C y, al reanudar, de la solicitud publicada."""
    cert = certificado_de(tren.fase)
    if cert is not None:
        inicial = "github:" + cert.C
        prefijo = inicial + ":tren/" + tren.id + "-ci-"
        numero = cert.ci[len(prefijo):] if cert.ci.startswith(prefijo) else ""
        return cert.ci if numero.isascii() and numero.isdigit() and numero[0] != "0" else inicial
    return "github:" + tren.fase.candidato.C + (
        ":tren/" + rama_ci(tren) if tren.fase.solicitud else "")


def certificado_de(fase):
    if isinstance(fase, Promoviendo):
        return fase.certificado
    return fase if isinstance(fase, Certificado) else None


def cambiar_plazo_ci_promocion(estado, tren, desde, ilegible=None):
    cert = replace(certificado_de(tren.fase), ci_pendiente_desde=desde, ci_ilegible_desde=ilegible)
    fase = replace(tren.fase, certificado=cert) if isinstance(tren.fase, Promoviendo) else cert
    return cambiar_fase(estado, tren, fase)


def solo_por_vista(vista):
    return bool(vista and (vista.requiere_solo or vista.ventana is not None))


def liberar_particiones(estado, resueltas):
    particiones = {e.particion for e in resueltas if e.particion is not None}
    if not particiones:
        return estado
    terminales = {t.id for t in estado.trenes if isinstance(t.fase, Terminal)}
    return replace(estado, entradas=tuple(
        replace(e, partida=False, particion=None, rearmada=True)
        if e.particion in particiones and e.tren not in terminales and e.terminal is None
        and not isinstance(e.admision, Rechazado) else e
        for e in estado.entradas))


SALIDAS_CI = {"verde": "suite", "rojo": "separar-o-devolver", "pendiente": "esperar",
              "ilegible": "releer"}
PLAZO_CI = 3600
COSTO_SUITE_SIN_MEDICION_S = 300


def lectura_ci(tren, observacion):
    if (not isinstance(tren.fase, (EsperandoCI, Certificado, Promoviendo)) or
            observacion.tren_id != tren.id or observacion.ci_recibo != recibo_ci(tren)):
        return "pendiente"
    if observacion.ci_candidato == "rojo" and not (
            isinstance(observacion.ci_rojos, (tuple, list)) and observacion.ci_rojos and
            all(isinstance(n, str) and n.strip() for n in observacion.ci_rojos)):
        return "pendiente"
    return observacion.ci_candidato


def cerrar_por_ci_rojo(estado, tren, B, C, rojos, *, anteriores=None):
    # Si el juicio aún está pendiente, conservar su destinatario incluso
    # al compactar. Reanudar no podrá crear otra CI de este tren terminal.
    if estado.recuperar_main and estado.pausa and estado.pausa.motivo not in ("manual", "etapa-1"):
        from juicios import tren_pausado
        if tren_pausado(estado) == tren:
            estado = replace(estado, tren_pausa=tren.id)
    # El primer rojo puede ser de infraestructura: también un lote de un solo
    # PR rearma una vez antes de devolverlo.
    # Una caducidad simultánea puede haber retirado la marca de reincidencia.
    entradas = anteriores if anteriores is not None and estado.recuperar_main else estado.entradas
    if not any(e.rearme_ci for e in entradas if e.entrega.recibo in tren.recibos):
        return rearmar(estado, tren, temprano=True, rojo_ci=True), ()
    if len(tren.recibos) > 1:
        estado = cambiar_fase(estado, tren, Terminal("PARTIDO"))
        return replace(estado, entradas=tuple(
            replace(e, tren=None, solo=True, partida=True, particion=tren.id)
            if e.entrega.recibo in tren.recibos else e for e in estado.entradas)), ()
    entrada = next(e for e in estado.entradas if e.entrega.recibo == tren.recibos[0])
    entrega = entrada.entrega
    payload = json.dumps({"lote": tren.id, "B": B, "C": C,
        "pr": entrega.pr, "head": entrega.head, "fallos": [], "ci_rojos": rojos}, sort_keys=True)
    efecto = Efecto(clave("devolver", tren.id, entrega.recibo), "devolver",
                    (tren.id, entrega.recibo, payload))
    estado = cambiar_fase(estado, tren, Terminal("DEVUELTO"))
    estado = replace(estado, entradas=tuple(
        replace(e, terminal=Terminal("DEVUELTO"), rearme_ci=None, ci_ref_nueva=False)
        if e == entrada else e
        for e in estado.entradas))
    return liberar_particiones(estado, (entrada,)), (efecto,)


def avanzar_ci_promocion(estado, tren, observacion):
    cert = certificado_de(tren.fase)
    lectura = lectura_ci(tren, observacion)
    desde = cert.ci_pendiente_desde
    if lectura == "verde":
        if desde is not None:
            estado = cambiar_plazo_ci_promocion(estado, tren, None)
        return estado, (), True
    if lectura in ("ilegible", "infraestructura"):
        if desde is not None and cert.ci_ilegible_desde is None:
            estado = cambiar_plazo_ci_promocion(estado, tren, desde, observacion.ahora)
        return estado, (), False
    if lectura == "rojo":
        nuevo, efectos = cerrar_por_ci_rojo(estado, tren, cert.B, cert.C, observacion.ci_rojos)
        return nuevo, efectos, False
    if desde is None:
        desde = observacion.ahora
    elif cert.ci_ilegible_desde is not None:
        desde += max(0, observacion.ahora - cert.ci_ilegible_desde)
    if desde != cert.ci_pendiente_desde or cert.ci_ilegible_desde is not None:
        estado = cambiar_plazo_ci_promocion(estado, tren, desde)
    if plazo_ci_vencido(desde, observacion.ahora):
        estado = replace(estado, pausa=Pausa("infraestructura",
                                            detalle="pre-aterrizaje:ci-sin-resultado"))
    return estado, (), False


def avanzar_ci(estado, tren, observacion):
    """Salida pura de EsperandoCI; el rojo exige identidad de tren y C."""
    fase = tren.fase
    lectura = lectura_ci(tren, observacion)
    if lectura == "ilegible":
        return esperar_lectura(estado, tren, observacion)
    if fase.desde is None:
        fase = replace(fase, desde=observacion.ahora)
        estado = cambiar_fase(estado, tren, fase)
    salida = SALIDAS_CI.get(lectura, "esperar")
    if salida == "separar-o-devolver":
        return cerrar_por_ci_rojo(estado, tren, fase.candidato.B, fase.candidato.C, observacion.ci_rojos)
    if (salida == "esperar" and not observacion.suite_de_ci_vigente and
            plazo_ci_vencido(fase.desde, observacion.ahora)):
        return replace(estado, pausa=Pausa("infraestructura", detalle="ci-sin-resultado")), ()
    return estado, ()


def plazo_ci_vencido(desde, ahora):
    return desde is not None and ahora - desde >= PLAZO_CI


def intento_suite(fase):
    """Identidad del registro; los rechazos no gastan reanudaciones de 75."""
    return fase.reanudaciones + fase.reintentos_lanzador


def efecto_reanudar_suite(tren, fase):
    intento = intento_suite(fase)
    return efecto_corrida("reanudar-suite", (tren.id,), intento, fase)


def efecto_corrida(tipo, datos, intento, fase):
    partes = (tipo, *datos, intento)
    datos = (*datos, str(intento))
    if fase.reenganches:
        partes += (fase.reenganches,)
        datos += (str(fase.reenganches), fase.registro_reenganche)
    return Efecto(clave(*partes), tipo, datos)


def pausar_lanzador(estado, resultado):
    archivos = (resultado.evidencia,)
    if resultado.detalle == "salida-sin-recibo":
        pausa = Pausa("infraestructura", detalle="salida-sin-recibo", archivos=archivos)
    elif resultado.detalle == "corrida-interrumpida":
        pausa = Pausa("infraestructura", detalle="corrida-interrumpida", archivos=archivos)
    elif resultado.detalle == "recibo-malformado":
        pausa = Pausa("infraestructura", detalle="recibo-malformado", archivos=archivos)
    elif resultado.detalle == "cobertura-parcial-boat":
        pausa = Pausa("infraestructura", detalle="cobertura-parcial-boat", archivos=archivos)
    elif resultado.detalle == "suite-cancelada":
        pausa = Pausa("infraestructura", detalle="suite-cancelada", archivos=archivos)
    elif resultado.detalle == "recibo-malformado":
        pausa = Pausa("infraestructura", detalle="recibo-malformado", archivos=archivos)
    else:
        pausa = Pausa("infraestructura", detalle="lanzador-rechazo", archivos=archivos)
    return replace(estado, pausa=pausa), ()


LIMITE_RELANZAMIENTOS_AUTOMATICOS = 2
RECHAZOS_RELANZABLES = ("salida-sin-recibo", "corrida-interrumpida", "cobertura-parcial-boat")
RECHAZOS_RELEGABLES = (*RECHAZOS_RELANZABLES, "lanzador-rechazo")


def nuevo_intento_lanzador(fase, registro_absuelto=""):
    return replace(fase, reintentos_lanzador=fase.reintentos_lanzador + 1,
                   reenganches=0, registro_reenganche="", registro_absuelto=registro_absuelto)


def reenganchar_lanzador(fase, evidencia):
    return replace(fase, reenganches=fase.reenganches + 1, registro_reenganche=evidencia,
                   registro_absuelto="")


def puede_reenganchar(tren, resultado):
    return (isinstance(resultado, RechazoLanzador) and resultado.relanzable and
            resultado.detalle == "salida-sin-recibo" and
            tren.relanzamientos_automaticos < LIMITE_RELANZAMIENTOS_AUTOMATICOS)


def resolver_rechazo_lanzador(estado, tren, fase, resultado, despachar, al_vencer):
    if al_vencer or not puede_reenganchar(tren, resultado):
        estado, efectos = pausar_lanzador(estado, resultado)
        if resultado.detalle != "recibo-malformado" and (
                not resultado.relanzable or resultado.detalle not in RECHAZOS_RELEGABLES):
            estado = replace(estado, pausa=replace(estado.pausa, relegable=False))
        return estado, efectos
    if not despachar:
        return estado, ()
    numero = tren.relanzamientos_automaticos + 1
    fase = reenganchar_lanzador(fase, resultado.evidencia)
    nuevo = replace(tren, fase=fase, relanzamientos_automaticos=numero)
    estado = replace(estado, trenes=tuple(nuevo if t.id == tren.id else t for t in estado.trenes))
    registro = Efecto(clave("relanzar-automaticamente", tren.id, numero),
        "registrar-relanzamiento-automatico",
        (tren.id, str(numero), str(LIMITE_RELANZAMIENTOS_AUTOMATICOS),
         resultado.detalle, resultado.evidencia))
    efecto = (efecto_reanudar_suite(tren, fase) if isinstance(fase, Corriendo)
              else efecto_diagnostico(tren, fase))
    return estado, (registro, efecto)


def efecto_diagnostico(tren, fase):
    solicitud = fase.pendiente
    tipo = ("armar-subconjunto" if solicitud.objetivo == "subconjunto" and
            fase.subconjunto is None else "repetir")
    return efecto_corrida(tipo, (tren.id, solicitud.id), intento_suite(fase), fase)


def esperar_infraestructura(estado, tren, fase, resultado, ahora):
    if resultado.codigo != 75 or not resultado.reanudar:
        return replace(estado, pausa=Pausa("necesita-juicio", detalle="incompleto-invalido")), ()
    fase = replace(fase, reanudar=resultado.reanudar, registro_absuelto="")
    if isinstance(fase, Diagnosticando):
        # Reanudar cobra la reserva; aquí se cobra lo que el intento cortado gastó por encima.
        exceso = max(0, resultado.gastado_s - fase.pendiente.costo_s)
        fase = replace(fase, costo_infra_s=fase.costo_infra_s + exceso)
    if fase.reanudaciones >= len(ESPERAS_SUITE):
        estado = cambiar_fase(estado, tren, fase)
        return replace(estado, pausa=Pausa("infraestructura", detalle="tres-reanudaciones-agotadas")), ()
    fase = replace(fase, esperar_hasta=ahora + ESPERAS_SUITE[fase.reanudaciones])
    return cambiar_fase(estado, tren, fase), ()


def devolver_atribuidos(estado, tren, fase, causas):
    """Un efecto por entrega; todos los fallos conservan sus conjuntos causales."""
    import shlex
    culpables = {pr for causa in causas for grupo in causa.minimos for pr in grupo}
    entradas = {e.entrega.recibo: e for e in estado.entradas}
    efectos = []
    for recibo in tren.recibos:
        entrega = entradas[recibo].entrega
        if entrega.pr not in culpables:
            continue
        detalles = []
        for causa in causas:
            for grupo in causa.minimos:
                if entrega.pr not in grupo:
                    continue
                f = causa.fallo
                # Plantilla dirigida: el SHA/árbol causal se resuelve en el
                # expediente de armar-subconjunto. No incorpora una shell.
                solicitud = Reproduccion(clave("reproduccion", (f.parte, f.check, f.unidad),
                                               "subconjunto", grupo), f, "subconjunto", grupo)
                evidencia = next((e for e in fase.evidencias if e.solicitud.id == solicitud.id), None)
                if evidencia is None:
                    evidencia = next(e for e in fase.evidencias if
                        e.solicitud.objetivo == "C" and e.solicitud.fallo.unidad == f.unidad
                        and e.solicitud.fallo.check == f.check and e.solicitud.fallo.parte == f.parte)
                commit = evidencia.resultado.sha
                comando = shlex.join(evidencia.resultado.comando or argv_reproduccion(
                    f, commit, fase.suite, "<worktree-desacoplado-en-" + commit + ">"))
                detalles.append({"unidad": f.unidad, "check": f.check, "firma": f.firma,
                                 "conjunto_causal": grupo, "comando": comando, **parte_publica(f)})
        payload = json.dumps({"lote": tren.id, "B": fase.candidato.B, "C": fase.candidato.C,
                              "pr": entrega.pr, "head": entrega.head, "fallos": detalles}, sort_keys=True)
        efectos.append(Efecto(clave("devolver", tren.id, recibo), "devolver", (tren.id, recibo, payload)))
    return separar_devueltos(estado, tren, fase.candidato.B, culpables, efectos)


def separar_devueltos(estado, tren, base, culpables, efectos, *, reagrupar=True):
    """D5 compartido por atribución automática y expulsión por juicio."""
    efectos = list(efectos)
    entradas = {e.entrega.recibo: e for e in estado.entradas}
    sobrevivientes = tuple(r for r in tren.recibos if entradas[r].entrega.pr not in culpables
                           and not isinstance(entradas[r].admision, Rechazado))
    estado = cambiar_fase(estado, tren, Terminal("DEVUELTO"))
    nuevo_id = clave("sobrevivientes", tren.id, sobrevivientes) if reagrupar else None
    estado = replace(estado, entradas=tuple(
        replace(e, terminal=Terminal("DEVUELTO"), rearme_ci=None, ci_ref_nueva=False)
        if e.entrega.recibo in tren.recibos and
        e.entrega.pr in culpables else replace(e, tren=nuevo_id) if
        e.entrega.recibo in sobrevivientes else e for e in estado.entradas))
    if sobrevivientes and reagrupar:
        nuevo = Tren(nuevo_id, sobrevivientes, Congelado(base))
        estado = programar_armado(estado, nuevo, efectos)
    devueltos = (entradas[r] for r in tren.recibos if entradas[r].entrega.pr in culpables)
    return liberar_particiones(estado, devueltos), tuple(efectos)


def aviso_head_cambiado(tren, entrada):
    """Aviso sin status: no es un fallo del PR. El efecto deja la salida en el ledger."""
    evidencia = getattr(tren.fase, "candidato", tren.fase)
    entrega = entrada.entrega
    payload = json.dumps({"lote": tren.id, "B": getattr(evidencia, "B", ""),
                          "C": getattr(evidencia, "C", ""), "pr": entrega.pr,
                          "head": entrega.head, "motivo": "head-cambiado-en-vuelo"}, sort_keys=True)
    tipo = "avisar-head-cambiado"
    return Efecto(clave(tipo, tren.id, entrega.recibo), tipo, (tren.id, entrega.recibo, payload))


def expulsar_head_cambiado(estado, tren, efectos):
    """El `expulsar` de head-cambiado-en-tren sin pausa ni juicio.

    En Promoviendo el push pudo empezar o cerrar el PR: ahí sigue la pausa.
    """
    rechazados = [e for e in estado.entradas if e.entrega.recibo in tren.recibos
                  and isinstance(e.admision, Rechazado)]
    base = getattr(getattr(tren.fase, "candidato", tren.fase), "B", "")
    if (isinstance(tren.fase, Promoviendo) or not base or
            any(e.admision != Rechazado(Motivo.HEAD) for e in rechazados)):
        return replace(estado, pausa=Pausa("head-cambiado-en-tren")), tuple(efectos)
    return separar_devueltos(replace(estado, pausa=None), tren, base,
                             {e.entrega.pr for e in rechazados}, efectos)


def programar_armado(estado, tren, efectos):
    efectos.append(Efecto(clave("armar", tren.id), "armar-candidato", (tren.id,)))
    efectos.extend(efectos_status(tren, "avisar-en-tren"))
    return replace(estado, trenes=estado.trenes + (tren,))


def aviso_conflicto_main(entrega):
    tipo = "avisar-conflicto-main"
    return Efecto(clave(tipo, entrega.recibo), tipo, (entrega.recibo,))


def aplazar_conflicto(estado, tren, conflicto, efectos):
    por_recibo = {e.entrega.recibo: e for e in estado.entradas}
    corte = next((i for i, r in enumerate(tren.recibos)
                  if por_recibo[r].entrega.pr == conflicto.pr), None)
    if corte is None:
        return replace(estado, pausa=Pausa("candidato-no-corresponde")), tuple(efectos)
    anteriores, recibo = tren.recibos[:corte], tren.recibos[corte]
    entrada = por_recibo[recibo]
    base = tren.fase.B
    payload = json.dumps({"lote": tren.id, "pr": conflicto.pr, "archivos": conflicto.archivos,
                          "anteriores": [por_recibo[r].entrega.pr for r in anteriores]})
    tipo = "avisar-conflicto-en-cadena"
    efectos.append(Efecto(clave(tipo, tren.id), tipo, (tren.id, recibo, payload)))
    if not entrada.aplazada_en_base and entrada.admision == Retenido(Motivo.CONFLICTO):
        efectos.append(aviso_conflicto_main(entrada.entrega))
    sobrevivientes = tuple(r for r in anteriores
                           if not isinstance(por_recibo[r].admision, Rechazado))
    nuevo = Tren(clave("sobrevivientes", tren.id, sobrevivientes), sobrevivientes, Congelado(base))
    estado = cambiar_fase(estado, tren, Terminal("REARMAR"))
    estado = replace(estado, entradas=tuple(
        replace(e, tren=nuevo.id) if e.entrega.recibo in sobrevivientes else
        # Contra main (sin prefijo) espera otra base; con prefijo acumula los de esta base.
        replace(e, tren=None, rearmada=True, aplazada_en_base=base, prefijo_en_conflicto=tuple(
            dict.fromkeys((e.prefijo_en_conflicto if e.aplazada_en_base == base else ()) + anteriores))
            if anteriores else ())
        if e.entrega.recibo == recibo else
        replace(e, tren=None, rearmada=True)
        if e.entrega.recibo in tren.recibos else e for e in estado.entradas))
    if sobrevivientes:
        estado = programar_armado(estado, nuevo, efectos)
    return estado, tuple(efectos)


def archivos_acreditados(fase, observacion):
    archivos = observacion.archivos_lote
    if archivos is None:
        return False
    vigentes = {(v.pr, v.head) for v in observacion.prs
                if v.completa and v.abierto and v.base == "main"}
    if any((pr, head) not in vigentes for pr, head, _ in fase.candidato.eslabones):
        return False
    # Una unidad puede incluir el nodo del caso y usar una ruta relativa al paquete.
    rutas = (f.unidad.split("::", 1)[0] for f in fase.fallos)
    return not any(archivo == ruta or archivo.endswith("/" + ruta)
                   for ruta in rutas for archivo in archivos)


def registrar_absoluciones(repo, tren, candidato, absoluciones):
    for absolucion in absoluciones:
        fallo = absolucion.fallo
        payload = json.dumps({
            "repo": repo, "tren": tren.id, "B": candidato.B, "C": candidato.C,
            "unidad": fallo.unidad, "firma": fallo.firma, "caso": absolucion.caso,
            "intentos_C": absolucion.intentos_C, "intentos_B": absolucion.intentos_B,
        }, sort_keys=True)
        yield Efecto(clave("registrar-absolucion", tren.id, fallo.parte, fallo.check, fallo.unidad),
                     "registrar-absolucion", (tren.id, payload))


def avanzar_suite(estado, tren, observacion, despachar=True, *, al_vencer=False):
    """Incorpora resultados ligados al intento antes de requerir readmisión."""
    from atribucion import planificar
    fase = tren.fase
    ligada = observacion.tren_id == tren.id
    en_paralelo = observacion.repeticiones_en_paralelo
    if isinstance(fase, Corriendo):
        resultado = observacion.resultado_suite if (ligada and
            observacion.suite_intento == intento_suite(fase) and
            (observacion.suite == fase.suite or
             (intento_suite(fase) or fase.reenganches) and observacion.suite)) else None
        if resultado is not None and fase.esperar_hasta is None:
            fase = replace(fase, suite=observacion.suite)
            if isinstance(resultado, RechazoLanzador):
                return resolver_rechazo_lanzador(estado, tren, fase, resultado, despachar, al_vencer)
            if isinstance(resultado, Incompleto):
                return esperar_infraestructura(estado, tren, fase, resultado, observacion.ahora)
            if not isinstance(resultado, Completo):
                return replace(estado, pausa=Pausa("necesita-juicio", detalle="resultado-desconocido")), ()
            if resultado.veredicto in ("verde", "verde-contra-base"):
                if any(f.clase != "también-base" for f in resultado.fallos):
                    return replace(estado, pausa=Pausa("necesita-juicio", detalle="verde-incoherente")), ()
                c = fase.candidato
                cert = Certificado(c.C, c.arbol, fase.suite, fase.ci, c.B)
                nuevo = cambiar_fase(estado, tren, cert)
                if resultado.veredicto == "verde" and resultado.costo_s > 0:
                    nuevo = replace(nuevo, costo_suite_sana_s=resultado.costo_s)
                return nuevo, ()
            if resultado.veredicto != "rojo" or not resultado.fallos:
                return replace(estado, pausa=Pausa("necesita-juicio", detalle="resultado-desconocido")), ()
            costo_sano = observacion.costo_suite_sana_s or estado.costo_suite_sana_s
            presupuesto = observacion.presupuesto_rojo
            if presupuesto is None:
                presupuesto = min(3600, 0.5 * costo_sano)
            fase = Diagnosticando(fase.candidato, resultado.fallos, fase.suite, fase.ci,
                                   presupuesto, restantes=resultado.restantes,
                                   origen_sha256=observacion.origen_sha256)
            estado = cambiar_fase(estado, tren, fase)
        elif fase.esperar_hasta is not None:
            if observacion.ahora < fase.esperar_hasta or not despachar:
                return estado, ()
            fase = replace(fase, esperar_hasta=None, reanudaciones=fase.reanudaciones + 1,
                           reenganches=0, registro_reenganche="")
            estado = cambiar_fase(estado, tren, fase)
        if isinstance(fase, Corriendo):
            if (intento_suite(fase) or fase.reenganches) and fase.esperar_hasta is None and despachar:
                efecto = efecto_reanudar_suite(tren, fase)
                return estado, (efecto,)
            return estado, ()
    if fase.pendiente:
        s = fase.pendiente
        ligada = ligada and observacion.reproduccion_id == s.id
        if ligada and observacion.candidato and fase.subconjunto is None and s.objetivo == "subconjunto":
            c = observacion.candidato
            esperados = tuple((pr, head) for pr, head, _ in fase.candidato.eslabones if pr in s.prs)
            if c.B != fase.candidato.B or tuple((pr, head) for pr, head, _ in c.eslabones) != esperados:
                return replace(estado, pausa=Pausa("necesita-juicio", detalle="subconjunto-no-corresponde")), ()
            fase = replace(fase, subconjunto=c)
        if ligada and observacion.conflicto_cadena:
            return replace(estado, pausa=Pausa("necesita-juicio", detalle="conflicto-en-subconjunto")), ()
        resultado = observacion.repeticion if ligada and observacion.suite_intento == intento_suite(fase) else None
        if resultado is not None and fase.esperar_hasta is None:
            if isinstance(resultado, RechazoLanzador):
                return resolver_rechazo_lanzador(estado, tren, fase, resultado, despachar, al_vencer)
            if isinstance(resultado, Incompleto):
                return esperar_infraestructura(estado, tren, fase, resultado, observacion.ahora)
            commit = (fase.candidato.C if s.objetivo == "C" else fase.candidato.B if
                      s.objetivo == "B" else fase.subconjunto.C if fase.subconjunto else "")
            if (not isinstance(resultado, Repeticion) or resultado.sha != commit or
                    resultado.origen_sha != fase.candidato.C or resultado.base != fase.candidato.B):
                return replace(estado, pausa=Pausa("necesita-juicio", detalle="repeticion-no-corresponde")), ()
            if fase.evidencias and resultado.origen_sha256 != fase.evidencias[0].resultado.origen_sha256:
                return replace(estado, pausa=Pausa("necesita-juicio", detalle="origen-distinto")), ()
            fase = replace(fase, evidencias=fase.evidencias + (Evidencia(s, resultado),),
                pendiente=None, subconjunto=None, reanudaciones=0, esperar_hasta=None, reanudar="",
                reintentos_lanzador=0, reenganches=0, registro_reenganche="", registro_absuelto="")
        elif fase.esperar_hasta is not None:
            if observacion.ahora < fase.esperar_hasta or not despachar:
                return cambiar_fase(estado, tren, fase), ()
            costo = costo_atribucion(fase.evidencias, en_paralelo, siguiente=s,
                                     heredadas=fase.heredadas)
            if costo + fase.costo_infra_s + s.costo_s > fase.presupuesto_s:
                return replace(cambiar_fase(estado, tren, fase), pausa=Pausa(
                    "necesita-juicio", detalle="presupuesto-agotado-en-reanudacion")), ()
            fase = replace(fase, esperar_hasta=None, reanudaciones=fase.reanudaciones + 1,
                           costo_infra_s=fase.costo_infra_s + s.costo_s,
                           reenganches=0, registro_reenganche="")
    if fase.pendiente is None:
        prs = tuple(pr for pr, _, _ in fase.candidato.eslabones)
        presupuesto = fase.presupuesto_s - fase.costo_infra_s
        plan = planificar(fase.fallos, prs, fase.evidencias, presupuesto, en_paralelo=en_paralelo,
                          heredadas=fase.heredadas)
        if (plan.incierto.startswith(("confirmacion-candidato:", "confirmacion-base:")) and
                not fase.restantes and len(fase.fallos) <= 2 and
                archivos_acreditados(fase, observacion)):
            automatico = planificar(fase.fallos, prs, fase.evidencias, presupuesto, absolver=True,
                                    firma_distingue_fallo=observacion.firma_distingue_fallo,
                                    en_paralelo=en_paralelo, heredadas=fase.heredadas)
            if automatico is not None and not automatico.incierto:
                recientes = dict(observacion.absoluciones_recientes)
                for absolucion in automatico.absoluciones:
                    unidad = absolucion.fallo.unidad
                    if recientes.get(unidad, 0) >= 2:
                        return replace(cambiar_fase(estado, tren, fase), pausa=Pausa(
                            "necesita-juicio", detalle="intermitente-reincidente:" + unidad)), ()
                    recientes[unidad] = recientes.get(unidad, 0) + 1
                plan = automatico
        if plan.incierto:
            return replace(cambiar_fase(estado, tren, fase),
                           pausa=Pausa("necesita-juicio", detalle=plan.incierto)), ()
        if plan.terminado:
            if not plan.causas:
                # Confirmar fallos preexistentes no acredita los checks que el fail-fast no corrió.
                if fase.restantes:
                    return replace(cambiar_fase(estado, tren, fase),
                                   pausa=Pausa("necesita-juicio", detalle="suite-incompleta")), ()
                c = fase.candidato
                return (
                    cambiar_fase(estado, tren, Certificado(c.C, c.arbol, fase.suite, fase.ci, c.B)),
                    tuple(registrar_absoluciones(estado.repo, tren, c, plan.absoluciones)),
                )
            if not despachar:
                return cambiar_fase(estado, tren, fase), ()
            return devolver_atribuidos(estado, tren, fase, plan.causas)
        fase = replace(fase, pendiente=plan.siguiente)
    estado = cambiar_fase(estado, tren, fase)
    if fase.esperar_hasta is not None or not despachar:
        return estado, ()
    return estado, (efecto_diagnostico(tren, fase),)


LIMITE_LOTE = 5


def orden_fifo(entrada):
    return entrada.admitida, entrada.recibida, entrada.entrega.recibo


def siguiente_lote(fila, *, base=None):
    lote = []
    recibos = set()
    incompatibles = set()
    for entrada in fila[:LIMITE_LOTE]:
        recibo = entrada.entrega.recibo
        prefijo = entrada.prefijo_en_conflicto if entrada.aplazada_en_base == base else ()
        choca = recibo in incompatibles or not recibos.isdisjoint(prefijo)
        if entrada.solo:
            # Una entrega `solo` corta la fila aunque hoy no pueda viajar.
            if not lote:
                lote.append(entrada)
            break
        if choca:
            # Sólo esta entrega choca con el lote; las siguientes pueden viajar.
            continue
        lote.append(entrada)
        recibos.add(recibo)
        incompatibles.update(prefijo)
    return tuple(lote)


def conservar_fifo_relegado(anterior, nuevo):
    fechas = {e.entrega.recibo: e.admitida for e in anterior.entradas if e.admitida is not None}
    # La observación que revela el atasco también puede retener un miembro.
    return replace(nuevo, entradas=tuple(
        replace(e, admitida=fechas[e.entrega.recibo])
        if e.tren is None and e.relegada_en_base and isinstance(e.admision, Retenido)
        and e.admitida is None and e.entrega.recibo in fechas else e for e in nuevo.entradas))


def inicio_plazo_progreso(tren):
    if tren.fase_desde is None and isinstance(tren.fase, EsperandoCI):
        return tren.fase.desde
    return tren.fase_desde


def reiniciar_plazo_tras_pausa(tren, ahora):
    fase = tren.fase
    if not isinstance(fase, FASES_CON_PLAZO_DE_PROGRESO):
        return tren
    if isinstance(fase, EsperandoCI):
        fase = replace(fase, desde=ahora)
    return replace(tren, fase=fase, fase_desde=ahora, ancla_margen_ci=None)


def vencimiento_progreso(estado, tren, observacion):
    if not isinstance(tren.fase, FASES_CON_PLAZO_DE_PROGRESO):
        return None
    desde = inicio_plazo_progreso(tren)
    costo = observacion.costo_suite_sana_s or estado.costo_suite_sana_s or COSTO_SUITE_SIN_MEDICION_S
    return desde + 2 * costo + PLAZO_CI if desde is not None else None


def plazo_progreso_vencido(estado, tren, observacion, margen=0):
    vence = vencimiento_progreso(estado, tren, observacion)
    return vence is not None and observacion.ahora > vence + margen


def esperar_lectura(estado, tren, observacion):
    """Margen de lectura para el plazo de progreso o el CI de la suite."""
    vence = vencimiento_progreso(estado, tren, observacion)
    fase = tren.fase
    if lectura_ci(tren, observacion) == "ilegible":
        # Sólo EsperandoCI tiene una lectura de CI en las fases con plazo.
        inicio = tren.ancla_margen_ci
        if inicio is None:
            inicio = fase.desde if fase.desde is not None else observacion.ahora
        tren = replace(tren, fase=replace(fase, desde=None), ancla_margen_ci=inicio)
        estado = actualizar_tren(estado, tren)
        if not observacion.suite_de_ci_vigente:
            vence_ci = inicio + PLAZO_CI
            vence = min(vence, vence_ci) if vence is not None else vence_ci
    if vence is not None and observacion.ahora > vence + PLAZO_CI:
        return relegar(estado, tren, LECTURA_INCIERTA)
    return estado, ()


def progreso_de_suite(anterior, fase, observacion):
    if isinstance(fase, Diagnosticando):
        return (not isinstance(anterior, Diagnosticando)
                or len(fase.evidencias) > len(anterior.evidencias))
    if isinstance(anterior, EsperandoCI) and not anterior.suite_solicitada:
        if isinstance(fase, EsperandoCI):
            return fase.suite_solicitada
        # La llegada de un 75 o de un rechazo también pasa a Corriendo.
        return isinstance(fase, Corriendo) and observacion.resultado_suite is None
    return False


def paso(estado, observacion):
    """Un paso determinista. Congela a lo sumo un lote y emite sólo datos."""
    # Corriendo y Diagnosticando no traen tren_id: la señal es del lote vivo.
    if observacion.tren_id:
        tren = next((t for t in estado.trenes if t.id == observacion.tren_id), None)
    else:
        tren = next((t for t in estado.trenes if not isinstance(t.fase, Terminal)), None)
    if tren and not isinstance(tren.fase, FASES_CON_PLAZO_DE_PROGRESO):
        tren = None
    if tren and (observacion.lectura_incierta or observacion.recibo_invalido
                 or lectura_ci(tren, observacion) == "infraestructura"
                 or isinstance(observacion.resultado_suite, (Incompleto, RechazoLanzador))
                 or isinstance(observacion.repeticion, (Incompleto, RechazoLanzador))):
        estado = actualizar_tren(estado, replace(tren, infraestructura_en_fase=True))
    nuevo, efectos = reducir(estado, observacion)
    en_pausa = nuevo.pausa is not None
    rojo_debido = any(lectura_ci(t, observacion) == "rojo" for t in nuevo.trenes
                      if not isinstance(t.fase, Terminal))
    if en_pausa and observacion.decision is None and not rojo_debido:
        from juicios import resolver_pausa_automatica
        nuevo, automaticos = resolver_pausa_automatica(nuevo)
        if any(e.tipo == "lote-relegado" for e in automaticos):
            nuevo = conservar_fifo_relegado(estado, nuevo)
        efectos += automaticos
    # El verde también puede certificar desde el corte por plazo de progreso.
    # El reloj sólo pertenece a la solicitud activa que quedó sin acreditar.
    observado = next((t for t in nuevo.trenes if t.id == observacion.tren_id
                      and t.ancla_margen_ci is not None), None)
    if observado and ((estado.pausa and not nuevo.pausa)
                      or not isinstance(observado.fase, EsperandoCI)
                      or lectura_ci(observado, observacion) == "verde"):
        nuevo = actualizar_tren(nuevo, replace(observado, ancla_margen_ci=None))
    if en_pausa:
        return nuevo, efectos

    tren = next((t for t in nuevo.trenes if not isinstance(t.fase, Terminal)), None)
    if tren is None or not isinstance(tren.fase, FASES_CON_PLAZO_DE_PROGRESO):
        return nuevo, efectos
    anterior = next((t for t in estado.trenes if t.id == tren.id), None)
    fase = tren.fase
    if estado.pausa:
        # Al levantar o resolver una pausa empieza un plazo completo.
        actualizado = reiniciar_plazo_tras_pausa(tren, observacion.ahora)
    else:
        desde = inicio_plazo_progreso(anterior) if anterior else None
        if (desde is None or any(e.tipo == "solicitar-ci" for e in efectos)
                or progreso_de_suite(anterior.fase, fase, observacion)):
            desde = observacion.ahora
        actualizado = replace(tren, fase_desde=desde)
    if anterior and type(anterior.fase) is not type(fase):
        # Un 75 recogido en EsperandoCI también inicia Corriendo con ese resultado.
        infra = isinstance(fase, Corriendo) and isinstance(
            observacion.resultado_suite, (Incompleto, RechazoLanzador))
        actualizado = replace(actualizado, infraestructura_en_fase=infra)
    elif anterior and anterior.ancla_margen_ci is not None and tren.ancla_margen_ci is None:
        actualizado = replace(actualizado, infraestructura_en_fase=True)
    if actualizado != tren:
        nuevo = actualizar_tren(nuevo, actualizado)
    return nuevo, efectos


def conservar_marcas(anterior, estado, tren):
    marcas = {e.entrega.recibo: e.rearme_ci for e in anterior.entradas}
    return replace(estado, entradas=tuple(
        replace(e, rearme_ci=marcas[e.entrega.recibo]) if e.entrega.recibo in tren.recibos
        else e for e in estado.entradas))


def reducir(estado, observacion):
    observacion = exigir_custodia(estado, observacion)
    if observacion.decision is not None:
        from juicios import resolver
        return resolver(estado, observacion)
    activos = [t for t in estado.trenes if not isinstance(t.fase, Terminal)]
    cert_vencido = None
    if not estado.pausa and activos:
        tren = activos[0]
        if (isinstance(tren.fase, Certificado) and tren.fase.B and observacion.base and
                observacion.base != tren.fase.B and
                (observacion.custodia or lectura_ci(tren, observacion) != "verde")):
            cert_vencido = tren.id
    if not estado.pausa and activos and isinstance(activos[0].fase, Promoviendo):
        tren = activos[0]
        fase = tren.fase
        if observacion.main is None and not fase.reintento_pendiente:
            # Si main sigue en B, el rojo puede cerrar tras readmitir los heads.
            if lectura_ci(tren, observacion) != "rojo" or observacion.base != fase.certificado.B:
                nuevo, efectos, _ = avanzar_ci_promocion(estado, tren, observacion)
                return nuevo, efectos
        elif observacion.main is not None:
            if (fase.caducidades and observacion.tren_id == tren.id and
                    observacion.intento_promocion == fase.intentos):
                return cerrar_barrera(estado, tren, observacion, observacion.main,
                                       dict(fase.caducidades))
            estado, efectos = aterrizaje(estado, tren, observacion)
            # Sólo EnBase del intento vigente permite readmitir y reintentar.
            lectura = observacion.main
            cert = fase.certificado
            if (isinstance(lectura, Incierto) and lectura_ci(tren, observacion) == "ilegible"
                    and observacion.intento_promocion == fase.intentos
                    and (lectura.B, lectura.C) == (cert.B, cert.C)):
                estado, _, _ = avanzar_ci_promocion(estado, tren, observacion)
            if (estado.pausa or not isinstance(lectura, EnBase) or
                    observacion.tren_id != tren.id or
                    observacion.intento_promocion != fase.intentos or
                    (lectura.B, lectura.C) != (cert.B, cert.C)):
                return estado, efectos
    anterior = estado
    efectos = []
    entradas = []
    rechazadas = []
    solo_vistas = {}
    vistas = {v.recibo or str(v.pr): v for v in observacion.prs}
    # A landed PR closes as merged; its delivery is settled, not expired.
    terminales = {t.id for t in estado.trenes if isinstance(t.fase, Terminal)}
    # En pausa no se consume ni recupera promover: su push puede haber cerrado
    # los PR. Diferir sólo si falta el resultado; reintento_pendiente guarda
    # que ya se consumió EnBase y no hay un push cuyo aterrizaje sea incierto.
    # Un PR fusionado de un tren pausado en Promoviendo puede ser la llegada
    # de C: no caduca hasta que el juicio o la salida de la pausa lean main.
    fusionados = {v.recibo or str(v.pr) for v in observacion.prs if v.mergeado and not v.abierto}
    promociones_pausadas = {t.id for t in activos
                           if estado.pausa and isinstance(t.fase, Promoviendo)
                           and (not t.fase.reintento_pendiente
                                or estado.recuperar_main and any(r in fusionados for r in t.recibos))}
    en_vuelo = {t.id: t for t in activos if not isinstance(t.fase, Promoviendo)}
    esperando_ci = {t.id for t in activos if isinstance(t.fase, EsperandoCI)}
    certificados = {t.id for t in activos if isinstance(t.fase, Certificado)}
    antes_de_ci = {t.id for t in activos if isinstance(t.fase, (Congelado, Armado))}
    con_conflicto = {t.id for t in activos if isinstance(t.fase, Congelado)
                    and observacion.conflicto_cadena and not base_vieja(t.fase, observacion)
                    and observacion.tren_id in ("", t.id)}
    cuentas = dict(estado.relegaciones_sin_atribucion)
    for entrada in estado.entradas:
        entrega = entrada.entrega
        vista = vistas.get(entrega.recibo, vistas.get(str(entrega.pr)))
        if (isinstance(entrada.admision, Rechazado) or
                entrada.tren in terminales | promociones_pausadas):
            entradas.append(entrada)
            continue
        decision = admision_entrada(entrada, vistas, observacion)
        if (not isinstance(decision, Rechazado) and
                cuentas.get(entrega.pr, 0) >= LIMITE_RELEGACIONES_SIN_ATRIBUCION):
            decision = Retenido(Motivo.INFRAESTRUCTURA)
        if (entrada.aplazada_en_base and decision == Retenido(Motivo.CONFLICTO)
                and decision != entrada.admision):
            efectos.append(aviso_conflicto_main(entrega))
        if decision == Rechazado(Motivo.HEAD):
            entrada = replace(entrada, admision=Rechazado(Motivo.HEAD), rearme_ci=None,
                              ci_ref_nueva=False)
            efectos.append(aviso_head_cambiado(en_vuelo[entrada.tren], entrada)
                           if entrada.tren in en_vuelo else
                           Efecto(clave("caduca", entrega.recibo),
                                  "avisar-caducidad", (entrega.recibo,)))
        else:
            if isinstance(decision, Rechazado) and (entrada.tren is not None or
                                                   entrega.recibo in observacion.rechazados):
                efectos.append(Efecto(clave("caduca", entrega.recibo),
                                      "avisar-caducidad", (entrega.recibo,)))
            if isinstance(decision, Admitido):
                admitida = (entrada.admitida if entrada.admitida is not None
                            else observacion.ahora)
            elif (decision == Retenido(Motivo.INCIERTO) or entrada.partida or
                  entrada.rearmada or (entrada.tren is None and entrada.relegada_en_base) or
                  entrada.tren in esperando_ci or
                  (decision == Retenido(Motivo.CI) and entrada.tren in certificados) or
                  (cert_vencido is not None and entrada.tren == cert_vencido) or
                  entrada.tren in con_conflicto or
                  (entrada.rearme_ci and entrada.tren in antes_de_ci)):
                # No perder FIFO al retener antes o después de una partición.
                admitida = entrada.admitida
            else:
                admitida = None
            entrada = replace(entrada, admision=decision, admitida=admitida)
            if isinstance(decision, Rechazado):
                entrada = replace(entrada, rearme_ci=None, ci_ref_nueva=False)
            solo_vistas[entrega.recibo] = solo_por_vista(vista)
        if isinstance(decision, Rechazado):
            rechazadas.append(entrada)
        entradas.append(entrada)
    estado = liberar_particiones(replace(estado, entradas=tuple(entradas)), rechazadas)
    entradas = tuple(replace(e, solo=e.partida or e.solo_por_atasco or solo_vistas[e.entrega.recibo])
                     if e.entrega.recibo in solo_vistas else e for e in estado.entradas)
    estado = replace(estado, entradas=entradas)
    # La readmisión no cambia la generación del rojo pendiente, incluso
    # cuando en este mismo paso se descubre que la rama está ocupada.
    if activos and lectura_ci(activos[0], observacion) == "rojo":
        estado = conservar_marcas(anterior, estado, activos[0])
    if estado.pausa:
        return estado, tuple(efectos)
    activos = [t for t in estado.trenes if not isinstance(t.fase, Terminal)]
    if activos:
        tren = activos[0]
        miembros = [e for e in entradas if e.entrega.recibo in tren.recibos]
        fase = tren.fase
        if observacion.tren_id and observacion.tren_id != tren.id:
            return estado, tuple(efectos)
        # Sin custodia, una rama ocupada de la B anterior ya no se usará.
        obsoleto = base_vieja(fase, observacion)
        ocupada = observacion.rama_ocupada
        if (isinstance(fase, (Armado, EsperandoCI)) and ocupada and
                (observacion.custodia or not obsoleto) and
                observacion.tren_id == tren.id and
                ocupada.ref == "refs/heads/tren/" + rama_ci(tren) and
                ocupada.esperado == fase.candidato.C):
            return replace(estado, pausa=Pausa("rama-tren-ocupada")), tuple(efectos)
        # La readmisión tras conciliar B debe conservar el juicio del lote.
        # El head nuevo también deja incompleta la prueba de independencia.
        if (isinstance(fase, Promoviendo) and fase.reintento_pendiente and
                any(e.admision == Rechazado(Motivo.HEAD) for e in miembros)):
            return expulsar_head_cambiado(estado, tren, efectos)
        # La CI pertenece a la solicitud, aunque hayan cambiado la base o la
        # cobertura. El juicio usa las marcas anteriores a la readmisión.
        if lectura_ci(tren, observacion) == "rojo":
            candidato = certificado_de(fase) or fase.candidato
            nuevo, avisos = cerrar_por_ci_rojo(estado, tren, candidato.B, candidato.C,
                                               observacion.ci_rojos)
            return nuevo, tuple(efectos) + avisos
        # Una promoción ya pasó por reconciliación antes de esta puerta.
        if sin_acreditacion(tren, observacion):
            if observacion.lectura_incierta:
                if plazo_progreso_vencido(estado, tren, observacion):
                    nuevo, avisos = esperar_lectura(estado, tren, observacion)
                    return conservar_fifo_relegado(anterior, nuevo), tuple(efectos) + avisos
                return estado, tuple(efectos)
            return rearmar(estado, tren, temprano=True), tuple(efectos)
        if tren.id == cert_vencido or obsoleto:
            return rearmar(estado, tren, temprano=True), tuple(efectos)
        if isinstance(fase, Congelado) and observacion.conflicto_cadena:
            return aplazar_conflicto(estado, tren, observacion.conflicto_cadena, efectos)
        if plazo_progreso_vencido(estado, tren, observacion):
            if any(isinstance(e.admision, Rechazado) for e in miembros):
                return expulsar_head_cambiado(estado, tren, efectos)
            if observacion.lectura_incierta or lectura_ci(tren, observacion) == "ilegible":
                nuevo, avisos = esperar_lectura(estado, tren, observacion)
                return conservar_fifo_relegado(anterior, nuevo), tuple(efectos) + avisos
            # Conserva las mismas comprobaciones de identidad, intento y veredicto
            # que una suite a tiempo.
            para_certificar = tren
            if (isinstance(fase, EsperandoCI) and lectura_ci(tren, observacion) == "verde"
                    and observacion.suite):
                para_certificar = replace(tren, fase=Corriendo(
                    fase.candidato, observacion.suite, observacion.ci_recibo))
            if isinstance(para_certificar.fase, (Corriendo, Diagnosticando)):
                # La pausa guarda Corriendo: sin esa fase, `reanudar` se rechaza.
                probado, avisos = avanzar_suite(actualizar_tren(estado, para_certificar),
                                                para_certificar, observacion,
                                                despachar=False, al_vencer=True)
                if probado.pausa and probado.pausa.motivo == "infraestructura":
                    return probado, tuple(efectos) + avisos
                siguiente = next(t for t in probado.trenes if t.id == tren.id)
                if isinstance(siguiente.fase, Certificado):
                    return probado, tuple(efectos) + avisos
                if (isinstance(fase, Diagnosticando) and isinstance(siguiente.fase, Diagnosticando)
                        and siguiente.fase.pendiente and not probado.pausa
                        and len(siguiente.fase.evidencias) > len(fase.evidencias)):
                    admitidos = all(isinstance(e.admision, Admitido) for e in miembros)
                    pedido = (efecto_diagnostico(siguiente, siguiente.fase),) if admitidos else ()
                    return probado, tuple(efectos) + avisos + pedido
            motivo = (LECTURA_INCIERTA if tren.ancla_margen_ci is not None
                      else "plazo-progreso:" + type(fase).__name__)
            resuelto, avisos = relegar(estado, tren, motivo)
            return conservar_fifo_relegado(anterior, resuelto), tuple(efectos) + avisos
        if isinstance(fase, Congelado) and observacion.candidato:
            candidato = observacion.candidato
            por_recibo = {e.entrega.recibo: e for e in miembros}
            esperados = tuple((por_recibo[r].entrega.pr, por_recibo[r].entrega.head)
                              for r in tren.recibos)
            if (candidato.B != fase.B or
                    tuple((pr, head) for pr, head, _ in candidato.eslabones) != esperados):
                return replace(estado, pausa=Pausa("candidato-no-corresponde")), tuple(efectos)
            fase = Armado(candidato)
            estado = replace(estado, trenes=tuple(replace(t, fase=fase) if t.id == tren.id
                                                 else t for t in estado.trenes))
        if isinstance(fase, (Corriendo, Diagnosticando)):
            nuevo, suite_efectos = avanzar_suite(estado, tren, observacion,
                all(isinstance(e.admision, Admitido) for e in miembros))
            if any(isinstance(e.admision, Rechazado) for e in miembros):
                return expulsar_head_cambiado(nuevo, tren, efectos + list(suite_efectos))
            return nuevo, tuple(efectos) + suite_efectos
        if (isinstance(fase, EsperandoCI) and
                not any(isinstance(e.admision, Rechazado) for e in miembros)):
            estado, ci_efectos = avanzar_ci(estado, tren, observacion)
            tren = next(t for t in estado.trenes if t.id == tren.id)
            fase = tren.fase
            if estado.pausa or isinstance(fase, Terminal) or lectura_ci(tren, observacion) == "ilegible":
                return estado, tuple(efectos) + ci_efectos
        if (isinstance(fase, EsperandoCI) and observacion.tren_id == tren.id and
                (not fase.solicitud or observacion.ci_recibo == recibo_ci(tren)) and
                observacion.ci_candidato == "verde" and observacion.suite and
                observacion.resultado_suite is not None):
            admitidos = all(isinstance(e.admision, Admitido) for e in miembros)
            rechazados = any(isinstance(e.admision, Rechazado) for e in miembros)
            if not admitidos and not rechazados and puede_reenganchar(tren, observacion.resultado_suite):
                return estado, tuple(efectos)
            fase = Corriendo(fase.candidato, observacion.suite, observacion.ci_recibo)
            estado = cambiar_fase(estado, tren, fase)
            nuevo, suite_efectos = avanzar_suite(estado, replace(tren, fase=fase), observacion,
                admitidos)
            if rechazados:
                return expulsar_head_cambiado(nuevo, tren, efectos + list(suite_efectos))
            return nuevo, tuple(efectos) + suite_efectos
        # Los resultados completados quedan incorporados antes de esta puerta.
        if any(isinstance(e.admision, Rechazado) for e in miembros):
            return expulsar_head_cambiado(estado, tren, efectos)
        cert = certificado_de(fase)
        if cert is not None and cert.B:
            estado, ci_efectos, verde = avanzar_ci_promocion(estado, tren, observacion)
            if not verde:
                return estado, tuple(efectos) + ci_efectos
            tren = next(t for t in estado.trenes if t.id == tren.id)
            fase = tren.fase
        if any(not isinstance(e.admision, Admitido) for e in miembros):
            return estado, tuple(efectos)
        if cert and len(miembros) > 1 and any(e.solo for e in miembros):
            return rearmar(estado, tren, temprano=True), tuple(efectos)
        if isinstance(tren.fase, Congelado) and isinstance(fase, Armado):
            return estado, tuple(efectos)
        if isinstance(fase, Certificado):
            nuevo, promocion = aterrizaje(estado, tren, observacion)
            return nuevo, tuple(efectos) + promocion
        if isinstance(fase, Promoviendo) and fase.reintento_pendiente:
            # Sólo los rechazos de envío probados agotan el límite (D3).
            rechazos = fase.intentos if observacion.rechazos_push is None else observacion.rechazos_push
            if rechazos >= LIMITE_PROMOCION and not fase.reintento_autorizado:
                return replace(estado, pausa=Pausa("promocion-rechazada")), tuple(efectos)
            fase = replace(fase, intentos=fase.intentos + 1, reintento_pendiente=False,
                           reintento_autorizado=False)
            efectos.append(efecto_promover(tren.id, fase.intentos))
        elif isinstance(fase, Armado):
            # C puede ser idéntico al del tren anterior. Pedir evidencia de esta ref.
            solicitud = int(any(e.rearme_ci or e.ci_ref_nueva for e in miembros))
            fase = EsperandoCI(fase.candidato, observacion.ahora, solicitud)
            clave_ci = clave("ci", tren.id, solicitud) if solicitud else clave("ci", tren.id)
            efectos.append(Efecto(clave_ci, "solicitar-ci", (tren.id,)))
        elif (isinstance(fase, EsperandoCI) and observacion.ci_candidato == "verde" and
              (not fase.solicitud or (observacion.tren_id == tren.id and
                                     observacion.ci_recibo == recibo_ci(tren)))):
            if observacion.resultado_suite is None:
                fase = replace(fase, suite_solicitada=True)
                efectos.append(Efecto(clave("suite", tren.id), "iniciar-suite", (tren.id,)))
            if observacion.suite:
                fase = Corriendo(fase.candidato, observacion.suite, observacion.ci_recibo)
                estado = cambiar_fase(estado, tren, fase)
                nuevo, suite_efectos = avanzar_suite(estado, replace(tren, fase=fase), observacion)
                return nuevo, tuple(efectos) + suite_efectos
        estado = replace(estado, trenes=tuple(replace(t, fase=fase) if t.id == tren.id
                                             else t for t in estado.trenes))
        return estado, tuple(efectos)
    # Sin tren activo, el aplazado con prefijo recupera su lugar FIFO.
    fila = sorted((e for e in entradas if isinstance(e.admision, Admitido) and e.tren is None
                   and (e.aplazada_en_base != observacion.base or e.prefijo_en_conflicto)),
                  key=orden_fifo)
    disponibles = [e for e in fila if e.relegada_en_base != observacion.base]
    lote = siguiente_lote(disponibles or fila, base=observacion.base)
    lanzamiento = observacion.continuacion
    # Una continuación compite por antigüedad con la cabeza FIFO (SEN-9726 P7).
    if (lanzamiento is not None and observacion.base == lanzamiento.decision.base
            and (not lote or lanzamiento.antiguedad <= min(e.admitida for e in lote))):
        continuado, iniciales = continuar_lote(estado, observacion, lanzamiento)
        if continuado is not None:
            return continuado, tuple(efectos) + iniciales
    if not lote or not observacion.base:
        return estado, tuple(efectos)
    recibos = tuple(e.entrega.recibo for e in lote)
    tren_id = clave("tren", estado.repo, observacion.base, recibos)
    generacion = 0
    usados = {t.id for t in estado.trenes}
    while tren_id in usados:
        generacion += 1
        tren_id = clave("tren", estado.repo, observacion.base, recibos, generacion)
    tren = Tren(tren_id, recibos, Congelado(observacion.base))
    estado = replace(estado, entradas=tuple(replace(e, tren=tren_id, rearmada=False,
                                                   relegada_en_base="")
                     if e.entrega.recibo in recibos else e for e in entradas))
    estado = programar_armado(estado, tren, efectos)
    return estado, tuple(efectos)


# Continuación de un diagnóstico apartado (SEN-9726). La fila de un conjunto
# conserva presupuesto, intentos y antigüedad aunque cambie el id del lote.
# El tope y el límite son del conjunto: una vuelta nueva hereda de la anterior
# tope, gasto, lotes, huellas y fallos, así que cerrar y reabrir no da nada.
LIMITE_CONTINUACIONES = 2
FACTOR_CONJUNTO = 3
VERSION_CONTINUACION = 1

ModoContinuacion = Literal["reanudar", "rearmar"]
EstadoContinuacion = Literal["apartada", "en-curso", "retenida", "cerrada"]
FinIntento = Literal["apartado", "certificado", "devuelto", "cancelado"]
ClaseFin = Literal["producto", "infraestructura"]
# Retener conserva la custodia del último APARTADO; Cerrar deshace el conjunto.
MotivoRetencion = Literal[
    "continuaciones-agotadas", "presupuesto-de-conjunto-agotado", "sin-informacion-nueva",
    "fallo-persistente", "conjunto-cambiado", "autorizacion-retirada",
    "candidato-no-verificable"]
# Los únicos motivos que deshacen el conjunto; los demás lo retienen.
MOTIVOS_CIERRE = ("conjunto-cambiado", "autorizacion-retirada")
# Lectura con IO de la previa: True, False o INCIERTO. Con INCIERTO se espera.
INCIERTO = "incierto"
Lectura = Literal[True, False, "incierto"]
# Sólo de la autorización (SEN-9726 C-U3-2): todos los miembros tienen APTO del
# head, y alguno sólo quedó en la base anterior. No es una lectura incierta: no
# retira el conjunto ni impide retenerlo por agotado; si nada lo retiene, se
# espera a que se recertifique sobre el main nuevo, que rearma.
APTO_EN_OTRA_BASE = "apto-en-otra-base"


@dataclass(frozen=True)
class IntentoContinuacion:
    numero: int  # 0 = lote original
    tren: str
    modo: Optional[str]  # ModoContinuacion; None en el intento 0
    base: str
    candidato: Optional[str]  # None hasta armar un intento rearmado
    huella: str  # información con la que se abrió
    presupuesto_s: float  # saldo concedido al abrirlo
    gastado_s: float
    fin: Optional[str]  # FinIntento; None mientras el lote vive
    clase_fin: Optional[str]  # ClaseFin
    fallos: Tuple[Tuple[str, str, str, str], ...]  # fallos_canonicos al cerrar
    invalidados: Tuple[str, ...]

    def __post_init__(self):
        # Un gasto negativo devolvería saldo al conjunto, en cualquier vuelta.
        if not (math.isfinite(self.gastado_s) and self.gastado_s >= 0):
            raise ValueError("gasto del intento fuera de los reales finitos no negativos")


@dataclass(frozen=True)
class Continuacion:
    version: int
    repo: str
    conjunto: str
    # Filas anteriores del mismo (repo, conjunto): una vuelta cerrada no se
    # reabre, y la siguiente sale del mismo APARTADO con otra identidad.
    vuelta: int
    recibos: Tuple[str, ...]
    antiguedad: float
    estado: str  # EstadoContinuacion
    tope_s: float
    gastado_s: float
    huellas: Tuple[str, ...]
    intentos: Tuple[IntentoContinuacion, ...]
    # Lotes de las vueltas anteriores, en orden; fijo dentro de la fila. Con
    # intentos forman la cadena del conjunto, y el gasto es la suma de la cadena.
    previos: Tuple[IntentoContinuacion, ...]
    motivo: Optional[str] = None  # MotivoRetencion
    retenida_desde: Optional[float] = None

    def __post_init__(self):
        if not (type(self.vuelta) is int and self.vuelta >= 0):
            raise ValueError("vuelta fuera de los enteros no negativos")
        # Un tope o un gasto NaN o infinito no deja comparar el saldo: se rechaza aquí.
        if not (math.isfinite(self.tope_s) and self.tope_s > 0
                and math.isfinite(self.gastado_s) and self.gastado_s >= 0):
            raise ValueError("tope o gasto del conjunto fuera de los reales finitos")


@dataclass(frozen=True)
class PreviaContinuacion:
    """Comprobaciones con IO que el tick hace antes de decidir."""
    base: str  # main actual
    candidato_verificable: bool  # árbol del candidato y suite de origen íntegros
    ci_vigente: bool
    conjunto_vigente: Union[bool, str]  # Lectura; cada miembro con el mismo head, abierto y sobre main
    autorizado: Union[bool, str]  # Lectura o APTO_EN_OTRA_BASE
    ventana: bool
    destino_listo: bool  # sólo cuenta tras un cierre por infraestructura

    def __post_init__(self):
        for lectura, propios in ((self.conjunto_vigente, ()), (self.autorizado, (APTO_EN_OTRA_BASE,))):
            if not (type(lectura) is bool or lectura == INCIERTO or lectura in propios):
                raise ValueError("lectura fuera de True, False o incierto")


@dataclass(frozen=True)
class Continuar:
    modo: str  # ModoContinuacion
    numero: int
    tren: str
    base: str
    candidato: Optional[str]
    huella: str
    presupuesto_s: float
    invalidados: Tuple[str, ...]


@dataclass(frozen=True)
class Retener:
    motivo: str


@dataclass(frozen=True)
class Cerrar:
    motivo: str


def id_fila_continuacion(fila):
    """Identidad de la fila: la vuelta separa las del mismo conjunto y el mismo intento 0."""
    return clave("fila-continuacion", fila.repo, fila.conjunto, fila.intentos[0].tren, fila.vuelta)


def id_continuacion(fila, numero):
    """Id del lote del intento numero; hereda la identidad de su fila."""
    return clave("continuacion", id_fila_continuacion(fila), numero)


def continuaciones_usadas(fila):
    """Lotes del conjunto después del primero, en esta vuelta y en las anteriores."""
    return len(fila.previos) + len(fila.intentos) - 1


def fallos_canonicos(fallos):
    return tuple(sorted({(f.parte, f.check, f.unidad, f.firma) for f in fallos}))


def huella_continuacion(base, fase, recibos, identidad_politica, disponibilidad):
    c = fase.candidato
    return clave("huella-continuacion", base, c.C, c.arbol, recibos,
                 fallos_canonicos(fase.fallos), sorted(e.solicitud.id for e in fase.evidencias),
                 identidad_politica, disponibilidad)


def evidencia_vigente(evidencia, fase):
    r, c = evidencia.resultado, fase.candidato
    return (r.base, r.origen_sha, r.origen_sha256) == (c.B, c.C, fase.origen_sha256)


def gasto_propio(fase, en_paralelo):
    """Lo que pagó este intento: sus evidencias, tras las heredadas, y su infraestructura.

    Se suma lo propio en vez de restar lo heredado, así que sin gasto propio da 0 exacto.
    """
    return costo_atribucion(fase.evidencias[fase.heredadas:], en_paralelo) + fase.costo_infra_s


# Un saldo por debajo de esto, relativo al tope, es el resto de un ulp de la
# resta tope − gastado: cuenta como 0 (SEN-9726 U3, pendiente 11). Es la
# holgura del disparador de gasto.
RESTO_SALDO = 1e-9


def sin_saldo(saldo, tope_s):
    """El saldo no alcanza para nada: 0, negativo, NaN o el resto de un ulp."""
    return not saldo > RESTO_SALDO * max(1.0, tope_s)


def saldo_conjunto(anterior, presupuesto_s):
    """Con qué presupuesto se siembra el diagnóstico de un lote nuevo del conjunto.

    Es la política, sin pasar de lo que queda del tope. anterior es la última
    fila cerrada del conjunto (None si no tiene). Da 0.0, también con NaN, cuando
    el lote no debe diagnosticar: si lo agotado es el tope de la fila anterior,
    quien aparta retiene; si es la política, espera, como decidir_continuacion
    ante una política sin presupuesto. Al apartar, abrir_continuacion no mira
    la política: sólo exige que el lote quepa en lo que queda del tope.
    """
    saldo = (presupuesto_s if anterior is None
             else min(presupuesto_s, anterior.tope_s - anterior.gastado_s))
    return saldo if saldo > 0 else 0.0


def gasto_de_cadena(intentos):
    """Suma en el orden de la cadena, como la acumulan abrir y cerrar_intento.

    No usa sum: desde Python 3.12 compensa el redondeo y no daría el mismo float.
    """
    total = 0.0
    for intento in intentos:
        total += intento.gastado_s
    return total


def vuelta_cerrada_valida(fila):
    """Sólo lo que abrir_continuacion, aplicar_continuacion y cerrar_intento producen."""
    cadena = fila.previos + fila.intentos
    ultimo = fila.intentos[-1] if fila.intentos else None
    return (fila.version == VERSION_CONTINUACION and fila.estado == "cerrada"
            and ultimo is not None and fila.retenida_desde is None
            and tuple(i.numero for i in fila.intentos) == tuple(range(len(fila.intentos)))
            and all(i.fin == "apartado" for i in fila.intentos[:-1])
            and all(i.fin in get_args(FinIntento) and i.clase_fin in get_args(ClaseFin)
                    for i in cadena)
            # Desde apartada sólo se cierra por un motivo de cierre; desde en-curso, sin motivo.
            and fila.motivo in (MOTIVOS_CIERRE if ultimo.fin == "apartado" else (None,))
            and len({i.tren for i in cadena}) == len(cadena)
            and all(i.huella in fila.huellas for i in cadena)
            and fila.gastado_s == gasto_de_cadena(cadena))


def abrir_continuacion(repo, exp, en_paralelo, clase_fin, *, vuelta, anterior, presupuesto_s):
    """Fila de un conjunto recién apartado, o de la vuelta siguiente tras cerrar la anterior.

    vuelta es el número de filas que el (repo, conjunto) ya tiene; quien abre
    lo cuenta en la misma transacción que inserta. anterior es la fila de la
    vuelta - 1 (None en la vuelta 0). presupuesto_s es el de la política
    vigente y sólo cuenta en la vuelta 0, donde fija el tope del conjunto.

    Las vueltas siguientes heredan tope, gasto, huellas y la cadena de lotes.
    Reabrir sobre el mismo APARTADO mueve su lote al intento 0 sin cobrarlo de
    nuevo; otro lote del conjunto es un lote original más, que se cobra y cuenta,
    y sólo entra si su presupuesto cabe en lo que queda del tope de la anterior.
    La política vigente no lo rechaza: acotó al sembrar (saldo_conjunto), y si
    bajó después, el lote ya gastó dentro del tope.
    """
    fase = exp.tren.fase
    if (not isinstance(fase, Diagnosticando) or not exp.conjunto
            or clase_fin not in get_args(ClaseFin)):
        raise ValueError("expediente sin diagnóstico")
    if (anterior is None) != (vuelta == 0) or anterior is not None and (
            anterior.repo != repo or anterior.conjunto != exp.conjunto
            or anterior.vuelta != vuelta - 1 or not vuelta_cerrada_valida(anterior)):
        raise ValueError("fila anterior de otro conjunto, de otra vuelta o malformada")
    c = fase.candidato
    ultimo = anterior.intentos[-1] if anterior else None
    if ultimo is not None and ultimo.tren == exp.tren.id:
        if (ultimo.fin != "apartado" or ultimo.clase_fin != clase_fin
                or exp.tren.recibos != anterior.recibos):
            raise ValueError("el lote no quedó apartado")
        intento = replace(ultimo, numero=0, modo=None)
        return Continuacion(VERSION_CONTINUACION, repo, exp.conjunto, vuelta, exp.tren.recibos,
                            anterior.antiguedad, "apartada", anterior.tope_s, anterior.gastado_s,
                            anterior.huellas, (intento,), anterior.previos + anterior.intentos[:-1])
    # Un lote sembrado o heredado pertenece a una fila: sólo la siguiente vuelta lo recoge.
    previos = anterior.previos + anterior.intentos if anterior else ()
    if (fase.continua is not None or fase.heredadas
            or any(i.tren == exp.tren.id for i in previos)):
        raise ValueError("lote de otra vuelta del conjunto")
    # Cerrar y reabrir no da presupuesto: el lote nuevo diagnosticó con lo que quedaba.
    if anterior is not None:
        resto = anterior.tope_s - anterior.gastado_s
        if not (resto > 0 and fase.presupuesto_s <= resto):
            raise ValueError("lote nuevo con más presupuesto que el saldo del conjunto")
    gastado = gasto_propio(fase, en_paralelo)
    inicio = huella_continuacion(c.B, replace(fase, evidencias=()), exp.tren.recibos,
                                 exp.identidad_politica, None)
    intento = IntentoContinuacion(0, exp.tren.id, None, c.B, c.C, inicio, fase.presupuesto_s,
                                  gastado, "apartado", clase_fin, fallos_canonicos(fase.fallos), ())
    antiguedad = min(e.recibida if e.admitida is None else e.admitida for e in exp.entradas)
    if anterior is None:
        return Continuacion(VERSION_CONTINUACION, repo, exp.conjunto, vuelta, exp.tren.recibos,
                            antiguedad, "apartada", FACTOR_CONJUNTO * presupuesto_s, gastado,
                            (inicio,), (intento,), ())
    huellas = anterior.huellas + ((inicio,) if inicio not in anterior.huellas else ())
    return Continuacion(VERSION_CONTINUACION, repo, exp.conjunto, vuelta, exp.tren.recibos,
                        min(anterior.antiguedad, antiguedad), "apartada", anterior.tope_s,
                        anterior.gastado_s + gastado, huellas, (intento,), previos)


def decidir_continuacion(fila, exp, previa, presupuesto_s, identidad_politica=None):
    """Pura y total. None: la fila no espera decisión o algo pasajero impide decidir.

    exp es el expediente del último APARTADO del conjunto; presupuesto_s e
    identidad_politica son de la política vigente (None: la del expediente).
    Otra política es información nueva y obliga a rearmar, porque las
    evidencias se contaron con la anterior.

    Pasajeros, y por eso None: una lectura incierta, la ventana, el destino
    tras un cierre por infraestructura y una política sin presupuesto, que en
    el tren pausa con sin-costo-de-suite-sana hasta medir una suite sana.

    Orden: conjunto cambiado, lecturas inciertas, lo agotado del conjunto
    (fallo persistente, continuaciones, tope) y después la autorización
    retirada. Un conjunto agotado se retiene aunque la autorización falte:
    cerrarlo dejaría reingresar un lote nuevo. Un APTO que sólo quedó en la
    base anterior (APTO_EN_OTRA_BASE) no es una lectura incierta: deja pasar
    lo agotado y, si nada retiene, espera.

    fallo-persistente: el último intento repite los fallos de uno anterior en
    otra base, de esta vuelta o de las previas. Cuenta cualquier clase de
    cierre, también infraestructura: los fallos son el rojo de la suite que
    abrió el diagnóstico, no el corte.
    """
    if fila.estado != "apartada":
        return None
    fase = exp.tren.fase
    ultimo = fila.intentos[-1] if fila.intentos else None
    if (fila.version != VERSION_CONTINUACION or ultimo is None
            or any(i.fin != "apartado" for i in fila.intentos)
            or tuple(i.numero for i in fila.intentos) != tuple(range(len(fila.intentos)))
            or not isinstance(fase, Diagnosticando) or ultimo.tren != exp.tren.id
            or exp.conjunto != fila.conjunto or exp.tren.recibos != fila.recibos):
        return Retener("candidato-no-verificable")
    if previa.conjunto_vigente is False:
        return Cerrar("conjunto-cambiado")
    if previa.conjunto_vigente is not True or previa.autorizado == INCIERTO:
        return None
    if ultimo.fallos and any(i.fallos == ultimo.fallos and i.base != ultimo.base
                             for i in fila.previos + fila.intentos[:-1]):
        return Retener("fallo-persistente")
    numero = ultimo.numero + 1
    usadas = continuaciones_usadas(fila)
    if usadas >= LIMITE_CONTINUACIONES:
        return Retener("continuaciones-agotadas")
    restante = fila.tope_s - fila.gastado_s
    if not restante > 0:
        return Retener("presupuesto-de-conjunto-agotado")
    # Detrás de lo agotado del conjunto: cerrar abriría una vuelta que el conjunto ya no tiene.
    if previa.autorizado is False:
        return Cerrar("autorizacion-retirada")
    if previa.autorizado == APTO_EN_OTRA_BASE:
        return None
    # El tope del conjunto se agota; la política sin presupuesto (o NaN) se espera.
    if not presupuesto_s > 0:
        return None
    saldo = min(presupuesto_s, restante)
    infra = ultimo.clase_fin == "infraestructura"
    # La ventana y el destino son pasajeros: se espera, porque de una retención sólo se sale por juicio.
    if previa.ventana or infra and not previa.destino_listo:
        return None
    politica = exp.identidad_politica if identidad_politica is None else identidad_politica
    huella = huella_continuacion(previa.base, fase, fila.recibos, politica,
                                 ("tras-infra", usadas) if infra else None)
    if huella in fila.huellas:
        return Retener("sin-informacion-nueva")
    c = fase.candidato
    tren = id_continuacion(fila, numero)
    evidencias = tuple("evidencia:" + e.solicitud.id for e in fase.evidencias
                       if not evidencia_vigente(e, fase))
    if (previa.base == c.B and previa.candidato_verificable and previa.ci_vigente
            and politica == exp.identidad_politica):
        return Continuar("reanudar", numero, tren, previa.base, c.C, huella, saldo, evidencias)
    todas = tuple("evidencia:" + e.solicitud.id for e in fase.evidencias)
    return Continuar("rearmar", numero, tren, previa.base, None, huella, saldo,
                     ("suite:" + fase.origen_sha256, "candidato:" + c.C) + todas)


def aplicar_continuacion(fila, decision, ahora):
    if fila.estado != "apartada":
        raise ValueError("continuación no apartada")
    if (isinstance(decision, Retener) and decision.motivo not in get_args(MotivoRetencion)
            or isinstance(decision, Cerrar) and decision.motivo not in MOTIVOS_CIERRE):
        raise ValueError("motivo desconocido")
    if isinstance(decision, Retener):
        return replace(fila, estado="retenida", motivo=decision.motivo, retenida_desde=ahora)
    if isinstance(decision, Cerrar):
        return replace(fila, estado="cerrada", motivo=decision.motivo)
    if not isinstance(decision, Continuar):
        raise TypeError("decisión desconocida")
    if not fila.intentos:
        raise ValueError("fila sin intentos")
    numero = fila.intentos[-1].numero + 1
    if (decision.modo not in get_args(ModoContinuacion) or decision.huella in fila.huellas
            or decision.numero != numero
            or continuaciones_usadas(fila) >= LIMITE_CONTINUACIONES
            or decision.tren != id_continuacion(fila, numero)
            or not 0 < decision.presupuesto_s <= fila.tope_s - fila.gastado_s):
        raise ValueError("continuación ya usada o fuera de límite")
    intento = IntentoContinuacion(numero, decision.tren, decision.modo, decision.base,
                                  decision.candidato, decision.huella, decision.presupuesto_s,
                                  0, None, None, (), decision.invalidados)
    return replace(fila, estado="en-curso", huellas=fila.huellas + (decision.huella,),
                   intentos=fila.intentos + (intento,), motivo=None, retenida_desde=None)


def cerrar_intento(fila, fin, clase_fin, gastado_s, fallos):
    """Un APARTADO devuelve la fila a apartada; cualquier otro fin la cierra."""
    ultimo = fila.intentos[-1]
    if (fila.estado != "en-curso" or ultimo.fin is not None or fin not in get_args(FinIntento)
            or clase_fin not in get_args(ClaseFin)):
        raise ValueError("intento no abierto")
    # El gasto lo valida IntentoContinuacion al construir el intento cerrado.
    cerrado = replace(ultimo, gastado_s=gastado_s, fin=fin, clase_fin=clase_fin,
                      fallos=fallos_canonicos(fallos))
    return replace(fila, estado="apartada" if fin == "apartado" else "cerrada",
                   gastado_s=fila.gastado_s + gastado_s, intentos=fila.intentos[:-1] + (cerrado,))


def sembrar_reanudacion(exp, decision, en_paralelo):
    """Diagnosticando del intento que reanuda: hereda las evidencias vigentes ya pagadas.

    Lo heredado corrió en otro intento, así que se cobra aparte y no absorbe una
    tanda nueva; la infraestructura anterior ya está en el gasto de la fila.
    """
    fase = exp.tren.fase
    if decision.modo != "reanudar":
        raise ValueError("sólo reanudar siembra el diagnóstico")
    vigentes = tuple(e for e in fase.evidencias if evidencia_vigente(e, fase))
    return replace(fase, evidencias=vigentes, heredadas=len(vigentes), costo_infra_s=0,
                   presupuesto_s=costo_atribucion(vigentes, en_paralelo) + decision.presupuesto_s,
                   pendiente=None, reanudaciones=0, esperar_hasta=None, reanudar="",
                   reintentos_lanzador=0, reenganches=0, registro_reenganche="",
                   registro_absuelto="", continua=exp.tren.id)


@dataclass(frozen=True)
class Lanzamiento:
    """La continuación que el tick decidió lanzar, para la rama sin tren activo de reducir."""
    decision: Continuar
    apartado: str  # id del APARTADO que cede sus miembros
    antiguedad: float  # la de la fila, frente al admitida de la cabeza FIFO


# CONTINUADO conserva la custodia mientras su fila vive; al cerrarse la fila, o
# al cerrar el conjunto desde apartada, el lote pasa a LIBERADO y la suelta.
LIBERADO = "LIBERADO"


def continuar_lote(estado, observacion, lanzamiento):
    """(estado, efectos) con el lote de la continuación, o (None, motivo) si no procede.

    El APARTADO pasa a CONTINUADO y sus miembros, con su admitida y su
    recibida, al lote nuevo. Reanudar siembra el diagnóstico y emite su primera
    repetición; si no puede (pausa, cierre o nada que pedir), no lanza, y el
    motivo es el de la retención que el tick escribe. Rearmar recorre el camino
    completo desde Congelado.
    """
    decision = lanzamiento.decision
    apartado = next((t for t in estado.trenes if t.id == lanzamiento.apartado), None)
    if (apartado is None or not isinstance(apartado.fase, Terminal)
            or apartado.fase.resultado != "APARTADO" or apartado.fase.expediente is None
            or any(t.id == decision.tren for t in estado.trenes)
            or {e.entrega.recibo for e in estado.entradas if e.tren == apartado.id} != set(apartado.recibos)):
        return None, "candidato-no-verificable"
    exp = apartado.fase.expediente
    estado = replace(estado, trenes=tuple(
        replace(t, fase=Terminal("CONTINUADO", exp)) if t.id == apartado.id else t for t in estado.trenes),
        entradas=tuple(replace(e, tren=decision.tren) if e.tren == apartado.id else e
                       for e in estado.entradas))
    if decision.modo == "rearmar":
        efectos = []
        estado = programar_armado(estado, Tren(decision.tren, apartado.recibos, Congelado(decision.base)),
                                  efectos)
        return estado, tuple(efectos)
    fase = sembrar_reanudacion(exp, decision, observacion.repeticiones_en_paralelo)
    tren = Tren(decision.tren, apartado.recibos, fase)
    nuevo, iniciales = avanzar_suite(replace(estado, trenes=estado.trenes + (tren,)), tren, observacion)
    sembrado = next(t for t in nuevo.trenes if t.id == tren.id)
    if nuevo.pausa or not isinstance(sembrado.fase, Diagnosticando) or not iniciales:
        agotado = nuevo.pausa is not None and (nuevo.pausa.detalle or "").startswith("presupuesto-agotado")
        return None, "presupuesto-de-conjunto-agotado" if agotado else "sin-informacion-nueva"
    return nuevo, tuple(iniciales)


def liberar(estado, ids):
    """Los lotes ids sueltan la custodia; los miembros de un APARTADO vuelven a la cola."""
    apartados_ids = {t.id for t in estado.trenes if t.id in ids and isinstance(t.fase, Terminal)
                     and t.fase.resultado == "APARTADO"}
    return replace(estado, trenes=tuple(
        replace(t, fase=Terminal(LIBERADO, t.fase.expediente)) if t.id in ids
        and isinstance(t.fase, Terminal) and t.fase.resultado in RESULTADOS_CUSTODIA else t
        for t in estado.trenes), entradas=tuple(
        replace(e, tren=None) if e.tren in apartados_ids else e for e in estado.entradas))


def fin_de_intento(fase):
    """(fin, clase_fin) del intento cuyo lote quedó en fase; None si sigue diagnosticando."""
    if isinstance(fase, (Certificado, Promoviendo)):
        return "certificado", "producto"
    if not isinstance(fase, Terminal):
        return None
    if fase.resultado == "APARTADO":
        return "apartado", "producto"
    if fase.resultado == "ATERRIZADO":
        return "certificado", "producto"
    if fase.resultado == "DEVUELTO":
        return "devuelto", "producto"
    return "cancelado", "infraestructura"


def gasto_al_cerrar(fase, observacion, tren_id):
    """Gasto propio del intento, con la repetición que este paso incorpora al cerrarlo.

    fase es la del lote antes del paso. Si el paso consume la repetición
    pendiente y el lote sale de Diagnosticando, esa evidencia ya no está en
    ninguna fase: se cuenta aquí.
    """
    if not isinstance(fase, Diagnosticando):
        return 0.0
    evidencias = fase.evidencias
    s, r = fase.pendiente, observacion.repeticion
    if (s is not None and observacion.tren_id == tren_id and observacion.reproduccion_id == s.id
            and observacion.suite_intento == intento_suite(fase) and isinstance(r, Repeticion)
            and fase.esperar_hasta is None):
        evidencias = evidencias + (Evidencia(s, r),)
    return gasto_propio(replace(fase, evidencias=evidencias), observacion.repeticiones_en_paralelo)


def armar_intento(fila, base, candidato):
    """El intento rearmado guarda la B y el C con que su lote se armó."""
    ultimo = fila.intentos[-1]
    if (fila.estado != "en-curso" or ultimo.fin is not None or ultimo.candidato is not None
            or not candidato):
        raise ValueError("intento sin armar o ya armado")
    return replace(fila, intentos=fila.intentos[:-1] + (replace(ultimo, base=base, candidato=candidato),))


def cerrar_por_juicio(fila, motivo):
    """Cierre de una fila apartada o retenida por juicio (U6). Limpia retenida_desde.

    Una cerrada con retenida_desde no sirve de anterior (vuelta_cerrada_valida),
    y el conjunto no podría volver a abrirse.
    """
    if fila.estado not in ("apartada", "retenida") or motivo not in MOTIVOS_CIERRE:
        raise ValueError("cierre por juicio fuera de apartada o retenida, o sin motivo de cierre")
    return replace(fila, estado="cerrada", motivo=motivo, retenida_desde=None)


def clave_aviso_continuacion(repo, conjunto, tren, tipo):
    """Clave del aviso de una continuación: por lote, no por número (FA-02 de U1 r3).

    Dos vueltas del mismo conjunto repiten números; sus lotes no.
    """
    return clave("continuacion-aviso", repo, conjunto, tren, tipo)


# Tagged encoding keeps the SQLite/event contract explicit and round-trippable.
_TIPOS = {c.__name__: c for c in (Entrega, Admitido, Retenido, Rechazado, Entrada, Atasco,
          Pausa, Hueco, Decision, Candidato, ConflictoCadena, RamaOcupada, Aterrizado, EnBase, NoLlegado, EscritorExterno,
          Incierto, EsperaPrevia, BloqueoPrevia, VentanaAutorizada, Fallo, Completo, Incompleto, RechazoLanzador, Atribucion, Congelado,
          Armado, EsperandoCI, Corriendo, Certificado, Diagnosticando,
          Promoviendo, Terminal, Expediente, Tren, Estado, Efecto, Intento, UnidadRepetida,
          Repeticion, Reproduccion, Evidencia, Causa, ResultadoCI,
          Continuacion, IntentoContinuacion, Continuar, Lanzamiento)}


def datos(valor):
    from dataclasses import fields, is_dataclass
    if is_dataclass(valor):
        return dict({"_tipo": type(valor).__name__},
                    **{f.name: datos(getattr(valor, f.name)) for f in fields(valor)
                       # Conservar payloads históricos de sombra/custodia.
                       if not (isinstance(valor, Estado) and f.name == "recuperar_main")
                       and not (isinstance(valor, Entrada) and f.name in (
                                   "partida", "rearmada", "particion", "rearme_ci",
                                   "ci_ref_nueva", "aplazada_en_base", "prefijo_en_conflicto",
                                   "relegada_en_base", "relegaciones", "ultimo_atasco", "solo_por_atasco")
                               and not getattr(valor, f.name))
                       and not (isinstance(valor, Pausa) and f.name == "relegable" and valor.relegable)
                       and not (isinstance(valor, Estado) and f.name == "relegaciones_sin_atribucion"
                                and not valor.relegaciones_sin_atribucion)
                       and not (isinstance(valor, Tren) and f.name == "relanzamientos_automaticos"
                                and not valor.relanzamientos_automaticos)
                       and not (isinstance(valor, Tren) and f.name == "fase_desde" and valor.fase_desde is None)
                       and not (isinstance(valor, Tren) and f.name == "ancla_margen_ci"
                                and valor.ancla_margen_ci is None)
                       and not (isinstance(valor, Tren) and f.name == "infraestructura_en_fase"
                                and not valor.infraestructura_en_fase)
                       and not (isinstance(valor, ResultadoCI) and f.name == "infraestructura"
                                and not valor.infraestructura)
                       and not (isinstance(valor, EsperandoCI) and f.name == "suite_solicitada"
                                and not valor.suite_solicitada)
                       and not (isinstance(valor, (Corriendo, Diagnosticando))
                                and f.name == "registro_absuelto" and not valor.registro_absuelto)
                       and not (isinstance(valor, RechazoLanzador) and f.name == "relanzable"
                                and valor.relanzable)
                       and not (isinstance(valor, Diagnosticando) and f.name == "origen_sha256"
                                and not valor.origen_sha256)
                       and not (isinstance(valor, Diagnosticando) and f.name == "continua"
                                and valor.continua is None)
                       and not (isinstance(valor, Diagnosticando) and f.name == "heredadas"
                                and not valor.heredadas)
                       and not (isinstance(valor, Terminal) and f.name == "expediente"
                                and valor.expediente is None)
                       and not (isinstance(valor, VistaPR) and f.name in ("dependencias", "base_dependencias")
                                and getattr(valor, f.name) in (None, ""))
                       and not (isinstance(valor, VistaPR) and f.name == "ventana"
                                and valor.ventana is None)
                       and not (isinstance(valor, VistaPR) and f.name == "apto_en_otra_base"
                                and not valor.apto_en_otra_base)
                       and not (isinstance(valor, Certificado) and f.name in
                                ("ci_pendiente_desde", "ci_ilegible_desde") and getattr(valor, f.name) is None)
                       and not (isinstance(valor, (EsperaPrevia, BloqueoPrevia)) and f.name == "ci" and valor.ci is None)
                       and not (isinstance(valor, Promoviendo) and f.name == "reintento_autorizado"
                                and not valor.reintento_autorizado)
                       and not (f.name == "caducidades" and not valor.caducidades)
                       and not (f.name == "tren_externo" and valor.tren_externo is None)
                       and not (isinstance(valor, UnidadRepetida) and f.name == "existe"
                                and valor.existe)
                       and not (isinstance(valor, Observacion) and
                                f.name == "rechazos_push" and valor.rechazos_push is None)
                       and not (isinstance(valor, Observacion) and
                                f.name == "continuacion" and valor.continuacion is None)
                       and not (f.name in ("hasta", "hueco", "minutos", "tren_pausa", "pausa_diferida", "aparicion")
                                and getattr(valor, f.name) is None)})
    if isinstance(valor, tuple):
        return [datos(v) for v in valor]
    return valor.value if isinstance(valor, Enum) else valor


def desde_datos(valor):
    if isinstance(valor, list):
        return tuple(desde_datos(v) for v in valor)
    if isinstance(valor, dict):
        tipo = _TIPOS[valor["_tipo"]]
        kwargs = {k: desde_datos(v) for k, v in valor.items() if k != "_tipo"}
        if tipo is Expediente and "liberado" in kwargs:
            kwargs["inconcluso"] = kwargs.pop("liberado")
        if tipo is EsperaPrevia:
            kwargs.pop("ancla_margen_ci", None)  # Resultado de promoción anterior en el outbox.
        if tipo in (Retenido, Rechazado):
            kwargs["motivo"] = Motivo(kwargs["motivo"])
        return tipo(**kwargs)
    return valor
