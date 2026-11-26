from datetime import date, datetime, time, timedelta
from decimal import Decimal

from django.core.cache import cache
from django.db import connection
from django.test import TestCase
from django.test.utils import CaptureQueriesContext
from django.utils import timezone
from rest_framework.test import APIClient

from apps.base.models import TipoUsuario
from apps.base.tests.factories import make_company, make_product, make_user
from apps.shoppingcart.models import CajaModel, Factura, FacturaDetalle


def make_venta(company, creador, producto, cantidad, cuando=None, descuento=0, costo_mayorista=0):
    """Factura de una línea. FacturaDetalle.save() congela el snapshot del
    producto; subtotal se pasa a mano. `cuando` (aware) fuerza creado_en
    (auto_now_add) vía UPDATE posterior. `descuento` = % general de la factura.
    `costo_mayorista` = costo UNITARIO (valor_mayor_und se guarda como total
    de línea, ver comentario en inventrio_views.py)."""
    bruto = Decimal(producto.valor) * cantidad
    factura = Factura.objects.create(
        subtotal=bruto, descuento_porcentaje=descuento,
        total=bruto * (100 - Decimal(descuento)) / 100,
        tienda=company, creado_por=creador,
    )
    det = FacturaDetalle.objects.create(
        factura=factura, producto=producto, cantidad=cantidad,
        subtotal=Decimal(producto.valor) * cantidad,
        valor_und=0, valor_mayor_und=Decimal(costo_mayorista) * cantidad, valor_con_CF=0,
        tienda=company, creado_por=creador,
    )
    if cuando is not None:
        FacturaDetalle.objects.filter(pk=det.pk).update(creado_en=cuando)
        Factura.objects.filter(pk=factura.pk).update(fecha=cuando)
    return factura


def make_devolucion(company, creador, factura_detalle, cantidad, cuando=None):
    """Devolución directa de una línea, por ORM (sin pasar por el endpoint,
    que exigiría una caja/permiso real). `cuando` fuerza creado_en de la
    devolución Y su detalle, para simular que se hizo en una fecha distinta
    a la de la venta original."""
    from apps.shoppingcart.models import Devolucion, DevolucionDetalle
    subtotal = Decimal(factura_detalle.subtotal) * cantidad / factura_detalle.cantidad
    dev = Devolucion.objects.create(
        factura=factura_detalle.factura, total=subtotal,
        tienda=company, creado_por=creador,
    )
    det = DevolucionDetalle.objects.create(
        devolucion=dev, factura_detalle=factura_detalle, cantidad=cantidad,
        subtotal=subtotal, tienda=company, creado_por=creador,
    )
    if cuando is not None:
        Devolucion.objects.filter(pk=dev.pk).update(creado_en=cuando)
        DevolucionDetalle.objects.filter(pk=det.pk).update(creado_en=cuando)
    return dev


def make_caja_cerrada(company, creador, diferencia, cuando=None):
    """Caja ya cerrada con una diferencia dada (negativa = faltante, positiva
    = sobrante). `cuando` fuerza `cerrada_en` — el reporte agrupa por la
    fecha de CIERRE, no la de apertura."""
    caja = CajaModel.objects.create(
        monto_apertura=Decimal("0"), monto_cierre_declarado=Decimal("0"),
        monto_cierre_esperado=Decimal(str(-diferencia)), diferencia=Decimal(str(diferencia)),
        cerrada_en=cuando or timezone.now(), cerrada_por=creador,
        tienda=company, creado_por=creador,
    )
    return caja


