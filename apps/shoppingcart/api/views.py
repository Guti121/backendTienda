
import logging
from datetime import datetime
from decimal import Decimal
from django.forms import ValidationError
from rest_framework.generics import CreateAPIView, DestroyAPIView,ListAPIView,RetrieveAPIView
from rest_framework import serializers  
from Tienda_Virtual.globalFunctions import company_owner
from Tienda_Virtual.dateutils import day_bounds, month_bounds
from apps.shoppingcart.models import CajaModel, Devolucion, DevolucionDetalle, Factura, FacturaDetalle, MovimientoCajaModel
from apps.shoppingcart.api.views_caja import _resumen_caja
from apps.base.api.fields import redondear_pesos
from apps.base.api.user.viewsPermissions import IsAdminOrCreator, IsWorkerOrCreator, isCreator
from apps.colletion.models import ProductModel, TallaModel
from .serializers.serializers import FacturaListSerializer, FacturaSerializer,FacturaCreateSerializer
from .serializers.serializers_devolucion import DevolucionCreateSerializer, DevolucionSerializer
from rest_framework_simplejwt.authentication import JWTAuthentication
from rest_framework.permissions import IsAuthenticated
from django.core.exceptions import PermissionDenied
from django.db import transaction
from rest_framework.response import Response
from rest_framework import status
from django.utils.dateparse import parse_date
from django.utils import timezone
from babel.numbers import format_currency
from django.db.models import Sum, Count
from django.db.models.functions import Coalesce
from collections import defaultdict

logger = logging.getLogger(__name__)


