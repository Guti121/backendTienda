"""Todo lo específico de Mercado Pago vive en este único archivo.

Ningún otro módulo construye ni interpreta la respuesta de la API de Mercado
Pago directamente — así, si algo cambia del lado de Mercado Pago, el ajuste
es de un archivo, no de todo el feature.

El contrato es la API pública y estable de **Checkout Pro** de Mercado Pago: `POST
/checkout/preferences` para iniciar un cobro y `GET /v1/payments/{id}` para
confirmar su estado real. No hay firma que reconstruir a mano: la
confirmación del webhook se hace llamando de vuelta a la API de Mercado Pago
con el `access_token` de la tienda dueña del pedido — si el pago no le
pertenece a esa cuenta, Mercado Pago responde error y no se confía.
"""
import requests
from django.conf import settings

from .crypto import descifrar

API_BASE = "https://api.mercadopago.com"
TIMEOUT = 10


def _access_token(company) -> str:
    return descifrar(bytes(company.mercadopago_access_token_cifrado))


def modo(company):
    """'prueba' | 'producción' | None, según el prefijo del access token
    (TEST- en modo prueba, APP_USR- en producción)."""
    if not company.mercadopago_access_token_cifrado:
        return None
    return "prueba" if _access_token(company).startswith("TEST-") else "producción"


def crear_preferencia(company, pedido) -> str:
    """Crea la preferencia de pago en Mercado Pago y devuelve la URL de
    checkout (init_point en producción, sandbox_init_point en modo prueba) a
    la que redirigir al cliente."""
    backend_base = settings.BACKEND_PUBLIC_URL.rstrip("/")
    catalog_base = settings.CATALOG_WEB_BASE_URL.rstrip("/")
    confirmacion = f"{catalog_base}/{company.name}/pedido/{pedido.referencia_pago}"

    body = {
        "items": [
            {
                "title": d.nombre_producto,
                "quantity": d.cantidad,
                "unit_price": float(d.valor_und),
                "currency_id": "COP",
            }
            for d in pedido.detalles.all()
        ],
        "external_reference": pedido.referencia_pago,
        "back_urls": {
            "success": confirmacion,
            "pending": confirmacion,
            "failure": confirmacion,
        },
        "auto_return": "approved",
        # Mercado Pago no manda ningún identificador de tienda en el webhook;
        # se incluye acá para poder resolver el Pedido (y de ahí la tienda y
        # su access_token) ANTES de llamar a su API.
        "notification_url": f"{backend_base}/pagos/webhook/?referencia={pedido.referencia_pago}",
    }
    resp = requests.post(
        f"{API_BASE}/checkout/preferences",
        json=body,
        headers={"Authorization": f"Bearer {_access_token(company)}"},
        timeout=TIMEOUT,
    )
    resp.raise_for_status()
    data = resp.json()
    return data["sandbox_init_point"] if modo(company) == "prueba" else data["init_point"]


def consultar_pago(company, payment_id):
    """Consulta el estado real de un pago en la API de Mercado Pago, usando
    el access_token de ESTA tienda. `None` si la request falla o Mercado
    Pago responde error (por ejemplo, un payment_id que no pertenece a esta
    cuenta) — nunca se confía en un pago que no se pudo verificar así."""
    try:
        resp = requests.get(
            f"{API_BASE}/v1/payments/{payment_id}",
            headers={"Authorization": f"Bearer {_access_token(company)}"},
            timeout=TIMEOUT,
        )
    except requests.RequestException:
        return None
    if not resp.ok:
        return None
    return resp.json()


def es_pago_aprobado(payment_data: dict) -> bool:
    return payment_data.get("status") == "approved"
