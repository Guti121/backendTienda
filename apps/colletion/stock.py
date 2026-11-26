def descontar_stock(producto, talla, cantidad):
    """Descuenta `cantidad` de una sola línea (producto o producto+talla).

    Pensado para ajustes de una sola línea (ej. resolver a mano un pedido
    online sin stock) — no para los lotes de facturar/pagar en línea, que
    ya tienen su propio `bulk_update` por rendimiento (ver
    `FacturasCreateView.perform_create` y `PedidoWebhookView.post`).

    Devuelve True si alcanzaba y se descontó, False si no (no modifica nada
    en ese caso). Mercancía en consignación nunca se descuenta (True sin
    tocar nada, igual que en los otros dos lugares).
    """
    if talla is not None:
        if talla.unidades_disponibles < cantidad:
            return False
        talla.unidades_disponibles -= cantidad
        talla.save(update_fields=['unidades_disponibles'])
        talla.producto.recalcular_stock()
        return True
    if producto.es_consignacion:
        return True
    if producto.unidades_disponibles < cantidad:
        return False
    producto.unidades_disponibles -= cantidad
    if producto.unidades_disponibles == 0:
        producto.disponible = False
    producto.save(update_fields=['unidades_disponibles', 'disponible'])
    return True
