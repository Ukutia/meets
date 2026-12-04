from decimal import Decimal
from django.db import models
from django.contrib.auth.models import User
from django.utils import timezone
from rest_framework import settings
from django.conf import settings
# Create your models here.
class Vendedor(models.Model):
    id = models.AutoField(primary_key=True)  # Campo ID automático
    nombre = models.CharField(max_length=100)  # Nombre completo del vendedor
    sigla = models.CharField(max_length=10, unique=True)  # Sigla única para identificar al vendedor
    telefono = models.CharField(max_length=30, blank=True, default='')  # Teléfono de contacto (se imprime en el flyer)
    user = models.OneToOneField(
        settings.AUTH_USER_MODEL, 
        on_delete=models.SET_NULL, 
        null=True, 
        blank=True,
        related_name='vendedor_profile'
    )

    def __str__(self):
        return f"{self.nombre} ({self.sigla})"  # Mostrar nombre y sigla en el admin
    

class Cliente(models.Model):
    id = models.AutoField(primary_key=True)  # Campo ID automático
    nombre = models.CharField(max_length=100)  # Nombre del cliente
    vendedor = models.ForeignKey(
        Vendedor,  # Relación con el modelo de usuario (empleado/vendedor)
        on_delete=models.SET_NULL,  # Si el vendedor se elimina, dejar el campo como NULL
        null=True,
        blank=True,
        related_name='clientes'  # Permite acceder a los clientes de un vendedor con user.clientes
    )
    direccion = models.CharField(max_length=255)  # Dirección del cliente
    telefono = models.CharField(max_length=20, blank=True)
    email = models.EmailField(blank=True,null=True)

    # Mayoristas: datos de la empresa a la que se le emite la factura.
    tipo_cliente = models.CharField(
        max_length=10,
        choices=[("minorista", "Minorista"), ("mayorista", "Mayorista")],
        default="minorista",
    )
    rut = models.CharField(max_length=15, blank=True, default='')
    razon_social = models.CharField(max_length=150, blank=True, default='')
    giro = models.CharField(max_length=150, blank=True, default='')
    direccion_facturacion = models.CharField(max_length=255, blank=True, default='')
    comuna = models.CharField(max_length=80, blank=True, default='')
    ciudad = models.CharField(max_length=80, blank=True, default='')
    email_facturacion = models.EmailField(blank=True, default='')
    contacto = models.CharField(max_length=100, blank=True, default='')

    class Meta:
        ordering = ['nombre']

    def __str__(self):
        return self.nombre  # Mostrar el nombre del cliente en el admin de Django


class Bodega(models.Model):
    nombre = models.CharField(max_length=80, unique=True)

    class Meta:
        ordering = ['id']


class StockBodega(models.Model):
    bodega = models.ForeignKey(Bodega, on_delete=models.CASCADE, related_name='existencias')
    producto = models.ForeignKey('Producto', on_delete=models.CASCADE)
    unidades = models.PositiveIntegerField(default=0)
    kilos = models.DecimalField(max_digits=10, decimal_places=2, default=0)

    class Meta:
        constraints = [models.UniqueConstraint(fields=['bodega', 'producto'], name='stock_bodega_producto_unico')]


class MovimientoBodega(models.Model):
    """Movimiento de existencias. Un extremo nulo representa la principal,
    un pedido o un conteo según el origen del movimiento."""
    producto = models.ForeignKey('Producto', on_delete=models.CASCADE, related_name='movimientos_bodega')
    origen = models.ForeignKey(Bodega, on_delete=models.SET_NULL, null=True, blank=True, related_name='salidas')
    destino = models.ForeignKey(Bodega, on_delete=models.SET_NULL, null=True, blank=True, related_name='entradas')
    unidades = models.PositiveIntegerField(default=0)
    kilos = models.DecimalField(max_digits=10, decimal_places=2, default=0)
    nota = models.CharField(max_length=200, blank=True, default='')
    usuario = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True)
    # Venta (sale de la bodega) o devolución (vuelve) de esta línea de pedido.
    detalle = models.ForeignKey('DetallePedido', on_delete=models.SET_NULL, null=True, blank=True,
                                related_name='movimientos_bodega')
    conteo = models.ForeignKey('ConteoInventario', on_delete=models.SET_NULL, null=True, blank=True,
                               related_name='movimientos_bodega')
    fecha = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-fecha', '-id']


class Producto(models.Model):
    id = models.AutoField(primary_key=True)  # Campo ID automático
    nombre = models.CharField(max_length=100, verbose_name="Nombre del producto")
    descripcion = models.TextField(blank=True, null=True, verbose_name="Descripción")
    precio_por_kilo = models.DecimalField(max_digits=10, decimal_places=2, verbose_name="Precio por kilo")
    peso_minimo = models.DecimalField(
        max_digits=10, 
        decimal_places=3, 
        default=0.000, 
        verbose_name="Peso mínimo por unidad (kg)",
        help_text="Útil para detectar errores de digitación en el pesaje"
    )
    venta_por_unidad = models.BooleanField(
        default=False,
        verbose_name="Precio por unidad en el flyer",
        help_text="Si está marcado, el flyer muestra el precio como 'c/u' en vez de por kilo"
    )
    peso_flyer = models.CharField(
        max_length=50,
        blank=True,
        default='',
        verbose_name="Peso aproximado en el flyer",
        help_text="Texto fijo (ej: 'paquete de 1 kg'). Vacío = se calcula desde el stock"
    )

    def stock_actual(self):
        entradas = self.facturas_entrada.aggregate(total=models.Sum('cantidad'))['total'] or 0
        salidas = self.ventas.aggregate(total=models.Sum('cantidad'))['total'] or 0
        ajustes = self.ajustesI.aggregate(total=models.Sum('cantidad'))['total'] or 0
        return entradas - salidas + ajustes

    facturas_entrada = models.ForeignKey(
        'DetalleFactura', 
        on_delete=models.CASCADE, 
        related_name='productos', 
        blank=True, 
        null=True
    )
    ventas = models.ForeignKey(
        'DetallePedido', 
        on_delete=models.CASCADE, 
        related_name='productos', 
        blank=True, 
        null=True
    )
    ajustesI = models.ForeignKey(
        'AjusteInventario', 
        on_delete=models.CASCADE, 
        related_name='productos', 
        blank=True, 
        null=True
    )






    categoria = models.CharField(
        max_length=50, blank=True, null=True, choices=[
            ("al vacio", "Al Vacio"),
            ("congelado", "Congelado")
        ],
        verbose_name="Categoría"
    )
    estado = models.CharField(
        max_length=20, choices=[("disponible", "Disponible"), ("agotado", "Agotado"), ("desactivado", "Desactivado")],
        default="disponible", verbose_name="Estado del producto"
    )
    detalles_pedido = models.ManyToManyField(
        'Pedido',
        through='DetallePedido',
        related_name='productos',
        verbose_name="Detalles del pedido"
    )

    def __str__(self):
        return self.nombre


