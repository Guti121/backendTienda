from django.urls import path

from .views import (
    PedidoCreateView, PedidoDetailView, PedidoEstadoPublicoView,
    PedidoListView, PedidoWebhookView,
)

urlpatterns = [
    path('<str:name>/crear/', PedidoCreateView.as_view(), name='pedido-create'),
    path('webhook/', PedidoWebhookView.as_view(), name='pedido-webhook'),
    path('estado/<str:referencia>/', PedidoEstadoPublicoView.as_view(), name='pedido-estado-publico'),
    path('', PedidoListView.as_view(), name='pedido-list'),
    path('<int:pk>/', PedidoDetailView.as_view(), name='pedido-detail'),
]
