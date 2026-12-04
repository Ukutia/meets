"""Herramientas de solo lectura del servidor MCP (ver core/mcp_server.py).

Permisos (Contexto):
- Admin (is_staff): todo.
- Vendedor: solo sus clientes y pedidos; sin costos, márgenes ni datos
  financieros de la empresa (compras, banco, caja, tributario).

Nunca se exponen: archivos subidos, XML/firmas de DTE, CAF, tokens ni datos de
usuarios del sistema.
"""
from dataclasses import dataclass
from datetime import date, datetime, time
from decimal import Decimal
from zoneinfo import ZoneInfo

from django.conf import settings
from django.db.models import Count, DecimalField, Q, Sum, Value
from django.db.models.functions import Coalesce, TruncMonth

from .models import (Bodega, Cliente, Cobro, DetallePedido, DocumentoTributario, EntradaProducto, Factura,
                     Gasto, MovimientoBancario, Pedido, Producto, StockBodega, TIPOS_DTE, Vendedor)

TZ = ZoneInfo('America/Santiago')
CERO = Decimal('0')
LIMITE_DEFECTO = 50
LIMITE_MAX = 200
ESTADOS_PEDIDO = ['Pre-reserva', 'Reservado', 'Preparado', 'Pagado', 'Anulado']
TIPOS_DTE_DICT = dict(TIPOS_DTE)


class ErrorHerramienta(Exception):
    """Error que se le muestra al asistente (argumento malo, sin permiso, no existe)."""


@dataclass
class Contexto:
    usuario: object
    es_admin: bool
    vendedor: object  # Vendedor o None

    @classmethod
    def de_usuario(cls, usuario):
        return cls(usuario=usuario, es_admin=bool(usuario.is_staff),
                   vendedor=getattr(usuario, 'vendedor_profile', None))

    def pedidos(self):
        qs = Pedido.objects.all()
        return qs if self.es_admin else qs.filter(vendedor=self.vendedor)

    def clientes(self):
        qs = Cliente.objects.all()
        return qs if self.es_admin else qs.filter(vendedor=self.vendedor)


# --- Registro de herramientas ---------------------------------------------------

HERRAMIENTAS = {}


def herramienta(nombre, descripcion, propiedades=None, requeridos=(), solo_admin=False, titulo=None):
    def registrar(func):
        HERRAMIENTAS[nombre] = {
            'func': func,
            'solo_admin': solo_admin,
            'definicion': {
                'name': nombre,
                'title': titulo or nombre.replace('_', ' ').capitalize(),
                'description': descripcion,
                'inputSchema': {'type': 'object', 'properties': propiedades or {},
                                'required': list(requeridos), 'additionalProperties': False},
                'annotations': {'readOnlyHint': True, 'destructiveHint': False, 'idempotentHint': True,
                                'openWorldHint': False},
            },
        }
        return func
    return registrar


def listar_herramientas(ctx):
    return [h['definicion'] for h in HERRAMIENTAS.values() if ctx.es_admin or not h['solo_admin']]


def ejecutar(ctx, nombre, argumentos):
    h = HERRAMIENTAS.get(nombre)
    if h is None or (h['solo_admin'] and not ctx.es_admin):
        raise ErrorHerramienta(f"Herramienta no disponible: {nombre}")
    permitidos = h['definicion']['inputSchema']['properties']
    sobrantes = set(argumentos) - set(permitidos)
    if sobrantes:
        raise ErrorHerramienta(f"Argumentos no reconocidos: {', '.join(sorted(sobrantes))}")
    return h['func'](ctx, **argumentos)


# --- Utilidades -----------------------------------------------------------------

def serializar(valor):
    """Convierte Decimal/fechas a tipos JSON. Los montos enteros quedan como int."""
    if isinstance(valor, dict):
        return {str(k): serializar(v) for k, v in valor.items()}
    if isinstance(valor, (list, tuple)):
        return [serializar(v) for v in valor]
    if isinstance(valor, Decimal):
        return int(valor) if valor == valor.to_integral_value() else float(round(valor, 3))
    if isinstance(valor, datetime):
        return valor.astimezone(TZ).isoformat(timespec='minutes') if valor.tzinfo else valor.isoformat()
    if isinstance(valor, date):
        return valor.isoformat()
    return valor


def _fecha(texto, nombre):
    if texto in (None, ''):
        return None
    try:
        return date.fromisoformat(str(texto)[:10])
    except ValueError:
        raise ErrorHerramienta(f"'{nombre}' debe ser una fecha AAAA-MM-DD (recibí {texto!r}).")


def _inicio_dia(d):
    return datetime.combine(d, time.min, tzinfo=TZ)


