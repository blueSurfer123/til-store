"""Final pre-PR adversarial review of the COMBINED commerce branch.

This branch combines three previously separate changes that had never been reviewed as a
unit: (1) the red-team bug fixes, (2) Stripe MANUAL CAPTURE, and (3) the convergence of
pay()/checkout() onto one _settle_payment / _record_or_reverse helper.

Each test below asserts a CORRECT, safety-critical invariant of that combination. They are
written so that any real money/fulfilment bug in the newly-combined code would turn them
RED. After reading the code closely I did NOT find a confirmed new money bug in the focus
areas; running these probes end-to-end through the real view -> _settle_payment ->
confirm_payment_intent -> capture chain is the empirical confirmation that the combined
flow holds the invariants. They are green against the current branch.

Patching strategy (per the review brief):
 - payments.py internals: @patch("backend.payments.stripe.PaymentIntent.retrieve"/
   ".capture"/".cancel") so the FULL settle->confirm->capture chain runs for real.
 - view-level gating: @patch("backend.views.confirm_payment_intent"/".refund_payment")
   for the replay / record-failure paths.
"""
from decimal import Decimal
from io import BytesIO
from stripe import StripeObject
from unittest.mock import patch

import stripe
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


class CombinedBase(APITestCase):
    def setUp(self):
        self.dev = User.objects.create_user(
            username="dev", email="dev@t.com", password="password123",
            role="developer", display_name="Dev",
        )
        self.gamer = User.objects.create_user(
            username="gamer", email="gamer@t.com", password="password123",
            role="gamer", display_name="Gamer", preferred_currency="AUD",
        )
        self.game1 = Game.objects.create(
            title="Game One", description="d", price=Decimal("20.00"),
            developer=self.dev, is_published=True, cover_image=_image(),
        )
        self.game2 = Game.objects.create(
            title="Game Two", description="d", price=Decimal("30.00"),
            developer=self.dev, is_published=True, cover_image=_image(),
        )
        # let us inspect post-request DB state instead of re-raising view exceptions
        self.client.raise_request_exception = False
        self.client.force_authenticate(user=self.gamer)

    def _authorised_intent(self, **kw):
        """A manual-capture authorisation (requires_capture, no charge yet)."""
        base = dict(
            status="requires_capture", amount=2000, currency="aud", id="pi_x",
            metadata={"user_id": str(self.gamer.id)}, latest_charge=None,
        )
        base.update(kw)
        # a real stripe object, not a SimpleNamespace, so the test exercises production types
        return StripeObject.construct_from(base, key=None)


# ---------------------------------------------------------------------------
# FOCUS 1 + 2: manual capture happens on the server, through the converged
# record path, and only when every guard has passed.
# ---------------------------------------------------------------------------
@override_settings(STRIPE_SECRET_KEY="sk_test_dummy")
class ManualCaptureThroughConvergedPayTests(CombinedBase):
    @patch("backend.payments.stripe.PaymentIntent.capture")
    @patch("backend.payments.stripe.PaymentIntent.retrieve")
    def test_pay_captures_the_authorisation_and_delivers(self, mock_retrieve, mock_capture):
        """Buy-now pay() must CAPTURE the authorised intent (take the money) and then
        deliver, exercising the full settle->confirm->capture->record(closure) chain."""
        mock_retrieve.return_value = self._authorised_intent()
        order = Order.objects.create(
            user=self.gamer, game=self.game1, amount_payable=Decimal("20.00"),
            currency="AUD", status="pending",
        )

        resp = self.client.post(
            f"/api/orders/{order.id}/pay/", {"payment_intent_id": "pi_x"}, format="json"
        )

        order.refresh_from_db()
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(order.status, "completed")
        mock_capture.assert_called_once_with("pi_x")
        self.assertTrue(Library.objects.filter(user=self.gamer, game=self.game1).exists())
        txn = Transaction.objects.get(order=order)
        self.assertEqual(txn.outcome, "success")
        self.assertEqual(txn.payment_provider_ref, "pi_x")

    @patch("backend.payments.stripe.PaymentIntent.capture",
           side_effect=stripe.error.StripeError("capture failed"))
    @patch("backend.payments.stripe.PaymentIntent.retrieve")
    def test_a_failed_capture_is_never_treated_as_paid(self, mock_retrieve, mock_capture):
        """If the server capture fails, an authorisation-only intent must NOT be fulfilled:
        no library grant, order not completed. (No money moved - the hold expires.)"""
        mock_retrieve.return_value = self._authorised_intent()
        order = Order.objects.create(
            user=self.gamer, game=self.game1, amount_payable=Decimal("20.00"),
            currency="AUD", status="pending",
        )

        self.client.post(
            f"/api/orders/{order.id}/pay/", {"payment_intent_id": "pi_x"}, format="json"
        )

        order.refresh_from_db()
        self.assertNotEqual(order.status, "completed")
        self.assertFalse(
            Library.objects.filter(user=self.gamer, game=self.game1).exists(),
            "a game must never be delivered when the capture failed",
        )


