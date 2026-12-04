"""Cierre de mes: ventas del mes con sus cobros y documentos tributarios, y la
importación del Registro de Compras y Ventas del SII.

Tres cosas distintas que nunca se dan por hechas una a partir de otra:
- venta: el pedido (no anulado) y sus líneas.
- cobro: plata recibida (Cobro). Un pedido "Pagado" sin cobros se informa.
- documento: boleta/factura emitida en el SII (DocumentoTributario). Las
  boletas se pueden emitir desde aquí con OpenFactura; las del ambiente de
  pruebas se muestran pero no cuentan.
"""
import hashlib
import json
from datetime import date, datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal
from zoneinfo import ZoneInfo

from django.core.serializers.json import DjangoJSONEncoder
from django.db import IntegrityError, transaction
from django.db.models import Prefetch, Q
from rest_framework import status
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from . import boletas, openfactura, sii
from .boletas import dte_boleta  # noqa: F401  (compatibilidad)
from .sii_dte import SIIError, auth, certificado, rcv
from .sii_dte import caf as sii_caf
from .sii_dte import emision as sii_emision
from .sii_dte import envio as sii_envio
from .contabilidad import factor_iva
from .models import (CAF, MEDIOS_PAGO, TIPOS_DTE, Cobro, ConfiguracionContable, DetallePedido,
                     DocumentoTributario, Factura, Gasto, HistorialConciliacion, ImportacionSII, Pedido, Periodo, Vendedor)
from .views_tesoreria import _decimal, _error

ZONA = ZoneInfo('America/Santiago')
TOLERANCIA = Decimal('2')
TIPOS_VENTA = {33, 34, 39, 41}
NOMBRE_TIPO = dict(TIPOS_DTE)


def _rango_mes(anio, mes):
    inicio = datetime(anio, mes, 1, tzinfo=ZONA)
    fin = datetime(anio + (mes == 12), mes % 12 + 1, 1, tzinfo=ZONA)
    return inicio, fin


def _redondo(valor):
    return Decimal(valor).quantize(Decimal('1'), rounding=ROUND_HALF_UP)


def _cobro_json(c):
    return {
        'id': c.id, 'pedido': c.pedido_id, 'fecha': c.fecha, 'monto': c.monto, 'medio': c.medio,
        'receptor': c.receptor, 'vendedor': c.vendedor_id,
        'vendedor_nombre': c.vendedor.nombre if c.vendedor else None,
        'desde_banco': c.asignacion_id is not None, 'automatico': c.automatico,
        'comprobante': c.comprobante.url if c.comprobante else None,
        'comentario': c.comentario,
        'usuario': c.usuario.username if c.usuario else None, 'creado': c.creado,
    }


def _documento_json(d):
    return {
        'id': d.id, 'tipo': d.tipo, 'tipo_nombre': NOMBRE_TIPO.get(d.tipo, str(d.tipo)), 'folio': d.folio,
        'fecha_emision': d.fecha_emision, 'pedido': d.pedido_id, 'rut_receptor': d.rut_receptor,
        'pedidos_adicionales': [p.pk for p in d.pedidos_adicionales.all()],
        'razon_social': d.razon_social, 'exento': d.exento, 'neto': d.neto, 'iva': d.iva, 'total': d.total,
        'origen': d.origen, 'ambiente': d.ambiente, 'estado_sii': d.estado_sii,
        'pdf': d.pdf.url if d.pdf else None, 'comentario': d.comentario,
        'usuario': d.usuario.username if d.usuario else None, 'creado': d.creado,
    }


def estado_cobro(total, cobrado):
    if cobrado >= total - TOLERANCIA:
        return 'pagado'
    return 'parcial' if cobrado > 0 else 'pendiente'


def estado_tributario(pedido, documentos):
    """emitido / pendiente / por_revisar, más el motivo cuando hay que revisar."""
    documentos = [d for d in documentos if d.ambiente == 'produccion' and d.operacion == 'ventas']
    ventas = [d for d in documentos if d.tipo in TIPOS_VENTA]
    if not ventas:
        return 'pendiente', None
    emitido = sum((d.total for d in ventas), Decimal('0')) - sum(
        (d.total for d in documentos if d.tipo == 61), Decimal('0'))
    # Si una boleta cubre varios pedidos, se compara con el total de todos ellos.
    cubiertos = {p.pk: p.total for d in ventas for p in d.pedidos_cubiertos()} or {pedido.pk: pedido.total}
    if abs(emitido - sum(cubiertos.values(), Decimal('0'))) > TOLERANCIA:
        return 'por_revisar', 'El monto del documento no coincide con el pedido'
    es_factura = any(d.tipo in (33, 34) for d in ventas)
    if pedido.tipo_recibo == 'Factura' and not es_factura:
        return 'por_revisar', 'Se pidió factura y se emitió boleta'
    if pedido.tipo_recibo == 'Boleta' and es_factura:
        return 'por_revisar', 'Se pidió boleta y se emitió factura'
    return 'emitido', None


def _alcance(params):
    """(mes como date día 1, inicio, fin, vendedor) desde ?mes, ?periodo y ?vendedor.
    El período recorta el rango de fechas del mes."""
    try:
        anio, m = map(int, (params.get('mes') or date.today().strftime('%Y-%m')).split('-'))
        inicio, fin = _rango_mes(anio, m)
    except ValueError:
        raise ValueError('Mes inválido, usa AAAA-MM')
    periodo_id = params.get('periodo')
    if periodo_id:
        try:
            periodo = Periodo.objects.get(pk=int(periodo_id))
        except (ValueError, Periodo.DoesNotExist):
            raise ValueError('Período inválido')
        inicio = max(inicio, datetime.combine(periodo.fecha_inicio, datetime.min.time(), tzinfo=ZONA))
        if periodo.fecha_fin and periodo.fecha_fin < fin.date():
            fin = datetime.combine(periodo.fecha_fin + timedelta(days=1), datetime.min.time(), tzinfo=ZONA)
    return date(anio, m, 1), inicio, fin, params.get('vendedor') or None


def _mes_siguiente(mes):
    return date(mes.year + (mes.month == 12), mes.month % 12 + 1, 1)


def _pedidos_del_mes(mes, inicio, fin, vendedor_id):
    """Pedidos que se consideran para declarar en el mes (los de su fecha, más los
    que quedaron sin declarar de meses anteriores) y los que se difirieron desde él
    a un mes posterior."""
    pedidos = Pedido.objects.exclude(estado='Anulado')
    if inicio >= fin:
        return pedidos.none()
    pedidos = pedidos.filter(Q(mes_declaracion=mes) | Q(mes_declaracion__isnull=True, fecha__gte=inicio, fecha__lt=fin)
                             | Q(mes_declaracion__gt=mes, fecha__lt=fin))
    if vendedor_id:
        pedidos = pedidos.filter(vendedor_id=vendedor_id)
    return pedidos


