from decimal import Decimal

from django.utils import timezone
from Tienda_Virtual.globalFunctions import company_owner
from rest_framework import serializers
from apps.base.api.fields import PesosField, redondear_pesos
from ...models import Bar_codeModel, CategoryModel, DistribuidorModel, ProductImage, ProductModel, TallaModel, TypeProductModel


def _descuento_vigente_de(obj):
    """El `DescuentoProducto` vigente de `obj` (o `None`), leído del prefetch
    `descuentos_vigentes` (`DescuentoProducto.prefetch_vigentes()`) — nunca
    dispara una query propia."""
    vigentes = getattr(obj, 'descuentos_vigentes', None)
    if vigentes is None:
        return None
    return vigentes[0] if vigentes else None


def _descuento_porcentaje_de(obj):
    descuento = _descuento_vigente_de(obj)
    return descuento.porcentaje if descuento else Decimal('0')


def _valor_con_descuento_de(obj):
    pct = _descuento_porcentaje_de(obj)
    if not pct:
        return obj.valor
    return redondear_pesos(obj.valor * (1 - pct / 100))


def _categoria_nombre_de(tipo_producto):
    """Nombre de la categoría del tipo de producto de `obj` (o `None`)."""
    return tipo_producto.categoria.nombre if tipo_producto and tipo_producto.categoria_id else None


def _abs_media(serializer, url):
    """URL de media absoluta. `FileField.url` es relativa (p. ej. '/productos/x.jpg')
    y el front, servido desde otro origen, no la sabe resolver."""
    if not url:
        return None
    request = serializer.context.get('request')
    return request.build_absolute_uri(url) if request else url


#.............................................................................
""".............Se realizan los serializadores para Product..........."""
# serializers.py
class ProductImageSerializer(serializers.ModelSerializer):
    class Meta:
        model = ProductImage
        fields = ['imagen', 'principal']


class TallaModelSerializer(serializers.ModelSerializer):
    class Meta:
        model = TallaModel
        fields = ['id', 'talla', 'unidades_disponibles']
        read_only_fields = ['id']


