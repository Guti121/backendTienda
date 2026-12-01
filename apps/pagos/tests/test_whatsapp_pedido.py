from decimal import Decimal

from django.core.cache import cache
from django.test import TestCase
from rest_framework.test import APIClient

from apps.base.tests.factories import make_company, make_product, make_tipo
from apps.pagos.models import PedidoDetalleModel, PedidoModel
from apps.shoppingcart.models import Factura, FacturaDetalle


def _producto_publicado(company, creador, **kwargs):
    p = make_product(company, creador, **kwargs)
    p.publicar = True
    p.save(update_fields=["publicar"])
    return p


class PedidoCrearWhatsappTest(TestCase):
    def setUp(self):
        # Vista anónima regulada por PagosAnonRateThrottle (scope 'pagos').
        cache.clear()
        self.company, self.creador = make_company()
        self.tipo = make_tipo(self.company, self.creador)
        self.client = APIClient()

    def _payload(self, producto, cantidad=1, **extra):
        data = {
            "cliente_nombre": "Juan Cliente",
            "cliente_telefono": "3001234567",
            "cliente_email": "juan@example.com",
            "cliente_direccion": "Calle falsa 123",
            "cliente_ciudad": "Bogotá",
            "detalles": [{"producto": producto.id, "cantidad": cantidad}],
        }
        data.update(extra)
        return data

    def test_crear_pedido_whatsapp_ok_sin_ningun_flag_de_tienda(self):
        # A propósito NO se activa acepta_pago_online ni acepta_contra_entrega
        # — este origen no depende de ningún toggle de la tienda.
        p = _producto_publicado(self.company, self.creador, valor="10000", stock=5, tipo=self.tipo)
        r = self.client.post(f"/pagos/{self.company.name}/crear-whatsapp/", self._payload(p), format="json")
        self.assertEqual(r.status_code, 201, r.data)
        pedido = PedidoModel.objects.get()
        self.assertEqual(pedido.origen, "whatsapp")
        self.assertEqual(pedido.estado, "pendiente")
        self.assertEqual(pedido.estado_entrega, "pendiente")

    def test_no_decrementa_stock_al_crear(self):
        p = _producto_publicado(self.company, self.creador, valor="10000", stock=5, tipo=self.tipo)
        self.client.post(f"/pagos/{self.company.name}/crear-whatsapp/", self._payload(p), format="json")
        p.refresh_from_db()
        self.assertEqual(p.unidades_disponibles, 5)

    def test_stock_insuficiente_400_no_crea_nada(self):
        p = _producto_publicado(self.company, self.creador, valor="10000", stock=1, tipo=self.tipo)
        r = self.client.post(
            f"/pagos/{self.company.name}/crear-whatsapp/", self._payload(p, cantidad=5), format="json",
        )
        self.assertEqual(r.status_code, 400, r.data)
        self.assertFalse(PedidoModel.objects.exists())


