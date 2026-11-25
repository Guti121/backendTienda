from decimal import Decimal
from unittest.mock import patch

from django.test import TestCase
from rest_framework.test import APIClient

from apps.base.tests.factories import make_company, make_product, make_tipo
from apps.pagos.models import PedidoDetalleModel, PedidoModel


class PedidoWebhookTest(TestCase):
    def setUp(self):
        self.company, self.creador = make_company()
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

    def _notificar(self, estado_pago="approved", payment_id="mp-123", referencia=None):
        referencia = referencia if referencia is not None else self.pedido.referencia_pago
        pago = {"id": payment_id, "status": estado_pago, "external_reference": self.pedido.referencia_pago}
        with patch("apps.pagos.api.views.mercadopago.consultar_pago", return_value=pago) as mock_consultar:
            r = self.client.post(
                f"/pagos/webhook/?referencia={referencia}&data.id={payment_id}",
                {"action": "payment.updated", "data": {"id": payment_id}},
                format="json",
            )
        return r, mock_consultar

    def test_webhook_aprobado_marca_pagado_y_descuenta_stock(self):
        r, _ = self._notificar(estado_pago="approved")
        self.assertEqual(r.status_code, 200, r.data)
        self.pedido.refresh_from_db()
        self.producto.refresh_from_db()
        self.assertEqual(self.pedido.estado, "pagado")
        self.assertIsNotNone(self.pedido.pagado_en)
        self.assertEqual(self.pedido.mercadopago_payment_id, "mp-123")
        self.assertEqual(self.producto.unidades_disponibles, 3)  # 5 - 2
        self.assertFalse(self.pedido.requiere_revision_stock)

    def test_webhook_rechazado_marca_fallido_sin_tocar_stock(self):
        r, _ = self._notificar(estado_pago="rejected")
        self.assertEqual(r.status_code, 200, r.data)
        self.pedido.refresh_from_db()
        self.producto.refresh_from_db()
        self.assertEqual(self.pedido.estado, "fallido")
        self.assertEqual(self.producto.unidades_disponibles, 5)

    def test_webhook_en_proceso_no_es_definitivo_sigue_pendiente(self):
        # Mercado Pago puede demorar la decisión (p. ej. status_detail
        # "deferred_retry") — no es un rechazo, no hay que marcarlo fallido
        # todavía: un webhook posterior tiene que poder confirmarlo o
        # rechazarlo de verdad.
        r, _ = self._notificar(estado_pago="in_process")
        self.assertEqual(r.status_code, 200, r.data)
        self.pedido.refresh_from_db()
        self.producto.refresh_from_db()
        self.assertEqual(self.pedido.estado, "pendiente")
        self.assertEqual(self.pedido.mercadopago_payment_id, "mp-123")
        self.assertEqual(self.producto.unidades_disponibles, 5)

    def test_webhook_en_proceso_luego_aprobado_se_confirma_bien(self):
        r1, _ = self._notificar(estado_pago="in_process", payment_id="mp-1")
        self.assertEqual(r1.status_code, 200, r1.data)
        self.pedido.refresh_from_db()
        self.assertEqual(self.pedido.estado, "pendiente")

        r2, _ = self._notificar(estado_pago="approved", payment_id="mp-1")
        self.assertEqual(r2.status_code, 200, r2.data)
        self.pedido.refresh_from_db()
        self.producto.refresh_from_db()
        self.assertEqual(self.pedido.estado, "pagado")
        self.assertEqual(self.producto.unidades_disponibles, 3)

    def test_pago_no_confirmable_400_no_muta_nada(self):
        # consultar_pago devuelve None: HTTP falló o el payment_id no
        # pertenece a la cuenta de esta tienda.
        with patch("apps.pagos.api.views.mercadopago.consultar_pago", return_value=None):
            r = self.client.post(
                f"/pagos/webhook/?referencia={self.pedido.referencia_pago}&data.id=mp-999",
                {}, format="json",
            )
        self.assertEqual(r.status_code, 400, r.data)
        self.pedido.refresh_from_db()
        self.assertEqual(self.pedido.estado, "pendiente")

    def test_external_reference_no_coincide_400(self):
        pago = {"id": "mp-1", "status": "approved", "external_reference": "OTRA-REFERENCIA"}
        with patch("apps.pagos.api.views.mercadopago.consultar_pago", return_value=pago):
            r = self.client.post(
                f"/pagos/webhook/?referencia={self.pedido.referencia_pago}&data.id=mp-1",
                {}, format="json",
            )
        self.assertEqual(r.status_code, 400, r.data)
        self.pedido.refresh_from_db()
        self.assertEqual(self.pedido.estado, "pendiente")

    def test_referencia_desconocida_404(self):
        r = self.client.post("/pagos/webhook/?referencia=PED-NO-EXISTE&data.id=mp-1", {}, format="json")
        self.assertEqual(r.status_code, 404, r.data)

    def test_sin_referencia_400(self):
        r = self.client.post("/pagos/webhook/", {}, format="json")
        self.assertEqual(r.status_code, 400, r.data)

    def test_notificacion_sin_payment_id_es_no_op(self):
        r = self.client.post(f"/pagos/webhook/?referencia={self.pedido.referencia_pago}", {}, format="json")
        self.assertEqual(r.status_code, 200, r.data)
        self.pedido.refresh_from_db()
        self.assertEqual(self.pedido.estado, "pendiente")

    def test_reintento_idempotente_no_vuelve_a_procesar(self):
        r1, _ = self._notificar(estado_pago="approved", payment_id="mp-1")
        self.assertEqual(r1.status_code, 200, r1.data)
        self.producto.refresh_from_db()
        stock_tras_primer_webhook = self.producto.unidades_disponibles

        r2, _ = self._notificar(estado_pago="approved", payment_id="mp-1")
        self.assertEqual(r2.status_code, 200, r2.data)
        self.producto.refresh_from_db()
        self.assertEqual(self.producto.unidades_disponibles, stock_tras_primer_webhook)

    def test_confirmacion_tardia_sobre_pedido_ya_cancelado_se_procesa_igual(self):
        # El pedido se auto-canceló por pendiente >30 min (expirar_pendientes)
        # antes de que llegara el webhook, pero el pago sí se aprobó: no se
        # puede perder la venta solo porque tardó en confirmarse.
        self.pedido.estado = "cancelado"
        self.pedido.save(update_fields=["estado"])

        r, _ = self._notificar(estado_pago="approved")
        self.assertEqual(r.status_code, 200, r.data)
        self.pedido.refresh_from_db()
        self.producto.refresh_from_db()
        self.assertEqual(self.pedido.estado, "pagado")
        self.assertEqual(self.producto.unidades_disponibles, 3)  # 5 - 2, sí se descuenta

    def test_pago_ya_pagado_no_se_reprocesa_aunque_llegue_otro_webhook(self):
        r1, _ = self._notificar(estado_pago="approved", payment_id="mp-1")
        self.assertEqual(r1.status_code, 200, r1.data)
        self.pedido.refresh_from_db()
        self.assertEqual(self.pedido.estado, "pagado")

        # Mercado Pago reintenta la misma notificación (o manda otra) sobre
        # un pedido que ya quedó "pagado" de verdad -> no-op, no "cancelado".
        r2, _ = self._notificar(estado_pago="approved", payment_id="mp-1")
        self.assertEqual(r2.status_code, 200, r2.data)
        self.pedido.refresh_from_db()
        self.assertEqual(self.pedido.estado, "pagado")

    def test_stock_insuficiente_al_confirmar_marca_requiere_revision(self):
        # Se vendió por otro lado mientras el pago estaba en curso.
        self.producto.unidades_disponibles = 1
        self.producto.save(update_fields=["unidades_disponibles"])

        r, _ = self._notificar(estado_pago="approved")
        self.assertEqual(r.status_code, 200, r.data)
        self.pedido.refresh_from_db()
        self.assertEqual(self.pedido.estado, "pagado")  # la plata ya entró, no se puede deshacer
        self.assertTrue(self.pedido.requiere_revision_stock)
