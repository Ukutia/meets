import os
import tempfile
from datetime import date, timedelta
from io import StringIO
from unittest import mock

from django.core.cache import cache
from django.core.management import call_command
from django.test import override_settings
from django.urls import reverse
from django.utils import timezone

from . import boletas, openfactura
from .models import DetallePedido, DocumentoTributario, Pedido
from .test_cierre import CierreBase
from .test_openfactura import FalsoOpenFactura


@override_settings(MEDIA_ROOT=tempfile.mkdtemp())
class BoletasAutomaticasTests(CierreBase):
    def setUp(self):
        super().setUp()
        cache.clear()
        self.falso = FalsoOpenFactura()
        # 'falla': None | 'antes' (OpenFactura rechaza) | 'despues' (emite pero la respuesta se pierde)
        self.falla = None
        self.patches = [
            mock.patch.object(openfactura, '_pedir', self._pedir),
            mock.patch.dict(os.environ, {'OPENFACTURA_API_KEY': 'k', 'OPENFACTURA_URL': openfactura.URL_PRUEBAS, 'BOLETAS_AUTOMATICAS': '1', 'SII_EMISION': 'openfactura'}),
            mock.patch.object(boletas, 'EN_HILO', False),
        ]
        for p in self.patches:
            p.start()
        self.addCleanup(lambda: [p.stop() for p in reversed(self.patches)])

    def _pedir(self, metodo, ruta, cuerpo=None, encabezados=None):
        if ruta == '/v2/dte/document' and self.falla == 'antes':
            raise openfactura.OpenFacturaError('Servicio no disponible', 'OF-99', [], 500)
        r = self.falso(metodo, ruta, cuerpo, encabezados)
        if ruta == '/v2/dte/document' and self.falla == 'despues':
            raise openfactura.OpenFacturaError('Tiempo de espera agotado', 'OF-TIMEOUT', [], 504)
        return r

    def pagar(self):
        with self.captureOnCommitCallbacks(execute=True):
            p = Pedido.objects.get(pk=self.pedido.pk)
            p.estado = 'Pagado'
            p.save()
        return Pedido.objects.get(pk=self.pedido.pk)

    def pedido_db(self):
        return Pedido.objects.get(pk=self.pedido.pk)

    def poner(self, **campos):
        Pedido.objects.filter(pk=self.pedido.pk).update(**campos)

    # 1
    def test_pagado_emite_la_boleta(self):
        p = self.pagar()
        self.assertEqual((p.boleta_estado, p.boleta_intentos, p.boleta_error), ('emitida', 1, ''))
        doc = DocumentoTributario.objects.get()
        self.assertEqual((doc.tipo, doc.origen, doc.pedido_id, doc.folio), (39, 'openfactura', p.pk, 701))
        self.assertEqual(len(self.falso.enviados), 1)

    # 2
    def test_guardar_de_nuevo_no_vuelve_a_emitir(self):
        self.pagar()
        with self.captureOnCommitCallbacks(execute=True):
            p = self.pedido_db()
            p.observaciones = 'otro cambio'
            p.save()
        self.assertEqual(len(self.falso.enviados), 1)
        self.assertEqual(DocumentoTributario.objects.count(), 1)
        self.assertEqual(self.pedido_db().boleta_intentos, 1)

    def test_instancia_vieja_no_pisa_el_resultado(self):
        """El pedido que quedó Pagado en memoria dice 'pendiente'; guardarlo otra vez
        después de emitir no debería devolver el estado de la boleta a 'pendiente'."""
        with self.captureOnCommitCallbacks(execute=True):
            p = Pedido.objects.get(pk=self.pedido.pk)
            p.estado = 'Pagado'
            p.save()
        self.assertEqual(self.pedido_db().boleta_estado, 'emitida')
        p.observaciones = 'nota'
        p.save()
        db = self.pedido_db()
        self.assertEqual((db.boleta_estado, db.boleta_intentos), ('emitida', 1))

    # 3
    def test_factura_no_emite(self):
        self.poner(tipo_recibo='Factura')
        p = self.pagar()
        self.assertEqual(p.boleta_estado, '')
        self.assertEqual(self.falso.enviados, [])

    # 4
    def test_apagada_por_variable_no_emite(self):
        with mock.patch.dict(os.environ, {'BOLETAS_AUTOMATICAS': '0'}):
            p = self.pagar()
            self.assertEqual(boletas.reintentar_pendientes(), {})
        self.assertEqual(p.boleta_estado, '')
        self.assertEqual(self.falso.enviados, [])

    def test_sin_clave_no_emite(self):
        with mock.patch.dict(os.environ, {'OPENFACTURA_API_KEY': ''}):
            p = self.pagar()
            self.assertEqual(boletas.reintentar_pendientes(), {})
        self.assertEqual(p.boleta_estado, '')
        self.assertEqual(self.falso.enviados, [])

    # 5
    def test_fallo_de_openfactura_y_reintento(self):
        self.falla = 'antes'
        p = self.pagar()
        self.assertEqual((p.boleta_estado, p.boleta_intentos), ('error', 1))
        self.assertIn('OpenFactura', p.boleta_error)
        self.assertIn('Servicio no disponible', p.boleta_error)
        self.assertFalse(DocumentoTributario.objects.exists())

        self.falla = None
        self.assertEqual(boletas.reintentar_pendientes(), {'emitida': 1})
        p = self.pedido_db()
        self.assertEqual((p.boleta_estado, p.boleta_intentos, p.boleta_error), ('emitida', 2, ''))
        self.assertEqual(DocumentoTributario.objects.count(), 1)

    # 6
    def test_reintento_recupera_el_mismo_folio(self):
        self.falla = 'despues'  # OpenFactura emitió, pero aquí se perdió la respuesta
        p = self.pagar()
        self.assertEqual((p.boleta_estado, p.boleta_intentos), ('error', 1))
        self.assertEqual(len(self.falso.emitidos), 1)
        self.assertFalse(DocumentoTributario.objects.exists())

        self.falla = None
        self.assertEqual(boletas.reintentar_pendientes(), {'emitida': 1})
        self.assertEqual(len(self.falso.emitidos), 1)
        doc = DocumentoTributario.objects.get()
        self.assertEqual(doc.folio, 701)
        p = self.pedido_db()
        self.assertEqual((p.boleta_estado, p.boleta_intentos), ('emitida', 2))

    # 7
    def test_sin_pesar_es_error_de_datos_y_respeta_max_intentos(self):
        DetallePedido.objects.filter(pedido=self.pedido).update(total_venta=0)
        p = self.pagar()
        self.assertEqual((p.boleta_estado, p.boleta_intentos), ('error', 1))
        self.assertIn('pesa el producto', p.boleta_error)
        self.assertEqual(self.falso.enviados, [])

        self.poner(boleta_intentos=boletas.MAX_INTENTOS)
        self.assertEqual(boletas.reintentar_pendientes(), {})
        p = self.pedido_db()
        self.assertEqual((p.boleta_estado, p.boleta_intentos), ('error', boletas.MAX_INTENTOS))

        # Con intentos disponibles sí lo vuelve a intentar (y vuelve a fallar).
        self.poner(boleta_intentos=boletas.MAX_INTENTOS - 1)
        self.assertEqual(boletas.reintentar_pendientes(), {'error': 1})
        self.assertEqual(self.pedido_db().boleta_intentos, boletas.MAX_INTENTOS)
        self.assertEqual(self.falso.enviados, [])

    # 8
    def test_pendiente_vencido_se_reintenta_y_reciente_no(self):
        self.poner(estado='Pagado', boleta_estado='pendiente',
                   boleta_ultimo_intento=timezone.now() - timedelta(minutes=1))
        self.assertEqual(boletas.reintentar_pendientes(), {})
        self.assertEqual(self.pedido_db().boleta_estado, 'pendiente')
        self.assertEqual(self.falso.enviados, [])

        self.poner(boleta_ultimo_intento=timezone.now() - boletas.PENDIENTE_VENCIDO - timedelta(minutes=1))
        self.assertEqual(boletas.reintentar_pendientes(), {'emitida': 1})
        self.assertEqual(self.pedido_db().boleta_estado, 'emitida')
        self.assertEqual(len(self.falso.enviados), 1)

    # 9
    def test_con_documento_manual_queda_emitida_sin_emitir(self):
        DocumentoTributario.objects.create(tipo=39, folio=5, fecha_emision=date.today(), neto=20168, iva=3832,
                                           total=24000, pedido=self.pedido, ambiente=openfactura.ambiente())
        p = self.pagar()
        self.assertEqual(p.boleta_estado, 'emitida')
        self.assertEqual(self.falso.enviados, [])
        self.assertEqual(DocumentoTributario.objects.count(), 1)

    # 10
    def test_pendiente_anulado_antes_de_procesar_se_suelta(self):
        self.poner(estado='Anulado', boleta_estado='pendiente', boleta_ultimo_intento=timezone.now())
        self.assertEqual(boletas.procesar(self.pedido.pk), '')
        self.assertEqual(self.pedido_db().boleta_estado, '')
        self.assertEqual(self.falso.enviados, [])

    # 11
    def test_comando_reintenta_pedidos_en_error(self):
        self.poner(estado='Pagado', boleta_estado='error', boleta_intentos=1, boleta_error='fallo previo')
        out = StringIO()
        call_command('emitir_boletas_pendientes', stdout=out, stderr=StringIO())
        p = self.pedido_db()
        self.assertEqual((p.boleta_estado, p.boleta_intentos, p.boleta_error), ('emitida', 2, ''))
        self.assertEqual(DocumentoTributario.objects.count(), 1)
        self.assertEqual(len(self.falso.enviados), 1)

    # 12
    def test_vista_manual_deja_boleta_emitida(self):
        r = self.client.post(reverse('emitir_boleta', args=[self.pedido.id]))
        self.assertEqual(r.status_code, 201, r.content)
        self.assertEqual(self.pedido_db().boleta_estado, 'emitida')
        self.assertEqual(DocumentoTributario.objects.get().origen, 'openfactura')
        self.assertEqual(len(self.falso.enviados), 1)