# ---------------------------------------------------------------------------
# FOCUS 5: re-pricing between authorise and capture. A sale ending mid-flow
# makes the authorised amount stale; confirm must CANCEL the hold (not refund,
# nothing captured) and the buy must decline cleanly so it can be retried.
# ---------------------------------------------------------------------------
@override_settings(STRIPE_SECRET_KEY="sk_test_dummy")
class RepriceBetweenAuthoriseAndCaptureTests(CombinedBase):
    @patch("backend.payments.stripe.Refund.create")
    @patch("backend.payments.stripe.PaymentIntent.cancel")
    @patch("backend.payments.stripe.PaymentIntent.capture")
    @patch("backend.payments.stripe.PaymentIntent.retrieve")
    def test_amount_mismatch_cancels_the_hold_and_declines_cleanly(
        self, mock_retrieve, mock_capture, mock_cancel, mock_refund
    ):
        # authorised for 1.00 (a flash-sale price) but the order reprices to full 20.00
        mock_retrieve.return_value = self._authorised_intent(amount=100)
        order = Order.objects.create(
            user=self.gamer, game=self.game1, amount_payable=Decimal("20.00"),
            currency="AUD", status="pending",
        )

        resp = self.client.post(
            f"/api/orders/{order.id}/pay/", {"payment_intent_id": "pi_x"}, format="json"
        )

        order.refresh_from_db()
        self.assertEqual(resp.status_code, 200)   # pay reports a decline as status=failed
        self.assertEqual(order.status, "failed")
        mock_cancel.assert_called_once_with("pi_x")   # hold released
        mock_capture.assert_not_called()              # nothing taken
        mock_refund.assert_not_called()               # nothing to refund (uncaptured)
        self.assertFalse(Library.objects.filter(user=self.gamer, game=self.game1).exists())
        # retryable: the "already paid" guard keys on a success txn, not this failure row
        self.assertFalse(
            Transaction.objects.filter(order=order, outcome="success").exists()
        )


# ---------------------------------------------------------------------------
# FOCUS 2 + 3: the converged compensating refund. If recording fails AFTER the
# charge was captured, the cart checkout must REVERSE the (captured) charge for
# the full cart total and deliver nothing.
# ---------------------------------------------------------------------------
@override_settings(STRIPE_SECRET_KEY="sk_test_dummy")
class ConvergedCompensatingRefundTests(CombinedBase):
    @patch("backend.views.Library.objects.get_or_create",
           side_effect=Exception("db write failed mid-record"))
    @patch("backend.views.refund_payment", return_value={"outcome": "success", "refund_ref": "re_1"})
    @patch("backend.views.confirm_payment_intent",
           return_value={"outcome": "success", "payment_provider_ref": "pi_cart"})
    def test_checkout_record_failure_reverses_the_full_charge(
        self, mock_confirm, mock_refund, _mock_lib
    ):
        cart = Cart.objects.create(user=self.gamer)
        CartItem.objects.create(cart=cart, game=self.game1)   # 20.00
        CartItem.objects.create(cart=cart, game=self.game2)   # 30.00

        resp = self.client.post(
            "/api/cart/items/checkout/", {"payment_intent_id": "pi_cart"}, format="json"
        )

        self.assertEqual(resp.status_code, 500)
        # the captured charge must be reversed for the whole authorised total (50.00)
        self.assertTrue(mock_refund.called)
        args = mock_refund.call_args.args
        self.assertEqual(args[0], "pi_cart")
        self.assertEqual(Decimal(str(args[1])), Decimal("50.00"))
        # nothing delivered, nothing left half-recorded
        self.assertFalse(Library.objects.filter(user=self.gamer).exists())
        self.assertEqual(Order.objects.filter(user=self.gamer, status="completed").count(), 0)


