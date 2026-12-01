from decimal import Decimal
from unittest.mock import patch

from django.test import TestCase
from rest_framework.test import APIClient

from apps.base.tests.factories import make_company, make_product, make_tipo
from apps.pagos.models import PedidoDetalleModel, PedidoModel
from apps.shoppingcart.models import Factura, FacturaDetalle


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
        # Arranca el seguimiento de despacho (ver PedidoOnlineEmpaquetarView) —
        # "pendiente" acá significa "pagado, listo para empacar".
        self.assertEqual(self.pedido.estado_entrega, "pendiente")

    def test_webhook_aprobado_crea_factura_con_las_mismas_lineas_del_pedido(self):
        r, _ = self._notificar(estado_pago="approved")
        self.assertEqual(r.status_code, 200, r.data)
        self.pedido.refresh_from_db()

        self.assertIsNotNone(self.pedido.factura_id)
        factura = self.pedido.factura
        self.assertEqual(factura.tienda_id, self.company.id)
        self.assertEqual(factura.metodo_pago, "mercadopago")
        self.assertIsNone(factura.caja_id)  # un pedido no tiene turno de caja
        self.assertEqual(Decimal(str(factura.subtotal)), Decimal("10000"))
        self.assertEqual(Decimal(str(factura.total)), Decimal("10000"))

        detalles = FacturaDetalle.objects.filter(factura=factura)
        self.assertEqual(detalles.count(), 1)
        det = detalles.get()
        self.assertEqual(det.producto_id, self.producto.id)
        self.assertEqual(det.cantidad, 2)
        self.assertEqual(Decimal(str(det.subtotal)), Decimal("20000"))
        # Snapshot calculado por FacturaDetalle.save(), igual que presencial.
        self.assertEqual(det.nombre_producto, self.producto.nombre)

    def test_webhook_rechazado_marca_fallido_sin_tocar_stock(self):
        r, _ = self._notificar(estado_pago="rejected")
        self.assertEqual(r.status_code, 200, r.data)
        self.pedido.refresh_from_db()
        self.producto.refresh_from_db()
        self.assertEqual(self.pedido.estado, "fallido")
        self.assertEqual(self.producto.unidades_disponibles, 5)
        self.assertIsNone(self.pedido.factura_id)
        self.assertFalse(Factura.objects.exists())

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
        self.assertEqual(Factura.objects.count(), 1)  # no se duplica la factura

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
        self.assertIsNotNone(self.pedido.factura_id)  # se factura igual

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

    def test_factura_se_ve_en_el_detalle_del_pedido_y_sale_del_listado(self):
        r, _ = self._notificar(estado_pago="approved")
        self.assertEqual(r.status_code, 200, r.data)
        self.pedido.refresh_from_db()

        self.client.force_authenticate(self.creador)
        r_detalle = self.client.get(f"/pagos/{self.pedido.id}/")
        self.assertEqual(r_detalle.status_code, 200, r_detalle.data)
        self.assertEqual(r_detalle.data["factura"], self.pedido.factura_id)

        # "Pedidos" es una lista de "por atender" — un pagado sin ningún
        # problema ya no tiene nada pendiente, así que sale de la lista
        # (sigue viéndose en "Ver facturas"/el detalle de arriba).
        r_lista = self.client.get("/pagos/")
        self.assertEqual(r_lista.status_code, 200, r_lista.data)
        ids = {p["id"] for p in r_lista.data["results"]}
        self.assertNotIn(self.pedido.id, ids)

    def test_pedido_sin_pagar_no_trae_factura(self):
        self.client.force_authenticate(self.creador)
        r = self.client.get(f"/pagos/{self.pedido.id}/")
        self.assertEqual(r.status_code, 200, r.data)
        self.assertIsNone(r.data["factura"])

    def test_stock_insuficiente_al_confirmar_marca_requiere_revision(self):
        # Se vendió por otro lado mientras el pago estaba en curso.
        self.producto.unidades_disponibles = 1
        self.producto.save(update_fields=["unidades_disponibles"])

        r, _ = self._notificar(estado_pago="approved")
        self.assertEqual(r.status_code, 200, r.data)
        self.pedido.refresh_from_db()
        self.assertEqual(self.pedido.estado, "pagado")  # la plata ya entró, no se puede deshacer
        self.assertTrue(self.pedido.requiere_revision_stock)
        # Se factura con la línea completa aunque haya faltado stock: el
        # cliente pagó esos 2, la factura debe reflejar el cobro real.
        self.assertIsNotNone(self.pedido.factura_id)
        det = FacturaDetalle.objects.get(factura=self.pedido.factura)
        self.assertEqual(det.cantidad, 2)
        # No se descontó nada (no alcanzaba) -> una devolución posterior no
        # debe reponer una unidad que nunca salió del inventario.
        self.assertFalse(det.stock_descontado)

    def test_devolucion_bloqueada_mientras_el_stock_siga_pendiente(self):
        self.producto.unidades_disponibles = 1
        self.producto.save(update_fields=["unidades_disponibles"])
        r, _ = self._notificar(estado_pago="approved")
        self.assertEqual(r.status_code, 200, r.data)
        self.pedido.refresh_from_db()
        self.producto.refresh_from_db()
        stock_antes = self.producto.unidades_disponibles  # sigue en 1

        det = FacturaDetalle.objects.get(factura=self.pedido.factura)
        self.client.force_authenticate(self.creador)
        r2 = self.client.post(
            "/facturas/devolucion/create/",
            {"factura": self.pedido.factura_id, "detalles": [{"factura_detalle": det.id, "cantidad": 2}]},
            format="json",
        )
        self.assertEqual(r2.status_code, 400, r2.data)
        self.producto.refresh_from_db()
        self.assertEqual(self.producto.unidades_disponibles, stock_antes)  # sin cambios

    def test_marcar_conseguida_sin_stock_real_400(self):
        self.producto.unidades_disponibles = 1
        self.producto.save(update_fields=["unidades_disponibles"])
        self._notificar(estado_pago="approved")  # pedido de 2, solo había 1

        self.client.force_authenticate(self.creador)
        r = self.client.post(f"/pagos/{self.pedido.id}/resolver-stock/", {"accion": "conseguida"}, format="json")
        self.assertEqual(r.status_code, 400, r.data)
        self.pedido.refresh_from_db()
        self.assertTrue(self.pedido.requiere_revision_stock)  # sigue pendiente

    def test_marcar_conseguida_descuenta_stock_y_despues_se_puede_devolver(self):
        self.producto.unidades_disponibles = 1
        self.producto.save(update_fields=["unidades_disponibles"])
        self._notificar(estado_pago="approved")  # pedido de 2, solo había 1 -> faltante

        # Llega mercancía nueva: ya hay suficiente.
        self.producto.unidades_disponibles = 10
        self.producto.save(update_fields=["unidades_disponibles"])

        self.client.force_authenticate(self.creador)
        r = self.client.post(f"/pagos/{self.pedido.id}/resolver-stock/", {"accion": "conseguida"}, format="json")
        self.assertEqual(r.status_code, 200, r.data)
        self.pedido.refresh_from_db()
        self.assertFalse(self.pedido.requiere_revision_stock)
        self.producto.refresh_from_db()
        self.assertEqual(self.producto.unidades_disponibles, 8)  # 10 - 2, se descontó de verdad

        det = FacturaDetalle.objects.get(factura=self.pedido.factura)
        self.assertTrue(det.stock_descontado)

        # Ahora sí se puede devolver, y repone normal.
        r2 = self.client.post(
            "/facturas/devolucion/create/",
            {"factura": self.pedido.factura_id, "detalles": [{"factura_detalle": det.id, "cantidad": 1}]},
            format="json",
        )
        self.assertEqual(r2.status_code, 201, r2.data)
        self.producto.refresh_from_db()
        self.assertEqual(self.producto.unidades_disponibles, 9)  # 8 + 1

    def test_marcar_conseguida_repone_la_talla_correcta_al_devolver(self):
        from apps.base.tests.factories import make_talla

        producto_con_talla = make_product(
            self.company, self.creador, valor="5000", stock=0, tipo=self.tipo,
        )
        talla_m = make_talla(producto_con_talla, self.creador, "M", stock=0)
        talla_l = make_talla(producto_con_talla, self.creador, "L", stock=5)
        pedido2 = PedidoModel.objects.create(
            estado="pendiente", cliente_nombre="y", cliente_telefono="2",
            subtotal=Decimal("5000"), total=Decimal("5000"), referencia_pago="PED-TEST-TALLA",
            tienda=self.company, creado_por=self.creador,
        )
        PedidoDetalleModel.objects.create(
            pedido=pedido2, producto=producto_con_talla, nombre_producto=producto_con_talla.nombre,
            talla=talla_m, talla_nombre="M", cantidad=1, valor_und=Decimal("5000"), subtotal=Decimal("5000"),
            tienda=self.company, creado_por=self.creador,
        )
        pago = {"id": "mp-talla", "status": "approved", "external_reference": "PED-TEST-TALLA"}
        with patch("apps.pagos.api.views.mercadopago.consultar_pago", return_value=pago):
            r = self.client.post(
                "/pagos/webhook/?referencia=PED-TEST-TALLA&data.id=mp-talla",
                {"data": {"id": "mp-talla"}}, format="json",
            )
        self.assertEqual(r.status_code, 200, r.data)
        pedido2.refresh_from_db()
        self.assertTrue(pedido2.requiere_revision_stock)  # talla M no tenía stock

        talla_m.unidades_disponibles = 3
        talla_m.save(update_fields=["unidades_disponibles"])

        self.client.force_authenticate(self.creador)
        r2 = self.client.post(f"/pagos/{pedido2.id}/resolver-stock/", {"accion": "conseguida"}, format="json")
        self.assertEqual(r2.status_code, 200, r2.data)
        talla_m.refresh_from_db()
        talla_l.refresh_from_db()
        self.assertEqual(talla_m.unidades_disponibles, 2)  # 3 - 1, la M, no la L
        self.assertEqual(talla_l.unidades_disponibles, 5)  # intacta

        det = FacturaDetalle.objects.get(factura=pedido2.factura)
        r3 = self.client.post(
            "/facturas/devolucion/create/",
            {"factura": pedido2.factura_id, "detalles": [{"factura_detalle": det.id, "cantidad": 1}]},
            format="json",
        )
        self.assertEqual(r3.status_code, 201, r3.data)
        talla_m.refresh_from_db()
        talla_l.refresh_from_db()
        self.assertEqual(talla_m.unidades_disponibles, 3)  # repuesta de vuelta, la talla correcta
        self.assertEqual(talla_l.unidades_disponibles, 5)  # sigue intacta

    def test_marcar_reembolsada_anula_factura_y_bloquea_devolucion(self):
        self.producto.unidades_disponibles = 1
        self.producto.save(update_fields=["unidades_disponibles"])
        self._notificar(estado_pago="approved")
        self.pedido.refresh_from_db()

        self.client.force_authenticate(self.creador)
        r = self.client.post(f"/pagos/{self.pedido.id}/resolver-stock/", {"accion": "reembolsada"}, format="json")
        self.assertEqual(r.status_code, 200, r.data)
        self.pedido.refresh_from_db()
        self.assertFalse(self.pedido.requiere_revision_stock)
        factura = Factura.objects.get(pk=self.pedido.factura_id)
        self.assertTrue(factura.anulada)

        det = FacturaDetalle.objects.get(factura=factura)
        r2 = self.client.post(
            "/facturas/devolucion/create/",
            {"factura": factura.id, "detalles": [{"factura_detalle": det.id, "cantidad": 2}]},
            format="json",
        )
        self.assertEqual(r2.status_code, 400, r2.data)

        # El detalle tiene que poder mostrar que se anuló sin que el staff
        # tenga que entrar a la factura — pero la lista de "Pedidos" ya no
        # lo muestra: quedó resuelto (reembolsado), no hay nada pendiente.
        r3 = self.client.get(f"/pagos/{self.pedido.id}/")
        self.assertTrue(r3.data["factura_anulada"])
        r4 = self.client.get("/pagos/")
        ids = {p["id"] for p in r4.data["results"]}
        self.assertNotIn(self.pedido.id, ids)

        # El resumen de "Ver facturas" tampoco debe sumar la anulada.
        r5 = self.client.get("/facturas/")
        self.assertEqual(r5.data["numero_de_facturas"], 0)

    def test_marcar_reembolsada_excluye_la_venta_del_inventario_del_mes(self):
        from datetime import date

        self.producto.unidades_disponibles = 1
        self.producto.save(update_fields=["unidades_disponibles"])
        self._notificar(estado_pago="approved")
        self.pedido.refresh_from_db()

        self.client.force_authenticate(self.creador)
        hoy = date.today()
        r_antes = self.client.get(f"/inventario/resumen/?month={hoy.month}&year={hoy.year}")
        self.assertGreater(r_antes.data["resumen"]["total_ventas"], 0)

        # El signal de invalidación corre en transaction.on_commit — en un
        # TestCase normal eso nunca se ejecuta (la transacción se revierte al
        # final), hay que forzarlo para probar la invalidación de verdad.
        with self.captureOnCommitCallbacks(execute=True):
            r = self.client.post(f"/pagos/{self.pedido.id}/resolver-stock/", {"accion": "reembolsada"}, format="json")
        self.assertEqual(r.status_code, 200, r.data)

        r_despues = self.client.get(f"/inventario/resumen/?month={hoy.month}&year={hoy.year}")
        self.assertEqual(r_despues.data["resumen"]["total_ventas"], 0)

    def test_no_se_puede_eliminar_una_factura_de_pedido_en_linea(self):
        # "Eliminar" dejaría al pedido con factura=None sin ningún aviso, y
        # repondría stock de líneas que tal vez nunca se descontaron — para
        # un pedido en línea los caminos correctos son "Devolver" o
        # resolverlo como "reembolsada" (anula sin tocar stock ni el pedido).
        r, _ = self._notificar(estado_pago="approved")
        self.assertEqual(r.status_code, 200, r.data)
        self.pedido.refresh_from_db()
        self.producto.refresh_from_db()
        stock_antes = self.producto.unidades_disponibles  # 5 - 2 = 3

        self.client.force_authenticate(self.creador)
        r2 = self.client.delete(f"/facturas/destroy/{self.pedido.factura_id}/")
        self.assertEqual(r2.status_code, 409, r2.data)

        # Nada cambió: ni el stock, ni el pedido, ni la factura.
        self.producto.refresh_from_db()
        self.assertEqual(self.producto.unidades_disponibles, stock_antes)
        self.pedido.refresh_from_db()
        self.assertIsNotNone(self.pedido.factura_id)
        self.assertTrue(Factura.objects.filter(pk=self.pedido.factura_id).exists())

    def test_marcar_resuelto_sin_alerta_pendiente_400(self):
        # Pedido normal, nunca tuvo problema de stock.
        self._notificar(estado_pago="approved")
        self.pedido.refresh_from_db()
        self.assertFalse(self.pedido.requiere_revision_stock)

        self.client.force_authenticate(self.creador)
        r = self.client.post(f"/pagos/{self.pedido.id}/resolver-stock/", {"accion": "conseguida"}, format="json")
        self.assertEqual(r.status_code, 400, r.data)

    def test_marcar_resuelto_accion_invalida_400(self):
        self.producto.unidades_disponibles = 1
        self.producto.save(update_fields=["unidades_disponibles"])
        self._notificar(estado_pago="approved")

        self.client.force_authenticate(self.creador)
        r = self.client.post(f"/pagos/{self.pedido.id}/resolver-stock/", {"accion": "otracosa"}, format="json")
        self.assertEqual(r.status_code, 400, r.data)

    def test_marcar_resuelto_requiere_login(self):
        r = self.client.post(f"/pagos/{self.pedido.id}/resolver-stock/")
        self.assertEqual(r.status_code, 401, r.data)
