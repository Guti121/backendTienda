from rest_framework import serializers

from ...models import Devolucion, DevolucionDetalle, FacturaDetalle


class DevolucionDetalleCreateSerializer(serializers.Serializer):
    factura_detalle = serializers.PrimaryKeyRelatedField(queryset=FacturaDetalle.objects.all())
    cantidad = serializers.IntegerField(min_value=1)


class DevolucionCreateSerializer(serializers.Serializer):
    """Validación de forma nomás — la lógica real (reponer stock, calcular el
    subtotal proporcional de cada línea, generar el retiro de caja si
    corresponde) vive en DevolucionCreateView.perform_create, mismo criterio
    que FacturaCreateSerializer/FacturasCreateView."""
    factura = serializers.IntegerField()
    motivo = serializers.CharField(max_length=255, required=False, allow_blank=True, default="")
    reembolsar_efectivo = serializers.BooleanField(required=False, default=False)
    detalles = DevolucionDetalleCreateSerializer(many=True)

    def validate_detalles(self, value):
        if not value:
            raise serializers.ValidationError("Agregá al menos una línea a devolver.")
        return value


class DevolucionDetalleSerializer(serializers.ModelSerializer):
    nombre_producto = serializers.CharField(source='factura_detalle.nombre_producto', read_only=True)
    talla_nombre = serializers.CharField(source='factura_detalle.talla_nombre', read_only=True)

    class Meta:
        model = DevolucionDetalle
        fields = ['id', 'factura_detalle', 'nombre_producto', 'talla_nombre', 'cantidad', 'subtotal']


class DevolucionSerializer(serializers.ModelSerializer):
    detalles = DevolucionDetalleSerializer(many=True, read_only=True)

    class Meta:
        model = Devolucion
        fields = [
            'id', 'factura', 'motivo', 'cambiada_por_factura', 'total',
            'movimiento_caja', 'creado_en', 'detalles',
        ]
