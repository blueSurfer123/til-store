"""Tests for the Stripe reconciliation webhook.

The endpoint is unauthenticated and csrf-exempt, so the signature is the trust boundary;
it is idempotent (Stripe delivers at-least-once + retries), and its handlers must be safe
against events that race our own synchronous payment flow (never eagerly refund).
"""
import hashlib
import hmac
import json
import time
from decimal import Decimal
from io import BytesIO
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import override_settings
from PIL import Image
from rest_framework.test import APITestCase

from .models import Game, Order, StripeEvent, Transaction
from .payments import WebhookError

User = get_user_model()
URL = "/api/stripe/webhook/"


def _image():
    buf = BytesIO()
    Image.new("RGB", (10, 10), "black").save(buf, format="JPEG")
    buf.seek(0)
    return SimpleUploadedFile("c.jpg", buf.read(), content_type="image/jpeg")


def _event(event_id, type_, obj):
    return {"id": event_id, "type": type_, "data": {"object": obj}}


class StripeWebhookTests(APITestCase):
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
        self.order = Order.objects.create(
            user=self.gamer, game=self.game, amount_payable=Decimal("20.00"),
            currency="AUD", status=Order.Status.COMPLETED,
        )
        Transaction.objects.create(
            order=self.order, outcome="success", payment_provider_ref="pi_ref",
        )

    def _post(self):
        return self.client.post(
            URL, data="{}", content_type="application/json", HTTP_STRIPE_SIGNATURE="sig",
        )

    def test_a_bad_signature_is_rejected(self):
        with patch("backend.views.verify_webhook_event", side_effect=WebhookError("bad sig")):
            resp = self._post()
        self.assertEqual(resp.status_code, 400)
        self.assertEqual(StripeEvent.objects.count(), 0)

    def test_get_is_not_allowed(self):
        self.assertEqual(self.client.get(URL).status_code, 405)

    def test_full_charge_refund_marks_the_order_refunded(self):
        event = _event("evt_1", "charge.refunded", {"payment_intent": "pi_ref", "refunded": True})
        with patch("backend.views.verify_webhook_event", return_value=event):
            resp = self._post()
        self.assertEqual(resp.status_code, 200)
        self.order.refresh_from_db()
        self.assertEqual(self.order.status, Order.Status.REFUNDED)

    def test_partial_charge_refund_does_not_touch_orders(self):
        # a cart shares one intent; refunding one game is a PARTIAL refund (refunded=false)
        # and must not mark every order on that intent refunded
        event = _event(
            "evt_partial", "charge.refunded",
            {"payment_intent": "pi_ref", "refunded": False, "amount_refunded": 500},
        )
        with patch("backend.views.verify_webhook_event", return_value=event):
            resp = self._post()
        self.assertEqual(resp.status_code, 200)
        self.order.refresh_from_db()
        self.assertEqual(self.order.status, Order.Status.COMPLETED)   # untouched

    def test_a_handler_failure_rolls_back_the_event_so_stripe_retries(self):
        event = _event("evt_fail", "charge.refunded", {"payment_intent": "pi_ref", "refunded": True})
        with patch("backend.views.verify_webhook_event", return_value=event), \
             patch("backend.views._reconcile_charge_refunded", side_effect=RuntimeError("boom")):
            resp = self._post()
        self.assertEqual(resp.status_code, 500)
        # the event row was rolled back with the handler, so a redelivery can reprocess it
        self.assertEqual(StripeEvent.objects.filter(event_id="evt_fail").count(), 0)

    def test_events_are_idempotent(self):
        event = _event("evt_dup", "charge.refunded", {"payment_intent": "pi_ref", "refunded": True})
        with patch("backend.views.verify_webhook_event", return_value=event):
            self.assertEqual(self._post().status_code, 200)
            self.assertEqual(self._post().status_code, 200)   # redelivery
        self.assertEqual(StripeEvent.objects.filter(event_id="evt_dup").count(), 1)

    def test_payment_succeeded_for_a_recorded_order_is_a_noop(self):
        event = _event("evt_ps", "payment_intent.succeeded", {"id": "pi_ref"})
        with patch("backend.views.verify_webhook_event", return_value=event):
            resp = self._post()
        self.assertEqual(resp.status_code, 200)
        self.order.refresh_from_db()
        self.assertEqual(self.order.status, Order.Status.COMPLETED)   # untouched

    @patch("backend.views.refund_payment")
    def test_payment_succeeded_without_a_record_does_not_refund(self, mock_refund):
        # race-safe: an intent with no recorded order may still be in flight; the webhook
        # must NOT reverse it (that would refund a good payment). It acks and flags only.
        event = _event("evt_orphan", "payment_intent.succeeded", {"id": "pi_unknown"})
        with patch("backend.views.verify_webhook_event", return_value=event):
            resp = self._post()
        self.assertEqual(resp.status_code, 200)
        mock_refund.assert_not_called()

    def test_an_unhandled_event_type_is_acknowledged(self):
        event = _event("evt_other", "customer.created", {"id": "cus_1"})
        with patch("backend.views.verify_webhook_event", return_value=event):
            resp = self._post()
        self.assertEqual(resp.status_code, 200)


