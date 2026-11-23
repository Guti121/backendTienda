"""Tallas (variantes de producto con stock propio). Un producto sin tallas
sigue funcionando exactamente igual que antes — eso se verifica acá
explícitamente junto con el comportamiento nuevo."""
from decimal import Decimal

from django.test import TestCase
from rest_framework.test import APIClient

from apps.base.models import TipoUsuario
from apps.base.tests.factories import make_company, make_product, make_talla, make_tipo, make_user
from apps.colletion.models import ProductModel, TallaModel


class ProductoConTallasCreateTest(TestCase):
    def setUp(self):
        self.company, self.creador = make_company()
        self.tipo = make_tipo(self.company, self.creador)
        self.client = APIClient()
        self.client.force_authenticate(user=self.creador)

    def _post(self, **over):
        payload = {
            "nombre": "Jean Slim", "tipo_producto": self.tipo.id, "detalles": "d",
            "valor": "100000", "valor_mayor": "60000",
        }
        payload.update(over)
        return self.client.post("/create/", payload, format="json")

    def test_crear_con_tallas_suma_el_stock(self):
        r = self._post(tallas=[
            {"talla": "S", "unidades_disponibles": 3},
            {"talla": "M", "unidades_disponibles": 5},
            {"talla": "L", "unidades_disponibles": 2},
        ])
        self.assertEqual(r.status_code, 201, r.data)
        producto = ProductModel.objects.get(nombre="Jean Slim")
        self.assertEqual(producto.unidades_disponibles, 10)
        self.assertTrue(producto.disponible)
        self.assertEqual(producto.tallas.count(), 3)

    def test_sin_unidades_disponibles_no_falla_si_hay_tallas(self):
        # A diferencia del alta sin tallas, acá NO hace falta mandar
        # unidades_disponibles — sale de la suma de las tallas.
        r = self._post(tallas=[{"talla": "Único", "unidades_disponibles": 4}])
        self.assertEqual(r.status_code, 201, r.data)

    def test_talla_repetida_400(self):
        r = self._post(tallas=[
            {"talla": "M", "unidades_disponibles": 1},
            {"talla": "m", "unidades_disponibles": 1},
        ])
        self.assertEqual(r.status_code, 400, r.data)

    def test_talla_sin_nombre_400(self):
        r = self._post(tallas=[{"talla": "", "unidades_disponibles": 1}])
        self.assertEqual(r.status_code, 400, r.data)

    def test_sin_tallas_se_comporta_exactamente_igual_que_antes(self):
        r = self._post(unidades_disponibles="7")
        self.assertEqual(r.status_code, 201, r.data)
        producto = ProductModel.objects.get(nombre="Jean Slim")
        self.assertEqual(producto.unidades_disponibles, 7)
        self.assertEqual(producto.tallas.count(), 0)

    def test_sin_tallas_y_sin_unidades_sigue_siendo_400(self):
        r = self._post()
        self.assertEqual(r.status_code, 400, r.data)
        self.assertIn("unidades_disponibles", r.data)


class TallaCrudTest(TestCase):
    def setUp(self):
        self.company, self.creador = make_company()
        self.tipo = make_tipo(self.company, self.creador)
        self.producto = make_product(self.company, self.creador, nombre="Camiseta", tipo=self.tipo, stock=0)
        self.client = APIClient()
        self.client.force_authenticate(user=self.creador)

    def test_agregar_talla_a_producto_existente(self):
        r = self.client.post(
            f"/producto/{self.producto.id}/talla/",
            {"talla": "XL", "unidades_disponibles": 6}, format="json",
        )
        self.assertEqual(r.status_code, 201, r.data)
        self.producto.refresh_from_db()
        self.assertEqual(self.producto.unidades_disponibles, 6)
        self.assertTrue(self.producto.disponible)

    def test_ajustar_stock_de_una_talla(self):
        talla = make_talla(self.producto, self.creador, "S", stock=5)
        r = self.client.patch(f"/talla/{talla.id}/", {"unidades_disponibles": 2}, format="json")
        self.assertEqual(r.status_code, 200, r.data)
        self.producto.refresh_from_db()
        self.assertEqual(self.producto.unidades_disponibles, 2)

    def test_borrar_talla_sin_ventas_ok(self):
        talla = make_talla(self.producto, self.creador, "S", stock=5)
        r = self.client.delete(f"/talla/{talla.id}/destroy/")
        self.assertEqual(r.status_code, 200, r.data)
        self.producto.refresh_from_db()
        self.assertEqual(self.producto.unidades_disponibles, 0)

    def test_no_se_puede_editar_unidades_disponibles_directo_si_tiene_tallas(self):
        make_talla(self.producto, self.creador, "S", stock=5)
        r = self.client.patch(f"/updateProduct/{self.producto.id}/", {"unidades_disponibles": 999}, format="json")
        self.assertEqual(r.status_code, 200, r.data)
        self.producto.refresh_from_db()
        # El intento de pisar el agregado se ignora: sigue siendo la suma real.
        self.assertEqual(self.producto.unidades_disponibles, 5)

    def test_worker_no_puede_agregar_talla(self):
        worker = make_user("wk_talla", tipo=TipoUsuario.WORKER, company=self.company)
        c = APIClient(); c.force_authenticate(worker)
        r = c.post(f"/producto/{self.producto.id}/talla/", {"talla": "M", "unidades_disponibles": 1}, format="json")
        self.assertEqual(r.status_code, 403, r.data)


class TallaMultiTenantTest(TestCase):
    def setUp(self):
        self.A, self.ana = make_company("tallasa", "tallasa@t.com", "900TA")
        self.B, self.beto = make_company("tallasb", "tallasb@t.com", "900TB")
        self.tipo_b = make_tipo(self.B, self.beto)
        self.producto_b = make_product(self.B, self.beto, tipo=self.tipo_b, stock=0)
        self.talla_b = make_talla(self.producto_b, self.beto, "M", stock=5)
        self.ana_c = APIClient(); self.ana_c.force_authenticate(self.ana)

    def test_A_no_puede_agregar_talla_a_producto_de_B(self):
        r = self.ana_c.post(
            f"/producto/{self.producto_b.id}/talla/",
            {"talla": "L", "unidades_disponibles": 1}, format="json",
        )
        self.assertEqual(r.status_code, 404, r.data)

    def test_A_no_puede_editar_talla_de_B(self):
        r = self.ana_c.patch(f"/talla/{self.talla_b.id}/", {"unidades_disponibles": 1}, format="json")
        self.assertEqual(r.status_code, 404, r.data)
