"""Config de pago en línea (ePayco) por tienda: PATCH/GET /store/pagoOnline/
(creator-only) + exposición pública en GET /catalogo/company/<name>."""

from django.test import TestCase
from rest_framework.test import APIClient

from apps.base.models import TipoUsuario
from apps.base.tests.factories import make_company, make_user
from apps.myStore.models import Company


class PagoOnlineConfigTest(TestCase):
    def setUp(self):
        self.company, self.creador = make_company()
        self.client = APIClient()
        self.client.force_authenticate(user=self.creador)

    def test_creator_puede_configurar(self):
        r = self.client.patch("/store/pagoOnline/", {
            "acepta_pago_online": True,
            "epayco_public_key": "pub_abc",
            "epayco_p_cust_id_cliente": "123",
            "epayco_p_key": "secreto",
            "epayco_private_key": "llave-privada-1234",
        }, format="json")
        self.assertEqual(r.status_code, 200, r.data)
        self.company.refresh_from_db()
        self.assertTrue(self.company.acepta_pago_online)
        self.assertEqual(self.company.epayco_public_key, "pub_abc")
        self.assertIsNotNone(self.company.epayco_private_key_cifrada)

    def test_get_nunca_devuelve_la_llave_privada(self):
        self.client.patch("/store/pagoOnline/", {"epayco_private_key": "llave-privada-1234"}, format="json")
        r = self.client.get("/store/pagoOnline/")
        self.assertEqual(r.status_code, 200, r.data)
        self.assertNotIn("epayco_private_key", r.data)
        self.assertNotIn("llave-privada-1234", str(r.data))
        self.assertIn("1234", r.data["epayco_private_key_estado"])

    def test_sin_configurar_estado_es_explicito(self):
        r = self.client.get("/store/pagoOnline/")
        self.assertEqual(r.data["epayco_private_key_estado"], "sin configurar")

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


class CatalogoPublicoNoFiltraLlavesTest(TestCase):
    def setUp(self):
        self.company, self.creador = make_company(nombre="tiendapagopublica")

    def test_sin_pago_online_no_expone_public_key(self):
        self.company.epayco_public_key = "pub_xyz"
        self.company.save(update_fields=["epayco_public_key"])
        r = APIClient().get(f"/catalogo/company/{self.company.name}")
        self.assertEqual(r.status_code, 200, r.data)
        self.assertFalse(r.data["acepta_pago_online"])
        self.assertIsNone(r.data["epayco_public_key"])

    def test_con_pago_online_expone_solo_la_publica(self):
        self.company.acepta_pago_online = True
        self.company.epayco_public_key = "pub_xyz"
        self.company.epayco_p_key = "secreto_nunca_debe_salir"
        self.company.save(update_fields=["acepta_pago_online", "epayco_public_key", "epayco_p_key"])
        r = APIClient().get(f"/catalogo/company/{self.company.name}")
        self.assertEqual(r.status_code, 200, r.data)
        self.assertEqual(r.data["epayco_public_key"], "pub_xyz")
        self.assertNotIn("secreto_nunca_debe_salir", str(r.data))
        self.assertNotIn("epayco_p_key", r.data)
        self.assertNotIn("epayco_private_key_cifrada", r.data)
