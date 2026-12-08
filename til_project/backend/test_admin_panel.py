import shutil
import tempfile
from decimal import Decimal
from io import StringIO
from unittest import mock

from django.contrib.auth.models import AnonymousUser, Group
from django.contrib.auth.password_validation import validate_password
from django.core.management import CommandError, call_command
from django.test import TestCase, override_settings
from django.urls import reverse
from rest_framework.test import APITestCase

from .models import AdminAction, Game, GameTakedown, Library, Order, RefundRequest, Transaction, User
from .permissions import ADMIN_GROUP, is_admin


def make_user(username, role=User.Role.GAMER, **extra):
    return User.objects.create_user(
        username=username,
        email=f"{username}@example.test",
        display_name=username.title(),
        role=role,
        password="StrongPass123!",
        **extra,
    )


class AdminPanelFixtureMixin:
    """One pending refund for a purchased game, plus the accounts below."""

    @classmethod
    def setUpTestData(cls):
        cls.group = Group.objects.create(name=ADMIN_GROUP)
        cls.admin = make_user("admin1")
        cls.admin.groups.add(cls.group)
        cls.other_admin = make_user("admin2")
        cls.other_admin.groups.add(cls.group)
        cls.gamer = make_user("gamer")
        cls.developer = make_user("dev", role=User.Role.DEVELOPER)
        cls.superuser = User.objects.create_superuser(
            username="root", email="root@example.test", password="StrongPass123!",
            display_name="Root",
        )
        cls.game = Game.objects.create(
            developer=cls.developer, title="Star Runner", description="Space racing.",
            price="12.50", cover_image="cover_images/x.png", game_file="game_files/x.zip",
            is_published=True,
        )
        cls.order = Order.objects.create(
            user=cls.gamer, game=cls.game, amount_payable="12.50",
            status=Order.Status.COMPLETED,
        )
        Transaction.objects.create(order=cls.order, outcome="success", payment_provider_ref="pi_test_123")
        Library.objects.create(user=cls.gamer, game=cls.game)
        cls.refund = RefundRequest.objects.create(order=cls.order, reason="Crashes on launch")


class PermissionHelperTests(AdminPanelFixtureMixin, TestCase):
    def test_group_member_is_admin(self):
        self.assertTrue(is_admin(self.admin))

    def test_others_are_not_admins(self):
        for user in (self.gamer, self.developer, self.superuser, AnonymousUser()):
            with self.subTest(user=user):
                self.assertFalse(is_admin(user))

    def test_deactivated_member_is_not_admin(self):
        self.admin.is_active = False
        self.assertFalse(is_admin(self.admin))


class PanelPageTests(AdminPanelFixtureMixin, TestCase):
    url = reverse("admin-panel")

    def test_anonymous_is_sent_to_login(self):
        response = self.client.get(self.url)
        self.assertRedirects(response, f"{reverse('login')}?next={self.url}")

    def test_non_admins_are_forbidden(self):
        for user in (self.gamer, self.developer):
            with self.subTest(user=user.username):
                self.client.force_login(user)
                self.assertEqual(self.client.get(self.url).status_code, 403)

    def test_admin_sees_panel_with_endpoints(self):
        self.client.force_login(self.admin)
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'id="admin-panel"')
        self.assertContains(response, reverse("api-admin-refunds"))
        self.assertContains(response, "backend/js/admin_panel.js")

    def test_nav_link_only_for_admins(self):
        self.client.force_login(self.admin)
        self.assertContains(self.client.get(reverse("home")), self.url)
        self.client.force_login(self.gamer)
        self.assertNotContains(self.client.get(reverse("home")), self.url)