def _declaracion(p, mes):
    """Estado del pedido en la declaración del mes. Se puede (re)decidir si se
    considera en el mes, o si se difirió al siguiente y allá aún no se declara."""
    efectivo = p.mes_declaracion or p.fecha.astimezone(ZONA).date().replace(day=1)
    if efectivo > mes:
        estado = 'diferido'
    else:
        estado = 'declarado' if p.declarado else 'pendiente'
    return {
        'estado': estado, 'mes': efectivo.strftime('%Y-%m'),
        'arrastrado': p.fecha.astimezone(ZONA).date() < mes,
        'editable': estado != 'diferido' or (efectivo == _mes_siguiente(mes) and not p.declarado),
    }


class VentasMesView(APIView):
    """GET ?mes=YYYY-MM&vendedor=<id>: una fila por pedido con sus líneas, cobros,
    documentos y estados, y el resumen del mes. Incluye los pedidos no declarados
    de meses anteriores; los diferidos al mes siguiente se muestran sin sumar."""
    permission_classes = [IsAuthenticated]

    def get(self, request):
        try:
            mes_dia, inicio, fin, vendedor_id = _alcance(request.query_params)
        except ValueError as e:
            return _error(str(e))
        mes = (mes_dia.year, mes_dia.month)
        iva_rate = factor_iva()

        pedidos = (_pedidos_del_mes(mes_dia, inicio, fin, vendedor_id)
                   .select_related('cliente', 'vendedor')
                   .prefetch_related(
                       Prefetch('detalles', queryset=DetallePedido.objects.exclude(estado='Cancelado')
                                .select_related('producto')),
                       Prefetch('cobros', queryset=Cobro.objects.select_related('vendedor', 'usuario')),
                       Prefetch('documentos', queryset=DocumentoTributario.objects.select_related('usuario', 'pedido')
                                .prefetch_related('pedidos_adicionales')),
                       Prefetch('documentos_compartidos', queryset=DocumentoTributario.objects
                                .select_related('usuario', 'pedido').prefetch_related('pedidos_adicionales')))
                   .order_by('fecha', 'id'))

        filas = []
        r = {k: Decimal('0') for k in ('ventas_total', 'ventas_netas', 'iva_debito_teorico', 'iva_debito_documentos', 'cobrado',
                                       'saldo_pendiente', 'costo', 'margen', 'iva_declarado')}
        conteo = {'cantidad': 0, 'con_documento': 0, 'sin_documento': 0, 'por_revisar': 0,
                  'pagados': 0, 'parciales': 0, 'pendientes_cobro': 0, 'pagado_sin_cobro': 0,
                  'cobros_por_confirmar': 0, 'declarados': 0, 'diferidos': 0, 'arrastrados': 0}
        por_vendedor = {}

        for p in pedidos:
            lineas = list(p.detalles.all())
            cobros = list(p.cobros.all())
            documentos = [*p.documentos.all(), *p.documentos_compartidos.all()]
            total = p.total
            neto = _redondo(total / iva_rate)
            costo = sum((l.total_costo for l in lineas), Decimal('0'))
            margen = neto - costo
            cobrado = sum((c.monto for c in cobros), Decimal('0'))
            est_cobro = estado_cobro(total, cobrado)
            est_trib, motivo = estado_tributario(p, documentos)

            alertas = []
            if p.estado == 'Pagado' and not cobros:
                alertas.append('Marcado Pagado sin cobro registrado')
                conteo['pagado_sin_cobro'] += 1
            if any(c.automatico for c in cobros):
                alertas.append('Cobro registrado al marcar Pagado: confirma la fecha y el medio de pago')
                conteo['cobros_por_confirmar'] += 1
            if motivo:
                alertas.append(motivo)
            if p.boleta_estado == 'error':
                alertas.append(f'La boleta automática no se emitió: {p.boleta_error}')
            if any(l.total_costo == 0 for l in lineas):
                alertas.append('Hay productos sin costo')

            declaracion = _declaracion(p, mes_dia)
            fila = {
                'id': p.id, 'fecha': p.fecha.astimezone(ZONA).date(), 'estado': p.estado,
                'cliente': {'id': p.cliente_id, 'nombre': p.cliente.nombre, 'tipo': p.cliente.tipo_cliente,
                            'rut': p.cliente.rut, 'razon_social': p.cliente.razon_social},
                'vendedor': {'id': p.vendedor_id, 'nombre': p.vendedor.nombre, 'sigla': p.vendedor.sigla} if p.vendedor else None,
                'documento_requerido': p.tipo_recibo,
                'total': total, 'neto': neto, 'iva': total - neto, 'costo': costo, 'margen': margen,
                'margen_pct': _redondo(margen / neto * 100) if neto else None,
                'cobrado': cobrado, 'saldo': max(total - cobrado, Decimal('0')), 'estado_cobro': est_cobro,
                'estado_tributario': est_trib, 'alertas': alertas, 'observaciones': p.observaciones,
                'declaracion': declaracion,
                'boleta_automatica': {'estado': p.boleta_estado, 'error': p.boleta_error,
                                      'intentos': p.boleta_intentos},
                'lineas': [{
                    'id': l.id, 'producto': l.producto.nombre, 'kilos': l.cantidad_kilos,
                    'unidades': l.cantidad_unidades, 'venta_por_unidad': l.producto.venta_por_unidad,
                    'precio_venta': l.precio_venta, 'total': l.total_venta, 'costo': l.total_costo,
                    'margen': _redondo(l.total_venta / iva_rate) - l.total_costo,
                } for l in lineas],
                'cobros': [_cobro_json(c) for c in cobros],
                'documentos': [_documento_json(d) for d in documentos],
            }
            filas.append(fila)
            # Lo diferido se declara en otro mes: se muestra, pero no suma aquí.
            if declaracion['estado'] == 'diferido':
                conteo['diferidos'] += 1
                continue
            if declaracion['estado'] == 'declarado':
                conteo['declarados'] += 1
                r['iva_declarado'] += total - neto
            if declaracion['arrastrado']:
                conteo['arrastrados'] += 1

            r['ventas_total'] += total
            r['ventas_netas'] += neto
            r['iva_debito_teorico'] += total - neto
            # IVA del pedido una sola vez si tiene boleta o factura real,
            # aunque el tipo o monto del documento quede por revisar.
            if any(d.ambiente == 'produccion' and d.operacion == 'ventas' and d.tipo in TIPOS_VENTA
                   for d in documentos):
                r['iva_debito_documentos'] += total - neto
            r['cobrado'] += min(cobrado, total)
            r['saldo_pendiente'] += max(total - cobrado, Decimal('0'))
            r['costo'] += costo
            r['margen'] += margen
            conteo['cantidad'] += 1
            conteo[{'emitido': 'con_documento', 'pendiente': 'sin_documento', 'por_revisar': 'por_revisar'}[est_trib]] += 1
            conteo[{'pagado': 'pagados', 'parcial': 'parciales', 'pendiente': 'pendientes_cobro'}[est_cobro]] += 1

            v = por_vendedor.setdefault(p.vendedor_id, {
                'vendedor': p.vendedor_id, 'nombre': p.vendedor.nombre if p.vendedor else 'Sin vendedor',
                'ventas_total': Decimal('0'), 'cobrado': Decimal('0'), 'saldo_pendiente': Decimal('0'),
                'margen': Decimal('0'), 'cantidad': 0})
            v['ventas_total'] += total
            v['cobrado'] += min(cobrado, total)
            v['saldo_pendiente'] += max(total - cobrado, Decimal('0'))
            v['margen'] += margen
            v['cantidad'] += 1

        # Documentos emitidos en el rango que todavía no están ligados a un
        # pedido. No forman parte del IVA de los pedidos mostrados.
        docs_mes = DocumentoTributario.objects.filter(operacion='ventas', ambiente='produccion',
                                                     fecha_emision__gte=inicio.date(), fecha_emision__lt=fin.date())
        sin_pedido = []
        for d in docs_mes.select_related('usuario'):
            if not d.pedido_id:
                sin_pedido.append(_documento_json(d))

        cobros_mes = Cobro.objects.filter(fecha__gte=inicio.date(), fecha__lt=fin.date())
        if vendedor_id:
            cobros_mes = cobros_mes.filter(pedido__vendedor_id=vendedor_id)
        recibido = {}
        for c in cobros_mes.select_related('vendedor'):
            clave = ('Cuenta de la empresa' if c.receptor == 'empresa' else 'AgroTrader' if c.receptor == 'agrotrader'
                     else (c.vendedor.nombre if c.vendedor else 'Sin indicar'))
            recibido[clave] = recibido.get(clave, Decimal('0')) + c.monto

        config = ConfiguracionContable.actual()
        r['margen_pct'] = _redondo(r['margen'] / r['ventas_netas'] * 100) if r['ventas_netas'] else None
        return Response({
            'mes': f'{mes[0]}-{mes[1]:02d}',
            'rango': {'desde': inicio.date(), 'hasta': fin.date() - timedelta(days=1)} if inicio < fin else None,
            'resumen': {**r, **conteo,
                        'cobros_recibidos_mes': sum(recibido.values(), Decimal('0'))},
            'recibido_por': [{'nombre': k, 'monto': v} for k, v in sorted(recibido.items())],
            'por_vendedor': sorted(por_vendedor.values(), key=lambda v: v['nombre']),
            'pedidos': filas,
            'documentos_sin_pedido': sin_pedido,
            'config': {'tasa_iva': config.tasa_iva, 'receptor_cobro': config.receptor_cobro,
                       'emision': {'habilitada': boletas.habilitada(), 'ambiente': boletas.ambiente_documento(),
                                   'proveedor': boletas.proveedor()}},
        })


