"""Tests for live notifications: notifications.py, the hooks that call it, and
the WebSocket consumer (consumers.py) reached through the real ASGI app."""
from unittest import mock

from asgiref.sync import async_to_sync
from channels.db import database_sync_to_async
from channels.layers import get_channel_layer
from channels.testing import WebsocketCommunicator
from django.conf import settings
from django.contrib.auth.models import Group
from django.db import transaction
from django.test import TestCase, TransactionTestCase, override_settings
from django.urls import reverse
from rest_framework.test import APITestCase

from til_project.asgi import application

from . import notifications
from .models import (
    Cart, CartItem, Game, Library, Notification, Order, RefundRequest, Transaction, User,
)
from .permissions import ADMIN_GROUP

PASSWORD = "StrongPass123!"
SOCKET_PATH = "/ws/notifications/"
SAME_ORIGIN = (b"origin", b"http://127.0.0.1:8000")


def make_user(username, role=User.Role.GAMER, **extra):
    return User.objects.create_user(
        username=username, email=f"{username}@example.test", display_name=username.title(),
        role=role, password=PASSWORD, **extra,
    )


def make_game(developer, title, price="12.50", published=True):
    return Game.objects.create(
        developer=developer, title=title, description="A game.", price=price,
        cover_image="cover_images/x.png", game_file="game_files/x.zip", is_published=published,
    )


class FlushChannelLayerMixin:
    """The in-memory channel layer lives for the whole test run, so empty it per test."""

    def setUp(self):
        super().setUp()
        self.layer = get_channel_layer()
        async_to_sync(self.layer.flush)()


class NotifyTests(FlushChannelLayerMixin, TestCase):
    def setUp(self):
        super().setUp()
        self.user = make_user("gamer")
        self.other = make_user("other")

    def listen(self, user):
        channel = async_to_sync(self.layer.new_channel)()
        async_to_sync(self.layer.group_add)(notifications.user_group(user.id), channel)
        return channel

    def test_saves_then_pushes_once_committed(self):
        channel = self.listen(self.user)
        with self.captureOnCommitCallbacks(execute=True):
            notifications.notify(self.user, Notification.Kind.GAME_SOLD, "Hello", "/library/")

        saved = Notification.objects.get()
        self.assertEqual((saved.recipient, saved.message, saved.link, saved.is_read),
                         (self.user, "Hello", "/library/", False))
        message = async_to_sync(self.layer.receive)(channel)
        self.assertEqual(message["type"], "notification.new")
        self.assertEqual(message["notification"]["id"], saved.id)
        self.assertEqual(message["unread"], 1)

    def test_nothing_is_saved_or_pushed_if_the_action_is_rolled_back(self):
        with self.captureOnCommitCallbacks() as callbacks:
            try:
                with transaction.atomic():
                    notifications.notify(self.user, Notification.Kind.GAME_SOLD, "Hello")
                    raise RuntimeError("the action failed")
            except RuntimeError:
                pass
        self.assertEqual(callbacks, [])
        self.assertFalse(Notification.objects.exists())

    def test_a_failed_push_cannot_break_the_request(self):
        # robust=True makes Django log a failing on_commit callback instead of raising it.
        with mock.patch.object(notifications.transaction, "on_commit") as on_commit:
            notifications.notify(self.user, Notification.Kind.GAME_SOLD, "Hello")
        self.assertTrue(on_commit.call_args.kwargs["robust"])

    def test_notify_admins_reaches_active_admins_only(self):
        group = Group.objects.create(name=ADMIN_GROUP)
        admin = make_user("admin1")
        retired = make_user("admin2", is_active=False)
        group.user_set.add(admin, retired)
        notifications.notify_admins(Notification.Kind.REFUND_REQUESTED, "New request")
        self.assertEqual(list(Notification.objects.values_list("recipient__username", flat=True)), ["admin1"])

    def test_reading_and_marking(self):
        first = notifications.notify(self.user, Notification.Kind.GAME_SOLD, "First")
        second = notifications.notify(self.user, Notification.Kind.GAME_SOLD, "Second")
        theirs = notifications.notify(self.other, Notification.Kind.GAME_SOLD, "Theirs")

        self.assertEqual([n["message"] for n in notifications.recent(self.user.id)], ["Second", "First"])
        self.assertEqual(notifications.unread_count(self.user.id), 2)

        notifications.mark_read(self.user.id, first.id)
        notifications.mark_read(self.user.id, theirs.id)  # not theirs to mark
        self.assertEqual(notifications.unread_count(self.user.id), 1)
        theirs.refresh_from_db()
        self.assertFalse(theirs.is_read)

        notifications.mark_all_read(self.user.id)
        self.assertEqual(notifications.unread_count(self.user.id), 0)
        self.assertEqual(notifications.unread_count(self.other.id), 1)
        second.refresh_from_db()
        self.assertTrue(second.is_read)

    def test_recent_is_capped(self):
        for number in range(notifications.RECENT_LIMIT + 5):
            notifications.notify(self.user, Notification.Kind.GAME_SOLD, f"N{number}")
        self.assertEqual(len(notifications.recent(self.user.id)), notifications.RECENT_LIMIT)


