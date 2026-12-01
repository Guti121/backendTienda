import re

from rest_framework import serializers

from apps.colletion.api.serializers.serializer import _abs_media

from ..models import PedidoDetalleModel, PedidoModel

# Celular colombiano: 10 dígitos empezando en 3, con o sin el prefijo de
# país (57/+57). Se normaliza siempre al formato de 10 dígitos sin prefijo,
# que es como ya se guardan los teléfonos existentes en el sistema.
_TELEFONO_CO_RE = re.compile(r"^3\d{9}$")


class PedidoDetalleCreateSerializer(serializers.Serializer):
    # Solo ids + cantidad: el precio SIEMPRE se recalcula en el servidor desde
    # el producto real, nunca se confía en lo que mande el cliente.
    producto = serializers.IntegerField()
    talla = serializers.IntegerField(required=False, allow_null=True)
    cantidad = serializers.IntegerField(min_value=1)


class PedidoCreateSerializer(serializers.Serializer):
    cliente_nombre = serializers.CharField(max_length=150)
    cliente_telefono = serializers.CharField(max_length=20)
    cliente_email = serializers.EmailField()
    cliente_direccion = serializers.CharField(max_length=255, required=False, allow_blank=True, default="")
    cliente_ciudad = serializers.CharField(max_length=100, required=False, allow_blank=True, default="")
    detalles = PedidoDetalleCreateSerializer(many=True)

    def validate_cliente_telefono(self, value):
        digitos = re.sub(r"\D", "", value)
        if digitos.startswith("57") and len(digitos) == 12:
            digitos = digitos[2:]
        if not _TELEFONO_CO_RE.match(digitos):
            raise serializers.ValidationError(
                "Ingresa un celular colombiano válido (ej. 3001234567)."
            )
        return digitos

    def validate_detalles(self, value):
        if not value:
            raise serializers.ValidationError("El carrito está vacío.")
        return value


class PedidoContraEntregaCreateSerializer(PedidoCreateSerializer):
    """Mismos campos que el pedido en línea — el formulario del carrito es
    uno solo para los dos métodos de pago (ver cart-view.tsx)."""
    pass


class PedidoDetalleSerializer(serializers.ModelSerializer):
    producto_imagen = serializers.SerializerMethodField()

    class Meta:
        model = PedidoDetalleModel
        fields = ['id', 'nombre_producto', 'numero_producto', 'talla_nombre', 'cantidad',
                  'valor_und', 'descuento_porcentaje', 'subtotal', 'producto_imagen']

    def get_producto_imagen(self, obj):
        # producto es SET_NULL — puede haberse borrado del catálogo desde
        # que se hizo el pedido.
        if not obj.producto_id:
            return None
        principal = next((img for img in obj.producto.imagenes.all() if img.principal), None)
        return _abs_media(self, principal.imagen.url) if principal else None


class PedidoListSerializer(serializers.ModelSerializer):
    # El pedido en sí sigue "pagado" (el cliente sí pagó) — lo que cambia es
    # la factura, que queda anulada al reembolsar sin entregar nada (ver
    # PedidoResolverStockView). Expuesto acá para que la lista de Pedidos lo
    # muestre sin tener que entrar al detalle de la factura.
    factura_anulada = serializers.BooleanField(source='factura.anulada', default=False, read_only=True)

    class Meta:
        model = PedidoModel
        fields = ['id', 'estado', 'cliente_nombre', 'cliente_telefono',
                  'total', 'requiere_revision_stock', 'creado_en', 'pagado_en',
                  'factura', 'factura_anulada']


class PedidoDetailSerializer(serializers.ModelSerializer):
    detalles = PedidoDetalleSerializer(many=True, read_only=True)
    factura_anulada = serializers.BooleanField(source='factura.anulada', default=False, read_only=True)

    class Meta:
        model = PedidoModel
        fields = ['id', 'estado', 'cliente_nombre', 'cliente_telefono',
                  'cliente_email', 'cliente_direccion', 'subtotal', 'total',
                  'requiere_revision_stock', 'creado_en', 'pagado_en', 'detalles',
                  'factura', 'factura_anulada']


# ---------------------------------------------------------------- Contra entrega

class PedidoContraEntregaListSerializer(serializers.ModelSerializer):
    class Meta:
        model = PedidoModel
        fields = ['id', 'cliente_nombre', 'cliente_telefono', 'cliente_direccion',
                  'cliente_ciudad', 'total', 'estado_entrega', 'transportadora',
                  'numero_guia', 'referencia_pago', 'creado_en']


class PedidoTableroSerializer(PedidoContraEntregaListSerializer):
    # El tablero junta los 3 orígenes — a diferencia de las listas de un
    # solo origen, acá sí hace falta decir de cuál es cada fila.
    class Meta(PedidoContraEntregaListSerializer.Meta):
        fields = PedidoContraEntregaListSerializer.Meta.fields + ['origen']


class _DetalleEditSerializer(serializers.Serializer):
    id = serializers.IntegerField()
    cantidad = serializers.IntegerField(min_value=0)


class PedidoContraEntregaEditarDetallesSerializer(serializers.Serializer):
    """Body de PATCH /pagos/<pk>/contra-entrega/ y
    /pagos/contra-entrega/estado/<referencia>/ — el front manda SIEMPRE el
    estado completo de todas las líneas vigentes (no un diff parcial),
    `cantidad: 0` quita esa línea."""
    detalles = _DetalleEditSerializer(many=True)

    def validate_detalles(self, value):
        if not value:
            raise serializers.ValidationError("Nada para actualizar.")
        return value


class PedidoContraEntregaDetailSerializer(serializers.ModelSerializer):
    detalles = PedidoDetalleSerializer(many=True, read_only=True)

    class Meta:
        model = PedidoModel
        fields = ['id', 'cliente_nombre', 'cliente_telefono', 'cliente_direccion',
                  'cliente_ciudad', 'subtotal', 'total', 'estado_entrega',
                  'transportadora', 'numero_guia', 'referencia_pago', 'creado_en',
                  'detalles']


class PedidoContraEntregaDespacharSerializer(serializers.Serializer):
    transportadora = serializers.ChoiceField(choices=PedidoModel.TRANSPORTADORA_CHOICES)
    numero_guia = serializers.CharField(max_length=50)


# Página pública que abre el cliente desde el link que le manda el staff por
# WhatsApp — sin auth, así que solo lo justo: nada de costos ni de qué tienda
# más vende acá.
ESTADO_ENTREGA_CLIENTE = {
    "pendiente": "Estamos confirmando tu pedido",
    "hablando": "Estamos confirmando tu pedido",
    "empaquetando": "¡Ya estamos armando tu pedido!",
    "despachado": "Tu pedido va en camino",
    "entregado": "Tu pedido fue entregado",
}


class PedidoContraEntregaPublicoSerializer(serializers.ModelSerializer):
    detalles = PedidoDetalleSerializer(many=True, read_only=True)
    estado_entrega_label = serializers.SerializerMethodField()

    class Meta:
        model = PedidoModel
        fields = ['cliente_nombre', 'total', 'detalles', 'estado_entrega',
                  'estado_entrega_label', 'transportadora', 'numero_guia']

    def get_estado_entrega_label(self, obj):
        return ESTADO_ENTREGA_CLIENTE.get(obj.estado_entrega, "")
