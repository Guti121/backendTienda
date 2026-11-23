"""Mercancía de consignación (de un tercero): se exhibe y vende, pero el
stock no se controla (se vende siempre, sin validar ni descontar) y no debe
contar en la valoración de "mi" inventario (ver apps/inventario)."""
from django.test import TestCase
from rest_framework.test import APIClient

from apps.base.tests.factories import make_company, make_product, make_tipo


class ProductoConsignacionCreateTest(TestCase):
    def setUp(self):
        self.company, self.creador = make_company()
        self.tipo = make_tipo(self.company, self.creador)
        self.client = APIClient()
        self.client.force_authenticate(user=self.creador)

    def _post(self, **over):
        payload = {
            "nombre": "Chaqueta De Un Tercero", "tipo_producto": self.tipo.id,
            "detalles": "d", "valor": "100000", "valor_mayor": "60000",
        }
        payload.update(over)
        return self.client.post("/create/", payload, format="json")

    def test_crear_consignacion_sin_unidades_no_falla(self):
        r = self._post(es_consignacion=True)
        self.assertEqual(r.status_code, 201, r.data)
        producto = r.data if isinstance(r.data, dict) else None
        self.assertTrue(producto)
        self.assertTrue(producto["es_consignacion"])

    def test_consignacion_con_tallas_400(self):
        r = self._post(es_consignacion=True, tallas=[
            {"talla": "M", "unidades_disponibles": 1},
        ])
        self.assertEqual(r.status_code, 400, r.data)
        self.assertIn("es_consignacion", r.data)

    def test_sin_consignacion_se_comporta_igual_que_antes(self):
        r = self._post(unidades_disponibles="5")
        self.assertEqual(r.status_code, 201, r.data)
        self.assertFalse(r.data["es_consignacion"])


class ProductoConsignacionBuscableParaFacturarTest(TestCase):
    """El buscador de Facturar (`/listfilter/`) filtra por stock > 0 — la
    consignación (stock fijo, no controlado) debe seguir apareciendo igual."""
    def setUp(self):
        self.company, self.creador = make_company()
        self.tipo = make_tipo(self.company, self.creador)
        self.client = APIClient()
        self.client.force_authenticate(user=self.creador)

    def test_aparece_en_el_buscador_aunque_el_stock_marque_cero(self):
        make_product(
            self.company, self.creador, nombre="Chaqueta Buscable", stock=0,
            tipo=self.tipo, es_consignacion=True,
        )
        r = self.client.get("/listfilter/", {"q": "Chaqueta"})
        self.assertEqual(r.status_code, 200, r.data)
        nombres = [p["nombre"] for p in r.data]
        self.assertIn("Chaqueta Buscable", nombres)

    def test_un_producto_normal_sin_stock_sigue_sin_aparecer(self):
        make_product(
            self.company, self.creador, nombre="Agotado Normal", stock=0, tipo=self.tipo,
        )
        r = self.client.get("/listfilter/", {"q": "Agotado"})
        self.assertEqual(r.status_code, 404, r.data)