class FacturasCreateView(CreateAPIView):
    serializer_class = FacturaCreateSerializer
    authentication_classes = [JWTAuthentication]
    permission_classes = [IsAuthenticated,IsWorkerOrCreator]

    def get_queryset(self):
        company=company_owner(self.request.user)
        return Factura.objects.filter(tienda = company)

    def perform_create(self, serializer):

        company = company_owner(self.request.user)

        caja_abierta = CajaModel.objects.filter(tienda=company, cerrada_en__isnull=True).first()
        if not caja_abierta:
            raise serializers.ValidationError(
                {"error": "No hay una caja abierta. Abrí caja antes de facturar."}
            )

        detalles = serializer.validated_data.get('detalles')
        if not detalles:  # Si no envían detalles
            raise ValueError('Carrito Vacio')

        # Agrupar cantidades por (producto, talla) — `talla` es None si el
        # producto no maneja tallas. Dos líneas del mismo producto/talla en
        # el carrito se suman.
        lineas_a_procesar = defaultdict(int)
        producto_ids = set()
        talla_ids = set()
        for detalle in detalles:
            producto_id = detalle['producto'].id
            talla = detalle.get('talla')
            talla_id = talla.id if talla else None
            lineas_a_procesar[(producto_id, talla_id)] += detalle['cantidad']
            producto_ids.add(producto_id)
            if talla_id:
                talla_ids.add(talla_id)

        # Verificación de stock, descuento y creación de la factura dentro de una
        # sola transacción. `select_for_update()` bloquea las filas de producto
        # (y de talla, si aplica) hasta el commit, de modo que dos ventas
        # simultáneas no puedan dejar el stock negativo (sobreventa).
        with transaction.atomic():
            productos = {
                p.id: p
                for p in ProductModel.objects
                    .select_for_update()
                    .filter(id__in=producto_ids, tienda=company)
            }
            tallas = {
                t.id: t
                for t in TallaModel.objects
                    .select_for_update()
                    .filter(id__in=talla_ids, tienda=company)
            }
            # Productos que manejan tallas (tienen al menos una fila) — una
            # sola query en vez de un .exists() por producto.
            productos_con_talla = set(
                TallaModel.objects.filter(producto_id__in=producto_ids)
                .values_list('producto_id', flat=True).distinct()
            )

            for (producto_id, talla_id), cantidad_solicitada in lineas_a_procesar.items():
                producto = productos.get(producto_id)
                if producto is None:
                    raise ProductModel.DoesNotExist(
                        f"Producto {producto_id} no encontrado en esta tienda."
                    )
                maneja_tallas = producto_id in productos_con_talla
                if maneja_tallas and talla_id is None:
                    raise serializers.ValidationError({
                        "error": "Este producto tiene tallas, elegí una.",
                        "producto_id": producto_id,
                    })
                if not maneja_tallas and talla_id is not None:
                    raise serializers.ValidationError({
                        "error": "Este producto no maneja tallas.",
                        "producto_id": producto_id,
                    })
                if maneja_tallas:
                    talla = tallas.get(talla_id)
                    if talla is None or talla.producto_id != producto_id:
                        raise serializers.ValidationError({
                            "error": "La talla elegida no es válida para este producto.",
                            "producto_id": producto_id,
                        })
                    if talla.unidades_disponibles < cantidad_solicitada:
                        raise serializers.ValidationError({
                            "error": "No hay suficiente stock para esa talla.",
                            "producto_nombre": producto.nombre, "talla": talla.talla,
                            "stock": talla.unidades_disponibles, "producto_id": producto_id,
                        })
                elif producto.es_consignacion:
                    # Mercancía de un tercero: se vende siempre, sin validar
                    # ni descontar stock (ver bucle de descuento más abajo).
                    pass
                elif not producto.disponible or producto.unidades_disponibles < cantidad_solicitada:
                    raise serializers.ValidationError({
                        "error": "No hay suficiente stock para el producto ",
                        "producto_nombre": producto.nombre,
                        "stock": producto.unidades_disponibles,
                        "producto_id": producto_id,
                    })

            productos_a_recalcular = set()
            for (producto_id, talla_id), cantidad_solicitada in lineas_a_procesar.items():
                if talla_id is not None:
                    talla = tallas[talla_id]
                    talla.unidades_disponibles -= cantidad_solicitada
                    productos_a_recalcular.add(producto_id)
                elif not productos[producto_id].es_consignacion:
                    producto = productos[producto_id]
                    producto.unidades_disponibles -= cantidad_solicitada
                    if producto.unidades_disponibles == 0:
                        producto.disponible = False

            # bulk_update evita llamar a .save() por fila (que para ProductModel
            # regeneraría códigos de barras, y no dispara señales) — por eso el
            # stock agregado de los productos con talla se recalcula explícito
            # después, no vía señal.
            if talla_ids:
                TallaModel.objects.bulk_update(
                    [t for t in tallas.values() if t.id in {tid for (_, tid) in lineas_a_procesar if tid}],
                    ['unidades_disponibles'],
                )
            productos_sin_talla = [
                productos[pid] for (pid, tid) in lineas_a_procesar if tid is None
            ]
            if productos_sin_talla:
                ProductModel.objects.bulk_update(
                    productos_sin_talla, ['unidades_disponibles', 'disponible']
                )
            for producto_id in productos_a_recalcular:
                productos[producto_id].recalcular_stock()

            serializer.save(creado_por=self.request.user, tienda=company, caja=caja_abierta)
            
    def post(self, request, *args, **kwargs):
            serializer = self.get_serializer(data=request.data)
            try:
                serializer.is_valid(raise_exception=True)  # Maneja automáticamente los errores de validación
                self.perform_create(serializer)  # Lógica personalizada para verificar permisos

                 # Obtener el ID de la factura creada
                factura_id = serializer.instance.id

                return Response({
                    'mensaje': 'Facturado de manera exitosa',
                    'factura_id': factura_id,  # Aquí devolvemos el ID de la factura
                    'Factura': serializer.data
                }, status=status.HTTP_201_CREATED)
            
            except serializers.ValidationError as e:
                return Response({"error": e.detail}, status=status.HTTP_400_BAD_REQUEST)
            except ValueError as e:
                return Response({"error":str(e)}, status=status.HTTP_400_BAD_REQUEST)
            except PermissionDenied as e:
                return Response({"error": str(e)}, status=status.HTTP_403_FORBIDDEN)
            except ProductModel.DoesNotExist as e:
                return Response({"error": "Producto no encontrado."}, status=status.HTTP_404_NOT_FOUND)
            except Exception:
                # No se filtra el detalle del error al cliente; queda en el log.
                logger.exception("Error inesperado creando factura")
                return Response(
                    {"error": "Ocurrió un error inesperado al crear la factura."},
                    status=status.HTTP_500_INTERNAL_SERVER_ERROR,
                )


 # Para listar todas las facturas con sus detalles