def _filtrar_fecha_hora(qs, campo, desde, hasta):
    """Filtra un DateTimeField por días completos en hora de Chile."""
    d, h = _fecha(desde, 'desde'), _fecha(hasta, 'hasta')
    if d:
        qs = qs.filter(**{f'{campo}__gte': _inicio_dia(d)})
    if h:
        qs = qs.filter(**{f'{campo}__lt': _inicio_dia(date.fromordinal(h.toordinal() + 1))})
    return qs


def _filtrar_fecha(qs, campo, desde, hasta):
    d, h = _fecha(desde, 'desde'), _fecha(hasta, 'hasta')
    if d:
        qs = qs.filter(**{f'{campo}__gte': d})
    if h:
        qs = qs.filter(**{f'{campo}__lte': h})
    return qs


def _limite(limite):
    try:
        limite = int(limite or LIMITE_DEFECTO)
    except (TypeError, ValueError):
        raise ErrorHerramienta("'limite' debe ser un número.")
    return max(1, min(limite, LIMITE_MAX))


def _entero(valor, nombre):
    try:
        return int(str(valor).lstrip('#'))
    except (TypeError, ValueError):
        raise ErrorHerramienta(f"'{nombre}' debe ser un número entero.")


def _local(dt):
    return dt.astimezone(TZ) if dt else None


def _cobrado_por_pedido(ids):
    filas = Cobro.objects.filter(pedido_id__in=ids).values('pedido_id').annotate(t=Sum('monto'))
    return {f['pedido_id']: f['t'] or CERO for f in filas}


def _url(tipo, id_):
    base = (getattr(settings, 'FRONTEND_URL', None) or '').rstrip('/')
    if base and not base.startswith('http'):
        base = 'https://' + base
    return f"{base}/#{tipo}-{id_}" if base else f"mym://{tipo}/{id_}"


# Esquemas reutilizables
P_DESDE = {'type': 'string', 'description': 'Fecha inicial inclusive, AAAA-MM-DD'}
P_HASTA = {'type': 'string', 'description': 'Fecha final inclusive, AAAA-MM-DD'}
P_LIMITE = {'type': 'integer', 'minimum': 1, 'maximum': LIMITE_MAX,
            'description': f'Máximo de resultados (por defecto {LIMITE_DEFECTO})'}
P_OFFSET = {'type': 'integer', 'minimum': 0, 'description': 'Resultados a saltar, para paginar'}


# --- Representaciones ---------------------------------------------------------

def _cliente_dict(c, completo=False):
    d = {'id': c.id, 'nombre': c.nombre, 'tipo_cliente': c.tipo_cliente,
         'vendedor': c.vendedor.nombre if c.vendedor else None, 'telefono': c.telefono,
         'direccion': c.direccion}
    if completo:
        d.update({'email': c.email, 'rut': c.rut, 'razon_social': c.razon_social, 'giro': c.giro,
                  'direccion_facturacion': c.direccion_facturacion, 'comuna': c.comuna, 'ciudad': c.ciudad,
                  'email_facturacion': c.email_facturacion, 'contacto': c.contacto})
    return d


def _pedido_dict(p, cobrado=None):
    d = {'id': p.id, 'fecha': _local(p.fecha), 'estado': p.estado, 'cliente_id': p.cliente_id,
         'cliente': p.cliente.nombre, 'vendedor': p.vendedor.nombre if p.vendedor else None,
         'total': p.total, 'tipo_recibo': p.tipo_recibo, 'fecha_entrega': p.fecha_entrega}
    if cobrado is not None:
        d['cobrado'] = cobrado
        d['saldo'] = CERO if p.estado == 'Anulado' else p.total - cobrado
    return d


# --- Herramientas generales (admin y vendedor) -----------------------------------

@herramienta(
    'search',
    'Búsqueda general por texto en clientes, pedidos (usa "#123" o el número), productos y, para admins, '
    'facturas de proveedor. Devuelve ids para usar con fetch.',
    {'query': {'type': 'string', 'description': 'Texto a buscar'}}, ['query'], titulo='Buscar')
