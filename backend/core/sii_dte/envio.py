"""Envío de boletas electrónicas al SII por su API REST de boletas (distinta
de la SOAP de facturas): semilla -> token -> envío del EnvioBOLETA -> estado.

Hosts según el instructivo técnico de boleta electrónica del SII; se
confirman en la etapa de certificación:
- certificación: apicert.sii.cl (semilla, token, consultas) y pangal.sii.cl (envío)
- producción:    api.sii.cl y rahue.sii.cl

Transporte (SII_ENVIO_BOLETA): 'rest' (API de boletas) o 'soap' (upload de
facturas, DTEUpload + QueryEstUp). Por defecto 'soap' en certificación, porque
el set de pruebas de boletas se ha enviado por esa vía, y 'rest' en producción.
Track ID de boletas: hasta 15 dígitos.

NO VERIFICADO contra el SII real: hosts, rutas y formato de respuestas.
"""
import json
import os
import urllib.error
import urllib.request
import uuid
from xml.sax.saxutils import escape

from django.core.cache import cache
from lxml import etree

from . import SIIError, auth, certificado

HOSTS = {
    'certificacion': {'api': 'apicert.sii.cl', 'envio': 'pangal.sii.cl'},
    'produccion': {'api': 'api.sii.cl', 'envio': 'rahue.sii.cl'},
}
TIMEOUT = 60
DURACION_TOKEN = 30 * 60
# El SII rechaza clientes sin un User-Agent "de navegador".
USER_AGENT = 'Mozilla/4.0 ( compatible; PROG 1.0; Windows NT)'
RUTA = '/recursos/v1/boleta.electronica'

# Estados del envío (consulta por track ID).
ESTADOS_ENVIO = {
    'REC': 'Recibido', 'EPR': 'Procesado', 'CRT': 'Carátula OK', 'FOK': 'Firma OK',
    'PRD': 'En proceso', 'RCH': 'Rechazado', 'RCO': 'Rechazado por consistencia',
    'VOF': 'Archivo inválido', 'RFR': 'Rechazado por firma', 'RPR': 'Aceptado con reparos',
    'RPT': 'Repetido', 'RSC': 'Rechazado por schema', 'SOK': 'Schema OK', 'RCT': 'Rechazado por carátula',
}


def ambiente():
    a = os.environ.get('SII_AMBIENTE', 'certificacion').strip().lower()
    if a not in HOSTS:
        raise SIIError(f'SII_AMBIENTE inválido: {a!r} (usa certificacion o produccion)')
    return a


def _pedir(metodo, url, cuerpo=None, encabezados=None):
    req = urllib.request.Request(url, data=cuerpo, method=metodo,
                                 headers={'User-Agent': USER_AGENT, 'Accept': 'application/json', **(encabezados or {})})
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT) as r:
            return r.read()
    except urllib.error.HTTPError as e:
        detalle = e.read()[:300].decode('utf-8', 'replace')
        raise SIIError(f'El SII respondió {e.code}: {detalle}') from e
    except (urllib.error.URLError, TimeoutError) as e:
        raise SIIError(f'No se pudo conectar con el SII: {e}') from e


def _xml(datos, paso):
    try:
        xml = etree.fromstring(datos)
    except etree.XMLSyntaxError as e:
        raise SIIError(f'Respuesta ilegible del SII en {paso}') from e
    auth._revisar(xml, paso)
    return xml


def token(amb=None, forzar=False):
    amb = amb or ambiente()
    clave = f'sii-token-boleta-{amb}'
    if not forzar and (t := cache.get(clave)):
        return t
    api = HOSTS[amb]['api']
    semilla = auth._campo(_xml(_pedir('GET', f'https://{api}{RUTA}.semilla'), 'la semilla'), 'SEMILLA')
    firmado = auth.xml_token(semilla, certificado.cargar())
    xml = _xml(_pedir('POST', f'https://{api}{RUTA}.token', firmado.encode(),
                      {'Content-Type': 'application/xml'}), 'el certificado')
    t = auth._campo(xml, 'TOKEN')
    if not t:
        raise SIIError('El SII no entregó token')
    cache.set(clave, t, DURACION_TOKEN)
    return t


def _rut_dv(rut):
    numero, dv = rut.replace('.', '').upper().split('-')
    return numero, dv


def _multipart(campos, nombre_archivo, contenido):
    limite = uuid.uuid4().hex
    partes = []
    for k, v in campos.items():
        partes.append(f'--{limite}\r\nContent-Disposition: form-data; name="{k}"\r\n\r\n{v}\r\n'.encode())
    partes.append((f'--{limite}\r\nContent-Disposition: form-data; name="archivo"; filename="{escape(nombre_archivo)}"\r\n'
                   'Content-Type: application/xml\r\n\r\n').encode() + contenido + b'\r\n')
    partes.append(f'--{limite}--\r\n'.encode())
    return b''.join(partes), f'multipart/form-data; boundary={limite}'


