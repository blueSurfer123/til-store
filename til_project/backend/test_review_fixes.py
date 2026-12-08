"""Regression tests for the final review fixes:

1. Django admin sign-in goes through the site login (email code + lockout).
2. The signed-out auth endpoints check CSRF, and the verify step only accepts
   the challenge started by the same browser session.
3. Unpaid orders don't stop a developer deleting a game; paid ones still do.
4. Emails are unique regardless of letter case.
"""
import io
import re
import shutil
import tempfile
import zipfile
from unittest.mock import patch

from django.core import mail
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import Client, TestCase, override_settings
from django.urls import reverse
from PIL import Image
from rest_framework.test import APIClient

from .models import Category, Game, Library, Order, Transaction, User

STRONG_PASSWORD = "StrongPass123!"


def latest_code():
    return re.search(r"\b(\d{6})\b", mail.outbox[-1].body).group(1)


@override_settings(EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend")
class AdminLoginUsesSiteLoginTests(TestCase):
    def setUp(self):
        self.staff = User.objects.create_superuser(
            "root", "root@example.test", STRONG_PASSWORD, display_name="Root",
        )

    def test_admin_login_page_redirects_to_site_login(self):
        response = self.client.get("/admin/login/?next=/admin/backend/game/")
        self.assertEqual(response.status_code, 302)
        self.assertEqual(response["Location"], "/login/?next=%2Fadmin%2Fbackend%2Fgame%2F")

    def test_signed_out_admin_page_ends_up_at_site_login(self):
        response = self.client.get("/admin/", follow=True)
        self.assertEqual(response.redirect_chain[-1][0], "/login/?next=%2Fadmin%2F")

    def test_posting_a_password_to_admin_login_does_not_sign_in(self):
        self.client.post("/admin/login/", {"username": "root", "password": STRONG_PASSWORD})
        self.assertNotIn("_auth_user_id", self.client.session)
        self.assertEqual(self.client.get(reverse("api-me")).status_code, 403)

    def test_staff_reach_admin_after_password_and_email_code(self):
        self.client.post(reverse("login"), {
            "username": "root", "password": STRONG_PASSWORD, "next": "/admin/",
        })
        response = self.client.post(reverse("verify-login"), {"code": latest_code()})
        self.assertEqual(response["Location"], "/admin/")
        self.assertEqual(self.client.get("/admin/").status_code, 200)


@override_settings(EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend")
class AuthEndpointCsrfTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(
            "gamer", "gamer@example.test", STRONG_PASSWORD, display_name="Gamer",
        )

    def _csrf_client(self):
        client = APIClient(enforce_csrf_checks=True)
        client.get(reverse("login"))   # sets the csrftoken cookie, as the page does
        return client, client.cookies["csrftoken"].value

    def test_signed_out_endpoints_refuse_a_post_without_a_token(self):
        client = APIClient(enforce_csrf_checks=True)
        endpoints = {
            "api-login": {"username": "gamer", "password": STRONG_PASSWORD},
            "api-register": {
                "username": "new", "email": "new@example.test", "display_name": "New",
                "role": "gamer", "password": STRONG_PASSWORD,
            },
            "api-verify-login": {"challenge_id": "00000000-0000-0000-0000-000000000000", "code": "123456"},
            "api-password-reset": {"email": "gamer@example.test"},
            "api-password-reset-confirm": {"uid": "x", "token": "y", "new_password": STRONG_PASSWORD},
        }
        for name, body in endpoints.items():
            with self.subTest(name):
                response = client.post(reverse(name), body, format="json")
                self.assertEqual(response.status_code, 403)
                self.assertIn("CSRF", response.data["detail"])
        self.assertEqual(len(mail.outbox), 0)
        self.assertFalse(User.objects.filter(username="new").exists())

    def test_login_and_verify_work_with_the_token(self):
        client, token = self._csrf_client()
        login = client.post(
            reverse("api-login"), {"username": "gamer", "password": STRONG_PASSWORD},
            format="json", HTTP_X_CSRFTOKEN=token,
        )
        self.assertEqual(login.status_code, 202)
        verify = client.post(
            reverse("api-verify-login"),
            {"challenge_id": login.data["challenge_id"], "code": latest_code()},
            format="json", HTTP_X_CSRFTOKEN=token,
        )
        self.assertEqual(verify.status_code, 200)
        self.assertEqual(client.get(reverse("api-me")).data["username"], "gamer")

    def test_challenge_cannot_be_finished_from_another_session(self):
        # the login-CSRF attack: the attacker starts a sign-in to their own account and
        # gets the code, then tries to finish it in the victim's browser
        attacker, token = self._csrf_client()
        login = attacker.post(
            reverse("api-login"), {"username": "gamer", "password": STRONG_PASSWORD},
            format="json", HTTP_X_CSRFTOKEN=token,
        )
        victim, victim_token = self._csrf_client()
        response = victim.post(
            reverse("api-verify-login"),
            {"challenge_id": login.data["challenge_id"], "code": latest_code()},
            format="json", HTTP_X_CSRFTOKEN=victim_token,
        )
        self.assertEqual(response.status_code, 400)
        self.assertNotIn("_auth_user_id", victim.session)
        # the mismatch didn't consume the challenge: its owner can still finish
        response = attacker.post(
            reverse("api-verify-login"),
            {"challenge_id": login.data["challenge_id"], "code": latest_code()},
            format="json", HTTP_X_CSRFTOKEN=token,
        )
        self.assertEqual(response.status_code, 200)


@override_settings(STRIPE_SECRET_KEY="")
class UnpaidOrdersDontBlockDeleteTests(TestCase):
    def setUp(self):
        self.private_root = tempfile.mkdtemp()
        self.media_root = tempfile.mkdtemp()
        self.settings_override = override_settings(
            PRIVATE_MEDIA_ROOT=self.private_root, MEDIA_ROOT=self.media_root,
        )
        self.settings_override.enable()
        self.developer = User.objects.create_user(
            "dev", "dev@example.test", STRONG_PASSWORD, display_name="Dev", role="developer",
        )
        self.gamer = User.objects.create_user(
            "gamer", "gamer@example.test", STRONG_PASSWORD, display_name="Gamer",
        )
        self.dev_api = APIClient()
        self.dev_api.force_authenticate(self.developer)
        self.gamer_api = APIClient()
        self.gamer_api.force_authenticate(self.gamer)
        self.game = self._create_game()

    def tearDown(self):
        self.settings_override.disable()
        shutil.rmtree(self.private_root, ignore_errors=True)
        shutil.rmtree(self.media_root, ignore_errors=True)

    def _create_game(self):
        category = Category.objects.create(name="Puzzle")
        cover = io.BytesIO()
        Image.new("RGB", (4, 4)).save(cover, "PNG")
        archive = io.BytesIO()
        with zipfile.ZipFile(archive, "w") as z:
            z.writestr("README.txt", "demo")
        response = self.dev_api.post(reverse("game-list"), {
            "title": "Lantern", "description": "A game.", "price": "5.00",
            "is_published": "true", "category_ids": [category.id],
            "cover_image": SimpleUploadedFile("cover.png", cover.getvalue(), "image/png"),
            "game_file": SimpleUploadedFile("game.zip", archive.getvalue(), "application/zip"),
        }, format="multipart")
        self.assertEqual(response.status_code, 201, response.data)
        return Game.objects.get(pk=response.data["id"])

    def _order(self):
        return self.gamer_api.post(reverse("order-list"), {"game": self.game.id}, format="json")

    def test_repeated_buy_now_reuses_one_unpaid_order(self):
        first, second, third = self._order(), self._order(), self._order()
        self.assertEqual(first.data["id"], second.data["id"])
        self.assertEqual(first.data["id"], third.data["id"])
        self.assertEqual(Order.objects.filter(game=self.game).count(), 1)

    def test_a_declined_order_is_reused_as_pending(self):
        order_id = self._order().data["id"]
        Order.objects.filter(pk=order_id).update(status=Order.Status.FAILED)
        Transaction.objects.create(order_id=order_id, outcome="failure", payment_provider_ref="")
        again = self._order()
        self.assertEqual(again.data["id"], order_id)
        self.assertEqual(again.data["status"], Order.Status.PENDING)
        pay = self.gamer_api.post(reverse("order-pay", args=[order_id]), {}, format="json")
        self.assertEqual(pay.data["status"], Order.Status.COMPLETED)

    def test_unpaid_orders_are_removed_and_the_game_deleted(self):
        self._order()
        failed = Order.objects.create(
            user=User.objects.create_user("g2", "g2@example.test", STRONG_PASSWORD, display_name="G2"),
            game=self.game, amount_payable="5.00", status=Order.Status.FAILED,
        )
        Transaction.objects.create(order=failed, outcome="failure", payment_provider_ref="")
        response = self.dev_api.delete(reverse("game-detail", args=[self.game.id]))
        self.assertEqual(response.status_code, 204)
        self.assertFalse(Game.objects.filter(pk=self.game.pk).exists())
        self.assertFalse(Order.objects.exists())

    def test_a_paid_order_still_blocks_delete_and_keeps_unpaid_ones(self):
        paid_id = self._order().data["id"]
        self.gamer_api.post(reverse("order-pay", args=[paid_id]), {}, format="json")
        other = User.objects.create_user("g2", "g2@example.test", STRONG_PASSWORD, display_name="G2")
        other_api = APIClient()
        other_api.force_authenticate(other)
        other_api.post(reverse("order-list"), {"game": self.game.id}, format="json")

        response = self.dev_api.delete(reverse("game-detail", args=[self.game.id]))
        self.assertEqual(response.status_code, 409)
        self.assertTrue(Game.objects.filter(pk=self.game.pk).exists())
        # the whole delete rolled back, including the unpaid order
        self.assertEqual(Order.objects.filter(game=self.game).count(), 2)
        self.assertTrue(Library.objects.filter(user=self.gamer, game=self.game).exists())

    def test_another_developer_cannot_delete_the_game(self):
        other_dev = User.objects.create_user(
            "dev2", "dev2@example.test", STRONG_PASSWORD, display_name="Dev2", role="developer",
        )
        api = APIClient()
        api.force_authenticate(other_dev)
        self._order()
        response = api.delete(reverse("game-detail", args=[self.game.id]))
        self.assertEqual(response.status_code, 404)
        self.assertEqual(Order.objects.filter(game=self.game).count(), 1)

    @override_settings(STRIPE_SECRET_KEY="sk_test_dummy")
    @patch("backend.views.cancel_payment_intent")
    def test_paying_an_already_paid_order_releases_the_other_hold(self, cancel):
        order_id = self._order().data["id"]
        order = Order.objects.get(pk=order_id)
        order.status = Order.Status.COMPLETED
        order.save()
        Transaction.objects.create(order=order, outcome="success", payment_provider_ref="pi_first")
        response = self.gamer_api.post(
            reverse("order-pay", args=[order_id]), {"payment_intent_id": "pi_second"}, format="json",
        )
        self.assertEqual(response.data["status"], Order.Status.COMPLETED)
        cancel.assert_called_once_with("pi_second", user_id=self.gamer.id)

        cancel.reset_mock()
        self.gamer_api.post(
            reverse("order-pay", args=[order_id]), {"payment_intent_id": "pi_first"}, format="json",
        )
        cancel.assert_not_called()   # the intent that paid is never released

    def test_non_string_intent_on_a_reject_path_is_a_clean_response(self):
        order_id = self._order().data["id"]
        Library.objects.create(user=self.gamer, game=self.game)
        response = self.gamer_api.post(
            reverse("order-pay", args=[order_id]), {"payment_intent_id": {"x": 1}}, format="json",
        )
        self.assertEqual(response.status_code, 400)


@override_settings(EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend")
class CaseInsensitiveEmailTests(TestCase):
    def setUp(self):
        User.objects.create_user("first", "Taken@Example.test", STRONG_PASSWORD, display_name="First")

    def test_api_refuses_an_email_in_another_case(self):
        response = APIClient().post(reverse("api-register"), {
            "username": "second", "email": "taken@EXAMPLE.test", "display_name": "Second",
            "role": "gamer", "password": STRONG_PASSWORD,
        }, format="json")
        self.assertEqual(response.status_code, 400)
        self.assertIn("email", response.data)
        self.assertFalse(User.objects.filter(username="second").exists())

    def test_browser_form_refuses_an_email_in_another_case(self):
        response = Client().post(reverse("register"), {
            "username": "second", "email": "TAKEN@example.test", "display_name": "Second",
            "role": "gamer", "password1": STRONG_PASSWORD, "password2": STRONG_PASSWORD,
        })
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "A user with that email already exists.")
        self.assertFalse(User.objects.filter(username="second").exists())

    def test_new_emails_are_stored_lower_case(self):
        response = APIClient().post(reverse("api-register"), {
            "username": "second", "email": "  New.Person@Example.TEST ", "display_name": "Second",
            "role": "gamer", "password": STRONG_PASSWORD,
        }, format="json")
        self.assertEqual(response.status_code, 201)
        self.assertEqual(User.objects.get(username="second").email, "new.person@example.test")
