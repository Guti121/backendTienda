from django.urls import path

from .views import (
    OAuthCallbackView, OAuthDesconectarView, OAuthIniciarView,
    PedidoCreateView, PedidoDetailView, PedidoEstadoPublicoView,
    PedidoListView, PedidoResolverStockView, PedidoWebhookView,
)

urlpatterns = [
    path('mercadopago/oauth/iniciar/', OAuthIniciarView.as_view(), name='mercadopago-oauth-iniciar'),
    path('mercadopago/oauth/callback/', OAuthCallbackView.as_view(), name='mercadopago-oauth-callback'),
    path('mercadopago/desconectar/', OAuthDesconectarView.as_view(), name='mercadopago-desconectar'),
    path('<str:name>/crear/', PedidoCreateView.as_view(), name='pedido-create'),
    path('webhook/', PedidoWebhookView.as_view(), name='pedido-webhook'),
    path('estado/<str:referencia>/', PedidoEstadoPublicoView.as_view(), name='pedido-estado-publico'),
    path('', PedidoListView.as_view(), name='pedido-list'),
    path('<int:pk>/', PedidoDetailView.as_view(), name='pedido-detail'),
    path('<int:pk>/resolver-stock/', PedidoResolverStockView.as_view(), name='pedido-resolver-stock'),
]
