from rest_framework.throttling import AnonRateThrottle


class PagosAnonRateThrottle(AnonRateThrottle):
    """Throttle para los endpoints anónimos de /pagos/* (scope 'pagos', ver
    DEFAULT_THROTTLE_RATES). Más estricto que 'catalogo' a propósito: esto es
    escritura (crear pedido) / consulta puntual, no lectura SSR de alto
    volumen."""
    scope = 'pagos'
