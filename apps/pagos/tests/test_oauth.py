"""Conexión de la cuenta de Mercado Pago por OAuth: iniciar, callback,
renovación automática del token, y el respaldo de token manual."""
from datetime import timedelta
from unittest.mock import patch
from urllib.parse import parse_qs, urlparse

from django.core.cache import cache
from django.test import TestCase
from django.utils import timezone
from rest_framework.test import APIClient

from apps.base.tests.factories import make_company
from apps.pagos import mercadopago
from apps.pagos.crypto import descifrar
from apps.pagos.models import MercadoPagoCuenta

_TOKEN_RESPONSE = {
    "access_token": "APP_USR-token-real",
    "refresh_token": "TG-refresh-1",
    "expires_in": 15552000,
    "user_id": 123456,
    "public_key": "pk-abc",
    "live_mode": True,
}


class OAuthIniciarTest(TestCase):
    def setUp(self):
        self.company, self.creador = make_company()
        self.client = APIClient()

    def test_creator_only(self):
        from apps.base.models import TipoUsuario
        from apps.base.tests.factories import make_user
        worker = make_user("worker1", tipo=TipoUsuario.WORKER, company=self.company)
        self.client.force_authenticate(user=worker)
        r = self.client.get("/pagos/mercadopago/oauth/iniciar/")
        self.assertEqual(r.status_code, 403, r.data)

    def test_devuelve_url_con_state_y_cachea_code_verifier(self):
        self.client.force_authenticate(user=self.creador)
        r = self.client.get("/pagos/mercadopago/oauth/iniciar/")
        self.assertEqual(r.status_code, 200, r.data)
        url = r.data["url"]
        self.assertTrue(url.startswith("https://auth.mercadopago.com/authorization?"))
        qs = parse_qs(urlparse(url).query)
        self.assertEqual(qs["platform_id"], ["mp"])
        self.assertEqual(qs["code_challenge_method"], ["S256"])
        state = qs["state"][0]
        cacheado = cache.get(f"mp_oauth_state:{state}")
        self.assertIsNotNone(cacheado)
        self.assertEqual(cacheado["company_id"], self.company.id)


class OAuthCallbackTest(TestCase):
    def setUp(self):
        self.company, self.creador = make_company()
        self.client = APIClient()

    def _iniciar(self):
        self.client.force_authenticate(user=self.creador)
        r = self.client.get("/pagos/mercadopago/oauth/iniciar/")
        qs = parse_qs(urlparse(r.data["url"]).query)
        self.client.force_authenticate(user=None)
        return qs["state"][0]

    def test_callback_exitoso_conecta_la_cuenta(self):
        state = self._iniciar()
        with patch("apps.pagos.api.views.mercadopago.intercambiar_code", return_value=_TOKEN_RESPONSE):
            r = self.client.get(f"/pagos/mercadopago/oauth/callback/?state={state}&code=abc123")
        self.assertEqual(r.status_code, 302)
        self.assertEqual(r['Location'], "mystockapp://pago-online?conectado=1")

        cuenta = MercadoPagoCuenta.objects.get(tienda=self.company)
        self.assertEqual(cuenta.mp_metodo_conexion, "oauth")
        self.assertEqual(cuenta.mp_user_id, "123456")
        self.assertTrue(cuenta.mp_live_mode)
        self.assertEqual(descifrar(bytes(cuenta.mp_access_token_cifrado)), "APP_USR-token-real")
        self.assertIsNotNone(cuenta.mp_conectado_en)

    def test_state_es_de_un_solo_uso(self):
        state = self._iniciar()
        with patch("apps.pagos.api.views.mercadopago.intercambiar_code", return_value=_TOKEN_RESPONSE):
            self.client.get(f"/pagos/mercadopago/oauth/callback/?state={state}&code=abc123")
            r2 = self.client.get(f"/pagos/mercadopago/oauth/callback/?state={state}&code=otro")
        self.assertEqual(r2.status_code, 302)
        self.assertEqual(r2['Location'], "mystockapp://pago-online?conectado=0")

    def test_state_invalido_o_vencido_falla_prolijo(self):
        r = self.client.get("/pagos/mercadopago/oauth/callback/?state=no-existe&code=abc123")
        self.assertEqual(r.status_code, 302)
        self.assertEqual(r['Location'], "mystockapp://pago-online?conectado=0")

    def test_sin_state_o_code_falla_prolijo(self):
        r = self.client.get("/pagos/mercadopago/oauth/callback/")
        self.assertEqual(r.status_code, 302)
        self.assertEqual(r['Location'], "mystockapp://pago-online?conectado=0")

    def test_code_rechazado_por_mercado_pago_falla_prolijo(self):
        import requests
        state = self._iniciar()
        with patch(
            "apps.pagos.api.views.mercadopago.intercambiar_code",
            side_effect=requests.HTTPError("400"),
        ):
            r = self.client.get(f"/pagos/mercadopago/oauth/callback/?state={state}&code=abc123")
        self.assertEqual(r.status_code, 302)
        self.assertEqual(r['Location'], "mystockapp://pago-online?conectado=0")
        self.assertFalse(MercadoPagoCuenta.objects.filter(tienda=self.company).exists())