class HistorialPrecioProducto(models.Model):
    producto = models.ForeignKey(
        Producto, on_delete=models.CASCADE, related_name='historial_precios'
    )
    precio_anterior = models.DecimalField(max_digits=10, decimal_places=2)
    precio_nuevo = models.DecimalField(max_digits=10, decimal_places=2)
    usuario = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='cambios_precio_producto'
    )
    fecha_cambio = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-fecha_cambio']

    def __str__(self):
        return f"{self.producto.nombre}: {self.precio_anterior} -> {self.precio_nuevo}"


class AjusteInventario(models.Model):
    TIPO_AJUSTE = [
        ("merma", "Merma"),
        ("exceso", "Exceso"),
        ("ajuste", "Ajuste Manual"),
    ]

    producto = models.ForeignKey(Producto, on_delete=models.CASCADE, related_name="ajustes")
    cantidad = models.DecimalField(
        max_digits=10,
        decimal_places=2,
        default=0,
        verbose_name="Kilos ajustados (puede ser positiva o negativa)"
    )
    cantidad_unidades = models.IntegerField(
        default=0,
        verbose_name="Unidades ajustadas (puede ser positiva o negativa)"
    )
    tipo = models.CharField(max_length=20, choices=TIPO_AJUSTE, verbose_name="Tipo de ajuste")
    razon = models.TextField(blank=True, null=True, verbose_name="Razón del ajuste")
    fecha = models.DateField(auto_now_add=True, verbose_name="Fecha del ajuste")

    def __str__(self):
        return f"Ajuste de {self.producto.nombre} - {self.cantidad} kg / {self.cantidad_unidades} un ({self.tipo})"


    



class Pedido(models.Model):
    id = models.AutoField(primary_key=True)  # Campo ID automático
    cliente = models.ForeignKey(
        'Cliente', on_delete=models.CASCADE, verbose_name="Cliente"
    )
    vendedor = models.ForeignKey(
        'Vendedor', on_delete=models.SET_NULL, null=True, verbose_name="Vendedor"
    )
    fecha = models.DateTimeField(default=timezone.now, verbose_name="Fecha del pedido")
    fecha_entrega = models.DateField(null=True, blank=True, help_text="Entrega real; no se deduce de la emisión tributaria")
    estado = models.CharField(
        max_length=20,
        choices=[
            ("Pre-reserva", "Pre-reserva"),
            ("Reservado", "Reservado"),
            ("Preparado", "Preparado"),
            ("Anulado", "Anulado"),
            ("Pagado", "Pagado"),
        ],
        default="Reservado",
        verbose_name="Estado del pedido"
    )
    total = models.DecimalField(max_digits=10, decimal_places=2, verbose_name="Total del pedido", default=0)

    tipo_recibo = models.CharField(
        max_length=10,
        choices=[
            ("Boleta", "Boleta"),
            ("Factura", "Factura"),
        ],
        default="Boleta",
        verbose_name="Tipo de Recibo"
    )

    recibo = models.ImageField(
        upload_to="recibo_pedidos/", blank=True, null=True, verbose_name="Recibo (Foto)"
    )

    # Notas de entrega que se escriben al crear el pedido (horario, portón, etc.).
    observaciones = models.TextField(blank=True, default='', verbose_name="Observaciones")

    # Bodega de la que se descuentan las existencias (StockBodega) de este pedido.
    bodega = models.ForeignKey(
        'Bodega', on_delete=models.SET_NULL, null=True, blank=True, related_name='pedidos',
        verbose_name="Bodega de origen"
    )

    # Cierre de mes: mes (día 1) en que el pedido se considera para declarar. Vacío
    # = el mes de su fecha. Al cerrar un mes, lo no declarado pasa al mes siguiente.
    mes_declaracion = models.DateField(null=True, blank=True, verbose_name="Mes de declaración")
    declarado = models.BooleanField(default=False, verbose_name="Declarado en el SII")

    # Emisión automática de la boleta al quedar Pagado (ver core/boletas.py).
    boleta_estado = models.CharField(
        max_length=10, blank=True, default='',
        choices=[('', 'Sin intentar'), ('pendiente', 'Pendiente'), ('emitida', 'Emitida'),
                 ('error', 'Error'), ('omitida', 'Omitida')],
        verbose_name="Emisión automática de boleta")
    boleta_intentos = models.PositiveSmallIntegerField(default=0)
    boleta_error = models.TextField(blank=True, default='')
    boleta_ultimo_intento = models.DateTimeField(null=True, blank=True)

    # Los escribe solo core/boletas.py con .update(): un save() completo con una
    # instancia vieja no debe devolver la boleta a 'pendiente' ni borrar los intentos.
    CAMPOS_BOLETA = ('boleta_estado', 'boleta_intentos', 'boleta_error', 'boleta_ultimo_intento')

    def save(self, *args, **kwargs):
        if self.pk and not self._state.adding and kwargs.get('update_fields') is None and not kwargs.get('force_insert'):
            kwargs['update_fields'] = [
                f.name for f in self._meta.concrete_fields if not f.primary_key and f.name not in self.CAMPOS_BOLETA]
        super().save(*args, **kwargs)

    def __str__(self):
        return f"Pedido #{self.id} - Cliente: {self.cliente.nombre}"
    


class FotoPedido(models.Model):
    """Foto de respaldo de un pedido (p. ej. la pesa con el peso real). Un pedido puede tener varias."""
    pedido = models.ForeignKey(Pedido, on_delete=models.CASCADE, related_name="fotos")
    imagen = models.ImageField(upload_to="fotos_pedidos/")
    creada = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["id"]


