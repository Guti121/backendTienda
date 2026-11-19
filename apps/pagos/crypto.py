"""Cifrado del access_token de Mercado Pago de cada tienda.

No existía cifrado de campos en el proyecto (`cryptography` solo aparecía
transitivo, nunca importado por `apps/`). `Fernet` es simétrico y suficiente
acá: solo el propio backend necesita volver a leer el token en texto plano
para llamar a la API de Mercado Pago.

Rotación de la llave `PAGOS_ENCRYPTION_KEY`: fuera de alcance. Si se rota,
todo lo cifrado con la anterior queda ilegible y cada tienda debe repegar su
access_token de Mercado Pago.
"""
from cryptography.fernet import Fernet
from django.conf import settings
from django.core.exceptions import ImproperlyConfigured


def _fernet() -> Fernet:
    key = getattr(settings, "PAGOS_ENCRYPTION_KEY", None)
    if not key:
        raise ImproperlyConfigured("Falta la variable de entorno PAGOS_ENCRYPTION_KEY")
    return Fernet(key.encode() if isinstance(key, str) else key)


def cifrar(valor_plano: str) -> bytes:
    return _fernet().encrypt(valor_plano.encode())


def descifrar(valor_cifrado: bytes) -> str:
    return _fernet().decrypt(bytes(valor_cifrado)).decode()