class FacturasListView(ListAPIView):
    queryset = Factura.objects.all()
    serializer_class = FacturaListSerializer
    authentication_classes = [JWTAuthentication]
    permission_classes = [IsAuthenticated,IsAdminOrCreator]

    def get_queryset(self):
        company = company_owner(self.request.user)
        queryset = Factura.objects.filter(tienda=company)

        month = self.request.query_params.get('month')
        year = self.request.query_params.get('year')
        date_str = self.request.query_params.get('date')
        metodo_pago = self.request.query_params.get('metodo_pago')

        # Se filtra con rangos [inicio, fin) en vez de fecha__year/__month/__date:
        # esos lookups sobre DateTimeField con USE_TZ se traducen a CONVERT_TZ y
        # necesitan las tablas de timezone de MySQL cargadas; si faltan devuelven
        # NULL y no matchea nada. El rango explícito no depende de eso y usa índice.
        if month and year:
            try:
                inicio, fin = month_bounds(int(year), int(month))
            except (ValueError, TypeError):
                return queryset.none()
            queryset = queryset.filter(fecha__gte=inicio, fecha__lt=fin)
        elif date_str:
            try:
                d = datetime.strptime(date_str, "%Y-%m-%d").date()
            except (ValueError, TypeError):
                return queryset.none()
            inicio, fin = day_bounds(d)
            queryset = queryset.filter(fecha__gte=inicio, fecha__lt=fin)
        else:
            hoy = timezone.localtime(timezone.now())
            inicio, fin = month_bounds(hoy.year, hoy.month)
            queryset = queryset.filter(fecha__gte=inicio, fecha__lt=fin)

        if metodo_pago:
            claves_validas = {c for c, _ in Factura.METODO_PAGO_CHOICES}
            if metodo_pago not in claves_validas:
                return queryset.none()
            queryset = queryset.filter(metodo_pago=metodo_pago)

        return queryset

    def list(self, request, *args, **kwargs):
        queryset = self.get_queryset()
        serializer = self.get_serializer(queryset, many=True)

        # Las anuladas (se reembolsó sin entregar nada, ver
        # PedidoResolverStockView) se siguen viendo en la lista de abajo con
        # su etiqueta — pero no cuentan en el resumen de "cuánto se vendió".
        queryset_resumen = queryset.exclude(anulada=True)

        # Nº de facturas y suma de 'total' se calculan SIN join (si se pusiera
        # Sum('detalles__cantidad') en el mismo aggregate, el join inflaría el
        # total repitiendo cada factura por cada detalle).
        resumen = queryset_resumen.aggregate(
            numero=Count('id'),
            total=Coalesce(Sum('total'), Decimal('0.00')),
        )
        total_cantidad = queryset_resumen.aggregate(
            c=Coalesce(Sum('detalles__cantidad'), 0)
        )['c']

        return Response({
            'numero_de_facturas': resumen['numero'],
            'total_cantidad_de_procuctos': total_cantidad,
            'total_facturas': format_currency(resumen['total'], 'COP', locale='es_CO'),
            'facturas': serializer.data,
        }, status=status.HTTP_200_OK)