class DetallePedido(models.Model):
    pedido = models.ForeignKey(Pedido, on_delete=models.CASCADE, related_name="detalles", verbose_name="Pedido")
    producto = models.ForeignKey(Producto, on_delete=models.CASCADE, verbose_name="Producto")
    cantidad_kilos = models.DecimalField(max_digits=10, decimal_places=2, null=True, blank=True, verbose_name="Cantidad en kilos",default=0)
    cantidad_unidades = models.DecimalField(max_digits=10, decimal_places=2, null=True, blank=True, verbose_name="Cantidad en Unidades")
    precio_venta = models.DecimalField(max_digits=10, decimal_places=2, verbose_name="Precio de venta (por kilo)")
    # Cómo se fijó precio_venta en esta línea (el precio del producto sigue siendo el default):
    #   lista         -> precio vigente del producto
    #   descuento     -> precio vigente - descuento_por_kilo
    #   personalizado -> precio escrito a mano
    #   costo         -> costo/kg ponderado de los lotes + IVA (ni gana ni pierde)
    modo_precio = models.CharField(
        max_length=15,
        choices=[("lista", "Lista"), ("descuento", "Descuento"), ("personalizado", "Personalizado"), ("costo", "A costo")],
        default="lista",
    )
    precio_lista = models.DecimalField(
        max_digits=10, decimal_places=2, default=0,
        help_text="Precio vigente del producto al momento de la venta (referencia para el descuento)"
    )
    descuento_por_kilo = models.DecimalField(
        max_digits=10, decimal_places=2, default=0,
        verbose_name="Descuento por kilo",
        help_text="Monto descontado del precio por kilo de ESTE producto en este pedido (precio_venta ya lo refleja). No cambia el precio general del producto."
    )
    costo_por_kilo = models.DecimalField(max_digits=10, decimal_places=2, verbose_name="Costo por kilo en la venta", default=0)
    total_venta = models.DecimalField(max_digits=10, decimal_places=2, verbose_name="Total de la venta",default=0)
    total_costo = models.DecimalField(max_digits=10, decimal_places=2, verbose_name="Total del costo", default=0)
    margen = models.DecimalField(max_digits=10, decimal_places=2, verbose_name="Margen", default=0)
    fecha = models.DateField(auto_now_add=True, verbose_name="Fecha de venta")
    facturas = models.ManyToManyField('Factura', related_name='detalles_pedido', verbose_name="Facturas",default=0)
    estado = models.CharField(
        max_length=20,
        choices=[("Activo", "Activo"), ("Cancelado", "Cancelado")],
        default="Activo",
        verbose_name="Estado de la línea",
        help_text="Cancelado = el producto fue quitado del pedido y su stock/costo ya fue revertido"
    )
    # Pre-reserva: unidades de cantidad_unidades que se vendieron SIN stock.
    # No tienen lote (FacturaDetallePedido) todavía; cuando entra una factura
    # con el producto se les asignan unidades FIFO (asignar_pre_reservas en
    # utils.py) y el número baja hasta 0.
    unidades_pendientes = models.IntegerField(default=0, verbose_name="Unidades en pre-reserva (sin stock)")
    # La línea se abastece del stock congelado del producto en vez del inventario normal.
    congelado = models.BooleanField(default=False, verbose_name="Sale del stock congelado")
    # Unidades descontadas de StockBodega (pedido.bodega) al crear la línea; se devuelven al anularla.
    bodega_unidades = models.PositiveIntegerField(default=0)


    def save(self, *args, **kwargs):
        # Modelo de costo (elegido): costo_por_kilo es el costo de compra por
        # kilo con el proveedor (promedio ponderado de los lotes que abastecieron
        # la venta, ver costo_por_kilo_ponderado en utils.py) y total_costo se
        # deriva como ese costo/kg * los kilos REALMENTE vendidos (bascula).
        #
        # Se prefirio esto sobre "costo real de compra por pieza" (peso de lote *
        # costo/kg) porque los pesos por pieza estan corruptos en ~30% de los
        # datos historicos (ventas que figuran pesando mas de lo comprado), lo
        # que hacia estallar el costo reconstruido. Este modelo solo usa datos
        # confiables: costo/kg del proveedor y kilos de bascula.
        # Siempre se deriva (también con 0 kg): si una línea pesada vuelve a 0 kg
        # el costo viejo no puede quedar pegado inflando el costo del pedido.
        self.total_costo = (self.cantidad_kilos or 0) * self.costo_por_kilo

        self.margen = self.total_venta - self.total_costo

        super().save(*args, **kwargs)

    def __str__(self):
        return f"{self.producto.nombre} - {self.cantidad_kilos} kg"

    class Meta:
        verbose_name = "Detalle del pedido"
        verbose_name_plural = "Detalles de pedidos"


class Proveedor(models.Model):
    nombre = models.CharField(max_length=100, unique=True)
    # Para cruzar sus facturas con el Registro de Compras del SII.
    rut = models.CharField(max_length=15, blank=True, default='')

    def __str__(self):
        return self.nombre



class Factura(models.Model):
    proveedor = models.ForeignKey(Proveedor, on_delete=models.PROTECT, related_name="facturas")
    tipo_documento = models.IntegerField(default=33, choices=[(33, 'Factura electrónica'), (34, 'Factura exenta'), (46, 'Factura de compra')])
    fecha = models.DateField(verbose_name="Fecha de la factura")
    numero_factura = models.CharField(max_length=50, unique=True, verbose_name="Número de factura" ,primary_key=True)
    subtotal = models.DecimalField(max_digits=10, decimal_places=2, verbose_name="Subtotal")
    iva = models.DecimalField(max_digits=10, decimal_places=2, verbose_name="IVA")
    # Anticipo separado del crédito fiscal normal; su imputación se valida en el cierre.
    anticipo_iva = models.DecimalField(max_digits=10, decimal_places=2, default=0, verbose_name="Anticipo IVA carne")
    total = models.DecimalField(max_digits=10, decimal_places=2, verbose_name="Total con IVA")
    exento = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    otros_impuestos = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    excluir_f29 = models.BooleanField(default=False, verbose_name="No considerar en el F29")
    # Mes (AAAA-MM) en que se declara en el F29; vacío = el mes de su fecha.
    mes_f29 = models.CharField(max_length=7, blank=True, default='', verbose_name="Mes de declaración F29")
    # Cierre de mes de compras: la factura ya se declaró en su mes de declaración.
    declarada = models.BooleanField(default=False, verbose_name="Declarada en el F29")
    total_pagadero = models.DecimalField(max_digits=12, decimal_places=2, null=True, blank=True,
                                        help_text='Pagadero según documento; vacío usa total menos notas de crédito')
    fecha_vencimiento = models.DateField(null=True, blank=True, verbose_name="Fecha de vencimiento")
    foto = models.FileField(upload_to="facturas/", blank=True, null=True, verbose_name="Foto o PDF de la factura")

    def total_notas_credito(self):
        return sum(n.total for n in self.notas_credito.all())

    def monto_pagadero(self):
        return (self.total_pagadero if self.total_pagadero is not None else self.total) - self.total_notas_credito()

    def __str__(self):
        return f"Factura {self.numero_factura} - {self.proveedor} - {self.fecha}"

    class Meta:
        verbose_name = "Factura"
        verbose_name_plural = "Facturas"
        ordering = ['-fecha']


class FacturaDetallePedido(models.Model):
    detallepedido = models.ForeignKey(DetallePedido, on_delete=models.CASCADE)
    factura = models.ForeignKey(Factura, on_delete=models.CASCADE)
    cantidad_unidades = models.IntegerField(default=0)

    class Meta:
        unique_together = ('detallepedido', 'factura')