class ApiPermissionTests(AdminPanelFixtureMixin, APITestCase):
    def endpoints(self):
        return [
            ("get", reverse("api-admin-summary")),
            ("get", reverse("api-admin-refunds")),
            ("get", reverse("api-admin-games")),
            ("get", reverse("api-admin-users")),
            ("get", reverse("api-admin-activity")),
            ("post", reverse("api-admin-refund-approve", args=[self.refund.pk])),
            ("post", reverse("api-admin-refund-reject", args=[self.refund.pk])),
            ("post", reverse("api-admin-game-take-down", args=[self.game.pk])),
            ("post", reverse("api-admin-game-restore", args=[self.game.pk])),
            ("post", reverse("api-admin-user-deactivate", args=[self.gamer.pk])),
            ("post", reverse("api-admin-user-reactivate", args=[self.gamer.pk])),
        ]

    def test_anonymous_and_non_admins_are_rejected(self):
        for user in (None, self.gamer, self.developer, self.superuser):
            if user:
                self.client.force_authenticate(user)
            for method, url in self.endpoints():
                with self.subTest(user=getattr(user, "username", "anonymous"), url=url):
                    self.assertEqual(getattr(self.client, method)(url).status_code, 403)
        # Nothing was changed by the rejected requests.
        self.refund.refresh_from_db()
        self.assertEqual(self.refund.status, RefundRequest.Status.REQUESTED)
        self.assertFalse(AdminAction.objects.exists())


class AdminApiTestCase(AdminPanelFixtureMixin, APITestCase):
    def setUp(self):
        self.client.force_authenticate(self.admin)


class SummaryAndActivityTests(AdminApiTestCase):
    def test_summary_counts(self):
        self.gamer.is_active = False
        self.gamer.save()
        data = self.client.get(reverse("api-admin-summary")).json()
        self.assertEqual(data["pending_refunds"], 1)
        self.assertEqual(data["published_games"], 1)
        self.assertEqual(data["taken_down_games"], 0)
        self.assertEqual(data["deactivated_users"], 1)
        self.assertEqual(data["active_users"], User.objects.filter(is_active=True).count())

    def test_activity_lists_newest_first(self):
        self.client.post(reverse("api-admin-game-take-down", args=[self.game.pk]))
        self.client.post(
            reverse("api-admin-refund-reject", args=[self.refund.pk]), {"reason": "Played 40 hours"}
        )
        data = self.client.get(reverse("api-admin-activity")).json()
        self.assertEqual([entry["action"] for entry in data], ["reject_refund", "take_down_game"])
        self.assertEqual(data[0]["admin"], "admin1")
        self.assertEqual(data[0]["reason"], "Played 40 hours")

    def test_activity_survives_deleted_admin(self):
        AdminAction.objects.create(
            admin=None, action=AdminAction.Action.TAKE_DOWN_GAME, target_label="Old game",
        )
        data = self.client.get(reverse("api-admin-activity")).json()
        self.assertEqual(data[0]["admin"], "Deleted account")
        self.assertEqual(str(AdminAction.objects.get()), "Took down game: Old game")


