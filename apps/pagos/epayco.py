"""Todo lo específico del contrato de ePayco vive en este único archivo.

Ningún otro módulo construye ni interpreta un campo `x_*`/`p_*` de ePayco
directamente — así, si algo de lo de abajo está mal (ver advertencia), el
arreglo es de un archivo, no de todo el feature.

**SIN VERIFICAR contra el sandbox real de ePayco en esta sesión** (el
`WebFetch` a docs.epayco.co no resolvió DNS en este entorno). Los nombres de
campo, el algoritmo de firma y los códigos de éxito/fallo de abajo son el
mejor conocimiento general disponible del Checkout Estándar de ePayco, no una
confirmación contra su documentación viva. **Antes de dar este archivo por
terminado: crear una cuenta de prueba en ePayco y confirmar cada detalle
contra su sandbox real.**
"""
import hashlib
from django.conf import settings

from .crypto import descifrar

# Códigos de estado de transacción que ePayco reporta en `x_cod_transaction_state`
# (confirmar contra el sandbox real).
ESTADO_APROBADA = "1"
ESTADO_RECHAZADA = "2"
ESTADO_PENDIENTE = "3"
ESTADO_FALLIDA = "4"


def build_checkout_params(company, pedido) -> dict:
    """Parámetros que catalog-web necesita para enviar al cliente al checkout
    hospedado de ePayco (redirect, no widget embebido)."""
    backend_base = settings.BACKEND_PUBLIC_URL.rstrip("/")
    catalog_base = settings.CATALOG_WEB_BASE_URL.rstrip("/")
    return {
        # URL del checkout hospedado de ePayco al que catalog-web hace un POST
        # (form auto-submit) con el resto de estos campos. SIN VERIFICAR.
        "checkout_url": "https://checkout.epayco.co/checkout.php",
        "public_key": company.epayco_public_key,
        "test": company.epayco_test_mode,
        "invoice": pedido.referencia_pago,
        "amount": str(pedido.total),
        "currency": "cop",
        "name": f"Pedido {pedido.referencia_pago}",
        "description": f"Compra en {company.company}",
        "response_url": f"{catalog_base}/{company.name}/pedido/{pedido.referencia_pago}",
        "confirmation_url": f"{backend_base}/pagos/webhook/",
        "extra1": pedido.referencia_pago,
    }


def verify_webhook_signature(company, payload: dict) -> bool:
    """Reconstruye la firma esperada del webhook de confirmación y la compara
    con `payload['x_signature']`.

    Fórmula general de ePayco (SIN VERIFICAR): sha256(p_cust_id_cliente ^
    p_key ^ x_ref_payco ^ x_transaction_id ^ x_amount ^ x_currency_code).
    """
    if not company.epayco_p_key or not company.epayco_p_cust_id_cliente:
        return False
    try:
        p_key = descifrar(bytes(company.epayco_private_key_cifrada)) if company.epayco_private_key_cifrada else company.epayco_p_key
    except Exception:
        return False

    firma_esperada = hashlib.sha256(
        "^".join([
            company.epayco_p_cust_id_cliente,
            p_key,
            str(payload.get("x_ref_payco", "")),
            str(payload.get("x_transaction_id", "")),
            str(payload.get("x_amount", "")),
            str(payload.get("x_currency_code", "")),
        ]).encode()
    ).hexdigest()

    return firma_esperada == payload.get("x_signature")


def es_pago_aprobado(payload: dict) -> bool:
    return str(payload.get("x_cod_transaction_state")) == ESTADO_APROBADA
