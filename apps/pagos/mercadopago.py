"""Todo lo específico de Mercado Pago vive en este único archivo.

Ningún otro módulo construye ni interpreta la respuesta de la API de Mercado
Pago directamente — así, si algo cambia del lado de Mercado Pago, el ajuste
es de un archivo, no de todo el feature.

El contrato es la API pública y estable de **Checkout Pro** de Mercado Pago: `POST
/checkout/preferences` para iniciar un cobro y `GET /v1/payments/{id}` para
confirmar su estado real. No hay firma que reconstruir a mano para CONFIRMAR
un pago: la confirmación del webhook se hace llamando de vuelta a la API de
Mercado Pago con el access_token de la tienda dueña del pedido — si el pago
no le pertenece a esa cuenta, Mercado Pago responde error y no se confía.
(El webhook SÍ trae una firma propia — ver `validar_firma_webhook` — que se
valida como capa extra, sin reemplazar la confirmación por API.)

Conexión de cuenta: OAuth (authorization_code + PKCE), una sola aplicación
de la plataforma registrada en Mercado Pago (`MP_CLIENT_ID`/`MP_CLIENT_SECRET`),
autorizada una vez por cada tienda. El access/refresh token de cada tienda
se cifra (Fernet, ver `crypto.py`) y se guarda en su propio
`MercadoPagoCuenta`, nunca en texto plano.
"""
import hashlib
import hmac
import logging
from datetime import timedelta
from urllib.parse import urlencode

import requests
from django.conf import settings
from django.db import transaction
from django.utils import timezone

from .crypto import cifrar, descifrar
from .models import MercadoPagoCuenta

logger = logging.getLogger(__name__)

API_BASE = "https://api.mercadopago.com"
AUTH_BASE = "https://auth.mercadopago.com"
TIMEOUT = 10

# Renovar si falta menos que esto para que venza (el access_token dura ~180
# días, de sobra para no estar renovando todo el tiempo).
MARGEN_RENOVACION = timedelta(days=7)


class MercadoPagoError(Exception):
    """Algo le pasó a la cuenta de Mercado Pago de la tienda (desconectada,
    sin token, renovación fallida) — distinto de un error de red/HTTP, que
    sigue siendo `requests.RequestException`."""


# ---- Conexión / tokens ----

def modo(company):
    """'prueba' | 'producción' | None. Ya no se infiere del prefijo del
    token (poco confiable: las credenciales de usuarios de prueba de
    Mercado Pago también empiezan por APP_USR-) — se lee `mp_live_mode`,
    que para cuentas OAuth viene directo de Mercado Pago en la respuesta del
    token, y para cuentas con token manual viejo se calculó una sola vez en
    la migración de datos (aproximación heredada)."""
    try:
        cuenta = company.mercadopago_cuenta
    except MercadoPagoCuenta.DoesNotExist:
        return None
    if cuenta.mp_live_mode is None:
        return None
    return "producción" if cuenta.mp_live_mode else "prueba"


def obtener_token_valido(company) -> str:
    """Access token vigente de la tienda, renovándolo si falta poco para que
    venza. `select_for_update()` (en su propia transacción: este helper se
    llama tanto desde dentro de un `atomic()` ya abierto como de afuera) para
    que dos requests concurrentes no renueven a la vez — el refresh_token
    ROTA en cada renovación, así que una renovación duplicada invalidaría la
    del otro request."""
    error_renovacion = None
    with transaction.atomic():
        try:
            cuenta = MercadoPagoCuenta.objects.select_for_update().get(tienda=company)
        except MercadoPagoCuenta.DoesNotExist:
            raise MercadoPagoError("Esta tienda no tiene conectada una cuenta de Mercado Pago.")
        if not cuenta.mp_access_token_cifrado:
            raise MercadoPagoError("Esta tienda no tiene conectada una cuenta de Mercado Pago.")

        vence_pronto = (
            cuenta.mp_token_expira_en is not None
            and cuenta.mp_token_expira_en - timezone.now() < MARGEN_RENOVACION
        )
        if vence_pronto and cuenta.mp_refresh_token_cifrado:
            # La desconexión por falla tiene que sobrevivir aunque esta
            # función termine lanzando un error: se captura y se relanza
            # DESPUÉS de salir del `atomic()` (si no, un error dentro del
            # bloque hace rollback de todo, incluida la desconexión misma).
            try:
                _renovar(cuenta)
            except MercadoPagoError as e:
                error_renovacion = e
            else:
                cuenta.refresh_from_db()

        token = None if error_renovacion else descifrar(bytes(cuenta.mp_access_token_cifrado))

    if error_renovacion:
        raise error_renovacion
    return token