class RefundTests(AdminApiTestCase):
    def approve(self, **data):
        return self.client.post(
            reverse("api-admin-refund-approve", args=[self.refund.pk]), data, format="json"
        )

    def reject(self, **data):
        return self.client.post(
            reverse("api-admin-refund-reject", args=[self.refund.pk]), data, format="json"
        )

    def test_list_defaults_to_waiting_requests(self):
        RefundRequest.objects.create(
            order=Order.objects.create(user=self.developer, game=self.game, amount_payable="1.00"),
            status=RefundRequest.Status.REJECTED,
        )
        data = self.client.get(reverse("api-admin-refunds")).json()
        self.assertEqual([r["id"] for r in data], [self.refund.pk])
        self.assertEqual(data[0]["gamer"], "gamer")
        self.assertEqual(data[0]["game_title"], "Star Runner")
        self.assertEqual(data[0]["amount"], "12.50")
        self.assertEqual(data[0]["gamer_reason"], "Crashes on launch")

    def test_list_all_and_filtered(self):
        url = reverse("api-admin-refunds")
        self.assertEqual(len(self.client.get(url, {"status": "all"}).json()), 1)
        self.assertEqual(self.client.get(url, {"status": "completed"}).json(), [])

    def test_unknown_status_filter_is_rejected(self):
        response = self.client.get(reverse("api-admin-refunds"), {"status": "lost"})
        self.assertEqual(response.status_code, 400)

    def test_approve_refunds_payment_removes_access_and_logs(self):
        with mock.patch(
            "backend.admin_panel.refund_payment",
            return_value={"outcome": "success", "refund_ref": "re_1"},
        ) as refund_payment:
            response = self.approve(reason="Bought by mistake")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["status"], "completed")
        refund_payment.assert_called_once_with(
            "pi_test_123", Decimal("12.50"), "AUD", idempotency_key=f"til-refund-{self.refund.pk}",
        )
        self.refund.refresh_from_db()
        self.assertEqual(self.refund.status, RefundRequest.Status.COMPLETED)
        self.assertIsNotNone(self.refund.resolved_at)
        self.order.refresh_from_db()
        self.assertEqual(self.order.status, Order.Status.REFUNDED)
        self.assertFalse(Library.objects.filter(user=self.gamer, game=self.game).exists())
        entry = AdminAction.objects.get()
        self.assertEqual(entry.admin, self.admin)
        self.assertEqual(entry.action, AdminAction.Action.APPROVE_REFUND)
        self.assertEqual(entry.reason, "Bought by mistake")
        self.assertIn("Star Runner", entry.target_label)

    def test_failed_payment_refund_changes_nothing(self):
        with mock.patch(
            "backend.admin_panel.refund_payment",
            return_value={"outcome": "failure", "refund_ref": ""},
        ):
            response = self.approve()
        self.assertEqual(response.status_code, 502)
        self.refund.refresh_from_db()
        self.assertEqual(self.refund.status, RefundRequest.Status.REQUESTED)
        self.order.refresh_from_db()
        self.assertEqual(self.order.status, Order.Status.COMPLETED)
        self.assertTrue(Library.objects.filter(user=self.gamer, game=self.game).exists())
        self.assertFalse(AdminAction.objects.exists())

    def test_reject_keeps_library_access(self):
        response = self.reject()
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["status"], "rejected")
        self.assertTrue(Library.objects.filter(user=self.gamer, game=self.game).exists())

    def test_cannot_process_a_refund_twice(self):
        with mock.patch(
            "backend.admin_panel.refund_payment",
            return_value={"outcome": "success", "refund_ref": "re_1"},
        ) as refund_payment:
            self.approve()
            responses = (self.approve(), self.reject())
        for response in responses:
            with self.subTest():
                self.assertEqual(response.status_code, 409)
                self.assertIn("already been completed", response.json()["detail"])
        self.assertEqual(AdminAction.objects.count(), 1)
        refund_payment.assert_called_once()

    def test_missing_refund_returns_404(self):
        url = reverse("api-admin-refund-approve", args=[9999])
        self.assertEqual(self.client.post(url).status_code, 404)

    def test_overlong_reason_is_rejected(self):
        response = self.approve(reason="x" * 501)
        self.assertEqual(response.status_code, 400)
        self.refund.refresh_from_db()
        self.assertEqual(self.refund.status, RefundRequest.Status.REQUESTED)


