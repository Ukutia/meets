"""CAF (Código de Autorización de Folios): el XML que entrega el SII con un
rango de folios y la llave privada con que se timbra (TED) cada documento.

El XML trae la llave privada, así que se guarda cifrado (Fernet) con una clave
derivada de SII_CAF_KEY o, si no está, de SECRET_KEY. Cambiar esa clave deja
los CAF guardados ilegibles: hay que volver a subirlos.

Los folios se reservan con select_for_update: nunca se repite ni se salta uno.
"""
import base64
import hashlib
import os
from dataclasses import dataclass
from datetime import date

from cryptography.fernet import Fernet, InvalidToken
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding
from django.conf import settings
from django.db import IntegrityError, transaction
from lxml import etree

from . import SIIError


def _fernet():
    secreto = os.environ.get('SII_CAF_KEY') or settings.SECRET_KEY
    return Fernet(base64.urlsafe_b64encode(hashlib.sha256(f'caf:{secreto}'.encode()).digest()))


def cifrar(xml_bytes):
    return _fernet().encrypt(xml_bytes).decode()


def descifrar(texto):
    try:
        return _fernet().decrypt(texto.encode())
    except InvalidToken as e:
        raise SIIError('No se pudo leer el CAF guardado (¿cambió SII_CAF_KEY o SECRET_KEY?). Vuelve a subirlo.') from e


def _plano(el):
    """Quita los espacios entre etiquetas (el CAF viene indentado); así el
    timbre se calcula sobre lo mismo que queda en el documento."""
    for e in el.iter():
        if e.text is not None and not e.text.strip():
            e.text = None
        if e.tail is not None and not e.tail.strip():
            e.tail = None
    return el


@dataclass
class DatosCAF:
    tipo: int
    rut_emisor: str
    desde: int
    hasta: int
    fecha_autorizacion: date
    caf: etree._Element          # el nodo <CAF> que va dentro del TED
    llave: object                # llave privada RSA para timbrar


def leer(xml_bytes):
    """Valida y desarma un archivo CAF. Lanza SIIError si no sirve."""
    try:
        raiz = etree.fromstring(xml_bytes, etree.XMLParser(remove_blank_text=True))
    except etree.XMLSyntaxError as e:
        raise SIIError('El archivo no es un CAF válido (XML ilegible)') from e
    caf = raiz.find('CAF')
    if raiz.tag != 'AUTORIZACION' or caf is None:
        raise SIIError('El archivo no es un CAF del SII (falta AUTORIZACION/CAF)')
    da = caf.find('DA')
    try:
        datos = DatosCAF(
            tipo=int(da.findtext('TD')), rut_emisor=da.findtext('RE').strip().upper(),
            desde=int(da.findtext('RNG/D')), hasta=int(da.findtext('RNG/H')),
            fecha_autorizacion=date.fromisoformat(da.findtext('FA').strip()),
            caf=_plano(caf),
            llave=serialization.load_pem_private_key(raiz.findtext('RSASK').strip().encode(), password=None),
        )
    except (AttributeError, TypeError, ValueError) as e:
        raise SIIError(f'El CAF está incompleto o dañado: {e}') from e
    if datos.desde > datos.hasta:
        raise SIIError('El CAF tiene un rango de folios inválido')
    # La llave privada tiene que calzar con la pública que firmó el SII (RSAPK).
    pub = datos.llave.public_key().public_numbers()
    modulo = int.from_bytes(base64.b64decode(da.findtext('RSAPK/M')), 'big')
    if pub.n != modulo:
        raise SIIError('La llave privada del CAF no corresponde a su llave pública')
    return datos


def timbrar(llave, datos_bytes):
    """Firma RSA-SHA1 del DD del timbre (FRMT), en base64."""
    return base64.b64encode(llave.sign(datos_bytes, padding.PKCS1v15(), hashes.SHA1())).decode()


def guardar(xml_bytes, ambiente, rut_empresa, usuario=None):
    """Registra un CAF subido. Debe ser de la empresa."""
    from ..models import CAF
    from ..sii import normalizar_rut
    datos = leer(xml_bytes)
    if rut_empresa and normalizar_rut(datos.rut_emisor) != normalizar_rut(rut_empresa):
        raise SIIError(f'El CAF es del RUT {datos.rut_emisor}, no de la empresa ({rut_empresa})')
    try:
        return CAF.objects.create(
            tipo=datos.tipo, ambiente=ambiente, rut_emisor=datos.rut_emisor, desde=datos.desde, hasta=datos.hasta,
            siguiente=datos.desde, fecha_autorizacion=datos.fecha_autorizacion, xml_cifrado=cifrar(xml_bytes),
            usuario=usuario)
    except IntegrityError as e:
        raise SIIError(f'Ese CAF (folios {datos.desde}-{datos.hasta}) ya estaba cargado') from e


def reservar_folio(tipo, ambiente, rut_emisor):
    """Toma el siguiente folio libre. Debe llamarse dentro de una transacción:
    si la transacción se revierte, el folio vuelve a quedar libre.
    Devuelve (DatosCAF, folio)."""
    from ..models import CAF
    if not transaction.get_connection().in_atomic_block:
        raise RuntimeError('reservar_folio debe correr dentro de transaction.atomic()')
    from django.db.models import F
    caf = (CAF.objects.select_for_update()
           .filter(tipo=tipo, ambiente=ambiente, rut_emisor__iexact=rut_emisor, siguiente__lte=F('hasta'))
           .order_by('desde').first())
    if not caf:
        raise SIIError(f'No quedan folios de tipo {tipo} en {ambiente}: sube un CAF nuevo')
    folio = caf.siguiente
    caf.siguiente = folio + 1
    caf.save(update_fields=['siguiente'])
    return leer(descifrar(caf.xml_cifrado)), folio