class DetalleFactura(models.Model):
    factura = models.ForeignKey(
        Factura, on_delete=models.CASCADE, related_name="detalles", verbose_name="Factura"
    )

    producto = models.ForeignKey(
        Producto, on_delete=models.CASCADE, verbose_name="Producto"
    )
    cantidad_kilos = models.DecimalField(
        max_digits=10, decimal_places=2, verbose_name="Cantidad en kilos"
    )
    cantidad_unidades = models.DecimalField(
        max_digits=10, decimal_places=0, verbose_name="Cantidad en Unidades"
    )
    costo_por_kilo = models.DecimalField(max_digits=10, decimal_places=2, verbose_name="Costo por kilo")
    costo_total = models.DecimalField(max_digits=10, decimal_places=2, verbose_name="Costo total")

    def __str__(self):
        return f"Factura {self.factura.numero_factura} - {self.producto.nombre} - {self.cantidad_kilos} kg"

    class Meta:
        verbose_name = "Detalle de factura"
        verbose_name_plural = "Detalles de facturas"

class PagoFactura(models.Model):
    factura = models.OneToOneField(
        Factura, 
        on_delete=models.CASCADE, 
        related_name="pago_factura", 
        verbose_name="Factura"
    )
    fecha_de_pago = models.DateField(verbose_name="Fecha de pago")
    monto_del_pago = models.DecimalField(max_digits=10, decimal_places=2, verbose_name="Monto del pago")

    def __str__(self):
        return f"Pago de Factura {self.factura.numero_factura} - {self.monto_del_pago} - {self.fecha_de_pago}"

    class Meta:
        verbose_name = "Pago de Factura"
        verbose_name_plural = "Pagos de Facturas"


class PagoVendedor(models.Model):
    TIPOS = [
        ('pago', 'Pago de Venta'),
        ('adelanto', 'Adelanto / Saldo a Favor'),
    ]
    id = models.AutoField(primary_key=True)  # ID automático
    vendedor = models.ForeignKey(
        Vendedor, on_delete=models.CASCADE, related_name="pagos", verbose_name="Vendedor"
    )
    tipo = models.CharField(max_length=10, choices=TIPOS, default='pago')
    monto = models.DecimalField(
        max_digits=10, decimal_places=2, verbose_name="Monto del pago"
    )
    comprobante = models.ImageField(
        upload_to="comprobantes_pagos/", blank=True, null=True, verbose_name="Comprobante (Foto)"
    )
    comentario = models.TextField(
        blank=True, null=True, verbose_name="Comentario"
    )
    fecha = models.DateTimeField(auto_now_add=True, verbose_name="Fecha del pago")

    def __str__(self):
        return f"Pago de {self.vendedor.nombre} - {self.monto} - {self.fecha.strftime('%d/%m/%Y')}"

    class Meta:
        verbose_name = "Pago del Vendedor"
        verbose_name_plural = "Pagos de Vendedores"
        ordering = ['-fecha']


class EntradaProducto(models.Model):
    factura = models.ForeignKey(Factura, on_delete=models.CASCADE)
    producto = models.ForeignKey(Producto, on_delete=models.CASCADE)
    cantidad_kilos = models.DecimalField(max_digits=10, decimal_places=2)
    cantidad_unidades = models.IntegerField(default=0)
    costo_por_kilo = models.DecimalField(max_digits=10, decimal_places=2)
    # OJO: NO usar auto_now_add. Este campo es la clave de orden del FIFO
    # (consumir_fifo ordena por fecha_entrada), y auto_now_add IGNORA en el
    # INSERT cualquier fecha que se le pase. Eso hacia que CancelarPedido
    # calculara una fecha retrodatada para devolver el stock a su posicion FIFO
    # original (ver views.py) y Django la descartara en silencio: las
    # devoluciones quedaban como los lotes MAS NUEVOS y se consumian al final.
    # Con default=timezone.now se mantiene el mismo comportamiento al crear sin
    # fecha, pero la fecha explicita si se respeta.
    fecha_entrada = models.DateTimeField(default=timezone.now)
    # Lote pasado a congelado: es un stock aparte del inventario normal. Las
    # ventas y ajustes normales no lo tocan; solo las líneas con congelado=True.
    congelado = models.BooleanField(default=False)

    def __str__(self):
        return f"{self.producto.nombre} - {self.cantidad_kilos} kg - {self.costo_por_kilo} por kilo"


class RegistroPreReserva(models.Model):
    """Auditoría de una línea en pre-reserva: cuándo se creó, cada asignación
    de stock (con el lote/factura de donde salió) y cada vez que sus unidades
    pendientes cambiaron por una edición o cancelación. Solo se escribe; la
    escriben crear_linea_pedido, asignar_pre_reservas y las vistas que editan
    o cancelan pedidos (ver registrar_pre_reserva en utils.py)."""
    EVENTOS = [
        ("creada", "Pre-reserva creada"),
        ("aumentada", "Unidades pendientes aumentadas"),
        ("asignada", "Unidades asignadas desde stock"),
        ("reducida", "Unidades pendientes reducidas"),
        ("cancelada", "Pre-reserva cancelada"),
    ]
    ORIGENES = [
        ("creacion_pedido", "Creación del pedido"),
        ("agregar_producto", "Producto agregado al pedido"),
        ("edicion_pedido", "Edición del pedido"),
        ("factura", "Ingreso de factura"),
        ("edicion_factura", "Edición de factura"),
        ("descongelar", "Stock descongelado"),
        ("anulacion_pedido", "Anulación de otro pedido"),
        ("cancelacion_linea", "Cancelación de una línea"),
        ("ajuste_inventario", "Ajuste de inventario"),
    ]
    detalle = models.ForeignKey(DetallePedido, on_delete=models.CASCADE, related_name="registros_pre_reserva")
    pedido = models.ForeignKey(Pedido, on_delete=models.CASCADE, related_name="registros_pre_reserva")
    producto = models.ForeignKey(Producto, on_delete=models.CASCADE, related_name="registros_pre_reserva")
    evento = models.CharField(max_length=12, choices=EVENTOS)
    origen = models.CharField(max_length=20, choices=ORIGENES)
    unidades = models.IntegerField()
    pendientes_despues = models.IntegerField()
    # Lote de donde salieron las unidades (solo en evento 'asignada').
    factura = models.ForeignKey('Factura', on_delete=models.SET_NULL, null=True, blank=True, related_name="registros_pre_reserva")
    referencia = models.CharField(max_length=255, blank=True, default='')
    usuario = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True)
    fecha = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-fecha', '-id']

    def __str__(self):
        return f"Pedido #{self.pedido_id} {self.producto.nombre}: {self.evento} {self.unidades} un"


