"""Devoluciones: reembolso parcial de una o más líneas de una factura, sin
tocar la factura original (sigue existiendo con sus montos/fecha intactos
para los reportes históricos)."""
from decimal import Decimal

from django.test import TestCase
from django.utils import timezone
from rest_framework.test import APIClient

from apps.base.tests.factories import (
    make_caja, make_company, make_product, make_talla, make_tipo,
)
from apps.shoppingcart.models import (
    CajaModel, Devolucion, DevolucionDetalle, Factura, FacturaDetalle, MovimientoCajaModel,
)


class DevolucionBaseTest(TestCase):
    def setUp(self):
        self.company, self.creador = make_company()
        self.tipo = make_tipo(self.company, self.creador)
        make_caja(self.company, self.creador)
        self.client = APIClient()
        self.client.force_authenticate(user=self.creador)

    def _venta(self, detalles, metodo_pago=None):
        payload = {"detalles": detalles}
        if metodo_pago is not None:
            payload["metodo_pago"] = metodo_pago
        return self.client.post("/facturas/create/", payload, format="json")

    def _devolver(self, factura_id, detalles, **extra):
        payload = {"factura": factura_id, "detalles": detalles, **extra}
        return self.client.post("/facturas/devolucion/create/", payload, format="json")


class DevolucionParcialTest(DevolucionBaseTest):
    def setUp(self):
        super().setUp()
        self.prod_a = make_product(self.company, self.creador, nombre="A", valor="1000", stock=10, tipo=self.tipo)
        self.prod_b = make_product(self.company, self.creador, nombre="B", valor="500", stock=10, tipo=self.tipo)
        r = self._venta([
            {"producto": self.prod_a.id, "cantidad": 3},
            {"producto": self.prod_b.id, "cantidad": 2},
        ])
        self.assertEqual(r.status_code, 201, r.data)
        self.factura_id = r.data["factura_id"]
        self.detalle_a = FacturaDetalle.objects.get(producto=self.prod_a)
        self.detalle_b = FacturaDetalle.objects.get(producto=self.prod_b)

    def test_devuelve_una_linea_y_no_toca_la_otra_ni_la_factura(self):
        r = self._devolver(self.factura_id, [{"factura_detalle": self.detalle_a.id, "cantidad": 1}])
        self.assertEqual(r.status_code, 201, r.data)

        self.prod_a.refresh_from_db()
        self.prod_b.refresh_from_db()
        self.assertEqual(self.prod_a.unidades_disponibles, 8)  # 10 - 3 + 1
        self.assertEqual(self.prod_b.unidades_disponibles, 8)  # 10 - 2, sin tocar

        factura = Factura.objects.get(pk=self.factura_id)
        self.assertEqual(FacturaDetalle.objects.get(pk=self.detalle_a.id).cantidad, 3)  # intacta
        self.assertEqual(factura.subtotal, Decimal("4000"))  # 3*1000 + 2*500, sin cambios

        dev = Devolucion.objects.get()
        self.assertEqual(dev.factura_id, self.factura_id)
        self.assertEqual(dev.total, Decimal("1000"))  # 1/3 de 3000

    def test_no_se_puede_devolver_mas_de_lo_vendido(self):
        r = self._devolver(self.factura_id, [{"factura_detalle": self.detalle_a.id, "cantidad": 4}])
        self.assertEqual(r.status_code, 400, r.data)
        self.prod_a.refresh_from_db()
        self.assertEqual(self.prod_a.unidades_disponibles, 7)  # sin tocar (10-3)

    def test_devoluciones_acumuladas_respetan_lo_ya_devuelto(self):
        r1 = self._devolver(self.factura_id, [{"factura_detalle": self.detalle_a.id, "cantidad": 2}])
        self.assertEqual(r1.status_code, 201, r1.data)
        # Quedaba 1 por devolver (3 vendidas - 2 ya devueltas).
        r2 = self._devolver(self.factura_id, [{"factura_detalle": self.detalle_a.id, "cantidad": 2}])
        self.assertEqual(r2.status_code, 400, r2.data)
        r3 = self._devolver(self.factura_id, [{"factura_detalle": self.detalle_a.id, "cantidad": 1}])
        self.assertEqual(r3.status_code, 201, r3.data)
        self.prod_a.refresh_from_db()
        self.assertEqual(self.prod_a.unidades_disponibles, 10)  # las 3 repuestas

    def test_lineas_de_otra_factura_o_tienda_rechazadas(self):
        otra_company, otro_creador = make_company(nombre="otra", email="otra@test.com", nit="900999")
        otro_tipo = make_tipo(otra_company, otro_creador)
        make_caja(otra_company, otro_creador)
        otro_cliente = APIClient()
        otro_cliente.force_authenticate(user=otro_creador)
        otro_producto = make_product(otra_company, otro_creador, valor="100", tipo=otro_tipo)
        r = otro_cliente.post(
            "/facturas/create/", {"detalles": [{"producto": otro_producto.id, "cantidad": 1}]}, format="json",
        )
        detalle_ajeno = FacturaDetalle.objects.get(producto=otro_producto)

        # El creador de self.company intenta devolver una línea de otra tienda.
        r2 = self._devolver(self.factura_id, [{"factura_detalle": detalle_ajeno.id, "cantidad": 1}])
        self.assertEqual(r2.status_code, 400, r2.data)

    def test_no_se_puede_eliminar_factura_con_devolucion(self):
        r = self._devolver(self.factura_id, [{"factura_detalle": self.detalle_a.id, "cantidad": 1}])
        self.assertEqual(r.status_code, 201, r.data)
        r2 = self.client.delete(f"/facturas/destroy/{self.factura_id}/")
        self.assertEqual(r2.status_code, 409, r2.data)
        self.assertTrue(Factura.objects.filter(pk=self.factura_id).exists())


