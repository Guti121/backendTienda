from decimal import Decimal

from django.test import TestCase
from rest_framework.test import APIClient

from apps.base.tests.factories import make_company, make_product, make_tipo
from apps.pagos.api.views import crear_factura_desde_pedido
from apps.pagos.models import PedidoDetalleModel, PedidoModel
from apps.shoppingcart.models import Factura


class PedidoOnlineDespachoFlujoTest(TestCase):
    """Seguimiento de despacho para pedidos online — a diferencia de contra
    entrega/WhatsApp, acá la factura YA existe desde que el pedido entra a
    este seguimiento (se creó en el webhook de pago, no en ningún paso de
    este flujo) — por eso varios de estos tests prueban justamente que
    nada de lo de abajo vuelva a facturar ni a tocar stock."""

    def setUp(self):
        self.company, self.creador = make_company()
        self.tipo = make_tipo(self.company, self.creador)
        self.producto = make_product(
            self.company, self.creador, valor="10000", stock=5, tipo=self.tipo,
        )
        self.pedido = PedidoModel.objects.create(
            estado="pagado", origen="online", estado_entrega="pendiente",
            cliente_nombre="Juan Cliente", cliente_telefono="3001234567",
            subtotal=Decimal("20000"), total=Decimal("20000"), referencia_pago="PED-ONL-1",
            tienda=self.company, creado_por=self.creador,
        )
        self.detalle = PedidoDetalleModel.objects.create(
            pedido=self.pedido, producto=self.producto, nombre_producto=self.producto.nombre,
            cantidad=2, valor_und=Decimal("10000"), subtotal=Decimal("20000"),
            tienda=self.company, creado_por=self.creador,
        )
        # Mismo momento que el webhook: el stock YA se descontó de verdad
        # (5 - 2 = 3) y la factura YA existe antes de que arranque el
        # seguimiento de despacho.
        self.producto.unidades_disponibles = 3
        self.producto.save(update_fields=["unidades_disponibles"])
        crear_factura_desde_pedido(self.pedido, metodo_pago="mercadopago")
        self.pedido.save(update_fields=["factura"])

        self.client = APIClient()
        self.client.force_authenticate(self.creador)

    def test_empaquetar_no_toca_stock_ni_factura(self):
        r = self.client.post(f"/pagos/{self.pedido.id}/online/empaquetar/")
        self.assertEqual(r.status_code, 200, r.data)
        self.pedido.refresh_from_db()
        self.assertEqual(self.pedido.estado_entrega, "empaquetando")
        self.producto.refresh_from_db()
        self.assertEqual(self.producto.unidades_disponibles, 3)  # intacto
        self.assertEqual(Factura.objects.filter(tienda=self.company).count(), 1)  # sigue siendo una sola

    def test_empaquetar_bloqueado_si_requiere_revision_stock(self):
        self.pedido.requiere_revision_stock = True
        self.pedido.save(update_fields=["requiere_revision_stock"])
        r = self.client.post(f"/pagos/{self.pedido.id}/online/empaquetar/")
        self.assertEqual(r.status_code, 400, r.data)
        self.pedido.refresh_from_db()
        self.assertEqual(self.pedido.estado_entrega, "pendiente")  # no avanzó

    def test_no_hay_endpoint_de_hablando_para_online(self):
        r = self.client.post(f"/pagos/{self.pedido.id}/online/hablando/")
        self.assertEqual(r.status_code, 404)

    def test_flujo_completo_entregar_no_duplica_factura(self):
        self.client.post(f"/pagos/{self.pedido.id}/online/empaquetar/")
        r = self.client.post(
            f"/pagos/{self.pedido.id}/online/despachar/",
            {"transportadora": "servientrega", "numero_guia": "GUIA-ONL-1"}, format="json",
        )
        self.assertEqual(r.status_code, 200, r.data)
        self.pedido.refresh_from_db()
        self.assertEqual(self.pedido.estado_entrega, "despachado")

        r2 = self.client.post(f"/pagos/{self.pedido.id}/online/entregar/")
        self.assertEqual(r2.status_code, 200, r2.data)
        self.pedido.refresh_from_db()
        self.assertEqual(self.pedido.estado_entrega, "entregado")
        self.assertEqual(Factura.objects.filter(tienda=self.company).count(), 1)  # sigue siendo una sola

    def test_editar_detalles_bloqueado_aunque_este_en_pendiente(self):
        # El caso crítico: "pendiente" para online ya tiene factura desde
        # el primer instante — no debe poder editarse nunca.
        r = self.client.patch(
            f"/pagos/{self.pedido.id}/online/",
            {"detalles": [{"id": self.detalle.id, "cantidad": 1}]}, format="json",
        )
        self.assertEqual(r.status_code, 400, r.data)
        self.detalle.refresh_from_db()
        self.assertEqual(self.detalle.cantidad, 2)  # intacto

    def test_eliminar_bloqueado_porque_ya_hay_factura(self):
        r = self.client.delete(f"/pagos/{self.pedido.id}/online/")
        self.assertEqual(r.status_code, 409, r.data)
        self.assertTrue(PedidoModel.objects.filter(pk=self.pedido.pk).exists())

    def test_ver_pedido_online_por_la_url_de_detalle_compartida(self):
        r = self.client.get(f"/pagos/{self.pedido.id}/online/")
        self.assertEqual(r.status_code, 200, r.data)
        self.assertEqual(r.data["id"], self.pedido.id)