class MovimientoCongelado(models.Model):
    """Registro de stock pasado de inventario a congelado (o de vuelta). El
    movimiento real lo hace mover_stock_congelado (utils.py) sobre los lotes."""
    DIRECCIONES = [
        ("congelar", "Inventario -> Congelado"),
        ("descongelar", "Congelado -> Inventario"),
    ]
    producto = models.ForeignKey(Producto, on_delete=models.CASCADE, related_name="movimientos_congelado")
    direccion = models.CharField(max_length=12, choices=DIRECCIONES)
    cantidad_unidades = models.IntegerField()
    cantidad_kilos = models.DecimalField(max_digits=10, decimal_places=2)
    razon = models.TextField(blank=True, default='')
    usuario = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True)
    fecha = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-fecha', '-id']

    def __str__(self):
        return f"{self.get_direccion_display()} {self.producto.nombre}: {self.cantidad_unidades} un / {self.cantidad_kilos} kg"


class NotaCredito(models.Model):
    """Nota de crédito del proveedor sobre una factura de compra (devolución,
    diferencia de precio o de peso). Es solo financiera: rebaja lo que se le
    debe al proveedor y el crédito fiscal de IVA del mes; no mueve stock."""
    factura = models.ForeignKey(Factura, on_delete=models.CASCADE, related_name="notas_credito")
    numero = models.CharField(max_length=50)
    fecha = models.DateField()
    neto = models.DecimalField(max_digits=12, decimal_places=2)
    iva = models.DecimalField(max_digits=12, decimal_places=2)
    total = models.DecimalField(max_digits=12, decimal_places=2)
    motivo = models.CharField(max_length=255, blank=True, default='')
    foto = models.FileField(upload_to="notas_credito/", blank=True, null=True)
    creada = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-fecha', '-id']
        unique_together = ('factura', 'numero')

    def __str__(self):
        return f"NC {self.numero} (factura {self.factura_id})"


class PerfilUsuario(models.Model):
    """Datos propios de cada usuario (con o sin perfil de vendedor) para su flyer."""
    user = models.OneToOneField(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name='perfil')
    telefono = models.CharField(max_length=30, blank=True, default='')
    foto1 = models.ImageField(upload_to="flyer/", blank=True, null=True)
    foto2 = models.ImageField(upload_to="flyer/", blank=True, null=True)
    logo = models.ImageField(upload_to="flyer/", blank=True, null=True)
    mensaje_whatsapp = models.TextField(blank=True, default='')

    def __str__(self):
        return f"Perfil de {self.user}"


class Cartola(models.Model):
    """Un archivo de cartola bancaria subido. Los movimientos se deduplican por
    huella, así que subir dos cartolas que se traslapan no duplica nada."""
    nombre_archivo = models.CharField(max_length=255)
    banco = models.CharField(max_length=100, blank=True, default='')
    subida = models.DateTimeField(auto_now_add=True)
    usuario = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True)
    movimientos_nuevos = models.IntegerField(default=0)
    movimientos_duplicados = models.IntegerField(default=0)
    metodo = models.CharField(max_length=20, default='planilla')  # planilla | ia

    class Meta:
        ordering = ['-subida']


CATEGORIAS_MOVIMIENTO = [
    ("sin_clasificar", "Sin clasificar"),
    ("venta", "Pago de cliente"),
    ("proveedor", "Pago a proveedor"),
    ("gasto", "Gasto"),
    ("impuesto", "Impuestos (IVA/PPM)"),
    ("sueldo", "Sueldos / retiros"),
    ("traspaso", "Traspaso entre cuentas"),
    ("otro", "Otro"),
]


class MovimientoBancario(models.Model):
    cartola = models.ForeignKey(Cartola, on_delete=models.SET_NULL, null=True, blank=True, related_name='movimientos')
    fecha = models.DateField()
    descripcion = models.CharField(max_length=255)
    # Positivo = abono (entra plata), negativo = cargo (sale plata).
    monto = models.DecimalField(max_digits=14, decimal_places=2)
    saldo = models.DecimalField(max_digits=14, decimal_places=2, null=True, blank=True)
    documento = models.CharField(max_length=60, blank=True, default='')
    huella = models.CharField(max_length=64, unique=True)
    categoria = models.CharField(max_length=20, choices=CATEGORIAS_MOVIMIENTO, default="sin_clasificar")
    comentario = models.TextField(blank=True, default='')
    creado = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-fecha', '-id']

    def monto_asignado(self):
        return self.asignaciones.aggregate(t=models.Sum('monto'))['t'] or 0


class AsignacionMovimiento(models.Model):
    """Parte (o todo) de un movimiento bancario asociado a un pedido (cobro) o a
    una factura de compra (pago a proveedor)."""
    movimiento = models.ForeignKey(MovimientoBancario, on_delete=models.CASCADE, related_name='asignaciones')
    pedido = models.ForeignKey(Pedido, on_delete=models.CASCADE, null=True, blank=True, related_name='asignaciones_banco')
    factura = models.ForeignKey(Factura, on_delete=models.CASCADE, null=True, blank=True, related_name='asignaciones_banco')
    monto = models.DecimalField(max_digits=14, decimal_places=2)
    creado = models.DateTimeField(auto_now_add=True)


CATEGORIAS_GASTO = [
    ("arriendo", "Arriendo"),
    ("servicios", "Luz, agua, gas, internet"),
    ("transporte", "Transporte / combustible"),
    ("insumos", "Insumos y envases"),
    ("sueldos", "Sueldos y honorarios"),
    ("marketing", "Publicidad"),
    ("software", "Dominio, hosting y software"),
    ("comisiones", "Comisiones bancarias"),
    ("contador", "Contador / trámites"),
    ("otro", "Otro"),
]


class Gasto(models.Model):
    """Gasto de la empresa que no es mercadería (eso va en Factura). Si viene con
    factura, su IVA es crédito fiscal."""
    fecha = models.DateField()
    descripcion = models.CharField(max_length=255)
    categoria = models.CharField(max_length=20, choices=CATEGORIAS_GASTO, default="otro")
    neto = models.DecimalField(max_digits=12, decimal_places=2)
    iva = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    total = models.DecimalField(max_digits=12, decimal_places=2)
    con_factura = models.BooleanField(default=False)
    proveedor = models.CharField(max_length=150, blank=True, default='')
    numero_documento = models.CharField(max_length=40, blank=True, default='')
    movimiento = models.ForeignKey(MovimientoBancario, on_delete=models.SET_NULL, null=True, blank=True, related_name='gastos')
    comentario = models.TextField(blank=True, default='')
    # Como las facturas de compra: mes del F29 (vacío = el de su fecha), si no es de la empresa
    # y si ya se declaró en el cierre de mes. Solo aplica a gastos con factura.
    mes_f29 = models.CharField(max_length=7, blank=True, default='', verbose_name="Mes de declaración F29")
    excluir_f29 = models.BooleanField(default=False, verbose_name="No considerar en el F29")
    declarada = models.BooleanField(default=False, verbose_name="Declarado en el F29")
    creado = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-fecha', '-id']


