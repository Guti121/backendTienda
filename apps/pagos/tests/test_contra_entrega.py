from decimal import Decimal

from django.core.cache import cache
from django.test import TestCase
from rest_framework.test import APIClient

from apps.base.tests.factories import make_company, make_product, make_talla, make_tipo, png_file
from apps.colletion.models import ProductImage
from apps.pagos.models import PedidoModel
from apps.shoppingcart.models import Factura, FacturaDetalle


def _producto_publicado(company, creador, **kwargs):
    p = make_product(company, creador, **kwargs)
    p.publicar = True
    p.save(update_fields=["publicar"])
    return p


def _habilitar_contra_entrega(company):
    company.acepta_contra_entrega = True
    company.save(update_fields=["acepta_contra_entrega"])


class PedidoCrearContraEntregaTest(TestCase):
    def setUp(self):
        # Vista anónima regulada por PagosAnonRateThrottle (scope 'pagos',
        # cache de proceso, no se revierte con la transacción del test).
        cache.clear()
        self.company, self.creador = make_company()
        _habilitar_contra_entrega(self.company)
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

    def test_crear_pedido_contra_entrega_ok(self):
        p = _producto_publicado(self.company, self.creador, valor="10000", stock=5, tipo=self.tipo)
        r = self.client.post(f"/pagos/{self.company.name}/crear-contra-entrega/", self._payload(p), format="json")
        self.assertEqual(r.status_code, 201, r.data)
        pedido = PedidoModel.objects.get()
        self.assertEqual(pedido.origen, "contra_entrega")
        self.assertEqual(pedido.estado, "pendiente")
        self.assertEqual(pedido.estado_entrega, "pendiente")
        self.assertEqual(pedido.cliente_ciudad, "Bogotá")
        self.assertEqual(pedido.total, Decimal("10000"))

    def test_no_decrementa_stock_al_crear(self):
        p = _producto_publicado(self.company, self.creador, valor="10000", stock=5, tipo=self.tipo)
        self.client.post(f"/pagos/{self.company.name}/crear-contra-entrega/", self._payload(p), format="json")
        p.refresh_from_db()
        self.assertEqual(p.unidades_disponibles, 5)

    def test_tienda_no_acepta_contra_entrega_400(self):
        self.company.acepta_contra_entrega = False
        self.company.save(update_fields=["acepta_contra_entrega"])
        p = _producto_publicado(self.company, self.creador, valor="10000", stock=5, tipo=self.tipo)
        r = self.client.post(f"/pagos/{self.company.name}/crear-contra-entrega/", self._payload(p), format="json")
        self.assertEqual(r.status_code, 400, r.data)

    def test_stock_insuficiente_400_no_crea_nada(self):
        p = _producto_publicado(self.company, self.creador, valor="10000", stock=1, tipo=self.tipo)
        r = self.client.post(
            f"/pagos/{self.company.name}/crear-contra-entrega/", self._payload(p, cantidad=5), format="json",
        )
        self.assertEqual(r.status_code, 400, r.data)
        self.assertFalse(PedidoModel.objects.exists())


