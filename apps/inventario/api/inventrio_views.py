"""Reportes de inventario calculados al leer desde `FacturaDetalle`.

Antes se servían de tablas precalculadas (`ReporteVentasDiario/Mensual`) que solo
llenaba Celery beat. Para el volumen del proyecto agregar en caliente por
tienda/periodo es de milisegundos con el índice `(tienda, creado_en)`; la
respuesta se cachea (ver `.cache`). Se usan rangos `[inicio, fin)` de
`Tienda_Virtual.dateutils` en vez de `__date` / `__month` (que en MySQL dependen
de las tz tables).
"""
import calendar
from datetime import date

from django.db.models import Count, DecimalField, ExpressionWrapper, F, Q, Sum
from rest_framework import status
from rest_framework.pagination import PageNumberPagination
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView
from rest_framework_simplejwt.authentication import JWTAuthentication

from Tienda_Virtual.dateutils import day_bounds, month_bounds
from Tienda_Virtual.globalFunctions import company_owner
from apps.base.api.user.viewsPermissions import isCreator
from apps.colletion.models import ProductModel
from apps.shoppingcart.models import CajaModel, Devolucion, DevolucionDetalle, Factura, FacturaDetalle

from .cache import cached_report

# valor_mayor_und / valor_con_CF son TOTALES de línea (precio * cantidad), no
# unitarios pese al nombre; ver FacturaDetalle.save().
_AGG = {
    "facturas_total": Count("factura", distinct=True),
    "productos_vendidos": Sum("cantidad"),
    "total_valor_mayor_und": Sum("valor_mayor_und"),
    "total_valor_con_CF": Sum("valor_con_CF"),
}


def _ventana(company, inicio, fin):
    """Agrega FacturaDetalle de una tienda en [inicio, fin).

    `total_subtotal` (lo vendido en pesos) sale de `Factura.total`, que ya
    descuenta el % general de la venta; sumar `FacturaDetalle.subtotal` lo
    ignoraría. Se agrega aparte para no inflar la suma con el join a detalles.

    Excluye facturas anuladas (se cobró pero no se entregó nada y se
    reembolsó por fuera — ver PedidoResolverStockView): no fueron una venta
    real, no deben contar acá.
    """
    detalles = FacturaDetalle.objects.filter(
        tienda=company, creado_en__gte=inicio, creado_en__lt=fin,
    ).exclude(factura__anulada=True)
    agg = detalles.aggregate(**_AGG)
    total = Factura.objects.filter(
        pk__in=detalles.values("factura")
    ).aggregate(t=Sum("total"))["t"]
    res = {k: (agg[k] or 0) for k in _AGG}
    res["total_subtotal"] = total or 0
    return res


def _ganancia_por_consignacion(company, inicio, fin):
    """Desglosa la ganancia del período entre productos propios y de
    consignación (mercancía de un tercero, ver ProductModel.es_consignacion).

    A diferencia de `_ventana()`, acá SÍ se suma `FacturaDetalle.subtotal`
    directo (no `Factura.total`): el % de descuento general de una factura no
    se puede repartir de forma exacta entre sus líneas cuando mezcla ambos
    tipos de producto, así que esto es una aproximación informativa para ver
    de dónde sale la ganancia — no debe usarse para cuadrar caja (para eso
    está el resumen de `_ventana()`, que sí es exacto).

    Resta las devoluciones de cada bucket por separado — mismo criterio que
    `_devoluciones_ventana`: el costo de lo devuelto en consignación NO se
    resta porque nunca fue costo propio para esta tienda (ver su docstring).
    Sin esto, la suma de "propio" + "consignación" ignoraba las devoluciones
    por completo y no cuadraba con `ganancia_neta` del resumen general.
    """
    base = FacturaDetalle.objects.filter(
        tienda=company, creado_en__gte=inicio, creado_en__lt=fin,
    ).exclude(factura__anulada=True)
    devoluciones = DevolucionDetalle.objects.filter(
        tienda=company, creado_en__gte=inicio, creado_en__lt=fin
    )
    filtros = {
        "propio": Q(producto__es_consignacion=False) | Q(producto__isnull=True),
        "consignacion": Q(producto__es_consignacion=True),
    }
    filtros_dev = {
        "propio": (
            Q(factura_detalle__producto__es_consignacion=False)
            | Q(factura_detalle__producto__isnull=True)
        ),
        "consignacion": Q(factura_detalle__producto__es_consignacion=True),
    }
    out = {}
    for key, cond in filtros.items():
        agg = base.filter(cond).aggregate(
            productos_vendidos=Sum("cantidad"),
            valor_al_por_mayor=Sum("valor_mayor_und"),
            costos_fijos_cubiertos=Sum("valor_con_CF"),
            total_ventas=Sum("subtotal"),
        )
        productos_vendidos = agg["productos_vendidos"] or 0
        valor_al_por_mayor = agg["valor_al_por_mayor"] or 0
        costos_fijos_cubiertos = agg["costos_fijos_cubiertos"] or 0
        total_ventas = agg["total_ventas"] or 0

        dev_base = devoluciones.filter(filtros_dev[key])
        total_devuelto = dev_base.aggregate(t=Sum("subtotal"))["t"] or 0
        if key == "propio":
            costo_devuelto = dev_base.aggregate(
                costo=Sum(
                    ExpressionWrapper(
                        F("factura_detalle__valor_mayor_und") * F("cantidad")
                        / F("factura_detalle__cantidad"),
                        output_field=DecimalField(max_digits=12, decimal_places=2),
                    )
                )
            )["costo"] or 0
        else:
            costo_devuelto = 0

        out[key] = {
            "productos_vendidos": productos_vendidos,
            "valor_al_por_mayor": valor_al_por_mayor,
            "costos_fijos_cubiertos": costos_fijos_cubiertos,
            "total_ventas": total_ventas,
            "total_devuelto": total_devuelto,
            "ganancia": (
                (total_ventas - total_devuelto)
                - (valor_al_por_mayor - costo_devuelto)
                - costos_fijos_cubiertos
            ),
        }
    return out