# Para obtener una sola factura con sus detalles
class FacturasDetailView(RetrieveAPIView):
    
    serializer_class = FacturaSerializer
    authentication_classes = [JWTAuthentication]
    permission_classes = [IsAuthenticated,IsWorkerOrCreator]  # Asegura que el usuario esté autenticado

    def get_queryset(self):
        company=company_owner(self.request.user)
        return (Factura.objects
                .filter(tienda=company)
                .select_related('creado_por', 'tienda')
                .prefetch_related(
                    'detalles__producto', 'detalles__devoluciones',
                    'devoluciones__detalles__factura_detalle',
                ))

    def get(self, request, *args, **kwargs):
             return super().get(request, *args, **kwargs)

class FacturaDestroyView(DestroyAPIView):
    authentication_classes = [JWTAuthentication]
    permission_classes = [IsAuthenticated,IsAdminOrCreator]

    def get_queryset(self):
        company = company_owner(self.request.user)
        return Factura.objects.filter(tienda=company)


    def perform_destroy(self, instance):
        company = company_owner(self.request.user)

        # Reposición de stock + borrado, TODO atómico. select_for_update() bloquea
        # los productos para que una venta simultánea no pise la reposición. Si algo
        # falla, rollback completo (no queda factura borrada con stock sin reponer).
        with transaction.atomic():
            a_reponer_producto = defaultdict(int)
            a_reponer_talla = defaultdict(int)
            for producto_id, talla_id, cantidad in (
                FacturaDetalle.objects
                # stock_descontado=False: nunca se descontó nada de esa línea
                # (pedido en línea sin stock al confirmar) — no hay nada que
                # reponer. En la práctica esto ya no debería darse acá (ver el
                # bloqueo en delete() de arriba), pero queda como segunda
                # capa, igual que en DevolucionCreateView.
                .filter(factura=instance, tienda=company, stock_descontado=True)
                .values_list('producto_id', 'talla_id', 'cantidad')
            ):
                if talla_id is not None:
                    a_reponer_talla[talla_id] += cantidad
                elif producto_id is not None:
                    a_reponer_producto[producto_id] += cantidad

            if a_reponer_producto:
                productos = list(
                    ProductModel.objects
                    .select_for_update()
                    .filter(id__in=a_reponer_producto.keys(), tienda=company, es_consignacion=False)
                )
                for p in productos:
                    p.unidades_disponibles += a_reponer_producto[p.id]
                    if p.unidades_disponibles > 0:
                        p.disponible = True
                ProductModel.objects.bulk_update(
                    productos, ['unidades_disponibles', 'disponible']
                )

            if a_reponer_talla:
                tallas = list(
                    TallaModel.objects
                    .select_for_update()
                    .filter(id__in=a_reponer_talla.keys(), tienda=company)
                )
                for t in tallas:
                    t.unidades_disponibles += a_reponer_talla[t.id]
                TallaModel.objects.bulk_update(tallas, ['unidades_disponibles'])
                # bulk_update no dispara señal: recalcular el agregado del
                # producto a mano (mismo criterio que al facturar).
                productos_afectados = {t.producto_id for t in tallas}
                for p in ProductModel.objects.filter(id__in=productos_afectados):
                    p.recalcular_stock()

            logger.info(
                "Factura %s eliminada por %s (tienda %s); stock repuesto en %d producto(s) y %d talla(s)",
                instance.id, getattr(self.request.user, 'email', self.request.user),
                company.id, len(a_reponer_producto), len(a_reponer_talla),
            )
            instance.delete()

    def delete(self, request, *args, **kwargs):

        instance = self.get_object()  # Obtiene la factura a eliminar
        if instance.devoluciones.exists():
            return Response(
                {"error": "Esta factura tiene devoluciones registradas; no se puede eliminar completa."},
                status=status.HTTP_409_CONFLICT,
            )
        if hasattr(instance, 'pedido'):
            # Viene de un pedido en línea (apps.pagos): eliminarla dejaría al
            # pedido con un "factura" nulo pero sin ningún aviso (parece
            # pagado sin nada detrás), y repondría stock de líneas que quizás
            # nunca se descontaron (ver FacturaDetalle.stock_descontado). Acá
            # ya existen los caminos correctos: "Devolver" (repone bien, ya
            # respeta stock_descontado) o resolver el pedido como
            # "reembolsada" (la anula sin tocar stock).
            return Response(
                {"error": "Esta factura viene de un pedido en línea — usá 'Devolver', o resolvé el pedido como reembolsado desde Pedidos. No se puede eliminar directamente."},
                status=status.HTTP_409_CONFLICT,
            )
        self.perform_destroy(instance)  # Llama a perform_destroy
        return Response({"message": "Factura eliminada con éxito."},status=status.HTTP_204_NO_CONTENT)


