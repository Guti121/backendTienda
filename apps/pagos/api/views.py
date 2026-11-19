import logging
from collections import defaultdict
from decimal import Decimal
from uuid import uuid4

import requests
from django.db import transaction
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
from apps.base.api.user.viewsPermissions import IsWorkerOrCreator
from apps.colletion.models import DescuentoProducto, ProductModel
from apps.myStore.models import Company

from .. import mercadopago
from ..models import PedidoDetalleModel, PedidoModel
from ..services import expirar_pendientes
from .serializers import (
    PedidoCreateSerializer, PedidoDetailSerializer, PedidoListSerializer,
)
from .throttles import PagosAnonRateThrottle

logger = logging.getLogger(__name__)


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
        cantidades = defaultdict(int)
        for d in detalles_data:
            cantidades[d['producto']] += d['cantidad']

        productos = {
            p.id: p
            for p in ProductModel.objects.filter(
                id__in=cantidades.keys(), tienda=company, disponible=True, publicar=True,
            )
        }
        for producto_id, cantidad in cantidades.items():
            producto = productos.get(producto_id)
            if producto is None:
                return Response(
                    {"error": f"Producto {producto_id} no encontrado en esta tienda."},
                    status=status.HTTP_404_NOT_FOUND,
                )
            if producto.unidades_disponibles < cantidad:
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
            for producto_id, cantidad in cantidades.items():
                producto = productos[producto_id]
                pct = promos_vigentes.get(producto_id, Decimal('0'))
                valor_und = redondear_pesos(producto.valor * (1 - pct / 100))
                linea_subtotal = valor_und * cantidad
                PedidoDetalleModel.objects.create(
                    pedido=pedido, producto=producto, nombre_producto=producto.nombre,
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

        pago = mercadopago.consultar_pago(pedido.tienda, payment_id)
        if not pago or str(pago.get('external_reference')) != pedido.referencia_pago:
            logger.warning(
                "No se pudo confirmar el pago %s para el pedido %s", payment_id, referencia,
            )
            return Response({"error": "No se pudo confirmar el pago."}, status=status.HTTP_400_BAD_REQUEST)

        with transaction.atomic():
            pedido = PedidoModel.objects.select_for_update().get(pk=pedido.pk)
            if pedido.estado != "pendiente":
                # Reintento de un webhook ya procesado: no-op seguro.
                return Response({"ok": True}, status=status.HTTP_200_OK)

            pedido.mercadopago_payment_id = str(payment_id)
            pedido.mercadopago_respuesta_raw = pago

            if mercadopago.es_pago_aprobado(pago):
                pedido.estado = "pagado"
                pedido.pagado_en = timezone.now()

                cantidades = defaultdict(int)
                producto_ids = []
                for detalle in pedido.detalles.all():
                    if detalle.producto_id:
                        cantidades[detalle.producto_id] += detalle.cantidad
                        producto_ids.append(detalle.producto_id)

                productos = {
                    p.id: p
                    for p in ProductModel.objects.select_for_update()
                        .filter(id__in=producto_ids, tienda=pedido.tienda)
                }
                faltante = False
                for producto_id, cantidad in cantidades.items():
                    producto = productos.get(producto_id)
                    if producto is None or producto.unidades_disponibles < cantidad:
                        faltante = True
                        continue
                    producto.unidades_disponibles -= cantidad
                    if producto.unidades_disponibles == 0:
                        producto.disponible = False
                if productos:
                    ProductModel.objects.bulk_update(
                        productos.values(), ['unidades_disponibles', 'disponible']
                    )
                pedido.requiere_revision_stock = faltante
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
