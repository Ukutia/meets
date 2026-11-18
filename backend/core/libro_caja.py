"""Libro de caja: entradas y salidas de plata con saldo acumulado.

No duplica datos: arma las líneas en memoria desde Cobro (entradas), PagoFactura
(salidas) y MovimientoCaja (manuales: saldo inicial, aportes, retiros...)."""
from decimal import Decimal

from .models import ComentarioCaja, ConfiguracionContable, Cobro, DescarteCaja, MovimientoCaja, PagoFactura

CERO = Decimal('0')
ORIGENES = ('pedido', 'factura', 'manual')


def _lineas(receptor):
    cobros = Cobro.objects.select_related('pedido__cliente', 'vendedor')
    if receptor == 'empresa':
        cobros = cobros.filter(receptor='empresa')
    for c in cobros:
        yield {
            'clave': f'cobro-{c.pk}', 'fecha': c.fecha, 'origen': 'pedido', 'id': c.pk,
            'descripcion': f'Pedido #{c.pedido_id} · {c.pedido.cliente.nombre}',
            'entrada': c.monto, 'salida': CERO, 'editable': False,
            'ref': {'pedido': c.pedido_id}, 'medio': c.medio, 'receptor': c.receptor,
            'automatico': c.automatico,
        }
    for p in PagoFactura.objects.select_related('factura__proveedor'):
        yield {
            'clave': f'pago-{p.pk}', 'fecha': p.fecha_de_pago, 'origen': 'factura', 'id': p.pk,
            'descripcion': f'Factura {p.factura_id} · {p.factura.proveedor.nombre}',
            'entrada': CERO, 'salida': p.monto_del_pago, 'editable': False,
            'ref': {'factura': p.factura_id},
        }
    for m in MovimientoCaja.objects.all():
        es_entrada = m.tipo == 'entrada'
        yield {
            'clave': f'manual-{m.pk}', 'fecha': m.fecha, 'origen': 'manual', 'id': m.pk,
            'descripcion': m.descripcion,
            'entrada': m.monto if es_entrada else CERO, 'salida': CERO if es_entrada else m.monto,
            'editable': True, 'ref': {'id': m.pk}, 'categoria': m.categoria, 'comentario': m.comentario,
        }


def construir_libro(desde=None, hasta=None, receptor='todos', incluir_descartados=False):
    """`desde`/`hasta` son date o None. Devuelve saldo anterior, totales, resumen
    por origen y los movimientos del rango con su saldo acumulado.

    Lo anterior al punto de partida (ConfiguracionContable.inicio_libro_caja) no
    existe para el libro. Las líneas descartadas no suman; con
    `incluir_descartados` se listan igual, marcadas, sin mover el saldo."""
    inicio = ConfiguracionContable.actual().inicio_libro_caja
    descartes = {d.clave: d for d in DescarteCaja.objects.select_related('usuario')}
    # Orden estable: fecha, entradas antes que salidas, origen, id.
    lineas = sorted((l for l in _lineas(receptor) if not inicio or l['fecha'] >= inicio), key=lambda l: (
        l['fecha'], l['entrada'] == CERO, ORIGENES.index(l['origen']), l['id']))
    for l in lineas:
        d = descartes.get(l['clave'])
        l['descartado'] = d is not None
        if d:
            l['descarte'] = {'motivo': d.motivo, 'creado': d.creado.isoformat(),
                             'usuario': d.usuario.get_username() if d.usuario else ''}

    saldo_anterior = sum((l['entrada'] - l['salida'] for l in lineas
                          if desde and l['fecha'] < desde and not l['descartado']), CERO)
    descartados = 0
    saldo = saldo_anterior
    total_entradas = total_salidas = CERO
    resumen = {o: {'entradas': CERO, 'salidas': CERO} for o in ORIGENES}
    movimientos = []
    comentarios = {}
    for c in ComentarioCaja.objects.select_related('usuario'):
        comentarios.setdefault(c.clave, []).append({
            'id': c.pk, 'texto': c.texto, 'creado': c.creado.isoformat(),
            'usuario': c.usuario.get_username() if c.usuario else '',
        })
    for l in lineas:
        if (desde and l['fecha'] < desde) or (hasta and l['fecha'] > hasta):
            continue
        if l['descartado']:
            descartados += 1
            if incluir_descartados:
                l.pop('id')
                movimientos.append({**l, 'fecha': l['fecha'].isoformat(), 'saldo': saldo,
                                    'comentarios': comentarios.get(l['clave'], [])})
            continue
        saldo += l['entrada'] - l['salida']
        total_entradas += l['entrada']
        total_salidas += l['salida']
        resumen[l['origen']]['entradas'] += l['entrada']
        resumen[l['origen']]['salidas'] += l['salida']
        l.pop('id')
        movimientos.append({**l, 'fecha': l['fecha'].isoformat(), 'saldo': saldo,
                            'comentarios': comentarios.get(l['clave'], [])})
    return {
        'saldo_anterior': saldo_anterior, 'total_entradas': total_entradas,
        'total_salidas': total_salidas, 'saldo_final': saldo,
        'resumen': resumen, 'movimientos': movimientos, 'descartados': descartados,
        'inicio': inicio.isoformat() if inicio else None,
    }
