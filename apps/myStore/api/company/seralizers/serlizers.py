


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
    token es write-only: nunca se devuelve en texto plano ni cifrado, solo un
    estado (`mercadopago_access_token_estado`) que dice si está configurado y
    en qué modo (prueba/producción, según el prefijo del propio token)."""
    mercadopago_access_token = serializers.CharField(
        write_only=True, required=False, allow_blank=True)
    mercadopago_access_token_estado = serializers.SerializerMethodField()

    class Meta:
        model = Company
        fields = ['acepta_pago_online',
                  'mercadopago_access_token', 'mercadopago_access_token_estado']

    def get_mercadopago_access_token_estado(self, obj):
        from apps.pagos.mercadopago import modo
        m = modo(obj)
        return f"configurada (modo {m})" if m else "sin configurar"

    def update(self, instance, validated_data):
        access_token = validated_data.pop('mercadopago_access_token', None)
        if access_token:
            from apps.pagos.crypto import cifrar
            instance.mercadopago_access_token_cifrado = cifrar(access_token)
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
