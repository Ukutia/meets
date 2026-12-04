"""Armado del XML de una boleta electrónica (DTE 39) y de su sobre de envío.

    <DTE version="1.0" xmlns="http://www.sii.cl/SiiDte">
      <Documento ID="MYM_T39F123">
        <Encabezado>…</Encabezado> <Detalle>…</Detalle>
        <TED version="1.0"><DD>… <CAF/> <TSTED/></DD><FRMT/></TED>
        <TmstFirma/>
      </Documento>
      <Signature/>            ← certificado digital, URI="#MYM_T39F123"
    </DTE>

    <EnvioBOLETA version="1.0" xmlns="http://www.sii.cl/SiiDte">
      <SetDTE ID="SetDoc"><Caratula/> <DTE/>…</SetDTE>
      <Signature/>            ← URI="#SetDoc"
    </EnvioBOLETA>

Reglas que exige el SII y que este módulo cuida:
- ISO-8859-1: los textos se limpian de caracteres fuera de Latin-1.
- El timbre (FRMT) se calcula sobre el DD sin espacios entre etiquetas y sin
  namespace, firmado con la llave del CAF.
- La firma usa C14N inclusivo, así que el sobre no declara namespaces extra
  (ni xsi:schemaLocation): si los declarara, la firma del DTE dejaría de calzar.

Las estructuras siguen el formato de los esquemas EnvioBOLETA_v11.xsd del SII.
Falta validarlas contra esos XSD (se hará al descargarlos para la certificación).
"""
import copy
from datetime import datetime
from zoneinfo import ZoneInfo

from lxml import etree

from . import caf as caf_mod
from . import firma

SII = 'http://www.sii.cl/SiiDte'
ZONA = ZoneInfo('America/Santiago')
RUT_SII = '60803000-K'  # receptor de los envíos: el propio SII


def _q(tag):
    return f'{{{SII}}}{tag}'


def texto(valor, largo=None):
    """Texto apto para ISO-8859-1, sin saltos de línea, recortado."""
    t = ' '.join(str(valor).split()).encode('latin-1', 'ignore').decode('latin-1')
    return t[:largo] if largo else t


def _sub(padre, tag, valor=None, **attrs):
    el = etree.SubElement(padre, _q(tag), **attrs)
    if valor is not None:
        el.text = str(valor)
    return el


def ahora():
    return datetime.now(ZONA).strftime('%Y-%m-%dT%H:%M:%S')


def _en_namespace(el):
    """Copia un nodo sin namespace (el CAF) al namespace del SII."""
    nuevo = copy.deepcopy(el)
    for e in nuevo.iter():
        e.tag = _q(etree.QName(e).localname)
    return nuevo


def _sin_namespace(el):
    """El DD tal como se timbra: sin namespace, sin espacios, en ISO-8859-1."""
    plano = copy.deepcopy(el)
    for e in plano.iter():
        e.tag = etree.QName(e).localname
    etree.cleanup_namespaces(plano)
    return etree.tostring(plano, encoding='ISO-8859-1', xml_declaration=False)


def ted(datos_caf, folio, fecha, rut_receptor, razon_receptor, monto, primer_item, tsted=None):
    """Arma el Timbre Electrónico (TED) ya firmado con la llave del CAF."""
    nodo = etree.Element(_q('TED'), version='1.0', nsmap={None: SII})
    dd = _sub(nodo, 'DD')
    _sub(dd, 'RE', datos_caf.rut_emisor)
    _sub(dd, 'TD', datos_caf.tipo)
    _sub(dd, 'F', folio)
    _sub(dd, 'FE', fecha)
    _sub(dd, 'RR', rut_receptor)
    _sub(dd, 'RSR', texto(razon_receptor or 'Sin nombre', 40))
    _sub(dd, 'MNT', monto)
    _sub(dd, 'IT1', texto(primer_item, 40))
    dd.append(_en_namespace(datos_caf.caf))
    _sub(dd, 'TSTED', tsted or ahora())
    _sub(nodo, 'FRMT', caf_mod.timbrar(datos_caf.llave, _sin_namespace(dd)), algoritmo='SHA1withRSA')
    return nodo


def dd_bytes(ted_nodo):
    """El DD del timbre como se firmó (para verificarlo o para el PDF417)."""
    return _sin_namespace(ted_nodo.find(_q('DD')))


