import base64
import hashlib
import logging
import secrets
from collections import defaultdict
from decimal import Decimal
from uuid import uuid4

import requests
from django.conf import settings
from django.core.cache import cache
from django.db import transaction
from django.http import HttpResponse
from django.shortcuts import get_object_or_404
from django.utils import timezone
from rest_framework import status
from rest_framework.generics import CreateAPIView, ListAPIView, RetrieveAPIView
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView
from rest_framework_simplejwt.authentication import JWTAuthentication

from Tienda_Virtual.globalFunctions import company_owner
from apps.base.api.fields import redondear_pesos
from apps.base.api.user.viewsPermissions import IsWorkerOrCreator, isCreator
from apps.colletion.models import DescuentoProducto, ProductModel, TallaModel
from apps.colletion.stock import descontar_stock
from apps.myStore.models import Company
from apps.shoppingcart.models import Factura, FacturaDetalle

from .. import mercadopago
from ..mercadopago import MercadoPagoError
from ..models import PedidoDetalleModel, PedidoModel
from ..services import expirar_pendientes
from .serializers import (
    PedidoCreateSerializer, PedidoDetailSerializer, PedidoListSerializer,
)
from .throttles import PagosAnonRateThrottle

logger = logging.getLogger(__name__)

# Deep link de Front_Tienda (esquema ya registrado en app.json) — en la app
# nativa, el navegador lo abre solo y vuelve directo a la pantalla de Pagos
# en línea. En Front_Tienda **web** no existe ningún manejador para esto (no
# es un error nuestro: ese esquema solo lo entiende un celular con la app
# instalada), así que en vez de un 302 directo al deep link (que en un
# navegador de escritorio deja al dueño en una pantalla rota/en blanco) se
# muestra una página mínima con el resultado y, de yapa, se intenta el deep
# link por si el navegador que la abrió sí sabe resolverlo (el celular).
DEEP_LINK_CONECTADO = "mystockapp://pago-online?conectado=1"
DEEP_LINK_FALLO = "mystockapp://pago-online?conectado=0"
OAUTH_STATE_TTL = 600  # 10 min, mismo plazo que documenta Mercado Pago para el `code`


def _pagina_resultado_oauth(exito: bool) -> HttpResponse:
    deep_link = DEEP_LINK_CONECTADO if exito else DEEP_LINK_FALLO
    mensaje = (
        "✅ Cuenta de Mercado Pago conectada."
        if exito else
        "❌ No se pudo conectar la cuenta de Mercado Pago."
    )
    instruccion = (
        "Ya podés cerrar esta pestaña y volver a Front_Tienda."
        if exito else
        "Cerrá esta pestaña y volvé a intentarlo desde Front_Tienda."
    )
    html = f"""<!doctype html>
<html lang="es"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Mercado Pago</title>
<style>
  body {{ font-family: system-ui, sans-serif; background: #f5f5f5; margin: 0;
         display: flex; align-items: center; justify-content: center; min-height: 100vh; }}
  .card {{ background: #fff; border-radius: 12px; padding: 32px 24px; max-width: 360px;
          text-align: center; box-shadow: 0 2px 12px rgba(0,0,0,.08); }}
  p {{ color: #555; }}
</style></head>
<body>
  <div class="card">
    <h2>{mensaje}</h2>
    <p>{instruccion}</p>
  </div>
  <script>
    // Si esto se abrió dentro de la app (celular), vuelve solo. En un
    // navegador de escritorio esto no hace nada visible — el mensaje de
    // arriba ya le dice a la persona qué hacer.
    window.location.href = "{deep_link}";
  </script>
</body></html>"""
    return HttpResponse(html, status=200, content_type="text/html")