def _desconectar_por_falla(cuenta, motivo):
    cuenta.tienda.acepta_pago_online = False
    cuenta.tienda.save(update_fields=['acepta_pago_online'])
    cuenta.mp_metodo_conexion = ''
    cuenta.save(update_fields=['mp_metodo_conexion'])
    logger.warning(
        "Cuenta de Mercado Pago de la tienda %s desconectada: %s", cuenta.tienda_id, motivo,
    )


def _renovar(cuenta):
    refresh_token = descifrar(bytes(cuenta.mp_refresh_token_cifrado))
    try:
        resp = requests.post(
            f"{API_BASE}/oauth/token",
            json={
                "client_id": settings.MP_CLIENT_ID,
                "client_secret": settings.MP_CLIENT_SECRET,
                "grant_type": "refresh_token",
                "refresh_token": refresh_token,
            },
            timeout=TIMEOUT,
        )
        resp.raise_for_status()
    except requests.RequestException:
        logger.exception("Error renovando el token de Mercado Pago (tienda %s)", cuenta.tienda_id)
        _desconectar_por_falla(cuenta, "falló la renovación del token")
        raise MercadoPagoError("No se pudo renovar la conexión con Mercado Pago.")

    _guardar_tokens(cuenta, resp.json())


def _guardar_tokens(cuenta, data):
    """Guarda la respuesta de /oauth/token (intercambio o renovación) cifrada."""
    cuenta.mp_access_token_cifrado = cifrar(data["access_token"])
    cuenta.mp_refresh_token_cifrado = cifrar(data["refresh_token"])
    cuenta.mp_token_expira_en = timezone.now() + timedelta(seconds=data["expires_in"])
    cuenta.mp_user_id = str(data.get("user_id", ""))
    cuenta.mp_public_key = data.get("public_key", "") or ""
    cuenta.mp_live_mode = bool(data.get("live_mode"))
    cuenta.save(update_fields=[
        'mp_access_token_cifrado', 'mp_refresh_token_cifrado', 'mp_token_expira_en',
        'mp_user_id', 'mp_public_key', 'mp_live_mode',
    ])


# ---- OAuth: conectar / desconectar ----

def url_autorizacion(state: str, code_challenge: str) -> str:
    """URL de Mercado Pago a la que se redirige al dueño de la tienda para
    que autorice la conexión. Host global (no hay uno específico de
    Colombia documentado)."""
    params = {
        "response_type": "code",
        "client_id": settings.MP_CLIENT_ID,
        "platform_id": "mp",
        "state": state,
        "redirect_uri": settings.MP_OAUTH_REDIRECT_URI,
        "code_challenge": code_challenge,
        "code_challenge_method": "S256",
    }
    return f"{AUTH_BASE}/authorization?{urlencode(params)}"


def intercambiar_code(code: str, code_verifier: str) -> dict:
    """Cambia el `code` de la autorización por el primer par de tokens.
    Devuelve el JSON completo de Mercado Pago (access_token, refresh_token,
    expires_in, user_id, public_key, live_mode).

    El `Client ID`/`Client Secret` de la aplicación viven solo en "Credenciales
    de producción" del panel de Mercado Pago, pero eso NO implica que cada
    conexión sea real: pasando `test_token: true` acá, Mercado Pago devuelve
    credenciales de prueba igual (documentado oficialmente). `MP_OAUTH_TEST_TOKEN`
    (bool, default False) es a propósito una bandera temporal para probar el
    flujo con cuentas de prueba sin arriesgar nada real — se saca cuando se
    pase a usar la app en serio."""
    body = {
        "client_id": settings.MP_CLIENT_ID,
        "client_secret": settings.MP_CLIENT_SECRET,
        "grant_type": "authorization_code",
        "code": code,
        "redirect_uri": settings.MP_OAUTH_REDIRECT_URI,
        "code_verifier": code_verifier,
    }
    if getattr(settings, "MP_OAUTH_TEST_TOKEN", False):
        body["test_token"] = "true"
    resp = requests.post(f"{API_BASE}/oauth/token", json=body, timeout=TIMEOUT)
    if not resp.ok:
        logger.error("Mercado Pago rechazó el intercambio OAuth: %s %s", resp.status_code, resp.text)
    resp.raise_for_status()
    return resp.json()


def conectar_cuenta(company, token_data: dict) -> MercadoPagoCuenta:
    """Crea/actualiza el MercadoPagoCuenta de la tienda con la respuesta de
    `intercambiar_code`, marcándola como conectada por OAuth."""
    cuenta, _ = MercadoPagoCuenta.objects.get_or_create(
        tienda=company, defaults={"creado_por": company.creator_user},
    )
    _guardar_tokens(cuenta, token_data)
    cuenta.mp_metodo_conexion = MercadoPagoCuenta.OAUTH
    cuenta.mp_conectado_en = timezone.now()
    cuenta.save(update_fields=['mp_metodo_conexion', 'mp_conectado_en'])
    return cuenta


