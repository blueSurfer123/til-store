from django.urls import path
from rest_framework.routers import DefaultRouter
from . import views

router = DefaultRouter()
router.register("games", views.GameViewSet, basename = "game")
router.register("categories", views.CategoryViewSet, basename = "category")
router.register("orders", views.OrderViewSet, basename = "order")
router.register("cart/items", views.CartItemViewset, basename = "cart-item")
router.register("refunds", views.RefundRequestViewSet, basename = "refund")


urlpatterns = router.urls + [
    # Stripe -> server reconciliation webhook (signature-verified, unauthenticated by design)
    path("stripe/webhook/", views.stripe_webhook, name = "stripe-webhook"),
]