def _devoluciones_ventana(company, inicio, fin):
    """Devoluciones de una tienda en [inicio, fin) — por SU PROPIA fecha
    (cuándo se hizo la devolución), no la de la factura original. Así el
    reporte de un período ya cerrado no cambia retroactivamente si se
    devuelve algo después. Mismo criterio que `_ventana()`: el total sale
    de `Devolucion.total` directo (no de sumar `detalles`, que infla con el
    join si una devolución tiene más de una línea); las unidades se agregan
    aparte desde `DevolucionDetalle`.

    `costo_devuelto`: la porción del costo (`valor_mayor_und`, TOTAL de línea)
    de la línea original que corresponde a lo devuelto — mismo criterio
    proporcional que usa `DevolucionDetalle.subtotal` al crearse
    (`factura_detalle.subtotal * cantidad / factura_detalle.cantidad`), pero
    sobre el costo en vez del precio de venta. Hace falta para no inflar
    "ganancia neta" del período: esa plata entró en `total_ventas` pero el
    costo de haberla vendido sigue adentro de `valor_al_por_mayor` (que no se
    toca al devolver). El join `DevolucionDetalle -> FacturaDetalle` es
    siempre 1 a 1 (FK hacia arriba), no infla filas como el de `_ventana()`.
    Mercancía en consignación se excluye: nunca tuvo costo para esta tienda.
    """
    total = Devolucion.objects.filter(
        tienda=company, creado_en__gte=inicio, creado_en__lt=fin
    ).aggregate(t=Sum("total"))["t"]
    detalles = DevolucionDetalle.objects.filter(
        tienda=company, creado_en__gte=inicio, creado_en__lt=fin
    )
    productos = detalles.aggregate(c=Sum("cantidad"))["c"]
    costo = detalles.exclude(factura_detalle__producto__es_consignacion=True).aggregate(
        costo=Sum(
            ExpressionWrapper(
                F("factura_detalle__valor_mayor_und") * F("cantidad") / F("factura_detalle__cantidad"),
                output_field=DecimalField(max_digits=12, decimal_places=2),
            )
        )
    )["costo"]
    return {
        "total_devoluciones": total or 0,
        "productos_devueltos": productos or 0,
        "costo_devuelto": costo or 0,
    }


def _caja_diferencias_ventana(company, inicio, fin):
    """Sobrantes/faltantes de cuadre de caja en [inicio, fin), por la fecha
    de CIERRE del turno (`cerrada_en`), no la de apertura — un turno que se
    abrió un día y se cerró al día siguiente cuenta para el día del cierre,
    que es cuando se supo si sobró o faltó plata.

    `diferencia` = declarado - esperado (ver CajaCerrarView): negativa es
    faltante (se perdió plata), positiva es sobrante. Se agregan por
    separado para no mezclar faltantes de un turno con sobrantes de otro en
    la misma suma.
    """
    cajas = CajaModel.objects.filter(
        tienda=company, cerrada_en__isnull=False,
        cerrada_en__gte=inicio, cerrada_en__lt=fin,
    )
    faltante = cajas.filter(diferencia__lt=0).aggregate(t=Sum("diferencia"))["t"] or 0
    sobrante = cajas.filter(diferencia__gt=0).aggregate(t=Sum("diferencia"))["t"] or 0
    return {
        "perdidas_caja": abs(faltante),
        "sobrantes_caja": sobrante,
    }


