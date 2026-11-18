from datetime import timedelta
from decimal import Decimal

from django.test import TestCase
from django.utils import timezone
from rest_framework.test import APIClient

from apps.base.tests.factories import make_company
from apps.pagos.models import PedidoModel
from apps.pagos.services import expirar_pendientes


def _pedido(company, creador, estado="pendiente", creado_en=None, referencia="PED-X-1"):
    p = PedidoModel.objects.create(
        estado=estado, cliente_nombre="x", cliente_telefono="1",
        subtotal=Decimal("1000"), total=Decimal("1000"), referencia_pago=referencia,
        tienda=company, creado_por=creador,
    )
    if creado_en is not None:
        PedidoModel.objects.filter(pk=p.pk).update(creado_en=creado_en)
        p.refresh_from_db()
    return p


class PedidoEstadoPublicoTest(TestCase):
    def setUp(self):
        self.company, self.creador = make_company()
        self.client = APIClient()

    def test_estado_no_expone_pii_ni_montos(self):
        pedido = _pedido(self.company, self.creador)
        r = self.client.get(f"/pagos/estado/{pedido.referencia_pago}/")
        self.assertEqual(r.status_code, 200, r.data)
        self.assertEqual(set(r.data.keys()), {"estado"})

    def test_referencia_desconocida_404(self):
        r = self.client.get("/pagos/estado/NO-EXISTE/")
        self.assertEqual(r.status_code, 404)

    def test_pendiente_viejo_se_expira_solo_al_consultar(self):
        viejo = timezone.now() - timedelta(minutes=31)
        pedido = _pedido(self.company, self.creador, creado_en=viejo)
        r = self.client.get(f"/pagos/estado/{pedido.referencia_pago}/")
        self.assertEqual(r.data["estado"], "cancelado")

    def test_pendiente_reciente_no_se_expira(self):
        pedido = _pedido(self.company, self.creador)
        r = self.client.get(f"/pagos/estado/{pedido.referencia_pago}/")
        self.assertEqual(r.data["estado"], "pendiente")


class ExpirarPendientesServiceTest(TestCase):
    def setUp(self):
        self.company, self.creador = make_company()

    def test_no_toca_pagados_ni_fallidos(self):
        viejo = timezone.now() - timedelta(minutes=31)
        pagado = _pedido(self.company, self.creador, estado="pagado", creado_en=viejo, referencia="PED-X-2")
        expirar_pendientes(tienda=self.company)
        pagado.refresh_from_db()
        self.assertEqual(pagado.estado, "pagado")