def search(ctx, query):
    q = (query or '').strip()
    if not q:
        raise ErrorHerramienta("'query' no puede estar vacío.")
    resultados = []
    numero = q.lstrip('#')
    if numero.isdigit():
        for p in ctx.pedidos().filter(id=int(numero)).select_related('cliente'):
            resultados.append({'id': f'pedido:{p.id}', 'title': f'Pedido #{p.id} - {p.cliente.nombre}',
                               'url': _url('pedido', p.id)})
    for c in ctx.clientes().filter(Q(nombre__icontains=q) | Q(razon_social__icontains=q) | Q(rut__icontains=q))[:10]:
        resultados.append({'id': f'cliente:{c.id}', 'title': f'Cliente {c.nombre}', 'url': _url('cliente', c.id)})
    for p in Producto.objects.filter(nombre__icontains=q).exclude(estado='desactivado')[:10]:
        resultados.append({'id': f'producto:{p.id}', 'title': f'Producto {p.nombre}', 'url': _url('producto', p.id)})
    if ctx.es_admin:
        for f in Factura.objects.filter(Q(numero_factura__icontains=q) | Q(proveedor__nombre__icontains=q)
                                        ).select_related('proveedor')[:10]:
            resultados.append({'id': f'factura:{f.numero_factura}',
                               'title': f'Factura {f.numero_factura} - {f.proveedor.nombre} ({f.fecha})',
                               'url': _url('factura', f.numero_factura)})
    return {'results': resultados}


@herramienta(
    'fetch',
    'Trae el detalle completo de un resultado de search, por su id (p. ej. "pedido:123", "cliente:4", '
    '"producto:7", "factura:F-100").',
    {'id': {'type': 'string', 'description': 'Id devuelto por search'}}, ['id'], titulo='Ver detalle')
def fetch(ctx, id):
    tipo, _, clave = (id or '').partition(':')
    if tipo == 'pedido':
        datos = ver_pedido(ctx, clave)
        titulo = f"Pedido #{datos['id']} - {datos['cliente']}"
    elif tipo == 'cliente':
        datos = ver_cliente(ctx, clave)
        titulo = f"Cliente {datos['nombre']}"
    elif tipo == 'producto':
        datos = listar_productos(ctx, producto_id=clave)['productos']
        if not datos:
            raise ErrorHerramienta(f'No existe el producto {clave}.')
        datos = datos[0]
        titulo = f"Producto {datos['nombre']}"
    elif tipo == 'factura' and ctx.es_admin:
        datos = ver_factura_compra(ctx, clave)
        titulo = f"Factura {datos['numero_factura']} - {datos['proveedor']}"
    else:
        raise ErrorHerramienta(f"Id no reconocido: {id!r}. Usa los ids que devuelve search.")
    import json
    return {'id': id, 'title': titulo, 'text': json.dumps(serializar(datos), ensure_ascii=False),
            'url': _url(tipo, clave), 'metadata': {'tipo': tipo}}


@herramienta(
    'buscar_clientes',
    'Lista clientes, opcionalmente filtrados por texto (nombre, razón social o RUT), tipo o vendedor.',
    {'texto': {'type': 'string'}, 'tipo_cliente': {'type': 'string', 'enum': ['minorista', 'mayorista']},
     'vendedor_id': {'type': 'integer'}, 'limite': P_LIMITE, 'offset': P_OFFSET})
def buscar_clientes(ctx, texto=None, tipo_cliente=None, vendedor_id=None, limite=None, offset=0):
    qs = ctx.clientes().select_related('vendedor')
    if texto:
        qs = qs.filter(Q(nombre__icontains=texto) | Q(razon_social__icontains=texto) | Q(rut__icontains=texto))
    if tipo_cliente:
        qs = qs.filter(tipo_cliente=tipo_cliente)
    if vendedor_id:
        qs = qs.filter(vendedor_id=vendedor_id)
    total = qs.count()
    offset = max(int(offset or 0), 0)
    filas = qs[offset:offset + _limite(limite)]
    return {'total': total, 'clientes': [_cliente_dict(c) for c in filas]}


@herramienta(
    'ver_cliente',
    'Ficha de un cliente: datos de contacto y facturación, total comprado, saldo por cobrar y sus últimos pedidos.',
    {'cliente_id': {'type': 'integer'}}, ['cliente_id'])
def ver_cliente(ctx, cliente_id):
    c = ctx.clientes().select_related('vendedor').filter(id=_entero(cliente_id, 'cliente_id')).first()
    if c is None:
        raise ErrorHerramienta(f'No existe el cliente {cliente_id} o no tienes acceso.')
    pedidos = list(ctx.pedidos().filter(cliente=c).select_related('cliente', 'vendedor').order_by('-fecha'))
    cobrado = _cobrado_por_pedido([p.id for p in pedidos])
    vigentes = [p for p in pedidos if p.estado != 'Anulado']
    return {
        **_cliente_dict(c, completo=True),
        'pedidos_total': len(vigentes),
        'comprado_total': sum((p.total for p in vigentes), CERO),
        'saldo_por_cobrar': sum((p.total - cobrado.get(p.id, CERO) for p in vigentes), CERO),
        'primer_pedido': _local(vigentes[-1].fecha) if vigentes else None,
        'ultimo_pedido': _local(vigentes[0].fecha) if vigentes else None,
        'ultimos_pedidos': [_pedido_dict(p, cobrado.get(p.id, CERO)) for p in pedidos[:15]],
    }