@override_settings(STRIPE_SECRET_KEY="")   # mock payment path regardless of a key in .env
class HookTests(APITestCase):
    """Each action sends the right notification to the right person."""

    @classmethod
    def setUpTestData(cls):
        group = Group.objects.create(name=ADMIN_GROUP)
        cls.admin = make_user("admin1")
        cls.admin.groups.add(group)
        cls.gamer = make_user("gamer")
        cls.developer = make_user("dev", role=User.Role.DEVELOPER)
        cls.game = make_game(cls.developer, "Star Runner")
        cls.order = Order.objects.create(
            user=cls.gamer, game=cls.game, amount_payable="12.50", status=Order.Status.COMPLETED,
        )
        Transaction.objects.create(order=cls.order, outcome="success", payment_provider_ref="pi_test")
        Library.objects.create(user=cls.gamer, game=cls.game)
        cls.refund = RefundRequest.objects.create(order=cls.order, reason="Crashes on launch")

    def messages_for(self, user, kind=None):
        found = Notification.objects.filter(recipient=user)
        if kind:
            found = found.filter(kind=kind)
        return list(found.values_list("message", flat=True))

    def admin_post(self, name, pk, reason=""):
        self.client.force_authenticate(self.admin)
        return self.client.post(reverse(name, args=[pk]), {"reason": reason}, format="json")

    # Refunds (admin panel)

    @mock.patch("backend.admin_panel.refund_payment", return_value={"outcome": "success", "refund_ref": "re"})
    def test_approving_a_refund_tells_the_gamer_and_the_developer(self, _refund):
        self.assertEqual(self.admin_post("api-admin-refund-approve", self.refund.pk, "Sorry about that").status_code, 200)
        self.assertEqual(self.messages_for(self.gamer, Notification.Kind.REFUND_APPROVED), [
            "Your refund for Star Runner was approved. AUD 12.50 is on its way back. "
            "Note from the admin: Sorry about that",
        ])
        self.assertEqual(self.messages_for(self.developer, Notification.Kind.PURCHASE_REFUNDED), [
            "A purchase of Star Runner was refunded (AUD 12.50).",
        ])

    @mock.patch("backend.admin_panel.refund_payment", return_value={"outcome": "failure", "refund_ref": ""})
    def test_a_failed_refund_sends_nothing(self, _refund):
        self.assertEqual(self.admin_post("api-admin-refund-approve", self.refund.pk).status_code, 502)
        self.assertFalse(Notification.objects.exists())

    def test_rejecting_shares_the_reason(self):
        self.admin_post("api-admin-refund-reject", self.refund.pk, "Played for 40 hours")
        self.assertEqual(self.messages_for(self.gamer), [
            "Your refund request for Star Runner was rejected: Played for 40 hours",
        ])

    def test_rejecting_without_a_reason(self):
        self.admin_post("api-admin-refund-reject", self.refund.pk)
        self.assertEqual(self.messages_for(self.gamer), ["Your refund request for Star Runner was rejected."])

    # Games (admin panel)

    def test_take_down_and_restore_tell_the_developer(self):
        self.admin_post("api-admin-game-take-down", self.game.pk, "Stolen artwork")
        self.admin_post("api-admin-game-restore", self.game.pk)
        self.assertEqual(self.messages_for(self.developer), [
            "Star Runner was restored. You can publish it again.",
            "An admin took down Star Runner: Stolen artwork. You can't republish it until it's restored.",
        ])

    def test_deactivating_an_account_sends_nothing(self):
        self.admin_post("api-admin-user-deactivate", self.gamer.pk, "Spam")
        self.assertFalse(Notification.objects.exists())

    # Purchases (orders and cart)

    @mock.patch("backend.views.process_payment", return_value={"outcome": "success", "payment_provider_ref": "pi_new"})
    def test_buy_now_tells_the_buyer_and_the_developer(self, _pay):
        buyer = make_user("buyer")
        game = make_game(self.developer, "Moon Garden", price="9.99")
        self.client.force_authenticate(buyer)
        order_id = self.client.post("/api/orders/", {"game": game.id}).json()["id"]
        self.assertEqual(self.client.post(f"/api/orders/{order_id}/pay/").status_code, 200)

        self.assertEqual(self.messages_for(buyer), ["Moon Garden is now in your library."])
        self.assertEqual(self.messages_for(self.developer, Notification.Kind.GAME_SOLD), [
            "Moon Garden was just bought (AUD 9.99).",
        ])

    @mock.patch("backend.views.process_payment", return_value={"outcome": "failure", "payment_provider_ref": "pi_new"})
    def test_a_failed_payment_sends_nothing(self, _pay):
        buyer = make_user("buyer")
        game = make_game(self.developer, "Moon Garden", price="9.99")
        self.client.force_authenticate(buyer)
        order_id = self.client.post("/api/orders/", {"game": game.id}).json()["id"]
        self.client.post(f"/api/orders/{order_id}/pay/")
        self.assertFalse(Notification.objects.exists())

    @mock.patch("backend.views.process_payment", return_value={"outcome": "success", "payment_provider_ref": "pi_cart"})
    def test_checkout_sends_one_message_to_the_buyer_and_one_per_game_sold(self, _pay):
        buyer = make_user("buyer")
        other_developer = make_user("dev2", role=User.Role.DEVELOPER)
        first = make_game(self.developer, "Moon Garden", price="9.99")
        second = make_game(other_developer, "Tide Pool", price="5.00")
        cart = Cart.objects.create(user=buyer)
        CartItem.objects.create(cart=cart, game=first)
        CartItem.objects.create(cart=cart, game=second)

        self.client.force_authenticate(buyer)
        self.assertEqual(self.client.post("/api/cart/items/checkout/").status_code, 201)

        [message] = self.messages_for(buyer)
        self.assertTrue(message.startswith("2 games added to your library: "))
        self.assertIn("Moon Garden", message)
        self.assertIn("Tide Pool", message)
        self.assertEqual(self.messages_for(self.developer, Notification.Kind.GAME_SOLD), [
            "Moon Garden was just bought (AUD 9.99).",
        ])
        self.assertEqual(self.messages_for(other_developer), ["Tide Pool was just bought (AUD 5.00)."])

    # Refund requests (gamers)

    def test_a_refund_request_tells_every_admin(self):
        buyer = make_user("buyer")
        order = Order.objects.create(
            user=buyer, game=self.game, amount_payable="12.50", status=Order.Status.COMPLETED,
        )
        self.client.force_authenticate(buyer)
        response = self.client.post(f"/api/orders/{order.id}/refund/", {"reason": "Wrong game"}, format="json")
        self.assertEqual(response.status_code, 201)

        self.assertEqual(self.messages_for(self.admin), [
            "@buyer requested a refund for Star Runner (AUD 12.50): \u201cWrong game\u201d",
        ])
        self.assertEqual(self.messages_for(self.developer), [])
        self.assertEqual(Notification.objects.get().link, reverse("admin-panel"))


