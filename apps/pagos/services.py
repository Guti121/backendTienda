from datetime import timedelta

from django.utils import timezone

from .models import PedidoModel

MINUTOS_EXPIRACION_PENDIENTE = 30


def expirar_pendientes(tienda=None):
    """Cancela los pedidos `pendiente` más viejos que
    `MINUTOS_EXPIRACION_PENDIENTE` (carritos abandonados en Mercado Pago que
    nunca volvieron). Sin Celery Beat: se llama al leer (listar pedidos / consultar
    estado), mismo criterio "calcular/limpiar al leer" que ya usa
    `apps/inventario`."""
    limite = timezone.now() - timedelta(minutes=MINUTOS_EXPIRACION_PENDIENTE)
    qs = PedidoModel.objects.filter(estado="pendiente", creado_en__lt=limite)
    if tienda is not None:
        qs = qs.filter(tienda=tienda)
    qs.update(estado="cancelado")