def _mes_anio(request):
    """(month, year, error_response). Valores por defecto: mes/año actual."""
    hoy = date.today()
    try:
        month = int(request.query_params.get("month", hoy.month))
        year = int(request.query_params.get("year", hoy.year))
    except (TypeError, ValueError):
        return None, None, Response(
            {"error": "El mes y año deben ser números válidos."},
            status=status.HTTP_400_BAD_REQUEST,
        )
    if not (1 <= month <= 12):
        return None, None, Response(
            {"error": "El mes debe estar entre 1 y 12."},
            status=status.HTTP_400_BAD_REQUEST,
        )
    if not (2000 <= year <= hoy.year + 1):
        return None, None, Response(
            {"error": "El año está fuera de rango."},
            status=status.HTTP_400_BAD_REQUEST,
        )
    return month, year, None


def _paginated(request, view, filas):
    paginator = PageNumberPagination()
    page = paginator.paginate_queryset(filas, request, view=view)
    return paginator.get_paginated_response(page)


class InventarioView(APIView):
    """GET /inventario/?month=&year=&page= — una fila por día con ventas."""
    authentication_classes = [JWTAuthentication]
    permission_classes = [IsAuthenticated, isCreator]

    def get(self, request):
        company = company_owner(request.user)
        month, year, err = _mes_anio(request)
        if err:
            return err

        def build():
            ndias = calendar.monthrange(year, month)[1]
            filas = []
            for d in range(ndias, 0, -1):  # más reciente primero
                dia = date(year, month, d)
                v = _ventana(company, *day_bounds(dia))
                dv = _devoluciones_ventana(company, *day_bounds(dia))
                cd = _caja_diferencias_ventana(company, *day_bounds(dia))
                if (
                    not v["facturas_total"] and not dv["total_devoluciones"]
                    and not cd["perdidas_caja"] and not cd["sobrantes_caja"]
                ):
                    continue
                filas.append({
                    "fecha": dia.isoformat(),
                    "facturas_total": v["facturas_total"],
                    "productos_vendidos": v["productos_vendidos"],
                    "total_subtotal": v["total_subtotal"],
                    "total_devoluciones": dv["total_devoluciones"],
                    "productos_devueltos": dv["productos_devueltos"],
                    "perdidas_caja": cd["perdidas_caja"],
                    "sobrantes_caja": cd["sobrantes_caja"],
                })
            return filas

        filas = cached_report(company.id, f"daily:{year}-{month:02d}", build)
        return _paginated(request, self, filas)


class InventarioMesView(APIView):
    """GET /inventario/mensual/ — un mes concreto (?month=&year=) o los últimos 12."""
    authentication_classes = [JWTAuthentication]
    permission_classes = [IsAuthenticated, isCreator]

    def get(self, request):
        company = company_owner(request.user)

        def fila_mes(y, m):
            v = _ventana(company, *month_bounds(y, m))
            dv = _devoluciones_ventana(company, *month_bounds(y, m))
            cd = _caja_diferencias_ventana(company, *month_bounds(y, m))
            if (
                not v["facturas_total"] and not dv["total_devoluciones"]
                and not cd["perdidas_caja"] and not cd["sobrantes_caja"]
            ):
                return None
            return {
                "fecha": date(y, m, 1).isoformat(),
                "facturas_total": v["facturas_total"],
                "productos_vendidos": v["productos_vendidos"],
                "total_valor_mayor_und": v["total_valor_mayor_und"],
                "total_valor_con_CF": v["total_valor_con_CF"],
                "total_subtotal": v["total_subtotal"],
                "total_devoluciones": dv["total_devoluciones"],
                "productos_devueltos": dv["productos_devueltos"],
                "perdidas_caja": cd["perdidas_caja"],
                "sobrantes_caja": cd["sobrantes_caja"],
            }

        if request.query_params.get("month") and request.query_params.get("year"):
            month, year, err = _mes_anio(request)
            if err:
                return err
            fila = cached_report(
                company.id, f"month:{year}-{month:02d}", lambda: fila_mes(year, month)
            )
            return _paginated(request, self, [fila] if fila else [])

        def build_12():
            hoy = date.today()
            y, m = hoy.year, hoy.month
            filas = []
            for _ in range(12):
                fila = fila_mes(y, m)
                if fila:
                    filas.append(fila)
                m -= 1
                if m == 0:
                    y, m = y - 1, 12
            return filas

        filas = cached_report(company.id, "monthly", build_12)
        return _paginated(request, self, filas)


