"""Selección desde la configuración privada de cada repositorio."""
from pathlib import Path

from adaptadores.hasito import ESPERA_BOAT_S as ESPERA_BOAT_HASITO_S, Hasito
from ledger import directorio_estado
from operador import checkout_configurado

# Caja y mitote hablan el contrato de Hasito (suite-resultado@1); sólo cambia su estado.
CONTRATO_HASITO = ('hasito', 'caja', 'mitote')


def seleccionar(config, git):
    nombre = config.get('adaptador', 'hasito')
    if nombre not in CONTRATO_HASITO + ('jale',):
        raise ValueError('adaptador desconocido')
    lanzador = config.get('lanzador', config.get('lanzador_hasito') if nombre == 'hasito' else None)
    if lanzador is None and nombre == 'hasito':
        return None
    if not isinstance(lanzador, str) or not Path(lanzador).is_absolute():
        raise ValueError('lanzador debe ser ruta absoluta')
    resolver = checkout_configurado(config) is None
    if nombre in CONTRATO_HASITO:
        return Hasito(lanzador, git, estado=directorio_estado() / nombre, resolver_lanzador=resolver,
                      prelanzar=config.get('prelanzar', False) if nombre == 'hasito' else False,
                      reserva_boat=config.get('reserva_boat', False) if nombre == 'hasito' else False,
                      boat_esperar_s=config.get('boat_esperar_s', ESPERA_BOAT_HASITO_S)
                      if nombre == 'hasito' else ESPERA_BOAT_HASITO_S,
                      suite_cancelable=nombre == 'hasito')
    from adaptadores.jale import ESPERA_BOAT_S, PLAZO_79_S, Jale, MODOS
    from adaptadores.salud_desk import GRUPOS_DESK
    return Jale(lanzador, git, host=config.get('host', 'auto'), modos=config.get('modos', MODOS),
                resolver_lanzador=resolver, prelanzar=config.get('prelanzar', False),
                boat_esperar_s=config.get('boat_esperar_s', ESPERA_BOAT_S),
                boat_esperar_no_sano_s=config.get('boat_esperar_no_sano_s'),
                desk_host=config.get('desk_host', 'desk'),
                desk_grupos=config.get('desk_grupos', GRUPOS_DESK),
                repeticiones_paralelas=config.get('repeticiones_paralelas', 1),
                deduplica_clave=config.get('deduplica_clave', ()),
                plazo_79_s=config.get('plazo_79_s', PLAZO_79_S))