class OAuthDesconectarTest(TestCase):
    def setUp(self):
        self.company, self.creador = make_company()
        self.company.acepta_pago_online = True
        self.company.save(update_fields=["acepta_pago_online"])
        mercadopago.conectar_token_manual(self.company, "TEST-token")
        self.client = APIClient()
        self.client.force_authenticate(user=self.creador)

    def test_desconectar_borra_tokens_y_desactiva(self):
        r = self.client.post("/pagos/mercadopago/desconectar/")
        self.assertEqual(r.status_code, 200, r.data)
        self.company.refresh_from_db()
        self.assertFalse(self.company.acepta_pago_online)
        cuenta = MercadoPagoCuenta.objects.get(tienda=self.company)
        self.assertEqual(cuenta.mp_metodo_conexion, "")
        self.assertIsNone(cuenta.mp_access_token_cifrado)


class ObtenerTokenValidoTest(TestCase):
    def setUp(self):
        self.company, self.creador = make_company()

    def test_sin_cuenta_conectada_falla(self):
        with self.assertRaises(mercadopago.MercadoPagoError):
            mercadopago.obtener_token_valido(self.company)

    def test_token_manual_no_vence_nunca_solo(self):
        mercadopago.conectar_token_manual(self.company, "TEST-manual")
        token = mercadopago.obtener_token_valido(self.company)
        self.assertEqual(token, "TEST-manual")

    def test_token_oauth_vigente_no_se_renueva(self):
        mercadopago.conectar_cuenta(self.company, _TOKEN_RESPONSE)
        with patch("apps.pagos.mercadopago.requests.post") as mock_post:
            token = mercadopago.obtener_token_valido(self.company)
        mock_post.assert_not_called()
        self.assertEqual(token, "APP_USR-token-real")

    def test_token_por_vencer_se_renueva_y_rota_el_refresh(self):
        mercadopago.conectar_cuenta(self.company, _TOKEN_RESPONSE)
        cuenta = MercadoPagoCuenta.objects.get(tienda=self.company)
        cuenta.mp_token_expira_en = timezone.now() + timedelta(days=1)  # vence pronto
        cuenta.save(update_fields=["mp_token_expira_en"])

        nueva_respuesta = {**_TOKEN_RESPONSE, "access_token": "APP_USR-renovado", "refresh_token": "TG-refresh-2"}
        mock_resp = type("R", (), {"ok": True, "json": lambda self: nueva_respuesta, "raise_for_status": lambda self: None})()
        with patch("apps.pagos.mercadopago.requests.post", return_value=mock_resp) as mock_post:
            token = mercadopago.obtener_token_valido(self.company)
        mock_post.assert_called_once()
        self.assertEqual(token, "APP_USR-renovado")
        cuenta.refresh_from_db()
        self.assertEqual(descifrar(bytes(cuenta.mp_refresh_token_cifrado)), "TG-refresh-2")

    def test_renovacion_fallida_desconecta_la_tienda(self):
        import requests
        mercadopago.conectar_cuenta(self.company, _TOKEN_RESPONSE)
        self.company.acepta_pago_online = True
        self.company.save(update_fields=["acepta_pago_online"])
        cuenta = MercadoPagoCuenta.objects.get(tienda=self.company)
        cuenta.mp_token_expira_en = timezone.now() + timedelta(days=1)
        cuenta.save(update_fields=["mp_token_expira_en"])

        with patch("apps.pagos.mercadopago.requests.post", side_effect=requests.RequestException("down")):
            with self.assertRaises(mercadopago.MercadoPagoError):
                mercadopago.obtener_token_valido(self.company)

        self.company.refresh_from_db()
        self.assertFalse(self.company.acepta_pago_online)
        cuenta.refresh_from_db()
        self.assertEqual(cuenta.mp_metodo_conexion, "")


class TokenManualTrasMigracionTest(TestCase):
    """Simula el resultado de la migración de datos 0004 (tiendas con token
    manual de antes de OAuth) — tienen que seguir cobrando sin tocar nada."""
    def setUp(self):
        self.company, self.creador = make_company()

    def test_tienda_con_token_manual_sigue_funcionando(self):
        mercadopago.conectar_token_manual(self.company, "APP_USR-viejo-manual")
        cuenta = MercadoPagoCuenta.objects.get(tienda=self.company)
        self.assertEqual(cuenta.mp_metodo_conexion, "manual")
        self.assertEqual(mercadopago.obtener_token_valido(self.company), "APP_USR-viejo-manual")
        self.assertEqual(mercadopago.modo(self.company), "producción")