class PedidoContraEntregaFlujoTest(TestCase):
    def setUp(self):
        self.company, self.creador = make_company()
        self.tipo = make_tipo(self.company, self.creador)
        self.producto = make_product(
            self.company, self.creador, valor="10000", stock=5, tipo=self.tipo,
        )
        self.pedido = PedidoModel.objects.create(
            estado="pendiente", origen="contra_entrega", estado_entrega="pendiente",
            cliente_nombre="Juan Cliente", cliente_telefono="3001234567",
            cliente_direccion="Calle falsa 123", cliente_ciudad="Bogotá",
            subtotal=Decimal("20000"), total=Decimal("20000"), referencia_pago="PED-CE-1",
            tienda=self.company, creado_por=self.creador,
        )
        from apps.pagos.models import PedidoDetalleModel
        self.detalle = PedidoDetalleModel.objects.create(
            pedido=self.pedido, producto=self.producto, nombre_producto=self.producto.nombre,
            cantidad=2, valor_und=Decimal("10000"), subtotal=Decimal("20000"),
            tienda=self.company, creado_por=self.creador,
        )
        self.client = APIClient()
        self.client.force_authenticate(self.creador)

    def test_flujo_completo_hasta_entregado_factura_metodo_pago_correcto(self):
        r1 = self.client.post(f"/pagos/{self.pedido.id}/contra-entrega/hablando/")
        self.assertEqual(r1.status_code, 200, r1.data)
        self.pedido.refresh_from_db()
        self.assertEqual(self.pedido.estado_entrega, "hablando")

        r2 = self.client.post(f"/pagos/{self.pedido.id}/contra-entrega/empaquetar/")
        self.assertEqual(r2.status_code, 200, r2.data)
        self.pedido.refresh_from_db()
        self.assertEqual(self.pedido.estado_entrega, "empaquetando")
        self.producto.refresh_from_db()
        self.assertEqual(self.producto.unidades_disponibles, 3)  # 5 - 2, descontado de verdad

        r3 = self.client.post(
            f"/pagos/{self.pedido.id}/contra-entrega/despachar/",
            {"transportadora": "servientrega", "numero_guia": "GUIA-123"}, format="json",
        )
        self.assertEqual(r3.status_code, 200, r3.data)
        self.pedido.refresh_from_db()
        self.assertEqual(self.pedido.estado_entrega, "despachado")
        self.assertEqual(self.pedido.transportadora, "servientrega")
        self.assertEqual(self.pedido.numero_guia, "GUIA-123")

        r4 = self.client.post(f"/pagos/{self.pedido.id}/contra-entrega/entregar/")
        self.assertEqual(r4.status_code, 200, r4.data)
        self.pedido.refresh_from_db()
        self.assertEqual(self.pedido.estado_entrega, "entregado")
        self.assertEqual(self.pedido.estado, "pagado")
        self.assertIsNotNone(self.pedido.pagado_en)
        self.assertIsNotNone(self.pedido.factura_id)

        factura = Factura.objects.get(pk=self.pedido.factura_id)
        self.assertEqual(factura.metodo_pago, "contra_entrega")
        self.assertIsNone(factura.caja)
        det = FacturaDetalle.objects.get(factura=factura)
        self.assertTrue(det.stock_descontado)
        self.assertEqual(det.cantidad, 2)

    def test_entregado_se_refleja_en_inventario_y_ver_facturas(self):
        # La factura generada al entregar debe contar igual que cualquier
        # otra venta en los dos reportes que ya existían — mismo camino
        # (crear_factura_desde_pedido) que ya usa el pago en línea.
        import datetime

        with self.captureOnCommitCallbacks(execute=True):
            self.client.post(f"/pagos/{self.pedido.id}/contra-entrega/hablando/")
            self.client.post(f"/pagos/{self.pedido.id}/contra-entrega/empaquetar/")
            self.client.post(
                f"/pagos/{self.pedido.id}/contra-entrega/despachar/",
                {"transportadora": "servientrega", "numero_guia": "GUIA-INV-1"}, format="json",
            )
            r = self.client.post(f"/pagos/{self.pedido.id}/contra-entrega/entregar/")
            self.assertEqual(r.status_code, 200, r.data)

        self.pedido.refresh_from_db()
        hoy = datetime.date.today()
        r_inv = self.client.get(f"/inventario/resumen/?month={hoy.month}&year={hoy.year}")
        self.assertEqual(r_inv.status_code, 200, r_inv.data)
        self.assertGreaterEqual(r_inv.data["resumen"]["total_ventas"], 20000)

        r_fac = self.client.get("/facturas/")
        self.assertEqual(r_fac.status_code, 200, r_fac.data)
        ids = {f["id"] for f in r_fac.data["facturas"]}
        self.assertIn(self.pedido.factura_id, ids)

    def test_no_se_puede_saltar_de_pendiente_a_despachar(self):
        r = self.client.post(
            f"/pagos/{self.pedido.id}/contra-entrega/despachar/",
            {"transportadora": "servientrega", "numero_guia": "G1"}, format="json",
        )
        self.assertEqual(r.status_code, 400, r.data)

    def test_empaquetar_sin_stock_suficiente_400_no_descuenta_nada(self):
        self.producto.unidades_disponibles = 1
        self.producto.save(update_fields=["unidades_disponibles"])
        self.pedido.estado_entrega = "hablando"
        self.pedido.save(update_fields=["estado_entrega"])

        r = self.client.post(f"/pagos/{self.pedido.id}/contra-entrega/empaquetar/")
        self.assertEqual(r.status_code, 400, r.data)
        self.producto.refresh_from_db()
        self.assertEqual(self.producto.unidades_disponibles, 1)  # intacto
        self.pedido.refresh_from_db()
        self.assertEqual(self.pedido.estado_entrega, "hablando")  # no avanzó

    def test_despachar_sin_guia_400(self):
        self.pedido.estado_entrega = "empaquetando"
        self.pedido.save(update_fields=["estado_entrega"])
        r = self.client.post(
            f"/pagos/{self.pedido.id}/contra-entrega/despachar/", {"transportadora": "servientrega"}, format="json",
        )
        self.assertEqual(r.status_code, 400, r.data)

    def test_editar_detalles_cantidad_pendiente_recalcula_total(self):
        r = self.client.patch(
            f"/pagos/{self.pedido.id}/contra-entrega/",
            {"detalles": [{"id": self.detalle.id, "cantidad": 1}]}, format="json",
        )
        self.assertEqual(r.status_code, 200, r.data)
        self.detalle.refresh_from_db()
        self.pedido.refresh_from_db()
        self.assertEqual(self.detalle.cantidad, 1)
        self.assertEqual(self.detalle.subtotal, Decimal("10000"))
        self.assertEqual(self.pedido.subtotal, Decimal("10000"))
        self.assertEqual(self.pedido.total, Decimal("10000"))

    def test_editar_detalles_cantidad_hablando_tambien_permitido(self):
        self.pedido.estado_entrega = "hablando"
        self.pedido.save(update_fields=["estado_entrega"])
        r = self.client.patch(
            f"/pagos/{self.pedido.id}/contra-entrega/",
            {"detalles": [{"id": self.detalle.id, "cantidad": 3}]}, format="json",
        )
        self.assertEqual(r.status_code, 200, r.data)
        self.pedido.refresh_from_db()
        self.assertEqual(self.pedido.total, Decimal("30000"))

    def test_editar_detalles_no_puede_vaciar_el_pedido(self):
        r = self.client.patch(
            f"/pagos/{self.pedido.id}/contra-entrega/",
            {"detalles": [{"id": self.detalle.id, "cantidad": 0}]}, format="json",
        )
        self.assertEqual(r.status_code, 400, r.data)
        self.assertTrue(PedidoModel.objects.filter(pk=self.pedido.pk).exists())
        self.detalle.refresh_from_db()  # sigue existiendo, no se tocó

    def test_editar_detalles_quita_una_linea_entre_varias(self):
        from apps.pagos.models import PedidoDetalleModel
        otro_producto = make_product(self.company, self.creador, nombre="Otro", valor="5000", stock=5, tipo=self.tipo)
        otra_linea = PedidoDetalleModel.objects.create(
            pedido=self.pedido, producto=otro_producto, nombre_producto=otro_producto.nombre,
            cantidad=1, valor_und=Decimal("5000"), subtotal=Decimal("5000"),
            tienda=self.company, creado_por=self.creador,
        )
        r = self.client.patch(
            f"/pagos/{self.pedido.id}/contra-entrega/",
            {"detalles": [
                {"id": self.detalle.id, "cantidad": 0},
                {"id": otra_linea.id, "cantidad": 1},
            ]}, format="json",
        )
        self.assertEqual(r.status_code, 200, r.data)
        from apps.pagos.models import PedidoDetalleModel as PDM
        self.assertFalse(PDM.objects.filter(pk=self.detalle.pk).exists())
        self.assertTrue(PDM.objects.filter(pk=otra_linea.pk).exists())
        self.pedido.refresh_from_db()
        self.assertEqual(self.pedido.total, Decimal("5000"))

    def test_editar_detalles_mas_cantidad_que_stock_400(self):
        r = self.client.patch(
            f"/pagos/{self.pedido.id}/contra-entrega/",
            {"detalles": [{"id": self.detalle.id, "cantidad": 99}]}, format="json",
        )
        self.assertEqual(r.status_code, 400, r.data)
        self.detalle.refresh_from_db()
        self.assertEqual(self.detalle.cantidad, 2)  # intacto

    def test_editar_detalles_bloqueado_en_empaquetando(self):
        self.pedido.estado_entrega = "empaquetando"
        self.pedido.save(update_fields=["estado_entrega"])
        r = self.client.patch(
            f"/pagos/{self.pedido.id}/contra-entrega/",
            {"detalles": [{"id": self.detalle.id, "cantidad": 1}]}, format="json",
        )
        self.assertEqual(r.status_code, 400, r.data)
        self.detalle.refresh_from_db()
        self.assertEqual(self.detalle.cantidad, 2)  # intacto

    def test_editar_detalles_id_ajeno_400(self):
        r = self.client.patch(
            f"/pagos/{self.pedido.id}/contra-entrega/",
            {"detalles": [{"id": 999999, "cantidad": 1}]}, format="json",
        )
        self.assertEqual(r.status_code, 400, r.data)

    def test_editar_detalles_consignacion_no_valida_stock(self):
        from apps.pagos.models import PedidoDetalleModel
        producto_consignado = make_product(
            self.company, self.creador, nombre="Consignado", valor="7000",
            stock=0, tipo=self.tipo, es_consignacion=True,
        )
        linea_consignada = PedidoDetalleModel.objects.create(
            pedido=self.pedido, producto=producto_consignado, nombre_producto=producto_consignado.nombre,
            cantidad=1, valor_und=Decimal("7000"), subtotal=Decimal("7000"),
            tienda=self.company, creado_por=self.creador,
        )
        r = self.client.patch(
            f"/pagos/{self.pedido.id}/contra-entrega/",
            {"detalles": [
                {"id": self.detalle.id, "cantidad": 2},
                {"id": linea_consignada.id, "cantidad": 10},
            ]}, format="json",
        )
        self.assertEqual(r.status_code, 200, r.data)

    def test_eliminar_en_empaquetando_repone_stock(self):
        self.client.post(f"/pagos/{self.pedido.id}/contra-entrega/hablando/")
        self.client.post(f"/pagos/{self.pedido.id}/contra-entrega/empaquetar/")
        self.producto.refresh_from_db()
        self.assertEqual(self.producto.unidades_disponibles, 3)

        r = self.client.delete(f"/pagos/{self.pedido.id}/contra-entrega/")
        self.assertEqual(r.status_code, 204, r.data)
        self.producto.refresh_from_db()
        self.assertEqual(self.producto.unidades_disponibles, 5)  # repuesto
        self.assertFalse(PedidoModel.objects.filter(pk=self.pedido.pk).exists())

    def test_eliminar_pendiente_no_toca_stock(self):
        r = self.client.delete(f"/pagos/{self.pedido.id}/contra-entrega/")
        self.assertEqual(r.status_code, 204, r.data)
        self.producto.refresh_from_db()
        self.assertEqual(self.producto.unidades_disponibles, 5)

    def test_eliminar_bloqueado_si_ya_despachado(self):
        self.pedido.estado_entrega = "despachado"
        self.pedido.save(update_fields=["estado_entrega"])
        r = self.client.delete(f"/pagos/{self.pedido.id}/contra-entrega/")
        self.assertEqual(r.status_code, 409, r.data)
        self.assertTrue(PedidoModel.objects.filter(pk=self.pedido.pk).exists())

    def test_consignacion_nunca_se_bloquea_al_empaquetar(self):
        producto_consignado = make_product(
            self.company, self.creador, nombre="Consignado", valor="5000",
            stock=0, tipo=self.tipo, es_consignacion=True,
        )
        from apps.pagos.models import PedidoDetalleModel
        PedidoDetalleModel.objects.create(
            pedido=self.pedido, producto=producto_consignado, nombre_producto=producto_consignado.nombre,
            cantidad=3, valor_und=Decimal("5000"), subtotal=Decimal("15000"),
            tienda=self.company, creado_por=self.creador,
        )
        self.pedido.estado_entrega = "hablando"
        self.pedido.save(update_fields=["estado_entrega"])

        r = self.client.post(f"/pagos/{self.pedido.id}/contra-entrega/empaquetar/")
        self.assertEqual(r.status_code, 200, r.data)
        producto_consignado.refresh_from_db()
        self.assertEqual(producto_consignado.unidades_disponibles, 0)  # nunca se tocó

    def test_empaquetar_con_tallas_descuenta_la_talla_correcta(self):
        producto_tallas = make_product(self.company, self.creador, nombre="Camiseta", valor="20000", tipo=self.tipo)
        talla_m = make_talla(producto_tallas, self.creador, talla="M", stock=3)
        talla_l = make_talla(producto_tallas, self.creador, talla="L", stock=5)

        from apps.pagos.models import PedidoDetalleModel
        PedidoDetalleModel.objects.create(
            pedido=self.pedido, producto=producto_tallas, nombre_producto=producto_tallas.nombre,
            talla=talla_m, talla_nombre="M", cantidad=1, valor_und=Decimal("20000"),
            subtotal=Decimal("20000"), tienda=self.company, creado_por=self.creador,
        )
        self.pedido.estado_entrega = "hablando"
        self.pedido.save(update_fields=["estado_entrega"])

        r = self.client.post(f"/pagos/{self.pedido.id}/contra-entrega/empaquetar/")
        self.assertEqual(r.status_code, 200, r.data)
        talla_m.refresh_from_db()
        talla_l.refresh_from_db()
        self.assertEqual(talla_m.unidades_disponibles, 2)  # 3 - 1
        self.assertEqual(talla_l.unidades_disponibles, 5)  # intacta


