from rest_framework.exceptions import NotFound
from rest_framework.generics import UpdateAPIView
from rest_framework.response import Response
from rest_framework import status
from rest_framework.permissions import IsAuthenticated
from rest_framework_simplejwt.authentication import JWTAuthentication

from Tienda_Virtual.globalFunctions import company_owner
from apps.base.api.user.viewsPermissions import isCreator
from apps.myStore.api.company.seralizers.serlizers import PagoOnlineConfigSerializer


class PagoOnlineConfigAPIView(UpdateAPIView):
    """Config de pago en línea (Mercado Pago) de la tienda del usuario
    autenticado. Creator-only (igual de estricto que CompanyUpdateAPIView):
    es plata."""
    serializer_class = PagoOnlineConfigSerializer
    authentication_classes = [JWTAuthentication]
    permission_classes = [IsAuthenticated, isCreator]

    def get_object(self):
        company = company_owner(self.request.user)
        if not company:
            raise NotFound("No tienes una empresa asociada.")
        return company

    def get(self, request, *args, **kwargs):
        return Response(self.get_serializer(self.get_object()).data)

    def patch(self, request, *args, **kwargs):
        company = self.get_object()

        campos_de_solo_lectura = {
            'mercadopago_access_token_estado', 'mercadopago_conectado',
            'mercadopago_metodo_conexion', 'mercadopago_user_id',
            'mercadopago_live_mode', 'mercadopago_conectado_en',
        }
        allowed_fields = set(self.get_serializer().fields) - campos_de_solo_lectura
        data = {key: value for key, value in request.data.items() if key in allowed_fields}

        if not data:
            return Response({'error': 'No hay campos válidos para actualizar.'}, status=status.HTTP_400_BAD_REQUEST)

        serializer = self.get_serializer(company, data=data, partial=True)
        if serializer.is_valid():
            serializer.save()
            return Response(serializer.data, status=status.HTTP_200_OK)
        return Response(serializer.errors, status=status.HTTP_400_BAD_REQUEST)