class DevolucionTallaYConsignacionTest(DevolucionBaseTest):
    def test_repone_la_talla_correcta(self):
        producto = make_product(self.company, self.creador, valor="1000", stock=0, tipo=self.tipo)
        talla_m = make_talla(producto, self.creador, "M", stock=5)
        talla_s = make_talla(producto, self.creador, "S", stock=3)
        r = self._venta([{"producto": producto.id, "talla": talla_m.id, "cantidad": 2}])
        self.assertEqual(r.status_code, 201, r.data)
        detalle = FacturaDetalle.objects.get()

        r2 = self._devolver(r.data["factura_id"], [{"factura_detalle": detalle.id, "cantidad": 1}])
        self.assertEqual(r2.status_code, 201, r2.data)

        talla_m.refresh_from_db()
        talla_s.refresh_from_db()
        producto.refresh_from_db()
        self.assertEqual(talla_m.unidades_disponibles, 4)  # 5 - 2 + 1
        self.assertEqual(talla_s.unidades_disponibles, 3)  # intacta
        self.assertEqual(producto.unidades_disponibles, 7)  # 4 + 3

    def test_consignacion_no_repone_nada(self):
        producto = make_product(
            self.company, self.creador, valor="1000", stock=0, tipo=self.tipo, es_consignacion=True,
        )
        r = self._venta([{"producto": producto.id, "cantidad": 5}])
        self.assertEqual(r.status_code, 201, r.data)
        detalle = FacturaDetalle.objects.get()

        r2 = self._devolver(r.data["factura_id"], [{"factura_detalle": detalle.id, "cantidad": 2}])
        self.assertEqual(r2.status_code, 201, r2.data)
        producto.refresh_from_db()
        self.assertEqual(producto.unidades_disponibles, 0)  # sin control, sin tocar


class DevolucionCajaTest(DevolucionBaseTest):
    def setUp(self):
        super().setUp()
        self.producto = make_product(self.company, self.creador, valor="1000", stock=10, tipo=self.tipo)

    def test_reembolso_efectivo_crea_retiro_de_caja(self):
        r = self._venta([{"producto": self.producto.id, "cantidad": 2}], metodo_pago="efectivo")
        detalle = FacturaDetalle.objects.get()
        r2 = self._devolver(
            r.data["factura_id"], [{"factura_detalle": detalle.id, "cantidad": 1}],
            reembolsar_efectivo=True,
        )
        self.assertEqual(r2.status_code, 201, r2.data)
        mov = MovimientoCajaModel.objects.get()
        self.assertEqual(mov.tipo, "retiro")
        self.assertEqual(mov.monto, Decimal("1000"))
        dev = Devolucion.objects.get()
        self.assertEqual(dev.movimiento_caja_id, mov.id)

    def test_reembolso_efectivo_sin_caja_abierta_400(self):
        caja = CajaModel.objects.get(tienda=self.company)
        r = self._venta([{"producto": self.producto.id, "cantidad": 2}])
        detalle = FacturaDetalle.objects.get()
        caja.cerrada_en = timezone.now()
        caja.save(update_fields=["cerrada_en"])

        r2 = self._devolver(
            r.data["factura_id"], [{"factura_detalle": detalle.id, "cantidad": 1}],
            reembolsar_efectivo=True,
        )
        self.assertEqual(r2.status_code, 400, r2.data)
        self.assertFalse(MovimientoCajaModel.objects.exists())

    def test_reembolso_mayor_a_lo_disponible_en_caja_400(self):
        # La venta fue por datáfono (no suma al esperado en caja), así que no
        # hay efectivo real para devolver ese monto.
        r = self._venta(
            [{"producto": self.producto.id, "cantidad": 2}], metodo_pago="datafono",
        )
        detalle = FacturaDetalle.objects.get()
        r2 = self._devolver(
            r.data["factura_id"], [{"factura_detalle": detalle.id, "cantidad": 1}],
            reembolsar_efectivo=True,
        )
        self.assertEqual(r2.status_code, 400, r2.data)
        self.assertEqual(str(r2.data["error"]["disponible_en_caja"]), "0")
        self.assertFalse(MovimientoCajaModel.objects.exists())
        self.assertFalse(Devolucion.objects.exists())  # todo o nada, no queda a medias

    def test_sin_pedir_reembolso_no_crea_movimiento(self):
        r = self._venta([{"producto": self.producto.id, "cantidad": 2}])
        detalle = FacturaDetalle.objects.get()
        r2 = self._devolver(r.data["factura_id"], [{"factura_detalle": detalle.id, "cantidad": 1}])
        self.assertEqual(r2.status_code, 201, r2.data)
        self.assertFalse(MovimientoCajaModel.objects.exists())
