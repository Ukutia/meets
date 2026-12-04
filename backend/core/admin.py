from django.contrib import admin

# Register your models here.
from core import models

admin.site.register(models.Vendedor)
admin.site.register(models.Producto)
admin.site.register(models.Cliente)
admin.site.register(models.Pedido)
admin.site.register(models.ConteoInventario)
admin.site.register(models.DetalleConteo)
admin.site.register(models.DetallePedido)
admin.site.register(models.DetalleFactura)
admin.site.register(models.Factura)
admin.site.register(models.PagoFactura)
admin.site.register(models.EntradaProducto)
admin.site.register(models.FacturaDetallePedido)
admin.site.register(models.Proveedor)
admin.site.register(models.PagoVendedor)
admin.site.register(models.AjusteInventario)
admin.site.register(models.HistorialPrecioProducto)


admin.site.register(models.MovimientoCongelado)
admin.site.register(models.RegistroPreReserva)
admin.site.register(models.MovimientoCaja)
admin.site.register(models.ComentarioCaja)
admin.site.register(models.CierreCaja)
admin.site.register(models.DescarteCaja)


@admin.register(models.ConfiguracionContable)
class ConfiguracionContableAdmin(admin.ModelAdmin):
    """Fila única: RUT, razón social, giro, dirección y resolución SII del emisor."""


@admin.register(models.CAF)
class CAFAdmin(admin.ModelAdmin):
    list_display = ('tipo', 'ambiente', 'desde', 'hasta', 'siguiente', 'fecha_autorizacion')
    exclude = ('xml_cifrado',)  # trae la llave privada de los folios
    readonly_fields = ('tipo', 'ambiente', 'rut_emisor', 'desde', 'hasta', 'fecha_autorizacion', 'usuario')


@admin.register(models.TokenMCP)
class TokenMCPAdmin(admin.ModelAdmin):
    """Los tokens se crean con `manage.py token_mcp crear` (el token completo se
    muestra una sola vez). Aquí solo se revisan, desactivan o vencen."""
    list_display = ('nombre', 'usuario', 'prefijo', 'activo', 'expira', 'ultimo_uso', 'creado')
    list_filter = ('activo',)
    readonly_fields = ('prefijo', 'huella', 'ultimo_uso', 'creado', 'usuario')

    def has_add_permission(self, request):
        return False


@admin.register(models.RegistroMCP)
class RegistroMCPAdmin(admin.ModelAdmin):
    list_display = ('fecha', 'token', 'herramienta', 'ok', 'duracion_ms')
    list_filter = ('herramienta', 'ok')
    readonly_fields = [f.name for f in models.RegistroMCP._meta.fields]

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False