class DeclaracionMesView(APIView):
    """POST {mes, pedidos: [ids], vendedor?, periodo?}: cierra la declaración del
    mes. Los pedidos indicados quedan declarados en el mes; los demás que se
    consideraban en él pasan al mes siguiente. Se puede repetir para corregir."""
    permission_classes = [IsAuthenticated]

    def post(self, request):
        try:
            mes, inicio, fin, vendedor_id = _alcance(request.data)
        except ValueError as e:
            return _error(str(e))
        try:
            ids = {int(i) for i in request.data.get('pedidos') or []}
        except (ValueError, TypeError):
            return _error('Pedidos inválidos')
        siguiente = _mes_siguiente(mes)
        with transaction.atomic():
            candidatos = [p for p in _pedidos_del_mes(mes, inicio, fin, vendedor_id).select_for_update()
                          if _declaracion(p, mes)['editable']]
            fuera = ids - {p.id for p in candidatos}
            if fuera:
                return _error(f'Estos pedidos no se pueden declarar en el mes: {", ".join(map(str, sorted(fuera)))}')
            declarados = [p.id for p in candidatos if p.id in ids]
            diferidos = [p.id for p in candidatos if p.id not in ids]
            Pedido.objects.filter(id__in=declarados).update(mes_declaracion=mes, declarado=True)
            Pedido.objects.filter(id__in=diferidos).update(mes_declaracion=siguiente, declarado=False)
        return Response({'declarados': len(declarados), 'diferidos': len(diferidos),
                         'mes_siguiente': siguiente.strftime('%Y-%m')})


def _facturas_del_mes(mes, inicio, fin, modelo=Factura):
    """Facturas de compra (o gastos con factura) que se consideran para declarar en
    el mes: las que ya quedaron en él (mes_f29), las de su fecha dentro del período y
    las que se difirieron desde él a un mes posterior. Misma lógica que los pedidos."""
    mes_txt = mes.strftime('%Y-%m')
    if inicio >= fin:
        return modelo.objects.none()
    qs = modelo.objects.filter(
        Q(mes_f29=mes_txt) | Q(mes_f29='', fecha__gte=inicio.date(), fecha__lt=fin.date())
        | Q(mes_f29__gt=mes_txt, fecha__lt=fin.date()))
    return qs.filter(con_factura=True) if modelo is Gasto else qs.select_related('proveedor')


def _declaracion_factura(f, mes):
    mes_txt, siguiente = mes.strftime('%Y-%m'), _mes_siguiente(mes).strftime('%Y-%m')
    efectivo = f.mes_f29 or f.fecha.strftime('%Y-%m')
    if f.excluir_f29:
        estado = 'excluida'
    elif efectivo > mes_txt:
        estado = 'diferido'
    else:
        estado = 'declarado' if f.declarada else 'pendiente'
    return {
        'estado': estado, 'mes': efectivo, 'arrastrado': f.fecha.strftime('%Y-%m') < mes_txt,
        'editable': estado in ('pendiente', 'declarado') or (estado == 'diferido' and efectivo == siguiente and not f.declarada),
    }