class DevolucionCreateView(CreateAPIView):
    """Reembolso parcial o total de una o más líneas de una factura. A
    diferencia de FacturaDestroyView (borrado total), esto NO toca la
    factura original — queda intacta para los reportes históricos; la
    devolución se registra con su propia fecha."""
    serializer_class = DevolucionCreateSerializer
    authentication_classes = [JWTAuthentication]
    permission_classes = [IsAuthenticated, IsWorkerOrCreator]

    def post(self, request, *args, **kwargs):
        serializer = self.get_serializer(data=request.data)
        try:
            serializer.is_valid(raise_exception=True)
            devolucion = self.perform_create(serializer)
            return Response(
                DevolucionSerializer(devolucion).data, status=status.HTTP_201_CREATED,
            )
        except serializers.ValidationError as e:
            return Response({"error": e.detail}, status=status.HTTP_400_BAD_REQUEST)
        except Factura.DoesNotExist:
            return Response({"error": "Factura no encontrada."}, status=status.HTTP_404_NOT_FOUND)
        except Exception:
            logger.exception("Error inesperado creando devolución")
            return Response(
                {"error": "Ocurrió un error inesperado al crear la devolución."},
                status=status.HTTP_500_INTERNAL_SERVER_ERROR,
            )

    def perform_create(self, serializer):
        company = company_owner(self.request.user)
        data = serializer.validated_data

        factura = Factura.objects.filter(pk=data['factura'], tienda=company).first()
        if factura is None:
            raise Factura.DoesNotExist()

        # Dos líneas del mismo detalle en el mismo pedido se suman (igual
        # criterio que agrupar el carrito al facturar).
        cantidades_por_detalle = defaultdict(int)
        for linea in data['detalles']:
            cantidades_por_detalle[linea['factura_detalle'].id] += linea['cantidad']

        with transaction.atomic():
            # select_for_update bloquea las líneas de la factura para que dos
            # devoluciones concurrentes de la misma línea no se pisen al
            # validar "cuánto queda por devolver".
            detalles_factura = {
                fd.id: fd
                for fd in FacturaDetalle.objects
                    .select_for_update()
                    .select_related('producto', 'talla')
                    .filter(id__in=cantidades_por_detalle.keys(), factura=factura, tienda=company)
            }
            if len(detalles_factura) != len(cantidades_por_detalle):
                raise serializers.ValidationError(
                    {"error": "Alguna línea no pertenece a esta factura."}
                )

            if factura.anulada:
                raise serializers.ValidationError({
                    "error": "Esta factura fue anulada (se reembolsó sin entregar el producto) — no hay nada que devolver.",
                })

            a_reponer_producto = defaultdict(int)
            a_reponer_talla = defaultdict(int)
            lineas_a_crear = []  # (factura_detalle, cantidad, subtotal)
            total = Decimal('0')

            for detalle_id, cantidad in cantidades_por_detalle.items():
                fd = detalles_factura[detalle_id]
                if not fd.stock_descontado:
                    raise serializers.ValidationError({
                        "error": f"‘{fd.nombre_producto}’ viene de un pedido con un problema de stock sin resolver — resuélvelo desde Pedidos antes de poder devolverlo.",
                    })
                ya_devuelto = fd.devoluciones.aggregate(
                    t=Coalesce(Sum('cantidad'), 0)
                )['t']
                if cantidad + ya_devuelto > fd.cantidad:
                    raise serializers.ValidationError({
                        "error": f"No podés devolver más de lo vendido en ‘{fd.nombre_producto}’.",
                        "producto_nombre": fd.nombre_producto,
                        "disponible_para_devolver": fd.cantidad - ya_devuelto,
                    })

                subtotal_linea = redondear_pesos(fd.subtotal * cantidad / fd.cantidad)
                total += subtotal_linea
                lineas_a_crear.append((fd, cantidad, subtotal_linea))

                # La consignación nunca se descontó al vender (ver
                # FacturasCreateView): tampoco hay nada que reponerle acá.
                # Tampoco si esta línea viene de un pedido en línea cuyo stock
                # ya no alcanzaba al confirmarse el pago (stock_descontado=
                # False, ver crear_factura_desde_pedido): no se descontó
                # nada, así que reponer sumaría una unidad fantasma.
                if fd.producto_id and fd.producto.es_consignacion:
                    continue
                if not fd.stock_descontado:
                    continue
                if fd.talla_id is not None:
                    a_reponer_talla[fd.talla_id] += cantidad
                elif fd.producto_id is not None:
                    a_reponer_producto[fd.producto_id] += cantidad

            movimiento = None
            if data['reembolsar_efectivo']:
                caja = CajaModel.objects.select_for_update().filter(
                    tienda=company, cerrada_en__isnull=True
                ).first()
                if not caja:
                    raise serializers.ValidationError({
                        "error": "No hay una caja abierta para registrar el reembolso.",
                    })
                disponible = _resumen_caja(caja)['esperado_en_caja']
                if total > disponible:
                    raise serializers.ValidationError({
                        "error": "No hay suficiente efectivo en caja para este reembolso.",
                        "disponible_en_caja": disponible,
                    })
                movimiento = MovimientoCajaModel.objects.create(
                    caja=caja, tipo='retiro', monto=total,
                    motivo=f"Devolución factura #{factura.id}",
                    tienda=company, creado_por=self.request.user,
                )

            devolucion = Devolucion.objects.create(
                factura=factura, motivo=data['motivo'], total=total,
                movimiento_caja=movimiento,
                tienda=company, creado_por=self.request.user,
            )
            for fd, cantidad, subtotal_linea in lineas_a_crear:
                DevolucionDetalle.objects.create(
                    devolucion=devolucion, factura_detalle=fd, cantidad=cantidad,
                    subtotal=subtotal_linea, tienda=company, creado_por=self.request.user,
                )

            # Reponer stock — mismo patrón que FacturaDestroyView.perform_destroy,
            # bulk_update no dispara señales así que se recalcula a mano.
            if a_reponer_producto:
                productos = list(
                    ProductModel.objects
                    .select_for_update()
                    .filter(id__in=a_reponer_producto.keys(), tienda=company, es_consignacion=False)
                )
                for p in productos:
                    p.unidades_disponibles += a_reponer_producto[p.id]
                    if p.unidades_disponibles > 0:
                        p.disponible = True
                ProductModel.objects.bulk_update(
                    productos, ['unidades_disponibles', 'disponible']
                )

            if a_reponer_talla:
                tallas = list(
                    TallaModel.objects
                    .select_for_update()
                    .filter(id__in=a_reponer_talla.keys(), tienda=company)
                )
                for t in tallas:
                    t.unidades_disponibles += a_reponer_talla[t.id]
                TallaModel.objects.bulk_update(tallas, ['unidades_disponibles'])
                productos_afectados = {t.producto_id for t in tallas}
                for p in ProductModel.objects.filter(id__in=productos_afectados):
                    p.recalcular_stock()

            logger.info(
                "Devolución %s de factura %s por %s (tienda %s); stock repuesto en "
                "%d producto(s) y %d talla(s)",
                devolucion.id, factura.id,
                getattr(self.request.user, 'email', self.request.user),
                company.id, len(a_reponer_producto), len(a_reponer_talla),
            )

        return devolucion

