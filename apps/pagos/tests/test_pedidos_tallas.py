"""Pedidos online con productos que manejan tallas: se valida y descuenta la
talla exacta, igual que Facturar."""
from decimal import Decimal
from unittest.mock import patch

from django.core.cache import cache
from django.test import TestCase
from rest_framework.test import APIClient

from apps.base.tests.factories import make_company, make_product, make_talla, make_tipo
from apps.pagos.models import PedidoModel

_CHECKOUT_URL = "https://www.mercadopago.com/checkout/fake"


def _habilitar_pago_online(company):
    company.acepta_pago_online = True
    company.save(update_fields=["acepta_pago_online"])


def _producto_publicado_con_talla(company, creador, tipo):
    p = make_product(company, creador, nombre="Jean Pedido", valor="100000", stock=0, tipo=tipo)
    p.publicar = True
    p.save(update_fields=["publicar"])
    talla = make_talla(p, creador, "M", stock=4)
    return p, talla


@patch("apps.pagos.api.views.mercadopago.crear_preferencia", return_value=_CHECKOUT_URL)
class PedidoConTallaCreateTest(TestCase):
    def setUp(self):
        # PedidoCreateView es anónima y pasa por PagosAnonRateThrottle (scope
        # 'pagos', 20/min) — ese cache es un recurso de proceso, no se revierte
        # con la transacción de cada test; sin esto, los pedidos anónimos que
        # ya se crearon en otros archivos de este mismo run pueden dejar a
        # este test sin cupo y tirar 429 en vez del 400 que se está probando.
        cache.clear()
        self.company, self.creador = make_company()
        _habilitar_pago_online(self.company)
        self.tipo = make_tipo(self.company, self.creador)
        self.producto, self.talla = _producto_publicado_con_talla(self.company, self.creador, self.tipo)
        self.client = APIClient()

    def _payload(self, cantidad=1, talla_id="__default__"):
        detalle = {"producto": self.producto.id, "cantidad": cantidad}
        if talla_id != "__default__":
            if talla_id is not None:
                detalle["talla"] = talla_id
        else:
            detalle["talla"] = self.talla.id
        return {
            "cliente_nombre": "Cliente Test", "cliente_telefono": "3000000000",
            "cliente_email": "cliente@example.com",
            "detalles": [detalle],
        }

    def test_crea_pedido_con_talla_ok(self, mock_crear):
        r = self.client.post(f"/pagos/{self.company.name}/crear/", self._payload(), format="json")
        self.assertEqual(r.status_code, 201, r.data)
        pedido = PedidoModel.objects.get()
        detalle = pedido.detalles.get()
        self.assertEqual(detalle.talla_id, self.talla.id)
        self.assertEqual(detalle.talla_nombre, "M")
        # No se descuenta stock al crear el pedido, solo al confirmarse el pago.
        self.talla.refresh_from_db()
        self.assertEqual(self.talla.unidades_disponibles, 4)

    def test_sin_talla_400(self, mock_crear):
        r = self.client.post(f"/pagos/{self.company.name}/crear/", self._payload(talla_id=None), format="json")
        self.assertEqual(r.status_code, 400, r.data)
        self.assertEqual(PedidoModel.objects.count(), 0)

    def test_talla_sin_stock_suficiente_400(self, mock_crear):
        r = self.client.post(f"/pagos/{self.company.name}/crear/", self._payload(cantidad=10), format="json")
        self.assertEqual(r.status_code, 400, r.data)


class PedidoConTallaWebhookTest(TestCase):
    def setUp(self):
        self.company, self.creador = make_company()
        self.tipo = make_tipo(self.company, self.creador)
        self.producto, self.talla = _producto_publicado_con_talla(self.company, self.creador, self.tipo)
        self.pedido = PedidoModel.objects.create(
            estado="pendiente", cliente_nombre="x", cliente_telefono="1",
            subtotal=Decimal("100000"), total=Decimal("100000"), referencia_pago="PED-TALLA-1",
            tienda=self.company, creado_por=self.creador,
        )
        from apps.pagos.models import PedidoDetalleModel
        PedidoDetalleModel.objects.create(
            pedido=self.pedido, producto=self.producto, nombre_producto=self.producto.nombre,
            talla=self.talla, talla_nombre=self.talla.talla,
            cantidad=2, valor_und=Decimal("100000"), subtotal=Decimal("200000"),
            tienda=self.company, creado_por=self.creador,
        )
        self.client = APIClient()

    def _confirmar(self):
        pago = {"id": "mp-1", "status": "approved", "external_reference": self.pedido.referencia_pago}
        with patch("apps.pagos.api.views.mercadopago.consultar_pago", return_value=pago):
            return self.client.post(
                f"/pagos/webhook/?referencia={self.pedido.referencia_pago}&data.id=mp-1",
                {}, format="json",
            )

    def test_confirmar_pago_descuenta_la_talla_correcta(self):
        r = self._confirmar()
        self.assertEqual(r.status_code, 200, r.data)
        self.pedido.refresh_from_db()
        self.talla.refresh_from_db()
        self.producto.refresh_from_db()
        self.assertEqual(self.pedido.estado, "pagado")
        self.assertEqual(self.talla.unidades_disponibles, 2)  # 4 - 2
        self.assertEqual(self.producto.unidades_disponibles, 2)
        self.assertFalse(self.pedido.requiere_revision_stock)
