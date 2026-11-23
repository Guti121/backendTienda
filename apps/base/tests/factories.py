"""Helpers compartidos por la suite de tests (no es un módulo de tests)."""
import base64
from datetime import timedelta
from decimal import Decimal

from django.core.files.uploadedfile import SimpleUploadedFile
from django.utils import timezone

from apps.base.models import CustomUser, TipoUsuario, UserProfile
from apps.colletion.models import CategoryModel, DescuentoProducto, ProductModel, TallaModel, TypeProductModel
from apps.myStore.models import Company
from apps.shoppingcart.models import CajaModel

# PNG 1x1 válido (los serializers DRF validan que sea una imagen real).
_PNG_1x1 = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg=="
)


def png_file(name="img.png"):
    return SimpleUploadedFile(name, _PNG_1x1, content_type="image/png")


def make_user(username, tipo=TipoUsuario.CLIENTE, company=None):
    user = CustomUser.objects.create_user(
        username=username, email=f"{username}@test.com", password="pass12345",
        first_name=username.title(), last_name="Test",
    )
    UserProfile.objects.create(user=user, company=company, tipo_usuario=tipo)
    return user


def make_company(nombre="tiendatest", email="empresa@test.com", nit="900123"):
    creador = CustomUser.objects.create_user(
        username=f"creador_{nombre}", email=f"creador_{nombre}@test.com",
        password="pass12345", first_name="Cre", last_name="Ador",
    )
    company = Company.objects.create(
        nit=nit, company="Tienda Test", name=nombre, phone="123",
        email=email, direction="Calle 1", municipality="Bogota",
        creator_user=creador, url_logo=png_file("logo.png"),
    )
    UserProfile.objects.create(user=creador, company=company, tipo_usuario=TipoUsuario.CREATOR)
    return company, creador


def make_categoria(company, creador, nombre="General"):
    return CategoryModel.objects.create(
        nombre=nombre, tienda=company, creado_por=creador,
    )


def make_tipo(company, creador, nombre="General", categoria=None):
    return TypeProductModel.objects.create(
        tipo_producto=nombre, tienda=company, creado_por=creador, categoria=categoria,
    )


def make_product(company, creador, nombre="Producto A", stock=10, valor="1000",
                 valor_mayor="500", tipo=None, es_consignacion=False):
    tipo = tipo or make_tipo(company, creador)
    return ProductModel.objects.create(
        nombre=nombre, tipo_producto=tipo, detalles="x",
        valor_mayor=Decimal(valor_mayor), valor=Decimal(valor),
        unidades_disponibles=stock, tienda=company, creado_por=creador,
        es_consignacion=es_consignacion,
    )


def make_talla(producto, creador, talla="M", stock=5):
    """Crea una talla y recalcula el agregado del producto (igual que hacen
    las vistas reales — no depende de la señal, que usa on_commit y no corre
    dentro de un TestCase normal)."""
    t = TallaModel.objects.create(
        producto=producto, talla=talla, unidades_disponibles=stock,
        tienda=producto.tienda, creado_por=creador,
    )
    producto.recalcular_stock()
    return t


def make_caja(company, creador, monto_apertura="0"):
    """Abre una caja (facturar ahora requiere una abierta)."""
    return CajaModel.objects.create(
        monto_apertura=Decimal(monto_apertura), tienda=company, creado_por=creador,
    )


def make_pedido(company, estado="pendiente", referencia=None):
    """Pedido online mínimo (sin detalles) para tests que no necesitan el
    carrito completo."""
    from apps.pagos.models import PedidoModel
    return PedidoModel.objects.create(
        estado=estado, cliente_nombre="Cliente Demo", cliente_telefono="3000000000",
        subtotal=Decimal("10000"), total=Decimal("10000"),
        referencia_pago=referencia or f"PED-TEST-{company.id}-{PedidoModel.objects.count()}",
        tienda=company, creado_por=company.creator_user,
    )


def make_descuento(producto, creador, porcentaje="10", dias=7, activo=True, inicio=None):
    inicio = inicio or timezone.now()
    return DescuentoProducto.objects.create(
        producto=producto, porcentaje=Decimal(porcentaje),
        fecha_inicio=inicio, fecha_fin=inicio + timedelta(days=dias),
        activo=activo, tienda=producto.tienda, creado_por=creador,
    )