@herramienta(
    'listar_pedidos',
    'Lista pedidos (más nuevos primero) con total, lo cobrado y el saldo. Filtra por fechas, estado, cliente o vendedor.',
    {'desde': P_DESDE, 'hasta': P_HASTA, 'estado': {'type': 'string', 'enum': ESTADOS_PEDIDO},
     'cliente_id': {'type': 'integer'}, 'vendedor_id': {'type': 'integer'}, 'limite': P_LIMITE, 'offset': P_OFFSET})
def listar_pedidos(ctx, desde=None, hasta=None, estado=None, cliente_id=None, vendedor_id=None, limite=None,
                   offset=0):
    qs = _filtrar_fecha_hora(ctx.pedidos(), 'fecha', desde, hasta).select_related('cliente', 'vendedor')
    if estado:
        qs = qs.filter(estado=estado)
    if cliente_id:
        qs = qs.filter(cliente_id=cliente_id)
    if vendedor_id:
        qs = qs.filter(vendedor_id=vendedor_id)
    resumen = qs.exclude(estado='Anulado').aggregate(n=Count('id'), total=Sum('total'))
    offset = max(int(offset or 0), 0)
    pedidos = list(qs.order_by('-fecha', '-id')[offset:offset + _limite(limite)])
    cobrado = _cobrado_por_pedido([p.id for p in pedidos])
    return {'total_resultados': qs.count(), 'no_anulados': resumen['n'], 'monto_no_anulados': resumen['total'] or CERO,
            'pedidos': [_pedido_dict(p, cobrado.get(p.id, CERO)) for p in pedidos]}


@herramienta(
    'ver_pedido',
    'Detalle de un pedido: líneas de producto (kilos, unidades, precio), cobros y documentos tributarios emitidos.',
    {'pedido_id': {'type': 'integer'}}, ['pedido_id'])
def ver_pedido(ctx, pedido_id):
    p = ctx.pedidos().select_related('cliente', 'vendedor', 'bodega').filter(id=_entero(pedido_id, 'pedido_id')).first()
    if p is None:
        raise ErrorHerramienta(f'No existe el pedido {pedido_id} o no tienes acceso.')
    lineas = []
    for d in p.detalles.select_related('producto').order_by('id'):
        linea = {'producto_id': d.producto_id, 'producto': d.producto.nombre, 'estado': d.estado,
                 'kilos': d.cantidad_kilos, 'unidades': d.cantidad_unidades, 'precio_kilo': d.precio_venta,
                 'modo_precio': d.modo_precio, 'descuento_kilo': d.descuento_por_kilo, 'total': d.total_venta,
                 'unidades_pre_reserva': d.unidades_pendientes, 'congelado': d.congelado}
        if ctx.es_admin:
            linea.update({'costo_kilo_neto': d.costo_por_kilo, 'costo_total_neto': d.total_costo, 'margen': d.margen})
        lineas.append(linea)
    cobros = [{'fecha': c.fecha, 'monto': c.monto, 'medio': c.medio, 'receptor': c.receptor,
               'por_confirmar': c.automatico} for c in p.cobros.all()]
    documentos = [{'tipo': TIPOS_DTE_DICT.get(d.tipo, d.tipo), 'folio': d.folio, 'fecha': d.fecha_emision,
                   'total': d.total, 'estado_sii': d.estado_sii}
                  for d in p.documentos.filter(ambiente='produccion')]
    cobrado = sum((c['monto'] for c in cobros), CERO)
    return {**_pedido_dict(p, cobrado), 'observaciones': p.observaciones,
            'bodega': p.bodega.nombre if p.bodega else None, 'mes_declaracion': p.mes_declaracion,
            'declarado': p.declarado, 'boleta_estado': p.boleta_estado, 'lineas': lineas, 'cobros': cobros,
            'documentos': documentos}


@herramienta(
    'listar_productos',
    'Catálogo con precio de lista por kilo y stock actual (unidades y kilos, normal y congelado, por bodega) '
    'y unidades vendidas en pre-reserva sin stock.',
    {'texto': {'type': 'string'}, 'estado': {'type': 'string', 'enum': ['disponible', 'agotado', 'desactivado']},
     'categoria': {'type': 'string', 'enum': ['al vacio', 'congelado']},
     'producto_id': {'type': 'integer'}, 'solo_con_stock': {'type': 'boolean'}})
