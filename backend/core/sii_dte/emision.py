"""Emisión directa de una boleta al SII, de punta a punta.

1. En una transacción: bloquea el pedido, reserva el folio del CAF, arma y
   firma el DTE y lo registra como DocumentoTributario (estado "Por enviar").
   Si algo falla aquí, todo se revierte y el folio queda libre.
2. Fuera de la transacción: lo envía al SII. Si el envío falla, el documento
   queda guardado con su XML y se reenvía después (`enviar_documento`), con
   el mismo folio: nunca se emiten dos boletas para un pedido.
"""
from datetime import date

from django.db import transaction

from . import SIIError, caf, certificado, dte, envio, firma, xsd

ESTADO_POR_ENVIAR = 'Por enviar'


def ambiente_documento(amb):
    """El ambiente de DocumentoTributario: lo de certificación no cuenta."""
    return 'produccion' if amb == 'produccion' else 'pruebas'


def _rut(rut):
    from ..sii import normalizar_rut
    limpio = normalizar_rut(rut)
    return f'{limpio[:-1]}-{limpio[-1]}' if len(limpio) > 1 else ''


def emisor(cfg):
    faltan = [n for n, v in (('RUT', cfg.rut_empresa), ('razón social', cfg.razon_social), ('giro', cfg.giro)) if not v]
    if faltan:
        raise SIIError(f'Faltan datos del emisor en la configuración contable: {", ".join(faltan)}')
    if not cfg.sii_fecha_resolucion:
        raise SIIError('Falta la fecha de resolución del SII en la configuración contable')
    return {'rut': _rut(cfg.rut_empresa), 'razon_social': cfg.razon_social, 'giro': cfg.giro,
            'direccion': cfg.direccion, 'comuna': cfg.comuna}


def habilitada():
    return certificado.configurado()


def emitir_boleta(pedido, datos_boleta, usuario=None):
    """Emite la boleta de `pedido` con `datos_boleta` (de core.boletas.dte_boleta)
    y la envía. Devuelve el DocumentoTributario (con estado_sii del envío)."""
    from ..models import ConfiguracionContable, DocumentoTributario, Pedido

    amb = envio.ambiente()
    cfg = ConfiguracionContable.actual()
    datos_emisor = emisor(cfg)
    cert = certificado.cargar()
    enc = datos_boleta['Encabezado']

    with transaction.atomic():
        # Bloquea el pedido: dos emisiones simultáneas no sacan dos folios.
        Pedido.objects.select_for_update().filter(pk=pedido.pk).first()
        previo = pedido.documentos.filter(tipo__in=(33, 34, 39, 41), ambiente=ambiente_documento(amb)).first()
        if previo:
            raise SIIError(f'El pedido ya tiene documento N° {previo.folio}')
        datos_caf, folio = caf.reservar_folio(39, amb, datos_emisor['rut'])
        nodo = dte.boleta(datos_boleta, datos_caf, folio, cert, datos_emisor)
        firma.verificar(nodo, cert.llave.public_key())
        # El esquema se revisa antes de gastar el folio en un documento inválido.
        xsd.validar(dte.envio_boleta([nodo], cert, datos_emisor['rut'], cert.rut or datos_emisor['rut'],
                                     cfg.sii_fecha_resolucion.isoformat(), cfg.sii_numero_resolucion))
        doc = DocumentoTributario.objects.create(
            tipo=39, folio=folio, fecha_emision=date.fromisoformat(enc['IdDoc']['FchEmis']),
            rut_emisor=cfg.rut_empresa, pedido=pedido, rut_receptor=enc['Receptor']['RUTRecep'],
            razon_social=enc['Receptor'].get('RznSocRecep', ''),
            neto=enc['Totales']['MntNeto'], iva=enc['Totales']['IVA'], total=enc['Totales']['MntTotal'],
            origen='sii_directo', ambiente=ambiente_documento(amb), estado_sii=ESTADO_POR_ENVIAR,
            xml=dte.a_texto(nodo), usuario=usuario,
        )
    guardar_pdf(doc, cfg)
    enviar_documento(doc, cert=cert, cfg=cfg, amb=amb)
    return doc


def guardar_pdf(doc, cfg=None):
    """Genera y guarda el impreso. Si falla (p. ej. falta pdf417gen) la boleta
    sigue siendo válida: el PDF se puede generar después."""
    import logging
    from django.core.files.base import ContentFile
    from ..models import ConfiguracionContable
    from . import pdf
    try:
        contenido = pdf.generar(doc, cfg or ConfiguracionContable.actual())
    except Exception as e:  # noqa: BLE001
        logging.getLogger(__name__).warning('PDF de la boleta %s no generado: %s', doc.folio, e)
        return None
    doc.pdf.save(f'boleta-{doc.folio}.pdf', ContentFile(contenido), save=False)
    doc.save(update_fields=['pdf'])
    return doc.pdf


def enviar_documento(doc, cert=None, cfg=None, amb=None):
    """Envía (o reenvía) al SII un documento emitido que aún no tiene track ID.
    No lanza: deja el resultado en doc.estado_sii / doc.track_id."""
    from ..models import ConfiguracionContable
    if doc.track_id:
        return doc
    try:
        cert = cert or certificado.cargar()
        cfg = cfg or ConfiguracionContable.actual()
        amb = amb or envio.ambiente()
        sobre = dte.envio_boleta([dte.desde_texto(doc.xml)], cert, _rut(cfg.rut_empresa), cert.rut,
                                 cfg.sii_fecha_resolucion.isoformat(), cfg.sii_numero_resolucion)
        doc.track_id = envio.enviar(dte.a_texto(sobre).encode('latin-1'), _rut(cfg.rut_empresa), cert.rut, amb)
        doc.estado_sii = 'Enviado'
    except SIIError as e:
        doc.estado_sii = f'Error de envío: {e}'[:40]
        doc.comentario = f'Error de envío: {e}'[:500]
    doc.save(update_fields=['track_id', 'estado_sii', 'comentario'])
    return doc


def actualizar_estado(doc):
    """Consulta el estado del envío en el SII (reenvía si nunca se envió)."""
    from ..models import ConfiguracionContable
    if not doc.track_id:
        enviar_documento(doc)
        if not doc.track_id:
            raise SIIError(doc.comentario or 'No se pudo enviar')
        return doc
    r = envio.estado_envio(_rut(ConfiguracionContable.actual().rut_empresa), doc.track_id)
    doc.estado_sii = r['glosa'][:40]
    detalle = r.get('detalle_rep_rech') or []
    if detalle:
        doc.comentario = str(detalle)[:500]
    doc.save(update_fields=['estado_sii', 'comentario'])
    return doc