class ComprasMesView(APIView):
    """GET ?mes=YYYY-MM&periodo=<id>: facturas de compra del cierre del mes con su
    estado de declaración (pendiente, declarado, diferido, excluida)."""
    permission_classes = [IsAuthenticated]

    def get(self, request):
        try:
            mes, inicio, fin, _ = _alcance(request.query_params)
        except ValueError as e:
            return _error(str(e))
        filas = [{'numero_factura': f.numero_factura, 'iva': f.iva, 'anticipo_iva': f.anticipo_iva,
                  'declaracion': _declaracion_factura(f, mes)}
                 for f in _facturas_del_mes(mes, inicio, fin).order_by('fecha', 'numero_factura')]
        gastos = [{'id': g.pk, 'fecha': g.fecha, 'descripcion': g.descripcion, 'proveedor': g.proveedor,
                   'numero_documento': g.numero_documento, 'total': g.total, 'iva': g.iva,
                   'declaracion': _declaracion_factura(g, mes)}
                  for g in _facturas_del_mes(mes, inicio, fin, Gasto).order_by('fecha', 'id')]
        return Response({'mes': mes.strftime('%Y-%m'), 'facturas': filas, 'gastos': gastos})


class DeclaracionComprasView(APIView):
    """POST {mes, facturas: [numero], periodo?}: cierra la declaración de compras del
    mes. Las facturas indicadas quedan declaradas en el mes; las demás que se
    consideraban en él pasan al mes siguiente. Se puede repetir para corregir."""
    permission_classes = [IsAuthenticated]

    def post(self, request):
        try:
            mes, inicio, fin, _ = _alcance(request.data)
        except ValueError as e:
            return _error(str(e))
        ids = {('f', str(i)) for i in request.data.get('facturas') or []}
        try:
            ids |= {('g', int(i)) for i in request.data.get('gastos') or []}
        except (TypeError, ValueError):
            return _error('Gastos inválidos')
        mes_txt, siguiente = mes.strftime('%Y-%m'), _mes_siguiente(mes).strftime('%Y-%m')
        with transaction.atomic():
            candidatas = [(('f', f.pk), f) for f in _facturas_del_mes(mes, inicio, fin).select_for_update(of=('self',))
                          if _declaracion_factura(f, mes)['editable']]
            candidatas += [(('g', g.pk), g) for g in _facturas_del_mes(mes, inicio, fin, Gasto).select_for_update()
                           if _declaracion_factura(g, mes)['editable']]
            fuera = ids - {clave for clave, _ in candidatas}
            if fuera:
                return _error('Estos documentos no se pueden declarar en el mes: '
                              + ', '.join(f'{"factura" if c == "f" else "gasto"} {i}' for c, i in sorted(fuera, key=str)))
            for clave, f in candidatas:
                if clave in ids:
                    f.mes_f29, f.declarada = ('' if f.fecha.strftime('%Y-%m') == mes_txt else mes_txt), True
                else:
                    f.mes_f29, f.declarada = siguiente, False
                f.save(update_fields=['mes_f29', 'declarada'])
        declaradas = len([1 for clave, _ in candidatas if clave in ids])
        return Response({'declaradas': declaradas, 'diferidas': len(candidatas) - declaradas, 'mes_siguiente': siguiente})


def _datos_cobro(data, actual=None):
    datos = {}
    if actual is None or 'monto' in data:
        datos['monto'] = _decimal(data.get('monto'), 'El monto')
        if datos['monto'] <= 0:
            raise ValueError('El monto debe ser mayor a 0')
    if actual is None or 'fecha' in data:
        from .cartola import parse_fecha
        datos['fecha'] = parse_fecha(data.get('fecha')) or date.today()
    if 'medio' in data:
        if data['medio'] not in dict(MEDIOS_PAGO):
            raise ValueError('Medio de pago inválido')
        datos['medio'] = data['medio']
    if 'receptor' in data:
        if data['receptor'] not in ('vendedor', 'empresa', 'agrotrader'):
            raise ValueError('Receptor inválido')
        datos['receptor'] = data['receptor']
    if 'vendedor' in data:
        datos['vendedor'] = Vendedor.objects.filter(pk=data['vendedor']).first() if data['vendedor'] else None
    if 'comentario' in data:
        datos['comentario'] = data.get('comentario') or ''
    return datos


class CobroListView(APIView):
    """POST: registra un cobro. Si no se indica quién recibió la plata, va al
    receptor configurado (hoy el vendedor del pedido)."""
    permission_classes = [IsAuthenticated]

    def post(self, request):
        pedido = Pedido.objects.filter(pk=request.data.get('pedido')).select_related('vendedor').first()
        if not pedido or pedido.estado == 'Anulado':
            return _error('Pedido no encontrado o anulado')
        try:
            datos = _datos_cobro(request.data)
        except ValueError as e:
            return _error(str(e))
        config = ConfiguracionContable.actual()
        datos.setdefault('receptor', config.receptor_cobro)
        if datos['receptor'] == 'vendedor':
            datos.setdefault('vendedor', pedido.vendedor)
        else:
            datos['vendedor'] = None
        with transaction.atomic():
            cobro = Cobro.objects.create(pedido=pedido, usuario=request.user,
                                         comprobante=request.FILES.get('comprobante'), **datos)
            if str(request.data.get('marcar_pagado')).lower() in ('true', '1'):
                cobrado = sum((c.monto for c in pedido.cobros.all()), Decimal('0'))
                if cobrado >= pedido.total - TOLERANCIA and pedido.estado != 'Pagado':
                    pedido.estado = 'Pagado'
                    pedido.save(update_fields=['estado'])
        return Response(_cobro_json(cobro), status=status.HTTP_201_CREATED)


