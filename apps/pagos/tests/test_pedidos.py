from decimal import Decimal
from unittest.mock import patch

from django.test import TestCase
from rest_framework.test import APIClient

from apps.base.models import TipoUsuario
from apps.base.tests.factories import make_company, make_descuento, make_product, make_tipo, make_user
from apps.pagos.models import PedidoModel


def _habilitar_pago_online(company):
    # `mercadopago.crear_preferencia`/`consultar_pago` están mockeados en
    # todos los tests de este módulo (no llaman de verdad a Mercado Pago), así
    # que no hace falta una cuenta conectada de verdad — solo el toggle.
    company.acepta_pago_online = True
    company.save(update_fields=["acepta_pago_online"])


def _producto_publicado(company, creador, **kwargs):
    # El checkout online solo vende lo que está en el catálogo público
    # (mismo filtro que CatalogoListView); make_product() por defecto NO
    # publica (publicar=False), hay que marcarlo explícito acá.
    p = make_product(company, creador, **kwargs)
    p.publicar = True
    p.save(update_fields=["publicar"])
    return p


# PedidoCreateView llama a la API real de Mercado Pago al crear un pedido —
# se mockea en todos los tests de este módulo para no depender de la red.
_CHECKOUT_URL = "https://www.mercadopago.com/checkout/fake"


@patch("apps.pagos.api.views.mercadopago.crear_preferencia", return_value=_CHECKOUT_URL)
class PedidoCreateTest(TestCase):
    def setUp(self):
        self.company, self.creador = make_company()
        _habilitar_pago_online(self.company)
        self.tipo = make_tipo(self.company, self.creador)
        self.client = APIClient()

    def _payload(self, producto, cantidad=1, **extra):
        data = {
            "cliente_nombre": "Juan Cliente",
            "cliente_telefono": "3001234567",
            "cliente_email": "juan@example.com",
            "detalles": [{"producto": producto.id, "cantidad": cantidad}],
        }
        data.update(extra)
        return data

    def test_crear_pedido_ok(self, mock_crear):
        p = _producto_publicado(self.company, self.creador, valor="10000", stock=5, tipo=self.tipo)
        r = self.client.post(f"/pagos/{self.company.name}/crear/", self._payload(p), format="json")
        self.assertEqual(r.status_code, 201, r.data)
        pedido = PedidoModel.objects.get()
        self.assertEqual(pedido.estado, "pendiente")
        self.assertEqual(pedido.total, Decimal("10000"))
        self.assertEqual(pedido.detalles.get().valor_und, Decimal("10000"))
        self.assertEqual(r.data["checkout_url"], _CHECKOUT_URL)
        mock_crear.assert_called_once()

    def test_no_decrementa_stock_al_crear(self, mock_crear):
        p = _producto_publicado(self.company, self.creador, valor="10000", stock=5, tipo=self.tipo)
        self.client.post(f"/pagos/{self.company.name}/crear/", self._payload(p), format="json")
        p.refresh_from_db()
        self.assertEqual(p.unidades_disponibles, 5)

    def test_precio_tamperado_por_el_cliente_no_afecta_el_total(self, mock_crear):
        p = _producto_publicado(self.company, self.creador, valor="10000", stock=5, tipo=self.tipo)
        payload = self._payload(p)
        # El cliente intenta mandar su propio precio/total; el serializer de
        # creación no tiene esos campos, así que no deberían tener efecto.
        payload["detalles"][0]["valor"] = "1"
        payload["total"] = "1"
        r = self.client.post(f"/pagos/{self.company.name}/crear/", payload, format="json")
        self.assertEqual(r.status_code, 201, r.data)
        self.assertEqual(PedidoModel.objects.get().total, Decimal("10000"))

    def test_precio_recalcula_descuento_vigente(self, mock_crear):
        p = _producto_publicado(self.company, self.creador, valor="10000", stock=5, tipo=self.tipo)
        make_descuento(p, self.creador, porcentaje="20")
        r = self.client.post(f"/pagos/{self.company.name}/crear/", self._payload(p), format="json")
        self.assertEqual(r.status_code, 201, r.data)
        self.assertEqual(PedidoModel.objects.get().total, Decimal("8000"))

    def test_stock_insuficiente_400_no_crea_nada(self, mock_crear):
        p = _producto_publicado(self.company, self.creador, valor="10000", stock=1, tipo=self.tipo)
        r = self.client.post(f"/pagos/{self.company.name}/crear/", self._payload(p, cantidad=5), format="json")
        self.assertEqual(r.status_code, 400, r.data)
        self.assertEqual(PedidoModel.objects.count(), 0)
        mock_crear.assert_not_called()

    def test_tienda_sin_pago_online_400(self, mock_crear):
        self.company.acepta_pago_online = False
        self.company.save(update_fields=["acepta_pago_online"])
        p = _producto_publicado(self.company, self.creador, valor="10000", stock=5, tipo=self.tipo)
        r = self.client.post(f"/pagos/{self.company.name}/crear/", self._payload(p), format="json")
        self.assertEqual(r.status_code, 400, r.data)
        self.assertEqual(PedidoModel.objects.count(), 0)

    def test_carrito_vacio_400(self, mock_crear):
        r = self.client.post(
            f"/pagos/{self.company.name}/crear/",
            {"cliente_nombre": "x", "cliente_telefono": "1", "detalles": []},
            format="json",
        )
        self.assertEqual(r.status_code, 400, r.data)

    def test_email_invalido_400(self, mock_crear):
        p = _producto_publicado(self.company, self.creador, valor="10000", stock=5, tipo=self.tipo)
        payload = self._payload(p, cliente_email="no-es-un-correo")
        r = self.client.post(f"/pagos/{self.company.name}/crear/", payload, format="json")
        self.assertEqual(r.status_code, 400, r.data)
        self.assertIn("cliente_email", r.data)
        self.assertEqual(PedidoModel.objects.count(), 0)

    def test_email_requerido_400(self, mock_crear):
        p = _producto_publicado(self.company, self.creador, valor="10000", stock=5, tipo=self.tipo)
        payload = self._payload(p)
        del payload["cliente_email"]
        r = self.client.post(f"/pagos/{self.company.name}/crear/", payload, format="json")
        self.assertEqual(r.status_code, 400, r.data)
        self.assertIn("cliente_email", r.data)

    def test_telefono_invalido_400(self, mock_crear):
        p = _producto_publicado(self.company, self.creador, valor="10000", stock=5, tipo=self.tipo)
        for telefono in ("3001234", "12345678901", "2001234567"):
            payload = self._payload(p, cliente_telefono=telefono)
            r = self.client.post(f"/pagos/{self.company.name}/crear/", payload, format="json")
            self.assertEqual(r.status_code, 400, r.data)
            self.assertIn("cliente_telefono", r.data)
        self.assertEqual(PedidoModel.objects.count(), 0)

    def test_telefono_con_prefijo_57_se_normaliza(self, mock_crear):
        p = _producto_publicado(self.company, self.creador, valor="10000", stock=5, tipo=self.tipo)
        payload = self._payload(p, cliente_telefono="+57 300 123 4567")
        r = self.client.post(f"/pagos/{self.company.name}/crear/", payload, format="json")
        self.assertEqual(r.status_code, 201, r.data)
        self.assertEqual(PedidoModel.objects.get().cliente_telefono, "3001234567")