class BellTemplateTests(TestCase):
    def test_signed_in_pages_have_the_bell_and_its_script(self):
        self.client.force_login(make_user("gamer"))
        page = self.client.get(reverse("home"))
        self.assertContains(page, 'id="notifications"')
        self.assertContains(page, 'data-socket-path="/ws/notifications/"')
        self.assertContains(page, "backend/js/notifications.js")

    def test_signed_out_pages_do_not(self):
        page = self.client.get(reverse("home"))
        self.assertNotContains(page, 'id="notifications"')
        self.assertNotContains(page, "notifications.js")


class ConsumerTests(FlushChannelLayerMixin, TransactionTestCase):
    """The WebSocket itself, through the same ASGI app runserver uses.

    TransactionTestCase because Channels closes database connections between
    queries, which would break the single transaction a normal TestCase uses
    (on Postgres). Here every save commits for real, so on_commit pushes run
    straight away, just like on the live site.
    """

    def setUp(self):
        super().setUp()
        self.user = make_user("gamer")
        self.other = make_user("other")
        self.mine = notifications.notify(self.user, Notification.Kind.GAME_SOLD, "Earlier news")
        self.theirs = notifications.notify(self.other, Notification.Kind.GAME_SOLD, "Not yours")
        self.client.force_login(self.user)
        self.cookie = f"{settings.SESSION_COOKIE_NAME}={self.client.cookies[settings.SESSION_COOKIE_NAME].value}"

    def communicator(self, cookie=None, origin=SAME_ORIGIN):
        headers = [origin] if origin else []
        if cookie:
            headers.append((b"cookie", cookie.encode()))
        return WebsocketCommunicator(application, SOCKET_PATH, headers=headers)

    async def connected(self):
        socket = self.communicator(self.cookie)
        connected, _ = await socket.connect()
        self.assertTrue(connected)
        return socket

    def notify_committed(self, user, message):
        notifications.notify(user, Notification.Kind.GAME_SOLD, message)

    async def test_signed_out_visitors_are_refused(self):
        connected, _ = await self.communicator().connect()
        self.assertFalse(connected)

    async def test_other_websites_are_refused(self):
        socket = self.communicator(self.cookie, origin=(b"origin", b"http://evil.example"))
        connected, _ = await socket.connect()
        self.assertFalse(connected)

    async def test_deactivated_users_are_refused(self):
        await database_sync_to_async(User.objects.filter(pk=self.user.pk).update)(is_active=False)
        connected, _ = await self.communicator(self.cookie).connect()
        self.assertFalse(connected)

    async def test_connecting_sends_your_unread_count_and_recent_notifications(self):
        socket = await self.connected()
        snapshot = await socket.receive_json_from()
        self.assertEqual(snapshot["type"], "snapshot")
        self.assertEqual(snapshot["unread"], 1)
        self.assertEqual([n["message"] for n in snapshot["notifications"]], ["Earlier news"])
        await socket.disconnect()

    async def test_new_notifications_arrive_live(self):
        socket = await self.connected()
        await socket.receive_json_from()  # snapshot
        await database_sync_to_async(self.notify_committed)(self.user, "Just happened")

        pushed = await socket.receive_json_from()
        self.assertEqual(pushed["type"], "notification")
        self.assertEqual(pushed["notification"]["message"], "Just happened")
        self.assertEqual(pushed["unread"], 2)
        await socket.disconnect()

    async def test_other_peoples_notifications_never_arrive(self):
        socket = await self.connected()
        await socket.receive_json_from()
        await database_sync_to_async(self.notify_committed)(self.other, "Private")
        self.assertTrue(await socket.receive_nothing())
        await socket.disconnect()

    async def test_mark_read_and_mark_all_read(self):
        socket = await self.connected()
        await socket.receive_json_from()

        await socket.send_json_to({"type": "mark_read", "id": self.theirs.id})  # ignored: not theirs
        self.assertEqual(await socket.receive_json_from(), {"type": "unread", "unread": 1})
        await socket.send_json_to({"type": "mark_read", "id": self.mine.id})
        self.assertEqual(await socket.receive_json_from(), {"type": "unread", "unread": 0})

        await database_sync_to_async(self.notify_committed)(self.user, "Another")
        await socket.receive_json_from()
        await socket.send_json_to({"type": "mark_all_read"})
        self.assertEqual(await socket.receive_json_from(), {"type": "unread", "unread": 0})

        theirs_read = await database_sync_to_async(
            lambda: Notification.objects.get(pk=self.theirs.pk).is_read
        )()
        self.assertFalse(theirs_read)
        await socket.disconnect()

    async def test_bad_messages_get_an_error(self):
        socket = await self.connected()
        await socket.receive_json_from()
        for message in ({"type": "mark_read", "id": "1"}, {"type": "delete_everything"}, ["not", "an", "object"]):
            with self.subTest(message=message):
                await socket.send_json_to(message)
                reply = await socket.receive_json_from()
                self.assertEqual(reply["type"], "error")
        await socket.disconnect()