class CobroDetailView(APIView):
    permission_classes = [IsAuthenticated]

    def patch(self, request, pk):
        cobro = Cobro.objects.filter(pk=pk).first()
        if not cobro:
            return _error('Cobro no encontrado', status.HTTP_404_NOT_FOUND)
        if cobro.asignacion_id and {'monto', 'fecha'} & set(request.data):
            return _error('Este cobro viene de la cartola: el monto y la fecha se cambian desde Tesorería')
        try:
            datos = _datos_cobro(request.data, actual=cobro)
        except ValueError as e:
            return _error(str(e))
        if datos.get('receptor') in ('empresa', 'agrotrader'):
            datos['vendedor'] = None
        elif datos.get('receptor') == 'vendedor' and 'vendedor' not in datos and not cobro.vendedor_id:
            datos['vendedor'] = cobro.pedido.vendedor
        for k, v in datos.items():
            setattr(cobro, k, v)
        # Revisarlo lo confirma: deja de ajustarse solo con el pedido.
        if cobro.automatico:
            cobro.automatico = False
            if cobro.comentario.startswith(('Registrado al marcar', 'El pedido ya estaba Pagado')):
                cobro.comentario = ''
        if request.FILES.get('comprobante'):
            cobro.comprobante = request.FILES['comprobante']
        cobro.save()
        return Response(_cobro_json(cobro))

    def delete(self, request, pk):
        cobro = Cobro.objects.filter(pk=pk).first()
        if not cobro:
            return _error('Cobro no encontrado', status.HTTP_404_NOT_FOUND)
        if cobro.asignacion_id:
            return _error('Este cobro viene de la cartola: quita la asociación desde Tesorería')
        if cobro.automatico:
            return _error('Este cobro se registró al marcar el pedido Pagado. Corrígelo, o cambia el estado del pedido si no está pagado')
        cobro.delete()
        return Response(status=status.HTTP_204_NO_CONTENT)


def _datos_documento(data, actual=None):
    datos = {}
    if actual is None:
        try:
            datos['tipo'] = int(data.get('tipo'))
            datos['folio'] = int(data.get('folio'))
        except (TypeError, ValueError):
            raise ValueError('Tipo y folio son obligatorios')
        if datos['tipo'] not in NOMBRE_TIPO:
            raise ValueError('Tipo de documento inválido')
        if datos['folio'] <= 0:
            raise ValueError('Folio inválido')
        datos['rut_emisor'] = ConfiguracionContable.actual().rut_empresa
    # Lo que viene del SII no se edita a mano (fecha y montos); solo el pedido
    # asociado y el comentario.
    editable_montos = actual is None or actual.origen == 'manual'
    if editable_montos and (actual is None or 'fecha_emision' in data):
        from .cartola import parse_fecha
        fecha = parse_fecha(data.get('fecha_emision'))
        if not fecha:
            raise ValueError('Indica la fecha real de emisión')
        if fecha > date.today():
            raise ValueError('La fecha de emisión no puede ser futura')
        datos['fecha_emision'] = fecha
    if editable_montos and (actual is None or 'total' in data):
        datos['total'] = _decimal(data.get('total'), 'El total')
        tipo = datos.get('tipo', actual.tipo if actual else None)
        if tipo in (34, 41):
            datos['exento'], datos['neto'], datos['iva'] = datos['total'], Decimal('0'), Decimal('0')
        else:
            datos['neto'] = _redondo(datos['total'] / factor_iva())
            datos['iva'] = datos['total'] - datos['neto']
    if 'pedido' in data and actual is None:
        datos['pedido'] = Pedido.objects.filter(pk=data['pedido']).first() if data['pedido'] else None
    for campo in ('rut_receptor', 'razon_social', 'comentario'):
        if campo in data and (editable_montos or campo == 'comentario'):
            datos[campo] = data.get(campo) or ''
    return datos


def _describir_documento(d):
    origen = {'sii': 'del registro SII', 'manual': 'ingresada a mano'}.get(d.origen, 'emitida desde la app')
    monto = f"{d.total:,.0f}".replace(',', '.')
    donde = f' en el pedido #{d.pedido_id}' if d.pedido_id else ' sin pedido'
    return f"{origen}, del {d.fecha_emision:%d-%m-%Y} por ${monto},{donde}"


class DocumentoListView(APIView):
    """GET ?mes=YYYY-MM&sin_pedido=1 / POST: registra un documento emitido."""
    permission_classes = [IsAuthenticated]

    def get(self, request):
        docs = DocumentoTributario.objects.filter(operacion='ventas').select_related('usuario')
        mes = request.query_params.get('mes')
        if mes:
            docs = docs.filter(**sii.filtro_mes('fecha_emision', mes))
        if request.query_params.get('sin_pedido'):
            docs = docs.filter(pedido__isnull=True)
        return Response([_documento_json(d) for d in docs[:500]])

    def post(self, request):
        try:
            datos = _datos_documento(request.data)
        except ValueError as e:
            return _error(str(e))
        pedido = datos.get('pedido')
        # El folio de una boleta/factura es único para la empresa: si ya existe (p. ej. vino
        # del RCV con otro RUT receptor) no se duplica; se asocia el pedido al existente.
        if datos['tipo'] in TIPOS_VENTA:
            existente = DocumentoTributario.objects.filter(operacion='ventas', ambiente='produccion',
                                                          tipo=datos['tipo'], folio=datos['folio']).first()
            if existente:
                return _error(f"Ya existe {NOMBRE_TIPO[datos['tipo']].lower()} folio {datos['folio']} "
                              f"({_describir_documento(existente)}). Si este pedido va en ese documento, usa Asociar.")
        if pedido and not datos.get('rut_receptor'):
            datos['rut_receptor'] = pedido.cliente.rut
            datos['razon_social'] = pedido.cliente.razon_social or pedido.cliente.nombre
        try:
            from .conciliacion import auditar, vincular
            with transaction.atomic():
                pedido = datos.pop('pedido', None)
                doc = DocumentoTributario.objects.create(usuario=request.user, origen='manual', **datos)
                auditar(doc, 'registrar_manual', {}, request.user)
                if pedido:
                    doc = vincular(doc.pk, {'registro_tipo': 'pedido', 'registro_id': pedido.pk,
                                           'justificacion': request.data.get('comentario') or 'Documento registrado y vinculado manualmente'}, request.user)
        except ValueError as e:
            return _error(str(e))
        except IntegrityError:
            return _error(f"Ya existe {NOMBRE_TIPO[datos['tipo']].lower()} folio {datos['folio']}")
        return Response(_documento_json(doc), status=status.HTTP_201_CREATED)


