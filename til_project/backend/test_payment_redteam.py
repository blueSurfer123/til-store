"""Adversarial red-team reproduction tests for the payment / commerce surface.

Each test asserts the CORRECT (safe) behaviour so it FAILS against the current code
on a confirmed bug and passes once the matching fix lands. Style mirrors
backend/tests.py and backend/test_redteam_fixes.py: APITestCase, the mock payment
path under @override_settings(STRIPE_SECRET_KEY=""), and the real-stripe path under
@override_settings(STRIPE_SECRET_KEY="sk_test_dummy") with backend.views.* patched.

NEW findings only (the known replayed-settled-intent refund fix, game-delete CASCADE,
?category crash, declined-retry brick, sale stockpiling and NaN price filter are all
already handled and are NOT re-tested here).

CONFIRMED FINDING -- "charged, nothing delivered, no reversal" when post-charge
notification work fails:

  backend/views.py OrderViewSet.pay() and CartItemViewset.checkout() call
  notifications.purchase_completed(...) at the very end of the OUTER
  `with transaction.atomic()` block, AFTER (and outside) the inner try/except that
  reverses the charge when recording fails (views.py ~892 for pay, ~1099 for
  checkout). notifications.purchase_completed -> notify() -> Notification.objects.create()
  is a real DB write inside that outer atomic. If it raises, the outer atomic rolls
  back the Order, Transaction, Library grant and cart clear, the exception propagates
  (HTTP 500), and the Stripe charge the browser already captured is NEVER reversed
  (refund_payment is not called). The buyer is left paying for nothing -- exactly the
  state the inner handler's own comment promises to avoid: "charged but could not
  record it, so reverse the charge rather than leave the user paying for nothing".

  The safe invariant, which holds under either reasonable fix (make notifications
  best-effort so the paid purchase completes, OR reverse the charge like the recording
  path does): after a post-charge failure the purchase is EITHER delivered (library
  granted) OR the charge is reversed -- never money captured with neither.
"""
from decimal import Decimal
from io import BytesIO
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import override_settings
from PIL import Image
from rest_framework.test import APITestCase

from .models import Cart, CartItem, Game, Library, Order, Transaction

User = get_user_model()


def _image():
    buf = BytesIO()
    Image.new("RGB", (10, 10), "black").save(buf, format="JPEG")
    buf.seek(0)
    return SimpleUploadedFile("cover.jpg", buf.read(), content_type="image/jpeg")


class RedTeamBase(APITestCase):
    def setUp(self):
        self.dev = User.objects.create_user(
            username="dev", email="dev@t.com", password="password123",
            role="developer", display_name="Dev",
        )
        self.gamer = User.objects.create_user(
            username="gamer", email="gamer@t.com", password="password123",
            role="gamer", display_name="Gamer",
        )
        self.game1 = Game.objects.create(
            title="Game One", description="d", price=Decimal("20.00"),
            developer=self.dev, is_published=True, cover_image=_image(),
        )
        self.game2 = Game.objects.create(
            title="Game Two", description="d", price=Decimal("30.00"),
            developer=self.dev, is_published=True, cover_image=_image(),
        )
        # DRF would otherwise re-raise the view's exception into the test instead of
        # letting us inspect the post-request database state.
        self.client.raise_request_exception = False
        self.client.force_authenticate(user=self.gamer)


@override_settings(STRIPE_SECRET_KEY="sk_test_dummy")
class PostChargeNotificationFailureTests(RedTeamBase):
    """A failure in the post-charge notification step must not leave the buyer charged
    with nothing delivered and no reversal."""

    @patch("backend.views.refund_payment")
    @patch("backend.views.confirm_payment_intent")
    @patch(
        "backend.views.notifications.purchase_completed",
        side_effect=Exception("notification backend down"),
    )
    def test_cart_checkout_does_not_keep_charge_when_notification_fails(
        self, _mock_notify, mock_confirm, mock_refund
    ):
        # The browser captured pi_cart for the whole cart (20.00 + 30.00).
        mock_confirm.return_value = {"outcome": "success", "payment_provider_ref": "pi_cart"}
        cart = Cart.objects.create(user=self.gamer)
        CartItem.objects.create(cart=cart, game=self.game1)
        CartItem.objects.create(cart=cart, game=self.game2)

        self.client.post(
            "/api/cart/items/checkout/", {"payment_intent_id": "pi_cart"}, format="json"
        )

        delivered = (
            Library.objects.filter(user=self.gamer, game=self.game1).exists()
            and Library.objects.filter(user=self.gamer, game=self.game2).exists()
            and Order.objects.filter(user=self.gamer, status="completed").count() == 2
        )
        charge_reversed = mock_refund.called
        self.assertTrue(
            delivered or charge_reversed,
            "pi_cart was captured but the checkout rolled back fulfilment AND never "
            "reversed the charge: the buyer is charged for nothing. The purchase must "
            "either complete (notifications best-effort) or the charge must be reversed.",
        )

    @patch("backend.views.refund_payment")
    @patch("backend.views.confirm_payment_intent")
    @patch(
        "backend.views.notifications.purchase_completed",
        side_effect=Exception("notification backend down"),
    )
    def test_buy_now_pay_does_not_keep_charge_when_notification_fails(
        self, _mock_notify, mock_confirm, mock_refund
    ):
        # The browser captured pi_A for this single order.
        mock_confirm.return_value = {"outcome": "success", "payment_provider_ref": "pi_A"}
        order = Order.objects.create(
            user=self.gamer, game=self.game1, amount_payable=Decimal("20.00"),
            currency="AUD", status="pending",
        )

        self.client.post(
            f"/api/orders/{order.id}/pay/", {"payment_intent_id": "pi_A"}, format="json"
        )

        order.refresh_from_db()
        delivered = (
            order.status == "completed"
            and Library.objects.filter(user=self.gamer, game=self.game1).exists()
        )
        charge_reversed = mock_refund.called
        self.assertTrue(
            delivered or charge_reversed,
            "pi_A was captured but pay() rolled back fulfilment AND never reversed the "
            "charge: the buyer is charged for nothing. The purchase must either complete "
            "(notifications best-effort) or the charge must be reversed.",
        )