CATEGORIAS_CAJA = [
    ("saldo_inicial", "Saldo inicial"),
    ("aporte", "Aporte de socios"),
    ("retiro", "Retiro"),
    ("venta", "Venta / cobro"),
    ("gasto", "Gasto"),
    ("traspaso", "Traspaso"),
    ("impuesto", "Impuestos"),
    ("ajuste", "Ajuste de cierre"),
    ("otro", "Otro"),
]


class MovimientoCaja(models.Model):
    """Entrada o salida manual del libro de caja (saldo inicial, aportes,
    retiros...). Los cobros de pedidos y pagos de facturas NO se copian aquí:
    el libro los lee de Cobro y PagoFactura (ver libro_caja.py)."""
    TIPOS = [("entrada", "Entrada"), ("salida", "Salida")]
    fecha = models.DateField()
    tipo = models.CharField(max_length=10, choices=TIPOS)
    monto = models.DecimalField(max_digits=14, decimal_places=2)  # siempre positivo
    descripcion = models.CharField(max_length=255)
    categoria = models.CharField(max_length=20, choices=CATEGORIAS_CAJA, default="otro")
    comentario = models.TextField(blank=True, default='')
    usuario = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    creado = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['fecha', 'id']


class ComentarioCaja(models.Model):
    """Comentario sobre una línea del libro de caja. `clave` es la de la línea
    (cobro-12, pago-5, manual-3), así sirve también para los movimientos que
    el libro lee de Cobro y PagoFactura."""
    clave = models.CharField(max_length=40, db_index=True)
    texto = models.TextField()
    usuario = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    creado = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['creado', 'id']


class DescarteCaja(models.Model):
    """Línea del libro de caja que no se considera (p. ej. plata que llegó a
    otra cuenta). No borra el cobro ni el pago: solo lo saca del libro y se
    puede restaurar. `clave` es la de la línea (cobro-12, pago-5, manual-3)."""
    clave = models.CharField(max_length=40, unique=True)
    motivo = models.CharField(max_length=255, blank=True, default='')
    usuario = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    creado = models.DateTimeField(auto_now_add=True)


class CierreCaja(models.Model):
    """Arqueo del libro de caja a una fecha: lo que dice el sistema contra el
    saldo real (banco o efectivo contado). Bloquea los movimientos manuales
    hasta esa fecha; la diferencia se puede registrar como ajuste."""
    fecha = models.DateField(unique=True)
    receptor = models.CharField(max_length=10, default='todos')  # todos | empresa
    saldo_sistema = models.DecimalField(max_digits=14, decimal_places=2)
    saldo_real = models.DecimalField(max_digits=14, decimal_places=2)
    # Saldo del libro al cerrar: el real si se ajustó la diferencia, si no el del sistema.
    saldo_cerrado = models.DecimalField(max_digits=14, decimal_places=2)
    ajuste = models.OneToOneField('MovimientoCaja', on_delete=models.SET_NULL, null=True, blank=True, related_name='cierre')
    comentario = models.TextField(blank=True, default='')
    usuario = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    creado = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-fecha']


class ConfiguracionContable(models.Model):
    """Fila única (pk=1) con las tasas usadas en las estimaciones."""
    tasa_impuesto_renta = models.DecimalField(max_digits=5, decimal_places=2, default=25,
                                              help_text="Impuesto de primera categoría, %")
    tasa_ppm = models.DecimalField(max_digits=5, decimal_places=3, default=0.25,
                                   help_text="Pago provisional mensual sobre ingresos netos, %")
    tasa_iva = models.DecimalField(max_digits=5, decimal_places=2, default=19, help_text="IVA, %")
    tasa_anticipo_carne = models.DecimalField(max_digits=5, decimal_places=2, default=5,
                                              help_text="Anticipo de IVA que cobran los proveedores de carne, % del neto")
    # A quién se le asignan por defecto los cobros nuevos. Hoy los recibe el
    # vendedor; al abrir la cuenta de la empresa basta con cambiarlo aquí.
    receptor_cobro = models.CharField(max_length=10, choices=[("vendedor", "Vendedor"), ("empresa", "Cuenta de la empresa")],
                                      default="vendedor")
    rut_empresa = models.CharField(max_length=15, blank=True, default='')
    inicio_actividades = models.DateField(null=True, blank=True)
    regimen = models.CharField(max_length=100, blank=True, default='')
    # Punto de partida del libro de caja: lo anterior a esta fecha no se considera.
    inicio_libro_caja = models.DateField(null=True, blank=True)
    # Datos del emisor que van en cada DTE (emisión directa al SII).
    razon_social = models.CharField(max_length=100, blank=True, default='')
    giro = models.CharField(max_length=80, blank=True, default='')
    direccion = models.CharField(max_length=70, blank=True, default='')
    comuna = models.CharField(max_length=20, blank=True, default='')
    # Resolución que autoriza a emitir: en certificación, la fecha de postulación y número 0.
    sii_fecha_resolucion = models.DateField(null=True, blank=True)
    sii_numero_resolucion = models.IntegerField(default=0)

    @classmethod
    def actual(cls):
        obj, _ = cls.objects.get_or_create(pk=1)
        return obj




class ConteoInventario(models.Model):
    """Una cuadratura de inventario: el usuario cuenta lo que hay y se compara con el sistema."""
    fecha = models.DateTimeField(default=timezone.now)
    usuario = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="conteos_inventario"
    )
    notas = models.CharField(max_length=255, blank=True, default="")
    ubicacion = models.CharField(max_length=80, blank=True, default="")

    class Meta:
        ordering = ["-fecha", "-id"]

    def __str__(self):
        return f"Conteo #{self.id} ({self.fecha:%Y-%m-%d})"


class DetalleConteo(models.Model):
    """Lo que el sistema decia vs. lo contado, por producto. Kilos/unidades en None = no se conto."""
    conteo = models.ForeignKey(ConteoInventario, on_delete=models.CASCADE, related_name="detalles")
    producto = models.ForeignKey(Producto, on_delete=models.CASCADE, related_name="conteos")
    sistema_kilos = models.DecimalField(max_digits=10, decimal_places=2, default=0)
    sistema_unidades = models.IntegerField(default=0)
    contado_kilos = models.DecimalField(max_digits=10, decimal_places=2, null=True, blank=True)
    contado_unidades = models.IntegerField(null=True, blank=True)
    diferencia_kilos = models.DecimalField(max_digits=10, decimal_places=2, default=0)
    diferencia_unidades = models.IntegerField(default=0)
    ajuste = models.ForeignKey(AjusteInventario, on_delete=models.SET_NULL, null=True, blank=True, related_name="+")