class DocumentoDetailView(APIView):
    permission_classes = [IsAuthenticated]

    @transaction.atomic
    def patch(self, request, pk):
        doc = DocumentoTributario.objects.select_for_update().filter(pk=pk).first()
        if not doc:
            return _error('Documento no encontrado', status.HTTP_404_NOT_FOUND)
        from .conciliacion import auditar, instantanea
        antes = instantanea(doc)
        if 'pedido' in request.data:
            from .conciliacion import vincular
            try:
                doc = vincular(pk, {'registro_tipo': 'pedido' if request.data['pedido'] else None,
                                    'registro_id': request.data['pedido'],
                                    'justificacion': request.data.get('comentario') or 'Vínculo revisado desde el cierre de ventas'}, request.user)
            except (ValueError, TypeError) as e:
                return _error(str(e))
        try:
            datos = _datos_documento(request.data, actual=doc)
        except ValueError as e:
            return _error(str(e))
        for k, v in datos.items():
            setattr(doc, k, v)
        despues = instantanea(doc)
        if any(antes.get(c) != despues.get(c) for c in ('total', 'neto', 'iva', 'exento', 'fecha_emision', 'rut_receptor')):
            doc.estado_conciliacion = 'por_revisar'
        doc.save()
        if datos:
            auditar(doc, 'editar_documento', antes, request.user)
        return Response(_documento_json(doc))

    def delete(self, request, pk):
        doc = DocumentoTributario.objects.filter(pk=pk).first()
        if not doc:
            return _error('Documento no encontrado', status.HTTP_404_NOT_FOUND)
        if doc.origen == 'sii':
            return _error('Este documento viene del SII; no se puede borrar, solo desasociar del pedido')
        if doc.origen in ('openfactura', 'sii_directo') and doc.ambiente == 'produccion':
            return _error('Esta boleta ya fue emitida en el SII; para anularla hay que emitir una nota de crédito')
        # Un documento manual es solo lo que alguien tipeó (si el SII lo confirma,
        # la importación lo pasa a origen 'sii'): se borra junto con su historial.
        if doc.origen != 'manual' and doc.historial_conciliacion.exists():
            return _error('Este documento tiene historial de conciliación; conserva la auditoría y desvincúlalo para corregir la asociación')
        with transaction.atomic():
            doc.historial_conciliacion.all().delete()
            doc.delete()
        return Response(status=status.HTTP_204_NO_CONTENT)


class CompartirDocumentoView(APIView):
    """POST: una boleta (o factura) que cubre varios pedidos.
    {accion: 'agregar', pedido, tipo, folio}: suma el pedido al documento ya
    registrado con ese tipo y folio. {accion: 'quitar', pedido, documento}: lo saca."""
    permission_classes = [IsAuthenticated]

    @transaction.atomic
    def post(self, request):
        from .conciliacion import auditar, instantanea
        pedido = Pedido.objects.select_for_update().filter(pk=request.data.get('pedido')).first()
        if not pedido:
            return _error('Pedido no encontrado', status.HTTP_404_NOT_FOUND)
        accion = request.data.get('accion')
        if accion == 'quitar':
            doc = DocumentoTributario.objects.select_for_update().filter(
                pk=request.data.get('documento'), pedidos_adicionales=pedido).first()
            if not doc:
                return _error('El pedido no está asociado a ese documento como adicional')
            antes = instantanea(doc)
            doc.pedidos_adicionales.remove(pedido)
            auditar(doc, 'quitar_pedido', antes, request.user)
            return Response(_documento_json(doc))
        if accion != 'agregar':
            return _error('Acción inválida')
        try:
            tipo, folio = int(request.data.get('tipo')), int(request.data.get('folio'))
        except (TypeError, ValueError):
            return _error('Indica el tipo y el folio del documento')
        if pedido.estado == 'Anulado':
            return _error('El pedido está anulado')
        docs = list(DocumentoTributario.objects.select_for_update().filter(
            operacion='ventas', tipo=tipo, folio=folio).order_by('ambiente'))
        docs = [d for d in docs if d.ambiente == 'produccion'] or docs
        if not docs:
            return _error(f'No hay {NOMBRE_TIPO.get(tipo, "documento").lower()} folio {folio} registrada; regístrala primero en su pedido')
        if len(docs) > 1:
            return _error(f'Hay {len(docs)} documentos con ese tipo y folio: '
                          + '; '.join(_describir_documento(d) for d in docs)
                          + '. Borra el que está duplicado y vuelve a asociar.')
        doc = docs[0]
        if tipo not in TIPOS_VENTA:
            return _error('Solo una boleta o factura puede cubrir varios pedidos')
        if not doc.pedido_id:
            # Documento sin pedido (p. ej. del RCV): este pedido queda como principal.
            from .conciliacion import vincular
            try:
                doc = vincular(doc.pk, {'registro_tipo': 'pedido', 'registro_id': pedido.pk,
                                        'justificacion': 'Pedido asociado al documento existente por su folio'}, request.user)
            except ValueError as e:
                return _error(str(e))
            return Response(_documento_json(doc))
        if doc.pedido_id == pedido.pk or doc.pedidos_adicionales.filter(pk=pedido.pk).exists():
            return _error('El pedido ya está en este documento')
        otros = DocumentoTributario.objects.filter(operacion='ventas', ambiente=doc.ambiente, tipo__in=TIPOS_VENTA).exclude(pk=doc.pk)
        if otros.filter(Q(pedido=pedido) | Q(pedidos_adicionales=pedido)).exists():
            return _error('El pedido ya tiene su propia boleta o factura')
        antes = instantanea(doc)
        doc.pedidos_adicionales.add(pedido)
        auditar(doc, 'agregar_pedido', antes, request.user)
        return Response(_documento_json(doc))


def _importacion_json(i):
    return {'id': i.id, 'nombre_archivo': i.nombre_archivo, 'tipo': i.tipo, 'mes': i.mes, 'filas': i.filas,
            'nuevos': i.nuevos, 'actualizados': i.actualizados, 'resultado': i.resultado,
            'usuario': i.usuario.username if i.usuario else None, 'subida': i.subida,
            'sha256': i.sha256, 'encabezados': i.encabezados, 'estado_registro': i.estado_registro,
            'datos_actualizados_al': i.datos_actualizados_al}


class ImportacionSIIView(APIView):
    """GET: importaciones anteriores. POST multipart 'archivo': un CSV del RCV
    (detalle de ventas, detalle de compras o resumen)."""
    permission_classes = [IsAuthenticated]

    def get(self, request):
        return Response([_importacion_json(i) for i in ImportacionSII.objects.select_related('usuario')[:50]])

    def post(self, request):
        archivo = request.FILES.get('archivo')
        if not archivo:
            return _error('Sube el archivo CSV descargado del SII')
        if archivo.size > 10 * 1024 * 1024:
            return _error('El archivo supera 10 MB')
        try:
            actualizado = request.data.get('datos_actualizados_al')
            importacion = registrar_importacion(
                archivo.read(), archivo.name, request.user, operacion=request.data.get('operacion', ''),
                mes=request.data.get('mes', ''), estado_registro=request.data.get('estado_registro', ''),
                actualizado=date.fromisoformat(actualizado) if actualizado else None)
        except ValueError as e:
            return _error(str(e))
        return Response(_importacion_json(importacion), status=status.HTTP_201_CREATED)