class InventarioDiarioTest(TestCase):
    def setUp(self):
        cache.clear()
        self.company, self.creador = make_company(
            nombre="tiendauno", email="uno@test.com", nit="900001")
        self.prod = make_product(self.company, self.creador, valor="1000")
        self.client = APIClient()
        self.client.force_authenticate(user=self.creador)

    def test_agrega_por_dia_y_shape_paginado(self):
        make_venta(self.company, self.creador, self.prod, 3)
        make_venta(self.company, self.creador, self.prod, 2)
        hoy = date.today()

        r = self.client.get(f"/inventario/?month={hoy.month}&year={hoy.year}")
        self.assertEqual(r.status_code, 200)
        self.assertIn("results", r.data)
        self.assertEqual(r.data["count"], 1)
        fila = r.data["results"][0]
        self.assertEqual(fila["fecha"], hoy.isoformat())
        self.assertEqual(fila["facturas_total"], 2)
        self.assertEqual(fila["productos_vendidos"], 5)
        self.assertEqual(Decimal(str(fila["total_subtotal"])), Decimal("5000"))

    def test_agrupa_por_dia_local_no_utc(self):
        # Venta a las 23:30 hora local de hoy: debe caer en HOY, no en mañana
        # (en UTC serían las 04:30 del día siguiente).
        tz = timezone.get_current_timezone()
        hoy = date.today()
        tarde = timezone.make_aware(datetime.combine(hoy, time(23, 30)), tz)
        make_venta(self.company, self.creador, self.prod, 1, cuando=tarde)

        r = self.client.get(f"/inventario/?month={hoy.month}&year={hoy.year}")
        self.assertEqual([f["fecha"] for f in r.data["results"]], [hoy.isoformat()])

    def test_dias_sin_ventas_no_aparecen(self):
        make_venta(self.company, self.creador, self.prod, 1)
        hoy = date.today()
        r = self.client.get(f"/inventario/?month={hoy.month}&year={hoy.year}")
        self.assertEqual(r.data["count"], 1)  # solo el día de la venta

    def test_aislamiento_por_tienda(self):
        otra, otro = make_company(nombre="tiendados", email="d@test.com", nit="900002")
        pot = make_product(otra, otro, valor="1000")
        make_venta(otra, otro, pot, 9)
        make_venta(self.company, self.creador, self.prod, 1)
        hoy = date.today()

        r = self.client.get(f"/inventario/?month={hoy.month}&year={hoy.year}")
        self.assertEqual(r.data["results"][0]["productos_vendidos"], 1)

    def test_otros_roles_403(self):
        admin = make_user("invadmin", tipo=TipoUsuario.ADMIN, company=self.company)
        ca = APIClient()
        ca.force_authenticate(user=admin)
        self.assertEqual(ca.get("/inventario/").status_code, 403)

    def test_mes_o_anio_invalido_400(self):
        self.assertEqual(self.client.get("/inventario/?month=13&year=2026").status_code, 400)
        self.assertEqual(self.client.get("/inventario/?month=2&year=1990").status_code, 400)
        self.assertEqual(self.client.get("/inventario/?month=abc&year=2026").status_code, 400)


