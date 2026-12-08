"""Red-team reproduction tests.

Each test below reproduces a CONFIRMED finding from the adversarial review of the
commerce code. They assert the CORRECT (fixed) behaviour, so they are expected to
FAIL against the current code and pass once the matching fix lands. Finding ids refer
to review-by-person.md / the red-team writeup.
"""
from decimal import Decimal
from io import BytesIO
from unittest.mock import patch

from django.db.models.deletion import ProtectedError
from django.contrib.auth import get_user_model
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import override_settings
from PIL import Image
from rest_framework.test import APITestCase

from django.utils import timezone

from .models import Cart, CartItem, Game, Library, Order, Sale, Transaction

User = get_user_model()


def _image():
    buf = BytesIO()
    Image.new("RGB", (10, 10), "black").save(buf, format="JPEG")
    buf.seek(0)
    return SimpleUploadedFile("c.jpg", buf.read(), content_type="image/jpeg")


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
        self.game = Game.objects.create(
            title="Game", description="d", price=Decimal("20.00"),
            developer=self.dev, is_published=True, cover_image=_image(),
        )
        self.client.force_authenticate(user=self.gamer)


@override_settings(STRIPE_SECRET_KEY="")   # mock payment path
class TakenDownGamePurchaseTests(RedTeamBase):
    @patch("backend.views.process_payment")
    def test_pay_rejects_a_game_taken_down_after_the_order_was_created(self, mock_pay):
        """FINDING: buy-now pay() never re-checks is_published, so a game taken down
        after the order was created is still charged for and delivered. pay() should
        reject it the way cart checkout drops stale items."""
        mock_pay.return_value = {"outcome": "success", "payment_provider_ref": "pi_x"}
        order = Order.objects.create(
            user=self.gamer, game=self.game, amount_payable=self.game.price,
            currency="AUD", status=Order.Status.PENDING,
        )
        # admin takes the game down after the order exists
        Game.objects.filter(pk=self.game.pk).update(is_published=False)

        response = self.client.post(f"/api/orders/{order.id}/pay/")

        self.assertEqual(response.status_code, 400)
        self.assertFalse(
            Library.objects.filter(user=self.gamer, game=self.game).exists(),
            "a taken-down game must not be delivered",
        )


@override_settings(STRIPE_SECRET_KEY="")
class DeclinedPaymentRetryTests(RedTeamBase):
    @patch("backend.views.process_payment")
    def test_a_declined_order_can_be_retried(self, mock_pay):
        """FINDING: a declined buy-now writes a failure Transaction, which the
        'already paid' guard (hasattr order.transaction) then treats as paid, so the
        order can never be retried. A failed order should be payable again."""
        mock_pay.return_value = {"outcome": "success", "payment_provider_ref": "pi_ok"}
        order = Order.objects.create(
            user=self.gamer, game=self.game, amount_payable=self.game.price,
            currency="AUD", status=Order.Status.FAILED,
        )
        # the prior decline left a failure Transaction on the order
        Transaction.objects.create(
            order=order, outcome="failure", payment_provider_ref="pi_declined",
        )

        response = self.client.post(f"/api/orders/{order.id}/pay/")

        order.refresh_from_db()
        self.assertEqual(order.status, Order.Status.COMPLETED)
        self.assertTrue(
            Library.objects.filter(user=self.gamer, game=self.game).exists(),
            "retrying a declined order should be able to succeed",
        )


@override_settings(STRIPE_SECRET_KEY="")
class StoreFilterCrashTests(RedTeamBase):
    def test_unicode_digit_category_filter_does_not_500(self):
        """FINDING: ?category= is whitelisted with str.isdigit(), which is True for
        chars int() rejects (e.g. '²'), so the queryset does int('²') -> ValueError
        -> HTTP 500. A junk category must drop the filter, not crash."""
        response = self.client.get("/api/games/?category=²")  # superscript two
        self.assertNotEqual(response.status_code, 500)


@override_settings(STRIPE_SECRET_KEY="sk_test_dummy")   # real-stripe path
class ReplaySettledIntentTests(RedTeamBase):
    @patch("backend.views.cancel_payment_intent")
    @patch("backend.views.confirm_payment_intent")
    def test_a_settled_intent_is_not_touched_when_replayed_on_a_reject_path(
        self, mock_confirm, mock_cancel
    ):
        """A settled intent (already captured for a completed order) replayed on a reject
        path must not be cancelled/released - that would try to reverse a real purchase. Buy
        G with buy-now (pi_X), then post checkout with pi_X while G sits stale in the cart:
        the buy-now purchase must stand untouched."""
        mock_confirm.return_value = {"outcome": "success", "payment_provider_ref": "pi_X"}
        cart = Cart.objects.create(user=self.gamer)
        CartItem.objects.create(cart=cart, game=self.game)
        order = Order.objects.create(
            user=self.gamer, game=self.game, amount_payable=self.game.price,
            currency="AUD", status=Order.Status.PENDING,
        )
        pay = self.client.post(f"/api/orders/{order.id}/pay/", {"payment_intent_id": "pi_X"})
        self.assertEqual(pay.status_code, 200)

        mock_cancel.reset_mock()
        resp = self.client.post("/api/cart/items/checkout/", {"payment_intent_id": "pi_X"})

        self.assertEqual(resp.status_code, 409)
        mock_cancel.assert_not_called()   # the settled buy-now intent must be left alone
        self.assertTrue(Library.objects.filter(user=self.gamer, game=self.game).exists())


