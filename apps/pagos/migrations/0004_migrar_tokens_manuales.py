"""Crea un MercadoPagoCuenta para cada tienda que ya tenía un access_token
manual pegado (Company.mercadopago_access_token_cifrado), con
mp_metodo_conexion='manual' — para que siga funcionando igual tras la
migración a OAuth. El valor cifrado se copia tal cual (Fernet no necesita
re-cifrarse); el campo viejo en Company se deja intacto, código nuevo ya no
lo lee.

mp_live_mode se calcula UNA sola vez acá, con el mismo criterio heredado que
usaba mercadopago.py::modo() (prefijo TEST- del token) — es una aproximación
conocida, ya no se recalcula en cada request.
"""
from django.db import migrations


def migrar_tokens_manuales(apps, schema_editor):
    Company = apps.get_model('myStore', 'Company')
    MercadoPagoCuenta = apps.get_model('pagos', 'MercadoPagoCuenta')

    from apps.pagos.crypto import descifrar

    qs = Company.objects.exclude(mercadopago_access_token_cifrado=None)
    for company in qs:
        token_cifrado = bytes(company.mercadopago_access_token_cifrado)
        try:
            token_plano = descifrar(token_cifrado)
        except Exception:
            # Token cifrado con una llave distinta a la actual (PAGOS_ENCRYPTION_KEY
            # cambió) o corrupto: no se puede saber el modo, se deja en None.
            live_mode = None
        else:
            live_mode = not token_plano.startswith("TEST-")

        MercadoPagoCuenta.objects.create(
            tienda=company,
            mp_access_token_cifrado=token_cifrado,
            mp_metodo_conexion='manual',
            mp_live_mode=live_mode,
            creado_por=company.creator_user,
        )


def revertir(apps, schema_editor):
    MercadoPagoCuenta = apps.get_model('pagos', 'MercadoPagoCuenta')
    MercadoPagoCuenta.objects.filter(mp_metodo_conexion='manual').delete()


class Migration(migrations.Migration):

    dependencies = [
        ('pagos', '0003_mercadopago_cuenta'),
    ]

    operations = [
        migrations.RunPython(migrar_tokens_manuales, revertir),
    ]
