"""Emisión de boletas electrónicas (DTE 39), manual y automática.

Automática: cuando un pedido con tipo_recibo "Boleta" pasa a Pagado, se emite
su boleta en OpenFactura en un hilo aparte, después de que se confirma la
transacción (marcar Pagado no queda esperando al SII). El resultado queda en
el pedido (boleta_estado / boleta_error / boleta_intentos):

    ''          nunca se intentó
    pendiente   tomada por un hilo o por el comando de reintentos
    emitida     tiene su boleta (en el ambiente actual)
    error       falló; `manage.py emitir_boletas_pendientes` la reintenta
    omitida     pedido anterior a la emisión automática: solo manual

Un pedido emite una sola boleta: el paso a "pendiente" es atómico (un solo
hilo la toma) y la clave de idempotencia de OpenFactura hace que un reintento
devuelva la misma boleta en vez de otra.

Apagada por defecto: se enciende con BOLETAS_AUTOMATICAS=1. El motor SII directo (docs/sii-directo-plan.md)
está en core/sii_dte/emision.py; OpenFactura queda solo con SII_EMISION=openfactura.
"""
import base64
import logging
import os
import threading
from datetime import date, timedelta
from decimal import ROUND_HALF_UP, Decimal

from django.core.files.base import ContentFile
from django.db import IntegrityError, close_old_connections, transaction
from django.db.models import Prefetch, Q
from django.utils import timezone

from . import openfactura, sii
from .sii_dte import SIIError
from .sii_dte import emision as sii_emision
from .sii_dte import envio as sii_envio
from .contabilidad import factor_iva
from .models import ConfiguracionContable, DetallePedido, DocumentoTributario, Pedido

log = logging.getLogger(__name__)

TOLERANCIA = Decimal('2')
TIPOS_VENTA = {33, 34, 39, 41}
MAX_INTENTOS = 5
# Un "pendiente" más viejo que esto es un hilo que murió (reinicio, timeout).
PENDIENTE_VENCIDO = timedelta(minutes=10)
# Los tests lo apagan para correr la emisión en el mismo hilo.
EN_HILO = True


class EmisionError(Exception):
    """No se pudo emitir. `datos` = el pedido tiene un problema (no pesado,
    montos que no cuadran); si no, es un problema de OpenFactura/red."""

    def __init__(self, mensaje, datos=False):
        super().__init__(mensaje)
        self.datos = datos


def proveedor():
    """'sii' (emisión directa, por defecto) u 'openfactura' (solo si se pide
    con SII_EMISION=openfactura; se retira al certificar el SII directo)."""
    return 'openfactura' if os.environ.get('SII_EMISION', '').strip().lower() == 'openfactura' else 'sii'


def habilitada():
    return openfactura.habilitada() if proveedor() == 'openfactura' else sii_emision.habilitada()


def ambiente_documento():
    """'produccion' o 'pruebas', como se guarda en DocumentoTributario."""
    if proveedor() == 'openfactura':
        return openfactura.ambiente()
    try:
        return sii_emision.ambiente_documento(sii_envio.ambiente())
    except SIIError:
        return 'pruebas'


def automatica_habilitada():
    return habilitada() and os.environ.get('BOLETAS_AUTOMATICAS', '0').strip().lower() in ('1', 'true', 'si', 'sí')


def _rut_sii(rut):
    """'76.123.456-7' -> '76123456-7' (formato que espera el SII)."""
    limpio = sii.normalizar_rut(rut)
    return f'{limpio[:-1]}-{limpio[-1]}' if len(limpio) > 1 else ''


def dte_boleta(pedido, iva_rate, emisor=None):
    """Arma la boleta (DTE 39) de un pedido. Cada producto va como una línea de
    cantidad 1 con su monto final, y el peso en el nombre: así el monto de cada
    línea es exactamente lo que se cobró (precio por kilo y descuentos ya
    aplicados), sin diferencias de redondeo."""
    lineas = [l for l in pedido.detalles.all() if l.estado != 'Cancelado']
    if not lineas:
        raise ValueError('El pedido no tiene productos')
    detalle = []
    for i, l in enumerate(lineas, start=1):
        monto = int(Decimal(l.total_venta).quantize(Decimal('1'), rounding=ROUND_HALF_UP))
        if monto <= 0:
            raise ValueError(f'"{l.producto.nombre}" no tiene monto: pesa el producto antes de emitir')
        cantidad = (f'{int(l.cantidad_unidades)} u.' if l.producto.venta_por_unidad and l.cantidad_unidades
                    else f'{Decimal(l.cantidad_kilos).normalize():f} kg'.replace('.', ','))
        detalle.append({'NroLinDet': i, 'NmbItem': f'{l.producto.nombre} ({cantidad})'[:80],
                        'QtyItem': 1, 'PrcItem': monto, 'MontoItem': monto})
    total = sum(d['MontoItem'] for d in detalle)
    if abs(total - pedido.total) > TOLERANCIA:
        raise ValueError(f'Las líneas suman {total} y el pedido dice {pedido.total:.0f}; revisa el pedido')
    neto = int((Decimal(total) / iva_rate).quantize(Decimal('1'), rounding=ROUND_HALF_UP))

    rut = _rut_sii(pedido.cliente.rut)
    receptor = {'RUTRecep': rut or '66666666-6'}
    if rut and (pedido.cliente.razon_social or pedido.cliente.nombre):
        receptor['RznSocRecep'] = (pedido.cliente.razon_social or pedido.cliente.nombre)[:100]
    return {
        'Encabezado': {
            # IndServicio 3: boleta de ventas y servicios.
            'IdDoc': {'TipoDTE': 39, 'Folio': 0, 'FchEmis': date.today().isoformat(), 'IndServicio': 3},
            'Emisor': emisor if emisor is not None else openfactura.emisor_boleta(),
            'Receptor': receptor,
            'Totales': {'MntNeto': neto, 'IVA': total - neto, 'MntTotal': total},
        },
        'Detalle': detalle,
    }


