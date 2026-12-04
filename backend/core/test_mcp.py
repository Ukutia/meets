import io
import json
from datetime import timedelta
from decimal import Decimal

from django.contrib.auth.models import User
from django.core.management import call_command
from django.test import Client, override_settings
from django.urls import reverse
from django.utils import timezone

from .mcp_server import crear_token
from .mcp_tools import HERRAMIENTAS
from .models import Cliente, Cobro, Pedido, RegistroMCP, TokenMCP, Vendedor
from .test_finanzas import BaseFinanzas


class BaseMCP(BaseFinanzas):
    def setUp(self):
        super().setUp()
        self.pedido = Pedido.objects.get(id=self.crear_pedido().json()['id'])  # 24.000, de Ana
        self.admin = User.objects.create_user(username='jefe', password='x', is_staff=True)
        _, self.token_admin = crear_token(self.admin, 'admin')
        self.vendedor.user = self.user
        self.vendedor.save()
        _, self.token_vendedor = crear_token(self.user, 'vendedor')
        # Cliente y pedido de otro vendedor: Ana no debe verlos.
        self.otro_vendedor = Vendedor.objects.create(nombre='Beto', sigla='BE')
        self.otro_cliente = Cliente.objects.create(nombre='Ajeno', direccion='y', vendedor=self.otro_vendedor)
        self.pedido_ajeno = Pedido.objects.create(cliente=self.otro_cliente, vendedor=self.otro_vendedor,
                                                  total=Decimal('5000'))
        self.http = Client()

    def rpc(self, metodo, params=None, token=None, id_=1, en_url=False):
        token = token or self.token_admin
        cuerpo = {'jsonrpc': '2.0', 'id': id_, 'method': metodo}
        if params is not None:
            cuerpo['params'] = params
        if en_url:
            return self.http.post(f'/mcp/{token}/', json.dumps(cuerpo), content_type='application/json')
        return self.http.post('/mcp/', json.dumps(cuerpo), content_type='application/json',
                              HTTP_AUTHORIZATION=f'Bearer {token}')

    def tool(self, nombre, token=None, **args):
        r = self.rpc('tools/call', {'name': nombre, 'arguments': args}, token=token)
        self.assertEqual(r.status_code, 200, r.content)
        resultado = r.json()['result']
        return resultado, json.loads(resultado['content'][0]['text']) if not resultado['isError'] else None


class ProtocoloTests(BaseMCP):
    def test_initialize_negocia_version(self):
        r = self.rpc('initialize', {'protocolVersion': '2025-06-18', 'capabilities': {},
                                    'clientInfo': {'name': 't', 'version': '1'}})
        res = r.json()['result']
        self.assertEqual(res['protocolVersion'], '2025-06-18')
        self.assertIn('tools', res['capabilities'])
        r = self.rpc('initialize', {'protocolVersion': '1999-01-01'})
        self.assertEqual(r.json()['result']['protocolVersion'], '2025-11-25')

    def test_notificacion_responde_202(self):
        r = self.http.post('/mcp', json.dumps({'jsonrpc': '2.0', 'method': 'notifications/initialized'}),
                           content_type='application/json', HTTP_AUTHORIZATION=f'Bearer {self.token_admin}')
        self.assertEqual(r.status_code, 202)

    def test_lote_y_errores(self):
        cuerpo = [{'jsonrpc': '2.0', 'id': 1, 'method': 'ping'}, {'jsonrpc': '2.0', 'id': 2, 'method': 'nada'}]
        r = self.http.post('/mcp/', json.dumps(cuerpo), content_type='application/json',
                           HTTP_AUTHORIZATION=f'Bearer {self.token_admin}')
        self.assertEqual(r.json()[0]['result'], {})
        self.assertEqual(r.json()[1]['error']['code'], -32601)
        r = self.http.post('/mcp/', 'no json', content_type='application/json',
                           HTTP_AUTHORIZATION=f'Bearer {self.token_admin}')
        self.assertEqual(r.json()['error']['code'], -32700)

    def test_get_no_permitido(self):
        self.assertEqual(self.http.get('/mcp/').status_code, 405)

    def test_herramientas_marcadas_solo_lectura(self):
        tools = self.rpc('tools/list').json()['result']['tools']
        self.assertEqual(len(tools), len(HERRAMIENTAS))
        self.assertTrue(all(t['annotations']['readOnlyHint'] for t in tools))


class AutenticacionTests(BaseMCP):
    def test_sin_token_o_token_malo(self):
        r = self.http.post('/mcp/', '{}', content_type='application/json')
        self.assertEqual(r.status_code, 401)
        self.assertIn('Bearer', r['WWW-Authenticate'])
        self.assertEqual(self.rpc('ping', token='mym_falso').status_code, 401)

    def test_token_en_url(self):
        self.assertEqual(self.rpc('ping', en_url=True).json()['result'], {})

    def test_revocado_vencido_o_usuario_inactivo(self):
        t = TokenMCP.objects.get(usuario=self.admin)
        t.activo = False
        t.save()
        self.assertEqual(self.rpc('ping').status_code, 401)
        t.activo, t.expira = True, timezone.now() - timedelta(minutes=1)
        t.save()
        self.assertEqual(self.rpc('ping').status_code, 401)
        t.expira = None
        t.save()
        self.admin.is_active = False
        self.admin.save()
        self.assertEqual(self.rpc('ping').status_code, 401)

    def test_usuario_sin_rol_no_entra(self):
        nadie = User.objects.create_user(username='nadie')
        _, token = crear_token(nadie, 'x')
        self.assertEqual(self.rpc('ping', token=token).status_code, 401)

    def test_solo_se_guarda_el_hash(self):
        t = TokenMCP.objects.get(usuario=self.admin)
        self.assertNotIn(self.token_admin, (t.huella, t.prefijo))

    @override_settings(MCP_LIMITE_POR_MINUTO=2)
    def test_limite_por_minuto(self):
        self.tool('listar_vendedores')
        self.tool('listar_vendedores')
        r = self.rpc('tools/call', {'name': 'listar_vendedores', 'arguments': {}})
        self.assertEqual(r.json()['error']['code'], -32000)
        self.assertEqual(RegistroMCP.objects.count(), 2)

    def test_comando_crear_y_revocar(self):
        call_command('token_mcp', 'crear', 'jefe', '--nombre', 'cli', '--dias', '30', stdout=io.StringIO())
        t = TokenMCP.objects.get(nombre='cli')
        self.assertIsNotNone(t.expira)
        call_command('token_mcp', 'revocar', str(t.pk), stdout=io.StringIO())
        t.refresh_from_db()
        self.assertFalse(t.activo)


