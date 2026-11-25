import logging

from django.apps import AppConfig

logger = logging.getLogger(__name__)


class PagosConfig(AppConfig):
    default_auto_field = 'django.db.models.BigAutoField'
    name = 'apps.pagos'

    def ready(self):
        from django.conf import settings
        if not getattr(settings, 'MP_WEBHOOK_SECRET', None):
            logger.warning(
                "MP_WEBHOOK_SECRET no está configurada: el webhook de Mercado "
                "Pago solo se valida contra la API (sin la capa extra de firma)."
            )