def _cargar(pedido_id):
    return (Pedido.objects.filter(pk=pedido_id).select_related('cliente')
            .prefetch_related(Prefetch('detalles', queryset=DetallePedido.objects.select_related('producto')))
            .first())


def documento_previo(pedido, ambiente=None):
    return pedido.documentos.filter(tipo__in=TIPOS_VENTA, ambiente=ambiente or ambiente_documento()).first()


def _emitir_en_proveedor(pedido, dte):
    clave = f'meatme-{pedido.pk}-{int(pedido.fecha.timestamp())}-39'
    return openfactura.emitir(dte, clave)


def emitir_boleta_pedido(pedido, usuario=None):
    """Emite la boleta del pedido y la registra con su PDF. Devuelve el
    DocumentoTributario. Lanza EmisionError si no se puede."""
    if not habilitada():
        falta = 'OPENFACTURA_API_KEY' if proveedor() == 'openfactura' else 'el certificado digital (SII_CERT_PFX_B64)'
        raise EmisionError(f'La emisión de boletas no está configurada (falta {falta})', datos=True)
    if pedido.estado not in ('Preparado', 'Pagado'):
        raise EmisionError('Solo se emite la boleta de un pedido Preparado o Pagado (con todo pesado)', datos=True)
    previo = documento_previo(pedido)
    if previo:
        raise EmisionError(f'El pedido ya tiene documento N° {previo.folio}', datos=True)
    if proveedor() == 'sii':
        return _emitir_sii(pedido, usuario)
    ambiente = openfactura.ambiente()
    try:
        dte = dte_boleta(pedido, factor_iva())
        r = _emitir_en_proveedor(pedido, dte)
    except ValueError as e:
        raise EmisionError(str(e), datos=True) from e
    except openfactura.OpenFacturaError as e:
        raise EmisionError(f'OpenFactura: {e}') from e

    rut_emisor = ConfiguracionContable.actual().rut_empresa
    totales = dte['Encabezado']['Totales']
    doc = DocumentoTributario(
        tipo=39, folio=r['folio'], fecha_emision=date.fromisoformat(dte['Encabezado']['IdDoc']['FchEmis']),
        rut_emisor=rut_emisor, pedido=pedido, rut_receptor=dte['Encabezado']['Receptor']['RUTRecep'],
        razon_social=dte['Encabezado']['Receptor'].get('RznSocRecep', ''),
        neto=totales['MntNeto'], iva=totales['IVA'], total=totales['MntTotal'],
        origen='openfactura', ambiente=ambiente, token=r['token'], usuario=usuario,
        comentario='; '.join(f'{k}: {v}' for w in r['advertencias'] for k, v in w.items()),
    )
    if r['pdf']:
        doc.pdf.save(f'boleta-{r["folio"]}.pdf', ContentFile(base64.b64decode(r['pdf'])), save=False)
    try:
        doc.estado_sii = openfactura.estado(r['token'])
    except openfactura.OpenFacturaError:
        pass  # se puede consultar después
    try:
        with transaction.atomic():
            doc.save()
    except IntegrityError:
        # Ya estaba registrada (reintento que recuperó el mismo folio).
        doc = DocumentoTributario.objects.get(tipo=39, folio=r['folio'], ambiente=ambiente, operacion='ventas',
                                             rut_emisor=rut_emisor)
    Pedido.objects.filter(pk=pedido.pk).update(boleta_estado='emitida', boleta_error='')
    return doc


