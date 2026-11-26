from rest_framework import serializers

from ..models import PedidoDetalleModel, PedidoModel


class PedidoDetalleCreateSerializer(serializers.Serializer):
    # Solo ids + cantidad: el precio SIEMPRE se recalcula en el servidor desde
    # el producto real, nunca se confía en lo que mande el cliente.
    producto = serializers.IntegerField()
    talla = serializers.IntegerField(required=False, allow_null=True)
    cantidad = serializers.IntegerField(min_value=1)


class PedidoCreateSerializer(serializers.Serializer):
    cliente_nombre = serializers.CharField(max_length=150)
    cliente_telefono = serializers.CharField(max_length=20)
    cliente_email = serializers.EmailField(required=False, allow_blank=True, default="")
    cliente_direccion = serializers.CharField(max_length=255, required=False, allow_blank=True, default="")
    detalles = PedidoDetalleCreateSerializer(many=True)

    def validate_detalles(self, value):
        if not value:
            raise serializers.ValidationError("El carrito está vacío.")
        return value


class PedidoDetalleSerializer(serializers.ModelSerializer):
    class Meta:
        model = PedidoDetalleModel
        fields = ['id', 'nombre_producto', 'talla_nombre', 'cantidad', 'valor_und',
                  'descuento_porcentaje', 'subtotal']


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