def registrar_importacion(contenido, nombre, usuario, operacion='', mes='', estado_registro='', actualizado=None):
    """Lee un CSV del RCV y lo importa de forma atómica. Lanza ValueError con
    un mensaje para el usuario. Lo usan la carga manual y la sincronización."""
    datos = sii.leer_rcv(contenido, nombre, operacion)
    mes = mes or datos['mes']
    if not datos['filas']:
        raise ValueError('El archivo no trae documentos')
    if datos['tipo'] == 'resumen' and not mes:
        raise ValueError('Indica el mes del resumen')
    sii.validar_mes(mes)
    try:
        with transaction.atomic():
            # Serializa importaciones de la empresa, además de la clave única documental.
            ConfiguracionContable.actual()
            config = ConfiguracionContable.objects.select_for_update().get(pk=1)
            if datos['rut_empresa_archivo'] and datos['rut_empresa_archivo'] != sii.validar_rut(config.rut_empresa):
                raise ValueError('El RUT del nombre de archivo no corresponde a la empresa')
            importacion = ImportacionSII.objects.create(
                nombre_archivo=nombre, tipo=datos['tipo'], mes=mes, filas=len(datos['filas']),
                usuario=usuario, sha256=datos['sha256'], encabezados=datos['encabezados'],
                estado_registro=estado_registro, datos_actualizados_al=actualizado)
            if datos['tipo'] in ('ventas', 'compras'):
                resultado = sii.importar_documentos(datos['filas'], importacion, usuario)
                resultado.update(sii.comparar_por_folio(importacion))
                importacion.nuevos, importacion.actualizados = resultado['nuevos'], resultado['actualizados']
            else:
                resultado = sii.resumen_boletas(datos['filas'], mes)
            importacion.resultado = sii.json_seguro(resultado)
            importacion.save()
    except IntegrityError as e:
        raise ValueError('Conflicto de identidad documental; revisa los RUT y folios') from e
    return importacion


class ImportacionSIIDetailView(APIView):
    """DELETE: deshace una importación del RCV (p. ej. un archivo subido en la
    sección equivocada). Solo se permite si cada documento que creó sigue como
    quedó: sin vínculos a pedidos/facturas, sin revisiones posteriores y sin
    haber reemplazado un documento existente. Así no se pierde nada revisado."""
    permission_classes = [IsAuthenticated]

    @transaction.atomic
    def delete(self, request, pk):
        imp = ImportacionSII.objects.select_for_update().filter(pk=pk).first()
        if not imp:
            return _error('Importación no encontrada', status.HTTP_404_NOT_FOUND)
        docs = list(DocumentoTributario.objects.select_for_update().filter(importacion=imp))
        bloqueados = []
        for d in docs:
            historial = list(d.historial_conciliacion.all())
            creado_por_esta = (len(historial) == 1 and historial[0].accion == 'importar' and historial[0].antes == {})
            vinculado = any((d.pedido_id, d.factura_id, d.gasto_id, d.nota_compra_id)) or d.pedidos_adicionales.exists()
            if d.origen != 'sii' or not creado_por_esta or vinculado:
                bloqueados.append(d.folio)
        if bloqueados:
            return _error(f'No se puede deshacer: {len(bloqueados)} documento(s) tienen cambios posteriores o vínculos '
                          f'(folios {", ".join(str(f) for f in bloqueados[:10])})')
        HistorialConciliacion.objects.filter(documento__in=docs).delete()
        DocumentoTributario.objects.filter(pk__in=[d.pk for d in docs]).delete()
        imp.delete()
        return Response({'documentos_eliminados': len(docs)})


class ConexionSIIView(APIView):
    """GET: si el certificado está configurado y sus datos (no llama al SII).
    POST: prueba la conexión pidiendo un token al SII."""
    permission_classes = [IsAuthenticated]

    def get(self, request):
        if not certificado.configurado():
            return Response({'configurado': False})
        try:
            c = certificado.cargar()
        except SIIError as e:
            return Response({'configurado': True, 'error': str(e)})
        return Response({'configurado': True, 'titular': c.titular, 'rut': c.rut, 'vence': c.vence,
                         'vencido': c.vence < datetime.now(c.vence.tzinfo)})

    def post(self, request):
        try:
            auth.token('produccion', forzar=True)
        except SIIError as e:
            return _error(str(e), status.HTTP_502_BAD_GATEWAY)
        return Response({'ok': True})


class SincronizarRCVView(APIView):
    """POST {mes}: descarga del SII el detalle de ventas y las cuatro secciones
    de compras del mes y las importa como si se hubieran subido. Una sección
    idéntica a la última importada no se vuelve a registrar."""
    permission_classes = [IsAuthenticated]

    def post(self, request):
        mes = request.data.get('mes', '')
        try:
            sii.validar_mes(mes)
            rut = sii.validar_rut(ConfiguracionContable.actual().rut_empresa)
        except ValueError as e:
            return _error(str(e))
        if not certificado.configurado():
            return _error('Falta configurar el certificado digital en el servidor')
        hoy = datetime.now(ZONA).date()
        pasos = [('ventas', '')] + [('compras', e) for e in rcv.ESTADOS_COMPRA]
        resultados = []
        for operacion, estado in pasos:
            fila = {'operacion': operacion, 'estado_registro': estado}
            resultados.append(fila)
            try:
                contenido = rcv.descargar(rut, mes, operacion, estado or 'registrado')
            except SIIError as e:
                fila['error'] = str(e)
                if isinstance(e, rcv.TokenVencido) or len(resultados) == 1:
                    break  # sin sesión o sin SII no tiene sentido seguir con las demás secciones
                continue
            if not contenido:
                fila['resultado'] = 'sin_documentos'
                continue
            seccion = f'_{estado.upper()}' if estado else ''
            nombre = f'RCV_{operacion.upper()}{seccion}_{rut}_{mes.replace("-", "")}.csv'
            ultima = (ImportacionSII.objects.filter(mes=mes, tipo=operacion, estado_registro=estado,
                                                    nombre_archivo__startswith='RCV_').order_by('-id').first())
            if ultima and ultima.sha256 == hashlib.sha256(contenido).hexdigest():
                fila['resultado'] = 'sin_cambios'
                continue
            try:
                imp = registrar_importacion(contenido, nombre, request.user, operacion=operacion, mes=mes,
                                            estado_registro=estado, actualizado=hoy)
            except ValueError as e:
                fila['error'] = str(e)
                continue
            fila['resultado'] = 'importado'
            fila['importacion'] = _importacion_json(imp)
        if not any('resultado' in f for f in resultados):
            return _error(next(f['error'] for f in resultados if 'error' in f), status.HTTP_502_BAD_GATEWAY)
        return Response({'mes': mes, 'secciones': resultados})