class PedidoOnlineDespachoListadoTest(TestCase):
    def setUp(self):
        self.company, self.creador = make_company()
        self.tipo = make_tipo(self.company, self.creador)
        self.producto = make_product(self.company, self.creador, valor="10000", stock=5, tipo=self.tipo)
        self.client = APIClient()
        self.client.force_authenticate(self.creador)

    def _crear_pedido(self, estado_entrega, requiere_revision_stock=False, referencia="PED-ONL-L1"):
        pedido = PedidoModel.objects.create(
            estado="pagado", origen="online", estado_entrega=estado_entrega,
            requiere_revision_stock=requiere_revision_stock,
            cliente_nombre="Juan Cliente", cliente_telefono="3001234567",
            subtotal=Decimal("10000"), total=Decimal("10000"), referencia_pago=referencia,
            tienda=self.company, creado_por=self.creador,
        )
        PedidoDetalleModel.objects.create(
            pedido=pedido, producto=self.producto, nombre_producto=self.producto.nombre,
            cantidad=1, valor_und=Decimal("10000"), subtotal=Decimal("10000"),
            tienda=self.company, creado_por=self.creador,
        )
        return pedido

    def test_lista_excluye_requiere_revision_stock(self):
        listo = self._crear_pedido("pendiente", referencia="PED-ONL-OK")
        con_problema = self._crear_pedido(
            "pendiente", requiere_revision_stock=True, referencia="PED-ONL-PROBLEMA",
        )
        r = self.client.get("/pagos/online/?fase=pendientes")
        self.assertEqual(r.status_code, 200, r.data)
        ids = {p["id"] for p in r.data["results"]}
        self.assertIn(listo.id, ids)
        self.assertNotIn(con_problema.id, ids)

    def test_lista_despachados_separada_de_pendientes(self):
        pendiente = self._crear_pedido("empaquetando", referencia="PED-ONL-P1")
        despachado = self._crear_pedido("despachado", referencia="PED-ONL-D1")

        r = self.client.get("/pagos/online/?fase=pendientes")
        ids = {p["id"] for p in r.data["results"]}
        self.assertIn(pendiente.id, ids)
        self.assertNotIn(despachado.id, ids)

        r2 = self.client.get("/pagos/online/?fase=despachados")
        ids2 = {p["id"] for p in r2.data["results"]}
        self.assertIn(despachado.id, ids2)
        self.assertNotIn(pendiente.id, ids2)
