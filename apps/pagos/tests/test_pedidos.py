from decimal import Decimal

from django.test import TestCase
from rest_framework.test import APIClient

from apps.base.models import TipoUsuario
from apps.base.tests.factories import make_company, make_descuento, make_product, make_tipo, make_user
from apps.colletion.models import ProductModel
from apps.pagos.models import PedidoModel


def _habilitar_pago_online(company):
    company.acepta_pago_online = True
    company.epayco_public_key = "pub_test_123"
    company.save(update_fields=["acepta_pago_online", "epayco_public_key"])


def _producto_publicado(company, creador, **kwargs):
    # El checkout online solo vende lo que está en el catálogo público
    # (mismo filtro que CatalogoListView); make_product() por defecto NO
    # publica (publicar=False), hay que marcarlo explícito acá.
    p = make_product(company, creador, **kwargs)
    p.publicar = True
    p.save(update_fields=["publicar"])
    return p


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
            "detalles": [{"producto": producto.id, "cantidad": cantidad}],
        }
        data.update(extra)
        return data

    def test_crear_pedido_ok(self):
        p = _producto_publicado(self.company, self.creador, valor="10000", stock=5, tipo=self.tipo)
        r = self.client.post(f"/pagos/{self.company.name}/crear/", self._payload(p), format="json")
        self.assertEqual(r.status_code, 201, r.data)
        pedido = PedidoModel.objects.get()
        self.assertEqual(pedido.estado, "pendiente")
        self.assertEqual(pedido.total, Decimal("10000"))
        self.assertEqual(pedido.detalles.get().valor_und, Decimal("10000"))
        self.assertIn("checkout", r.data)
        self.assertEqual(r.data["checkout"]["public_key"], "pub_test_123")

    def test_no_decrementa_stock_al_crear(self):
        p = _producto_publicado(self.company, self.creador, valor="10000", stock=5, tipo=self.tipo)
        self.client.post(f"/pagos/{self.company.name}/crear/", self._payload(p), format="json")
        p.refresh_from_db()
        self.assertEqual(p.unidades_disponibles, 5)

    def test_precio_tamperado_por_el_cliente_no_afecta_el_total(self):
        p = _producto_publicado(self.company, self.creador, valor="10000", stock=5, tipo=self.tipo)
        payload = self._payload(p)
        # El cliente intenta mandar su propio precio/total; el serializer de
        # creación no tiene esos campos, así que no deberían tener efecto.
        payload["detalles"][0]["valor"] = "1"
        payload["total"] = "1"
        r = self.client.post(f"/pagos/{self.company.name}/crear/", payload, format="json")
        self.assertEqual(r.status_code, 201, r.data)
        self.assertEqual(PedidoModel.objects.get().total, Decimal("10000"))

    def test_precio_recalcula_descuento_vigente(self):
        p = _producto_publicado(self.company, self.creador, valor="10000", stock=5, tipo=self.tipo)
        make_descuento(p, self.creador, porcentaje="20")
        r = self.client.post(f"/pagos/{self.company.name}/crear/", self._payload(p), format="json")
        self.assertEqual(r.status_code, 201, r.data)
        self.assertEqual(PedidoModel.objects.get().total, Decimal("8000"))

    def test_stock_insuficiente_400_no_crea_nada(self):
        p = _producto_publicado(self.company, self.creador, valor="10000", stock=1, tipo=self.tipo)
        r = self.client.post(f"/pagos/{self.company.name}/crear/", self._payload(p, cantidad=5), format="json")
        self.assertEqual(r.status_code, 400, r.data)
        self.assertEqual(PedidoModel.objects.count(), 0)

    def test_tienda_sin_pago_online_400(self):
        self.company.acepta_pago_online = False
        self.company.save(update_fields=["acepta_pago_online"])
        p = _producto_publicado(self.company, self.creador, valor="10000", stock=5, tipo=self.tipo)
        r = self.client.post(f"/pagos/{self.company.name}/crear/", self._payload(p), format="json")
        self.assertEqual(r.status_code, 400, r.data)
        self.assertEqual(PedidoModel.objects.count(), 0)

    def test_carrito_vacio_400(self):
        r = self.client.post(
            f"/pagos/{self.company.name}/crear/",
            {"cliente_nombre": "x", "cliente_telefono": "1", "detalles": []},
            format="json",
        )
        self.assertEqual(r.status_code, 400, r.data)


class PedidoMultiTenantTest(TestCase):
    def setUp(self):
        self.A, self.ana = make_company("pedidosa", "pedidosa@t.com", "900PA")
        self.B, self.beto = make_company("pedidosb", "pedidosb@t.com", "900PB")
        _habilitar_pago_online(self.A)
        _habilitar_pago_online(self.B)
        self.tipo_b = make_tipo(self.B, self.beto)
        self.client = APIClient()

    def test_no_se_puede_pedir_un_producto_de_otra_tienda(self):
        producto_b = make_product(self.B, self.beto, valor="10000", stock=5, tipo=self.tipo_b)
        r = self.client.post(
            f"/pagos/{self.A.name}/crear/",
            {
                "cliente_nombre": "x", "cliente_telefono": "1",
                "detalles": [{"producto": producto_b.id, "cantidad": 1}],
            },
            format="json",
        )
        self.assertEqual(r.status_code, 404, r.data)
        self.assertEqual(PedidoModel.objects.count(), 0)

    def test_staff_de_B_no_ve_pedidos_de_A(self):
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
