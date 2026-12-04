"""Representación impresa de la boleta (formato rollo de 80 mm) con el timbre
electrónico en PDF417.

Del impreso exige el SII: datos del emisor, recuadro con RUT / tipo / folio /
unidad del SII, timbre PDF417 del TED con la leyenda «Timbre Electrónico SII»,
la resolución («Res. N° X de AAAA») y, en boletas, el sitio donde verificarla.

PDF417: nivel de seguridad 5. Necesita `pdf417gen` (y Pillow, reportlab).
"""
import io
import os

from . import SIIError, dte

ANCHO_MM = 80


def url_verificacion():
    url = os.environ.get('SII_URL_VERIFICACION', '').strip()
    if url:
        return url
    host = os.environ.get('RAILWAY_STATIC_URL') or os.environ.get('RAILWAY_PUBLIC_DOMAIN') or ''
    return f'https://{host}/verificar/' if host else '/verificar/'


def ted_bytes(nodo_dte):
    """El TED completo, sin namespace y en ISO-8859-1: lo que va en el PDF417."""
    ted = nodo_dte.find(f'.//{{{dte.SII}}}TED')
    if ted is None:
        raise SIIError('El documento no tiene timbre (TED)')
    return dte._sin_namespace(ted)


def imagen_timbre(nodo_dte):
    try:
        from pdf417gen import encode, render_image
    except ImportError as e:
        raise SIIError('Falta instalar pdf417gen para generar el timbre PDF417') from e
    codigos = encode(ted_bytes(nodo_dte), columns=12, security_level=5)
    return render_image(codigos, scale=2, ratio=3, padding=4)


def _n(valor):
    return f'${int(valor):,}'.replace(',', '.')


def generar(doc, cfg):
    """PDF (bytes) de un DocumentoTributario emitido directo al SII."""
    from reportlab.lib.units import mm
    from reportlab.lib.utils import ImageReader
    from reportlab.pdfgen import canvas

    nodo = dte.desde_texto(doc.xml)
    q = lambda tag: f'{{{dte.SII}}}{tag}'  # noqa: E731
    enc = nodo.find(f'.//{q("Encabezado")}')
    emisor = enc.find(q('Emisor'))
    receptor = enc.find(q('Receptor'))
    detalle = nodo.findall(f'.//{q("Detalle")}')
    timbre = imagen_timbre(nodo)

    ancho = ANCHO_MM * mm
    margen = 4 * mm
    util = ancho - 2 * margen
    alto_timbre = util * timbre.height / timbre.width
    alto = (120 + 7 * len(detalle)) * mm + alto_timbre
    buf = io.BytesIO()
    c = canvas.Canvas(buf, pagesize=(ancho, alto))
    c.setTitle(f'Boleta electrónica N° {doc.folio}')
    y = alto - margen

    def linea(texto, tam=8, negrita=False, centro=True, salto=4.2):
        nonlocal y
        c.setFont('Helvetica-Bold' if negrita else 'Helvetica', tam)
        if centro:
            c.drawCentredString(ancho / 2, y - tam * 0.35 * mm, texto)
        else:
            c.drawString(margen, y - tam * 0.35 * mm, texto)
        y -= salto * mm

    # Recuadro RUT / tipo / folio (rojo, como exige el SII).
    c.setStrokeColorRGB(0.8, 0, 0)
    c.setFillColorRGB(0.8, 0, 0)
    c.setLineWidth(1.2)
    c.rect(margen + 6 * mm, y - 19 * mm, util - 12 * mm, 19 * mm)
    y -= 4 * mm
    linea(f'R.U.T.: {emisor.findtext(q("RUTEmisor"))}', 9, True)
    linea('BOLETA ELECTRÓNICA', 9, True)
    linea(f'N° {doc.folio}', 9, True)
    y -= 2 * mm
    linea(f'S.I.I. - {(emisor.findtext(q("CmnaOrigen")) or "").upper()}', 8, True)
    c.setFillColorRGB(0, 0, 0)
    c.setStrokeColorRGB(0, 0, 0)
    y -= 1 * mm
    linea(emisor.findtext(q('RznSocEmisor')), 9, True)
    linea(emisor.findtext(q('GiroEmisor')) or '', 7)
    direccion = ', '.join(t for t in (emisor.findtext(q('DirOrigen')), emisor.findtext(q('CmnaOrigen'))) if t)
    if direccion:
        linea(direccion, 7)
    y -= 2 * mm
    linea(f'Fecha de emisión: {doc.fecha_emision:%d-%m-%Y}', 8, centro=False)
    rut_rec = receptor.findtext(q('RUTRecep'))
    if rut_rec and rut_rec != '66666666-6':
        linea(f'Cliente: {receptor.findtext(q("RznSocRecep")) or ""}  RUT {rut_rec}'[:60], 7, centro=False)
    y -= 1 * mm
    c.line(margen, y, ancho - margen, y)
    y -= 4 * mm
    for d in detalle:
        nombre = d.findtext(q('NmbItem'))[:38]
        c.setFont('Helvetica', 7)
        c.drawString(margen, y, nombre)
        c.drawRightString(ancho - margen, y, _n(d.findtext(q('MontoItem'))))
        y -= 4.5 * mm
    c.line(margen, y + 2 * mm, ancho - margen, y + 2 * mm)
    y -= 2 * mm
    tot = enc.find(q('Totales'))
    for etiqueta, campo, negrita in (('Neto', 'MntNeto', False), ('IVA (19%)', 'IVA', False), ('TOTAL', 'MntTotal', True)):
        c.setFont('Helvetica-Bold' if negrita else 'Helvetica', 9 if negrita else 7)
        c.drawString(margen, y, etiqueta)
        c.drawRightString(ancho - margen, y, _n(tot.findtext(q(campo)) or 0))
        y -= 4.5 * mm
    y -= 3 * mm
    c.drawImage(ImageReader(timbre), margen, y - alto_timbre, util, alto_timbre)
    y -= alto_timbre + 3 * mm
    linea('Timbre Electrónico SII', 7, True)
    anio = cfg.sii_fecha_resolucion.year if cfg.sii_fecha_resolucion else ''
    linea(f'Res. N° {cfg.sii_numero_resolucion} de {anio}', 7)
    linea('Verifique documento:', 7)
    linea(url_verificacion(), 7)
    c.showPage()
    c.save()
    return buf.getvalue()


def ted_texto(doc):
    """El TED como texto (para diagnósticos)."""
    return ted_bytes(dte.desde_texto(doc.xml)).decode('latin-1')