class GameAdminTests(AdminApiTestCase):
    def test_list_includes_drafts_and_supports_search(self):
        Game.objects.create(
            developer=self.developer, title="Moon Garden", description="Calm.", price="0",
            cover_image="c.png", game_file="g.zip",
        )
        url = reverse("api-admin-games")
        self.assertEqual(len(self.client.get(url).json()), 2)
        data = self.client.get(url, {"search": "star"}).json()
        self.assertEqual([g["title"] for g in data], ["Star Runner"])
        self.assertEqual(len(self.client.get(url, {"search": "Dev"}).json()), 2)

    def test_list_never_exposes_game_files(self):
        data = self.client.get(reverse("api-admin-games")).json()
        self.assertNotIn("game_file", data[0])

    def take_down(self, **data):
        return self.client.post(
            reverse("api-admin-game-take-down", args=[self.game.pk]), data, format="json"
        )

    def restore(self):
        return self.client.post(reverse("api-admin-game-restore", args=[self.game.pk]))

    def test_take_down_game(self):
        response = self.take_down(reason="Stolen artwork")
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.json()["taken_down"])
        self.assertEqual(response.json()["takedown_reason"], "Stolen artwork")
        self.game.refresh_from_db()
        self.assertFalse(self.game.is_published)
        self.assertEqual(GameTakedown.objects.get().admin, self.admin)
        self.assertEqual(AdminAction.objects.get().action, AdminAction.Action.TAKE_DOWN_GAME)
        # Owners keep the game they paid for.
        self.assertTrue(Library.objects.filter(game=self.game).exists())

    def test_can_take_down_a_draft(self):
        Game.objects.filter(pk=self.game.pk).update(is_published=False)
        self.assertEqual(self.take_down().status_code, 200)
        self.assertTrue(GameTakedown.objects.filter(game=self.game).exists())

    def test_taking_down_twice_conflicts(self):
        self.take_down()
        self.assertEqual(self.take_down().status_code, 409)

    def test_restore_lifts_takedown_but_keeps_game_unpublished(self):
        self.take_down()
        response = self.restore()
        self.assertEqual(response.status_code, 200)
        self.assertFalse(response.json()["taken_down"])
        self.assertFalse(GameTakedown.objects.exists())
        self.game.refresh_from_db()
        self.assertFalse(self.game.is_published)
        self.assertEqual(AdminAction.objects.first().action, AdminAction.Action.RESTORE_GAME)

    def test_restoring_a_game_that_is_not_taken_down_conflicts(self):
        self.assertEqual(self.restore().status_code, 409)

    def test_developer_cannot_republish_until_restored(self):
        self.take_down()
        developer = self.client_class()
        developer.force_authenticate(self.developer)
        # The store page also uses the name "game-detail", so build this from game-list.
        url = reverse("game-list") + f"{self.game.pk}/"

        response = developer.patch(url, {"is_published": True}, format="json")
        self.assertEqual(response.status_code, 400)
        self.assertIn("taken this game down", response.json()["non_field_errors"][0])
        # Other edits still work while the game is down.
        response = developer.patch(url, {"description": "Fixed the artwork."}, format="json")
        self.assertEqual(response.status_code, 200)

        self.restore()
        response = developer.patch(url, {"is_published": True}, format="json")
        self.assertEqual(response.status_code, 200)
        self.game.refresh_from_db()
        self.assertTrue(self.game.is_published)

    def test_missing_game_returns_404(self):
        url = reverse("api-admin-game-take-down", args=[9999])
        self.assertEqual(self.client.post(url).status_code, 404)


class UserAdminTests(AdminApiTestCase):
    def deactivate(self, user):
        return self.client.post(reverse("api-admin-user-deactivate", args=[user.pk]))

    def test_list_marks_protected_accounts(self):
        data = {u["username"]: u for u in self.client.get(reverse("api-admin-users")).json()}
        self.assertIsNone(data["gamer"]["protected_reason"])
        self.assertIn("your own account", data["admin1"]["protected_reason"])
        self.assertIn("Other admins", data["admin2"]["protected_reason"])
        self.assertIn("Staff", data["root"]["protected_reason"])
        self.assertTrue(data["admin2"]["is_admin"])

    def test_list_search(self):
        data = self.client.get(reverse("api-admin-users"), {"search": "dev@"}).json()
        self.assertEqual([u["username"] for u in data], ["dev"])

    def test_deactivate_and_reactivate(self):
        response = self.deactivate(self.gamer)
        self.assertEqual(response.status_code, 200)
        self.assertFalse(response.json()["is_active"])
        self.gamer.refresh_from_db()
        self.assertFalse(self.gamer.is_active)

        response = self.client.post(reverse("api-admin-user-reactivate", args=[self.gamer.pk]))
        self.assertEqual(response.status_code, 200)
        self.gamer.refresh_from_db()
        self.assertTrue(self.gamer.is_active)
        self.assertEqual(
            list(AdminAction.objects.values_list("action", flat=True)),
            [AdminAction.Action.REACTIVATE_USER, AdminAction.Action.DEACTIVATE_USER],
        )

    def test_deactivated_user_is_signed_out(self):
        gamer_client = self.client_class()
        gamer_client.login(username="gamer", password="StrongPass123!")
        self.assertEqual(gamer_client.get(reverse("api-me")).status_code, 200)
        self.deactivate(self.gamer)
        self.assertEqual(gamer_client.get(reverse("api-me")).status_code, 403)

    def test_protected_accounts_cannot_be_deactivated(self):
        for user in (self.admin, self.other_admin, self.superuser):
            with self.subTest(user=user.username):
                self.assertEqual(self.deactivate(user).status_code, 409)
                user.refresh_from_db()
                self.assertTrue(user.is_active)

    def test_same_state_conflicts(self):
        response = self.client.post(reverse("api-admin-user-reactivate", args=[self.gamer.pk]))
        self.assertEqual(response.status_code, 409)
        self.assertIn("already active", response.json()["detail"])

    def test_missing_user_returns_404(self):
        self.assertEqual(
            self.client.post(reverse("api-admin-user-deactivate", args=[9999])).status_code, 404
        )


