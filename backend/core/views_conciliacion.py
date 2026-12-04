from datetime import date
from decimal import Decimal, InvalidOperation

from django.db import transaction
from django.utils import timezone
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from . import conciliacion as c
from .models import CierreTributario, DocumentoTributario, Factura, Gasto, Pedido, Periodo
from .sii import json_seguro, validar_mes
from .views_tesoreria import _error


class FacturaF29View(APIView):
    """PATCH {accion, mes}: decide cómo entra una factura de compra en el F29 del
    mes. 'considerar' la declara en el mes, 'postergar' la pasa al mes siguiente
    y 'excluir' la deja fuera por no ser de la empresa. No modifica la factura ni
    su stock ni sus pagos."""
    permission_classes = [IsAuthenticated]

    modelo, no_encontrado = Factura, 'Factura no encontrada'

    def patch(self, request, pk):
        factura = self.modelo.objects.filter(pk=pk).first()
        if not factura:
            return _error(self.no_encontrado, 404)
        if self.modelo is Gasto and not factura.con_factura:
            return _error('Solo un gasto con factura entra al F29')
        accion, mes = request.data.get('accion'), request.data.get('mes')
        try:
            validar_mes(mes)
        except (ValueError, TypeError):
            return _error('Mes inválido, usa AAAA-MM')
        if accion not in ('considerar', 'postergar', 'excluir'):
            return _error('Acción inválida')
        if accion == 'excluir':
            factura.excluir_f29 = True
        else:
            factura.excluir_f29 = False
            destino = mes if accion == 'considerar' else c.mes_siguiente(mes)
            if destino < factura.fecha.strftime('%Y-%m'):
                return _error('No se puede declarar antes del mes de la factura')
            factura.mes_f29 = '' if destino == factura.fecha.strftime('%Y-%m') else destino
        factura.save(update_fields=['excluir_f29', 'mes_f29'])
        return Response({'id': factura.pk, 'estado': c.estado_f29(factura, mes),
                         'mes_f29': factura.mes_f29 or factura.fecha.strftime('%Y-%m')})


class GastoF29View(FacturaF29View):
    """Igual que FacturaF29View, para un gasto con factura."""
    modelo, no_encontrado = Gasto, 'Gasto no encontrado'