def boleta(datos, datos_caf, folio, cert, emisor, tmst=None):
    """DTE 39 firmado. `datos` es el dict de core.boletas.dte_boleta (Encabezado
    con IdDoc/Receptor/Totales y Detalle); `emisor` = {rut, razon_social, giro,
    direccion, comuna}. Devuelve el elemento <DTE>."""
    enc = datos['Encabezado']
    fecha = enc['IdDoc']['FchEmis']
    tmst = tmst or ahora()
    raiz = etree.Element(_q('DTE'), version='1.0', nsmap={None: SII})
    doc = _sub(raiz, 'Documento', ID=f'MYM_T39F{folio}')
    e = _sub(doc, 'Encabezado')
    iddoc = _sub(e, 'IdDoc')
    _sub(iddoc, 'TipoDTE', 39)
    _sub(iddoc, 'Folio', folio)
    _sub(iddoc, 'FchEmis', fecha)
    _sub(iddoc, 'IndServicio', enc['IdDoc'].get('IndServicio', 3))
    em = _sub(e, 'Emisor')
    _sub(em, 'RUTEmisor', emisor['rut'])
    _sub(em, 'RznSocEmisor', texto(emisor['razon_social'], 100))
    _sub(em, 'GiroEmisor', texto(emisor['giro'], 80))
    if emisor.get('direccion'):
        _sub(em, 'DirOrigen', texto(emisor['direccion'], 70))
    if emisor.get('comuna'):
        _sub(em, 'CmnaOrigen', texto(emisor['comuna'], 20))
    rec = _sub(e, 'Receptor')
    _sub(rec, 'RUTRecep', enc['Receptor']['RUTRecep'])
    if enc['Receptor'].get('RznSocRecep'):
        _sub(rec, 'RznSocRecep', texto(enc['Receptor']['RznSocRecep'], 100))
    tot = _sub(e, 'Totales')
    for campo in ('MntNeto', 'IVA', 'MntTotal'):
        _sub(tot, campo, enc['Totales'][campo])
    for linea in datos['Detalle']:
        det = _sub(doc, 'Detalle')
        _sub(det, 'NroLinDet', linea['NroLinDet'])
        _sub(det, 'NmbItem', texto(linea['NmbItem'], 80))
        _sub(det, 'QtyItem', linea['QtyItem'])
        _sub(det, 'PrcItem', linea['PrcItem'])
        _sub(det, 'MontoItem', linea['MontoItem'])
    doc.append(ted(datos_caf, folio, fecha, enc['Receptor']['RUTRecep'],
                   enc['Receptor'].get('RznSocRecep'), enc['Totales']['MntTotal'],
                   datos['Detalle'][0]['NmbItem'], tsted=tmst))
    _sub(doc, 'TmstFirma', tmst)
    firma.firmar(raiz, cert, referencia=doc)
    return raiz


def a_texto(el):
    return etree.tostring(el, encoding='ISO-8859-1', xml_declaration=True).decode('latin-1')


def desde_texto(xml):
    return etree.fromstring(xml.encode('latin-1'))


def envio_boleta(dtes, cert, rut_emisor, rut_envia, fecha_resolucion, numero_resolucion, tmst=None):
    """Sobre EnvioBOLETA firmado con uno o más DTE ya firmados."""
    raiz = etree.Element(_q('EnvioBOLETA'), version='1.0', nsmap={None: SII})
    set_dte = _sub(raiz, 'SetDTE', ID='SetDoc')
    car = _sub(set_dte, 'Caratula', version='1.0')
    _sub(car, 'RutEmisor', rut_emisor)
    _sub(car, 'RutEnvia', rut_envia)
    _sub(car, 'RutReceptor', RUT_SII)
    _sub(car, 'FchResol', fecha_resolucion)
    _sub(car, 'NroResol', numero_resolucion)
    _sub(car, 'TmstFirmaEnv', tmst or ahora())
    conteo = {}
    for d in dtes:
        tipo = d.findtext(f'.//{_q("TipoDTE")}')
        conteo[tipo] = conteo.get(tipo, 0) + 1
    for tipo, n in sorted(conteo.items()):
        sub = _sub(car, 'SubTotDTE')
        _sub(sub, 'TpoDTE', tipo)
        _sub(sub, 'NroDTE', n)
    for d in dtes:
        set_dte.append(copy.deepcopy(d))
    firma.firmar(raiz, cert, referencia=set_dte)
    return raiz
