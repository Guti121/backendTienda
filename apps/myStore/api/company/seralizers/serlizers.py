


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
    """Config de pago en línea (ePayco) de la propia tienda. La llave privada
    es write-only: nunca se devuelve ni en texto plano ni cifrada, solo un
    estado enmascarado (`epayco_private_key_estado`)."""
    epayco_private_key = serializers.CharField(
        write_only=True, required=False, allow_blank=True)
    epayco_private_key_estado = serializers.SerializerMethodField()

    class Meta:
        model = Company
        fields = ['acepta_pago_online', 'epayco_public_key',
                  'epayco_p_cust_id_cliente', 'epayco_p_key', 'epayco_test_mode',
                  'epayco_private_key', 'epayco_private_key_estado']

    def get_epayco_private_key_estado(self, obj):
        if not obj.epayco_private_key_cifrada:
            return "sin configurar"
        from apps.pagos.crypto import descifrar
        try:
            plano = descifrar(bytes(obj.epayco_private_key_cifrada))
        except Exception:
            return "configurada"
        return f"configurada (termina en ••{plano[-4:]})" if len(plano) >= 4 else "configurada"

    def update(self, instance, validated_data):
        private_key = validated_data.pop('epayco_private_key', None)
        if private_key:
            from apps.pagos.crypto import cifrar
            instance.epayco_private_key_cifrada = cifrar(private_key)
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