class InventarioResumenYMensualTest(TestCase):
    def setUp(self):
        cache.clear()
        self.company, self.creador = make_company(
            nombre="tiendauno", email="uno@test.com", nit="900001")
        self.prod = make_product(self.company, self.creador, valor="1000",
                                 valor_mayor="600")
        self.client = APIClient()
        self.client.force_authenticate(user=self.creador)

    def test_resumen_agrega_el_mes(self):
        make_venta(self.company, self.creador, self.prod, 4)
        hoy = date.today()
        r = self.client.get(f"/inventario/resumen/?month={hoy.month}&year={hoy.year}")
        self.assertEqual(r.status_code, 200)
        res = r.data["resumen"]
        self.assertEqual(res["productos_vendidos"], 4)
        self.assertEqual(Decimal(str(res["total_ventas"])), Decimal("4000"))

    def test_total_ventas_descuenta_el_descuento_general(self):
        make_venta(self.company, self.creador, self.prod, 4, descuento=10)
        make_venta(self.company, self.creador, self.prod, 1)
        hoy = date.today()
        q = f"?month={hoy.month}&year={hoy.year}"

        r = self.client.get(f"/inventario/resumen/{q}")
        # 4000 con 10% = 3600, + 1000 sin descuento
        self.assertEqual(Decimal(str(r.data["resumen"]["total_ventas"])), Decimal("4600"))

        r = self.client.get(f"/inventario/{q}")
        self.assertEqual(Decimal(str(r.data["results"][0]["total_subtotal"])), Decimal("4600"))

    def test_factura_multilinea_no_multiplica_el_total(self):
        otro = make_product(self.company, self.creador, nombre="Otro", valor="500")
        factura = make_venta(self.company, self.creador, self.prod, 1)
        FacturaDetalle.objects.create(
            factura=factura, producto=otro, cantidad=2, subtotal=Decimal("1000"),
            valor_und=0, valor_mayor_und=0, valor_con_CF=0,
            tienda=self.company, creado_por=self.creador,
        )
        Factura.objects.filter(pk=factura.pk).update(total=Decimal("2000"))
        hoy = date.today()
        r = self.client.get(f"/inventario/resumen/?month={hoy.month}&year={hoy.year}")
        self.assertEqual(Decimal(str(r.data["resumen"]["total_ventas"])), Decimal("2000"))
        self.assertEqual(r.data["resumen"]["productos_vendidos"], 3)

    def test_resumen_valida(self):
        self.assertEqual(self.client.get("/inventario/resumen/?month=13").status_code, 400)
        self.assertEqual(self.client.get("/inventario/resumen/?year=1990").status_code, 400)
        self.assertEqual(self.client.get("/inventario/resumen/").status_code, 200)

    def test_ganancia_por_consignacion_separa_lo_propio_de_lo_ajeno(self):
        # Propio: valor 1000, costo 600 -> ganancia 400 (x2 unidades = 800).
        make_venta(self.company, self.creador, self.prod, 2)
        # Consignación: valor 900, costo 500 -> ganancia 400.
        ajeno = make_product(
            self.company, self.creador, nombre="De Un Tercero",
            valor="900", valor_mayor="500", es_consignacion=True,
        )
        make_venta(self.company, self.creador, ajeno, 1)

        hoy = date.today()
        r = self.client.get(f"/inventario/resumen/?month={hoy.month}&year={hoy.year}")
        self.assertEqual(r.status_code, 200, r.data)
        desglose = r.data["ganancia_por_consignacion"]

        self.assertEqual(desglose["propio"]["productos_vendidos"], 2)
        self.assertEqual(Decimal(str(desglose["propio"]["ganancia"])), Decimal("800"))

        self.assertEqual(desglose["consignacion"]["productos_vendidos"], 1)
        self.assertEqual(Decimal(str(desglose["consignacion"]["total_ventas"])), Decimal("900"))
        self.assertEqual(Decimal(str(desglose["consignacion"]["ganancia"])), Decimal("400"))

    def test_ganancia_por_consignacion_descuenta_las_devoluciones_de_cada_lado(self):
        # Propio: vende 2 a $1000 (costo 600), devuelve 1 -> se pierde su
        # margen completo (400): ganancia bruta 800 -> ajustada 400.
        factura_propio = make_venta(self.company, self.creador, self.prod, 2)
        detalle_propio = FacturaDetalle.objects.get(factura=factura_propio)
        make_devolucion(self.company, self.creador, detalle_propio, 1)

        # Consignación: vende 1 a $900 (costo 500), se devuelve completa. El
        # costo (lo que se le debe al tercero) no se resta al devolver -ver
        # docstring de _ganancia_por_consignacion-, así que queda en negativo:
        # (900-900) - (500-0) = -500.
        ajeno = make_product(
            self.company, self.creador, nombre="De Un Tercero",
            valor="900", valor_mayor="500", es_consignacion=True,
        )
        factura_ajeno = make_venta(self.company, self.creador, ajeno, 1)
        detalle_ajeno = FacturaDetalle.objects.get(factura=factura_ajeno)
        make_devolucion(self.company, self.creador, detalle_ajeno, 1)

        hoy = date.today()
        r = self.client.get(f"/inventario/resumen/?month={hoy.month}&year={hoy.year}")
        self.assertEqual(r.status_code, 200, r.data)
        desglose = r.data["ganancia_por_consignacion"]

        self.assertEqual(Decimal(str(desglose["propio"]["total_devuelto"])), Decimal("1000"))
        self.assertEqual(Decimal(str(desglose["propio"]["ganancia"])), Decimal("400"))

        self.assertEqual(Decimal(str(desglose["consignacion"]["total_devuelto"])), Decimal("900"))
        self.assertEqual(Decimal(str(desglose["consignacion"]["ganancia"])), Decimal("-500"))

    def test_devolucion_aparece_en_su_propia_fecha_no_la_de_la_venta(self):
        factura = make_venta(self.company, self.creador, self.prod, 3)
        detalle = FacturaDetalle.objects.get(factura=factura)

        hoy = date.today()
        anterior_y, anterior_m = (
            (hoy.year - 1, 12) if hoy.month == 1 else (hoy.year, hoy.month - 1)
        )
        cuando = timezone.make_aware(datetime(anterior_y, anterior_m, 15))
        make_devolucion(self.company, self.creador, detalle, 1, cuando=cuando)

        # El mes de la VENTA no cambia: sigue con las 3 unidades vendidas.
        r_venta = self.client.get(
            f"/inventario/resumen/?month={hoy.month}&year={hoy.year}"
        )
        res_venta = r_venta.data["resumen"]
        self.assertEqual(res_venta["productos_vendidos"], 3)
        self.assertEqual(Decimal(str(res_venta["total_ventas"])), Decimal("3000"))
        self.assertEqual(res_venta["total_devoluciones"], 0)
        self.assertEqual(Decimal(str(res_venta["total_ventas_netas"])), Decimal("3000"))

        # El mes de la DEVOLUCIÓN sí la refleja, y no tiene ventas propias.
        r_dev = self.client.get(
            f"/inventario/resumen/?month={anterior_m}&year={anterior_y}"
        )
        res_dev = r_dev.data["resumen"]
        self.assertEqual(res_dev["productos_vendidos"], 0)
        self.assertEqual(res_dev["productos_devueltos"], 1)
        self.assertEqual(Decimal(str(res_dev["total_devoluciones"])), Decimal("1000"))
        self.assertEqual(Decimal(str(res_dev["total_ventas_netas"])), Decimal("-1000"))

    def test_ganancia_neta_descuenta_el_costo_de_lo_devuelto(self):
        # Vende 3 a $1000 (costo $600 c/u) y devuelve 1 el mismo día.
        factura = make_venta(
            self.company, self.creador, self.prod, 3, costo_mayorista=600,
        )
        detalle = FacturaDetalle.objects.get(factura=factura)
        make_devolucion(self.company, self.creador, detalle, 1)

        hoy = date.today()
        r = self.client.get(f"/inventario/resumen/?month={hoy.month}&year={hoy.year}")
        resumen = r.data["resumen"]
        self.assertEqual(Decimal(str(resumen["total_ventas"])), Decimal("3000"))
        self.assertEqual(Decimal(str(resumen["valor_al_por_mayor"])), Decimal("1800"))
        self.assertEqual(Decimal(str(resumen["total_devoluciones"])), Decimal("1000"))
        self.assertEqual(Decimal(str(resumen["total_ventas_netas"])), Decimal("2000"))
        # Costo de la unidad devuelta (600), expuesto para que el frontend
        # pueda mostrar el ajuste en vez de dejarlo escondido.
        self.assertEqual(Decimal(str(resumen["costo_devuelto"])), Decimal("600"))
        # Sin la devolución la ganancia sería 3000-1800=1200; al devolver 1
        # unidad se pierde exactamente su margen (1000-600=400) -> 800.
        self.assertEqual(Decimal(str(resumen["ganancia_neta"])), Decimal("800"))

    def test_ganancia_neta_sin_devoluciones_no_cambia(self):
        make_venta(self.company, self.creador, self.prod, 2, costo_mayorista=600)
        hoy = date.today()
        r = self.client.get(f"/inventario/resumen/?month={hoy.month}&year={hoy.year}")
        resumen = r.data["resumen"]
        self.assertEqual(Decimal(str(resumen["ganancia_neta"])), Decimal("800"))  # 2000-1200

    def test_perdida_de_caja_aparece_en_el_resumen_del_mes(self):
        hoy = date.today()
        make_caja_cerrada(self.company, self.creador, Decimal("-5000"))
        r = self.client.get(f"/inventario/resumen/?month={hoy.month}&year={hoy.year}")
        resumen = r.data["resumen"]
        self.assertEqual(Decimal(str(resumen["perdidas_caja"])), Decimal("5000"))
        self.assertEqual(Decimal(str(resumen["sobrantes_caja"])), Decimal("0"))

    def test_sobrante_de_caja_aparece_en_el_resumen_del_mes(self):
        hoy = date.today()
        make_caja_cerrada(self.company, self.creador, Decimal("3000"))
        r = self.client.get(f"/inventario/resumen/?month={hoy.month}&year={hoy.year}")
        resumen = r.data["resumen"]
        self.assertEqual(Decimal(str(resumen["perdidas_caja"])), Decimal("0"))
        self.assertEqual(Decimal(str(resumen["sobrantes_caja"])), Decimal("3000"))

    def test_caja_cuenta_por_fecha_de_cierre_no_de_apertura(self):
        hoy = date.today()
        anterior_y, anterior_m = (
            (hoy.year - 1, 12) if hoy.month == 1 else (hoy.year, hoy.month - 1)
        )
        cuando = timezone.make_aware(datetime(anterior_y, anterior_m, 20))
        make_caja_cerrada(self.company, self.creador, Decimal("-1000"), cuando=cuando)

        r_hoy = self.client.get(f"/inventario/resumen/?month={hoy.month}&year={hoy.year}")
        self.assertEqual(Decimal(str(r_hoy.data["resumen"]["perdidas_caja"])), Decimal("0"))

        r_mes_pasado = self.client.get(
            f"/inventario/resumen/?month={anterior_m}&year={anterior_y}"
        )
        self.assertEqual(
            Decimal(str(r_mes_pasado.data["resumen"]["perdidas_caja"])), Decimal("1000"),
        )

    def test_mensual_lista_meses_con_ventas(self):
        make_venta(self.company, self.creador, self.prod, 2)
        r = self.client.get("/inventario/mensual/")
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.data["count"], 1)
        primero_mes = date.today().replace(day=1).isoformat()
        self.assertEqual(r.data["results"][0]["fecha"], primero_mes)