class PermisosTests(BaseMCP):
    def test_vendedor_no_ve_herramientas_financieras(self):
        nombres = {t['name'] for t in self.rpc('tools/list', token=self.token_vendedor).json()['result']['tools']}
        self.assertIn('listar_pedidos', nombres)
        self.assertNotIn('resumen_contable', nombres)
        res, _ = self.tool('resumen_contable', token=self.token_vendedor, desde_mes='2026-01', hasta_mes='2026-12')
        self.assertTrue(res['isError'])

    def test_vendedor_solo_ve_lo_suyo(self):
        _, datos = self.tool('listar_pedidos', token=self.token_vendedor)
        self.assertEqual([p['id'] for p in datos['pedidos']], [self.pedido.id])
        res, _ = self.tool('ver_pedido', token=self.token_vendedor, pedido_id=self.pedido_ajeno.id)
        self.assertTrue(res['isError'])
        _, datos = self.tool('buscar_clientes', token=self.token_vendedor)
        self.assertEqual([c['nombre'] for c in datos['clientes']], ['Cliente'])
        _, datos = self.tool('search', token=self.token_vendedor, query='Ajeno')
        self.assertEqual(datos['results'], [])

    def test_vendedor_no_ve_costos(self):
        _, datos = self.tool('ver_pedido', token=self.token_vendedor, pedido_id=self.pedido.id)
        self.assertNotIn('margen', datos['lineas'][0])
        _, datos = self.tool('resumen_ventas', token=self.token_vendedor, desde='2000-01-01', hasta='2100-01-01')
        self.assertNotIn('margen', datos['totales'])

    def test_argumentos_desconocidos_rechazados(self):
        res, _ = self.tool('listar_pedidos', borrar=True)
        self.assertTrue(res['isError'])


class HerramientasTests(BaseMCP):
    def test_pedido_y_saldo(self):
        Cobro.objects.create(pedido=self.pedido, fecha=timezone.localdate(), monto=Decimal('4000'))
        _, datos = self.tool('ver_pedido', pedido_id=self.pedido.id)
        self.assertEqual(datos['total'], 24000)
        self.assertEqual(datos['saldo'], 20000)
        self.assertEqual(datos['lineas'][0]['margen'], 24000 - 16000)
        _, datos = self.tool('cuentas_por_cobrar')
        self.assertEqual(datos['saldo_total'], 20000 + 5000)

    def test_stock(self):
        _, datos = self.tool('listar_productos', texto='Lomo')
        p = datos['productos'][0]
        self.assertEqual((p['stock_unidades'], p['stock_kilos']), (9, 18))

    def test_resumen_ventas(self):
        for agrupar in ('dia', 'mes', 'producto', 'vendedor', 'cliente'):
            res, datos = self.tool('resumen_ventas', desde='2000-01-01', hasta='2100-01-01', agrupar_por=agrupar)
            self.assertFalse(res['isError'], res)
            self.assertEqual(datos['totales']['ventas'], 24000)
        res, _ = self.tool('resumen_ventas', desde='ayer', hasta='2100-01-01')
        self.assertTrue(res['isError'])

    def test_search_y_fetch(self):
        _, datos = self.tool('search', query=f'#{self.pedido.id}')
        self.assertEqual(datos['results'][0]['id'], f'pedido:{self.pedido.id}')
        for id_ in (f'pedido:{self.pedido.id}', f'cliente:{self.cliente.id}', f'producto:{self.producto.id}',
                    'factura:100'):
            res, datos = self.tool('fetch', id=id_)
            self.assertFalse(res['isError'], res)
            self.assertIsInstance(json.loads(datos['text']), dict)

    def test_todas_las_herramientas_responden(self):
        args = {'ver_cliente': {'cliente_id': self.cliente.id}, 'ver_pedido': {'pedido_id': self.pedido.id},
                'resumen_ventas': {'desde': '2026-01-01', 'hasta': '2026-12-31'},
                'ver_factura_compra': {'numero_factura': '100'},
                'resumen_contable': {'desde_mes': '2026-01', 'hasta_mes': '2026-12'},
                'search': {'query': 'Lomo'}, 'fetch': {'id': f'producto:{self.producto.id}'}}
        for nombre in HERRAMIENTAS:
            res, _ = self.tool(nombre, **args.get(nombre, {}))
            self.assertFalse(res['isError'], f'{nombre}: {res}')
        self.assertEqual(RegistroMCP.objects.filter(ok=True).count(), len(HERRAMIENTAS))