@override_settings(STRIPE_SECRET_KEY="sk_test_dummy")   # real-stripe path
class OrphanedAuthorizationTests(RedTeamBase):
    @patch("backend.views.cancel_payment_intent")
    def test_paying_an_already_owned_order_releases_the_authorization(self, mock_cancel):
        """Under manual capture the browser only AUTHORISES the card before pay() runs. If
        pay() early-returns because the user already owns the game, the authorisation must
        be released (cancelled) so the hold doesn't sit on the card - there's no capture to
        refund yet, and nothing may be delivered."""
        order = Order.objects.create(
            user=self.gamer, game=self.game, amount_payable=self.game.price,
            currency="AUD", status=Order.Status.PENDING,
        )
        # the game was acquired elsewhere between authorisation and pay()
        Library.objects.create(user=self.gamer, game=self.game)

        self.client.post(
            f"/api/orders/{order.id}/pay/", {"payment_intent_id": "pi_authorized"}
        )

        mock_cancel.assert_called_once_with("pi_authorized", user_id=self.gamer.id)


@override_settings(MEDIA_ROOT="/tmp/redteam_media", STRIPE_SECRET_KEY="sk_test_dummy")
class CheckoutStaleAuthorizationTests(RedTeamBase):
    @patch("backend.views.cancel_payment_intent")
    def test_checkout_releases_the_authorization_when_an_item_is_stale(self, mock_cancel):
        """Cart checkout authorises an intent, then if an item has gone stale
        (owned/unpublished) returns 409 BEFORE settling. The authorisation (no money moved
        yet) must be released rather than abandoned as a lingering hold."""
        cart = Cart.objects.create(user=self.gamer)
        CartItem.objects.create(cart=cart, game=self.game)
        # the item goes stale after the card was authorised
        Game.objects.filter(pk=self.game.pk).update(is_published=False)

        response = self.client.post(
            "/api/cart/items/checkout/", {"payment_intent_id": "pi_cart"}
        )

        self.assertEqual(response.status_code, 409)
        mock_cancel.assert_called_once_with("pi_cart", user_id=self.gamer.id)


@override_settings(STRIPE_SECRET_KEY="")
class SaleStockpileTests(RedTeamBase):
    @patch("backend.views.process_payment")
    def test_an_order_pays_the_current_price_not_the_sale_price_it_was_created_under(self, mock_pay):
        """FINDING: a buy-now order froze amount_payable at creation, so you could make
        orders during a 95%-off flash sale, never pay, and settle them later at the sale
        price once the sale had ended. Payment must charge today's price."""
        mock_pay.return_value = {"outcome": "success", "payment_provider_ref": "pi_ok"}
        sale = Sale.objects.create(
            name="Flash", percent_off=95, is_active=True, activated_at=timezone.now(),
        )
        # order created under the 95%-off sale -> locked in at 1.00
        order = Order.objects.create(
            user=self.gamer, game=self.game, amount_payable=Decimal("1.00"),
            currency="AUD", status=Order.Status.PENDING, sale=sale,
        )
        # the sale ends before the gamer pays
        sale.is_active = False
        sale.save(update_fields=["is_active"])

        self.client.post(f"/api/orders/{order.id}/pay/")

        order.refresh_from_db()
        self.assertEqual(order.status, Order.Status.COMPLETED)
        self.assertEqual(
            order.amount_payable, self.game.price,
            "an order must be charged the current price, not a banked sale price",
        )
        self.assertIsNone(order.sale, "the ended sale must not be recorded on the paid order")


class GameDeletionHistoryTests(RedTeamBase):
    def test_deleting_a_game_with_orders_does_not_wipe_purchase_history(self):
        """FINDING: Order.game / Library.game / Transaction are on_delete=CASCADE, so
        deleting a game silently erases every buyer's order, payment record and library
        entry. Deleting a game that has purchase history must be prevented."""
        order = Order.objects.create(
            user=self.gamer, game=self.game, amount_payable=self.game.price,
            currency="AUD", status=Order.Status.COMPLETED,
        )
        Transaction.objects.create(
            order=order, outcome="success", payment_provider_ref="pi_hist",
        )
        Library.objects.create(user=self.gamer, game=self.game)

        with self.assertRaises(ProtectedError):
            self.game.delete()

        # history is intact
        self.assertTrue(Order.objects.filter(pk=order.pk).exists())
        self.assertTrue(Transaction.objects.filter(order=order).exists())
        self.assertTrue(Library.objects.filter(user=self.gamer, game=self.game).exists())
