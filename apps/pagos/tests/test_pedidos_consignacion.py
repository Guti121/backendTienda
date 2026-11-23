"""Pedidos online de un producto de consignación: se puede pedir sin
importar el stock, y el webhook no lo descuenta al confirmarse el pago."""
from decimal import Decimal
from unittest.mock import patch

from django.test import TestCase
from rest_framework.test import APIClient

from apps.base.tests.factories import make_company, make_product, make_tipo
from apps.pagos.crypto import cifrar
from apps.pagos.models import PedidoDetalleModel, PedidoModel

_CHECKOUT_URL = "https://www.mercadopago.com/checkout/fake"


def _producto_consignacion_publicado(company, creador, tipo):
    p = make_product(
        company, creador, nombre="Chaqueta Pedido", valor="100000", stock=0,
        tipo=tipo, es_consignacion=True,
    )
    p.publicar = True
    p.save(update_fields=["publicar"])
    return p


@patch("apps.pagos.api.views.mercadopago.crear_preferencia", return_value=_CHECKOUT_URL)
class PedidoConsignacionCreateTest(TestCase):
    def setUp(self):
        self.company, self.creador = make_company()
        self.company.acepta_pago_online = True
        self.company.mercadopago_access_token_cifrado = cifrar("TEST-demo-token")
        self.company.save(update_fields=["acepta_pago_online", "mercadopago_access_token_cifrado"])
        self.tipo = make_tipo(self.company, self.creador)
        self.producto = _producto_consignacion_publicado(self.company, self.creador, self.tipo)
        self.client = APIClient()

    def test_se_puede_pedir_aunque_el_stock_marque_cero(self, mock_crear):
        payload = {
            "cliente_nombre": "Cliente Test", "cliente_telefono": "3000000000",
            "detalles": [{"producto": self.producto.id, "cantidad": 50}],
        }
        r = self.client.post(f"/pagos/{self.company.name}/crear/", payload, format="json")
        self.assertEqual(r.status_code, 201, r.data)


class PedidoConsignacionWebhookTest(TestCase):
    def setUp(self):
        self.company, self.creador = make_company()
        self.company.mercadopago_access_token_cifrado = cifrar("TEST-demo-token")
        self.company.save(update_fields=["mercadopago_access_token_cifrado"])
        self.tipo = make_tipo(self.company, self.creador)
        self.producto = _producto_consignacion_publicado(self.company, self.creador, self.tipo)
        self.pedido = PedidoModel.objects.create(
            estado="pendiente", cliente_nombre="x", cliente_telefono="1",
            subtotal=Decimal("100000"), total=Decimal("100000"), referencia_pago="PED-CONS-1",
            tienda=self.company, creado_por=self.creador,
        )
        PedidoDetalleModel.objects.create(
            pedido=self.pedido, producto=self.producto, nombre_producto=self.producto.nombre,
            cantidad=10, valor_und=Decimal("100000"), subtotal=Decimal("1000000"),
            tienda=self.company, creado_por=self.creador,
        )
        self.client = APIClient()

    def test_confirmar_pago_no_descuenta_ni_falla(self):
        pago = {"id": "mp-1", "status": "approved", "external_reference": self.pedido.referencia_pago}
        with patch("apps.pagos.api.views.mercadopago.consultar_pago", return_value=pago):
            r = self.client.post(
                f"/pagos/webhook/?referencia={self.pedido.referencia_pago}&data.id=mp-1",
                {}, format="json",
            )
        self.assertEqual(r.status_code, 200, r.data)
        self.pedido.refresh_from_db()
        self.producto.refresh_from_db()
        self.assertEqual(self.pedido.estado, "pagado")
        self.assertFalse(self.pedido.requiere_revision_stock)
        self.assertEqual(self.producto.unidades_disponibles, 0)  # sin tocar