# ---------------------------------------------------------------------------
# FOCUS 1 + 5 classics: an intent that already funded a purchase cannot be
# replayed across the pay -> checkout boundary to capture a second time.
# ---------------------------------------------------------------------------
@override_settings(STRIPE_SECRET_KEY="sk_test_dummy")
class ReplayAcrossPayAndCheckoutTests(CombinedBase):
    @patch("backend.views.cancel_payment_intent")
    @patch("backend.views.confirm_payment_intent",
           return_value={"outcome": "success", "payment_provider_ref": "pi_X"})
    def test_a_captured_intent_cannot_be_replayed_in_checkout(self, mock_confirm, mock_cancel):
        """Buy game1 with pi_X (captured), then try to reuse pi_X to check out a cart
        holding game2. The replay guard must 409 before any second settle/capture, and
        game2 must not be delivered on the already-used charge."""
        order = Order.objects.create(
            user=self.gamer, game=self.game1, amount_payable=Decimal("20.00"),
            currency="AUD", status="pending",
        )
        pay = self.client.post(
            f"/api/orders/{order.id}/pay/", {"payment_intent_id": "pi_X"}, format="json"
        )
        self.assertEqual(pay.status_code, 200)
        self.assertEqual(mock_confirm.call_count, 1)

        cart = Cart.objects.create(user=self.gamer)
        CartItem.objects.create(cart=cart, game=self.game2)

        resp = self.client.post(
            "/api/cart/items/checkout/", {"payment_intent_id": "pi_X"}, format="json"
        )

        self.assertEqual(resp.status_code, 409)
        self.assertEqual(mock_confirm.call_count, 1, "pi_X must not be settled/captured twice")
        self.assertFalse(
            Library.objects.filter(user=self.gamer, game=self.game2).exists(),
            "a second game must not be delivered on an already-used charge",
        )


# ---------------------------------------------------------------------------
# FOCUS 3: on an early reject BEFORE settlement the hold is cancelled, but a
# replayed already-settled intent must be left completely alone (not cancelled).
# ---------------------------------------------------------------------------
@override_settings(STRIPE_SECRET_KEY="sk_test_dummy")
class EarlyRejectReleaseTests(CombinedBase):
    @patch("backend.views.cancel_payment_intent")
    def test_already_owned_cancels_the_uncaptured_hold(self, mock_cancel):
        order = Order.objects.create(
            user=self.gamer, game=self.game1, amount_payable=Decimal("20.00"),
            currency="AUD", status="pending",
        )
        Library.objects.create(user=self.gamer, game=self.game1)  # acquired elsewhere

        resp = self.client.post(
            f"/api/orders/{order.id}/pay/", {"payment_intent_id": "pi_hold"}, format="json"
        )
        self.assertEqual(resp.status_code, 400)
        mock_cancel.assert_called_once_with("pi_hold", user_id=self.gamer.id)

    @patch("backend.views.cancel_payment_intent")
    def test_a_settled_intent_on_a_reject_path_is_not_cancelled(self, mock_cancel):
        """If the intent already funded a successful Transaction, an early reject on a
        second order must NOT cancel it (that would try to reverse a real purchase)."""
        paid = Order.objects.create(
            user=self.gamer, game=self.game1, amount_payable=Decimal("20.00"),
            currency="AUD", status="completed",
        )
        Transaction.objects.create(order=paid, outcome="success", payment_provider_ref="pi_live")
        # a second (stale) order for a game the user now owns, reusing the same intent
        second = Order.objects.create(
            user=self.gamer, game=self.game1, amount_payable=Decimal("20.00"),
            currency="AUD", status="pending",
        )
        Library.objects.create(user=self.gamer, game=self.game1)

        self.client.post(
            f"/api/orders/{second.id}/pay/", {"payment_intent_id": "pi_live"}, format="json"
        )
        mock_cancel.assert_not_called()