class ProductionSettingsTests(TestCase):
    """The channel layer and proxy settings production depends on (checked in a fresh process)."""

    PRODUCTION = {
        "DJANGO_DEBUG": "False", "DJANGO_SECRET_KEY": "test-secret", "STRIPE_SECRET_KEY": "sk_test_x",
        "DB_PASSWORD": "not-the-default", "EMAIL_HOST_USER": "store@example.test",
        "EMAIL_HOST_PASSWORD": "app-password", "REDIS_URL": "", "DJANGO_BEHIND_HTTPS_PROXY": "",
    }

    def run_settings(self, code, **env):
        import os
        import subprocess
        import sys

        return subprocess.run(
            [sys.executable, "-c", "import til_project.settings as s; " + code],
            cwd=settings.BASE_DIR, env={**os.environ, **self.PRODUCTION, **env},
            capture_output=True, text=True,
        )

    def test_production_refuses_to_start_without_redis(self):
        result = self.run_settings("pass")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("REDIS_URL is not set", result.stderr)

    def test_redis_url_switches_to_the_redis_channel_layer(self):
        result = self.run_settings(
            "print(s.CHANNEL_LAYERS['default']['BACKEND'], s.CHANNEL_LAYERS['default']['CONFIG']['hosts'])",
            REDIS_URL="redis://127.0.0.1:6379/0",
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("channels_redis.core.RedisChannelLayer ['redis://127.0.0.1:6379/0']", result.stdout)

    def test_local_development_keeps_the_in_memory_layer(self):
        result = self.run_settings("print(s.CHANNEL_LAYERS['default']['BACKEND'])", DJANGO_DEBUG="True")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("InMemoryChannelLayer", result.stdout)

    def test_proxy_header_is_only_trusted_when_turned_on(self):
        code = "print(getattr(s, 'SECURE_PROXY_SSL_HEADER', None))"
        redis = "redis://127.0.0.1:6379/0"
        self.assertIn("None", self.run_settings(code, REDIS_URL=redis).stdout)
        self.assertIn(
            "('HTTP_X_FORWARDED_PROTO', 'https')",
            self.run_settings(code, REDIS_URL=redis, DJANGO_BEHIND_HTTPS_PROXY="True").stdout,
        )

    # DB_PASSWORD and email (A3 security requirements 2 and 7)

    REDIS = {"REDIS_URL": "redis://127.0.0.1:6379/0", "DB_ENGINE": "postgresql"}

    def test_production_refuses_a_missing_or_default_db_password(self):
        for password in ("", "til_dev_password"):
            with self.subTest(password=password or "(unset)"):
                result = self.run_settings("pass", DB_PASSWORD=password, **self.REDIS)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("DB_PASSWORD is not set", result.stderr)

    def test_production_accepts_a_real_db_password(self):
        result = self.run_settings("print(s.DATABASES['default']['PASSWORD'])", **self.REDIS)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("not-the-default", result.stdout)

    def test_local_development_keeps_the_dev_db_password(self):
        result = self.run_settings(
            "print(s.DATABASES['default']['PASSWORD'])", DJANGO_DEBUG="True", DB_PASSWORD="", **self.REDIS,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("til_dev_password", result.stdout)

    def test_production_refuses_to_print_login_codes_to_the_log(self):
        result = self.run_settings("pass", EMAIL_HOST_USER="", EMAIL_HOST_PASSWORD="", EMAIL_BACKEND="", **self.REDIS)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Email is not configured", result.stderr)

    def test_production_email_uses_smtp_or_an_explicit_backend(self):
        smtp = self.run_settings("print(s.EMAIL_BACKEND)", EMAIL_BACKEND="", **self.REDIS)
        self.assertIn("smtp.EmailBackend", smtp.stdout)
        chosen = self.run_settings(
            "print(s.EMAIL_BACKEND)", EMAIL_HOST_USER="", EMAIL_HOST_PASSWORD="",
            EMAIL_BACKEND="django.core.mail.backends.console.EmailBackend", **self.REDIS,
        )
        self.assertEqual(chosen.returncode, 0, chosen.stderr)
        self.assertIn("console.EmailBackend", chosen.stdout)
