"""Servidor MCP (Model Context Protocol) de solo lectura.

Permite que un asistente (Claude, ChatGPT u otro cliente MCP) consulte la
plataforma: clientes, pedidos, stock, ventas y, para administradores, compras,
banco, caja y tributario. Ninguna herramienta escribe nada.

Transporte: "Streamable HTTP" sin estado, en /mcp/. Cada POST trae un mensaje
JSON-RPC 2.0 (o un lote) y se responde con application/json; no hay SSE ni
sesiones, así funciona igual con varios workers de gunicorn.

Autenticación (core.models.TokenMCP), en este orden:
  1. Cabecera  Authorization: Bearer <token>          (Claude Code, API, ChatGPT API)
  2. En la URL /mcp/<token>/                          (conectores de claude.ai y
     ChatGPT, que no dejan poner cabeceras). Trátala como una contraseña.

Las herramientas viven en core/mcp_tools.py.
"""
import hashlib
import json
import logging
import secrets
import time
from datetime import timedelta

from django.conf import settings
from django.http import HttpResponse, JsonResponse
from django.utils import timezone
from django.views.decorators.csrf import csrf_exempt

from .models import RegistroMCP, TokenMCP

log = logging.getLogger(__name__)

NOMBRE_SERVIDOR = 'meat-your-match'
VERSION_SERVIDOR = '1.0.0'
VERSIONES_PROTOCOLO = ['2025-11-25', '2025-06-18', '2025-03-26', '2024-11-05']
PREFIJO_TOKEN = 'mym_'
MAX_CUERPO = 256 * 1024

INSTRUCCIONES = (
    "Servidor de solo lectura de Meat Your Match, distribuidora de carnes en Chile. "
    "Montos en pesos chilenos (CLP). Los totales de venta (pedidos, total_venta) incluyen IVA; "
    "los costos de compra son netos, sin IVA. Fechas en formato AAAA-MM-DD, zona America/Santiago. "
    "Estados de pedido: Pre-reserva (vendido sin stock), Reservado, Preparado, Pagado, Anulado. "
    "Para preguntas abiertas usa primero 'search' y luego 'fetch' o las herramientas específicas."
)


# --- Tokens -----------------------------------------------------------------

def huella_token(token):
    return hashlib.sha256(token.encode()).hexdigest()


def crear_token(usuario, nombre, dias=None):
    """Crea un token y devuelve (TokenMCP, token_en_claro). El token en claro no
    se guarda: hay que mostrarlo en ese momento."""
    token = PREFIJO_TOKEN + secrets.token_urlsafe(32)
    obj = TokenMCP.objects.create(
        nombre=nombre, usuario=usuario, prefijo=token[:10], huella=huella_token(token),
        expira=timezone.now() + timedelta(days=dias) if dias else None)
    return obj, token


def _token_desde_request(request, token_url):
    cabecera = request.headers.get('Authorization', '')
    if cabecera.lower().startswith('bearer '):
        return cabecera[7:].strip()
    return token_url or ''


def autenticar(token):
    """TokenMCP válido o None. Solo admins (is_staff) y vendedores tienen acceso."""
    if not token or not token.startswith(PREFIJO_TOKEN):
        return None
    obj = TokenMCP.objects.select_related('usuario').filter(huella=huella_token(token), activo=True).first()
    if obj is None or (obj.expira and obj.expira <= timezone.now()):
        return None
    usuario = obj.usuario
    if not usuario.is_active:
        return None
    if not usuario.is_staff and getattr(usuario, 'vendedor_profile', None) is None:
        return None
    return obj


def limite_por_minuto():
    return int(getattr(settings, 'MCP_LIMITE_POR_MINUTO', 60))


def excede_limite(token_obj):
    hace_un_minuto = timezone.now() - timedelta(seconds=60)
    return RegistroMCP.objects.filter(token=token_obj, fecha__gte=hace_un_minuto).count() >= limite_por_minuto()


# --- JSON-RPC -----------------------------------------------------------------

def _resultado(id_, result):
    return {'jsonrpc': '2.0', 'id': id_, 'result': result}


def _error(id_, code, message):
    return {'jsonrpc': '2.0', 'id': id_, 'error': {'code': code, 'message': message}}


def _initialize(params):
    pedida = (params or {}).get('protocolVersion')
    version = pedida if pedida in VERSIONES_PROTOCOLO else VERSIONES_PROTOCOLO[0]
    return {
        'protocolVersion': version,
        'capabilities': {'tools': {'listChanged': False}},
        'serverInfo': {'name': NOMBRE_SERVIDOR, 'title': 'Meat Your Match (solo lectura)',
                       'version': VERSION_SERVIDOR},
        'instructions': INSTRUCCIONES,
    }


