from django.test import TestCase
from rest_framework.test import APIClient

from apps.base.tests.factories import make_company, make_product, make_tipo
from apps.colletion.models import DistribuidorModel, ProductModel


class DistribuidorCrudTest(TestCase):
    def setUp(self):
        self.company, self.creador = make_company()
        self.client = APIClient()
        self.client.force_authenticate(user=self.creador)

    def _post(self, **over):
        payload = {
            "nombre_vendedor": "Juan Pérez", "nombre_empresa": "Distribuciones XYZ",
            "celular": "3001234567", "direccion": "Calle 1", "ciudad": "Bogotá",
        }
        payload.update(over)
        return self.client.post("/distribuidores/create/", payload, format="json")

    def test_crear_distribuidor_ok(self):
        r = self._post()
        self.assertEqual(r.status_code, 201, r.data)
        d = DistribuidorModel.objects.get()
        self.assertEqual(d.nombre_vendedor, "Juan Pérez")
        self.assertEqual(d.tienda, self.company)
        self.assertEqual(d.creado_por, self.creador)

    def test_campos_de_contacto_son_opcionales(self):
        r = self._post(celular="", direccion="", ciudad="")
        self.assertEqual(r.status_code, 201, r.data)

    def test_nombre_vendedor_requerido(self):
        r = self._post(nombre_vendedor="")
        self.assertEqual(r.status_code, 400, r.data)
        self.assertIn("nombre_vendedor", r.data)

    def test_nombre_empresa_requerido(self):
        r = self._post(nombre_empresa="")
        self.assertEqual(r.status_code, 400, r.data)
        self.assertIn("nombre_empresa", r.data)

    def test_listar_filtra_por_tienda(self):
        otra, otro_creador = make_company("otratienda", "otra@t.com", "900OT")
        DistribuidorModel.objects.create(
            nombre_vendedor="De otra tienda", nombre_empresa="X",
            tienda=otra, creado_por=otro_creador,
        )
        self._post(nombre_vendedor="Mío")
        r = self.client.get("/distribuidores/")
        self.assertEqual(r.status_code, 200, r.data)
        nombres = {row["nombre_vendedor"] for row in r.data["results"]}
        self.assertEqual(nombres, {"Mío"})

    def test_buscar_por_q(self):
        self._post(nombre_vendedor="Ana Gómez", nombre_empresa="Ropa SAS")
        self._post(nombre_vendedor="Luis Rojas", nombre_empresa="Calzado LTDA")
        r = self.client.get("/distribuidores/?q=ropa")
        self.assertEqual(r.status_code, 200, r.data)
        self.assertEqual(len(r.data["results"]), 1)
        self.assertEqual(r.data["results"][0]["nombre_vendedor"], "Ana Gómez")

    def test_eliminar_no_borra_los_productos_que_trajo(self):
        self._post()
        d = DistribuidorModel.objects.get()
        tipo = make_tipo(self.company, self.creador)
        p = make_product(self.company, self.creador, tipo=tipo)
        p.distribuidor = d
        p.save(update_fields=["distribuidor"])

        r = self.client.delete(f"/distribuidores/{d.id}/")
        self.assertEqual(r.status_code, 200, r.data)
        self.assertFalse(DistribuidorModel.objects.filter(id=d.id).exists())
        p.refresh_from_db()
        self.assertEqual(ProductModel.objects.filter(id=p.id).count(), 1)
        self.assertIsNone(p.distribuidor_id)

    def test_no_se_puede_eliminar_distribuidor_de_otra_tienda(self):
        otra, otro_creador = make_company("otratienda2", "otra2@t.com", "900OT2")
        d = DistribuidorModel.objects.create(
            nombre_vendedor="Ajeno", nombre_empresa="X",
            tienda=otra, creado_por=otro_creador,
        )
        r = self.client.delete(f"/distribuidores/{d.id}/")
        self.assertEqual(r.status_code, 404, r.data)
        self.assertTrue(DistribuidorModel.objects.filter(id=d.id).exists())