_SECRET = "whsec_test_signing_secret"


@override_settings(STRIPE_WEBHOOK_SECRET=_SECRET)
class StripeWebhookRealSignatureTests(StripeWebhookTests):
    """Drive the endpoint with a genuinely signed payload and NO patching of
    verify_webhook_event. The mocked tests above return a plain dict, which hid that
    construct_event returns a stripe.Event whose objects aren't dicts (stripe>=16) - so
    charge.get(...) raised AttributeError and every real webhook 500'd. These sign the body
    the way Stripe does and exercise the real verify -> to_dict -> handler path."""

    def _signed_post(self, event):
        body = json.dumps(event).encode()
        ts = int(time.time())
        sig = hmac.new(_SECRET.encode(), f"{ts}.".encode() + body, hashlib.sha256).hexdigest()
        return self.client.post(
            URL, data=body, content_type="application/json",
            HTTP_STRIPE_SIGNATURE=f"t={ts},v1={sig}",
        )

    def test_a_genuinely_signed_full_refund_is_processed(self):
        event = _event("evt_signed", "charge.refunded", {"payment_intent": "pi_ref", "refunded": True})
        resp = self._signed_post(event)
        self.assertEqual(resp.status_code, 200)
        self.order.refresh_from_db()
        self.assertEqual(self.order.status, Order.Status.REFUNDED)

    def test_a_forged_signature_is_rejected(self):
        body = json.dumps(_event("evt_forged", "charge.refunded", {"payment_intent": "pi_ref"})).encode()
        resp = self.client.post(
            URL, data=body, content_type="application/json",
            HTTP_STRIPE_SIGNATURE="t=1,v1=deadbeef",   # not signed with the secret
        )
        self.assertEqual(resp.status_code, 400)
        self.order.refresh_from_db()
        self.assertEqual(self.order.status, Order.Status.COMPLETED)

    def test_a_signed_replay_is_idempotent(self):
        event = _event("evt_signed_dup", "charge.refunded", {"payment_intent": "pi_ref", "refunded": True})
        self.assertEqual(self._signed_post(event).status_code, 200)
        self.assertEqual(self._signed_post(event).status_code, 200)   # redelivery
        self.assertEqual(StripeEvent.objects.filter(event_id="evt_signed_dup").count(), 1)

    def test_a_signed_payment_succeeded_for_a_recorded_order_is_a_noop(self):
        event = _event("evt_signed_ps", "payment_intent.succeeded", {"id": "pi_ref"})
        resp = self._signed_post(event)
        self.assertEqual(resp.status_code, 200)
        self.order.refresh_from_db()
        self.assertEqual(self.order.status, Order.Status.COMPLETED)