class InventarioCacheTest(TestCase):
    def setUp(self):
        cache.clear()
        self.company, self.creador = make_company(
            nombre="tiendauno", email="uno@test.com", nit="900001")
        self.prod = make_product(self.company, self.creador, valor="1000")
        self.client = APIClient()
        self.client.force_authenticate(user=self.creador)
        self.hoy = date.today()

    def _get(self):
        return self.client.get(
            f"/inventario/resumen/?month={self.hoy.month}&year={self.hoy.year}")

    @staticmethod
    def _agg_queries(ctx):
        return [q for q in ctx.captured_queries
                if "facturadetalle" in q["sql"].lower()]

    def test_segunda_lectura_desde_cache_y_bump_invalida(self):
        make_venta(self.company, self.creador, self.prod, 1)

        with CaptureQueriesContext(connection) as c1:
            r1 = self._get()
        self.assertEqual(r1.data["resumen"]["productos_vendidos"], 1)
        self.assertTrue(self._agg_queries(c1))  # la 1ª vez sí agrega

        with CaptureQueriesContext(connection) as c2:
            self._get()
        self.assertEqual(self._agg_queries(c2), [])  # la 2ª, de caché

        # Nueva venta -> el signal (on_commit) invalida -> la lectura refleja.
        with self.captureOnCommitCallbacks(execute=True):
            make_venta(self.company, self.creador, self.prod, 5)

        r3 = self._get()
        self.assertEqual(r3.data["resumen"]["productos_vendidos"], 6)