def listar_productos(ctx, texto=None, estado=None, categoria=None, producto_id=None, solo_con_stock=False):
    qs = Producto.objects.all().order_by('nombre')
    if producto_id:
        qs = qs.filter(id=_entero(producto_id, 'producto_id'))
    elif not estado:
        qs = qs.exclude(estado='desactivado')
    if texto:
        qs = qs.filter(nombre__icontains=texto)
    if estado:
        qs = qs.filter(estado=estado)
    if categoria:
        qs = qs.filter(categoria=categoria)
    productos = list(qs)
    ids = [p.id for p in productos]

    stock = {}
    for f in EntradaProducto.objects.filter(producto_id__in=ids).values('producto_id', 'congelado').annotate(
            u=Sum('cantidad_unidades'), k=Sum('cantidad_kilos')):
        stock[(f['producto_id'], f['congelado'])] = (f['u'] or 0, f['k'] or CERO)
    bodegas = {}
    for s in StockBodega.objects.filter(producto_id__in=ids).select_related('bodega'):
        if s.unidades or s.kilos:
            bodegas.setdefault(s.producto_id, []).append({'bodega': s.bodega.nombre, 'unidades': s.unidades,
                                                          'kilos': s.kilos})
    pendientes = dict(DetallePedido.objects.filter(producto_id__in=ids, unidades_pendientes__gt=0).exclude(
        estado='Cancelado').exclude(pedido__estado='Anulado').values('producto_id').annotate(
        u=Sum('unidades_pendientes')).values_list('producto_id', 'u'))

    filas = []
    for p in productos:
        u, k = stock.get((p.id, False), (0, CERO))
        uc, kc = stock.get((p.id, True), (0, CERO))
        if solo_con_stock and not (u > 0 or uc > 0):
            continue
        filas.append({'id': p.id, 'nombre': p.nombre, 'categoria': p.categoria, 'estado': p.estado,
                      'precio_kilo': p.precio_por_kilo, 'venta_por_unidad': p.venta_por_unidad,
                      'stock_unidades': u, 'stock_kilos': k, 'congelado_unidades': uc, 'congelado_kilos': kc,
                      'por_bodega': bodegas.get(p.id, []), 'pre_reserva_unidades': pendientes.get(p.id, 0)})
    return {'productos': filas}


AGRUPACIONES = ['dia', 'mes', 'producto', 'vendedor', 'cliente']


@herramienta(
    'resumen_ventas',
    'Ventas agregadas en un rango (por día, mes, producto, vendedor o cliente): monto con IVA, kilos, unidades y '
    'pedidos. Excluye pedidos anulados y líneas canceladas. Los admins ven además costo neto y margen.',
    {'desde': P_DESDE, 'hasta': P_HASTA, 'agrupar_por': {'type': 'string', 'enum': AGRUPACIONES},
     'vendedor_id': {'type': 'integer'}, 'cliente_id': {'type': 'integer'}, 'producto_id': {'type': 'integer'},
     'limite': P_LIMITE}, ['desde', 'hasta'])
def resumen_ventas(ctx, desde, hasta, agrupar_por='mes', vendedor_id=None, cliente_id=None, producto_id=None,
                   limite=None):
    if agrupar_por not in AGRUPACIONES:
        raise ErrorHerramienta(f"'agrupar_por' debe ser uno de: {', '.join(AGRUPACIONES)}.")
    qs = DetallePedido.objects.exclude(pedido__estado='Anulado').exclude(estado='Cancelado').filter(
        pedido__in=ctx.pedidos())
    qs = _filtrar_fecha(qs, 'fecha', desde, hasta)
    if vendedor_id:
        qs = qs.filter(pedido__vendedor_id=vendedor_id)
    if cliente_id:
        qs = qs.filter(pedido__cliente_id=cliente_id)
    if producto_id:
        qs = qs.filter(producto_id=producto_id)

    cero = Value(CERO, output_field=DecimalField(max_digits=14, decimal_places=2))
    sumas = {'ventas': Coalesce(Sum('total_venta'), cero), 'kilos': Coalesce(Sum('cantidad_kilos'), cero),
             'unidades': Coalesce(Sum('cantidad_unidades'), cero), 'pedidos': Count('pedido', distinct=True)}
    if ctx.es_admin:
        sumas.update({'costo_neto': Coalesce(Sum('total_costo'), cero), 'margen': Coalesce(Sum('margen'), cero)})

    campos = {'dia': ('fecha',), 'mes': ('mes',), 'producto': ('producto_id', 'producto__nombre'),
              'vendedor': ('pedido__vendedor_id', 'pedido__vendedor__nombre'),
              'cliente': ('pedido__cliente_id', 'pedido__cliente__nombre')}[agrupar_por]
    base = qs.annotate(mes=TruncMonth('fecha')) if agrupar_por == 'mes' else qs
    grupos = base.values(*campos).annotate(**sumas)
    grupos = grupos.order_by(campos[0]) if agrupar_por in ('dia', 'mes') else grupos.order_by('-ventas')
    nombres = {'fecha': 'dia', 'mes': 'mes', 'producto_id': 'id', 'producto__nombre': 'nombre',
               'pedido__vendedor_id': 'id', 'pedido__vendedor__nombre': 'nombre',
               'pedido__cliente_id': 'id', 'pedido__cliente__nombre': 'nombre'}
    filas = []
    for g in grupos[:_limite(limite or LIMITE_MAX)]:
        fila = {nombres.get(k, k): v for k, v in g.items()}
        if agrupar_por == 'mes' and fila.get('mes'):
            fila['mes'] = fila['mes'].strftime('%Y-%m')
        filas.append(fila)
    totales = qs.aggregate(**sumas)
    return {'desde': desde, 'hasta': hasta, 'agrupar_por': agrupar_por, 'totales': totales, 'grupos': filas,
            'nota': 'ventas incluye IVA; costo_neto es sin IVA (margen = ventas - costo_neto).'
            if ctx.es_admin else 'ventas incluye IVA.'}