@patch("apps.pagos.api.views.mercadopago.crear_preferencia", return_value=_CHECKOUT_URL)
class PedidoMultiTenantTest(TestCase):
    def setUp(self):
        self.A, self.ana = make_company("pedidosa", "pedidosa@t.com", "900PA")
        self.B, self.beto = make_company("pedidosb", "pedidosb@t.com", "900PB")
        _habilitar_pago_online(self.A)
        _habilitar_pago_online(self.B)
        self.tipo_b = make_tipo(self.B, self.beto)
        self.client = APIClient()

    def test_no_se_puede_pedir_un_producto_de_otra_tienda(self, mock_crear):
        producto_b = make_product(self.B, self.beto, valor="10000", stock=5, tipo=self.tipo_b)
        r = self.client.post(
            f"/pagos/{self.A.name}/crear/",
            {
                "cliente_nombre": "x", "cliente_telefono": "3001234567",
                "cliente_email": "x@example.com",
                "detalles": [{"producto": producto_b.id, "cantidad": 1}],
            },
            format="json",
        )
        self.assertEqual(r.status_code, 404, r.data)
        self.assertEqual(PedidoModel.objects.count(), 0)

    def test_staff_de_B_no_ve_pedidos_de_A(self, mock_crear):
        PedidoModel.objects.create(
            estado="pagado", cliente_nombre="x", cliente_telefono="1",
            subtotal=Decimal("1000"), total=Decimal("1000"), referencia_pago="PED-A-1",
            tienda=self.A, creado_por=self.ana,
        )
        beto_client = APIClient()
        beto_client.force_authenticate(self.beto)
        r = beto_client.get("/pagos/")
        self.assertEqual(r.status_code, 200, r.data)
        self.assertEqual(len(r.data["results"]), 0)


class PedidoListPermissionTest(TestCase):
    def setUp(self):
        self.company, self.creador = make_company()

    def test_worker_puede_listar(self):
        worker = make_user("wk_pedidos", tipo=TipoUsuario.WORKER, company=self.company)
        c = APIClient(); c.force_authenticate(worker)
        r = c.get("/pagos/")
        self.assertEqual(r.status_code, 200, r.data)

    def test_anonimo_no_puede_listar(self):
        r = APIClient().get("/pagos/")
        self.assertEqual(r.status_code, 401, r.data)
