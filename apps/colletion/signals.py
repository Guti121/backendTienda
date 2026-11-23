
from django.db import transaction
from django.db.models.signals import post_delete, post_save
from django.dispatch import receiver
from django.core.files.storage import default_storage
from .models import Bar_codeModel
from .models import ProductImage
from .models import TallaModel


@receiver(post_save, sender=TallaModel)
@receiver(post_delete, sender=TallaModel)
def recalcular_stock_al_cambiar_talla(sender, instance, **kwargs):
    """Alta/edición/borrado de una talla (vía `.save()`/`.delete()` normal,
    no `bulk_update`) recalcula el stock agregado del producto. Los puntos de
    venta que descuentan stock en lote (Facturar, webhook de Mercado Pago)
    usan `bulk_update` a propósito (no dispara señales) y llaman
    `recalcular_stock()` explícito ahí mismo."""
    producto_id = instance.producto_id
    if not producto_id:
        return
    transaction.on_commit(lambda: _recalcular(producto_id))


def _recalcular(producto_id):
    from .models import ProductModel
    try:
        producto = ProductModel.objects.get(pk=producto_id)
    except ProductModel.DoesNotExist:
        return
    producto.recalcular_stock()


@receiver(post_delete, sender=Bar_codeModel)
def delete_barcode_file(sender, instance, **kwargs):
    """
    Cuando se borra un Bar_codeModel, eliminamos el archivo de S3.
    """
    if instance.barcode:
        instance.barcode.delete(save=False)



@receiver(post_delete, sender=ProductImage)
def eliminar_imagen_s3(sender, instance, **kwargs):
    if instance.imagen:  # o el campo de imagen que tengas
        instance.imagen.delete(save=False)