class Periodo(models.Model):
    """Corte contable: separa lo pagado y lo por pagar anterior a la formalización
    de lo nuevo. Un período sin fecha_fin es el vigente; abrir uno nuevo cierra el anterior."""
    nombre = models.CharField(max_length=100)
    fecha_inicio = models.DateField()
    fecha_fin = models.DateField(null=True, blank=True)
    creado = models.DateTimeField(auto_now_add=True)

    def __str__(self):
        return self.nombre

    class Meta:
        ordering = ['-fecha_inicio', '-id']


MEDIOS_PAGO = [
    ("transferencia", "Transferencia"),
    ("efectivo", "Efectivo"),
    ("tarjeta", "Tarjeta"),
    ("otro", "Otro"),
]
RECEPTORES_COBRO = [("vendedor", "Vendedor"), ("empresa", "Cuenta de la empresa"), ("agrotrader", "AgroTrader")]


class Cobro(models.Model):
    """Plata efectivamente recibida por un pedido. Un pedido puede tener varios
    (pagos parciales). Al marcar un pedido Pagado se registra solo un cobro
    automático por lo que falte (ver cobros.py), que queda "por confirmar"
    hasta que alguien revise su fecha y medio de pago."""
    pedido = models.ForeignKey(Pedido, on_delete=models.CASCADE, related_name="cobros")
    fecha = models.DateField()
    monto = models.DecimalField(max_digits=12, decimal_places=2)
    medio = models.CharField(max_length=15, choices=MEDIOS_PAGO, default="transferencia")
    receptor = models.CharField(max_length=10, choices=RECEPTORES_COBRO, default="vendedor")
    # Quién recibió la plata cuando receptor = vendedor.
    vendedor = models.ForeignKey(Vendedor, on_delete=models.SET_NULL, null=True, blank=True, related_name="cobros")
    # Si el cobro viene de conciliar la cartola: al quitar la asociación se borra.
    asignacion = models.OneToOneField(AsignacionMovimiento, on_delete=models.CASCADE, null=True, blank=True,
                                      related_name="cobro")
    comprobante = models.FileField(upload_to="cobros/", blank=True, null=True)
    comentario = models.TextField(blank=True, default='')
    # Creado al marcar el pedido Pagado: se ajusta o se borra solo si el pedido
    # cambia, hasta que alguien lo confirma (al editarlo deja de ser automático).
    automatico = models.BooleanField(default=False)
    usuario = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    creado = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['fecha', 'id']


TIPOS_DTE = [
    (33, "Factura electrónica"),
    (34, "Factura exenta"),
    (39, "Boleta electrónica"),
    (41, "Boleta exenta"),
    (46, "Factura de compra"),
    (56, "Nota de débito"),
    (61, "Nota de crédito"),
]


class ImportacionSII(models.Model):
    """Un archivo del Registro de Compras y Ventas (RCV) descargado de sii.cl."""
    nombre_archivo = models.CharField(max_length=255)
    tipo = models.CharField(max_length=10, choices=[("ventas", "Ventas"), ("compras", "Compras"), ("resumen", "Resumen")])
    mes = models.CharField(max_length=7, blank=True, default='')  # YYYY-MM
    filas = models.IntegerField(default=0)
    nuevos = models.IntegerField(default=0)
    actualizados = models.IntegerField(default=0)
    # Lo que no se guarda como documento: resumen de boletas, cruce de compras.
    resultado = models.JSONField(default=dict, blank=True)
    sha256 = models.CharField(max_length=64, blank=True, default='')
    estado_registro = models.CharField(max_length=20, blank=True, default='')
    datos_actualizados_al = models.DateField(null=True, blank=True)
    encabezados = models.JSONField(default=list, blank=True)
    usuario = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    subida = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-subida']


class DocumentoTributario(models.Model):
    """Boleta, factura o nota emitida de verdad (en el SII). Se registra a mano o
    viene del RCV. Que el pedido diga Boleta/Factura es lo que *corresponde*;
    esto es lo que *se emitió*. La fecha es la real de emisión."""
    tipo = models.IntegerField(choices=TIPOS_DTE)
    folio = models.BigIntegerField()
    fecha_emision = models.DateField()
    pedido = models.ForeignKey(Pedido, on_delete=models.SET_NULL, null=True, blank=True, related_name="documentos")
    operacion = models.CharField(max_length=7, choices=[('ventas', 'Ventas'), ('compras', 'Compras')], default='ventas')
    rut_emisor = models.CharField(max_length=15, blank=True, default='')
    periodo_tributario = models.CharField(max_length=7, blank=True, default='', db_index=True)
    factura = models.ForeignKey(Factura, on_delete=models.SET_NULL, null=True, blank=True, related_name='documentos_sii')
    gasto = models.ForeignKey(Gasto, on_delete=models.SET_NULL, null=True, blank=True, related_name='documentos_sii')
    nota_compra = models.ForeignKey(NotaCredito, on_delete=models.SET_NULL, null=True, blank=True, related_name='documentos_sii')
    anticipo = models.DecimalField(max_digits=14, decimal_places=2, default=0)
    otros_impuestos = models.DecimalField(max_digits=14, decimal_places=2, default=0)
    iva_no_recuperable = models.DecimalField(max_digits=14, decimal_places=2, default=0)
    iva_uso_comun = models.DecimalField(max_digits=14, decimal_places=2, default=0)
    credito_validado = models.BooleanField(default=False)
    anticipo_validado = models.BooleanField(default=False)
    estado_conciliacion = models.CharField(max_length=20, default='sin_coincidencia')
    conciliado_por = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name='+')
    conciliado_el = models.DateTimeField(null=True, blank=True)
    justificacion = models.TextField(blank=True, default='')
    datos_originales = models.JSONField(default=dict, blank=True)
    actualizado = models.DateTimeField(auto_now=True)
    rut_receptor = models.CharField(max_length=15, blank=True, default='')
    razon_social = models.CharField(max_length=150, blank=True, default='')
    exento = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    neto = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    iva = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    total = models.DecimalField(max_digits=12, decimal_places=2)
    origen = models.CharField(max_length=12, choices=[("manual", "Manual"), ("sii", "Registro SII"),
                                                      ("openfactura", "Emitida desde la app"),
                                                      ("sii_directo", "Emitida directo al SII")], default="manual")
    # Documentos emitidos en el ambiente de pruebas de OpenFactura: no tienen
    # efecto tributario y no cuentan para el estado del pedido ni el IVA.
    ambiente = models.CharField(max_length=10, choices=[("produccion", "Producción"), ("pruebas", "Pruebas")],
                                default="produccion")
    token = models.CharField(max_length=100, blank=True, default='')
    estado_sii = models.CharField(max_length=40, blank=True, default='')
    # Emisión directa: el DTE firmado tal como se envía (se reenvía si falla) y el track ID del envío.
    xml = models.TextField(blank=True, default='')
    track_id = models.CharField(max_length=30, blank=True, default='')
    pdf = models.FileField(upload_to="dte/", blank=True, null=True)
    importacion = models.ForeignKey(ImportacionSII, on_delete=models.SET_NULL, null=True, blank=True, related_name="documentos")
    # Una boleta puede cubrir varios pedidos: 'pedido' es el principal y estos los demás.
    pedidos_adicionales = models.ManyToManyField(Pedido, blank=True, related_name="documentos_compartidos")
    comentario = models.TextField(blank=True, default='')
    usuario = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    creado = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-fecha_emision', '-folio']
        constraints = [
            models.UniqueConstraint(fields=['tipo', 'folio', 'rut_emisor', 'rut_receptor', 'ambiente'], name='documento_identidad_tributaria_unica'),
            models.CheckConstraint(condition=(models.Q(pedido__isnull=True) | models.Q(factura__isnull=True, gasto__isnull=True, nota_compra__isnull=True)) & (models.Q(factura__isnull=True) | models.Q(gasto__isnull=True, nota_compra__isnull=True)) & (models.Q(gasto__isnull=True) | models.Q(nota_compra__isnull=True)), name='documento_un_solo_vinculo'),
        ]

    @property
    def es_nota_credito(self):
        return self.tipo == 61

    def pedidos_cubiertos(self):
        """Pedido principal y adicionales que cubre el documento."""
        adicionales = list(self.pedidos_adicionales.all()) if self.pk else []
        return ([self.pedido] if self.pedido else []) + adicionales

    def total_pedidos(self):
        return sum((p.total for p in self.pedidos_cubiertos()), Decimal('0'))


