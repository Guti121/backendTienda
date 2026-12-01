from decimal import Decimal

from django.core.validators import MaxValueValidator, MinValueValidator
from django.db import models

from apps.myStore.models import BaseModel


class PedidoModel(BaseModel):
    """Pedido creado por un cliente anónimo desde el catálogo público y pagado
    con la cuenta de Mercado Pago de la propia tienda.

    `creado_por` (de `BaseModel`, FK obligatoria) se asigna como
    `tienda.creator_user` — un "actor de sistema" para dejar el pedido
    auditado igual que cualquier otro registro, sin que signifique que ese
    usuario hizo la acción de verdad.
    """
    ESTADO_CHOICES = [
        ("pendiente", "Pendiente"),
        ("pagado", "Pagado"),
        ("fallido", "Fallido"),
        ("cancelado", "Cancelado"),
    ]
    # Sigue significando "¿se cobró de verdad?" para los tres orígenes: un
    # pedido contra entrega se queda en "pendiente" durante todo su
    # seguimiento (ver estado_entrega) y solo pasa a "pagado" cuando se
    # marca "Entregado" — ahí sí se recibió la plata de verdad. Un pedido
    # por WhatsApp pasa a "pagado" antes, en "Empaquetando" (ver
    # PedidoWhatsappEmpaquetarView): ahí el pago ya se coordinó por chat,
    # no se cobra en la puerta como en contra entrega.
    estado = models.CharField(max_length=12, choices=ESTADO_CHOICES, default="pendiente")

    ORIGEN_CHOICES = [
        ("online", "Pago en línea"),
        ("contra_entrega", "Contra entrega"),
        ("whatsapp", "Pedido por WhatsApp"),
    ]
    origen = models.CharField(max_length=20, choices=ORIGEN_CHOICES, default="online")

    # Seguimiento operativo de un pedido contra entrega (null para "online",
    # que no tiene este concepto — ahí lo único que importa es `estado`).
    ESTADO_ENTREGA_CHOICES = [
        ("pendiente", "Pendiente de contactar"),
        ("hablando", "Hablando con cliente"),
        ("empaquetando", "Empaquetando"),
        ("despachado", "Despachado"),
        ("entregado", "Entregado"),
    ]
    estado_entrega = models.CharField(
        max_length=20, choices=ESTADO_ENTREGA_CHOICES, null=True, blank=True)

    TRANSPORTADORA_CHOICES = [
        ("interrapidisimo", "Interrápidísimo"),
        ("servientrega", "Servientrega"),
        ("envia", "Envía"),
        ("domicilio", "Domicilio"),
        ("intermunicipal", "Intermunicipal"),
    ]
    transportadora = models.CharField(max_length=20, choices=TRANSPORTADORA_CHOICES, blank=True, default="")
    numero_guia = models.CharField(max_length=50, blank=True, default="")

    cliente_nombre = models.CharField(max_length=150)
    cliente_telefono = models.CharField(max_length=20)
    cliente_email = models.EmailField(blank=True, default="")
    cliente_direccion = models.CharField(max_length=255, blank=True, default="")
    cliente_ciudad = models.CharField(max_length=100, blank=True, default="")

    subtotal = models.DecimalField(max_digits=10, decimal_places=0)
    total = models.DecimalField(max_digits=10, decimal_places=0)

    # Generada por nosotros al crear el pedido; es lo que mandamos a Mercado
    # Pago como `external_reference` y lo que vuelve en su notification_url
    # (?referencia=...) para encontrar el pedido desde el webhook.
    referencia_pago = models.CharField(max_length=64, unique=True, db_index=True)
    mercadopago_payment_id = models.CharField(max_length=64, blank=True, default="", db_index=True)
    mercadopago_respuesta_raw = models.JSONField(blank=True, null=True)  # último GET /v1/payments/{id}

    # Pagó pero ya no había stock suficiente al momento de confirmar (se
    # vendió por otro canal mientras el pago estaba en curso): requiere que
    # el staff lo resuelva a mano (posible reembolso manual en Mercado Pago).
    requiere_revision_stock = models.BooleanField(default=False)

    pagado_en = models.DateTimeField(null=True, blank=True)

    # Se llena al confirmarse el pago (ver crear_factura_desde_pedido en
    # apps/pagos/api/views.py), con la misma lógica de venta presencial —
    # así el pedido se ve igual que una venta en "Ver facturas" e Inventario.
    # OneToOne además de la guarda por `estado`: nunca dos pedidos con la
    # misma factura.
    factura = models.OneToOneField(
        "shoppingcart.Factura", null=True, blank=True,
        on_delete=models.SET_NULL, related_name="pedido",
    )

    class Meta:
        indexes = [models.Index(fields=['tienda', 'estado', 'creado_en'])]

    def __str__(self):
        return f"Pedido {self.id} ({self.estado})"


