


from rest_framework import serializers
from apps.myStore.models import Company

# Serializador con validaciones
class CreateCompanySerializer(serializers.ModelSerializer):
    # Explícito aunque DRF ya lo infiere de Company.url_logo (blank=True):
    # crear la tienda no debería bloquearse por no tener un logo a mano.
    url_logo = serializers.ImageField(required=False)

    class Meta:
        model = Company
        fields = ['id', 'url_logo', 'nit', 'company', 'name', 'phone',
                  'email', 'direction', 'municipality', 'creator_user']
        # El creador se toma del usuario autenticado en la vista, no del body.
        read_only_fields = ['id', 'creator_user']

    def validate_nit(self, value):
        """ Verificar que el NIT no exista """
        if Company.objects.filter(nit=value).exists():
            raise serializers.ValidationError("El NIT ya está registrado.")
        return value
    
    def validate_name(self, value):
        """ Verificar que el NIT no exista """
        if Company.objects.filter(name=value).exists():
            raise serializers.ValidationError("El nombre ya está registrado.")
        return value

    def validate_email(self, value):
        """ Verificar que el correo no esté registrado """
        if Company.objects.filter(email=value).exists():
            raise serializers.ValidationError("El correo ya está registrado.")
        return value

class RetrieveCompanySerializer(serializers.ModelSerializer):
    class Meta:
        model = Company
        fields = ['url_logo', 'nit', 'company', 'name', 'phone', 'email',
                  'direction', 'municipality', 'creator_user',
                  # Personalización del catálogo público.
                  'catalog_font', 'catalog_tagline', 'catalog_announcement',
                  'catalog_banner', 'catalog_palette', 'catalog_color_accent',
                  'catalog_color_bg', 'catalog_color_text',
                  'catalog_color_surface', 'catalog_color_muted',
                  'catalog_color_heading', 'catalog_color_border',
                  'catalog_color_accent_soft']
        read_only_fields = fields  # Opcion


class PagoOnlineConfigSerializer(serializers.ModelSerializer):
    """Config de pago en línea (Mercado Pago) de la propia tienda. El access
    token manual (respaldo, "Configuración avanzada") es write-only: nunca se
    devuelve en texto plano ni cifrado. El flujo normal es OAuth (ver
    apps/pagos/api/views.py `OAuthIniciarView`/`OAuthCallbackView`), que deja
    todo en el `MercadoPagoCuenta` de la tienda — acá solo se expone su
    estado de solo lectura."""
    mercadopago_access_token = serializers.CharField(
        write_only=True, required=False, allow_blank=True)
    mercadopago_access_token_estado = serializers.SerializerMethodField()
    mercadopago_conectado = serializers.SerializerMethodField()
    mercadopago_metodo_conexion = serializers.SerializerMethodField()
    mercadopago_user_id = serializers.SerializerMethodField()
    mercadopago_live_mode = serializers.SerializerMethodField()
    mercadopago_conectado_en = serializers.SerializerMethodField()

    class Meta:
        model = Company
        fields = ['acepta_pago_online', 'acepta_contra_entrega',
                  'mercadopago_access_token', 'mercadopago_access_token_estado',
                  'mercadopago_conectado', 'mercadopago_metodo_conexion',
                  'mercadopago_user_id', 'mercadopago_live_mode', 'mercadopago_conectado_en']

    def _cuenta(self, obj):
        return getattr(obj, 'mercadopago_cuenta', None)

    def get_mercadopago_access_token_estado(self, obj):
        from apps.pagos.mercadopago import modo
        m = modo(obj)
        return f"configurada (modo {m})" if m else "sin configurar"

    def get_mercadopago_conectado(self, obj):
        cuenta = self._cuenta(obj)
        return bool(cuenta and cuenta.mp_metodo_conexion)

    def get_mercadopago_metodo_conexion(self, obj):
        cuenta = self._cuenta(obj)
        return cuenta.mp_metodo_conexion if cuenta else ""

    def get_mercadopago_user_id(self, obj):
        cuenta = self._cuenta(obj)
        return cuenta.mp_user_id if cuenta else ""

    def get_mercadopago_live_mode(self, obj):
        cuenta = self._cuenta(obj)
        return cuenta.mp_live_mode if cuenta else None

    def get_mercadopago_conectado_en(self, obj):
        cuenta = self._cuenta(obj)
        return cuenta.mp_conectado_en if cuenta else None

    def update(self, instance, validated_data):
        access_token = validated_data.pop('mercadopago_access_token', None)
        if access_token:
            from apps.pagos.mercadopago import conectar_token_manual
            conectar_token_manual(instance, access_token)
        return super().update(instance, validated_data)


class UpdateCompanySerializer(serializers.ModelSerializer):
    class Meta:
        model = Company  # Asegúrate de incluir el modelo
        fields = ['url_logo', 'nit', 'company', 'name', 'phone', 'email',
                  'direction', 'municipality',
                  # Personalización del catálogo público.
                  'catalog_font', 'catalog_tagline', 'catalog_announcement',
                  'catalog_banner', 'catalog_palette', 'catalog_color_accent',
                  'catalog_color_bg', 'catalog_color_text',
                  'catalog_color_surface', 'catalog_color_muted',
                  'catalog_color_heading', 'catalog_color_border',
                  'catalog_color_accent_soft']