class PedidoCreateView(CreateAPIView):
    """Crea un pedido anónimo desde el catálogo público. El stock NO se
    descuenta acá (recién al confirmarse el pago, ver PedidoWebhookView) —
    solo se valida que alcance, para no dejar stock "atascado" por un
    checkout de Mercado Pago que el cliente abandona."""
    serializer_class = PedidoCreateSerializer
    authentication_classes = []
    permission_classes = []
    throttle_classes = [PagosAnonRateThrottle]

    def create(self, request, *args, **kwargs):
        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data

        company = get_object_or_404(Company, name__iexact=self.kwargs.get('name'))
        if not company.acepta_pago_online:
            return Response(
                {"error": "Esta tienda no acepta pagos en línea."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        detalles_data = data['detalles']
        cantidades = defaultdict(int)  # (producto_id, talla_id) -> cantidad
        producto_ids = set()
        talla_ids = set()
        for d in detalles_data:
            talla_id = d.get('talla')
            cantidades[(d['producto'], talla_id)] += d['cantidad']
            producto_ids.add(d['producto'])
            if talla_id:
                talla_ids.add(talla_id)

        productos = {
            p.id: p
            for p in ProductModel.objects.filter(
                id__in=producto_ids, tienda=company, disponible=True, publicar=True,
            )
        }
        tallas = {
            t.id: t
            for t in TallaModel.objects.filter(id__in=talla_ids, tienda=company)
        }
        productos_con_talla = set(
            TallaModel.objects.filter(producto_id__in=producto_ids)
            .values_list('producto_id', flat=True).distinct()
        )

        for (producto_id, talla_id), cantidad in cantidades.items():
            producto = productos.get(producto_id)
            if producto is None:
                return Response(
                    {"error": f"Producto {producto_id} no encontrado en esta tienda."},
                    status=status.HTTP_404_NOT_FOUND,
                )
            maneja_tallas = producto_id in productos_con_talla
            if maneja_tallas and talla_id is None:
                return Response(
                    {"error": "Este producto tiene tallas, elegí una.", "producto_id": producto_id},
                    status=status.HTTP_400_BAD_REQUEST,
                )
            if not maneja_tallas and talla_id is not None:
                return Response(
                    {"error": "Este producto no maneja tallas.", "producto_id": producto_id},
                    status=status.HTTP_400_BAD_REQUEST,
                )
            if maneja_tallas:
                talla = tallas.get(talla_id)
                if talla is None or talla.producto_id != producto_id:
                    return Response(
                        {"error": "La talla elegida no es válida para este producto.", "producto_id": producto_id},
                        status=status.HTTP_400_BAD_REQUEST,
                    )
                if talla.unidades_disponibles < cantidad:
                    return Response({
                        "error": "No hay suficiente stock para esa talla.",
                        "producto_nombre": producto.nombre, "talla": talla.talla,
                        "stock": talla.unidades_disponibles, "producto_id": producto_id,
                    }, status=status.HTTP_400_BAD_REQUEST)
            elif producto.es_consignacion:
                # Mercancía de un tercero: se vende siempre, sin validar stock.
                pass
            elif producto.unidades_disponibles < cantidad:
                return Response({
                    "error": "No hay suficiente stock para el producto.",
                    "producto_nombre": producto.nombre,
                    "stock": producto.unidades_disponibles,
                    "producto_id": producto_id,
                }, status=status.HTTP_400_BAD_REQUEST)

        now = timezone.now()
        promos_vigentes = {
            d.producto_id: d.porcentaje
            for d in DescuentoProducto.objects.filter(
                producto_id__in=productos.keys(), activo=True,
                fecha_inicio__lte=now, fecha_fin__gte=now,
            )
        }

        with transaction.atomic():
            pedido = PedidoModel.objects.create(
                estado="pendiente",
                cliente_nombre=data['cliente_nombre'],
                cliente_telefono=data['cliente_telefono'],
                cliente_email=data.get('cliente_email', ''),
                cliente_direccion=data.get('cliente_direccion', ''),
                subtotal=Decimal('0'),
                total=Decimal('0'),
                referencia_pago=f"PED-{company.id}-{uuid4().hex[:12]}",
                tienda=company,
                creado_por=company.creator_user,
            )

            subtotal = Decimal('0')
            for (producto_id, talla_id), cantidad in cantidades.items():
                producto = productos[producto_id]
                talla = tallas.get(talla_id) if talla_id else None
                pct = promos_vigentes.get(producto_id, Decimal('0'))
                valor_und = redondear_pesos(producto.valor * (1 - pct / 100))
                linea_subtotal = valor_und * cantidad
                PedidoDetalleModel.objects.create(
                    pedido=pedido, producto=producto, nombre_producto=producto.nombre,
                    talla=talla, talla_nombre=talla.talla if talla else '',
                    cantidad=cantidad, valor_und=valor_und,
                    descuento_porcentaje=pct, subtotal=linea_subtotal,
                    tienda=company, creado_por=company.creator_user,
                )
                subtotal += linea_subtotal

            pedido.subtotal = subtotal
            pedido.total = subtotal
            pedido.save(update_fields=['subtotal', 'total'])

        try:
            checkout_url = mercadopago.crear_preferencia(company, pedido)
        except MercadoPagoError:
            return Response(
                {"error": "Esta tienda no tiene conectada una cuenta de Mercado Pago."},
                status=status.HTTP_400_BAD_REQUEST,
            )
        except requests.RequestException:
            logger.exception("Error creando la preferencia de Mercado Pago (pedido %s)", pedido.id)
            return Response(
                {"error": "No se pudo iniciar el pago con Mercado Pago."},
                status=status.HTTP_502_BAD_GATEWAY,
            )
        return Response({
            "pedido_id": pedido.id,
            "referencia_pago": pedido.referencia_pago,
            "total": pedido.total,
            "checkout_url": checkout_url,
        }, status=status.HTTP_201_CREATED)


def crear_factura_desde_pedido(pedido, claves_sin_stock=frozenset()):
    """Crea la Factura + FacturaDetalle de un pedido ya pagado, con la misma
    lógica de snapshot que una venta presencial: `FacturaDetalle.save()`
    congela nombre/costo del producto al momento de CREARSE la línea — acá
    ese momento es la confirmación del pago, no la creación del pedido.

    Sin caja (los pedidos no tienen turno de caja detrás) y con método de
    pago 'mercadopago', para que caja y los reportes lo traten como un medio
    no efectivo, igual que datáfono o transferencia. Los montos ya están
    calculados y cobrados (PedidoDetalleModel/pedido.subtotal/.total) — no
    se recalcula nada, solo se copian.

    `claves_sin_stock`: set de (producto_id, talla_id) para las que el
    webhook NO pudo descontar stock (no alcanzaba). Esas líneas se facturan
    igual (el cliente pagó) pero quedan con `stock_descontado=False`, para
    que una devolución posterior no reponga una unidad que nunca salió del
    inventario.
    """
    factura = Factura.objects.create(
        subtotal=pedido.subtotal,
        total=pedido.total,
        descuento_porcentaje=Decimal("0"),
        metodo_pago="mercadopago",
        caja=None,
        tienda=pedido.tienda,
        creado_por=pedido.tienda.creator_user,
    )
    for detalle in pedido.detalles.all():
        clave = (detalle.producto_id, detalle.talla_id)
        FacturaDetalle.objects.create(
            factura=factura,
            producto=detalle.producto,
            talla=detalle.talla,
            cantidad=detalle.cantidad,
            subtotal=detalle.subtotal,
            descuento_porcentaje=detalle.descuento_porcentaje,
            stock_descontado=clave not in claves_sin_stock,
            tienda=pedido.tienda,
            creado_por=pedido.tienda.creator_user,
        )
    pedido.factura = factura
    return factura


class PedidoWebhookView(APIView):
    """Confirmación de Mercado Pago. El propio aviso no trae el estado real
    del pago (ni a qué tienda pertenece) — `?referencia=` en la URL (ver
    `mercadopago.crear_preferencia`) identifica el Pedido/tienda, y recién
    ahí se confirma el pago llamando de vuelta a la API de Mercado Pago con
    el access_token de ESA tienda. Idempotente: un reintento no vuelve a
    procesar nada."""
    authentication_classes = []
    permission_classes = []
    throttle_classes = []

    def post(self, request):
        referencia = request.query_params.get('referencia')
        if not referencia:
            return Response({"error": "Falta referencia."}, status=status.HTTP_400_BAD_REQUEST)

        pedido = PedidoModel.objects.filter(referencia_pago=referencia).first()
        if not pedido:
            return Response({"error": "Pedido no encontrado."}, status=status.HTTP_404_NOT_FOUND)

        payment_id = (
            request.query_params.get('data.id')
            or request.query_params.get('id')
            or (request.data.get('data') or {}).get('id')
        )
        if not payment_id:
            # Notificación de un tipo que no es "payment" (Mercado Pago manda
            # varios tipos de evento) — no hay nada que confirmar todavía.
            return Response({"ok": True}, status=status.HTTP_200_OK)

        # Capa extra sobre la confirmación por API de abajo (que sigue
        # siendo la que manda) — opcional: si no hay MP_WEBHOOK_SECRET
        # configurada, se sigue funcionando igual que siempre.
        webhook_secret = getattr(settings, 'MP_WEBHOOK_SECRET', None)
        if webhook_secret:
            firma_valida = mercadopago.validar_firma_webhook(
                x_signature=request.headers.get('x-signature'),
                x_request_id=request.headers.get('x-request-id'),
                data_id=request.query_params.get('data.id'),
                secret=webhook_secret,
            )
            if not firma_valida:
                logger.warning("Firma de webhook inválida (pedido %s)", referencia)
                return Response({"error": "Firma inválida."}, status=status.HTTP_401_UNAUTHORIZED)

        pago = mercadopago.consultar_pago(pedido.tienda, payment_id)
        if not pago or str(pago.get('external_reference')) != pedido.referencia_pago:
            logger.warning(
                "No se pudo confirmar el pago %s para el pedido %s", payment_id, referencia,
            )
            return Response({"error": "No se pudo confirmar el pago."}, status=status.HTTP_400_BAD_REQUEST)

        with transaction.atomic():
            pedido = PedidoModel.objects.select_for_update().get(pk=pedido.pk)
            if pedido.estado in ("pagado", "fallido"):
                # Reintento de un webhook ya procesado de verdad: no-op seguro.
                return Response({"ok": True}, status=status.HTTP_200_OK)
            if pedido.estado == "cancelado":
                # Se había auto-cancelado por pendiente >30 min
                # (expirar_pendientes), pero la confirmación del pago llegó
                # recién ahora y vino aprobada: no se puede perder una venta
                # real solo porque tardó en confirmarse. Se procesa igual que
                # si siguiera pendiente (nunca se había descontado stock).
                logger.warning(
                    "Pedido %s ya estaba cancelado (expiró) pero llegó una confirmación de pago; se revierte y procesa.",
                    pedido.id,
                )

            pedido.mercadopago_payment_id = str(payment_id)
            pedido.mercadopago_respuesta_raw = pago

            if not mercadopago.es_pago_aprobado(pago) and not mercadopago.es_pago_rechazado(pago):
                # Todavía no es un estado final (pending/in_process/authorized/
                # in_mediation, p. ej. "deferred_retry" de Mercado Pago, que
                # puede tardar horas) — no se marca fallido: se guarda la
                # respuesta para referencia y se espera un webhook posterior
                # con el estado definitivo. Si mientras tanto pasan los 30
                # minutos, expirar_pendientes lo cancela igual, y esa
                # confirmación posterior lo revive (ver arriba).
                pedido.save(update_fields=['mercadopago_payment_id', 'mercadopago_respuesta_raw'])
                return Response({"ok": True}, status=status.HTTP_200_OK)

            if mercadopago.es_pago_aprobado(pago):
                pedido.estado = "pagado"
                pedido.pagado_en = timezone.now()

                cantidades = defaultdict(int)  # (producto_id, talla_id) -> cantidad
                producto_ids = []
                talla_ids = []
                for detalle in pedido.detalles.all():
                    if detalle.producto_id:
                        cantidades[(detalle.producto_id, detalle.talla_id)] += detalle.cantidad
                        producto_ids.append(detalle.producto_id)
                        if detalle.talla_id:
                            talla_ids.append(detalle.talla_id)

                productos = {
                    p.id: p
                    for p in ProductModel.objects.select_for_update()
                        .filter(id__in=producto_ids, tienda=pedido.tienda)
                }
                tallas = {
                    t.id: t
                    for t in TallaModel.objects.select_for_update()
                        .filter(id__in=talla_ids, tienda=pedido.tienda)
                }
                faltante = False
                claves_sin_stock = set()  # (producto_id, talla_id) que no se pudo descontar
                productos_a_recalcular = set()
                productos_sin_talla_tocados = []
                for (producto_id, talla_id), cantidad in cantidades.items():
                    producto = productos.get(producto_id)
                    if producto is None:
                        faltante = True
                        claves_sin_stock.add((producto_id, talla_id))
                        continue
                    if talla_id:
                        talla = tallas.get(talla_id)
                        if talla is None or talla.unidades_disponibles < cantidad:
                            faltante = True
                            claves_sin_stock.add((producto_id, talla_id))
                            continue
                        talla.unidades_disponibles -= cantidad
                        productos_a_recalcular.add(producto_id)
                    elif producto.es_consignacion:
                        # Mercancía de un tercero: no se controla stock.
                        pass
                    else:
                        if producto.unidades_disponibles < cantidad:
                            faltante = True
                            claves_sin_stock.add((producto_id, talla_id))
                            continue
                        producto.unidades_disponibles -= cantidad
                        if producto.unidades_disponibles == 0:
                            producto.disponible = False
                        productos_sin_talla_tocados.append(producto)
                if talla_ids:
                    TallaModel.objects.bulk_update(tallas.values(), ['unidades_disponibles'])
                if productos_sin_talla_tocados:
                    ProductModel.objects.bulk_update(
                        productos_sin_talla_tocados, ['unidades_disponibles', 'disponible']
                    )
                # bulk_update no dispara señal: recalcular el agregado de los
                # productos con talla a mano (mismo criterio que al facturar).
                for producto_id in productos_a_recalcular:
                    productos[producto_id].recalcular_stock()
                pedido.requiere_revision_stock = faltante

                # Se factura con TODAS las líneas aunque haya faltado stock
                # (requiere_revision_stock=True): el cliente pagó esos
                # productos, la factura debe reflejar el cobro real — el
                # problema de stock ya quedó señalizado aparte.
                crear_factura_desde_pedido(pedido, claves_sin_stock)
            else:
                pedido.estado = "fallido"

            pedido.save()

        return Response({"ok": True}, status=status.HTTP_200_OK)


class PedidoEstadoPublicoView(APIView):
    """Solo el estado, sin PII ni montos — lo consulta catalog-web mientras
    espera a que llegue el webhook."""
    authentication_classes = []
    permission_classes = []
    throttle_classes = [PagosAnonRateThrottle]

    def get(self, request, referencia):
        pedido = get_object_or_404(PedidoModel, referencia_pago=referencia)
        expirar_pendientes(tienda=pedido.tienda)
        pedido.refresh_from_db(fields=['estado'])
        return Response({"estado": pedido.estado})


class PedidoListView(ListAPIView):
    serializer_class = PedidoListSerializer
    authentication_classes = [JWTAuthentication]
    permission_classes = [IsAuthenticated, IsWorkerOrCreator]

    def get_queryset(self):
        company = company_owner(self.request.user)
        expirar_pendientes(tienda=company)
        qs = PedidoModel.objects.filter(tienda=company).order_by('-creado_en')
        estado = self.request.query_params.get('estado')
        if estado:
            qs = qs.filter(estado=estado)
        return qs


class PedidoDetailView(RetrieveAPIView):
    serializer_class = PedidoDetailSerializer
    authentication_classes = [JWTAuthentication]
    permission_classes = [IsAuthenticated, IsWorkerOrCreator]

    def get_queryset(self):
        company = company_owner(self.request.user)
        return (PedidoModel.objects.filter(tienda=company)
                .prefetch_related('detalles__producto'))


class PedidoResolverStockView(APIView):
    """POST /pagos/<pk>/resolver-stock/ {"accion": "conseguida"|"reembolsada"}
    — resuelve a mano un pedido que quedó con `requiere_revision_stock=True`.

    'conseguida': SÍ se entrega el producto (se consiguió de otra forma) ->
    descuenta stock real de las líneas que habían quedado sin descontar; si
    a alguna todavía no le alcanza, no se hace nada y se avisa cuál falta.
    Una vez descontado, esa línea vuelve a ser devolvible normal.

    'reembolsada': NO se entrega nada, se reembolsó el pago por fuera (en
    Mercado Pago) -> la factura queda anulada: no cuenta en Inventario ni
    se puede devolver (no hay nada físico que devolver)."""
    authentication_classes = [JWTAuthentication]
    permission_classes = [IsAuthenticated, IsWorkerOrCreator]

    ACCIONES_VALIDAS = {"conseguida", "reembolsada"}

    def post(self, request, pk):
        company = company_owner(request.user)
        pedido = get_object_or_404(PedidoModel, pk=pk, tienda=company)
        accion = request.data.get("accion")
        if accion not in self.ACCIONES_VALIDAS:
            return Response(
                {"error": "accion debe ser 'conseguida' o 'reembolsada'."},
                status=status.HTTP_400_BAD_REQUEST,
            )
        if not pedido.requiere_revision_stock:
            return Response(
                {"error": "Este pedido no tiene ninguna alerta de stock pendiente."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        with transaction.atomic():
            pedido = PedidoModel.objects.select_for_update().get(pk=pedido.pk)
            if accion == "reembolsada":
                # .save() (no .update()): así dispara el post_save que
                # invalida la caché de los reportes de Inventario (ver
                # apps/shoppingcart/signals.py) — un .update() de queryset
                # no dispara señales.
                factura = Factura.objects.select_for_update().get(pk=pedido.factura_id)
                factura.anulada = True
                factura.save(update_fields=["anulada"])
            else:
                detalles = list(
                    FacturaDetalle.objects.select_for_update()
                    .select_related("producto", "talla")
                    .filter(factura_id=pedido.factura_id, stock_descontado=False)
                )
                # Se valida TODO primero (sin descontar nada todavía) para no
                # dejar unas líneas descontadas y otras no si alguna falla a
                # mitad de camino — un `return` acá adentro no revierte las
                # filas ya tocadas, por eso la validación va separada.
                for fd in detalles:
                    if fd.producto_id is None:
                        return Response({
                            "error": f"'{fd.nombre_producto}' ya no existe en el catálogo — no se puede marcar como conseguido.",
                        }, status=status.HTTP_400_BAD_REQUEST)
                    disponible = (
                        fd.talla.unidades_disponibles if fd.talla_id
                        else fd.producto.unidades_disponibles
                    )
                    sin_control_de_stock = fd.talla_id is None and fd.producto.es_consignacion
                    if not sin_control_de_stock and disponible < fd.cantidad:
                        return Response({
                            "error": f"No hay stock suficiente de '{fd.nombre_producto}' para marcarlo como conseguido.",
                        }, status=status.HTTP_400_BAD_REQUEST)

                for fd in detalles:
                    descontar_stock(fd.producto, fd.talla, fd.cantidad)
                    fd.stock_descontado = True
                FacturaDetalle.objects.bulk_update(detalles, ["stock_descontado"])

            pedido.requiere_revision_stock = False
            pedido.save(update_fields=["requiere_revision_stock"])

        pedido.refresh_from_db()
        return Response(PedidoDetailSerializer(pedido).data)


def _code_challenge(code_verifier: str) -> str:
    digest = hashlib.sha256(code_verifier.encode()).digest()
    return base64.urlsafe_b64encode(digest).rstrip(b"=").decode()


class OAuthIniciarView(APIView):
    """Genera la URL de autorización de Mercado Pago para esta tienda.
    Creator-only: conectar la cuenta de cobro es tan sensible como editarla."""
    authentication_classes = [JWTAuthentication]
    permission_classes = [IsAuthenticated, isCreator]

    def get(self, request, *args, **kwargs):
        company = company_owner(request.user)
        if company is None:
            return Response({"error": "No tienes una empresa asociada."}, status=status.HTTP_404_NOT_FOUND)

        state = secrets.token_urlsafe(24)
        code_verifier = secrets.token_urlsafe(64)
        cache.set(
            f"mp_oauth_state:{state}",
            {"company_id": company.id, "code_verifier": code_verifier},
            timeout=OAUTH_STATE_TTL,
        )
        url = mercadopago.url_autorizacion(state, _code_challenge(code_verifier))
        return Response({"url": url})


class OAuthCallbackView(APIView):
    """A donde Mercado Pago redirige al dueño de la tienda tras autorizar (o
    cancelar) la conexión. Anónima: la llama el navegador del dueño, no
    nuestro frontend — por eso el resultado se comunica con un deep link a
    Front_Tienda, no con un body de API."""
    authentication_classes = []
    permission_classes = []
    # Sin throttle: a diferencia de los otros endpoints anónimos de este
    # archivo, acá no hay nada que adivinar por fuerza bruta — `state` ya es
    # un token aleatorio de un solo uso con 10 minutos de vida.

    def get(self, request, *args, **kwargs):
        state = request.query_params.get('state')
        code = request.query_params.get('code')
        if not state or not code:
            return _pagina_resultado_oauth(exito=False)

        cache_key = f"mp_oauth_state:{state}"
        datos_state = cache.get(cache_key)
        cache.delete(cache_key)  # de un solo uso, se gastó se haya usado bien o mal
        if not datos_state:
            return _pagina_resultado_oauth(exito=False)

        company = Company.objects.filter(pk=datos_state['company_id']).first()
        if company is None:
            return _pagina_resultado_oauth(exito=False)

        try:
            token_data = mercadopago.intercambiar_code(code, datos_state['code_verifier'])
        except requests.RequestException:
            logger.exception(
                "Error intercambiando el code de OAuth de Mercado Pago (tienda %s)", company.id,
            )
            return _pagina_resultado_oauth(exito=False)

        mercadopago.conectar_cuenta(company, token_data)
        return _pagina_resultado_oauth(exito=True)


class OAuthDesconectarView(APIView):
    authentication_classes = [JWTAuthentication]
    permission_classes = [IsAuthenticated, isCreator]

    def post(self, request, *args, **kwargs):
        company = company_owner(request.user)
        if company is None:
            return Response({"error": "No tienes una empresa asociada."}, status=status.HTTP_404_NOT_FOUND)
        mercadopago.desconectar_cuenta(company)
        company.acepta_pago_online = False
        company.save(update_fields=['acepta_pago_online'])
        return Response({"ok": True})