class ProductModelSerializer(serializers.ModelSerializer):
    imagenes = ProductImageSerializer(many=True, write_only=True, required=False)
    # Pesos enteros: tolera y redondea entradas con decimales.
    valor = PesosField(max_digits=10)
    valor_mayor = PesosField(max_digits=10)
    valor_costos_fijos = PesosField(max_digits=10, required=False)
    # Lista opcional [{talla, unidades_disponibles}, ...]. Llega como JSON
    # (string) porque el alta es multipart (hay imágenes) — JSONField ya sabe
    # parsear un string JSON además de un objeto nativo.
    tallas = serializers.JSONField(required=False, write_only=True, default=list)
    unidades_disponibles = serializers.IntegerField(required=False)
    # Opcional — aplica igual a producto normal y de consignación (ver
    # `es_consignacion` más abajo).
    distribuidor = serializers.PrimaryKeyRelatedField(
        queryset=DistribuidorModel.objects.all(), required=False, allow_null=True,
    )

    class Meta:
        model = ProductModel
        fields = [
            'id', 'nombre', 'tipo_producto', 'detalles',
            'valor_mayor', 'valor_costos_fijos', 'valor',
            'unidades_disponibles', 'disponible', 'publicar',
            'numero_producto', 'imagenes', 'tallas', 'es_consignacion',
            'distribuidor',
        ]
        # numero_producto se genera en el modelo; disponible/tienda/creado_por
        # los fija el servidor. El cliente no debe poder mandarlos.
        read_only_fields = ['id', 'numero_producto', 'disponible']

    def validate_tallas(self, value):
        if not value:
            return []
        if not isinstance(value, list):
            raise serializers.ValidationError("Formato inválido.")
        nombres = set()
        limpio = []
        for fila in value:
            talla = str(fila.get('talla', '')).strip() if isinstance(fila, dict) else ''
            if not talla:
                raise serializers.ValidationError("Cada talla necesita un nombre.")
            if talla.lower() in nombres:
                raise serializers.ValidationError(f"La talla '{talla}' está repetida.")
            nombres.add(talla.lower())
            try:
                unidades = int(fila.get('unidades_disponibles', 0))
            except (TypeError, ValueError):
                raise serializers.ValidationError(f"Unidades inválidas para la talla '{talla}'.")
            if unidades < 0:
                raise serializers.ValidationError(f"Unidades inválidas para la talla '{talla}'.")
            limpio.append({'talla': talla, 'unidades_disponibles': unidades})
        return limpio

    def validate(self, data):
        """Única fuente de validación del alta de producto.

        Antes esto estaba repartido entre `ProductCreateView.create()` (con
        `float()` y `try/except` a mano), este `validate()` y `ProductModel.save()`.
        """
        tiene_tallas = bool(data.get('tallas'))
        es_consignacion = bool(data.get('es_consignacion'))

        if tiene_tallas and es_consignacion:
            raise serializers.ValidationError(
                {"es_consignacion": "Un producto de consignación no puede manejar tallas."}
            )

        requeridos = ['nombre', 'tipo_producto', 'detalles', 'valor', 'valor_mayor']
        if not tiene_tallas and not es_consignacion:
            requeridos.append('unidades_disponibles')
        for field in requeridos:
            if data.get(field) in (None, ''):
                raise serializers.ValidationError({field: f"El campo '{field}' es requerido."})

        if data['valor'] <= 0:
            raise serializers.ValidationError({"valor": "El valor debe ser mayor a 0."})
        if data['valor_mayor'] <= 0:
            raise serializers.ValidationError({"valor_mayor": "El valor mayor debe ser mayor a 0."})
        if data['valor'] < data['valor_mayor']:
            raise serializers.ValidationError(
                {"valor": "El valor de venta debe ser superior al valor al por mayor."}
            )
        # Si maneja tallas, el stock sale de la suma de tallas (ver create()),
        # no de `unidades_disponibles` suelto — no se valida acá. Si es
        # consignación, el stock no se controla (se vende sin tenerlo en
        # cuenta) — tampoco se valida.
        if not tiene_tallas and not es_consignacion and data.get('unidades_disponibles', 0) <= 0:
            raise serializers.ValidationError(
                {"unidades_disponibles": "Las unidades disponibles deben ser mayores a 0."}
            )

        distribuidor = data.get('distribuidor')
        if distribuidor is not None:
            request = self.context.get('request')
            company = company_owner(request.user) if request else None
            if company and distribuidor.tienda_id != company.id:
                raise serializers.ValidationError(
                    {"distribuidor": "Este distribuidor no pertenece a tu tienda."}
                )

        return data

    def create(self, validated_data):
        request = self.context.get('request')
        files = request.FILES.getlist('imagenes')  # recupera todos los archivos enviados
        company= company_owner(request.user)
        tallas_data = validated_data.pop('tallas', [])
        if tallas_data:
            # El stock real lo fija recalcular_stock() apenas se crean las
            # tallas; el valor de acá es solo el placeholder antes de eso.
            validated_data['unidades_disponibles'] = 0
        elif validated_data.get('es_consignacion'):
            # No se controla stock: el número queda fijo y no se usa para
            # validar ni descontar en ninguna venta (ver FacturasCreateView,
            # PedidoCreateView/Webhook).
            validated_data['unidades_disponibles'] = 0
        producto = ProductModel.objects.create(**validated_data)

        if tallas_data:
            TallaModel.objects.bulk_create([
                TallaModel(
                    producto=producto, talla=fila['talla'],
                    unidades_disponibles=fila['unidades_disponibles'],
                    tienda=company, creado_por=request.user,
                )
                for fila in tallas_data
            ])
            producto.recalcular_stock()

        if len(files) > 5:
            raise serializers.ValidationError("No puedes subir más de 5 imágenes por producto.")

        for idx, image_file in enumerate(files):
            ProductImage.objects.create(
                producto=producto,
                imagen=image_file,
                tienda=company,  # Asigna la tienda del usuario
                creado_por=request.user,  # Asigna el usuario que crea el producto
                creado_en=timezone.now(),
                principal=(idx == 0)  # la primera imagen como principal
            )

        return producto



