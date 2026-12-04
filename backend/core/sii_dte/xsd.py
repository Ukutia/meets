"""Validación contra los esquemas XML oficiales del SII.

Los .xsd (EnvioBOLETA_v11.xsd, DTE_v10.xsd, SiiTypes_v10.xsd,
xmldsignature_v10.xsd, …) se descargan de sii.cl y se dejan en
core/sii_dte/xsd/ (o en la carpeta que diga SII_XSD_DIR). Si no están, la
validación se omite y se avisa: no bloquea la emisión, pero la certificación
no debería hacerse sin ellos.
"""
import logging
import os
from functools import lru_cache
from pathlib import Path

from lxml import etree

from . import SIIError

log = logging.getLogger(__name__)
CARPETA = Path(__file__).resolve().parent / 'xsd'
ENVIO_BOLETA = 'EnvioBOLETA_v11.xsd'


def carpeta():
    return Path(os.environ.get('SII_XSD_DIR') or CARPETA)


def disponible(nombre=ENVIO_BOLETA):
    return (carpeta() / nombre).is_file()


@lru_cache(maxsize=8)
def _esquema(ruta):
    try:
        return etree.XMLSchema(etree.parse(ruta))
    except (etree.XMLSchemaParseError, etree.XMLSyntaxError, OSError) as e:
        raise SIIError(f'No se pudo cargar el esquema {Path(ruta).name}: {e}') from e


def validar(nodo, nombre=ENVIO_BOLETA):
    """True si valida, None si no hay esquema; lanza SIIError con el primer
    error si no valida."""
    if not disponible(nombre):
        log.warning('Sin esquema %s en %s: el XML no se valida', nombre, carpeta())
        return None
    esquema = _esquema(str(carpeta() / nombre))
    # Se valida una copia reparseada: así se valida lo mismo que se envía.
    if esquema.validate(etree.fromstring(etree.tostring(nodo))):
        return True
    err = esquema.error_log.filter_from_errors()[0] if esquema.error_log.filter_from_errors() else esquema.error_log.last_error
    raise SIIError(f'El XML no cumple el esquema del SII (línea {err.line}): {err.message}')