class ResumenVentasMensualView(APIView):
    """GET /inventario/resumen/?month=&year= — totales agregados del mes."""
    authentication_classes = [JWTAuthentication]
    permission_classes = [IsAuthenticated, isCreator]

    def get(self, request):
        company = company_owner(request.user)
        month, year, err = _mes_anio(request)
        if err:
            return err

        v = cached_report(
            company.id, f"summary:{year}-{month:02d}",
            lambda: _ventana(company, *month_bounds(year, month)),
        )
        ganancia_desglosada = cached_report(
            company.id, f"ganancia_consignacion:{year}-{month:02d}",
            lambda: _ganancia_por_consignacion(company, *month_bounds(year, month)),
        )
        dv = cached_report(
            company.id, f"devoluciones:{year}-{month:02d}",
            lambda: _devoluciones_ventana(company, *month_bounds(year, month)),
        )
        cd = cached_report(
            company.id, f"caja_diferencias:{year}-{month:02d}",
            lambda: _caja_diferencias_ventana(company, *month_bounds(year, month)),
        )
        total_ventas = v["total_subtotal"]
        valor_al_por_mayor = v["total_valor_mayor_und"]
        costos_fijos_cubiertos = v["total_valor_con_CF"]
        total_devoluciones = dv["total_devoluciones"]
        costo_devuelto = dv["costo_devuelto"]
        # El costo de lo devuelto sigue adentro de valor_al_por_mayor (la
        # devolución nunca lo toca) — hay que restarlo acá para que la
        # ganancia neta sí refleje las devoluciones, no solo "total ventas
        # netas". Ver el docstring de `_devoluciones_ventana`.
        ganancia_neta = (
            (total_ventas - total_devoluciones)
            - (valor_al_por_mayor - costo_devuelto)
            - costos_fijos_cubiertos
        )
        return Response({
            "mes": month,
            "año": year,
            "tienda": company.name,
            "resumen": {
                "productos_vendidos": v["productos_vendidos"],
                "costos_fijos_cubiertos": costos_fijos_cubiertos,
                "valor_al_por_mayor": valor_al_por_mayor,
                "total_ventas": total_ventas,
                "total_devoluciones": total_devoluciones,
                "costo_devuelto": costo_devuelto,
                "productos_devueltos": dv["productos_devueltos"],
                "total_ventas_netas": total_ventas - total_devoluciones,
                "ganancia_neta": ganancia_neta,
                "perdidas_caja": cd["perdidas_caja"],
                "sobrantes_caja": cd["sobrantes_caja"],
            },
            "ganancia_por_consignacion": ganancia_desglosada,
        }, status=status.HTTP_200_OK)


class InventarioProductos(APIView):
    """GET /inventario/productos/ — valoración del stock activo (disponible=True).

    Los productos de consignación (`es_consignacion=True`, mercancía de un
    tercero que solo se exhibe/vende) quedan FUERA de estos totales: no es
    plata propia invertida en stock. Se reportan aparte en `consignacion`.
    """
    authentication_classes = [JWTAuthentication]
    permission_classes = [IsAuthenticated, isCreator]

    def get(self, request):
        owner_company = company_owner(request.user)
        pesos = DecimalField(max_digits=20, decimal_places=0)

        products = (
            ProductModel.objects
            .filter(tienda=owner_company, disponible=True, es_consignacion=False)
            .annotate(
                subtotal_mayor=ExpressionWrapper(
                    F('unidades_disponibles') * F('valor_mayor'), output_field=pesos
                ),
                subtotal_venta=ExpressionWrapper(
                    F('unidades_disponibles') * F('valor'), output_field=pesos
                ),
                subtotal_costos=ExpressionWrapper(
                    F('unidades_disponibles') * F('valor_costos_fijos'), output_field=pesos
                ),
            )
        )

        totals = products.aggregate(
            total_unidades=Sum('unidades_disponibles'),
            total_precio_mayor=Sum('subtotal_mayor'),
            total_precio_venta=Sum('subtotal_venta'),
            total_costos_fijos=Sum('subtotal_costos'),
        )

        # La mercancía en consignación no lleva cantidad/stock fijo (se exhibe
        # y se repone según venga del tercero), así que no hay un "valor de lo
        # que hay" como con el stock propio. Lo útil acá es el costo de
        # surtir al menos 1 unidad de cada producto en consignación que se
        # maneja — para saber cuánta plata hace falta si se quiere ir a traer
        # mercancía nueva.
        consignacion_agg = ProductModel.objects.filter(
            tienda=owner_company, disponible=True, es_consignacion=True,
        ).aggregate(
            total_productos=Count('id'),
            costo_surtido=Sum('valor_mayor'),
        )

        return Response({
            "total_unidades_disponibles": totals["total_unidades"] or 0,
            "total_precio_mayor": totals["total_precio_mayor"] or 0,
            "total_precio_venta": totals["total_precio_venta"] or 0,
            "total_costos_fijos": totals["total_costos_fijos"] or 0,
            "consignacion": {
                "total_productos": consignacion_agg["total_productos"] or 0,
                "costo_surtido": consignacion_agg["costo_surtido"] or 0,
            },
        })

    # Compat: la app llama por POST (sin cuerpo). Alias de GET.
    def post(self, request):
        return self.get(request)