class MercadoPagoCuenta(BaseModel):
    """Estado de la conexión de Mercado Pago de una tienda. Separado de
    `Company` a propósito: agrupa en un solo lugar las 7 piezas de estado
    que trae OAuth (tokens, expiración, identidad del vendedor, modo) en vez
    de seguir agregando campos sueltos a un modelo ya grande.

    `mp_metodo_conexion`: 'oauth' (conectado por el flujo nuevo) o 'manual'
    (pegó su propio access_token a mano, flujo viejo que se mantiene como
    respaldo). Vacío + `tienda.acepta_pago_online=False` = desconectada
    (nunca se conectó, o se desconectó porque falló una renovación).
    """
    MANUAL = "manual"
    OAUTH = "oauth"
    METODO_CHOICES = [(OAUTH, "OAuth"), (MANUAL, "Manual")]

    tienda = models.OneToOneField(
        "myStore.Company", related_name="mercadopago_cuenta", on_delete=models.CASCADE)
    mp_access_token_cifrado = models.BinaryField(blank=True, null=True)
    mp_refresh_token_cifrado = models.BinaryField(blank=True, null=True)
    mp_token_expira_en = models.DateTimeField(null=True, blank=True)
    mp_user_id = models.CharField(max_length=32, blank=True, default="")
    mp_public_key = models.CharField(max_length=255, blank=True, default="")
    # None = desconocido (token manual nunca usado todavía); True/False una
    # vez que se sabe de verdad (OAuth lo trae en la respuesta del token).
    mp_live_mode = models.BooleanField(null=True, blank=True)
    mp_conectado_en = models.DateTimeField(null=True, blank=True)
    mp_metodo_conexion = models.CharField(
        max_length=10, choices=METODO_CHOICES, blank=True, default="")

    def __str__(self):
        return f"MercadoPagoCuenta({self.tienda_id}, {self.mp_metodo_conexion or 'desconectada'})"


class PedidoDetalleModel(BaseModel):
    pedido = models.ForeignKey(
        "pagos.PedidoModel", related_name="detalles", on_delete=models.CASCADE)
    producto = models.ForeignKey(
        "colletion.ProductModel", on_delete=models.SET_NULL, null=True, blank=True)
    nombre_producto = models.CharField(max_length=255)
    # Snapshot de ProductModel.numero_producto al crear la línea (ver
    # _crear_pedido_con_detalles en apps/pagos/api/views.py) — mismo
    # criterio que nombre_producto/talla_nombre: se congela para que el
    # pedido se siga viendo bien si el producto cambia o se borra después.
    numero_producto = models.CharField(max_length=5, blank=True, default="")
    talla = models.ForeignKey(
        "colletion.TallaModel", on_delete=models.SET_NULL, null=True, blank=True)
    talla_nombre = models.CharField(max_length=20, blank=True, default="")
    cantidad = models.PositiveIntegerField()
    # Precio unitario recalculado en el servidor (ya con descuento aplicado),
    # nunca el que mande el cliente.
    valor_und = models.DecimalField(max_digits=10, decimal_places=0)
    descuento_porcentaje = models.DecimalField(
        max_digits=5, decimal_places=2, default=Decimal("0"),
        validators=[MinValueValidator(0), MaxValueValidator(100)],
    )
    subtotal = models.DecimalField(max_digits=10, decimal_places=0)

    class Meta:
        indexes = [models.Index(fields=['tienda', 'creado_en'])]

    def __str__(self):
        return f"{self.cantidad} x {self.nombre_producto} (pedido {self.pedido_id})"
