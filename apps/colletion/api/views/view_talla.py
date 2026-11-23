from django.shortcuts import get_object_or_404
from rest_framework import generics, status
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework_simplejwt.authentication import JWTAuthentication

from Tienda_Virtual.globalFunctions import company_owner
from apps.base.api.user.viewsPermissions import IsAdminOrCreator
from apps.colletion.api.serializers.serializer import TallaModelSerializer
from apps.colletion.models import ProductModel, TallaModel


class TallaCreateView(generics.CreateAPIView):
    """Agrega una talla nueva a un producto ya existente (para sumar un
    talle que no se cargó al momento del alta)."""
    serializer_class = TallaModelSerializer
    authentication_classes = [JWTAuthentication]
    permission_classes = [IsAuthenticated, IsAdminOrCreator]

    def perform_create(self, serializer):
        company = company_owner(self.request.user)
        producto = get_object_or_404(ProductModel, pk=self.kwargs['producto_id'], tienda=company)
        serializer.save(producto=producto, tienda=company, creado_por=self.request.user)
        # Explícito (no solo la señal): la señal usa transaction.on_commit,
        # que no corre dentro de un TestCase normal ni hace falta esperar acá.
        producto.recalcular_stock()


class TallaUpdateStockView(generics.UpdateAPIView):
    """Ajusta el stock (o el nombre) de una talla puntual — mismo contrato
    que `updateStock` ya usa para productos sin tallas: `unidades_disponibles`
    absoluto, no un delta."""
    serializer_class = TallaModelSerializer
    authentication_classes = [JWTAuthentication]
    permission_classes = [IsAuthenticated, IsAdminOrCreator]

    def get_queryset(self):
        return TallaModel.objects.filter(tienda=company_owner(self.request.user))

    def perform_update(self, serializer):
        talla = serializer.save()
        talla.producto.recalcular_stock()


class TallaDestroyView(generics.DestroyAPIView):
    authentication_classes = [JWTAuthentication]
    permission_classes = [IsAuthenticated, IsAdminOrCreator]

    def get_queryset(self):
        return TallaModel.objects.filter(tienda=company_owner(self.request.user))

    def delete(self, request, *args, **kwargs):
        instance = self.get_object()

        # Mismo criterio que ProductDestroyAPIView: no se borra una talla con
        # ventas registradas (se perdería la trazabilidad para reponer stock
        # si esa venta se anula después).
        from apps.shoppingcart.models import FacturaDetalle
        from apps.pagos.models import PedidoDetalleModel
        if (FacturaDetalle.objects.filter(talla=instance).exists()
                or PedidoDetalleModel.objects.filter(talla=instance).exists()):
            return Response(
                {'error': 'Esta talla tiene ventas registradas y no se puede eliminar.'},
                status=status.HTTP_409_CONFLICT,
            )

        producto = instance.producto
        instance.delete()
        producto.recalcular_stock()
        return Response({'message': 'Talla eliminada correctamente'}, status=status.HTTP_200_OK)