@herramienta(
    'cuentas_por_cobrar',
    'Pedidos no anulados con saldo pendiente (total del pedido menos cobros registrados), del más antiguo al más nuevo.',
    {'vendedor_id': {'type': 'integer'}, 'cliente_id': {'type': 'integer'}, 'limite': P_LIMITE})
def cuentas_por_cobrar(ctx, vendedor_id=None, cliente_id=None, limite=None):
    qs = ctx.pedidos().exclude(estado='Anulado').select_related('cliente', 'vendedor')
    if vendedor_id:
        qs = qs.filter(vendedor_id=vendedor_id)
    if cliente_id:
        qs = qs.filter(cliente_id=cliente_id)
    pedidos = list(qs.order_by('fecha', 'id'))
    cobrado = _cobrado_por_pedido([p.id for p in pedidos])
    pendientes = [_pedido_dict(p, cobrado.get(p.id, CERO)) for p in pedidos]
    pendientes = [p for p in pendientes if p['saldo'] >= 1]
    return {'pedidos_con_saldo': len(pendientes), 'saldo_total': sum((p['saldo'] for p in pendientes), CERO),
            'pedidos': pendientes[:_limite(limite)]}


@herramienta('listar_vendedores', 'Vendedores con su sigla y cantidad de clientes.')
def listar_vendedores(ctx):
    qs = Vendedor.objects.annotate(clientes_n=Count('clientes')).order_by('nombre')
    if not ctx.es_admin:
        qs = qs.filter(pk=getattr(ctx.vendedor, 'pk', None))
    return {'vendedores': [{'id': v.id, 'nombre': v.nombre, 'sigla': v.sigla, 'clientes': v.clientes_n} for v in qs]}


# --- Solo administradores -------------------------------------------------------

def _factura_dict(f):
    pago = getattr(f, 'pago_factura', None)
    return {'numero_factura': f.numero_factura, 'proveedor': f.proveedor.nombre, 'fecha': f.fecha,
            'tipo': TIPOS_DTE_DICT.get(f.tipo_documento, f.tipo_documento), 'neto': f.subtotal, 'iva': f.iva,
            'anticipo_iva': f.anticipo_iva, 'total': f.total, 'monto_pagadero': f.monto_pagadero(),
            'vencimiento': f.fecha_vencimiento, 'pagada': pago is not None,
            'fecha_pago': pago.fecha_de_pago if pago else None, 'declarada_f29': f.declarada}


@herramienta(
    'listar_facturas_compra',
    'Facturas de proveedores (compras de mercadería) con neto, IVA, total, vencimiento y si están pagadas.',
    {'desde': P_DESDE, 'hasta': P_HASTA, 'proveedor': {'type': 'string', 'description': 'Parte del nombre'},
     'solo_pendientes_pago': {'type': 'boolean'}, 'limite': P_LIMITE, 'offset': P_OFFSET}, solo_admin=True)
def listar_facturas_compra(ctx, desde=None, hasta=None, proveedor=None, solo_pendientes_pago=False, limite=None,
                           offset=0):
    qs = _filtrar_fecha(Factura.objects.select_related('proveedor', 'pago_factura').prefetch_related(
        'notas_credito'), 'fecha', desde, hasta)
    if proveedor:
        qs = qs.filter(proveedor__nombre__icontains=proveedor)
    if solo_pendientes_pago:
        qs = qs.filter(pago_factura__isnull=True)
    totales = qs.aggregate(neto=Sum('subtotal'), iva=Sum('iva'), total=Sum('total'), n=Count('numero_factura'))
    offset = max(int(offset or 0), 0)
    return {'totales': totales, 'facturas': [_factura_dict(f) for f in qs[offset:offset + _limite(limite)]]}


