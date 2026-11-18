import hashlib
from decimal import Decimal

from django.test import TestCase
from rest_framework.test import APIClient

from apps.base.tests.factories import make_company, make_product, make_tipo
from apps.pagos.models import PedidoDetalleModel, PedidoModel

P_CUST_ID = "12345"
P_KEY = "llave-privada-de-prueba"


def _firmar(**campos):
    return hashlib.sha256("^".join([
        P_CUST_ID, P_KEY,
        str(campos.get("x_ref_payco", "")), str(campos.get("x_transaction_id", "")),
        str(campos.get("x_amount", "")), str(campos.get("x_currency_code", "")),
    ]).encode()).hexdigest()


def _payload(referencia, estado="1", ref_payco="rp-1", transaction_id="tx-1", amount="10000"):
    campos = dict(x_ref_payco=ref_payco, x_transaction_id=transaction_id,
                  x_amount=amount, x_currency_code="COP")
    return {
        **campos,
        "x_extra1": referencia,
        "x_cod_transaction_state": estado,
        "x_signature": _firmar(**campos),
    }


class PedidoWebhookTest(TestCase):
    def setUp(self):
        self.company, self.creador = make_company()
        self.company.epayco_p_cust_id_cliente = P_CUST_ID
        self.company.epayco_p_key = P_KEY
        self.company.save(update_fields=["epayco_p_cust_id_cliente", "epayco_p_key"])
        self.tipo = make_tipo(self.company, self.creador)
        self.producto = make_product(self.company, self.creador, valor="10000", stock=5, tipo=self.tipo)
        self.pedido = PedidoModel.objects.create(
            estado="pendiente", cliente_nombre="x", cliente_telefono="1",
            subtotal=Decimal("10000"), total=Decimal("10000"), referencia_pago="PED-TEST-1",
            tienda=self.company, creado_por=self.creador,
        )
        PedidoDetalleModel.objects.create(
            pedido=self.pedido, producto=self.producto, nombre_producto=self.producto.nombre,
            cantidad=2, valor_und=Decimal("10000"), subtotal=Decimal("20000"),
            tienda=self.company, creado_por=self.creador,
        )
        self.client = APIClient()

    def test_webhook_aprobado_marca_pagado_y_descuenta_stock(self):
        r = self.client.post("/pagos/webhook/", _payload(self.pedido.referencia_pago), format="json")
        self.assertEqual(r.status_code, 200, r.data)
        self.pedido.refresh_from_db()
        self.producto.refresh_from_db()
        self.assertEqual(self.pedido.estado, "pagado")
        self.assertIsNotNone(self.pedido.pagado_en)
        self.assertEqual(self.producto.unidades_disponibles, 3)  # 5 - 2
        self.assertFalse(self.pedido.requiere_revision_stock)

    def test_webhook_rechazado_marca_fallido_sin_tocar_stock(self):
        r = self.client.post("/pagos/webhook/", _payload(self.pedido.referencia_pago, estado="2"), format="json")
        self.assertEqual(r.status_code, 200, r.data)
        self.pedido.refresh_from_db()
        self.producto.refresh_from_db()
        self.assertEqual(self.pedido.estado, "fallido")
        self.assertEqual(self.producto.unidades_disponibles, 5)

    def test_firma_invalida_400_no_muta_nada(self):
        payload = _payload(self.pedido.referencia_pago)
        payload["x_signature"] = "firma-invalida"
        r = self.client.post("/pagos/webhook/", payload, format="json")
        self.assertEqual(r.status_code, 400, r.data)
        self.pedido.refresh_from_db()
        self.assertEqual(self.pedido.estado, "pendiente")

    def test_referencia_desconocida_404(self):
        r = self.client.post("/pagos/webhook/", _payload("PED-NO-EXISTE"), format="json")
        self.assertEqual(r.status_code, 404, r.data)

    def test_reintento_idempotente_no_vuelve_a_procesar(self):
        r1 = self.client.post("/pagos/webhook/", _payload(self.pedido.referencia_pago), format="json")
        self.assertEqual(r1.status_code, 200, r1.data)
        self.producto.refresh_from_db()
        stock_tras_primer_webhook = self.producto.unidades_disponibles

        r2 = self.client.post("/pagos/webhook/", _payload(self.pedido.referencia_pago), format="json")
        self.assertEqual(r2.status_code, 200, r2.data)
        self.producto.refresh_from_db()
        self.assertEqual(self.producto.unidades_disponibles, stock_tras_primer_webhook)

    def test_stock_insuficiente_al_confirmar_marca_requiere_revision(self):
        # Se vendió por otro lado mientras el pago estaba en curso.
        self.producto.unidades_disponibles = 1
        self.producto.save(update_fields=["unidades_disponibles"])

        r = self.client.post("/pagos/webhook/", _payload(self.pedido.referencia_pago), format="json")
        self.assertEqual(r.status_code, 200, r.data)
        self.pedido.refresh_from_db()
        self.assertEqual(self.pedido.estado, "pagado")  # la plata ya entró, no se puede deshacer
        self.assertTrue(self.pedido.requiere_revision_stock)