class HistorialConciliacion(models.Model):
    documento = models.ForeignKey(DocumentoTributario, on_delete=models.PROTECT, related_name='historial_conciliacion')
    accion = models.CharField(max_length=30)
    antes = models.JSONField(default=dict)
    despues = models.JSONField(default=dict)
    usuario = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, related_name='+')
    fecha = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-fecha', '-id']


class CierreTributario(models.Model):
    """Parámetros verificables por mes y copia de lo efectivamente declarado."""
    mes = models.CharField(max_length=7, unique=True)
    tasa_ppm = models.DecimalField(max_digits=7, decimal_places=4, null=True, blank=True)
    base_ppm = models.DecimalField(max_digits=14, decimal_places=2, null=True, blank=True)
    ppm_informado_sii = models.DecimalField(max_digits=14, decimal_places=2, null=True, blank=True)
    remanente_anterior = models.DecimalField(max_digits=14, decimal_places=2, null=True, blank=True)
    remanente_anticipo_anterior = models.DecimalField(max_digits=14, decimal_places=2, null=True, blank=True)
    otros_impuestos = models.DecimalField(max_digits=14, decimal_places=2, default=0)
    retenciones = models.DecimalField(max_digits=14, decimal_places=2, default=0)
    fundamento = models.TextField(blank=True, default='')
    declarado = models.JSONField(default=dict, blank=True)
    historial = models.JSONField(default=list, blank=True)
    actualizado = models.DateTimeField(auto_now=True)


class ArchivoGuardado(models.Model):
    """Contenido de los archivos subidos (fotos, comprobantes, PDFs). Se guardan en
    la base de datos porque el disco del contenedor en Railway se borra en cada
    deploy. Lo usa core.storage.BaseDatosStorage."""
    nombre = models.CharField(max_length=255, unique=True)
    contenido = models.BinaryField()
    tipo = models.CharField(max_length=100, blank=True, default='')
    tamano = models.PositiveIntegerField(default=0)
    creado = models.DateTimeField(auto_now_add=True)

    def __str__(self):
        return self.nombre


class CAF(models.Model):
    """Código de Autorización de Folios del SII: un rango de folios para un tipo
    de documento, con la llave privada que timbra cada uno. El XML (que trae la
    llave) se guarda cifrado; ver core/sii_dte/caf.py."""
    tipo = models.IntegerField(choices=TIPOS_DTE)
    ambiente = models.CharField(max_length=13, choices=[("certificacion", "Certificación"), ("produccion", "Producción")])
    rut_emisor = models.CharField(max_length=15)
    desde = models.BigIntegerField()
    hasta = models.BigIntegerField()
    siguiente = models.BigIntegerField()
    fecha_autorizacion = models.DateField()
    xml_cifrado = models.TextField()
    usuario = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name='+')
    creado = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['tipo', 'desde']
        constraints = [models.UniqueConstraint(fields=['tipo', 'ambiente', 'rut_emisor', 'desde'], name='caf_rango_unico')]

    @property
    def disponibles(self):
        return max(self.hasta - self.siguiente + 1, 0)

    def __str__(self):
        return f"CAF {self.tipo} {self.desde}-{self.hasta} ({self.ambiente})"


class TokenMCP(models.Model):
    """Llave de acceso de un asistente (Claude, ChatGPT...) al servidor MCP de
    solo lectura (core/mcp_server.py). Ve lo mismo que su usuario: un admin ve
    todo; un vendedor, solo sus clientes y pedidos. Se guarda solo el hash: el
    token completo se muestra una vez, al crearlo (manage.py token_mcp crear)."""
    nombre = models.CharField(max_length=100, help_text="Para qué es, p. ej. 'Claude de Benjamín'")
    usuario = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name='tokens_mcp')
    prefijo = models.CharField(max_length=12)
    huella = models.CharField(max_length=64, unique=True)
    activo = models.BooleanField(default=True)
    expira = models.DateTimeField(null=True, blank=True)
    ultimo_uso = models.DateTimeField(null=True, blank=True)
    creado = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-creado']

    def __str__(self):
        return f"{self.nombre} ({self.prefijo}…, {self.usuario})"


class RegistroMCP(models.Model):
    """Auditoría de cada herramienta que un asistente llamó por MCP. También
    sirve para el límite de llamadas por minuto (funciona con varios workers)."""
    token = models.ForeignKey(TokenMCP, on_delete=models.CASCADE, related_name='registros')
    herramienta = models.CharField(max_length=60)
    argumentos = models.JSONField(default=dict, blank=True)
    ok = models.BooleanField(default=True)
    error = models.CharField(max_length=255, blank=True, default='')
    duracion_ms = models.PositiveIntegerField(default=0)
    fecha = models.DateTimeField(auto_now_add=True, db_index=True)

    class Meta:
        ordering = ['-fecha', '-id']