@herramienta(
    'ver_factura_compra',
    'Detalle de una factura de proveedor: productos, kilos, costo por kilo neto, notas de crédito y pago.',
    {'numero_factura': {'type': 'string'}}, ['numero_factura'], solo_admin=True)
def ver_factura_compra(ctx, numero_factura):
    f = Factura.objects.select_related('proveedor', 'pago_factura').filter(numero_factura=numero_factura).first()
    if f is None:
        raise ErrorHerramienta(f'No existe la factura {numero_factura}.')
    return {**_factura_dict(f),
            'lineas': [{'producto': d.producto.nombre, 'kilos': d.cantidad_kilos, 'unidades': d.cantidad_unidades,
                        'costo_kilo_neto': d.costo_por_kilo, 'costo_total_neto': d.costo_total}
                       for d in f.detalles.select_related('producto')],
            'notas_credito': [{'numero': n.numero, 'fecha': n.fecha, 'neto': n.neto, 'iva': n.iva, 'total': n.total,
                               'motivo': n.motivo} for n in f.notas_credito.all()]}


@herramienta(
    'resumen_contable',
    'Estado de resultados estimado por mes: ventas, costo, ganancia bruta, gastos, mermas, utilidad, IVA débito/'
    'crédito/a pagar, PPM e impuesto a la renta estimado. Meses en formato AAAA-MM.',
    {'desde_mes': {'type': 'string', 'description': 'AAAA-MM'}, 'hasta_mes': {'type': 'string', 'description': 'AAAA-MM'}},
    ['desde_mes', 'hasta_mes'], solo_admin=True)
def resumen_contable(ctx, desde_mes, hasta_mes):
    from .contabilidad import resumen_mensual
    for nombre, valor in (('desde_mes', desde_mes), ('hasta_mes', hasta_mes)):
        _fecha(f'{str(valor)[:7]}-01', nombre)
    filas, config = resumen_mensual(str(desde_mes)[:7], str(hasta_mes)[:7])
    return {'meses': filas, 'tasas': {'iva': config.tasa_iva, 'ppm': config.tasa_ppm,
                                      'renta': config.tasa_impuesto_renta},
            'nota': 'Estimaciones comerciales; lo tributario oficial sale del RCV del SII (campos *_sii).'}


@herramienta(
    'listar_movimientos_bancarios',
    'Movimientos de las cartolas bancarias importadas (positivo = abono, negativo = cargo), con su categoría.',
    {'desde': P_DESDE, 'hasta': P_HASTA, 'texto': {'type': 'string', 'description': 'Parte de la descripción'},
     'categoria': {'type': 'string', 'enum': ['sin_clasificar', 'venta', 'proveedor', 'gasto', 'impuesto', 'sueldo',
                                              'traspaso', 'otro']},
     'limite': P_LIMITE, 'offset': P_OFFSET}, solo_admin=True)
def listar_movimientos_bancarios(ctx, desde=None, hasta=None, texto=None, categoria=None, limite=None, offset=0):
    qs = _filtrar_fecha(MovimientoBancario.objects.all(), 'fecha', desde, hasta)
    if texto:
        qs = qs.filter(descripcion__icontains=texto)
    if categoria:
        qs = qs.filter(categoria=categoria)
    totales = qs.aggregate(abonos=Sum('monto', filter=Q(monto__gt=0)), cargos=Sum('monto', filter=Q(monto__lt=0)),
                           n=Count('id'))
    offset = max(int(offset or 0), 0)
    filas = qs.annotate(asignado=Coalesce(Sum('asignaciones__monto'), Value(CERO, output_field=DecimalField(
        max_digits=14, decimal_places=2))))[offset:offset + _limite(limite)]
    return {'totales': totales, 'movimientos': [
        {'id': m.id, 'fecha': m.fecha, 'descripcion': m.descripcion, 'monto': m.monto, 'saldo': m.saldo,
         'categoria': m.categoria, 'documento': m.documento, 'monto_conciliado': m.asignado, 'comentario': m.comentario}
        for m in filas]}


@herramienta(
    'listar_gastos',
    'Gastos de la empresa que no son mercadería (arriendo, transporte, sueldos, etc.), con neto, IVA y total.',
    {'desde': P_DESDE, 'hasta': P_HASTA, 'categoria': {'type': 'string', 'enum': [
        'arriendo', 'servicios', 'transporte', 'insumos', 'sueldos', 'marketing', 'software', 'comisiones',
        'contador', 'otro']}, 'limite': P_LIMITE, 'offset': P_OFFSET}, solo_admin=True)
