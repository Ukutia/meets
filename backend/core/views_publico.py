"""Sitio público de verificación de boletas (lo exige el SII en el impreso:
«Verifique documento: <url>»). Sin login: se busca por folio + fecha + monto
total, los tres tienen que calzar, y se muestra el documento y su PDF.

Para que no se pueda recorrer folios a ciegas: los tres datos son
obligatorios y hay un límite de consultas por IP.
"""
from datetime import date
from decimal import Decimal, InvalidOperation
from html import escape

from django.core.cache import cache
from django.http import FileResponse, HttpResponse
from django.views.decorators.http import require_GET

from .models import ConfiguracionContable, DocumentoTributario

LIMITE_POR_MINUTO = 20
NOMBRES = {39: 'Boleta electrónica', 41: 'Boleta exenta electrónica'}

_PAGINA = '''<!doctype html><html lang="es"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Verificar boleta · {empresa}</title>
<style>
body{{font-family:system-ui,sans-serif;max-width:28rem;margin:2rem auto;padding:0 1rem;color:#1a1a1a}}
h1{{font-size:1.25rem}} label{{display:block;margin:.75rem 0 .25rem;font-size:.9rem}}
input{{width:100%;padding:.5rem;font-size:1rem;box-sizing:border-box;border:1px solid #bbb;border-radius:6px}}
button{{margin-top:1rem;padding:.6rem 1rem;font-size:1rem;border:0;border-radius:6px;background:#1a1a1a;color:#fff}}
.ok{{border:1px solid #2e7d32;background:#eef7ee;padding:1rem;border-radius:8px;margin-top:1.5rem}}
.no{{border:1px solid #c62828;background:#fdeeee;padding:1rem;border-radius:8px;margin-top:1.5rem}}
dt{{font-size:.8rem;color:#555}} dd{{margin:0 0 .5rem}}
</style></head><body>
<h1>Verificar boleta electrónica</h1>
<p>{empresa}</p>
<form method="get">
<label for="folio">Folio</label><input id="folio" name="folio" inputmode="numeric" required value="{folio}">
<label for="fecha">Fecha de emisión</label><input id="fecha" name="fecha" type="date" required value="{fecha}">
<label for="monto">Monto total</label><input id="monto" name="monto" inputmode="numeric" required value="{monto}">
<button type="submit">Verificar</button>
</form>{resultado}</body></html>'''


def _ip(request):
    return (request.META.get('HTTP_X_FORWARDED_FOR', '').split(',')[0].strip()
            or request.META.get('REMOTE_ADDR', ''))


def _limitar(request):
    clave = f'verificar-boleta-{_ip(request)}'
    n = cache.get(clave, 0) + 1
    cache.set(clave, n, 60)
    return n > LIMITE_POR_MINUTO


def buscar(folio, fecha, monto):
    try:
        folio = int(str(folio).strip())
        fecha = date.fromisoformat(str(fecha).strip())
        monto = Decimal(str(monto).replace('.', '').replace('$', '').strip())
    except (ValueError, InvalidOperation):
        return None
    return (DocumentoTributario.objects
            .filter(tipo__in=NOMBRES, folio=folio, fecha_emision=fecha, total=monto, operacion='ventas',
                    origen__in=['sii_directo', 'openfactura'])
            .order_by('-ambiente').first())


@require_GET
def verificar_boleta(request):
    cfg = ConfiguracionContable.actual()
    empresa = escape(f'{cfg.razon_social} · RUT {cfg.rut_empresa}'.strip(' ·'))
    q = {k: request.GET.get(k, '').strip()[:20] for k in ('folio', 'fecha', 'monto')}
    resultado = ''
    if all(q.values()):
        if _limitar(request):
            return HttpResponse('Demasiadas consultas; intenta en un minuto.', status=429)
        doc = buscar(**q)
        if doc and request.GET.get('pdf') == '1':
            if not doc.pdf:
                return HttpResponse('El PDF de esta boleta no está disponible.', status=404)
            return FileResponse(doc.pdf.open('rb'), content_type='application/pdf',
                                filename=f'boleta-{doc.folio}.pdf')
        if doc:
            pruebas = '' if doc.ambiente == 'produccion' else '<p><strong>Documento de prueba: sin validez tributaria.</strong></p>'
            pdf = (f'<p><a href="?folio={doc.folio}&fecha={doc.fecha_emision}&monto={int(doc.total)}&pdf=1">'
                   'Descargar PDF</a></p>') if doc.pdf else ''
            resultado = (f'<div class="ok"><strong>Documento encontrado</strong>{pruebas}<dl>'
                         f'<dt>Tipo</dt><dd>{NOMBRES[doc.tipo]}</dd><dt>Folio</dt><dd>{doc.folio}</dd>'
                         f'<dt>Fecha</dt><dd>{doc.fecha_emision:%d-%m-%Y}</dd>'
                         f'<dt>Total</dt><dd>${int(doc.total):,}</dd>'.replace(',', '.') +
                         f'<dt>Estado en el SII</dt><dd>{escape(doc.estado_sii or "—")}</dd></dl>{pdf}</div>')
        else:
            resultado = '<div class="no">No encontramos una boleta con esos datos. Revisa folio, fecha y monto.</div>'
    html = _PAGINA.format(empresa=empresa, resultado=resultado, **{k: escape(v) for k, v in q.items()})
    return HttpResponse(html)