class PedidoWhatsappFlujoTest(TestCase):
    def setUp(self):
        self.company, self.creador = make_company()
        self.tipo = make_tipo(self.company, self.creador)
        self.producto = make_product(
            self.company, self.creador, valor="10000", stock=5, tipo=self.tipo,
        )
        self.pedido = PedidoModel.objects.create(
            estado="pendiente", origen="whatsapp", estado_entrega="pendiente",
            cliente_nombre="Juan Cliente", cliente_telefono="3001234567",
            cliente_direccion="Calle falsa 123", cliente_ciudad="Bogotá",
            subtotal=Decimal("20000"), total=Decimal("20000"), referencia_pago="PED-WA-1",
            tienda=self.company, creado_por=self.creador,
        )
        self.detalle = PedidoDetalleModel.objects.create(
            pedido=self.pedido, producto=self.producto, nombre_producto=self.producto.nombre,
            cantidad=2, valor_und=Decimal("10000"), subtotal=Decimal("20000"),
            tienda=self.company, creado_por=self.creador,
        )
        self.client = APIClient()
        self.client.force_authenticate(self.creador)

    def test_empaquetar_genera_factura_y_marca_pagado(self):
        self.client.post(f"/pagos/{self.pedido.id}/whatsapp/hablando/")
        r = self.client.post(f"/pagos/{self.pedido.id}/whatsapp/empaquetar/")
        self.assertEqual(r.status_code, 200, r.data)
        self.pedido.refresh_from_db()
        self.assertEqual(self.pedido.estado_entrega, "empaquetando")
        self.assertEqual(self.pedido.estado, "pagado")
        self.assertIsNotNone(self.pedido.pagado_en)
        self.assertIsNotNone(self.pedido.factura_id)

        self.producto.refresh_from_db()
        self.assertEqual(self.producto.unidades_disponibles, 3)  # 5 - 2, descontado de verdad

        factura = Factura.objects.get(pk=self.pedido.factura_id)
        self.assertEqual(factura.metodo_pago, "whatsapp")
        self.assertIsNone(factura.caja)
        det = FacturaDetalle.objects.get(factura=factura)
        self.assertTrue(det.stock_descontado)
        self.assertEqual(det.cantidad, 2)

    def test_empaquetar_sin_stock_suficiente_400_no_factura_nada(self):
        self.producto.unidades_disponibles = 1
        self.producto.save(update_fields=["unidades_disponibles"])
        self.pedido.estado_entrega = "hablando"
        self.pedido.save(update_fields=["estado_entrega"])

        r = self.client.post(f"/pagos/{self.pedido.id}/whatsapp/empaquetar/")
        self.assertEqual(r.status_code, 400, r.data)
        self.pedido.refresh_from_db()
        self.assertIsNone(self.pedido.factura_id)
        self.assertEqual(self.pedido.estado, "pendiente")

    def test_flujo_completo_entregar_no_duplica_la_factura(self):
        self.client.post(f"/pagos/{self.pedido.id}/whatsapp/hablando/")
        self.client.post(f"/pagos/{self.pedido.id}/whatsapp/empaquetar/")
        self.pedido.refresh_from_db()
        factura_id_al_empaquetar = self.pedido.factura_id
        self.assertIsNotNone(factura_id_al_empaquetar)

        r = self.client.post(
            f"/pagos/{self.pedido.id}/whatsapp/despachar/",
            {"transportadora": "servientrega", "numero_guia": "GUIA-WA-1"}, format="json",
        )
        self.assertEqual(r.status_code, 200, r.data)
        self.pedido.refresh_from_db()
        self.assertEqual(self.pedido.factura_id, factura_id_al_empaquetar)  # sigue siendo la misma

        r2 = self.client.post(f"/pagos/{self.pedido.id}/whatsapp/entregar/")
        self.assertEqual(r2.status_code, 200, r2.data)
        self.pedido.refresh_from_db()
        self.assertEqual(self.pedido.estado_entrega, "entregado")
        self.assertEqual(self.pedido.factura_id, factura_id_al_empaquetar)  # sigue siendo la misma

        # La prueba fuerte: una sola Factura para este pedido, no dos.
        self.assertEqual(Factura.objects.filter(pk=factura_id_al_empaquetar).count(), 1)
        self.assertEqual(
            Factura.objects.filter(tienda=self.company, metodo_pago="whatsapp").count(), 1,
        )

    def test_eliminar_bloqueado_desde_empaquetando_porque_ya_hay_factura(self):
        self.client.post(f"/pagos/{self.pedido.id}/whatsapp/hablando/")
        self.client.post(f"/pagos/{self.pedido.id}/whatsapp/empaquetar/")
        self.pedido.refresh_from_db()
        self.assertIsNotNone(self.pedido.factura_id)

        r = self.client.delete(f"/pagos/{self.pedido.id}/whatsapp/")
        self.assertEqual(r.status_code, 409, r.data)
        self.assertTrue(PedidoModel.objects.filter(pk=self.pedido.pk).exists())
        self.producto.refresh_from_db()
        self.assertEqual(self.producto.unidades_disponibles, 3)  # intacto, no se repuso nada

    def test_eliminar_permitido_en_hablando_antes_de_empaquetar(self):
        self.client.post(f"/pagos/{self.pedido.id}/whatsapp/hablando/")
        r = self.client.delete(f"/pagos/{self.pedido.id}/whatsapp/")
        self.assertEqual(r.status_code, 204, r.data)
        self.assertFalse(PedidoModel.objects.filter(pk=self.pedido.pk).exists())

    def test_editar_detalles_antes_de_empaquetar_funciona_igual_que_contra_entrega(self):
        r = self.client.patch(
            f"/pagos/{self.pedido.id}/whatsapp/",
            {"detalles": [{"id": self.detalle.id, "cantidad": 1}]}, format="json",
        )
        self.assertEqual(r.status_code, 200, r.data)
        self.pedido.refresh_from_db()
        self.assertEqual(self.pedido.total, Decimal("10000"))

    def test_ver_pedido_whatsapp_por_la_url_de_detalle_compartida(self):
        r = self.client.get(f"/pagos/{self.pedido.id}/whatsapp/")
        self.assertEqual(r.status_code, 200, r.data)
        self.assertEqual(r.data["id"], self.pedido.id)