def listar_gastos(ctx, desde=None, hasta=None, categoria=None, limite=None, offset=0):
    qs = _filtrar_fecha(Gasto.objects.all(), 'fecha', desde, hasta)
    if categoria:
        qs = qs.filter(categoria=categoria)
    por_categoria = list(qs.values('categoria').annotate(total=Sum('total'), neto=Sum('neto')).order_by('-total'))
    offset = max(int(offset or 0), 0)
    return {'totales': qs.aggregate(neto=Sum('neto'), iva=Sum('iva'), total=Sum('total'), n=Count('id')),
            'por_categoria': por_categoria,
            'gastos': [{'fecha': g.fecha, 'descripcion': g.descripcion, 'categoria': g.categoria, 'neto': g.neto,
                        'iva': g.iva, 'total': g.total, 'con_factura': g.con_factura, 'proveedor': g.proveedor}
                       for g in qs[offset:offset + _limite(limite)]]}


@herramienta(
    'libro_caja',
    'Libro de caja: saldo anterior, entradas, salidas, saldo final, resumen por origen y los últimos movimientos '
    'del rango (cobros de pedidos, pagos a proveedores, gastos y movimientos manuales).',
    {'desde': P_DESDE, 'hasta': P_HASTA, 'receptor': {'type': 'string', 'enum': ['todos', 'empresa'],
                                                      'description': 'todos (por defecto) o solo la cuenta de la empresa'},
     'limite': P_LIMITE}, solo_admin=True)
def libro_caja(ctx, desde=None, hasta=None, receptor='todos', limite=None):
    from .libro_caja import construir_libro
    if receptor not in ('todos', 'empresa'):
        raise ErrorHerramienta("'receptor' debe ser 'todos' o 'empresa'.")
    libro = construir_libro(_fecha(desde, 'desde'), _fecha(hasta, 'hasta'), receptor)
    movimientos = libro.pop('movimientos')
    n = _limite(limite)
    libro['movimientos_total'] = len(movimientos)
    libro['movimientos'] = [{k: v for k, v in m.items() if k != 'comentarios'} for m in movimientos[-n:]]
    return libro


@herramienta(
    'listar_documentos_tributarios',
    'Documentos tributarios del SII (boletas, facturas, notas de crédito) de ventas o compras, en producción.',
    {'desde': P_DESDE, 'hasta': P_HASTA, 'operacion': {'type': 'string', 'enum': ['ventas', 'compras']},
     'tipo': {'type': 'integer', 'enum': [t for t, _ in TIPOS_DTE], 'description': 'Código SII: 33 factura, 39 boleta, 61 NC...'},
     'limite': P_LIMITE, 'offset': P_OFFSET}, solo_admin=True)
def listar_documentos_tributarios(ctx, desde=None, hasta=None, operacion=None, tipo=None, limite=None, offset=0):
    qs = _filtrar_fecha(DocumentoTributario.objects.filter(ambiente='produccion'), 'fecha_emision', desde, hasta)
    if operacion:
        qs = qs.filter(operacion=operacion)
    if tipo:
        qs = qs.filter(tipo=tipo)
    resumen = list(qs.values('operacion', 'tipo').annotate(n=Count('id'), neto=Sum('neto'), iva=Sum('iva'),
                                                           total=Sum('total')).order_by('operacion', 'tipo'))
    for r in resumen:
        r['tipo'] = TIPOS_DTE_DICT.get(r['tipo'], r['tipo'])
    offset = max(int(offset or 0), 0)
    return {'resumen': resumen, 'documentos': [
        {'tipo': TIPOS_DTE_DICT.get(d.tipo, d.tipo), 'folio': d.folio, 'fecha': d.fecha_emision,
         'operacion': d.operacion, 'rut_contraparte': d.rut_receptor if d.operacion == 'ventas' else d.rut_emisor,
         'razon_social': d.razon_social, 'neto': d.neto, 'exento': d.exento, 'iva': d.iva, 'total': d.total,
         'pedido_id': d.pedido_id, 'factura_compra': d.factura_id, 'estado_sii': d.estado_sii, 'origen': d.origen}
        for d in qs[offset:offset + _limite(limite)]]}


@herramienta('listar_bodegas', 'Bodegas con la cantidad de productos con existencias.', solo_admin=True)
def listar_bodegas(ctx):
    return {'bodegas': [{'id': b.id, 'nombre': b.nombre, 'productos_con_stock': b.n}
                        for b in Bodega.objects.annotate(n=Count('existencias', filter=Q(existencias__unidades__gt=0)))]}
