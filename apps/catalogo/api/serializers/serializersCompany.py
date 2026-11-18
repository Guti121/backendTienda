from apps.colletion.api.serializers.serializer import _abs_media
from apps.myStore.models import Company
from rest_framework import serializers


class CatalogoCompanySerializer(serializers.ModelSerializer):
    """Datos públicos de la tienda para el catálogo web, incluida la
    personalización (fuente, frase, anuncio, banner)."""

    catalog_banner = serializers.SerializerMethodField()
    epayco_public_key = serializers.SerializerMethodField()

    class Meta:
        model = Company
        fields = ['id', 'name', 'company', 'url_logo', 'phone', 'email',
                  'direction', 'municipality',
                  'catalog_font', 'catalog_tagline', 'catalog_announcement',
                  'catalog_banner', 'catalog_palette', 'catalog_color_accent',
                  'catalog_color_bg', 'catalog_color_text',
                  'catalog_color_surface', 'catalog_color_muted',
                  'catalog_color_heading', 'catalog_color_border',
                  'catalog_color_accent_soft',
                  'acepta_pago_online', 'epayco_public_key']

    def get_catalog_banner(self, obj):
        # URL absoluta: FileField.url es relativa y catalog-web corre en otro origen.
        return _abs_media(self, obj.catalog_banner.url) if obj.catalog_banner else None

    def get_epayco_public_key(self, obj):
        # Solo si la tienda tiene el pago activado: evita que una tienda a
        # medio configurar (toggle apagado, llave vieja guardada) se vea
        # "lista para cobrar" ante un scraper.
        return obj.epayco_public_key if obj.acepta_pago_online else None