class ConciliacionMesView(APIView):
    permission_classes = [IsAuthenticated]

    def get(self, request):
        try:
            periodo_id = request.query_params.get('periodo')
            periodo = Periodo.objects.get(pk=int(periodo_id)) if periodo_id else None
            resultado = c.resumen_mes(request.query_params.get('mes'), periodo=periodo)
        except (ValueError, TypeError, Periodo.DoesNotExist):
            return _error('Período inválido, usa AAAA-MM')
        for campo in ('tipo', 'estado_conciliacion', 'operacion'):
            if request.query_params.get(campo):
                resultado['documentos'] = [d for d in resultado['documentos'] if str(d[campo]) == request.query_params[campo]]
        return Response(resultado)

    @transaction.atomic
    def put(self, request):
        try:
            mes = validar_mes(request.data.get('mes'))
            declarado = request.data.get('declarado')
            if declarado is not None:
                if not isinstance(declarado, dict) or not str(declarado.get('folio_f29') or '').strip():
                    raise ValueError('Indica el folio F29 para registrar la declaración')
                monto = Decimal(str(declarado.get('total_pagado')))
                if not monto.is_finite() or monto < 0 or monto >= Decimal('100000000000'):
                    raise ValueError('Total declarado inválido')
                fecha = date.fromisoformat(declarado.get('fecha', ''))
            cierre, _ = CierreTributario.objects.get_or_create(mes=mes)
            cierre = CierreTributario.objects.select_for_update().get(pk=cierre.pk)
            if declarado is not None and cierre.declarado:
                raise ValueError('Ya existe declaración registrada; su copia se conserva sin sobrescribir')
            fundamento = str(request.data.get('fundamento') or '').strip()
            if not fundamento:
                raise ValueError('Indica el fundamento de los parámetros del mes')
            campos = ('tasa_ppm', 'base_ppm', 'ppm_informado_sii', 'remanente_anterior',
                      'remanente_anticipo_anterior', 'otros_impuestos', 'retenciones')
            valores = {}
            for campo in campos:
                if campo not in request.data:
                    continue
                valor = request.data[campo]
                if valor is None and campo not in ('otros_impuestos', 'retenciones'):
                    valores[campo] = None
                    continue
                valor = Decimal(str(valor))
                if not valor.is_finite() or valor < 0 or valor >= Decimal('100000000000') or (campo == 'tasa_ppm' and valor > 100):
                    raise ValueError(f'{campo} fuera de rango')
                precision = Decimal('.0001') if campo == 'tasa_ppm' else Decimal('.01')
                if valor != valor.quantize(precision):
                    raise ValueError(f'Demasiados decimales en {campo}')
                valores[campo] = valor
        except (ValueError, TypeError, InvalidOperation) as e:
            return _error(str(e))
        antes = {campo: getattr(cierre, campo) for campo in campos}
        for campo, valor in valores.items():
            setattr(cierre, campo, valor)
        cierre.fundamento = fundamento
        evento = {'usuario': request.user.username, 'fecha': timezone.now(), 'antes': antes,
                  'despues': valores, 'fundamento': fundamento}
        cierre.historial = [*cierre.historial, json_seguro(evento)]
        cierre.save()
        # Declarado es un registro explícito del usuario, nunca inferido de una estimación.
        if 'declarado' in request.data:
            declarado = request.data['declarado']
            cierre.declarado = json_seguro({'folio_f29': str(declarado['folio_f29'])[:60], 'total_pagado': monto,
                                           'fecha': fecha, 'usuario': request.user.username,
                                           'registrado_el': timezone.now(), 'resumen_al_declarar': c.resumen_mes(mes)})
            cierre.save(update_fields=['declarado'])
        return Response(c.resumen_mes(mes))


class ConciliacionDocumentoView(APIView):
    permission_classes = [IsAuthenticated]

    def get(self, request, pk):
        doc = DocumentoTributario.objects.filter(pk=pk).first()
        if not doc:
            return _error('Documento no encontrado', 404)
        return Response({'documento': c.fila_documento(doc), 'candidatos': c.candidatos(doc),
                         'historial': [{'accion': h.accion, 'antes': h.antes, 'despues': h.despues,
                                        'usuario': h.usuario.username if h.usuario else None, 'fecha': h.fecha}
                                       for h in doc.historial_conciliacion.select_related('usuario')]})

    def patch(self, request, pk):
        try:
            if not set(request.data) <= {'registro_tipo', 'registro_id', 'justificacion', 'credito_validado', 'anticipo_validado'}:
                return _error('La conciliación no modifica folios, fechas ni montos del documento')
            doc = c.vincular(pk, request.data, request.user)
        except DocumentoTributario.DoesNotExist:
            return _error('Documento no encontrado', 404)
        except (ValueError, TypeError) as e:
            return _error(str(e))
        return Response(c.fila_documento(doc))


class FechaEntregaView(APIView):
    permission_classes = [IsAuthenticated]

    @transaction.atomic
    def patch(self, request, pk):
        pedido = Pedido.objects.select_for_update().filter(pk=pk).first()
        if not pedido:
            return _error('Pedido no encontrado', 404)
        try:
            valor = request.data.get('fecha_entrega')
            fecha = date.fromisoformat(valor) if valor else None
        except (ValueError, TypeError):
            return _error('Fecha de entrega inválida')
        pedido.fecha_entrega = fecha
        antes = {d.pk: c.instantanea(d) for d in pedido.documentos.all()}
        pedido.save(update_fields=['fecha_entrega'])
        for doc in pedido.documentos.all():
            doc.pedido = pedido
            c.auditar(doc, 'fecha_entrega', antes[doc.pk], request.user)
        return Response({'id': pedido.pk, 'fecha_entrega': fecha})
