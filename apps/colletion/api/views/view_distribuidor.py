from django.db.models import Q
from django.db.models.functions import Lower
from rest_framework import status
from rest_framework.generics import CreateAPIView, DestroyAPIView, ListAPIView
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework_simplejwt.authentication import JWTAuthentication

from Tienda_Virtual.globalFunctions import company_owner
from apps.base.api.user.viewsPermissions import IsAdminOrCreator
from apps.colletion.api.serializers.serializer import (
    DistribuidorModelDestroySerializer, DistribuidorModelSerializer,
)
from apps.colletion.models import DistribuidorModel


class DistribuidorListView(ListAPIView):
    """GET /distribuidores/?q=  — lista de distribuidores de la tienda,
    filtrable por nombre de vendedor o de empresa."""
    authentication_classes = [JWTAuthentication]
    permission_classes = [IsAuthenticated, IsAdminOrCreator]
    serializer_class = DistribuidorModelSerializer

    def get_queryset(self):
        company = company_owner(self.request.user)
        queryset = DistribuidorModel.objects.filter(tienda=company).order_by(
            Lower('nombre_vendedor')
        )
        query = self.request.GET.get('q')
        if query:
            queryset = queryset.filter(
                Q(nombre_vendedor__icontains=query) | Q(nombre_empresa__icontains=query)
            )
        return queryset


class DistribuidorCreateView(CreateAPIView):
    """POST /distribuidores/  { nombre_vendedor, nombre_empresa, celular?,
    direccion?, ciudad? }"""
    serializer_class = DistribuidorModelSerializer
    authentication_classes = [JWTAuthentication]
    permission_classes = [IsAuthenticated, IsAdminOrCreator]
    queryset = DistribuidorModel.objects.all()

    def perform_create(self, serializer):
        company = company_owner(self.request.user)
        serializer.save(creado_por=self.request.user, tienda=company)


class DistribuidorDestroyAPIView(DestroyAPIView):
    """DELETE /distribuidores/<pk>/ — no borra en cascada: los productos que
    traía ese distribuidor quedan sin distribuidor asignado (SET_NULL)."""
    serializer_class = DistribuidorModelDestroySerializer
    authentication_classes = [JWTAuthentication]
    permission_classes = [IsAuthenticated, IsAdminOrCreator]

    def delete(self, request, pk=None):
        company = company_owner(self.request.user)
        distribuidor = DistribuidorModel.objects.filter(id=pk, tienda=company).first()
        if distribuidor:
            distribuidor.delete()
            return Response({'message': 'Distribuidor eliminado correctamente'}, status=status.HTTP_200_OK)
        return Response(
            {'message': 'Este distribuidor no se encuentra en la base de datos'},
            status=status.HTTP_404_NOT_FOUND,
        )
