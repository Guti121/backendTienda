"""Validación de x-signature del webhook: capa extra sobre la confirmación
por API (que sigue haciéndose igual) — opcional, solo se activa si
MP_WEBHOOK_SECRET está configurada."""
import hashlib
import hmac
import time
from decimal import Decimal
from unittest.mock import patch

from django.test import TestCase, override_settings
from rest_framework.test import APIClient

from apps.base.tests.factories import make_company, make_product, make_tipo
from apps.pagos.models import PedidoDetalleModel, PedidoModel

_SECRET = "una-clave-secreta-de-prueba"


def _firmar(data_id, request_id, ts, secret=_SECRET):
    manifest = f"id:{data_id};request-id:{request_id};ts:{ts};"
    return hmac.new(secret.encode(), manifest.encode(), hashlib.sha256).hexdigest()


class WebhookFirmaTest(TestCase):
    def setUp(self):
        self.company, self.creador = make_company()
        self.tipo = make_tipo(self.company, self.creador)
        self.producto = make_product(self.company, self.creador, valor="10000", stock=5, tipo=self.tipo)
        self.pedido = PedidoModel.objects.create(
            estado="pendiente", cliente_nombre="x", cliente_telefono="1",
            subtotal=Decimal("10000"), total=Decimal("10000"), referencia_pago="PED-FIRMA-1",
            tienda=self.company, creado_por=self.creador,
        )
        PedidoDetalleModel.objects.create(
            pedido=self.pedido, producto=self.producto, nombre_producto=self.producto.nombre,
            cantidad=2, valor_und=Decimal("10000"), subtotal=Decimal("20000"),
            tienda=self.company, creado_por=self.creador,
        )
        self.client = APIClient()

    def _notificar(self, payment_id="mp-1", x_signature=None, x_request_id="req-1"):
        pago = {"id": payment_id, "status": "approved", "external_reference": self.pedido.referencia_pago}
        headers = {}
        if x_signature is not None:
            headers["HTTP_X_SIGNATURE"] = x_signature
        if x_request_id is not None:
            headers["HTTP_X_REQUEST_ID"] = x_request_id
        with patch("apps.pagos.api.views.mercadopago.consultar_pago", return_value=pago):
            return self.client.post(
                f"/pagos/webhook/?referencia={self.pedido.referencia_pago}&data.id={payment_id}",
                {}, format="json", **headers,
            )

    @override_settings(MP_WEBHOOK_SECRET=_SECRET)
    def test_firma_valida_se_acepta(self):
        ts = str(int(time.time()))
        hash_v1 = _firmar("mp-1", "req-1", ts)
        r = self._notificar(x_signature=f"ts={ts},v1={hash_v1}")
        self.assertEqual(r.status_code, 200, r.data)
        self.pedido.refresh_from_db()
        self.assertEqual(self.pedido.estado, "pagado")

    @override_settings(MP_WEBHOOK_SECRET=_SECRET)
    def test_firma_invalida_se_rechaza_sin_tocar_el_pedido(self):
        r = self._notificar(x_signature="ts=123,v1=hashincorrecto")
        self.assertEqual(r.status_code, 401, r.data)
        self.pedido.refresh_from_db()
        self.assertEqual(self.pedido.estado, "pendiente")

    @override_settings(MP_WEBHOOK_SECRET=_SECRET)
    def test_sin_header_de_firma_se_rechaza(self):
        r = self._notificar(x_signature=None)
        self.assertEqual(r.status_code, 401, r.data)

    @override_settings(MP_WEBHOOK_SECRET=None)
    def test_sin_secreto_configurado_sigue_funcionando_sin_validar(self):
        # Mismo comportamiento que antes de esta feature: la confirmación
        # por API sigue siendo la que manda.
        r = self._notificar(x_signature=None)
        self.assertEqual(r.status_code, 200, r.data)
        self.pedido.refresh_from_db()
        self.assertEqual(self.pedido.estado, "pagado")


class ValidarFirmaWebhookUnitTest(TestCase):
    """Unitario directo sobre `mercadopago.validar_firma_webhook`, sin pasar
    por la vista — confirma el manifest exacto (id/request-id/ts, en ese
    orden, terminando en ';')."""

    def test_manifest_exacto(self):
        from apps.pagos.mercadopago import validar_firma_webhook

        ts = "1700000000"
        manifest = "id:abc;request-id:req-1;ts:1700000000;"
        hash_v1 = hmac.new(_SECRET.encode(), manifest.encode(), hashlib.sha256).hexdigest()
        self.assertTrue(validar_firma_webhook(f"ts={ts},v1={hash_v1}", "req-1", "abc", _SECRET))

    def test_sin_request_id_omite_ese_par(self):
        from apps.pagos.mercadopago import validar_firma_webhook

        ts = "1700000000"
        manifest = "id:abc;ts:1700000000;"
        hash_v1 = hmac.new(_SECRET.encode(), manifest.encode(), hashlib.sha256).hexdigest()
        self.assertTrue(validar_firma_webhook(f"ts={ts},v1={hash_v1}", None, "abc", _SECRET))