class InventarioProductosTest(TestCase):
    def setUp(self):
        cache.clear()
        self.company, self.creador = make_company(
            nombre="tiendauno", email="uno@test.com", nit="900001")
        self.client = APIClient()
        self.client.force_authenticate(user=self.creador)

    def test_solo_cuenta_disponibles(self):
        from apps.colletion.models import ProductModel
        make_product(self.company, self.creador, nombre="Visible",
                     stock=10, valor="100", valor_mayor="60")
        oculto = make_product(self.company, self.creador, nombre="Oculto",
                              stock=10, valor="100", valor_mayor="60")
        ProductModel.objects.filter(pk=oculto.pk).update(disponible=False)

        for call in (self.client.get, self.client.post):
            r = call("/inventario/productos/")
            self.assertEqual(r.status_code, 200)
            self.assertEqual(r.data["total_unidades_disponibles"], 10)
            self.assertEqual(Decimal(str(r.data["total_precio_venta"])), Decimal("1000"))

    def test_consignacion_queda_fuera_del_total_propio_y_aparte(self):
        make_product(self.company, self.creador, nombre="Propio",
                     stock=10, valor="100", valor_mayor="60")
        make_product(self.company, self.creador, nombre="De Un Tercero",
                     stock=0, valor="100", valor_mayor="60", es_consignacion=True)

        r = self.client.get("/inventario/productos/")
        self.assertEqual(r.status_code, 200)
        # El total "mío" no incluye la consignación.
        self.assertEqual(r.data["total_unidades_disponibles"], 10)
        self.assertEqual(Decimal(str(r.data["total_precio_venta"])), Decimal("1000"))
        self.assertEqual(r.data["consignacion"]["total_productos"], 1)
        self.assertEqual(Decimal(str(r.data["consignacion"]["costo_surtido"])), Decimal("60"))

    def test_costo_surtido_consignacion_suma_una_unidad_de_cada_producto(self):
        # La consignación no lleva cantidad/stock -> el costo de surtir es el
        # costo por unidad de cada producto (no se multiplica por stock).
        make_product(self.company, self.creador, nombre="Tercero A",
                     stock=0, valor="100", valor_mayor="60", es_consignacion=True)
        make_product(self.company, self.creador, nombre="Tercero B",
                     stock=0, valor="200", valor_mayor="130", es_consignacion=True)

        r = self.client.get("/inventario/productos/")
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.data["consignacion"]["total_productos"], 2)
        self.assertEqual(Decimal(str(r.data["consignacion"]["costo_surtido"])), Decimal("190"))

    def test_costo_surtido_consignacion_ignora_no_disponibles(self):
        from apps.colletion.models import ProductModel
        oculto = make_product(self.company, self.creador, nombre="Tercero Oculto",
                              stock=0, valor="100", valor_mayor="60", es_consignacion=True)
        ProductModel.objects.filter(pk=oculto.pk).update(disponible=False)

        r = self.client.get("/inventario/productos/")
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.data["consignacion"]["total_productos"], 0)
        self.assertEqual(Decimal(str(r.data["consignacion"]["costo_surtido"])), Decimal("0"))