class MakeAdminCommandTests(TestCase):
    def test_grants_and_removes_access(self):
        user = make_user("helper")
        call_command("make_admin", "helper", stdout=StringIO())
        self.assertTrue(is_admin(User.objects.get(pk=user.pk)))
        call_command("make_admin", "helper", "--remove", stdout=StringIO())
        self.assertFalse(is_admin(User.objects.get(pk=user.pk)))

    def test_unknown_username(self):
        with self.assertRaises(CommandError):
            call_command("make_admin", "nobody", stdout=StringIO())


@override_settings(DEBUG=True)
class SeedDemoCommandTests(TestCase):
    def setUp(self):
        self.media = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.media, ignore_errors=True)

    def test_seed_is_idempotent_and_reset_restores_pending_refund(self):
        with override_settings(MEDIA_ROOT=self.media, PRIVATE_MEDIA_ROOT=self.media):
            call_command("seed_admin_demo", stdout=StringIO())
            call_command("seed_admin_demo", stdout=StringIO())
            self.assertTrue(is_admin(User.objects.get(username="demo_admin")))
            self.assertEqual(Game.objects.filter(developer__username="demo_developer").count(), 2)
            refund = RefundRequest.objects.get()
            self.assertEqual(refund.status, RefundRequest.Status.REQUESTED)
            self.assertEqual(refund.order.status, Order.Status.COMPLETED)
            self.assertEqual(Library.objects.count(), 1)

            # Approving removes access; re-running without --reset must not give it back.
            refund.status = RefundRequest.Status.COMPLETED
            refund.save()
            Order.objects.update(status=Order.Status.REFUNDED)
            Library.objects.all().delete()
            call_command("seed_admin_demo", stdout=StringIO())
            self.assertEqual(Library.objects.count(), 0)

            call_command("seed_admin_demo", "--reset", stdout=StringIO())
            refund.refresh_from_db()
            self.assertEqual(refund.status, RefundRequest.Status.REQUESTED)
            self.assertEqual(Library.objects.count(), 1)