def conectar_token_manual(company, access_token: str) -> MercadoPagoCuenta:
    """Respaldo: guarda un access_token pegado a mano ("Configuración
    avanzada"), sin refresh_token ni expiración (Mercado Pago no las da para
    un token suelto). `mp_live_mode` se calcula una vez, mismo criterio
    heredado que la migración de datos."""
    cuenta, _ = MercadoPagoCuenta.objects.get_or_create(
        tienda=company, defaults={"creado_por": company.creator_user},
    )
    cuenta.mp_access_token_cifrado = cifrar(access_token)
    cuenta.mp_refresh_token_cifrado = None
    cuenta.mp_token_expira_en = None
    cuenta.mp_live_mode = not access_token.startswith("TEST-")
    cuenta.mp_metodo_conexion = MercadoPagoCuenta.MANUAL
    cuenta.mp_conectado_en = timezone.now()
    cuenta.save(update_fields=[
        'mp_access_token_cifrado', 'mp_refresh_token_cifrado', 'mp_token_expira_en',
        'mp_live_mode', 'mp_metodo_conexion', 'mp_conectado_en',
    ])
    return cuenta


def desconectar_cuenta(company):
    MercadoPagoCuenta.objects.filter(tienda=company).update(
        mp_access_token_cifrado=None, mp_refresh_token_cifrado=None,
        mp_token_expira_en=None, mp_user_id='', mp_public_key='',
        mp_live_mode=None, mp_conectado_en=None, mp_metodo_conexion='',
    )


# ---- Checkout Pro ----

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
        headers={"Authorization": f"Bearer {obtener_token_valido(company)}"},
        timeout=TIMEOUT,
    )
    if not resp.ok:
        logger.error(
            "Mercado Pago rechazó la preferencia (tienda %s, pedido %s): %s %s",
            company.id, pedido.id, resp.status_code, resp.text,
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
        token = obtener_token_valido(company)
    except MercadoPagoError:
        return None
    try:
        resp = requests.get(
            f"{API_BASE}/v1/payments/{payment_id}",
            headers={"Authorization": f"Bearer {token}"},
            timeout=TIMEOUT,
        )
    except requests.RequestException:
        return None
    if not resp.ok:
        return None
    return resp.json()


def es_pago_aprobado(payment_data: dict) -> bool:
    return payment_data.get("status") == "approved"


# Estados finales de Mercado Pago: una vez acá, no cambian más. Todo lo demás
# ('pending', 'in_process', 'authorized', 'in_mediation', etc. — por ejemplo
# `status_detail: deferred_retry`, que puede tardar horas en resolverse) es
# provisorio: no hay que marcar el pedido como fallido todavía, porque puede
# terminar aprobado o rechazado más tarde y esa confirmación posterior tiene
# que poder seguir actualizándolo.
_ESTADOS_RECHAZADOS = {"rejected", "cancelled"}


def es_pago_rechazado(payment_data: dict) -> bool:
    return payment_data.get("status") in _ESTADOS_RECHAZADOS


# ---- Firma del webhook (x-signature / x-request-id) ----
#
# Algoritmo confirmado leyendo el código fuente real del validador oficial
# (mercadopago/webhook/validator.py, github.com/mercadopago/sdk-python,
# rama master) — no se adivinó ni se copió de documentación de terceros.
# No se agrega el SDK como dependencia solo por esto: es HMAC-SHA256 de un
# manifest corto, se reimplementa acá con hmac/hashlib del stdlib, mismo
# criterio de "este archivo no usa el SDK" que ya tenía el resto del
# archivo.

def _parsear_x_signature(header: str):
    ts, hashes = None, {}
    for part in header.split(","):
        if "=" not in part:
            continue
        key, _, value = part.partition("=")
        key, value = key.strip().lower(), value.strip()
        if key == "ts":
            ts = value
        elif key.startswith("v") and key[1:].isdigit():
            hashes[key] = value
    return ts, hashes


def validar_firma_webhook(x_signature, x_request_id, data_id, secret) -> bool:
    """True si la firma es válida. El manifest y el orden de sus campos son
    exactos al validador oficial: solo se incluyen los pares presentes,
    terminando siempre en ';'. `data_id` tiene que ser el query param
    `data.id` tal cual llega (sin transformarlo ni poner en minúsculas)."""
    if not x_signature:
        return False
    ts, hashes = _parsear_x_signature(x_signature)
    if ts is None or "v1" not in hashes:
        return False

    manifest = ""
    if data_id:
        manifest += f"id:{data_id};"
    if x_request_id:
        manifest += f"request-id:{x_request_id};"
    manifest += f"ts:{ts};"

    calculado = hmac.new(secret.encode(), manifest.encode(), hashlib.sha256).hexdigest()
    return hmac.compare_digest(calculado, hashes["v1"])