def enviar(xml_envio, rut_emisor, rut_envia, amb=None):
    """Sube un EnvioBOLETA (bytes ISO-8859-1). Devuelve el track ID."""
    amb = amb or ambiente()
    if transporte(amb) == 'soap':
        return _enviar_soap(xml_envio, rut_emisor, rut_envia, amb)
    rut_e, dv_e = _rut_dv(rut_emisor)
    rut_s, dv_s = _rut_dv(rut_envia)
    cuerpo, tipo = _multipart({'rutSender': rut_s, 'dvSender': dv_s, 'rutCompany': rut_e, 'dvCompany': dv_e},
                              f'envio-{rut_e}.xml', xml_envio)
    url = f'https://{HOSTS[amb]["envio"]}{RUTA}.envio'
    for intento in (1, 2):
        try:
            datos = _pedir('POST', url, cuerpo, {'Content-Type': tipo, 'Cookie': f'TOKEN={token(amb, forzar=intento == 2)}'})
            break
        except SIIError as e:
            if intento == 2 or ' 401' not in f' {e}':
                raise
    try:
        r = json.loads(datos)
    except ValueError as e:
        raise SIIError('Respuesta ilegible del SII al enviar') from e
    track = r.get('trackid') or r.get('trackId')
    if not track:
        raise SIIError(f'El SII no entregó track ID: {r}')
    return str(track)


def estado_envio(rut_emisor, track_id, amb=None):
    """Estado de un envío. Devuelve el JSON del SII más 'glosa' legible."""
    amb = amb or ambiente()
    if transporte(amb) == 'soap':
        return _estado_soap(rut_emisor, track_id, amb)
    rut_e, dv_e = _rut_dv(rut_emisor)
    url = f'https://{HOSTS[amb]["api"]}{RUTA}.envio/{rut_e}-{dv_e}-{track_id}'
    datos = _pedir('GET', url, encabezados={'Cookie': f'TOKEN={token(amb)}'})
    try:
        r = json.loads(datos)
    except ValueError as e:
        raise SIIError('Respuesta ilegible del SII al consultar el envío') from e
    r['glosa'] = ESTADOS_ENVIO.get(r.get('estado', ''), r.get('estado', 'Desconocido'))
    return r


# --- Transporte SOAP (upload de facturas), usado en certificación ----------

HOSTS_SOAP = {'certificacion': 'maullin.sii.cl', 'produccion': 'palena.sii.cl'}
ESTADOS_UPLOAD = {'0': 'Upload OK', '1': 'El enviador no tiene permiso', '2': 'Error en tamaño del archivo',
                  '3': 'Archivo cortado', '5': 'No está autenticado', '6': 'La empresa no está autorizada',
                  '7': 'Esquema inválido', '8': 'Firma del documento', '9': 'Sistema bloqueado'}


def transporte(amb=None):
    amb = amb or ambiente()
    t = os.environ.get('SII_ENVIO_BOLETA', '').strip().lower()
    if t in ('rest', 'soap'):
        return t
    return 'soap' if amb == 'certificacion' else 'rest'


def _enviar_soap(xml_envio, rut_emisor, rut_envia, amb):
    rut_e, dv_e = _rut_dv(rut_emisor)
    rut_s, dv_s = _rut_dv(rut_envia)
    cuerpo, tipo = _multipart({'rutSender': rut_s, 'dvSender': dv_s, 'rutCompany': rut_e, 'dvCompany': dv_e},
                              f'envio-{rut_e}.xml', xml_envio)
    url = f'https://{HOSTS_SOAP[amb]}/cgi_dte/UPL/DTEUpload'
    datos = _pedir('POST', url, cuerpo, {'Content-Type': tipo, 'Cookie': f'TOKEN={auth.token(amb)}'})
    try:
        xml = etree.fromstring(datos)
    except etree.XMLSyntaxError as e:
        raise SIIError('Respuesta ilegible del SII al subir el envío') from e
    estado = (xml.findtext('.//STATUS') or '').strip()
    if estado != '0':
        raise SIIError(f'El SII rechazó el envío: {ESTADOS_UPLOAD.get(estado, "estado " + estado)}')
    track = (xml.findtext('.//TRACKID') or '').strip()
    if not track:
        raise SIIError('El SII no entregó track ID')
    return track


def _estado_soap(rut_emisor, track_id, amb):
    rut_e, dv_e = _rut_dv(rut_emisor)
    xml = auth._soap(f'https://{HOSTS_SOAP[amb]}/DTEWS/QueryEstUp.jws',
                     f'<getEstUp><RutCompania>{rut_e}</RutCompania><DvCompania>{dv_e}</DvCompania>'
                     f'<TrackId>{escape(str(track_id))}</TrackId><Token>{escape(auth.token(amb))}</Token></getEstUp>')
    estado = auth._campo(xml, 'ESTADO')
    return {'estado': estado, 'glosa': auth._campo(xml, 'GLOSA') or ESTADOS_ENVIO.get(estado, estado),
            'informados': auth._campo(xml, 'INFORMADOS'), 'aceptados': auth._campo(xml, 'ACEPTADOS'),
            'rechazados': auth._campo(xml, 'RECHAZADOS'), 'reparos': auth._campo(xml, 'REPAROS')}