#serializador para listFilter View
class ProductModelListFilterSerializer(serializers.ModelSerializer):
    imagen_principal = serializers.SerializerMethodField()
    descuento_porcentaje = serializers.SerializerMethodField()
    valor_con_descuento = serializers.SerializerMethodField()
    codigo_barras = serializers.SerializerMethodField()
    codigo_barras_imagen = serializers.SerializerMethodField()
    categoria = serializers.SerializerMethodField()
    tallas = TallaModelSerializer(many=True, read_only=True)

    class Meta:
        model = ProductModel
        fields = ['id','imagen_principal','nombre','tipo_producto','categoria','detalles','valor','unidades_disponibles','numero_producto','descuento_porcentaje','valor_con_descuento','codigo_barras','codigo_barras_imagen','publicar','tallas','es_consignacion']

    def to_representation(self, instance):
        representation = super().to_representation(instance)

        # Aquí cambiamos el campo 'categoria' de ID a 'nombre'
        category_name = instance.tipo_producto.tipo_producto
        representation['tipo_producto'] = category_name

        return representation

    def get_imagen_principal(self, obj):
        # Recorre en Python el prefetch 'imagenes' (no .filter(), que dispararía
        # una query por fila y rompería el prefetch_related).
        principal = next((img for img in obj.imagenes.all() if img.principal), None)
        return _abs_media(self, principal.imagen.url) if principal else None

    def get_descuento_porcentaje(self, obj):
        return _descuento_porcentaje_de(obj)

    def get_valor_con_descuento(self, obj):
        return _valor_con_descuento_de(obj)

    def get_codigo_barras(self, obj):
        # Número EAN-13 (para imprimir etiquetas en lote). `producto` es el
        # related_name del OneToOne de Bar_codeModel; viene con select_related.
        try:
            return obj.producto.code
        except Bar_codeModel.DoesNotExist:
            return None

    def get_codigo_barras_imagen(self, obj):
        # PNG ya generado por python-barcode (mismo que se ve en el detalle
        # del producto) — se reusa tal cual al imprimir etiquetas, en vez de
        # redibujar las barras en el cliente.
        try:
            barcode = obj.producto.barcode
        except Bar_codeModel.DoesNotExist:
            return None
        return _abs_media(self, barcode.url) if barcode else None

    def get_categoria(self, obj):
        return _categoria_nombre_de(obj.tipo_producto)


##serializador para retrieve product
class ProductModelRetrieveProductSerializer(serializers.ModelSerializer):
    imagenes = ProductImageSerializer(many=True, read_only=True)
    descuento_porcentaje = serializers.SerializerMethodField()
    valor_con_descuento = serializers.SerializerMethodField()
    categoria = serializers.SerializerMethodField()
    tallas = TallaModelSerializer(many=True, read_only=True)


    class Meta:
        model = ProductModel
        fields = ['id','imagenes','nombre','tipo_producto','categoria','detalles','valor','unidades_disponibles','numero_producto','descuento_porcentaje','valor_con_descuento','tallas','es_consignacion']

    def to_representation(self, instance):
        representation = super().to_representation(instance)

        # Aquí cambiamos el campo 'categoria' de ID a 'nombre'
        category_name = instance.tipo_producto.tipo_producto
        representation['tipo_producto'] = category_name

        return representation

    def get_descuento_porcentaje(self, obj):
        return _descuento_porcentaje_de(obj)

    def get_valor_con_descuento(self, obj):
        return _valor_con_descuento_de(obj)

    def get_categoria(self, obj):
        return _categoria_nombre_de(obj.tipo_producto)

class ProductModelRetrieveProductCreatorSerializer(serializers.ModelSerializer):
    imagenes = ProductImageSerializer(many=True, read_only=True)
    descuento_porcentaje = serializers.SerializerMethodField()
    valor_con_descuento = serializers.SerializerMethodField()
    categoria = serializers.SerializerMethodField()
    tallas = TallaModelSerializer(many=True, read_only=True)
    # Quién le trajo este producto a la tienda (si se eligió uno al darlo de
    # alta) — solo lectura, se asigna vía `distribuidor` en ProductModelSerializer.
    distribuidor_nombre = serializers.SerializerMethodField()

    class Meta:
        model = ProductModel
        fields = ['id','nombre','imagenes','tipo_producto','categoria','detalles','valor','valor_mayor','valor_costos_fijos','unidades_disponibles','numero_producto','publicar','descuento_porcentaje','valor_con_descuento','tallas','es_consignacion','distribuidor','distribuidor_nombre']

    def get_distribuidor_nombre(self, obj):
        if not obj.distribuidor_id:
            return None
        return f"{obj.distribuidor.nombre_vendedor} · {obj.distribuidor.nombre_empresa}"

    def get_descuento_porcentaje(self, obj):
        return _descuento_porcentaje_de(obj)

    def get_valor_con_descuento(self, obj):
        return _valor_con_descuento_de(obj)

    def get_imagen_principal(self, obj):
        imagen = obj.imagen_principal()
        return _abs_media(self, imagen.imagen.url) if imagen else None

    def get_categoria(self, obj):
        return _categoria_nombre_de(obj.tipo_producto)

    def to_representation(self, instance):
        representation = super().to_representation(instance)

        # Aquí cambiamos el campo 'categoria' de ID a 'nombre'
        category_name = instance.tipo_producto.tipo_producto
        representation['tipo_producto'] = category_name

        return representation
    
