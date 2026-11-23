"""Facturar (venta presencial) con productos que manejan tallas: se descuenta
la talla exacta, no el agregado del producto directo."""
from decimal import Decimal

from django.test import TestCase
from rest_framework.test import APIClient

from apps.base.tests.factories import make_caja, make_company, make_product, make_talla, make_tipo
from apps.colletion.models import TallaModel
from apps.shoppingcart.models import Factura, FacturaDetalle


class FacturarConTallaTest(TestCase):
    def setUp(self):
        self.company, self.creador = make_company()
        self.tipo = make_tipo(self.company, self.creador)
        make_caja(self.company, self.creador)
        self.producto = make_product(self.company, self.creador, valor="100000", stock=0, tipo=self.tipo)
        self.talla_s = make_talla(self.producto, self.creador, "S", stock=3)
        self.talla_m = make_talla(self.producto, self.creador, "M", stock=5)
        self.client = APIClient()
        self.client.force_authenticate(user=self.creador)

    def _venta(self, cantidad, talla=None):
        detalle = {"producto": self.producto.id, "cantidad": cantidad}
        if talla is not None:
            detalle["talla"] = talla.id
        return self.client.post("/facturas/create/", {"detalles": [detalle]}, format="json")

    def test_vende_la_talla_correcta_sin_tocar_las_demas(self):
        r = self._venta(2, talla=self.talla_m)
        self.assertEqual(r.status_code, 201, r.data)
        self.talla_m.refresh_from_db()
        self.talla_s.refresh_from_db()
        self.producto.refresh_from_db()
        self.assertEqual(self.talla_m.unidades_disponibles, 3)  # 5 - 2
        self.assertEqual(self.talla_s.unidades_disponibles, 3)  # intacta
        self.assertEqual(self.producto.unidades_disponibles, 6)  # 3 + 3, recalculado
        self.assertEqual(FacturaDetalle.objects.get().talla_nombre, "M")

    def test_sin_elegir_talla_400(self):
        r = self._venta(1)
        self.assertEqual(r.status_code, 400, r.data)
        self.assertEqual(Factura.objects.count(), 0)

    def test_talla_sin_stock_suficiente_400(self):
        r = self._venta(10, talla=self.talla_s)
        self.assertEqual(r.status_code, 400, r.data)
        self.talla_s.refresh_from_db()
        self.assertEqual(self.talla_s.unidades_disponibles, 3)

    def test_talla_de_otro_producto_400(self):
        otro = make_product(self.company, self.creador, nombre="Otro", stock=0, tipo=self.tipo)
        talla_ajena = make_talla(otro, self.creador, "S", stock=5)
        r = self._venta(1, talla=talla_ajena)
        self.assertEqual(r.status_code, 400, r.data)

    def test_restock_al_borrar_factura_repone_la_talla(self):
        r = self._venta(2, talla=self.talla_m)
        factura_id = r.data['factura_id']
        self.talla_m.refresh_from_db()
        self.assertEqual(self.talla_m.unidades_disponibles, 3)

        admin_client = APIClient()
        admin_client.force_authenticate(self.creador)
        r2 = admin_client.delete(f"/facturas/destroy/{factura_id}/")
        self.assertEqual(r2.status_code, 204, r2.data)

        self.talla_m.refresh_from_db()
        self.producto.refresh_from_db()
        self.assertEqual(self.talla_m.unidades_disponibles, 5)
        self.assertEqual(self.producto.unidades_disponibles, 8)  # 3 + 5


class FacturarProductoSinTallaTest(TestCase):
    """Producto SIN tallas: confirma que mandar una talla igual se rechaza."""

    def setUp(self):
        self.company, self.creador = make_company()
        self.tipo = make_tipo(self.company, self.creador)
        make_caja(self.company, self.creador)
        self.client = APIClient()
        self.client.force_authenticate(user=self.creador)

    def test_mandar_talla_a_producto_sin_tallas_400(self):
        producto_con_talla = make_product(self.company, self.creador, nombre="Con talla", stock=0, tipo=self.tipo)
        talla = make_talla(producto_con_talla, self.creador, "S", stock=5)
        sin_talla = make_product(self.company, self.creador, nombre="Sin talla", stock=10, tipo=self.tipo)
        r = self.client.post(
            "/facturas/create/",
            {"detalles": [{"producto": sin_talla.id, "talla": talla.id, "cantidad": 1}]},
            format="json",
        )
        self.assertEqual(r.status_code, 400, r.data)