class ProductoConDistribuidorTest(TestCase):
    """El alta de producto (normal y de consignación) admite un distribuidor
    opcional — ver ProductModelSerializer.validate()."""

    def setUp(self):
        self.company, self.creador = make_company()
        self.tipo = make_tipo(self.company, self.creador)
        self.distribuidor = DistribuidorModel.objects.create(
            nombre_vendedor="Juan Pérez", nombre_empresa="Distribuciones XYZ",
            tienda=self.company, creado_por=self.creador,
        )
        self.client = APIClient()
        self.client.force_authenticate(user=self.creador)

    def _post(self, **over):
        payload = {
            "nombre": "Prod X", "tipo_producto": self.tipo.id, "detalles": "d",
            "valor": "1000", "valor_mayor": "500", "unidades_disponibles": "5",
        }
        payload.update(over)
        return self.client.post("/create/", payload, format="json")

    def test_producto_normal_con_distribuidor(self):
        r = self._post(nombre="Normal", distribuidor=self.distribuidor.id)
        self.assertEqual(r.status_code, 201, r.data)
        p = ProductModel.objects.get(nombre="Normal")
        self.assertEqual(p.distribuidor_id, self.distribuidor.id)

    def test_producto_consignacion_con_distribuidor(self):
        r = self._post(
            nombre="Consig", es_consignacion=True, distribuidor=self.distribuidor.id,
        )
        self.assertEqual(r.status_code, 201, r.data)
        p = ProductModel.objects.get(nombre="Consig")
        self.assertTrue(p.es_consignacion)
        self.assertEqual(p.distribuidor_id, self.distribuidor.id)

    def test_distribuidor_es_opcional(self):
        r = self._post(nombre="Sin Distribuidor")
        self.assertEqual(r.status_code, 201, r.data)
        p = ProductModel.objects.get(nombre="Sin Distribuidor")
        self.assertIsNone(p.distribuidor_id)

    def test_no_se_puede_usar_distribuidor_de_otra_tienda(self):
        otra, otro_creador = make_company("otratienda3", "otra3@t.com", "900OT3")
        ajeno = DistribuidorModel.objects.create(
            nombre_vendedor="Ajeno", nombre_empresa="X",
            tienda=otra, creado_por=otro_creador,
        )
        r = self._post(nombre="Intento", distribuidor=ajeno.id)
        self.assertEqual(r.status_code, 400, r.data)
        self.assertIn("distribuidor", r.data)
        self.assertFalse(ProductModel.objects.filter(nombre="Intento").exists())

    def test_detalle_de_producto_muestra_el_distribuidor(self):
        p = make_product(self.company, self.creador, "Con Distribuidor", tipo=self.tipo)
        p.distribuidor = self.distribuidor
        p.save(update_fields=["distribuidor"])
        r = self.client.get(f"/productDetail/{p.id}/")
        self.assertEqual(r.status_code, 200, r.data)
        self.assertEqual(
            r.data["distribuidor_nombre"], "Juan Pérez · Distribuciones XYZ",
        )


class EditarDistribuidorDeProductoTest(TestCase):
    """Al editar un producto se puede asignar, cambiar o quitar el
    distribuidor — ver ProductModelUpdateProductSerializer."""

    def setUp(self):
        self.company, self.creador = make_company()
        self.tipo = make_tipo(self.company, self.creador)
        self.d1 = DistribuidorModel.objects.create(
            nombre_vendedor="Juan", nombre_empresa="XYZ",
            tienda=self.company, creado_por=self.creador,
        )
        self.d2 = DistribuidorModel.objects.create(
            nombre_vendedor="Ana", nombre_empresa="ABC",
            tienda=self.company, creado_por=self.creador,
        )
        self.p = make_product(self.company, self.creador, "Editable", tipo=self.tipo)
        self.client = APIClient()
        self.client.force_authenticate(user=self.creador)

    def _patch(self, body, fmt="json"):
        return self.client.patch(f"/updateProduct/{self.p.id}/", body, format=fmt)

    def test_asignar_y_cambiar_distribuidor(self):
        r = self._patch({"distribuidor": self.d1.id})
        self.assertEqual(r.status_code, 200, r.data)
        self.p.refresh_from_db()
        self.assertEqual(self.p.distribuidor_id, self.d1.id)

        r = self._patch({"distribuidor": self.d2.id})
        self.assertEqual(r.status_code, 200, r.data)
        self.p.refresh_from_db()
        self.assertEqual(self.p.distribuidor_id, self.d2.id)

    def test_quitar_distribuidor_con_null(self):
        self.p.distribuidor = self.d1
        self.p.save(update_fields=["distribuidor"])
        r = self._patch({"distribuidor": None})
        self.assertEqual(r.status_code, 200, r.data)
        self.p.refresh_from_db()
        self.assertIsNone(self.p.distribuidor_id)

    def test_quitar_distribuidor_con_string_vacio_multipart(self):
        # Con imágenes nuevas la app manda FormData: "" significa "sin distribuidor".
        self.p.distribuidor = self.d1
        self.p.save(update_fields=["distribuidor"])
        r = self._patch({"distribuidor": ""}, fmt="multipart")
        self.assertEqual(r.status_code, 200, r.data)
        self.p.refresh_from_db()
        self.assertIsNone(self.p.distribuidor_id)

    def test_editar_otros_campos_no_toca_el_distribuidor(self):
        self.p.distribuidor = self.d1
        self.p.save(update_fields=["distribuidor"])
        r = self._patch({"nombre": "Renombrado"})
        self.assertEqual(r.status_code, 200, r.data)
        self.p.refresh_from_db()
        self.assertEqual(self.p.distribuidor_id, self.d1.id)

    def test_no_se_puede_asignar_distribuidor_de_otra_tienda(self):
        otra, otro_creador = make_company("otratienda4", "otra4@t.com", "900OT4")
        ajeno = DistribuidorModel.objects.create(
            nombre_vendedor="X", nombre_empresa="Y", tienda=otra, creado_por=otro_creador,
        )
        r = self._patch({"distribuidor": ajeno.id})
        self.assertEqual(r.status_code, 400, r.data)
        self.assertIn("distribuidor", r.data)
        self.p.refresh_from_db()
        self.assertIsNone(self.p.distribuidor_id)

    def test_detalle_trae_el_id_del_distribuidor(self):
        self.p.distribuidor = self.d1
        self.p.save(update_fields=["distribuidor"])
        r = self.client.get(f"/productDetail/{self.p.id}/")
        self.assertEqual(r.status_code, 200, r.data)
        self.assertEqual(r.data["distribuidor"], self.d1.id)