class ProductModelDestroySerializer(serializers.ModelSerializer):
    class Meta:
        model = ProductModel
        fields = 'id'

    def validate(self, data):
        # Realiza la validación de los campos requeridos
        if not data.get('id'):
            raise serializers.ValidationError("El campo 'id' es requerido.")
        
        return data


##serializer update Product
class ProductModelUpdateProductSerializer(serializers.ModelSerializer):
    imagenes = ProductImageSerializer( many=True, required=False,read_only=True)
    valor = PesosField(max_digits=10, required=False)
    valor_mayor = PesosField(max_digits=10, required=False)
    valor_costos_fijos = PesosField(max_digits=10, required=False)
    # Se puede cambiar o quitar (null / "") al editar — misma regla de tienda
    # que en el alta (ProductModelSerializer.validate()).
    distribuidor = serializers.PrimaryKeyRelatedField(
        queryset=DistribuidorModel.objects.all(), required=False, allow_null=True,
    )

    class Meta:
        model = ProductModel
        fields = [
            "nombre",
            "detalles",
            "valor_mayor",
            "valor_costos_fijos",
            "valor",
            "unidades_disponibles",
            "publicar",
            "imagenes",
            "distribuidor",
        ]

    def validate_distribuidor(self, distribuidor):
        if distribuidor is not None:
            request = self.context.get('request')
            company = company_owner(request.user) if request else None
            if company and distribuidor.tienda_id != company.id:
                raise serializers.ValidationError("Este distribuidor no pertenece a tu tienda.")
        return distribuidor

  

#.............................................................................
""".............Se realizan los serializadores para Type Product..........."""


class TypeProductModelSerializer(serializers.ModelSerializer):
    categoria = serializers.PrimaryKeyRelatedField(
        queryset=CategoryModel.objects.all(), required=False, allow_null=True,
    )
    categoria_nombre = serializers.CharField(
        source='categoria.nombre', read_only=True, default=None,
    )

    class Meta:
        model = TypeProductModel
        fields = ['id', 'tipo_producto', 'detalles', 'categoria', 'categoria_nombre']
        read_only_fields = ['id', 'categoria_nombre']

    def validate(self, data):
        # Realiza la validación de los campos requeridos
        if not data.get('tipo_producto'):
            raise serializers.ValidationError("El campo 'Tipo de producto' es requerido.")

        categoria = data.get('categoria')
        if categoria is not None:
            request = self.context.get('request')
            company = company_owner(request.user) if request else None
            if company and categoria.tienda_id != company.id:
                raise serializers.ValidationError(
                    {"categoria": "Esta categoría no pertenece a tu tienda."}
                )

        return data


class CategoryModelSerializer(serializers.ModelSerializer):
    class Meta:
        model = CategoryModel
        fields = ['id', 'nombre', 'detalles']
        read_only_fields = ['id']

    def validate(self, data):
        if not data.get('nombre') and self.instance is None:
            raise serializers.ValidationError("El campo 'nombre' es requerido.")
        return data


class CategoryModelDestroySerializer(serializers.ModelSerializer):
    class Meta:
        model = CategoryModel
        fields = 'id'


class TypeProductModelDestroySerializer(serializers.ModelSerializer):
    class Meta:
        model = TypeProductModel
        fields = 'id'

    def validate(self, data):
        # Realiza la validación de los campos requeridos
        if not data.get('id'):
            raise serializers.ValidationError("El campo 'id' es requerido.")

        return data


""".............Se realizan los serializadores para Distribuidor..........."""


class DistribuidorModelSerializer(serializers.ModelSerializer):
    class Meta:
        model = DistribuidorModel
        fields = ['id', 'nombre_vendedor', 'nombre_empresa', 'celular', 'direccion', 'ciudad']
        read_only_fields = ['id']

    def validate(self, data):
        if not data.get('nombre_vendedor'):
            raise serializers.ValidationError({"nombre_vendedor": "El campo 'Nombre del vendedor' es requerido."})
        if not data.get('nombre_empresa'):
            raise serializers.ValidationError({"nombre_empresa": "El campo 'Nombre de la empresa' es requerido."})
        return data


class DistribuidorModelDestroySerializer(serializers.ModelSerializer):
    class Meta:
        model = DistribuidorModel
        fields = 'id'
