from decimal import Decimal

from django.test import TestCase
from rest_framework.test import APIClient

from apps.base.tests.factories import make_company
from apps.pagos.models import PedidoModel


def _pedido(company, creador, origen, estado_entrega, referencia, **extra):
    data = dict(
        estado="pagado" if origen == "online" else "pendiente",
        origen=origen, estado_entrega=estado_entrega,
        cliente_nombre="Cliente", cliente_telefono="3001234567",
        subtotal=Decimal("10000"), total=Decimal("10000"), referencia_pago=referencia,
        tienda=company, creado_por=creador,
    )
    data.update(extra)
    return PedidoModel.objects.create(**data)


class PedidoTableroListTest(TestCase):
    """GET /pagos/tablero/ — junta contra entrega, WhatsApp y online en una
    sola lista para el tablero principal del dashboard de pedidos."""

    def setUp(self):
        self.company, self.creador = make_company()
        self.client = APIClient()
        self.client.force_authenticate(self.creador)

    def test_junta_los_3_origenes_en_pendientes(self):
        _pedido(self.company, self.creador, "contra_entrega", "hablando", "PED-CE-1")
        _pedido(self.company, self.creador, "whatsapp", "empaquetando", "PED-WA-1")
        _pedido(self.company, self.creador, "online", "pendiente", "PED-ON-1")

        r = self.client.get("/pagos/tablero/")
        self.assertEqual(r.status_code, 200, r.data)
        origenes = {row["origen"] for row in r.data["results"]}
        self.assertEqual(origenes, {"contra_entrega", "whatsapp", "online"})

    def test_online_pendiente_aparece_aunque_no_tenga_estado_hablando(self):
        # Online nunca pasa por "hablando" (ver PedidoOnlineEmpaquetarView) —
        # el filtro de "pendientes" del tablero incluye ese estado igual
        # porque es compartido con contra_entrega/whatsapp.
        _pedido(self.company, self.creador, "online", "pendiente", "PED-ON-2")
        r = self.client.get("/pagos/tablero/")
        self.assertEqual(r.status_code, 200, r.data)
        self.assertEqual(len(r.data["results"]), 1)
        self.assertEqual(r.data["results"][0]["origen"], "online")

    def test_excluye_online_con_revision_de_stock_pendiente(self):
        _pedido(
            self.company, self.creador, "online", "pendiente", "PED-ON-3",
            requiere_revision_stock=True,
        )
        r = self.client.get("/pagos/tablero/")
        self.assertEqual(r.status_code, 200, r.data)
        self.assertEqual(r.data["results"], [])

    def test_fase_despachados_filtra_correctamente(self):
        _pedido(self.company, self.creador, "contra_entrega", "despachado", "PED-CE-2")
        _pedido(self.company, self.creador, "whatsapp", "empaquetando", "PED-WA-2")  # no debe salir

        r = self.client.get("/pagos/tablero/?fase=despachados")
        self.assertEqual(r.status_code, 200, r.data)
        self.assertEqual(len(r.data["results"]), 1)
        self.assertEqual(r.data["results"][0]["referencia_pago"], "PED-CE-2")

    def test_no_mezcla_pedidos_de_otra_tienda(self):
        otra, otro_creador = make_company("otratienda", "otra@t.com", "900OT")
        _pedido(otra, otro_creador, "contra_entrega", "pendiente", "PED-OTRA-1")
        _pedido(self.company, self.creador, "whatsapp", "pendiente", "PED-MIA-1")

        r = self.client.get("/pagos/tablero/")
        self.assertEqual(r.status_code, 200, r.data)
        referencias = {row["referencia_pago"] for row in r.data["results"]}
        self.assertEqual(referencias, {"PED-MIA-1"})