class EmitirBoletaView(APIView):
    """POST: emite la boleta electrónica del pedido en OpenFactura y la registra
    como documento con su PDF (también sirve para reintentar una emisión
    automática que falló). Un pedido emite una sola boleta: la clave de
    idempotencia hace que un reintento devuelva la misma en vez de otra."""
    permission_classes = [IsAuthenticated]

    def post(self, request, pk):
        pedido = boletas._cargar(pk)
        if not pedido or pedido.estado == 'Anulado':
            return _error('Pedido no encontrado o anulado', status.HTTP_404_NOT_FOUND)
        previo = boletas.documento_previo(pedido)
        if previo:
            return _error(f'El pedido ya tiene {NOMBRE_TIPO[previo.tipo].lower()} N° {previo.folio}')
        try:
            doc = boletas.emitir_boleta_pedido(pedido, usuario=request.user)
        except boletas.EmisionError as e:
            return _error(str(e), status.HTTP_400_BAD_REQUEST if e.datos else status.HTTP_502_BAD_GATEWAY)
        return Response(_documento_json(doc), status=status.HTTP_201_CREATED)


class EstadoDocumentoView(APIView):
    """POST: consulta el estado del documento ante el SII (OpenFactura o envío
    directo; si el envío directo nunca salió, lo reenvía)."""
    permission_classes = [IsAuthenticated]

    def post(self, request, pk):
        doc = DocumentoTributario.objects.filter(pk=pk, origen__in=['openfactura', 'sii_directo']).first()
        if not doc:
            return _error('Documento no encontrado', status.HTTP_404_NOT_FOUND)
        if doc.origen == 'sii_directo':
            try:
                sii_emision.actualizar_estado(doc)
            except SIIError as e:
                return _error(f'SII: {e}', status.HTTP_502_BAD_GATEWAY)
            return Response(_documento_json(doc))
        try:
            doc.estado_sii = openfactura.estado(doc.token)
        except openfactura.OpenFacturaError as e:
            return _error(f'OpenFactura: {e}', status.HTTP_502_BAD_GATEWAY)
        doc.save(update_fields=['estado_sii'])
        return Response(_documento_json(doc))


class CAFView(APIView):
    """GET: CAF cargados con sus folios disponibles. POST (multipart 'archivo'):
    sube un CAF del SII para el ambiente actual (SII_AMBIENTE)."""
    permission_classes = [IsAuthenticated]

    def get(self, request):
        return Response([{
            'id': c.id, 'tipo': c.tipo, 'tipo_nombre': NOMBRE_TIPO.get(c.tipo, str(c.tipo)), 'ambiente': c.ambiente,
            'desde': c.desde, 'hasta': c.hasta, 'siguiente': c.siguiente, 'disponibles': c.disponibles,
            'fecha_autorizacion': c.fecha_autorizacion, 'creado': c.creado,
        } for c in CAF.objects.all()])

    def post(self, request):
        archivo = request.FILES.get('archivo')
        if not archivo:
            return _error('Falta el archivo CAF (.xml)')
        if archivo.size > 50_000:
            return _error('El archivo es demasiado grande para ser un CAF')
        try:
            c = sii_caf.guardar(archivo.read(), sii_envio.ambiente(), ConfiguracionContable.actual().rut_empresa,
                                usuario=request.user)
        except SIIError as e:
            return _error(str(e))
        return Response({'id': c.id, 'tipo': c.tipo, 'desde': c.desde, 'hasta': c.hasta, 'ambiente': c.ambiente},
                        status=status.HTTP_201_CREATED)


CAMPOS_EMISOR = ('rut_empresa', 'razon_social', 'giro', 'direccion', 'comuna',
                 'sii_fecha_resolucion', 'sii_numero_resolucion')


def _diagnostico_emision():
    """Lo que falta para emitir directo al SII, para mostrarlo en pantalla."""
    from importlib.util import find_spec
    from .sii_dte import pdf as sii_pdf, xsd as sii_xsd
    cfg = ConfiguracionContable.actual()
    try:
        amb = sii_envio.ambiente()
        transporte = sii_envio.transporte(amb)
    except SIIError:
        amb, transporte = 'invalido', ''
    folios = sum(c.disponibles for c in CAF.objects.filter(tipo=39, ambiente=amb))
    checks = [
        ('certificado', certificado.configurado(), 'Certificado digital (SII_CERT_PFX_B64 y SII_CERT_PASSWORD)'),
        ('emisor', bool(cfg.rut_empresa and cfg.razon_social and cfg.giro), 'RUT, razón social y giro del emisor'),
        ('resolucion', bool(cfg.sii_fecha_resolucion), 'Fecha de resolución del SII'),
        ('folios', folios > 0, f'Folios CAF de boletas en {amb}'),
        ('xsd', sii_xsd.disponible(), 'Esquemas XSD oficiales para validar el XML'),
        ('pdf417', find_spec('pdf417gen') is not None, 'Librería pdf417gen para el timbre del PDF'),
    ]
    return {'ambiente': amb, 'transporte': transporte, 'proveedor': boletas.proveedor(), 'folios_disponibles': folios,
            'url_verificacion': sii_pdf.url_verificacion(),
            'requisitos': [{'clave': k, 'ok': ok, 'detalle': d} for k, ok, d in checks]}


class EmisorSIIView(APIView):
    """GET: datos del emisor y diagnóstico de la emisión directa. PUT: guarda
    los datos del emisor (van en cada boleta)."""
    permission_classes = [IsAuthenticated]

    def _json(self):
        cfg = ConfiguracionContable.actual()
        return {'emisor': {k: getattr(cfg, k) for k in CAMPOS_EMISOR}, **_diagnostico_emision()}

    def get(self, request):
        return Response(self._json())

    def put(self, request):
        cfg = ConfiguracionContable.actual()
        datos = request.data
        try:
            for k in CAMPOS_EMISOR:
                if k not in datos:
                    continue
                v = datos[k]
                if k == 'sii_fecha_resolucion':
                    v = date.fromisoformat(v) if v else None
                elif k == 'sii_numero_resolucion':
                    v = int(v or 0)
                else:
                    v = str(v or '').strip()[:ConfiguracionContable._meta.get_field(k).max_length]
                setattr(cfg, k, v)
        except (TypeError, ValueError):
            return _error('Fecha o número de resolución inválido')
        if cfg.rut_empresa:
            try:
                sii.validar_rut(cfg.rut_empresa)
            except ValueError:
                return _error('El RUT de la empresa no es válido')
        cfg.save()
        return Response(self._json())
