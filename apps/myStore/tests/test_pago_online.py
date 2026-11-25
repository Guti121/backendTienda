"""Config de pago en línea (Mercado Pago) por tienda: PATCH/GET
/store/pagoOnline/ (creator-only) + exposición pública mínima en
GET /catalogo/company/<name>."""

from django.test import TestCase
from rest_framework.test import APIClient

from apps.base.models import TipoUsuario
from apps.base.tests.factories import make_company, make_user


class PagoOnlineConfigTest(TestCase):
    def setUp(self):
        self.company, self.creador = make_company()
        self.client = APIClient()
        self.client.force_authenticate(user=self.creador)

    def test_creator_puede_configurar(self):
        r = self.client.patch("/store/pagoOnline/", {
            "acepta_pago_online": True,
            "mercadopago_access_token": "TEST-1234567890",
        }, format="json")
        self.assertEqual(r.status_code, 200, r.data)
        self.company.refresh_from_db()
        self.assertTrue(self.company.acepta_pago_online)
        # El token manual ahora se guarda en MercadoPagoCuenta (OAuth), no en
        # el campo viejo de Company.
        self.assertIsNotNone(self.company.mercadopago_cuenta.mp_access_token_cifrado)
        self.assertEqual(self.company.mercadopago_cuenta.mp_metodo_conexion, "manual")

    def test_get_nunca_devuelve_el_access_token(self):
        self.client.patch("/store/pagoOnline/", {"mercadopago_access_token": "TEST-1234567890"}, format="json")
        r = self.client.get("/store/pagoOnline/")
        self.assertEqual(r.status_code, 200, r.data)
        self.assertNotIn("mercadopago_access_token", r.data)
        self.assertNotIn("TEST-1234567890", str(r.data))
        self.assertIn("prueba", r.data["mercadopago_access_token_estado"])

    def test_token_de_produccion_se_refleja_en_el_estado(self):
        self.client.patch("/store/pagoOnline/", {"mercadopago_access_token": "APP_USR-1234567890"}, format="json")
        r = self.client.get("/store/pagoOnline/")
        self.assertIn("producción", r.data["mercadopago_access_token_estado"])

    def test_sin_configurar_estado_es_explicito(self):
        r = self.client.get("/store/pagoOnline/")
        self.assertEqual(r.data["mercadopago_access_token_estado"], "sin configurar")

    def test_worker_recibe_403(self):
        worker = make_user("wk_pago", tipo=TipoUsuario.WORKER, company=self.company)
        c = APIClient(); c.force_authenticate(worker)
        r = c.patch("/store/pagoOnline/", {"acepta_pago_online": True}, format="json")
        self.assertEqual(r.status_code, 403, r.data)

    def test_admin_recibe_403(self):
        admin = make_user("ad_pago", tipo=TipoUsuario.ADMIN, company=self.company)
        c = APIClient(); c.force_authenticate(admin)
        r = c.patch("/store/pagoOnline/", {"acepta_pago_online": True}, format="json")
        self.assertEqual(r.status_code, 403, r.data)


class CatalogoPublicoNoFiltraSecretosTest(TestCase):
    def setUp(self):
        self.company, self.creador = make_company(nombre="tiendapagopublica")

    def test_catalogo_publico_nunca_expone_el_access_token(self):
        from apps.pagos.crypto import cifrar
        self.company.acepta_pago_online = True
        self.company.mercadopago_access_token_cifrado = cifrar("TEST-secreto-nunca-debe-salir")
        self.company.save(update_fields=["acepta_pago_online", "mercadopago_access_token_cifrado"])
        r = APIClient().get(f"/catalogo/company/{self.company.name}")
        self.assertEqual(r.status_code, 200, r.data)
        self.assertTrue(r.data["acepta_pago_online"])
        self.assertNotIn("mercadopago_access_token_cifrado", r.data)
        self.assertNotIn("secreto-nunca-debe-salir", str(r.data))
