"""Facturar (venta presencial) un producto de consignación: se vende siempre,
sin importar ni tocar `unidades_disponibles` (mercancía de un tercero, el
stock no se controla acá)."""
from django.test import TestCase
from rest_framework.test import APIClient

from apps.base.tests.factories import make_caja, make_company, make_product, make_tipo
from apps.shoppingcart.models import Factura, FacturaDetalle


class FacturarConsignacionTest(TestCase):
    def setUp(self):
        self.company, self.creador = make_company()
        self.tipo = make_tipo(self.company, self.creador)
        make_caja(self.company, self.creador)
        self.producto = make_product(
            self.company, self.creador, valor="100000", stock=0, tipo=self.tipo,
            es_consignacion=True,
        )
        self.client = APIClient()
        self.client.force_authenticate(user=self.creador)

    def _venta(self, cantidad):
        detalle = {"producto": self.producto.id, "cantidad": cantidad}
        return self.client.post("/facturas/create/", {"detalles": [detalle]}, format="json")

    def test_vende_aunque_el_stock_marque_cero(self):
        r = self._venta(50)
        self.assertEqual(r.status_code, 201, r.data)
        self.producto.refresh_from_db()
        self.assertEqual(self.producto.unidades_disponibles, 0)  # sin tocar
        self.assertEqual(FacturaDetalle.objects.get().cantidad, 50)

    def test_borrar_la_factura_no_repone_nada(self):
        r = self._venta(10)
        factura_id = r.data['factura_id']
        r2 = self.client.delete(f"/facturas/destroy/{factura_id}/")
        self.assertEqual(r2.status_code, 204, r2.data)
        self.producto.refresh_from_db()
        self.assertEqual(self.producto.unidades_disponibles, 0)
        self.assertFalse(Factura.objects.exists())