def _emitir_sii(pedido, usuario):
    try:
        datos = dte_boleta(pedido, factor_iva(), emisor={})
        doc = sii_emision.emitir_boleta(pedido, datos, usuario=usuario)
    except ValueError as e:
        raise EmisionError(str(e), datos=True) from e
    except SIIError as e:
        raise EmisionError(f'SII: {e}') from e
    # La boleta ya existe (folio usado) aunque el envío haya fallado: se
    # reenvía desde el documento, no se vuelve a emitir.
    Pedido.objects.filter(pk=pedido.pk).update(boleta_estado='emitida', boleta_error='')
    return doc


# --- Emisión automática ----------------------------------------------------

def _tomar(pedido_id, desde_estados):
    """Pasa el pedido a 'pendiente' solo si nadie más lo tomó. True si lo tomó."""
    ahora = timezone.now()
    filtro = Q(boleta_estado__in=desde_estados)
    if 'pendiente' in desde_estados:
        filtro = Q(boleta_estado__in=[e for e in desde_estados if e != 'pendiente']) | Q(
            boleta_estado='pendiente', boleta_ultimo_intento__lt=ahora - PENDIENTE_VENCIDO)
    return bool(Pedido.objects.filter(filtro, pk=pedido_id).update(
        boleta_estado='pendiente', boleta_ultimo_intento=ahora))


def procesar(pedido_id):
    """Emite la boleta de un pedido ya tomado y deja el resultado en el pedido.
    Devuelve el estado final."""
    pedido = _cargar(pedido_id)
    if not pedido:
        return None
    if pedido.estado != 'Pagado' or pedido.tipo_recibo != 'Boleta':
        # Cambió mientras esperaba (se anuló, se pasó a factura...): se suelta.
        Pedido.objects.filter(pk=pedido_id).update(boleta_estado='')
        return ''
    if documento_previo(pedido):
        Pedido.objects.filter(pk=pedido_id).update(boleta_estado='emitida', boleta_error='')
        return 'emitida'
    try:
        doc = emitir_boleta_pedido(pedido)
    except EmisionError as e:
        Pedido.objects.filter(pk=pedido_id).update(
            boleta_estado='error', boleta_error=str(e)[:500], boleta_intentos=pedido.boleta_intentos + 1)
        log.warning('Boleta del pedido %s no emitida: %s', pedido_id, e)
        return 'error'
    except Exception as e:  # noqa: BLE001 — que un error raro no deje el pedido "pendiente" para siempre
        Pedido.objects.filter(pk=pedido_id).update(
            boleta_estado='error', boleta_error=f'Error inesperado: {e}'[:500], boleta_intentos=pedido.boleta_intentos + 1)
        log.exception('Boleta del pedido %s: error inesperado', pedido_id)
        return 'error'
    Pedido.objects.filter(pk=pedido_id).update(boleta_intentos=pedido.boleta_intentos + 1)
    log.info('Boleta N° %s emitida para el pedido %s', doc.folio, pedido_id)
    return 'emitida'


def _en_hilo(pedido_id):
    try:
        procesar(pedido_id)
    finally:
        close_old_connections()


def _lanzar(pedido_id):
    if EN_HILO:
        threading.Thread(target=_en_hilo, args=(pedido_id,), daemon=True, name=f'boleta-{pedido_id}').start()
    else:
        procesar(pedido_id)


def al_guardar_pedido(pedido):
    """Señal post_save de Pedido: si quedó Pagado con boleta y nunca se intentó,
    lo toma y emite después del commit."""
    if (pedido.estado != 'Pagado' or pedido.tipo_recibo != 'Boleta' or pedido.boleta_estado != ''
            or not automatica_habilitada()):
        return
    if _tomar(pedido.pk, ['']):
        transaction.on_commit(lambda pk=pedido.pk: _lanzar(pk))


def reintentar_pendientes(max_intentos=MAX_INTENTOS):
    """Reintenta las fallidas (hasta max_intentos) y las 'pendiente' huérfanas.
    Corre en el hilo actual. Devuelve {estado: cantidad}."""
    resultado = {}
    if not automatica_habilitada():
        return resultado
    candidatos = (Pedido.objects.filter(estado='Pagado', tipo_recibo='Boleta', boleta_intentos__lt=max_intentos)
                  .filter(Q(boleta_estado__in=['error', '']) | Q(boleta_estado='pendiente',
                          boleta_ultimo_intento__lt=timezone.now() - PENDIENTE_VENCIDO))
                  .order_by('id').values_list('id', flat=True))
    for pk in list(candidatos):
        if _tomar(pk, ['error', '', 'pendiente']):
            final = procesar(pk)
            resultado[final] = resultado.get(final, 0) + 1
    return resultado


from django.db.models.signals import post_save  # noqa: E402
from django.dispatch import receiver  # noqa: E402


@receiver(post_save, sender=Pedido)
def _pedido_guardado(sender, instance, raw=False, **kwargs):
    if not raw:
        al_guardar_pedido(instance)
