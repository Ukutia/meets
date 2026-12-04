# Servidor MCP de solo lectura — MEAT YOUR MATCH

## Qué es y qué expone

Es un servidor [MCP](https://modelcontextprotocol.io) que deja a un asistente
(Claude, ChatGPT u otro cliente compatible) consultar la plataforma en lenguaje
natural: clientes, pedidos, stock, ventas y, para administradores, compras,
banco, caja y tributario. **Ninguna herramienta escribe nada.**

- Endpoint: `https://TU-BACKEND/mcp/` (Streamable HTTP, sin estado, solo
  respuestas JSON; no usa SSE ni sesiones, así que funciona con varios workers).
- Código: `backend/core/mcp_server.py` (protocolo y autenticación) y
  `backend/core/mcp_tools.py` (herramientas).
- Montos en CLP. Los totales de venta incluyen IVA; los costos de compra son
  netos. Fechas `AAAA-MM-DD`, zona America/Santiago.

### Permisos

- **Admin** (`is_staff`): ve todo, incluidos costos y márgenes.
- **Vendedor** (usuario ligado a un `Vendedor`): solo sus clientes y pedidos; sin
  costos, márgenes ni herramientas de finanzas.
- Cualquier otro usuario es rechazado.

### Herramientas

| Herramienta | Qué hace | Solo admin |
|---|---|---|
| `search` | Búsqueda por texto en clientes, pedidos (`#123`), productos y facturas de proveedor | No (facturas solo admin) |
| `fetch` | Detalle completo de un resultado de `search` (`pedido:123`, `cliente:4`, ...) | No |
| `buscar_clientes` | Lista clientes por texto, tipo o vendedor | No |
| `ver_cliente` | Ficha del cliente, total comprado, saldo por cobrar y últimos pedidos | No |
| `listar_pedidos` | Pedidos con total, cobrado y saldo; filtros por fecha, estado, cliente, vendedor | No |
| `ver_pedido` | Líneas, cobros y documentos tributarios de un pedido (costo y margen solo admin) | No |
| `listar_productos` | Catálogo con precio y stock por bodega, normal y congelado, y pre-reservas | No |
| `resumen_ventas` | Ventas por día, mes, producto, vendedor o cliente (costo y margen solo admin) | No |
| `cuentas_por_cobrar` | Pedidos con saldo pendiente | No |
| `listar_vendedores` | Vendedores con sigla y cantidad de clientes | No |
| `listar_facturas_compra` | Facturas de proveedores: neto, IVA, vencimiento, pagadas o no | Sí |
| `ver_factura_compra` | Detalle de una factura de proveedor, notas de crédito y pago | Sí |
| `resumen_contable` | Estado de resultados estimado por mes, IVA, PPM y renta | Sí |
| `listar_movimientos_bancarios` | Movimientos de cartolas con categoría y monto conciliado | Sí |
| `listar_gastos` | Gastos que no son mercadería, con totales por categoría | Sí |
| `libro_caja` | Libro de caja: saldos, entradas, salidas y últimos movimientos | Sí |
| `listar_documentos_tributarios` | Boletas, facturas y NC del SII (ventas o compras) | Sí |
| `listar_bodegas` | Bodegas con cantidad de productos con existencias | Sí |

Los listados tienen `limite` (50 por defecto, máximo 200) y `offset` para paginar.

### Qué NO expone

- Archivos subidos (fotos, PDF, adjuntos).
- XML y firmas de DTE, ni archivos CAF.
- Tokens, usuarios ni contraseñas.
- Nada de escritura: no crea, edita, anula ni emite.

## Crear un token

Cada persona o asistente usa su propio token (prefijo `mym_`), ligado a un
usuario existente que sea admin o vendedor.

```bash
cd backend
python manage.py token_mcp crear <usuario> --nombre "Claude de Ana" --dias 90
python manage.py token_mcp listar
python manage.py token_mcp revocar <id>
```

`--dias` es opcional; sin él, el token no vence.

**El token se muestra una sola vez.** En la base solo se guarda su huella
(SHA-256), así que no se puede recuperar: si se pierde, se revoca y se crea otro.

### En Railway

Con la CLI de Railway enlazada al servicio del backend:

```bash
railway run python backend/manage.py token_mcp crear <usuario> --nombre "Claude de Ana" --dias 90
```

O abrir una shell en el servicio (Railway > servicio backend > shell) y correr el
mismo `python manage.py token_mcp ...` desde la carpeta del backend. Si usas
`railway run` desde tu PC, asegúrate de que `DATABASE_URL` apunte a una URL a la
que puedas conectarte desde fuera (la pública, no la interna).

Los tokens también se ven y se revocan desde el admin de Django (modelo
**Tokens MCP**, desmarcando "activo").

## Conectar cada cliente

Reemplaza `TU-BACKEND` por el dominio público del backend
(`<backend>.up.railway.app`) y `mym_...` por tu token.

### Claude Code (CLI)

```bash
claude mcp add --transport http meat-your-match https://TU-BACKEND/mcp/ --header "Authorization: Bearer mym_..."
```

### Claude Desktop / claude.ai

Ajustes > Conectores > **Agregar conector personalizado**:

- URL: `https://TU-BACKEND/mcp/mym_.../` (el token va en la URL)
- Deja vacíos los campos de OAuth.

Requiere una URL pública con HTTPS (Railway sirve). Para probar en local usa un
túnel (`cloudflared tunnel --url http://localhost:8000` o `ngrok http 8000`).

### Claude API (conector MCP de la Messages API)

Requiere la cabecera beta `anthropic-beta: mcp-client-2025-04-04`.

```json
{
  "model": "claude-sonnet-5-5",
  "max_tokens": 2048,
  "messages": [
    {"role": "user", "content": "¿Cuánto vendimos en noviembre por producto?"}
  ],
  "mcp_servers": [
    {
      "type": "url",
      "url": "https://TU-BACKEND/mcp/",
      "name": "meat-your-match",
      "authorization_token": "mym_..."
    }
  ]
}
```

### ChatGPT (web)

Ajustes > Apps y conectores > Avanzado > activar **Modo desarrollador**, luego
crear un conector:

- URL: `https://TU-BACKEND/mcp/mym_.../`
- Autenticación: **Sin autenticación** (el token ya va en la URL).

El servidor incluye las herramientas `search` y `fetch` por compatibilidad con
deep research y conocimiento de la empresa de ChatGPT.

### OpenAI Responses API

```json
{
  "model": "MODELO_OPENAI",
  "input": "¿Qué clientes tienen saldo por cobrar?",
  "tools": [
    {
      "type": "mcp",
      "server_label": "meat_your_match",
      "server_url": "https://TU-BACKEND/mcp/",
      "headers": {"Authorization": "Bearer mym_..."},
      "require_approval": "never"
    }
  ]
}
```

### Cursor y otros clientes

```json
{
  "mcpServers": {
    "meat-your-match": {
      "url": "https://TU-BACKEND/mcp/",
      "headers": {"Authorization": "Bearer mym_..."}
    }
  }
}
```

Si el cliente no permite cabeceras, usa `https://TU-BACKEND/mcp/mym_.../` sin
`headers`.

## Probar con curl

En PowerShell usa `curl.exe` (no el alias `curl`) y JSON entre comillas simples.
En PowerShell 5.1 las comillas dobles internas se pierden al pasar el argumento;
si pasa, guarda el JSON en un archivo y usa `-d '@cuerpo.json'`.

```powershell
$T = "mym_..."

# initialize
curl.exe -s -X POST https://TU-BACKEND/mcp/ `
  -H "Authorization: Bearer $T" -H "Content-Type: application/json" `
  -d '{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2025-06-18","capabilities":{},"clientInfo":{"name":"curl","version":"0"}}}'

# tools/list
curl.exe -s -X POST https://TU-BACKEND/mcp/ `
  -H "Authorization: Bearer $T" -H "Content-Type: application/json" `
  -d '{"jsonrpc":"2.0","id":2,"method":"tools/list"}'

# tools/call
curl.exe -s -X POST https://TU-BACKEND/mcp/ `
  -H "Authorization: Bearer $T" -H "Content-Type: application/json" `
  -d '{"jsonrpc":"2.0","id":3,"method":"tools/call","params":{"name":"cuentas_por_cobrar","arguments":{"limite":5}}}'
```

Respuestas esperables: `401` si el token es inválido, vencido o revocado; `405`
si se usa GET (no hay SSE); error JSON-RPC `-32000` al pasar el límite por minuto.

También se puede explorar de forma visual con el MCP Inspector:

```bash
npx @modelcontextprotocol/inspector
```

Elige transporte "Streamable HTTP", la URL `https://TU-BACKEND/mcp/` y agrega la
cabecera `Authorization: Bearer mym_...`.

## Seguridad

- **Un token en la URL es como una contraseña**: puede quedar en logs de proxies
  y del propio Railway. Prefiere la cabecera `Authorization` cuando el cliente lo
  permita y usa la URL solo con conectores que no dejan otra opción.
- **Un token por persona o asistente**, con `--dias` razonable. Revoca los que no
  se usen (el admin y `token_mcp listar` muestran el último uso).
- **Los datos viajan al proveedor de IA** (Anthropic, OpenAI): incluyen nombres,
  teléfonos y direcciones de clientes. Dale acceso solo a quien corresponda y
  considera las políticas de datos del proveedor.
- **Límite de uso**: 60 llamadas a herramientas por minuto por token (ajustable
  con la variable `MCP_LIMITE_POR_MINUTO` en settings).
- **Auditoría**: cada llamada queda en `RegistroMCP` (token, herramienta,
  argumentos, resultado, duración), visible en el admin de Django.
- Los vendedores solo ven lo suyo; las herramientas de finanzas ni siquiera se
  listan para ellos.
- **OAuth no está implementado** (trabajo futuro). Hoy la autenticación es solo
  por token de acceso propio.

## Ejemplos de preguntas

- "¿Cuánto vendimos en noviembre por producto y con qué margen?"
- "¿Qué clientes nos deben plata y hace cuánto tiempo?"
- "¿Cuánto stock queda de lomo vetado, en kilos y por bodega?"
- "Muéstrame el pedido #482 con sus cobros y documentos emitidos."
- "¿Qué facturas de proveedores vencen este mes y siguen sin pagar?"
- "Compara las ventas de octubre y noviembre por vendedor."