class PedidoWhatsappListadoYPublicoTest(TestCase):
    def setUp(self):
        cache.clear()
        self.company, self.creador = make_company()
        self.tipo = make_tipo(self.company, self.creador)
        self.producto = make_product(self.company, self.creador, valor="10000", stock=5, tipo=self.tipo)
        self.client = APIClient()

    def _crear_pedido(self, estado_entrega, referencia="PED-WA-L1"):
        pedido = PedidoModel.objects.create(
            estado="pendiente", origen="whatsapp", estado_entrega=estado_entrega,
            cliente_nombre="Juan Cliente", cliente_telefono="3001234567",
            subtotal=Decimal("10000"), total=Decimal("10000"), referencia_pago=referencia,
            tienda=self.company, creado_por=self.creador,
        )
        detalle = PedidoDetalleModel.objects.create(
            pedido=pedido, producto=self.producto, nombre_producto=self.producto.nombre,
            cantidad=1, valor_und=Decimal("10000"), subtotal=Decimal("10000"),
            tienda=self.company, creado_por=self.creador,
        )
        return pedido, detalle

    def test_lista_pendientes_no_incluye_despachados_ni_contra_entrega(self):
        pendiente, _ = self._crear_pedido("hablando", referencia="PED-WA-P1")
        despachado, _ = self._crear_pedido("despachado", referencia="PED-WA-D1")
        otro_origen = PedidoModel.objects.create(
            estado="pendiente", origen="contra_entrega", estado_entrega="hablando",
            cliente_nombre="Otro", cliente_telefono="2", subtotal=Decimal("1"), total=Decimal("1"),
            referencia_pago="PED-CE-NOWA", tienda=self.company, creado_por=self.creador,
        )

        self.client.force_authenticate(self.creador)
        r = self.client.get("/pagos/whatsapp/?fase=pendientes")
        self.assertEqual(r.status_code, 200, r.data)
        ids = {p["id"] for p in r.data["results"]}
        self.assertIn(pendiente.id, ids)
        self.assertNotIn(despachado.id, ids)
        self.assertNotIn(otro_origen.id, ids)  # pedido de contra entrega no se mezcla acá

        r2 = self.client.get("/pagos/whatsapp/?fase=despachados")
        ids2 = {p["id"] for p in r2.data["results"]}
        self.assertIn(despachado.id, ids2)
        self.assertNotIn(pendiente.id, ids2)

    def test_estado_publico_acepta_origen_whatsapp(self):
        pedido, _ = self._crear_pedido("empaquetando", referencia="PED-WA-PUB1")
        r = self.client.get(f"/pagos/contra-entrega/estado/{pedido.referencia_pago}/")
        self.assertEqual(r.status_code, 200, r.data)
        self.assertEqual(r.data["cliente_nombre"], "Juan Cliente")
        self.assertEqual(r.data["estado_entrega"], "empaquetando")

    def test_editar_publico_acepta_origen_whatsapp(self):
        pedido, detalle = self._crear_pedido("pendiente", referencia="PED-WA-PUB2")
        r = self.client.patch(
            f"/pagos/contra-entrega/estado/{pedido.referencia_pago}/",
            {"detalles": [{"id": detalle.id, "cantidad": 3}]}, format="json",
        )
        self.assertEqual(r.status_code, 200, r.data)
        self.assertEqual(r.data["total"], "30000")