class PedidoContraEntregaListadoYPublicoTest(TestCase):
    def setUp(self):
        # El PATCH público es anónimo y pasa por PagosAnonRateThrottle.
        cache.clear()
        self.company, self.creador = make_company()
        self.tipo = make_tipo(self.company, self.creador)
        self.producto = make_product(self.company, self.creador, valor="10000", stock=5, tipo=self.tipo)
        self.client = APIClient()

    def _crear_pedido(self, estado_entrega, referencia="PED-CE-L1"):
        pedido = PedidoModel.objects.create(
            estado="pendiente", origen="contra_entrega", estado_entrega=estado_entrega,
            cliente_nombre="Juan Cliente", cliente_telefono="3001234567",
            subtotal=Decimal("10000"), total=Decimal("10000"), referencia_pago=referencia,
            tienda=self.company, creado_por=self.creador,
        )
        from apps.pagos.models import PedidoDetalleModel
        detalle = PedidoDetalleModel.objects.create(
            pedido=pedido, producto=self.producto, nombre_producto=self.producto.nombre,
            numero_producto=self.producto.numero_producto,
            cantidad=1, valor_und=Decimal("10000"), subtotal=Decimal("10000"),
            tienda=self.company, creado_por=self.creador,
        )
        return pedido, detalle

    def test_lista_pendientes_no_incluye_despachados(self):
        pendiente, _ = self._crear_pedido("hablando", referencia="PED-CE-P1")
        despachado, _ = self._crear_pedido("despachado", referencia="PED-CE-D1")

        self.client.force_authenticate(self.creador)
        r = self.client.get("/pagos/contra-entrega/?fase=pendientes")
        self.assertEqual(r.status_code, 200, r.data)
        ids = {p["id"] for p in r.data["results"]}
        self.assertIn(pendiente.id, ids)
        self.assertNotIn(despachado.id, ids)

        r2 = self.client.get("/pagos/contra-entrega/?fase=despachados")
        ids2 = {p["id"] for p in r2.data["results"]}
        self.assertIn(despachado.id, ids2)
        self.assertNotIn(pendiente.id, ids2)

    def test_estado_publico_no_requiere_auth_y_no_filtra_de_mas(self):
        pedido, _ = self._crear_pedido("empaquetando", referencia="PED-CE-PUB1")
        r = self.client.get(f"/pagos/contra-entrega/estado/{pedido.referencia_pago}/")
        self.assertEqual(r.status_code, 200, r.data)
        self.assertEqual(r.data["cliente_nombre"], "Juan Cliente")
        self.assertEqual(r.data["estado_entrega"], "empaquetando")
        self.assertNotIn("cliente_telefono", r.data)
        self.assertNotIn("cliente_direccion", r.data)

    def test_estado_publico_incluye_imagen_principal_absoluta(self):
        ProductImage.objects.create(
            producto=self.producto, imagen=png_file("prod.png"), principal=True,
            tienda=self.company, creado_por=self.creador,
        )
        pedido, _ = self._crear_pedido("pendiente", referencia="PED-CE-IMG1")
        r = self.client.get(f"/pagos/contra-entrega/estado/{pedido.referencia_pago}/")
        self.assertEqual(r.status_code, 200, r.data)
        imagen = r.data["detalles"][0]["producto_imagen"]
        self.assertIsNotNone(imagen)
        self.assertTrue(imagen.startswith("http"))

    def test_pedido_contra_entrega_incluye_numero_producto(self):
        pedido, detalle = self._crear_pedido("pendiente", referencia="PED-CE-REF1")
        r = self.client.get(f"/pagos/contra-entrega/estado/{pedido.referencia_pago}/")
        self.assertEqual(r.status_code, 200, r.data)
        self.assertEqual(
            r.data["detalles"][0]["numero_producto"], self.producto.numero_producto,
        )
        self.assertTrue(r.data["detalles"][0]["numero_producto"])  # no vacío

    def test_editar_publico_sin_auth_funciona_igual(self):
        pedido, detalle = self._crear_pedido("pendiente", referencia="PED-CE-PUB2")
        r = self.client.patch(
            f"/pagos/contra-entrega/estado/{pedido.referencia_pago}/",
            {"detalles": [{"id": detalle.id, "cantidad": 3}]}, format="json",
        )
        self.assertEqual(r.status_code, 200, r.data)
        self.assertEqual(r.data["total"], "30000")
        detalle.refresh_from_db()
        self.assertEqual(detalle.cantidad, 3)

    def test_editar_publico_bloqueado_en_empaquetando(self):
        pedido, detalle = self._crear_pedido("empaquetando", referencia="PED-CE-PUB3")
        r = self.client.patch(
            f"/pagos/contra-entrega/estado/{pedido.referencia_pago}/",
            {"detalles": [{"id": detalle.id, "cantidad": 3}]}, format="json",
        )
        self.assertEqual(r.status_code, 400, r.data)
        detalle.refresh_from_db()
        self.assertEqual(detalle.cantidad, 1)  # intacto