def _llamar_herramienta(ctx, token_obj, params):
    from .mcp_tools import ErrorHerramienta, ejecutar, serializar

    nombre = (params or {}).get('name')
    argumentos = (params or {}).get('arguments') or {}
    if not isinstance(nombre, str) or not isinstance(argumentos, dict):
        raise ValueError("Parámetros inválidos: se espera 'name' (texto) y 'arguments' (objeto).")
    inicio = time.monotonic()
    ok, error = True, ''
    try:
        datos = serializar(ejecutar(ctx, nombre, argumentos))
        respuesta = {'content': [{'type': 'text', 'text': json.dumps(datos, ensure_ascii=False)}],
                     'isError': False}
        if isinstance(datos, dict):
            respuesta['structuredContent'] = datos
    except ErrorHerramienta as e:
        ok, error = False, str(e)
        respuesta = {'content': [{'type': 'text', 'text': str(e)}], 'isError': True}
    except Exception:  # un fallo interno no debe tumbar la conversación
        log.exception('MCP: error en la herramienta %s', nombre)
        ok, error = False, 'error interno'
        respuesta = {'content': [{'type': 'text', 'text': 'Error interno al consultar la plataforma.'}],
                     'isError': True}
    RegistroMCP.objects.create(token=token_obj, herramienta=nombre[:60], argumentos=argumentos, ok=ok,
                               error=error[:255], duracion_ms=int((time.monotonic() - inicio) * 1000))
    return respuesta


def _procesar(mensaje, ctx, token_obj):
    """Respuesta JSON-RPC para un mensaje, o None si era una notificación/respuesta."""
    if not isinstance(mensaje, dict) or mensaje.get('jsonrpc') != '2.0':
        return _error(None, -32600, 'Solicitud JSON-RPC inválida')
    metodo = mensaje.get('method')
    id_ = mensaje.get('id')
    es_notificacion = 'id' not in mensaje
    if metodo is None:  # respuesta del cliente a algo que no preguntamos
        return None
    if es_notificacion:
        return None

    from .mcp_tools import listar_herramientas

    try:
        if metodo == 'initialize':
            return _resultado(id_, _initialize(mensaje.get('params')))
        if metodo == 'ping':
            return _resultado(id_, {})
        if metodo == 'tools/list':
            return _resultado(id_, {'tools': listar_herramientas(ctx)})
        if metodo == 'tools/call':
            if excede_limite(token_obj):
                return _error(id_, -32000, f'Límite de {limite_por_minuto()} consultas por minuto alcanzado. '
                                           'Espera un momento.')
            return _resultado(id_, _llamar_herramienta(ctx, token_obj, mensaje.get('params')))
        if metodo in ('resources/list', 'resources/templates/list'):
            return _resultado(id_, {'resources' if metodo == 'resources/list' else 'resourceTemplates': []})
        if metodo == 'prompts/list':
            return _resultado(id_, {'prompts': []})
        return _error(id_, -32601, f'Método no soportado: {metodo}')
    except ValueError as e:
        return _error(id_, -32602, str(e))


@csrf_exempt
def mcp_view(request, token=None):
    if request.method == 'OPTIONS':
        respuesta = HttpResponse(status=204)
        respuesta['Allow'] = 'POST, OPTIONS'
        return respuesta
    if request.method != 'POST':
        # Sin SSE: el cliente debe usar solo POST (lo permite el transporte).
        respuesta = HttpResponse(status=405)
        respuesta['Allow'] = 'POST, OPTIONS'
        return respuesta

    token_obj = autenticar(_token_desde_request(request, token))
    if token_obj is None:
        respuesta = JsonResponse({'error': 'Token MCP inválido, vencido o revocado.'}, status=401)
        respuesta['WWW-Authenticate'] = 'Bearer realm="mcp"'
        return respuesta

    if len(request.body) > MAX_CUERPO:
        return JsonResponse(_error(None, -32600, 'Solicitud demasiado grande'), status=413)
    try:
        cuerpo = json.loads(request.body or b'null')
    except (ValueError, UnicodeDecodeError):
        return JsonResponse(_error(None, -32700, 'JSON inválido'), status=400)

    TokenMCP.objects.filter(pk=token_obj.pk).update(ultimo_uso=timezone.now())

    from .mcp_tools import Contexto
    ctx = Contexto.de_usuario(token_obj.usuario)

    if isinstance(cuerpo, list):
        if not cuerpo:
            return JsonResponse(_error(None, -32600, 'Lote vacío'), status=400)
        respuestas = [r for r in (_procesar(m, ctx, token_obj) for m in cuerpo) if r is not None]
        if not respuestas:
            return HttpResponse(status=202)
        return JsonResponse(respuestas, safe=False, json_dumps_params={'ensure_ascii': False})

    respuesta = _procesar(cuerpo, ctx, token_obj)
    if respuesta is None:
        return HttpResponse(status=202)
    return JsonResponse(respuesta, json_dumps_params={'ensure_ascii': False})