class SeedSafetyTests(TestCase):
    """A3 requirement 1: demo seeds can't leave a known admin password on production."""

    def setUp(self):
        self.media = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.media, ignore_errors=True)

    def seed(self, *args):
        out = StringIO()
        with override_settings(MEDIA_ROOT=self.media, PRIVATE_MEDIA_ROOT=self.media):
            call_command("seed_admin_demo", *args, stdout=out)
        return out.getvalue()

    @override_settings(DEBUG=False)
    def test_refuses_to_run_with_debug_off(self):
        for command in ("seed_admin_demo", "seed_dev_data"):
            with self.subTest(command=command), self.assertRaises(CommandError):
                call_command(command, stdout=StringIO())
        self.assertFalse(User.objects.filter(username__startswith="demo_").exists())

    @override_settings(DEBUG=False)
    @mock.patch.dict("os.environ", {"DEMO_PASSWORD": "DevPass123!"})
    def test_production_seed_uses_a_random_strong_password_shown_once(self):
        output = self.seed("--allow-production")
        admin = User.objects.get(username="demo_admin")
        self.assertFalse(admin.check_password("DevPass123!"))  # DEMO_PASSWORD ignored here
        [password] = [line.strip() for line in output.splitlines() if line.startswith("    ")]
        self.assertTrue(admin.check_password(password))
        self.assertEqual(output.count(password), 1)
        validate_password(password)  # passes every password rule

    @override_settings(DEBUG=True)
    @mock.patch.dict("os.environ", {"DEMO_PASSWORD": "Local#Pass123"})
    def test_local_seed_uses_demo_password_without_printing_it(self):
        output = self.seed()
        self.assertTrue(User.objects.get(username="demo_admin").check_password("Local#Pass123"))
        self.assertNotIn("Local#Pass123", output)

    @override_settings(DEBUG=True)
    @mock.patch.dict("os.environ", {"DEMO_PASSWORD": ""})
    def test_local_seed_without_demo_password_generates_one(self):
        output = self.seed()
        self.assertIn("shown once", output)
        self.assertFalse(User.objects.get(username="demo_admin").check_password("DevPass123!"))

    @override_settings(DEBUG=True)
    @mock.patch.dict("os.environ", {"DEMO_PASSWORD": "Local#Pass123"})
    def test_rerunning_never_changes_existing_passwords(self):
        self.seed()
        with mock.patch.dict("os.environ", {"DEMO_PASSWORD": "Other#Pass456"}):
            output = self.seed()
        self.assertTrue(User.objects.get(username="demo_admin").check_password("Local#Pass123"))
        self.assertIn("already exist", output)


class RefundRetryTests(AdminPanelFixtureMixin, TestCase):
    """A refund that reached Stripe but failed to save can be retried without refunding twice."""

    def test_a_retry_after_a_failed_save_reuses_the_same_idempotency_key(self):
        from . import admin_panel

        success = {"outcome": "success", "refund_ref": "re_1"}
        with mock.patch("backend.admin_panel.refund_payment", return_value=success) as refund_payment:
            # Stripe succeeds, then saving fails, so the whole approval rolls back.
            with mock.patch("backend.admin_panel._log", side_effect=RuntimeError("database went away")):
                with self.assertRaises(RuntimeError):
                    admin_panel.approve_refund(self.refund.pk, self.admin)
            self.refund.refresh_from_db()
            self.assertEqual(self.refund.status, RefundRequest.Status.REQUESTED)

            # The admin retries: same key, so Stripe would hand back the first refund.
            admin_panel.approve_refund(self.refund.pk, self.admin)

        keys = [call.kwargs["idempotency_key"] for call in refund_payment.call_args_list]
        self.assertEqual(keys, [f"til-refund-{self.refund.pk}"] * 2)
        self.refund.refresh_from_db()
        self.assertEqual(self.refund.status, RefundRequest.Status.COMPLETED)
        self.assertEqual(AdminAction.objects.count(), 1)


@override_settings(STRIPE_SECRET_KEY="sk_test_dummy")
class RefundPaymentTests(TestCase):
    """payments.refund_payment sends the key to Stripe, and Stripe calls have a short timeout."""

    @mock.patch("backend.payments.stripe.Refund.create")
    def test_idempotency_key_is_sent_to_stripe(self, create):
        from .payments import refund_payment

        create.return_value = mock.Mock(status="succeeded", id="re_1")
        refund_payment("pi_1", Decimal("12.50"), "AUD", idempotency_key="til-refund-7")
        create.assert_called_once_with(payment_intent="pi_1", amount=1250, idempotency_key="til-refund-7")

    @mock.patch("backend.payments.stripe.Refund.create")
    def test_no_key_sends_no_key(self, create):
        from .payments import refund_payment

        create.return_value = mock.Mock(status="succeeded", id="re_1")
        refund_payment("pi_1", Decimal("12.50"), "AUD")
        create.assert_called_once_with(payment_intent="pi_1", amount=1250)

    def test_stripe_calls_time_out_quickly(self):
        import stripe
        from django.conf import settings as django_settings

        from . import payments  # noqa: F401  (importing it configures the client)

        self.assertEqual(stripe.default_http_client._timeout, (5, django_settings.STRIPE_TIMEOUT_SECONDS))
        self.assertLess(django_settings.STRIPE_TIMEOUT_SECONDS, 80)
