import os
import re
import shutil
import tempfile
from datetime import timedelta
from decimal import Decimal
import zipfile
from importlib import import_module
from io import BytesIO, StringIO
from types import SimpleNamespace
from unittest.mock import patch

import stripe
from django.apps import apps
from django.conf import settings
from django.contrib.auth import get_user_model
from django.contrib.auth.tokens import default_token_generator
from django.core import mail
from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.management import call_command
from django.db import connection
from django.http import Http404
from django.test import RequestFactory, TestCase, override_settings
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone
from django.utils.encoding import force_bytes
from django.utils.http import urlsafe_base64_encode
from django.views.static import serve
from PIL import Image
from rest_framework.test import APIClient, APIRequestFactory, APITestCase

from .currency import CurrencyServiceUnavailable
from .mfa import issue_email_otp
from .models import (
    Cart,
    CartItem,
    Category,
    EmailOTPChallenge,
    Game,
    Library,
    LoginThrottle,
    Order,
    RefundRequest,
    Sale,
    Transaction,
)
from .payments import process_payment
from .permissions import IsDeveloper, IsOwnerOrReadOnly

User = get_user_model()


def zip_bytes(content=b"game build"):
    """A real (tiny) .zip archive, since uploads are checked to be valid zips."""
    buffer = BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("game/readme.txt", content)
    return buffer.getvalue()

class GameTests(APITestCase):

    def create_test_image(self):
        image = Image.new("RGB", (100, 100), "black")

        image_io = BytesIO()
        image.save(image_io, format="JPEG")
        image_io.seek(0)

        return SimpleUploadedFile(
            name="test.jpg",
            content=image_io.read(),
            content_type="image/jpeg"
        )


    def create_test_game_file(self):
        return SimpleUploadedFile("game.zip", zip_bytes(), content_type="application/zip")


    def setUp(self):

        self.developer1 = User.objects.create_user(
            username="developer1",
            email="developer1@test.com",
            password="password123",
            role="developer",
            display_name="Developer One"
        )

        self.developer2 = User.objects.create_user(
            username="developer2",
            email="developer2@test.com",
            password="password123",
            role="developer",
            display_name="Developer Two"
        )

        self.gamer = User.objects.create_user(
            username="gamer1",
            email="gamer1@test.com",
            password="password123",
            role="gamer",
            display_name="Gamer One"
        )

        self.category = Category.objects.create(
            name="Action"
        )

        self.developer1_published_game = Game.objects.create(
            title="Developer 1 Published Game",
            description="A published test game",
            price=20.00,
            developer=self.developer1,
            is_published=True,
            cover_image=self.create_test_image()
        )

        self.developer1_published_game.categories.add(self.category)

        self.developer1_unpublished_game = Game.objects.create(
            title="Developer 1 Unpublished Game",
            description="An unpublished test game",
            price=30.00,
            developer=self.developer1,
            is_published=False,
            cover_image=self.create_test_image()
        )

        self.developer1_unpublished_game.categories.add(self.category)

        self.client.force_authenticate(user=self.developer1)

    # LIST

    def test_list_published_games(self):
        self.client.force_authenticate(user=None)
        response = self.client.get("/api/games/")
        self.assertEqual(len(response.data["results"]), 1)


    def test_list_unpublished_game_hidden_from_gamer(self):
        self.client.force_authenticate(user=self.gamer)

        response = self.client.get("/api/games/")
        self.assertEqual(len(response.data["results"]), 1)


    def test_list_developer1_unpublished_game_for_developer1(self):
        response = self.client.get("/api/games/")
        self.assertEqual(len(response.data["results"]), 2)


    def test_list_developer1_unpublished_game_hidden_for_developer2(self):
        self.client.force_authenticate(user=self.developer2)

        response = self.client.get("/api/games/")

        self.assertEqual(len(response.data["results"]), 1)
        self.assertEqual(
            response.data["results"][0]["id"],
            self.developer1_published_game.id
        )


    # OWNED FIELD

    def test_owned_true_when_gamer_owns_game(self):
        Library.objects.create(user=self.gamer, game=self.developer1_published_game)
        self.client.force_authenticate(user=self.gamer)

        response = self.client.get("/api/games/")

        self.assertTrue(response.data["results"][0]["owned"])


    def test_owned_false_when_gamer_does_not_own_game(self):
        self.client.force_authenticate(user=self.gamer)

        response = self.client.get("/api/games/")

        self.assertFalse(response.data["results"][0]["owned"])


    def test_owned_false_for_anonymous_user(self):
        self.client.force_authenticate(user=None)

        response = self.client.get("/api/games/")

        self.assertFalse(response.data["results"][0]["owned"])


    # QUERY COUNT (guards against N+1)

    def test_games_list_query_count_does_not_grow_with_games(self):
        self.client.force_authenticate(user=self.gamer)

        with CaptureQueriesContext(connection) as first:
            self.client.get("/api/games/")

        for i in range(5):
            extra = Game.objects.create(
                title=f"Extra Game {i}",
                description="extra",
                price=10.00,
                developer=self.developer1,
                is_published=True,
                cover_image=self.create_test_image()
            )
            extra.categories.add(self.category)

        with CaptureQueriesContext(connection) as second:
            self.client.get("/api/games/")

        self.assertEqual(len(first.captured_queries), len(second.captured_queries))


    # RETRIEVE

    def test_retrieve_published_game_for_developer1(self):
        response = self.client.get(
            f"/api/games/{self.developer1_published_game.id}/"
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            response.data["id"],
            self.developer1_published_game.id
        )


    def test_retrieve_published_game_for_gamer(self):
        self.client.force_authenticate(user=self.gamer)

        response = self.client.get(
            f"/api/games/{self.developer1_published_game.id}/"
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            response.data["id"],
            self.developer1_published_game.id
        )


    def test_retrieve_published_game_for_anonymous(self):
        self.client.force_authenticate(user=None)

        response = self.client.get(
            f"/api/games/{self.developer1_published_game.id}/"
        )

        self.assertEqual(response.status_code, 200)


    def test_retrieve_developer1_unpublished_game_for_developer1(self):
        response = self.client.get(
            f"/api/games/{self.developer1_unpublished_game.id}/"
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            response.data["id"],
            self.developer1_unpublished_game.id
        )


    def test_retrieve_developer1_unpublished_game_hidden_for_developer2(self):
        self.client.force_authenticate(user=self.developer2)

        response = self.client.get(
            f"/api/games/{self.developer1_unpublished_game.id}/"
        )

        self.assertEqual(response.status_code, 404)


    def test_retrieve_developer1_unpublished_game_hidden_for_gamer(self):
        self.client.force_authenticate(user=self.gamer)

        response = self.client.get(
            f"/api/games/{self.developer1_unpublished_game.id}/"
        )

        self.assertEqual(response.status_code, 404)


    # UPDATE

    def test_update_developer1_game_for_developer1(self):
        response = self.client.put(
            f"/api/games/{self.developer1_published_game.id}/",
            {
                "title": "Updated Game",
                "description": "Updated description",
                "price": "25.00",
                "cover_image": self.create_test_image(),
                "is_published": True,
                "category_ids": [self.category.id],
            }
        )

        self.assertEqual(response.status_code, 200)

        self.developer1_published_game.refresh_from_db()
        self.assertEqual(
            self.developer1_published_game.title,
            "Updated Game"
        )


    def test_update_developer1_game_hidden_for_developer2(self):
        self.client.force_authenticate(user=self.developer2)

        response = self.client.put(
            f"/api/games/{self.developer1_published_game.id}/",
            {
                "title": "Updated Game",
                "description": "Updated description",
                "price": "25.00",
                "cover_image": self.create_test_image(),
                "is_published": True,
                "category_ids": [self.category.id],
            }
        )

        self.assertEqual(response.status_code, 404)


    def test_update_developer1_game_hidden_for_gamer(self):
        self.client.force_authenticate(user=self.gamer)

        response = self.client.put(
            f"/api/games/{self.developer1_published_game.id}/",
            {
                "title": "Updated Game",
                "description": "Updated description",
                "price": "25.00",
                "cover_image": self.create_test_image(),
                "is_published": True,
                "category_ids": [self.category.id],
            }
        )

        self.assertEqual(response.status_code, 404)


    # PARTIAL UPDATE

    def test_partial_update_developer1_game_for_developer1(self):
        response = self.client.patch(
            f"/api/games/{self.developer1_unpublished_game.id}/",
            {"is_published": True}
        )

        self.assertEqual(response.status_code, 200)

        self.developer1_unpublished_game.refresh_from_db()
        self.assertTrue(self.developer1_unpublished_game.is_published)


    def test_partial_update_developer1_game_hidden_for_developer2(self):
        self.client.force_authenticate(user=self.developer2)

        response = self.client.patch(
            f"/api/games/{self.developer1_unpublished_game.id}/",
            {"is_published": True}
        )

        self.assertEqual(response.status_code, 404)


    def test_partial_update_developer1_game_hidden_for_gamer(self):
        self.client.force_authenticate(user=self.gamer)

        response = self.client.patch(
            f"/api/games/{self.developer1_unpublished_game.id}/",
            {"is_published": True}
        )

        self.assertEqual(response.status_code, 404)


    # DELETE

    def test_delete_developer1_game_for_developer1(self):
        game_id = self.developer1_published_game.id

        response = self.client.delete(
            f"/api/games/{game_id}/"
        )

        self.assertEqual(response.status_code, 204)
        self.assertFalse(Game.objects.filter(id=game_id).exists())


    def test_delete_developer1_game_hidden_for_developer2(self):
        self.client.force_authenticate(user=self.developer2)

        response = self.client.delete(
            f"/api/games/{self.developer1_published_game.id}/"
        )

        self.assertEqual(response.status_code, 404)


    def test_delete_developer1_game_hidden_for_gamer(self):
        self.client.force_authenticate(user=self.gamer)

        response = self.client.delete(
            f"/api/games/{self.developer1_published_game.id}/"
        )

        self.assertEqual(response.status_code, 404)


    # SEARCH

    def test_search_game_by_title(self):
        response = self.client.get(
            "/api/games/?search=Developer%201%20Published"
        )

        self.assertEqual(len(response.data["results"]), 1)
        self.assertEqual(
            response.data["results"][0]["id"],
            self.developer1_published_game.id
        )


    def test_search_game_by_developer_name(self):
        response = self.client.get("/api/games/?search=Developer")

        self.assertEqual(len(response.data["results"]), 1)
        self.assertEqual(
            response.data["results"][0]["id"],
            self.developer1_published_game.id
        )


    def test_search_game_case_insensitive(self):
        response = self.client.get(
            "/api/games/?search=DEVELOPER"
        )

        self.assertEqual(len(response.data["results"]), 1)


    def test_search_game_strips_whitespace(self):
        response = self.client.get(
            "/api/games/?search=%20Developer%20"
        )

        self.assertEqual(len(response.data["results"]), 1)


    # CATEGORY

    def test_filter_games_by_category(self):
        response = self.client.get(
            f"/api/games/?category={self.category.id}"
        )

        self.assertEqual(len(response.data["results"]), 1)


    def test_filter_games_by_multiple_categories(self):
        second_category = Category.objects.create(name="RPG")

        game = Game.objects.create(
            title="RPG Game",
            description="An RPG test game",
            price=40.00,
            developer=self.developer1,
            is_published=True,
            cover_image=self.create_test_image()
        )

        game.categories.add(second_category)

        response = self.client.get(
            f"/api/games/?category={self.category.id}&category={second_category.id}"
        )

        self.assertEqual(len(response.data["results"]), 2)


    # PRICE

    def test_filter_games_by_minimum_price(self):
        Game.objects.create(
            title="Cheap Game",
            description="Cheap",
            price=10.00,
            developer=self.developer1,
            is_published=True,
            cover_image=self.create_test_image()
        )

        response = self.client.get("/api/games/?min_price=20")

        self.assertEqual(len(response.data["results"]), 1)
        self.assertEqual(
            response.data["results"][0]["id"],
            self.developer1_published_game.id
        )


    def test_filter_games_by_maximum_price(self):
        Game.objects.create(
            title="Expensive Game",
            description="Expensive",
            price=50.00,
            developer=self.developer1,
            is_published=True,
            cover_image=self.create_test_image()
        )

        response = self.client.get("/api/games/?max_price=20")

        self.assertEqual(len(response.data["results"]), 1)
        self.assertEqual(
            response.data["results"][0]["id"],
            self.developer1_published_game.id
        )


    def test_filter_games_by_minimum_and_maximum_price(self):
        Game.objects.create(
            title="Cheap Game",
            description="Cheap",
            price=10.00,
            developer=self.developer1,
            is_published=True,
            cover_image=self.create_test_image()
        )

        Game.objects.create(
            title="Expensive Game",
            description="Expensive",
            price=50.00,
            developer=self.developer1,
            is_published=True,
            cover_image=self.create_test_image()
        )

        response = self.client.get(
            "/api/games/?min_price=15&max_price=25"
        )

        self.assertEqual(len(response.data["results"]), 1)
        self.assertEqual(
            response.data["results"][0]["id"],
            self.developer1_published_game.id
        )


    # ORDERING

    def test_order_games_by_title_ascending(self):
        Game.objects.create(
            title="AAA Game",
            description="Test",
            price=40.00,
            developer=self.developer1,
            is_published=True,
            cover_image=self.create_test_image()
        )

        response = self.client.get("/api/games/?ordering=title")

        titles = [game["title"] for game in response.data["results"]]

        self.assertEqual(
            titles,
            sorted(titles)
        )


    def test_order_games_by_title_descending(self):
        Game.objects.create(
            title="AAA Game",
            description="Test",
            price=40.00,
            developer=self.developer1,
            is_published=True,
            cover_image=self.create_test_image()
        )

        response = self.client.get("/api/games/?ordering=-title")

        titles = [game["title"] for game in response.data["results"]]

        self.assertEqual(
            titles,
            sorted(titles, reverse=True)
        )


    def test_order_games_by_price_ascending(self):
        Game.objects.create(
            title="Cheap Game",
            description="Test",
            price=10.00,
            developer=self.developer1,
            is_published=True,
            cover_image=self.create_test_image()
        )

        response = self.client.get("/api/games/?ordering=price")

        prices = [float(game["price"]) for game in response.data["results"]]

        self.assertEqual(
            prices,
            sorted(prices)
        )


    def test_order_games_by_price_descending(self):
        Game.objects.create(
            title="Expensive Game",
            description="Test",
            price=50.00,
            developer=self.developer1,
            is_published=True,
            cover_image=self.create_test_image()
        )

        response = self.client.get("/api/games/?ordering=-price")

        prices = [float(game["price"]) for game in response.data["results"]]

        self.assertEqual(
            prices,
            sorted(prices, reverse=True)
        )


    # CREATE - LAST

    def test_create_published_game_for_developer(self):
        response = self.client.post(
            "/api/games/",
            {
                "title": "New Published Game",
                "description": "A new game",
                "price": "25.00",
                "cover_image": self.create_test_image(),
                "game_file": self.create_test_game_file(),
                "is_published": True,
                "category_ids": [self.category.id],
            },
            format="multipart"
        )

        self.assertEqual(response.status_code, 201)


    def test_create_unpublished_game_for_developer(self):
        response = self.client.post(
            "/api/games/",
            {
                "title": "New Unpublished Game",
                "description": "A new game",
                "price": "25.00",
                "cover_image": self.create_test_image(),
                "game_file": self.create_test_game_file(),
                "is_published": False,
                "category_ids": [self.category.id],
            },
            format="multipart"
        )

        self.assertEqual(response.status_code, 201)


    def test_create_game_hidden_for_gamer(self):
        self.client.force_authenticate(user=self.gamer)

        response = self.client.post(
            "/api/games/",
            {
                "title": "Gamer Game",
                "description": "A game",
                "price": "25.00",
                "cover_image": self.create_test_image(),
                "is_published": True,
                "category_ids": [self.category.id],
            },
            format="multipart"
        )

        self.assertEqual(response.status_code, 403)


    def test_create_game_hidden_for_anonymous(self):
        self.client.force_authenticate(user=None)

        response = self.client.post(
            "/api/games/",
            {
                "title": "Anonymous Game",
                "description": "A game",
                "price": "25.00",
                "cover_image": self.create_test_image(),
                "is_published": True,
                "category_ids": [self.category.id],
            },
            format="multipart"
        )

        self.assertEqual(response.status_code, 403)


    def test_create_game_developer_set_to_request_user(self):
        response = self.client.post(
            "/api/games/",
            {
                "title": "Developer Test Game",
                "description": "A game",
                "price": "25.00",
                "cover_image": self.create_test_image(),
                "game_file": self.create_test_game_file(),
                "is_published": True,
                "category_ids": [self.category.id],
            },
            format="multipart"
        )

        self.assertEqual(response.status_code, 201)

        game = Game.objects.get(title="Developer Test Game")

        self.assertEqual(
            game.developer,
            self.developer1
        )



@override_settings(STRIPE_SECRET_KEY="")   # mock payment path regardless of a key in .env
class OrderTests(APITestCase):

    def create_test_image(self):
        image = Image.new("RGB", (100, 100), "black")

        image_io = BytesIO()
        image.save(image_io, format="JPEG")
        image_io.seek(0)

        return SimpleUploadedFile(
            name="test.jpg",
            content=image_io.read(),
            content_type="image/jpeg"
        )


    def setUp(self):

        self.developer1 = User.objects.create_user(
            username="developer1",
            email="developer1@test.com",
            password="password123",
            role="developer",
            display_name="Developer One"
        )

        self.gamer = User.objects.create_user(
            username="gamer1",
            email="gamer1@test.com",
            password="password123",
            role="gamer",
            display_name="Gamer One"
        )

        self.gamer2 = User.objects.create_user(
            username="gamer2",
            email="gamer2@test.com",
            password="password123",
            role="gamer",
            display_name="Gamer Two"
        )

        self.game1 = Game.objects.create(
            title="Game One",
            description="First test game",
            price=20.00,
            developer=self.developer1,
            is_published=True,
            cover_image=self.create_test_image()
        )

        self.game2 = Game.objects.create(
            title="Game Two",
            description="Second test game",
            price=30.00,
            developer=self.developer1,
            is_published=True,
            cover_image=self.create_test_image()
        )

        self.client.force_authenticate(user=self.gamer)


    # CREATE

    def test_create_order(self):
        response = self.client.post(
            "/api/orders/",
            {
                "game": self.game1.id,
            }
        )

        self.assertEqual(response.status_code, 201)

        order = Order.objects.get(id=response.data["id"])

        self.assertEqual(order.user, self.gamer)
        self.assertEqual(order.game, self.game1)
        self.assertEqual(order.amount_payable, self.game1.price)
        self.assertEqual(order.currency, "AUD")
        self.assertEqual(order.status, Order.Status.PENDING)


    @patch("backend.views.convert")
    def test_order_priced_in_preferred_currency(self, mock_convert):
        mock_convert.return_value = Decimal("13.92")
        self.gamer.preferred_currency = "USD"
        self.gamer.save()

        response = self.client.post("/api/orders/", {"game": self.game1.id})

        self.assertEqual(response.status_code, 201)
        order = Order.objects.get(id=response.data["id"])
        self.assertEqual(order.currency, "USD")
        self.assertEqual(order.amount_payable, Decimal("13.92"))


    @patch("backend.views.convert")
    def test_order_falls_back_to_aud_when_conversion_unavailable(self, mock_convert):
        mock_convert.side_effect = CurrencyServiceUnavailable("rates down")
        self.gamer.preferred_currency = "USD"
        self.gamer.save()

        response = self.client.post("/api/orders/", {"game": self.game1.id})

        self.assertEqual(response.status_code, 201)
        order = Order.objects.get(id=response.data["id"])
        self.assertEqual(order.currency, "AUD")
        self.assertEqual(order.amount_payable, self.game1.price)


    def test_second_order_for_same_game_reuses_unpaid_order(self):
        response = self.client.post(
            "/api/orders/",
            {
                "game": self.game1.id,
            }
        )

        self.assertEqual(response.status_code, 201)

        response = self.client.post(
            "/api/orders/",
            {
                "game": self.game1.id,
            }
        )

        self.assertEqual(response.status_code, 201)

        # the unpaid order is reused, so repeated Buy now clicks don't pile up orders
        self.assertEqual(
            Order.objects.filter(
                user=self.gamer,
                game=self.game1
            ).count(),
            1
        )


    @patch('backend.views.process_payment')
    def test_create_order_pay_create_same_order_again(self, mock_payment):
        mock_payment.return_value = {"outcome": "success", "payment_provider_ref": "pi_test_123"}

        response = self.client.post(
            "/api/orders/",
            {
                "game": self.game1.id,
            }
        )

        self.assertEqual(response.status_code, 201)

        order = Order.objects.get(id=response.data["id"])

        response = self.client.post(
            f"/api/orders/{order.id}/pay/"
        )

        self.assertEqual(response.status_code, 200)

        response = self.client.post(
            "/api/orders/",
            {
                "game": self.game1.id,
            }
        )

        self.assertEqual(response.status_code, 400)


    def test_create_order_rejects_unpublished_game(self):
        # the api takes a raw game id, so a draft game must not be orderable even if its id is known
        draft = Game.objects.create(
            title="Draft Game", description="not for sale", price=15.00,
            developer=self.developer1, is_published=False,
            cover_image=self.create_test_image(),
        )

        response = self.client.post("/api/orders/", {"game": draft.id})

        self.assertEqual(response.status_code, 400)
        self.assertFalse(Order.objects.filter(game=draft).exists())


    @patch('backend.views.process_payment')
    def test_pay_rejects_game_already_owned(self, mock_payment):
        # a pending order whose game got bought elsewhere must not be charged again
        mock_payment.return_value = {"outcome": "success", "payment_provider_ref": "pi_test_123"}
        order = Order.objects.create(
            user=self.gamer, game=self.game1, amount_payable=self.game1.price,
            currency="AUD", status=Order.Status.PENDING,
        )
        Library.objects.create(user=self.gamer, game=self.game1)

        response = self.client.post(f"/api/orders/{order.id}/pay/")

        self.assertEqual(response.status_code, 400)
        mock_payment.assert_not_called()
        self.assertFalse(Transaction.objects.filter(order=order).exists())


    @patch('backend.views.refund_payment')
    @patch('backend.views.process_payment')
    def test_pay_reverses_charge_when_recording_fails(self, mock_payment, mock_refund):
        mock_payment.return_value = {"outcome": "success", "payment_provider_ref": "pi_test_123"}
        order = Order.objects.create(
            user=self.gamer, game=self.game1, amount_payable=self.game1.price,
            currency="AUD", status=Order.Status.PENDING,
        )

        with patch("backend.views.Library.objects.get_or_create", side_effect=Exception("db down")):
            response = self.client.post(f"/api/orders/{order.id}/pay/")

        self.assertEqual(response.status_code, 500)
        mock_refund.assert_called_once()
        # rolled back: order not completed, no library row
        order.refresh_from_db()
        self.assertEqual(order.status, Order.Status.PENDING)
        self.assertFalse(Library.objects.filter(user=self.gamer, game=self.game1).exists())


    def test_create_order_for_different_game(self):
        response = self.client.post(
            "/api/orders/",
            {
                "game": self.game1.id,
            }
        )

        self.assertEqual(response.status_code, 201)

        response = self.client.post(
            "/api/orders/",
            {
                "game": self.game2.id,
            }
        )

        self.assertEqual(response.status_code, 201)


    def test_create_order_hidden_for_anonymous(self):
        self.client.force_authenticate(user=None)

        response = self.client.post(
            "/api/orders/",
            {
                "game": self.game1.id,
            }
        )

        self.assertEqual(response.status_code, 403)


    # LIST

    def test_list_own_orders(self):
        Order.objects.create(
            user=self.gamer,
            game=self.game1,
            amount_payable=self.game1.price,
            currency="AUD"
        )

        Order.objects.create(
            user=self.gamer,
            game=self.game2,
            amount_payable=self.game2.price,
            currency="AUD"
        )

        response = self.client.get("/api/orders/")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(response.data["results"]), 2)


    def test_list_other_users_orders_hidden(self):
        Order.objects.create(
            user=self.gamer2,
            game=self.game1,
            amount_payable=self.game1.price,
            currency="AUD"
        )

        response = self.client.get("/api/orders/")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(response.data["results"]), 0)


    def test_list_orders_hidden_for_anonymous(self):
        self.client.force_authenticate(user=None)

        response = self.client.get("/api/orders/")

        self.assertEqual(response.status_code, 403)


    # RETRIEVE

    def test_retrieve_own_order(self):
        order = Order.objects.create(
            user=self.gamer,
            game=self.game1,
            amount_payable=self.game1.price,
            currency="AUD"
        )

        response = self.client.get(
            f"/api/orders/{order.id}/"
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data["id"], order.id)


    def test_retrieve_other_users_order_hidden(self):
        order = Order.objects.create(
            user=self.gamer2,
            game=self.game1,
            amount_payable=self.game1.price,
            currency="AUD"
        )

        response = self.client.get(
            f"/api/orders/{order.id}/"
        )

        self.assertEqual(response.status_code, 404)


    def test_retrieve_order_hidden_for_anonymous(self):
        order = Order.objects.create(
            user=self.gamer,
            game=self.game1,
            amount_payable=self.game1.price,
            currency="AUD"
        )

        self.client.force_authenticate(user=None)

        response = self.client.get(
            f"/api/orders/{order.id}/"
        )

        self.assertEqual(response.status_code, 403)


    # PAY
    @patch('backend.views.process_payment')
    def test_pay_order_successfully(self, mock_payment):
        mock_payment.return_value = {"outcome": "success", "payment_provider_ref": "pi_test_123"}

        response = self.client.post(
            "/api/orders/",
            {
                "game": self.game1.id,
            }
        )

        self.assertEqual(response.status_code, 201)

        order = Order.objects.get(id=response.data["id"])

        response = self.client.post(
            f"/api/orders/{order.id}/pay/"
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            response.data["status"],
            Order.Status.COMPLETED
        )

        transaction = Transaction.objects.get(order=order)

        self.assertEqual(
            transaction.outcome,
            Transaction.Outcome.SUCCESS
        )

    @patch('backend.views.process_payment')
    def test_pay_order_unsuccessfully(self, mock_payment):
        mock_payment.return_value = {"outcome": "failure", "payment_provider_ref": "mock_provider"}

        response = self.client.post(
            "/api/orders/",
            {
                "game": self.game1.id,
            }
        )

        self.assertEqual(response.status_code, 201)

        order = Order.objects.get(id=response.data["id"])

        response = self.client.post(
            f"/api/orders/{order.id}/pay/"
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data["status"], Order.Status.FAILED)

        order.refresh_from_db()

        self.assertEqual(
            order.status,
            Order.Status.FAILED
        )

        transaction = Transaction.objects.get(order=order)

        self.assertEqual(
            transaction.outcome,
            Transaction.Outcome.FAILURE
        )


    @patch('backend.views.process_payment')
    def test_pay_order_creates_transaction(self, mock_payment):
        mock_payment.return_value = {"outcome": "success", "payment_provider_ref": "pi_test_123"}

        response = self.client.post(
            "/api/orders/",
            {
                "game": self.game1.id,
            }
        )

        self.assertEqual(response.status_code, 201)

        order = Order.objects.get(id=response.data["id"])

        response = self.client.post(
            f"/api/orders/{order.id}/pay/"
        )

        self.assertEqual(response.status_code, 200)

        self.assertTrue(
            Transaction.objects.filter(order=order).exists()
        )


    @patch('backend.views.process_payment')
    def test_pay_order_successfully_creates_library_entry(self, mock_payment):
        mock_payment.return_value = {"outcome": "success", "payment_provider_ref": "pi_test_123"}

        response = self.client.post(
            "/api/orders/",
            {
                "game": self.game1.id,
            }
        )

        self.assertEqual(response.status_code, 201)

        order = Order.objects.get(id=response.data["id"])

        response = self.client.post(
            f"/api/orders/{order.id}/pay/"
        )

        self.assertEqual(response.status_code, 200)

        self.assertTrue(
            Library.objects.filter(
                user=self.gamer,
                game=self.game1
            ).exists()
        )


    def test_pay_order_failure_does_not_create_library_entry(self):

        response = self.client.post(
            "/api/orders/",
            {
                "game": self.game1.id,
            }
        )

        self.assertEqual(response.status_code, 201)

        order = Order.objects.get(id=response.data["id"])

        with patch("backend.views.process_payment") as mock_payment:
            mock_payment.return_value = {
                "outcome": "failure",
                "payment_provider_ref": "mock_provider",
            }

            response = self.client.post(
                f"/api/orders/{order.id}/pay/"
            )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data["status"], Order.Status.FAILED)

        self.assertFalse(
            Library.objects.filter(
                user=self.gamer,
                game=self.game1
            ).exists()
        )


    def test_pay_other_users_order_hidden(self):
        order = Order.objects.create(
            user=self.gamer2,
            game=self.game1,
            amount_payable=self.game1.price,
            currency="AUD"
        )

        response = self.client.post(
            f"/api/orders/{order.id}/pay/"
        )

        self.assertEqual(response.status_code, 404)


    @patch('backend.views.process_payment')
    def test_pay_order_twice(self, mock_payment):
        mock_payment.return_value = {"outcome": "success", "payment_provider_ref": "pi_test_123"}

        response = self.client.post(
            "/api/orders/",
            {
                "game": self.game1.id,
            }
        )

        self.assertEqual(response.status_code, 201)

        order = Order.objects.get(id=response.data["id"])

        response = self.client.post(
            f"/api/orders/{order.id}/pay/"
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            response.data["status"],
            Order.Status.COMPLETED
        )

        response = self.client.post(
            f"/api/orders/{order.id}/pay/"
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            response.data["status"],
            Order.Status.COMPLETED
        )

        self.assertEqual(
            Transaction.objects.filter(order=order).count(),
            1
        )


    @patch('backend.views.process_payment')
    def test_paying_the_reused_order_completes_it(self, mock_payment):
        mock_payment.return_value = {"outcome": "success", "payment_provider_ref": "pi_test_123"}

        response = self.client.post(
            "/api/orders/",
            {
                "game": self.game1.id,
            }
        )

        self.assertEqual(response.status_code, 201)

        order1 = Order.objects.get(id=response.data["id"])

        response = self.client.post(
            "/api/orders/",
            {
                "game": self.game1.id,
            }
        )

        self.assertEqual(response.status_code, 201)

        self.assertEqual(response.data["id"], order1.id)

        response = self.client.post(
            f"/api/orders/{order1.id}/pay/"
        )

        self.assertEqual(response.status_code, 200)

        order1.refresh_from_db()

        self.assertEqual(
            order1.status,
            Order.Status.COMPLETED
        )
        self.assertEqual(Order.objects.filter(user=self.gamer, game=self.game1).count(), 1)


@override_settings(STRIPE_SECRET_KEY="sk_test_dummy")
class ProcessPaymentTests(TestCase):
    # unit tests for the stripe handler. nothing here makes a real network call.

    def _order(self, amount, currency="AUD"):
        return SimpleNamespace(amount_payable=Decimal(str(amount)), currency=currency)

    @override_settings(STRIPE_SECRET_KEY="")
    def test_no_key_returns_mock_without_calling_stripe(self):
        result = process_payment(self._order("20.00"))
        self.assertEqual(result, {"outcome": "success", "payment_provider_ref": "mock_provider"})

    @patch("backend.payments.stripe.PaymentIntent.create")
    def test_free_game_skips_stripe(self, mock_create):
        result = process_payment(self._order("0"))
        self.assertEqual(result["outcome"], "success")
        self.assertEqual(result["payment_provider_ref"], "free_no_charge")
        mock_create.assert_not_called()

    @patch("backend.payments.stripe.PaymentIntent.create")
    def test_stripe_error_records_failure(self, mock_create):
        mock_create.side_effect = stripe.error.StripeError("card declined")
        result = process_payment(self._order("20.00"))
        self.assertEqual(result["outcome"], "failure")
        self.assertEqual(result["payment_provider_ref"], "")

    @patch("backend.payments.stripe.PaymentIntent.create")
    def test_successful_payment_returns_intent_id(self, mock_create):
        mock_create.return_value = SimpleNamespace(status="succeeded", id="pi_123")
        result = process_payment(self._order("20.00"))
        self.assertEqual(result, {"outcome": "success", "payment_provider_ref": "pi_123"})

    @patch("backend.payments.stripe.PaymentIntent.create")
    def test_standard_currency_charged_in_cents(self, mock_create):
        mock_create.return_value = SimpleNamespace(status="succeeded", id="pi_aud")
        process_payment(self._order("20.00", "AUD"))
        self.assertEqual(mock_create.call_args.kwargs["amount"], 2000)
        self.assertEqual(mock_create.call_args.kwargs["currency"], "aud")

    @patch("backend.payments.stripe.PaymentIntent.create")
    def test_zero_decimal_currency_not_multiplied(self, mock_create):
        mock_create.return_value = SimpleNamespace(status="succeeded", id="pi_jpy")
        process_payment(self._order("500", "JPY"))
        self.assertEqual(mock_create.call_args.kwargs["amount"], 500)
        self.assertEqual(mock_create.call_args.kwargs["currency"], "jpy")


def latest_otp():
    return re.search(r"\b(\d{6})\b", mail.outbox[-1].body).group(1)


def bind_challenge(client, challenge):
    """Store the challenge in the client's session, as signing in does, since the
    verify endpoint only accepts the challenge started by the same browser."""
    session = client.session
    session["pending_mfa_challenge_id"] = str(challenge.id)
    session.save()
    return challenge


@override_settings(EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend")
class PageTests(TestCase):
    def test_home_page_uses_shared_navigation(self):
        response = self.client.get(reverse("home"))
        self.assertContains(response, "TIL Store")
        self.assertContains(response, reverse("login"))
        self.assertContains(response, reverse("register"))

    def test_registration_requires_email_otp_before_signing_user_in(self):
        response = self.client.post(
            reverse("register"),
            {
                "username": "new_gamer",
                "email": "new@example.test",
                "display_name": "New Gamer",
                "role": User.Role.GAMER,
                "password1": "StrongPass123!",
                "password2": "StrongPass123!",
            },
        )
        self.assertRedirects(response, reverse("verify-login"))
        self.assertNotIn("_auth_user_id", self.client.session)
        self.assertEqual(mail.outbox[0].to, ["new@example.test"])

        response = self.client.post(reverse("verify-login"), {"code": latest_otp()})

        self.assertRedirects(response, reverse("home"))
        self.assertEqual(
            int(self.client.session["_auth_user_id"]),
            User.objects.get(username="new_gamer").pk,
        )


@override_settings(EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend")
class AuthPageFallbackTests(TestCase):
    """The auth pages are AJAX-first, but must still work as plain POST forms."""

    def setUp(self):
        self.user = User.objects.create_user(
            username="gamer",
            email="gamer@example.test",
            display_name="Gamer",
            password="StrongPass123!",
        )

    def test_auth_forms_post_with_csrf_and_api_endpoints(self):
        for name, endpoint in (("login", "api-login"), ("register", "api-register")):
            response = self.client.get(reverse(name))
            self.assertContains(response, 'method="post"')
            self.assertContains(response, "csrfmiddlewaretoken")
            self.assertContains(response, f'data-endpoint="{reverse(endpoint)}"')

    def test_login_page_keeps_next(self):
        response = self.client.get(reverse("login") + "?next=/library/")
        self.assertContains(response, 'name="next" value="/library/"')

    def test_login_fallback_shows_error_and_keeps_username(self):
        response = self.client.post(
            reverse("login"), {"username": "gamer", "password": "wrong"}
        )
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "form-message--error")
        self.assertContains(response, 'value="gamer"')

    def test_login_fallback_follows_next(self):
        response = self.client.post(
            reverse("login"),
            {"username": "gamer", "password": "StrongPass123!", "next": "/library/"},
        )
        self.assertRedirects(response, reverse("verify-login"))
        response = self.client.post(reverse("verify-login"), {"code": latest_otp()})
        self.assertRedirects(response, "/library/", fetch_redirect_response=False)

    def test_register_fallback_shows_field_errors(self):
        response = self.client.post(
            reverse("register"),
            {
                "username": "gamer",
                "email": "dupe@example.test",
                "display_name": "Dupe",
                "role": User.Role.DEVELOPER,
                "password1": "StrongPass123!",
                "password2": "StrongPass123!",
            },
        )
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "form-message--error")
        self.assertContains(response, "Username:")
        self.assertContains(response, '<option value="developer" selected>')

    def test_logout_form_is_rendered_for_signed_in_users(self):
        self.client.force_login(self.user)
        response = self.client.get(reverse("home"))
        self.assertContains(response, 'id="logout-form"')
        self.assertContains(response, f'data-endpoint="{reverse("api-logout")}"')
        self.assertContains(response, f'data-me-endpoint="{reverse("api-me")}"')
        # The logout handler lives in auth.js, so it must load on every page.
        self.assertContains(response, "backend/js/auth.js")

    def test_otp_form_supports_api_and_plain_post(self):
        self.client.post(
            reverse("login"),
            {"username": "gamer", "password": "StrongPass123!"},
        )
        response = self.client.get(reverse("verify-login"))
        self.assertContains(response, 'method="post"')
        self.assertContains(response, f'data-endpoint="{reverse("api-verify-login")}"')


@override_settings(EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend")
class PasswordResetTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(
            username="reset-user",
            email="reset@example.test",
            display_name="Reset User",
            password="OldStrongPass123!",
        )

    def test_browser_password_reset_changes_password(self):
        response = self.client.post(
            reverse("password-reset"), {"email": self.user.email}
        )
        self.assertRedirects(response, reverse("password-reset-done"))
        self.assertEqual(len(mail.outbox), 1)

        reset_path = re.search(r"https?://[^/]+(/password-reset/\S+)", mail.outbox[0].body).group(1)
        response = self.client.get(reset_path)
        self.assertEqual(response.status_code, 302)
        confirm_path = response.url

        response = self.client.post(
            confirm_path,
            {
                "new_password1": "NewStrongPass456!",
                "new_password2": "NewStrongPass456!",
            },
        )
        self.assertRedirects(response, reverse("password-reset-complete"))
        self.user.refresh_from_db()
        self.assertTrue(self.user.check_password("NewStrongPass456!"))

    def test_api_request_does_not_reveal_whether_account_exists(self):
        existing = self.client.post(
            reverse("api-password-reset"),
            {"email": self.user.email},
            content_type="application/json",
        )
        missing = self.client.post(
            reverse("api-password-reset"),
            {"email": "missing@example.test"},
            content_type="application/json",
        )

        self.assertEqual(existing.status_code, 202)
        self.assertEqual(missing.status_code, 202)
        self.assertEqual(existing.json(), missing.json())
        self.assertEqual(len(mail.outbox), 1)

    def test_api_confirm_changes_password_and_rejects_reuse(self):
        payload = {
            "uid": urlsafe_base64_encode(force_bytes(self.user.pk)),
            "token": default_token_generator.make_token(self.user),
            "new_password": "NewStrongPass456!",
        }

        response = self.client.post(
            reverse("api-password-reset-confirm"),
            payload,
            content_type="application/json",
        )
        reused = self.client.post(
            reverse("api-password-reset-confirm"),
            payload,
            content_type="application/json",
        )

        self.assertEqual(response.status_code, 204)
        self.assertEqual(reused.status_code, 400)
        self.user.refresh_from_db()
        self.assertTrue(self.user.check_password("NewStrongPass456!"))


@override_settings(EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend")
class AuthenticationApiTests(TestCase):
    def setUp(self):
        self.client = APIClient()
        self.user = User.objects.create_user(
            username="gamer",
            email="gamer@example.test",
            display_name="Gamer",
            password="StrongPass123!",
        )

    def test_register_login_me_and_logout(self):
        register_response = self.client.post(
            reverse("api-register"),
            {
                "username": "developer",
                "email": "developer@example.test",
                "display_name": "Developer",
                "role": User.Role.DEVELOPER,
                "password": "StrongPass123!",
            },
            format="json",
        )
        self.assertEqual(register_response.status_code, 201)
        self.assertTrue(register_response.data["mfa_required"])
        self.assertEqual(
            register_response.data["user"]["role"], User.Role.DEVELOPER
        )
        self.assertEqual(self.client.get(reverse("api-me")).status_code, 403)

        verify_response = self.client.post(
            reverse("api-verify-login"),
            {
                "challenge_id": register_response.data["challenge_id"],
                "code": latest_otp(),
            },
            format="json",
        )
        self.assertEqual(verify_response.status_code, 200)

        me_response = self.client.get(reverse("api-me"))
        self.assertEqual(me_response.status_code, 200)
        self.assertEqual(me_response.data["username"], "developer")

        logout_response = self.client.post(reverse("api-logout"))
        self.assertEqual(logout_response.status_code, 204)
        self.assertEqual(self.client.get(reverse("api-me")).status_code, 403)

        login_response = self.client.post(
            reverse("api-login"),
            {"username": "gamer", "password": "StrongPass123!"},
            format="json",
        )
        self.assertEqual(login_response.status_code, 202)
        self.assertTrue(login_response.data["mfa_required"])

        verify_response = self.client.post(
            reverse("api-verify-login"),
            {
                "challenge_id": login_response.data["challenge_id"],
                "code": latest_otp(),
            },
            format="json",
        )
        self.assertEqual(verify_response.status_code, 200)
        self.assertEqual(verify_response.data["username"], "gamer")

    def test_invalid_login_is_rejected(self):
        response = self.client.post(
            reverse("api-login"),
            {"username": "gamer", "password": "wrong"},
            format="json",
        )
        self.assertEqual(response.status_code, 400)

    def test_successful_login_clears_earlier_failures(self):
        for _ in range(2):
            self.client.post(
                reverse("api-login"),
                {"username": "gamer", "password": "wrong"},
                format="json",
            )

        response = self.client.post(
            reverse("api-login"),
            {"username": "gamer", "password": "StrongPass123!"},
            format="json",
        )

        self.assertEqual(response.status_code, 202)
        self.assertFalse(
            LoginThrottle.objects.filter(
                scope=LoginThrottle.Scope.IDENTITY
            ).exists()
        )
        self.assertTrue(
            LoginThrottle.objects.filter(scope=LoginThrottle.Scope.IP).exists()
        )

    def test_login_does_not_redirect_to_an_external_next_url(self):
        response = self.client.post(
            f'{reverse("login")}?next=https://attacker.example/phish',
            {"username": "gamer", "password": "StrongPass123!"},
        )

        self.assertRedirects(response, reverse("verify-login"))
        response = self.client.post(reverse("verify-login"), {"code": latest_otp()})
        self.assertRedirects(response, reverse("home"))


@override_settings(
    EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend",
    EMAIL_OTP_MAX_ATTEMPTS=3,
)
class EmailOTPTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(
            username="gamer",
            email="gamer@example.test",
            display_name="Gamer",
            password="StrongPass123!",
        )

    def test_code_is_hashed_and_cannot_be_reused(self):
        challenge = bind_challenge(self.client, issue_email_otp(self.user))
        code = latest_otp()
        self.assertNotIn(code, challenge.code_digest)

        first = self.client.post(
            reverse("api-verify-login"),
            {"challenge_id": str(challenge.id), "code": code},
            format="json",
        )
        second = self.client.post(
            reverse("api-verify-login"),
            {"challenge_id": str(challenge.id), "code": code},
            format="json",
        )

        self.assertEqual(first.status_code, 200)
        self.assertEqual(second.status_code, 400)

    def test_expired_code_is_rejected(self):
        challenge = bind_challenge(self.client, issue_email_otp(self.user))
        EmailOTPChallenge.objects.filter(pk=challenge.pk).update(
            expires_at=timezone.now() - timedelta(seconds=1)
        )

        response = self.client.post(
            reverse("api-verify-login"),
            {"challenge_id": str(challenge.id), "code": latest_otp()},
            format="json",
        )

        self.assertEqual(response.status_code, 400)
        self.assertIn("expired", response.data["detail"])

    def test_challenge_locks_after_repeated_wrong_codes(self):
        challenge = bind_challenge(self.client, issue_email_otp(self.user))
        wrong_code = "000000" if latest_otp() != "000000" else "111111"

        for expected_status in (400, 400, 429):
            response = self.client.post(
                reverse("api-verify-login"),
                {"challenge_id": str(challenge.id), "code": wrong_code},
                format="json",
            )
            self.assertEqual(response.status_code, expected_status)

        challenge.refresh_from_db()
        self.assertIsNotNone(challenge.consumed_at)


@override_settings(
    EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend",
    LOGIN_MAX_FAILURES=3,
    LOGIN_IP_MAX_FAILURES=50,
    LOGIN_FAILURE_WINDOW_SECONDS=900,
    LOGIN_LOCKOUT_SECONDS=900,
)
class LoginThrottleTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(
            username="gamer",
            email="gamer@example.test",
            display_name="Gamer",
            password="StrongPass123!",
        )

    def test_api_locks_repeated_failures_and_returns_retry_after(self):
        for expected_status in (400, 400, 429):
            response = self.client.post(
                reverse("api-login"),
                {"username": "gamer", "password": "wrong"},
                format="json",
            )
            self.assertEqual(response.status_code, expected_status)

        self.assertIn("Retry-After", response)
        blocked = self.client.post(
            reverse("api-login"),
            {"username": "gamer", "password": "StrongPass123!"},
            format="json",
        )
        self.assertEqual(blocked.status_code, 429)
        self.assertNotIn(
            "gamer",
            "".join(LoginThrottle.objects.values_list("key_hash", flat=True)),
        )

    def test_lock_is_scoped_to_source_address(self):
        for _ in range(3):
            self.client.post(
                reverse("api-login"),
                {"username": "gamer", "password": "wrong"},
                format="json",
                REMOTE_ADDR="192.0.2.10",
            )

        response = self.client.post(
            reverse("api-login"),
            {"username": "gamer", "password": "StrongPass123!"},
            format="json",
            REMOTE_ADDR="192.0.2.11",
        )
        self.assertEqual(response.status_code, 202)

    def test_identity_lock_does_not_block_another_user_on_same_ip(self):
        other_user = User.objects.create_user(
            username="other_gamer",
            email="other@example.test",
            display_name="Other Gamer",
            password="StrongPass123!",
        )
        for expected_status in (400, 400, 429):
            response = self.client.post(
                reverse("api-login"),
                {"username": self.user.username, "password": "wrong"},
                format="json",
                REMOTE_ADDR="192.0.2.10",
            )
            self.assertEqual(response.status_code, expected_status)

        response = self.client.post(
            reverse("api-login"),
            {"username": other_user.username, "password": "StrongPass123!"},
            format="json",
            REMOTE_ADDR="192.0.2.10",
        )
        self.assertEqual(response.status_code, 202)

    @override_settings(LOGIN_IP_MAX_FAILURES=5)
    def test_ip_limit_blocks_many_different_usernames(self):
        for attempt in range(5):
            response = self.client.post(
                reverse("api-login"),
                {"username": f"unknown_{attempt}", "password": "wrong"},
                format="json",
                REMOTE_ADDR="192.0.2.10",
            )
            self.assertEqual(response.status_code, 429 if attempt == 4 else 400)

        blocked = self.client.post(
            reverse("api-login"),
            {"username": self.user.username, "password": "StrongPass123!"},
            format="json",
            REMOTE_ADDR="192.0.2.10",
        )
        self.assertEqual(blocked.status_code, 429)

    def test_browser_login_uses_same_protection(self):
        for expected_status in (200, 200, 429):
            response = self.client.post(
                reverse("login"),
                {"username": "gamer", "password": "wrong"},
            )
            self.assertEqual(response.status_code, expected_status)

        self.assertContains(
            response,
            "Too many sign-in attempts",
            status_code=429,
        )
        self.assertIn("Retry-After", response)


class SecurityHeadersTests(TestCase):
    def test_security_headers_are_applied(self):
        response = self.client.get(reverse("home"))

        self.assertIn("default-src 'self'", response["Content-Security-Policy"])
        self.assertIn("frame-ancestors 'none'", response["Content-Security-Policy"])
        self.assertEqual(response["Referrer-Policy"], "same-origin")
        self.assertEqual(
            response["Permissions-Policy"],
            "camera=(), microphone=(), geolocation=()",
        )


class SessionTimeoutTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(
            username="session-user",
            email="session@example.test",
            display_name="Session User",
            password="StrongPass123!",
        )

    def test_session_timeout_is_short_rolling_and_browser_scoped(self):
        self.assertEqual(settings.SESSION_COOKIE_AGE, 1800)
        self.assertTrue(settings.SESSION_SAVE_EVERY_REQUEST)
        self.assertTrue(settings.SESSION_EXPIRE_AT_BROWSER_CLOSE)

    def test_expired_session_is_rejected_by_authenticated_api(self):
        self.client.force_login(self.user)
        session = self.client.session
        session.set_expiry(-1)
        session.save()

        response = self.client.get(reverse("api-me"))

        self.assertEqual(response.status_code, 403)


class PermissionTests(TestCase):
    def setUp(self):
        self.gamer = User.objects.create_user(
            username="gamer",
            email="gamer@example.test",
            display_name="Gamer",
            role=User.Role.GAMER,
        )
        self.developer = User.objects.create_user(
            username="developer",
            email="developer@example.test",
            display_name="Developer",
            role=User.Role.DEVELOPER,
        )
        self.other_developer = User.objects.create_user(
            username="other",
            email="other@example.test",
            display_name="Other Developer",
            role=User.Role.DEVELOPER,
        )
        self.game = Game(
            developer=self.developer,
            title="Test Game",
            description="Test",
            price="9.99",
        )
        self.factory = APIRequestFactory()

    def test_developer_permission_rejects_gamer(self):
        request = self.factory.post("/")
        request.user = self.gamer
        self.assertFalse(IsDeveloper().has_permission(request, None))
        request.user = self.developer
        self.assertTrue(IsDeveloper().has_permission(request, None))

    def test_owner_permission_allows_only_owner_to_write(self):
        request = self.factory.patch("/")
        request.user = self.other_developer
        permission = IsOwnerOrReadOnly()
        self.assertFalse(permission.has_object_permission(request, None, self.game))
        request.user = self.developer
        self.assertTrue(permission.has_object_permission(request, None, self.game))


@override_settings(DEBUG=True)
@patch.dict("os.environ", {"DEMO_PASSWORD": "DevPass123!"})
class SeedDataTests(TestCase):
    def test_seed_command_is_idempotent(self):
        call_command("seed_dev_data", stdout=StringIO())
        call_command("seed_dev_data", stdout=StringIO())
        self.assertEqual(Category.objects.count(), 10)
        self.assertEqual(User.objects.filter(username__startswith="demo_").count(), 2)
        self.assertTrue(
            User.objects.get(username="demo_developer").check_password("DevPass123!")
        )


# 1x1 transparent GIF, small enough to inline and valid for ImageField.
TINY_GIF = (
    b"GIF89a\x01\x00\x01\x00\x80\x00\x00\x00\x00\x00\xff\xff\xff!"
    b"\xf9\x04\x01\x00\x00\x00\x00,\x00\x00\x00\x00\x01\x00\x01\x00"
    b"\x00\x02\x02D\x01\x00;"
)
TEST_MEDIA_ROOT = tempfile.mkdtemp()
TEST_PRIVATE_MEDIA_ROOT = tempfile.mkdtemp()


@override_settings(MEDIA_ROOT=TEST_MEDIA_ROOT, PRIVATE_MEDIA_ROOT=TEST_PRIVATE_MEDIA_ROOT)
class DeveloperGamesTests(TestCase):
    """The developer game management page and the API calls developer.js makes."""

    @classmethod
    def tearDownClass(cls):
        super().tearDownClass()
        shutil.rmtree(TEST_MEDIA_ROOT, ignore_errors=True)
        shutil.rmtree(TEST_PRIVATE_MEDIA_ROOT, ignore_errors=True)

    def setUp(self):
        self.developer = User.objects.create_user(
            username="dev", email="dev@example.test", display_name="Dev",
            role=User.Role.DEVELOPER, password="StrongPass123!",
        )
        self.other_developer = User.objects.create_user(
            username="other", email="other@example.test", display_name="Other",
            role=User.Role.DEVELOPER, password="StrongPass123!",
        )
        self.gamer = User.objects.create_user(
            username="gamer", email="gamer@example.test", display_name="Gamer",
            password="StrongPass123!",
        )
        self.action = Category.objects.create(name="Action")
        self.puzzle = Category.objects.create(name="Puzzle")
        self.draft = self.make_game(self.developer, "My Draft", is_published=False)
        self.live = self.make_game(self.developer, "My Live Game", is_published=True)
        self.not_mine = self.make_game(self.other_developer, "Someone Else", is_published=True)
        self.api = APIClient()

    def make_game(self, developer, title, is_published):
        game = Game.objects.create(
            developer=developer, title=title, description="A game.", price="9.99",
            cover_image=SimpleUploadedFile("cover.gif", TINY_GIF, content_type="image/gif"),
            game_file=SimpleUploadedFile("game.zip", b"zip", content_type="application/zip"),
            is_published=is_published,
        )
        game.categories.add(self.action)
        return game

    def upload_data(self, **overrides):
        data = {
            "title": "New Game",
            "description": "Brand new.",
            "price": "4.50",
            "category_ids": [self.action.pk, self.puzzle.pk],
            "is_published": "false",
            "cover_image": SimpleUploadedFile("cover.gif", TINY_GIF, content_type="image/gif"),
            "game_file": SimpleUploadedFile("build.zip", zip_bytes(), content_type="application/zip"),
        }
        data.update(overrides)
        return data

    # --- page -------------------------------------------------------------

    def test_page_requires_login(self):
        response = self.client.get(reverse("developer-games"))
        self.assertRedirects(response, reverse("login") + "?next=" + reverse("developer-games"))

    def test_page_rejects_gamers(self):
        self.client.force_login(self.gamer)
        self.assertEqual(self.client.get(reverse("developer-games")).status_code, 403)

    def test_page_renders_endpoints_for_developer(self):
        self.client.force_login(self.developer)
        response = self.client.get(reverse("developer-games"))
        self.assertContains(response, f'data-list-endpoint="{reverse("api-developer-games")}"')
        self.assertContains(response, f'data-games-endpoint="{reverse("game-list")}"')
        self.assertContains(response, f'data-categories-endpoint="{reverse("category-list")}"')
        self.assertContains(response, "backend/js/developer.js")

    def test_nav_links_developers_to_page(self):
        self.client.force_login(self.developer)
        self.assertContains(self.client.get(reverse("home")), f'href="{reverse("developer-games")}"')
        self.client.force_login(self.gamer)
        self.assertNotContains(self.client.get(reverse("home")), reverse("developer-games"))

    # --- own games list ---------------------------------------------------

    def test_own_games_include_drafts_and_exclude_others(self):
        self.api.force_authenticate(self.developer)
        response = self.api.get(reverse("api-developer-games"))
        self.assertEqual(response.status_code, 200)
        titles = {game["title"] for game in response.json()}
        self.assertEqual(titles, {"My Draft", "My Live Game"})

    def test_own_games_is_developer_only(self):
        self.assertEqual(self.api.get(reverse("api-developer-games")).status_code, 403)
        self.api.force_authenticate(self.gamer)
        self.assertEqual(self.api.get(reverse("api-developer-games")).status_code, 403)

    def test_own_games_query_count_does_not_grow_with_games(self):
        self.api.force_authenticate(self.developer)
        with CaptureQueriesContext(connection) as before:
            self.api.get(reverse("api-developer-games"))
        for i in range(5):
            self.make_game(self.developer, f"Extra {i}", is_published=False)
        with CaptureQueriesContext(connection) as after:
            response = self.api.get(reverse("api-developer-games"))
        self.assertEqual(len(response.json()), 7)
        self.assertEqual(len(after.captured_queries), len(before.captured_queries))

    def test_game_file_url_is_never_returned(self):
        self.api.force_authenticate(self.developer)
        for game in self.api.get(reverse("api-developer-games")).json():
            self.assertNotIn("game_file", game)
        self.api.force_authenticate(None)
        for game in self.api.get(reverse("game-list")).json():
            self.assertNotIn("game_file", game)

    # --- create / edit / publish / delete ---------------------------------

    def test_create_game_with_multipart_upload(self):
        self.api.force_authenticate(self.developer)
        response = self.api.post(reverse("game-list"), self.upload_data(), format="multipart")
        self.assertEqual(response.status_code, 201, response.content)
        game = Game.objects.get(title="New Game")
        self.assertEqual(game.developer, self.developer)
        self.assertFalse(game.is_published)
        self.assertTrue(game.game_file.name.endswith(".zip"))
        self.assertEqual(set(game.categories.values_list("name", flat=True)), {"Action", "Puzzle"})

    def test_create_rejects_negative_price(self):
        self.api.force_authenticate(self.developer)
        response = self.api.post(reverse("game-list"), self.upload_data(price="-5.00"), format="multipart")
        self.assertEqual(response.status_code, 400)
        self.assertIn("cannot be negative", str(response.data["price"][0]))
        self.assertFalse(Game.objects.filter(title="New Game").exists())

    def test_edit_rejects_negative_price(self):
        self.api.force_authenticate(self.developer)
        response = self.api.patch(reverse("game-detail", args=[self.draft.pk]), {"price": "-0.01"}, format="json")
        self.assertEqual(response.status_code, 400)
        self.draft.refresh_from_db()
        self.assertEqual(str(self.draft.price), "9.99")

    def test_free_game_price_zero_is_allowed(self):
        self.api.force_authenticate(self.developer)
        response = self.api.post(reverse("game-list"), self.upload_data(price="0"), format="multipart")
        self.assertEqual(response.status_code, 201)
        self.assertEqual(str(Game.objects.get(pk=response.data["id"]).price), "0.00")

    def test_create_requires_game_file_and_category(self):
        self.api.force_authenticate(self.developer)
        data = self.upload_data()
        del data["game_file"]
        response = self.api.post(reverse("game-list"), data, format="multipart")
        self.assertEqual(response.status_code, 400)
        self.assertIn("game_file", response.json())

        response = self.api.post(
            reverse("game-list"), self.upload_data(category_ids=[]), format="multipart"
        )
        self.assertEqual(response.status_code, 400)

    def test_gamer_cannot_create_game(self):
        self.api.force_authenticate(self.gamer)
        response = self.api.post(reverse("game-list"), self.upload_data(), format="multipart")
        self.assertEqual(response.status_code, 403)

    def test_edit_without_files_keeps_existing_files(self):
        self.api.force_authenticate(self.developer)
        old_cover, old_file = self.draft.cover_image.name, self.draft.game_file.name
        response = self.api.patch(
            reverse("game-detail", args=[self.draft.pk]),
            {"title": "Renamed", "price": "0", "category_ids": [self.puzzle.pk]},
            format="multipart",
        )
        self.assertEqual(response.status_code, 200, response.content)
        self.draft.refresh_from_db()
        self.assertEqual(self.draft.title, "Renamed")
        self.assertEqual(str(self.draft.price), "0.00")
        self.assertEqual(self.draft.cover_image.name, old_cover)
        self.assertEqual(self.draft.game_file.name, old_file)
        self.assertEqual(list(self.draft.categories.all()), [self.puzzle])

    def test_publish_and_unpublish_with_json_patch(self):
        self.api.force_authenticate(self.developer)
        url = reverse("game-detail", args=[self.draft.pk])
        response = self.api.patch(url, {"is_published": True}, format="json")
        self.assertTrue(response.json()["is_published"])
        response = self.api.patch(url, {"is_published": False}, format="json")
        self.assertFalse(response.json()["is_published"])

    def test_cannot_edit_or_delete_another_developers_game(self):
        self.api.force_authenticate(self.developer)
        url = reverse("game-detail", args=[self.not_mine.pk])
        self.assertEqual(self.api.patch(url, {"title": "Hacked"}, format="json").status_code, 404)
        self.assertEqual(self.api.delete(url).status_code, 404)
        self.assertTrue(Game.objects.filter(pk=self.not_mine.pk, title="Someone Else").exists())

    def test_delete_own_game(self):
        self.api.force_authenticate(self.developer)
        response = self.api.delete(reverse("game-detail", args=[self.draft.pk]))
        self.assertEqual(response.status_code, 204)
        self.assertFalse(Game.objects.filter(pk=self.draft.pk).exists())

    # --- game file validation ----------------------------------------------

    def test_create_rejects_non_zip_extension(self):
        self.api.force_authenticate(self.developer)
        data = self.upload_data(
            game_file=SimpleUploadedFile("build.exe", zip_bytes(), content_type="application/octet-stream")
        )
        response = self.api.post(reverse("game-list"), data, format="multipart")
        self.assertEqual(response.status_code, 400)
        self.assertIn(".zip archive", str(response.data["game_file"][0]))

    def test_create_rejects_file_that_is_not_really_a_zip(self):
        self.api.force_authenticate(self.developer)
        data = self.upload_data(
            game_file=SimpleUploadedFile("build.zip", b"not a zip at all", content_type="application/zip")
        )
        response = self.api.post(reverse("game-list"), data, format="multipart")
        self.assertEqual(response.status_code, 400)
        self.assertIn("not a valid .zip", str(response.data["game_file"][0]))

    @override_settings(GAME_FILE_MAX_BYTES=1024 * 1024)
    def test_create_rejects_file_over_size_limit(self):
        self.api.force_authenticate(self.developer)
        big = SimpleUploadedFile("build.zip", zip_bytes(b"x" * (1024 * 1024 + 10)), content_type="application/zip")
        response = self.api.post(reverse("game-list"), self.upload_data(game_file=big), format="multipart")
        self.assertEqual(response.status_code, 400)
        self.assertIn("1 MB or smaller", str(response.data["game_file"][0]))

    def test_edit_rejects_invalid_replacement_file(self):
        self.api.force_authenticate(self.developer)
        response = self.api.patch(
            reverse("game-detail", args=[self.draft.pk]),
            {"game_file": SimpleUploadedFile("build.zip", b"nope", content_type="application/zip")},
            format="multipart",
        )
        self.assertEqual(response.status_code, 400)

    def test_valid_zip_is_stored_intact(self):
        self.api.force_authenticate(self.developer)
        content = zip_bytes(b"real build")
        data = self.upload_data(game_file=SimpleUploadedFile("build.zip", content, content_type="application/zip"))
        response = self.api.post(reverse("game-list"), data, format="multipart")
        self.assertEqual(response.status_code, 201)
        game = Game.objects.get(pk=response.data["id"])
        with game.game_file.open("rb") as stored:
            self.assertEqual(stored.read(), content)


FRANKFURTER_RESPONSE = {
    "amount": 1.0,
    "base": "AUD",
    "date": "2026-09-25",
    "rates": {"USD": 0.70302, "EUR": 0.61652, "JPY": 110.79, "GBP": 0.53049},
}


def fake_urlopen(payload):
    """Build a stand-in for urlopen() that returns payload as a JSON response."""
    import io
    import json

    def _urlopen(request, timeout=None):
        return io.BytesIO(json.dumps(payload).encode())

    return _urlopen


class CurrencyTests(TestCase):
    """External API: Frankfurter exchange rates (network access is always mocked)."""

    def setUp(self):
        from django.core.cache import cache

        cache.clear()
        self.addCleanup(cache.clear)
        self.client = APIClient()
        self.url = reverse("api-currency-rates")

    def test_rates_endpoint_is_public_and_returns_supported_currencies(self):
        from unittest.mock import patch

        with patch("backend.currency.urlopen", fake_urlopen(FRANKFURTER_RESPONSE)):
            response = self.client.get(self.url)

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data["base"], "AUD")
        self.assertEqual(response.data["date"], "2026-09-25")
        self.assertEqual(response.data["rates"]["AUD"], "1")
        self.assertEqual(response.data["rates"]["USD"], "0.70302")
        self.assertIn("CNY", response.data["supported"])

    def test_rates_are_cached_between_requests(self):
        from unittest.mock import patch

        with patch("backend.currency.urlopen", side_effect=fake_urlopen(FRANKFURTER_RESPONSE)) as mocked:
            self.client.get(self.url)
            self.client.get(self.url)
        self.assertEqual(mocked.call_count, 1)

    def test_outage_serves_stale_rates(self):
        from unittest.mock import patch
        from urllib.error import URLError

        from django.core.cache import cache

        from backend import currency

        with patch("backend.currency.urlopen", fake_urlopen(FRANKFURTER_RESPONSE)):
            self.client.get(self.url)
        cache.delete(currency.CACHE_KEY)  # fresh copy expired, stale copy remains

        with patch("backend.currency.urlopen", side_effect=URLError("down")):
            response = self.client.get(self.url)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data["rates"]["USD"], "0.70302")

    def test_outage_without_cache_returns_503(self):
        from unittest.mock import patch
        from urllib.error import URLError

        with patch("backend.currency.urlopen", side_effect=URLError("down")):
            response = self.client.get(self.url)
        self.assertEqual(response.status_code, 503)
        self.assertIn("detail", response.data)

    def test_malformed_response_returns_503(self):
        from unittest.mock import patch

        with patch("backend.currency.urlopen", fake_urlopen({"message": "not found"})):
            response = self.client.get(self.url)
        self.assertEqual(response.status_code, 503)

    def test_convert_rounds_to_currency_minor_unit(self):
        from decimal import Decimal
        from unittest.mock import patch

        from backend.currency import convert

        with patch("backend.currency.urlopen", fake_urlopen(FRANKFURTER_RESPONSE)):
            self.assertEqual(convert("9.99", "usd"), Decimal("7.02"))
            self.assertEqual(convert("9.99", "JPY"), Decimal("1107"))
            self.assertEqual(convert("9.99", "AUD"), Decimal("9.99"))

    def test_convert_rejects_unsupported_currency(self):
        from backend.currency import convert

        with self.assertRaises(ValueError):
            convert("9.99", "XYZ")

    def test_convert_missing_rate_raises_service_unavailable(self):
        from unittest.mock import patch

        from backend.currency import convert

        # CNY is supported but this response leaves it out.
        with patch("backend.currency.urlopen", fake_urlopen(FRANKFURTER_RESPONSE)):
            with self.assertRaises(CurrencyServiceUnavailable):
                convert("9.99", "CNY")

    def test_oversized_response_returns_503(self):
        from unittest.mock import patch

        from backend import currency

        huge = {**FRANKFURTER_RESPONSE, "padding": "x" * (currency.MAX_RESPONSE_BYTES + 1)}
        with patch("backend.currency.urlopen", fake_urlopen(huge)):
            response = self.client.get(self.url)
        self.assertEqual(response.status_code, 503)

    def test_rates_are_cached_in_the_database(self):
        from unittest.mock import patch

        with patch("backend.currency.urlopen", fake_urlopen(FRANKFURTER_RESPONSE)):
            self.client.get(self.url)
        with connection.cursor() as cursor:
            cursor.execute("SELECT cache_key FROM til_cache")
            keys = {row[0] for row in cursor.fetchall()}
        # Django prefixes each key with ":<version>:".
        self.assertEqual(keys, {":1:currency:rates", ":1:currency:rates:stale"})

    def test_base_template_includes_currency_picker(self):
        response = self.client.get(reverse("home"))
        self.assertContains(response, 'id="currency-picker"')
        self.assertContains(response, self.url)


@override_settings(MEDIA_ROOT=TEST_MEDIA_ROOT, PRIVATE_MEDIA_ROOT=TEST_PRIVATE_MEDIA_ROOT, STRIPE_SECRET_KEY="")
class LibraryTests(TestCase):
    """The "My library" page, the library list and the owner-only download."""

    def setUp(self):
        self.developer = User.objects.create_user(
            username="dev", email="dev@example.test", display_name="Studio Dev",
            role=User.Role.DEVELOPER, password="StrongPass123!",
        )
        self.gamer = User.objects.create_user(
            username="gamer", email="gamer@example.test", display_name="Gamer",
            password="StrongPass123!",
        )
        self.other_gamer = User.objects.create_user(
            username="other", email="other@example.test", display_name="Other",
            password="StrongPass123!",
        )
        self.action = Category.objects.create(name="Action")
        self.owned = self.make_game("Owned Game", b"owned build")
        self.not_owned = self.make_game("Not Owned", b"other build")
        self.owned.categories.add(self.action)
        Library.objects.create(user=self.gamer, game=self.owned)
        self.api = APIClient()

    def make_game(self, title, file_bytes):
        return Game.objects.create(
            developer=self.developer, title=title, description="A game.", price="9.99",
            cover_image=SimpleUploadedFile("cover.gif", TINY_GIF, content_type="image/gif"),
            game_file=SimpleUploadedFile("build.zip", file_bytes, content_type="application/zip"),
            is_published=True,
        )

    def download_url(self, game):
        return reverse("api-library-download", args=[game.pk])

    def test_page_requires_login(self):
        response = self.client.get(reverse("library"))
        self.assertRedirects(response, f"{reverse('login')}?next={reverse('library')}")

    def test_page_renders_for_signed_in_user(self):
        self.client.force_login(self.gamer)
        response = self.client.get(reverse("library"))
        self.assertContains(response, 'id="library"')
        self.assertContains(response, reverse("api-library"))
        self.assertContains(response, "backend/js/library.js")

    def test_gamer_nav_links_to_library(self):
        self.client.force_login(self.gamer)
        response = self.client.get(reverse("home"))
        self.assertContains(response, f'href="{reverse("library")}"')

    def test_list_requires_login(self):
        self.assertEqual(self.api.get(reverse("api-library")).status_code, 403)

    def test_list_returns_only_the_callers_games(self):
        self.api.force_authenticate(self.gamer)
        response = self.api.get(reverse("api-library"))
        self.assertEqual(response.status_code, 200)
        self.assertEqual([entry["game"]["title"] for entry in response.data], ["Owned Game"])
        entry = response.data[0]
        self.assertEqual(entry["game"]["developer_name"], "Studio Dev")
        self.assertEqual(entry["game"]["categories"][0]["name"], "Action")
        self.assertEqual(entry["download_url"], self.download_url(self.owned))
        self.assertNotIn("game_file", entry["game"])

    def test_list_is_empty_for_user_with_no_games(self):
        self.api.force_authenticate(self.other_gamer)
        self.assertEqual(self.api.get(reverse("api-library")).data, [])

    def test_list_newest_purchase_first(self):
        Library.objects.create(user=self.gamer, game=self.not_owned)
        self.api.force_authenticate(self.gamer)
        titles = [entry["game"]["title"] for entry in self.api.get(reverse("api-library")).data]
        self.assertEqual(titles, ["Not Owned", "Owned Game"])

    def test_owner_downloads_file_as_attachment(self):
        self.client.force_login(self.gamer)
        response = self.client.get(self.download_url(self.owned))
        self.assertEqual(response.status_code, 200)
        self.assertIn("attachment", response["Content-Disposition"])
        self.assertEqual(b"".join(response.streaming_content), b"owned build")

    def test_owner_keeps_access_after_game_is_unpublished(self):
        Game.objects.filter(pk=self.owned.pk).update(is_published=False)
        self.client.force_login(self.gamer)
        titles = [entry["game"]["title"] for entry in self.client.get(reverse("api-library")).json()]
        self.assertEqual(titles, ["Owned Game"])
        response = self.client.get(self.download_url(self.owned))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(b"".join(response.streaming_content), b"owned build")

    def test_page_has_game_count_element(self):
        self.client.force_login(self.gamer)
        self.assertContains(self.client.get(reverse("library")), 'id="library-count"')

    def test_non_owner_gets_404(self):
        self.api.force_authenticate(self.gamer)
        response = self.api.get(self.download_url(self.not_owned))
        self.assertEqual(response.status_code, 404)
        self.assertEqual(response.data["detail"], "This game is not in your library.")

    def test_developer_cannot_download_without_owning(self):
        self.client.force_login(self.developer)
        self.assertEqual(self.client.get(self.download_url(self.owned)).status_code, 404)

    def test_download_requires_login(self):
        self.assertEqual(self.api.get(self.download_url(self.owned)).status_code, 403)

    def test_unknown_game_gets_404(self):
        self.client.force_login(self.gamer)
        self.assertEqual(self.client.get(reverse("api-library-download", args=[99999])).status_code, 404)

    def test_game_without_file(self):
        Game.objects.filter(pk=self.owned.pk).update(game_file="")
        self.api.force_authenticate(self.gamer)
        self.assertIsNone(self.api.get(reverse("api-library")).data[0]["download_url"])
        response = self.api.get(self.download_url(self.owned))
        self.assertEqual(response.status_code, 404)
        self.assertIn("not uploaded", response.data["detail"])

    def test_file_missing_from_storage(self):
        self.owned.game_file.storage.delete(self.owned.game_file.name)
        self.api.force_authenticate(self.gamer)
        response = self.api.get(self.download_url(self.owned))
        self.assertEqual(response.status_code, 404)
        self.assertIn("missing", response.data["detail"])

    def test_game_file_is_stored_outside_media_root(self):
        path = os.path.realpath(self.owned.game_file.path)
        private_root = os.path.realpath(TEST_PRIVATE_MEDIA_ROOT)
        self.assertEqual(os.path.commonpath([path, private_root]), private_root)
        self.assertTrue(os.path.isfile(path))
        self.assertFalse(os.path.exists(os.path.join(TEST_MEDIA_ROOT, self.owned.game_file.name)))

    def test_media_route_cannot_serve_game_files(self):
        # The DEBUG /media/ route is django.views.static.serve over MEDIA_ROOT.
        request = RequestFactory().get("/media/" + self.owned.game_file.name)
        with self.assertRaises(Http404):
            serve(request, self.owned.game_file.name, document_root=settings.MEDIA_ROOT)

    def test_migration_moves_old_uploads_out_of_media(self):
        # Before this change the file was saved under MEDIA_ROOT with the same name.
        name = self.owned.game_file.name
        old = os.path.join(TEST_MEDIA_ROOT, name)
        os.makedirs(os.path.dirname(old), exist_ok=True)
        shutil.move(self.owned.game_file.path, old)

        import_module("backend.migrations.0004_private_game_files").move_to_private(apps, None)

        self.assertFalse(os.path.exists(old))
        self.client.force_login(self.gamer)
        response = self.client.get(self.download_url(self.owned))
        self.assertEqual(b"".join(response.streaming_content), b"owned build")

    def test_paying_for_an_order_adds_the_game_to_the_library(self):
        Library.objects.all().delete()
        order = Order.objects.create(user=self.gamer, game=self.owned, amount_payable="9.99")
        self.api.force_authenticate(self.gamer)
        with patch("backend.views.process_payment", return_value={"outcome": "success", "payment_provider_ref": "pi_test"}):
            self.api.post(reverse("order-pay", args=[order.pk]))
        titles = [entry["game"]["title"] for entry in self.api.get(reverse("api-library")).data]
        self.assertEqual(titles, ["Owned Game"])


# STRIPE_SECRET_KEY="" keeps these on the mock payment path regardless of a key in .env
@override_settings(MEDIA_ROOT=TEST_MEDIA_ROOT, PRIVATE_MEDIA_ROOT=TEST_PRIVATE_MEDIA_ROOT, STRIPE_SECRET_KEY="")
class CartTests(APITestCase):

    def create_test_image(self):
        image = Image.new("RGB", (100, 100), "black")
        buf = BytesIO()
        image.save(buf, format="JPEG")
        buf.seek(0)
        return SimpleUploadedFile("cover.jpg", buf.read(), content_type="image/jpeg")

    def make_game(self, title, price, published=True):
        game = Game.objects.create(
            title=title,
            description="test game",
            price=price,
            developer=self.developer,
            is_published=published,
            cover_image=self.create_test_image(),
            game_file=SimpleUploadedFile("build.zip", zip_bytes(), content_type="application/zip"),
        )
        game.categories.add(self.category)
        return game

    def setUp(self):
        self.developer = User.objects.create_user(
            username="dev", email="dev@test.com", password="password123",
            role="developer", display_name="Dev",
        )
        self.gamer = User.objects.create_user(
            username="gamer", email="gamer@test.com", password="password123",
            role="gamer", display_name="Gamer",
        )
        self.gamer2 = User.objects.create_user(
            username="gamer2", email="gamer2@test.com", password="password123",
            role="gamer", display_name="Gamer Two",
        )
        self.category = Category.objects.create(name="Action")
        self.game1 = self.make_game("Game One", 12.50)
        self.game2 = self.make_game("Game Two", 19.99)
        self.client.force_authenticate(user=self.gamer)

    # --- ADD ---
    def test_add_game_to_cart(self):
        response = self.client.post("/api/cart/items/", {"game_id": self.game1.id}, format="json")
        self.assertEqual(response.status_code, 201)
        self.assertTrue(CartItem.objects.filter(cart__user=self.gamer, game=self.game1).exists())

    def test_add_rejects_already_owned_game(self):
        Library.objects.create(user=self.gamer, game=self.game1)
        response = self.client.post("/api/cart/items/", {"game_id": self.game1.id}, format="json")
        self.assertEqual(response.status_code, 400)
        self.assertFalse(CartItem.objects.filter(cart__user=self.gamer, game=self.game1).exists())

    def test_add_rejects_duplicate_in_cart(self):
        self.client.post("/api/cart/items/", {"game_id": self.game1.id}, format="json")
        response = self.client.post("/api/cart/items/", {"game_id": self.game1.id}, format="json")
        self.assertEqual(response.status_code, 400)
        self.assertEqual(CartItem.objects.filter(cart__user=self.gamer, game=self.game1).count(), 1)

    def test_add_rejects_unpublished_game(self):
        hidden = self.make_game("Hidden Game", 9.99, published=False)
        response = self.client.post("/api/cart/items/", {"game_id": hidden.id}, format="json")
        self.assertEqual(response.status_code, 400)
        self.assertFalse(CartItem.objects.filter(cart__user=self.gamer, game=hidden).exists())

    # --- VIEW ---
    def test_view_cart_lists_items_with_game(self):
        cart = Cart.objects.create(user=self.gamer)
        CartItem.objects.create(cart=cart, game=self.game1)
        response = self.client.get("/api/cart/items/")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(response.data), 1)
        self.assertEqual(response.data[0]["game"]["title"], "Game One")

    def test_view_cart_only_shows_own_items(self):
        other_cart = Cart.objects.create(user=self.gamer2)
        CartItem.objects.create(cart=other_cart, game=self.game1)
        cart = Cart.objects.create(user=self.gamer)
        CartItem.objects.create(cart=cart, game=self.game2)
        response = self.client.get("/api/cart/items/")
        self.assertEqual(len(response.data), 1)
        self.assertEqual(response.data[0]["game"]["title"], "Game Two")

    # --- REMOVE ---
    def test_remove_item_from_cart(self):
        cart = Cart.objects.create(user=self.gamer)
        item = CartItem.objects.create(cart=cart, game=self.game1)
        response = self.client.delete(f"/api/cart/items/{item.id}/")
        self.assertEqual(response.status_code, 204)
        self.assertFalse(CartItem.objects.filter(id=item.id).exists())

    def test_cannot_remove_another_users_item(self):
        other_cart = Cart.objects.create(user=self.gamer2)
        item = CartItem.objects.create(cart=other_cart, game=self.game1)
        response = self.client.delete(f"/api/cart/items/{item.id}/")
        self.assertEqual(response.status_code, 404)
        self.assertTrue(CartItem.objects.filter(id=item.id).exists())

    # --- CHECKOUT ---  (mock backend.views.process_payment)
    @patch("backend.views.process_payment")
    def test_checkout_creates_order_per_game(self, mock_pay):
        mock_pay.return_value = {"outcome": "success", "payment_provider_ref": "pi_test"}

        cart = Cart.objects.create(user=self.gamer)
        CartItem.objects.create(cart=cart, game=self.game1)
        CartItem.objects.create(cart=cart, game=self.game2)

        response = self.client.post("/api/cart/items/checkout/")

        self.assertEqual(response.status_code, 201)
        self.assertEqual(Order.objects.filter(user=self.gamer).count(), 2)
        amounts = sorted(str(o.amount_payable) for o in Order.objects.filter(user=self.gamer))
        self.assertEqual(amounts, ["12.50", "19.99"])


    @patch("backend.views.process_payment")
    def test_checkout_grants_library_and_clears_cart(self, mock_pay):
        mock_pay.return_value = {"outcome": "success", "payment_provider_ref": "pi_test"}

        cart = Cart.objects.create(user=self.gamer)
        CartItem.objects.create(cart=cart, game=self.game1)

        response = self.client.post("/api/cart/items/checkout/")

        self.assertEqual(response.status_code, 201)
        self.assertTrue(Library.objects.filter(user=self.gamer, game=self.game1).exists())
        self.assertEqual(CartItem.objects.filter(cart__user=self.gamer).count(), 0)


    @patch("backend.views.process_payment")
    def test_checkout_charges_total_once(self, mock_pay):
        mock_pay.return_value = {"outcome": "success", "payment_provider_ref": "pi_test"}

        cart = Cart.objects.create(user=self.gamer)
        CartItem.objects.create(cart=cart, game=self.game1)
        CartItem.objects.create(cart=cart, game=self.game2)

        self.client.post("/api/cart/items/checkout/")

        mock_pay.assert_called_once()
        stub = mock_pay.call_args.args[0]
        self.assertEqual(stub.amount_payable, Decimal("12.50") + Decimal("19.99"))


    def test_checkout_empty_cart_returns_400(self):
        response = self.client.post("/api/cart/items/checkout/")
        self.assertEqual(response.status_code, 400)



    @patch("backend.views.process_payment")
    def test_checkout_payment_failure_keeps_cart(self, mock_pay):
        mock_pay.return_value = {"outcome": "failure", "payment_provider_ref": "pi_test"}

        cart = Cart.objects.create(user=self.gamer)
        CartItem.objects.create(cart=cart, game=self.game1)
        CartItem.objects.create(cart=cart, game=self.game2)

        response = self.client.post("/api/cart/items/checkout/")

        self.assertEqual(response.status_code, 402)

        self.assertEqual(Order.objects.filter(user=self.gamer).count(), 0)
        self.assertEqual(CartItem.objects.filter(cart__user=self.gamer).count(), 2)
        self.assertEqual(Library.objects.filter(user=self.gamer).count(), 0)


    @patch("backend.views.process_payment")
    def test_checkout_does_not_charge_for_already_owned_game(self, mock_pay):
        # game1 was bought elsewhere after being added to the cart, so it must not be charged again
        mock_pay.return_value = {"outcome": "success", "payment_provider_ref": "pi_test"}

        cart = Cart.objects.create(user=self.gamer)
        CartItem.objects.create(cart=cart, game=self.game1)
        Library.objects.create(user=self.gamer, game=self.game1)

        response = self.client.post("/api/cart/items/checkout/")

        self.assertEqual(response.status_code, 409)
        mock_pay.assert_not_called()
        self.assertEqual(Order.objects.filter(user=self.gamer).count(), 0)
        # the owned item is cleared out of the cart
        self.assertFalse(CartItem.objects.filter(cart__user=self.gamer, game=self.game1).exists())


    @patch("backend.views.process_payment")
    def test_checkout_removes_unpublished_game(self, mock_pay):
        mock_pay.return_value = {"outcome": "success", "payment_provider_ref": "pi_test"}

        cart = Cart.objects.create(user=self.gamer)
        item = CartItem.objects.create(cart=cart, game=self.game1)
        self.game1.is_published = False
        self.game1.save()

        response = self.client.post("/api/cart/items/checkout/")

        self.assertEqual(response.status_code, 409)
        mock_pay.assert_not_called()
        self.assertFalse(CartItem.objects.filter(id=item.id).exists())


    @patch("backend.views.process_payment")
    def test_checkout_charges_only_valid_items_after_restock(self, mock_pay):
        # one owned item is dropped and the user re-checks out, now only the valid game is charged
        mock_pay.return_value = {"outcome": "success", "payment_provider_ref": "pi_test"}

        cart = Cart.objects.create(user=self.gamer)
        CartItem.objects.create(cart=cart, game=self.game1)
        CartItem.objects.create(cart=cart, game=self.game2)
        Library.objects.create(user=self.gamer, game=self.game1)

        first = self.client.post("/api/cart/items/checkout/")
        self.assertEqual(first.status_code, 409)

        second = self.client.post("/api/cart/items/checkout/")
        self.assertEqual(second.status_code, 201)
        self.assertEqual(Order.objects.filter(user=self.gamer).count(), 1)
        order = Order.objects.get(user=self.gamer)
        self.assertEqual(order.game, self.game2)


    @patch("backend.views.refund_payment")
    @patch("backend.views.process_payment")
    def test_checkout_reverses_charge_when_recording_fails(self, mock_pay, mock_refund):
        # the card is charged but recording the orders blows up, so the charge must be reversed
        mock_pay.return_value = {"outcome": "success", "payment_provider_ref": "pi_test"}

        cart = Cart.objects.create(user=self.gamer)
        CartItem.objects.create(cart=cart, game=self.game1)
        CartItem.objects.create(cart=cart, game=self.game2)

        with patch("backend.views.Transaction.objects.create", side_effect=Exception("db down")):
            response = self.client.post("/api/cart/items/checkout/")

        self.assertEqual(response.status_code, 500)
        mock_refund.assert_called_once()
        # rolled back: nothing recorded, cart untouched
        self.assertEqual(Order.objects.filter(user=self.gamer).count(), 0)
        self.assertEqual(Library.objects.filter(user=self.gamer).count(), 0)
        self.assertEqual(CartItem.objects.filter(cart__user=self.gamer).count(), 2)


@override_settings(MEDIA_ROOT=TEST_MEDIA_ROOT, PRIVATE_MEDIA_ROOT=TEST_PRIVATE_MEDIA_ROOT)
class ProfileTests(TestCase):
    """Settings page, GET/PATCH /api/profile/, and the header account menu."""

    def setUp(self):
        self.user = User.objects.create_user(
            username="gamer", email="gamer@example.test", display_name="Gamer One",
            password="StrongPass123!",
        )
        self.api = APIClient()
        self.api.force_authenticate(self.user)
        self.url = reverse("api-profile")

    def image(self, name="me.gif"):
        return SimpleUploadedFile(name, TINY_GIF, content_type="image/gif")

    # --- page and header ---------------------------------------------------

    def test_page_requires_login(self):
        response = self.client.get(reverse("profile"))
        self.assertRedirects(response, f"{reverse('login')}?next={reverse('profile')}")

    def test_page_shows_current_values(self):
        self.client.force_login(self.user)
        response = self.client.get(reverse("profile"))
        self.assertContains(response, 'value="Gamer One"')
        self.assertContains(response, '<option value="AUD" selected>')
        self.assertContains(response, "backend/js/profile.js")

    def test_signed_in_header_links_to_settings_and_saves_currency(self):
        self.client.force_login(self.user)
        response = self.client.get(reverse("home"))
        self.assertContains(response, f'href="{reverse("profile")}"')
        self.assertContains(response, f'data-profile-endpoint="{self.url}"')

    def test_signed_out_currency_picker_is_browser_only(self):
        response = self.client.get(reverse("home"))
        self.assertContains(response, 'id="currency-picker"')
        self.assertNotContains(response, "data-profile-endpoint")

    # --- API -----------------------------------------------------------------

    def test_api_requires_login(self):
        self.assertEqual(APIClient().get(self.url).status_code, 403)

    def test_get_returns_own_profile(self):
        data = self.api.get(self.url).data
        self.assertEqual(data["username"], "gamer")
        self.assertEqual(data["preferred_currency"], "AUD")
        self.assertIsNone(data["profile_image"])

    def test_update_display_name_and_currency(self):
        response = self.api.patch(self.url, {"display_name": "  New Name ", "preferred_currency": "JPY"}, format="json")
        self.assertEqual(response.status_code, 200)
        self.user.refresh_from_db()
        self.assertEqual(self.user.display_name, "New Name")
        self.assertEqual(self.user.preferred_currency, "JPY")

    def test_rejects_unsupported_currency(self):
        response = self.api.patch(self.url, {"preferred_currency": "XYZ"}, format="json")
        self.assertEqual(response.status_code, 400)
        self.assertIn("preferred_currency", response.data)

    def test_rejects_blank_display_name(self):
        response = self.api.patch(self.url, {"display_name": "   "}, format="json")
        self.assertEqual(response.status_code, 400)

    def test_read_only_fields_cannot_be_changed(self):
        self.api.patch(self.url, {"username": "hacker", "email": "x@x.test", "role": "developer"}, format="json")
        self.user.refresh_from_db()
        self.assertEqual((self.user.username, self.user.email, self.user.role), ("gamer", "gamer@example.test", "gamer"))

    def test_upload_and_remove_profile_image(self):
        response = self.api.patch(self.url, {"profile_image": self.image()}, format="multipart")
        self.assertEqual(response.status_code, 200)
        self.user.refresh_from_db()
        stored_name = self.user.profile_image.name
        self.assertTrue(self.user.profile_image.storage.exists(stored_name))

        response = self.api.patch(self.url, {"remove_profile_image": "true"}, format="multipart")
        self.assertEqual(response.status_code, 200)
        self.assertIsNone(response.data["profile_image"])
        self.user.refresh_from_db()
        self.assertFalse(self.user.profile_image)
        self.assertFalse(self.user.profile_image.storage.exists(stored_name))

    def test_rejects_file_that_is_not_an_image(self):
        bad = SimpleUploadedFile("me.gif", b"not an image", content_type="image/gif")
        response = self.api.patch(self.url, {"profile_image": bad}, format="multipart")
        self.assertEqual(response.status_code, 400)

    @patch("backend.serializers.PROFILE_IMAGE_MAX_BYTES", 10)
    def test_rejects_oversized_image(self):
        response = self.api.patch(self.url, {"profile_image": self.image()}, format="multipart")
        self.assertEqual(response.status_code, 400)
        self.assertIn("5 MB", str(response.data["profile_image"][0]))

    @patch("backend.serializers.PROFILE_IMAGE_MAX_PIXELS", 0)
    def test_rejects_image_with_too_many_pixels(self):
        response = self.api.patch(self.url, {"profile_image": self.image()}, format="multipart")
        self.assertEqual(response.status_code, 400)
        self.assertIn("pixels", str(response.data["profile_image"][0]))

    def test_new_orders_use_the_saved_currency(self):
        developer = User.objects.create_user(
            username="dev", email="dev@example.test", display_name="Dev",
            role=User.Role.DEVELOPER, password="StrongPass123!",
        )
        game = Game.objects.create(
            developer=developer, title="Priced Game", description="A game.", price="10.00",
            cover_image=self.image("cover.gif"),
            game_file=SimpleUploadedFile("build.zip", zip_bytes(), content_type="application/zip"),
            is_published=True,
        )
        self.api.patch(self.url, {"preferred_currency": "USD"}, format="json")
        rates = {"base": "AUD", "date": "2026-10-12", "rates": {"AUD": "1", "USD": "0.70"}}
        with patch("backend.currency.get_rates", return_value=rates):
            response = self.api.post(reverse("order-list"), {"game": game.pk}, format="json")
        self.assertEqual(response.status_code, 201)
        order = Order.objects.get(pk=response.data["id"])
        self.assertEqual((order.currency, str(order.amount_payable)), ("USD", "7.00"))


@override_settings(EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend")
class PasswordComplexityTests(TestCase):
    def setUp(self):
        self.client = APIClient()

    def register(self, password):
        return self.client.post(
            reverse("api-register"),
            {
                "username": "new_gamer",
                "email": "new@example.test",
                "display_name": "New Gamer",
                "role": User.Role.GAMER,
                "password": password,
            },
            format="json",
        )

    def test_validator_lists_every_missing_character_type(self):
        from django.core.exceptions import ValidationError

        from .validators import PasswordComplexityValidator

        with self.assertRaises(ValidationError) as caught:
            PasswordComplexityValidator().validate("lowercaseonly")
        message = caught.exception.messages[0]
        for part in ("uppercase letter", "digit", "symbol"):
            self.assertIn(part, message)
        self.assertNotIn("lowercase letter", message)
        PasswordComplexityValidator().validate("Str0ng!pass")  # does not raise

    def test_api_register_rejects_password_without_symbol(self):
        response = self.register("StrongPass123")
        self.assertEqual(response.status_code, 400)
        self.assertIn("symbol", str(response.data["password"]))
        self.assertFalse(User.objects.filter(username="new_gamer").exists())

    def test_api_register_accepts_complex_password(self):
        self.assertEqual(self.register("StrongPass123!").status_code, 201)

    def test_browser_register_shows_complexity_error(self):
        response = self.client.post(
            reverse("register"),
            {
                "username": "new_gamer",
                "email": "new@example.test",
                "display_name": "New Gamer",
                "role": User.Role.GAMER,
                "password1": "STRONGPASS123!",
                "password2": "STRONGPASS123!",
            },
        )
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "lowercase letter")

    def test_register_page_explains_the_rules(self):
        self.assertContains(self.client.get(reverse("register")), 'id="password-rules"')

    def test_password_reset_confirm_enforces_complexity(self):
        user = User.objects.create_user(
            username="reset", email="reset@example.test",
            display_name="Reset", password="OldStrongPass123!",
        )
        response = self.client.post(
            reverse("api-password-reset-confirm"),
            {
                "uid": urlsafe_base64_encode(force_bytes(user.pk)),
                "token": default_token_generator.make_token(user),
                "new_password": "nouppercase123!",
            },
            format="json",
        )
        self.assertEqual(response.status_code, 400)
        user.refresh_from_db()
        self.assertTrue(user.check_password("OldStrongPass123!"))


@override_settings(EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend")
class EmailVerificationTests(TestCase):
    def setUp(self):
        self.client = APIClient()

    def test_registration_code_verifies_the_email(self):
        response = self.client.post(
            reverse("api-register"),
            {
                "username": "new_gamer",
                "email": "new@example.test",
                "display_name": "New Gamer",
                "role": User.Role.GAMER,
                "password": "StrongPass123!",
            },
            format="json",
        )
        user = User.objects.get(username="new_gamer")
        self.assertFalse(user.email_verified)
        self.assertIn("Verify", mail.outbox[-1].subject)

        verify = self.client.post(
            reverse("api-verify-login"),
            {"challenge_id": response.data["challenge_id"], "code": latest_otp()},
            format="json",
        )
        self.assertEqual(verify.status_code, 200)
        user.refresh_from_db()
        self.assertTrue(user.email_verified)

    def test_wrong_code_does_not_verify(self):
        user = User.objects.create_user(
            username="gamer", email="gamer@example.test",
            display_name="Gamer", password="StrongPass123!",
        )
        challenge = bind_challenge(self.client, issue_email_otp(user))
        wrong_code = "000000" if latest_otp() != "000000" else "111111"
        self.client.post(
            reverse("api-verify-login"),
            {"challenge_id": str(challenge.id), "code": wrong_code},
            format="json",
        )
        user.refresh_from_db()
        self.assertFalse(user.email_verified)

    def test_unverified_user_still_needs_the_code_to_sign_in(self):
        User.objects.create_user(
            username="gamer", email="gamer@example.test",
            display_name="Gamer", password="StrongPass123!",
        )
        response = self.client.post(
            reverse("api-login"),
            {"username": "gamer", "password": "StrongPass123!"},
            format="json",
        )
        self.assertEqual(response.status_code, 202)
        self.assertTrue(response.data["mfa_required"])
        self.assertNotIn("_auth_user_id", self.client.session)
        self.assertIn("Verify", mail.outbox[-1].subject)

    def test_verified_user_gets_a_sign_in_email(self):
        user = User.objects.create_user(
            username="gamer", email="gamer@example.test",
            display_name="Gamer", password="StrongPass123!", email_verified=True,
        )
        issue_email_otp(user)
        self.assertEqual(mail.outbox[-1].subject, "Your TIL Store sign-in code")

    def test_migration_marks_existing_users_verified(self):
        migration = import_module("backend.migrations.0005_email_verified_and_request_limits")
        user = User.objects.create_user(
            username="old", email="old@example.test",
            display_name="Old", password="StrongPass123!",
        )
        migration.mark_existing_users_verified(apps, None)
        user.refresh_from_db()
        self.assertTrue(user.email_verified)


@override_settings(EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend")
class OTPEmailDeliveryTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(
            username="gamer", email="gamer@example.test",
            display_name="Gamer", password="StrongPass123!",
        )

    def test_code_is_sent_as_text_and_html(self):
        issue_email_otp(self.user)
        self.assertEqual(len(mail.outbox), 1)
        message = mail.outbox[0]
        code = latest_otp()
        self.assertRegex(code, r"^\d{6}$")
        self.assertEqual(message.to, ["gamer@example.test"])
        self.assertEqual(message.from_email, settings.DEFAULT_FROM_EMAIL)
        html, mimetype = message.alternatives[0]
        self.assertEqual(mimetype, "text/html")
        self.assertIn(code, html)

    def test_smtp_failure_deletes_challenge_and_returns_503(self):
        import smtplib

        with patch(
            "backend.mfa.EmailMultiAlternatives.send",
            side_effect=smtplib.SMTPAuthenticationError(535, b"bad credentials"),
        ):
            response = self.client.post(
                reverse("api-login"),
                {"username": "gamer", "password": "StrongPass123!"},
                content_type="application/json",
            )
        self.assertEqual(response.status_code, 503)
        self.assertFalse(EmailOTPChallenge.objects.exists())


@override_settings(
    EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend",
    REGISTER_IP_MAX_REQUESTS=2,
    PASSWORD_RESET_IP_MAX_REQUESTS=2,
    REQUEST_LIMIT_WINDOW_SECONDS=3600,
)
class RequestLimitTests(TestCase):
    def setUp(self):
        self.client = APIClient()

    def api_register(self, n, **extra):
        return self.client.post(
            reverse("api-register"),
            {
                "username": f"user{n}",
                "email": f"user{n}@example.test",
                "display_name": f"User {n}",
                "role": User.Role.GAMER,
                "password": "StrongPass123!",
            },
            format="json",
            **extra,
        )

    def test_api_register_is_limited_per_ip(self):
        self.assertEqual(self.api_register(1).status_code, 201)
        self.assertEqual(self.api_register(2).status_code, 201)
        blocked = self.api_register(3)
        self.assertEqual(blocked.status_code, 429)
        self.assertIn("Retry-After", blocked)
        self.assertIn("Too many registration requests", blocked.data["detail"])
        self.assertFalse(User.objects.filter(username="user3").exists())
        # A different address is not affected.
        self.assertEqual(self.api_register(4, REMOTE_ADDR="10.0.0.9").status_code, 201)

    def test_limit_resets_after_the_window(self):
        self.api_register(1)
        self.api_register(2)
        self.assertEqual(self.api_register(3).status_code, 429)
        LoginThrottle.objects.filter(scope=LoginThrottle.Scope.REGISTER).update(
            window_started_at=timezone.now() - timedelta(hours=2),
            locked_until=timezone.now() - timedelta(hours=1),
        )
        self.assertEqual(self.api_register(5).status_code, 201)

    def test_counter_does_not_store_the_raw_ip(self):
        self.api_register(1)
        record = LoginThrottle.objects.get(scope=LoginThrottle.Scope.REGISTER)
        self.assertNotIn("127.0.0.1", record.key_hash)

    def test_browser_register_is_limited(self):
        for _ in range(2):
            self.client.post(reverse("register"), {"username": "x"})
        response = self.client.post(reverse("register"), {"username": "x"})
        self.assertEqual(response.status_code, 429)
        self.assertContains(response, "Too many registration requests", status_code=429)

    def test_api_password_reset_is_limited(self):
        for _ in range(2):
            response = self.client.post(
                reverse("api-password-reset"), {"email": "a@example.test"}, format="json"
            )
            self.assertEqual(response.status_code, 202)
        response = self.client.post(
            reverse("api-password-reset"), {"email": "a@example.test"}, format="json"
        )
        self.assertEqual(response.status_code, 429)
        self.assertIn("Retry-After", response)

    def test_browser_password_reset_is_limited(self):
        for _ in range(2):
            self.client.post(reverse("password-reset"), {"email": "a@example.test"})
        response = self.client.post(reverse("password-reset"), {"email": "a@example.test"})
        self.assertEqual(response.status_code, 429)
        self.assertContains(response, "Too many password reset requests", status_code=429)


class SecretKeySettingsTests(TestCase):
    def run_settings(self, **env):
        import subprocess
        import sys

        full_env = {**os.environ, "DJANGO_SECRET_KEY": "", **env}
        return subprocess.run(
            [sys.executable, "-c", "import til_project.settings"],
            cwd=settings.BASE_DIR, env=full_env, capture_output=True, text=True,
        )

    def test_missing_secret_key_fails_when_debug_is_off(self):
        result = self.run_settings(DJANGO_DEBUG="False")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("DJANGO_SECRET_KEY is not set", result.stderr)

    def test_debug_mode_falls_back_to_dev_key(self):
        self.assertEqual(self.run_settings(DJANGO_DEBUG="True").returncode, 0)


class AuthTemplateTests(TestCase):
    def test_password_reset_uses_the_site_template_not_django_admin(self):
        response = self.client.get(reverse("password-reset"))
        self.assertContains(response, "Reset your password")
        self.assertContains(response, 'id="password-reset-form"')


@override_settings(MEDIA_ROOT=TEST_MEDIA_ROOT, PRIVATE_MEDIA_ROOT=TEST_PRIVATE_MEDIA_ROOT)
class RefundTests(APITestCase):

    def create_test_image(self):
        image = Image.new("RGB", (100, 100), "black")

        image_io = BytesIO()
        image.save(image_io, format="JPEG")
        image_io.seek(0)

        return SimpleUploadedFile(
            name="test.jpg",
            content=image_io.read(),
            content_type="image/jpeg"
        )


    def setUp(self):

        self.developer = User.objects.create_user(
            username="developer1",
            email="developer1@test.com",
            password="password123",
            role="developer",
            display_name="Developer One"
        )

        self.gamer = User.objects.create_user(
            username="gamer1",
            email="gamer1@test.com",
            password="password123",
            role="gamer",
            display_name="Gamer One"
        )

        self.gamer2 = User.objects.create_user(
            username="gamer2",
            email="gamer2@test.com",
            password="password123",
            role="gamer",
            display_name="Gamer Two"
        )

        self.game = Game.objects.create(
            title="Game One",
            description="First test game",
            price=30.00,
            developer=self.developer,
            is_published=True,
            cover_image=self.create_test_image()
        )

        self.client.force_authenticate(user=self.gamer)


    def make_completed_order(self, user=None, ref="pi_test_123"):
        # a game the user has bought: completed order, matching transaction and library row
        user = user or self.gamer
        order = Order.objects.create(
            user=user,
            game=self.game,
            amount_payable=self.game.price,
            currency="AUD",
            status=Order.Status.COMPLETED
        )
        Transaction.objects.create(order=order, outcome="success", payment_provider_ref=ref)
        Library.objects.create(user=user, game=self.game)
        return order


    # REQUEST

    def test_request_refund_creates_request(self):
        order = self.make_completed_order()

        response = self.client.post(
            f"/api/orders/{order.id}/refund/",
            {"reason": "game would not launch"}
        )

        self.assertEqual(response.status_code, 201)

        refund = RefundRequest.objects.get(order=order)
        self.assertEqual(refund.status, RefundRequest.Status.REQUESTED)
        self.assertEqual(refund.reason, "game would not launch")


    def test_request_refund_without_reason(self):
        order = self.make_completed_order()

        response = self.client.post(f"/api/orders/{order.id}/refund/")

        self.assertEqual(response.status_code, 201)
        refund = RefundRequest.objects.get(order=order)
        self.assertEqual(refund.reason, "")


    def test_request_refund_on_pending_order_rejected(self):
        order = Order.objects.create(
            user=self.gamer,
            game=self.game,
            amount_payable=self.game.price,
            currency="AUD",
            status=Order.Status.PENDING
        )

        response = self.client.post(f"/api/orders/{order.id}/refund/")

        self.assertEqual(response.status_code, 400)
        self.assertFalse(RefundRequest.objects.filter(order=order).exists())


    def test_request_refund_twice_rejected(self):
        order = self.make_completed_order()

        response = self.client.post(f"/api/orders/{order.id}/refund/")
        self.assertEqual(response.status_code, 201)

        response = self.client.post(f"/api/orders/{order.id}/refund/")
        self.assertEqual(response.status_code, 400)

        self.assertEqual(RefundRequest.objects.filter(order=order).count(), 1)


    def test_request_refund_on_another_users_order_hidden(self):
        order = self.make_completed_order(user=self.gamer2)

        response = self.client.post(f"/api/orders/{order.id}/refund/")

        self.assertEqual(response.status_code, 404)
        self.assertFalse(RefundRequest.objects.filter(order=order).exists())


    # LIST

    def test_list_own_refunds(self):
        order = self.make_completed_order()
        self.client.post(f"/api/orders/{order.id}/refund/")

        response = self.client.get("/api/refunds/")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(response.data["results"]), 1)


    def test_list_other_users_refunds_hidden(self):
        other_order = self.make_completed_order(user=self.gamer2)
        RefundRequest.objects.create(order=other_order)

        response = self.client.get("/api/refunds/")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(response.data["results"]), 0)


@override_settings(MEDIA_ROOT=TEST_MEDIA_ROOT, PRIVATE_MEDIA_ROOT=TEST_PRIVATE_MEDIA_ROOT)
class CartPageTests(TestCase):
    """The cart page, its navigation link, and the cart list the page loads."""

    def setUp(self):
        self.developer = User.objects.create_user(
            username="dev", email="dev@example.test", display_name="Dev",
            role=User.Role.DEVELOPER, password="StrongPass123!",
        )
        self.gamer = User.objects.create_user(
            username="gamer", email="gamer@example.test", display_name="Gamer",
            password="StrongPass123!",
        )
        self.action = Category.objects.create(name="Action")
        self.api = APIClient()

    def make_game(self, title):
        game = Game.objects.create(
            developer=self.developer, title=title, description="A game.", price="9.99",
            cover_image=SimpleUploadedFile("cover.gif", TINY_GIF, content_type="image/gif"),
            game_file=SimpleUploadedFile("build.zip", zip_bytes(), content_type="application/zip"),
            is_published=True,
        )
        game.categories.add(self.action)
        return game

    def add_to_cart(self, game):
        response = self.api.post(reverse("cart-item-list"), {"game_id": game.pk}, format="json")
        self.assertEqual(response.status_code, 201)

    def test_page_requires_login(self):
        response = self.client.get(reverse("cart"))
        self.assertRedirects(response, f"{reverse('login')}?next={reverse('cart')}")

    def test_page_renders_with_api_endpoints(self):
        self.client.force_login(self.gamer)
        response = self.client.get(reverse("cart"))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, f'data-endpoint="{reverse("cart-item-list")}"')
        self.assertContains(response, f'data-checkout-endpoint="{reverse("cart-item-checkout")}"')
        self.assertContains(response, "backend/js/cart.js")

    def test_nav_shows_cart_link_to_gamers_only(self):
        self.client.force_login(self.gamer)
        self.assertContains(self.client.get(reverse("home")), f'href="{reverse("cart")}"')
        self.client.force_login(self.developer)
        self.assertNotContains(self.client.get(reverse("home")), f'href="{reverse("cart")}"')

    def test_game_page_add_to_cart_uses_the_cart_api(self):
        game = self.make_game("Detail Game")
        response = self.client.get(reverse("game-detail", kwargs={"game_id": game.pk}))
        self.assertContains(response, f'data-cart-endpoint="{reverse("cart-item-list")}"')
        self.assertContains(response, f'data-cart-url="{reverse("cart")}"')

    def test_list_is_newest_first_with_game_details(self):
        self.api.force_authenticate(self.gamer)
        first, second = self.make_game("First"), self.make_game("Second")
        self.add_to_cart(first)
        self.add_to_cart(second)
        data = self.api.get(reverse("cart-item-list")).json()
        self.assertEqual([item["game"]["title"] for item in data], ["Second", "First"])
        self.assertEqual(data[0]["game"]["categories"][0]["name"], "Action")

    def test_list_includes_sale_price_during_a_sale(self):
        # cart.js shows and totals sale_price, which is what checkout charges.
        self.api.force_authenticate(self.gamer)
        self.add_to_cart(self.make_game("Discounted"))
        self.assertIsNone(self.api.get(reverse("cart-item-list")).json()[0]["game"]["sale_price"])
        Sale.objects.create(name="Spring", percent_off=20, is_active=True, activated_at=timezone.now())
        game = self.api.get(reverse("cart-item-list")).json()[0]["game"]
        self.assertEqual((game["price"], game["sale_price"]), ("9.99", "7.99"))

    def test_list_query_count_does_not_grow_with_items(self):
        self.api.force_authenticate(self.gamer)
        self.add_to_cart(self.make_game("Only"))
        with CaptureQueriesContext(connection) as before:
            self.api.get(reverse("cart-item-list"))
        for i in range(4):
            self.add_to_cart(self.make_game(f"Extra {i}"))
        with CaptureQueriesContext(connection) as after:
            response = self.api.get(reverse("cart-item-list"))
        self.assertEqual(len(response.json()), 5)
        self.assertEqual(len(after.captured_queries), len(before.captured_queries))


@override_settings(STRIPE_SECRET_KEY="")   # mock payment path regardless of a key in .env
class SaleTests(APITestCase):

    def create_test_image(self):
        image = Image.new("RGB", (100, 100), "black")

        image_io = BytesIO()
        image.save(image_io, format="JPEG")
        image_io.seek(0)

        return SimpleUploadedFile(
            name="test.jpg",
            content=image_io.read(),
            content_type="image/jpeg"
        )


    def setUp(self):

        self.developer = User.objects.create_user(
            username="developer1",
            email="developer1@test.com",
            password="password123",
            role="developer",
            display_name="Developer One"
        )

        self.gamer = User.objects.create_user(
            username="gamer1",
            email="gamer1@test.com",
            password="password123",
            role="gamer",
            display_name="Gamer One"
        )

        self.admin = User.objects.create_user(
            username="admin1",
            email="admin1@test.com",
            password="password123",
            role="gamer",
            display_name="Admin One",
            is_staff=True
        )

        self.game = Game.objects.create(
            title="Game One",
            description="First test game",
            price=20.00,
            developer=self.developer,
            is_published=True,
            cover_image=self.create_test_image()
        )

        from django.contrib.auth.models import Group
        admin_group, _ = Group.objects.get_or_create(name="Admins")
        self.admin.groups.add(admin_group)


    def start_sale(self, percent=25):
        return Sale.objects.create(name="Spring Sale", percent_off=percent, is_active=True)


    # CURRENT

    def test_current_sale_is_null_when_none_running(self):
        response = self.client.get("/api/sales/current/")

        self.assertEqual(response.status_code, 200)
        self.assertIsNone(response.data["sale"])


    def test_current_sale_returns_the_active_sale(self):
        self.start_sale(percent=25)

        response = self.client.get("/api/sales/current/")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data["sale"]["name"], "Spring Sale")
        self.assertEqual(response.data["sale"]["percent_off"], 25)


    # START

    def test_gamer_cannot_start_a_sale(self):
        self.client.force_authenticate(user=self.gamer)

        response = self.client.post("/api/sales/start/", {"name": "X", "percent_off": 30})

        self.assertEqual(response.status_code, 403)
        self.assertFalse(Sale.objects.exists())


    def test_developer_cannot_start_a_sale(self):
        # a store wide sale is admin only now (it discounts every developer's games)
        self.client.force_authenticate(user=self.developer)

        response = self.client.post("/api/sales/start/", {"name": "Spring Sale", "percent_off": 30})

        self.assertEqual(response.status_code, 403)
        self.assertFalse(Sale.objects.exists())


    def test_admin_can_start_a_sale(self):
        self.client.force_authenticate(user=self.admin)

        response = self.client.post("/api/sales/start/", {"name": "Spring Sale", "percent_off": 30})

        self.assertEqual(response.status_code, 201)
        self.assertIsNotNone(Sale.current())


    def test_starting_a_sale_ends_the_previous_one(self):
        self.client.force_authenticate(user=self.admin)

        self.client.post("/api/sales/start/", {"name": "First", "percent_off": 10})
        self.client.post("/api/sales/start/", {"name": "Second", "percent_off": 40})

        self.assertEqual(Sale.objects.filter(is_active=True).count(), 1)
        self.assertEqual(Sale.current().name, "Second")


    def test_start_sale_rejects_an_out_of_range_percent(self):
        self.client.force_authenticate(user=self.admin)

        for bad in (0, 150):
            response = self.client.post("/api/sales/start/", {"name": "X", "percent_off": bad})
            self.assertEqual(response.status_code, 400)
        self.assertFalse(Sale.objects.exists())


    # PRICING

    def test_game_shows_sale_price_when_a_sale_is_running(self):
        self.start_sale(percent=25)

        response = self.client.get(f"/api/games/{self.game.id}/")

        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.data["on_sale"])
        self.assertEqual(response.data["sale_price"], "15.00")
        self.assertEqual(str(response.data["price"]), "20.00")


    def test_game_is_full_price_when_no_sale(self):
        response = self.client.get(f"/api/games/{self.game.id}/")

        self.assertEqual(response.status_code, 200)
        self.assertFalse(response.data["on_sale"])
        self.assertIsNone(response.data["sale_price"])


    def test_order_is_charged_the_sale_price_and_records_the_sale(self):
        sale = self.start_sale(percent=25)
        self.client.force_authenticate(user=self.gamer)

        response = self.client.post("/api/orders/", {"game": self.game.id})

        self.assertEqual(response.status_code, 201)
        order = Order.objects.get(id=response.data["id"])
        self.assertEqual(order.amount_payable, Decimal("15.00"))
        self.assertEqual(order.sale, sale)


    def test_order_is_full_price_with_no_sale(self):
        self.client.force_authenticate(user=self.gamer)

        response = self.client.post("/api/orders/", {"game": self.game.id})

        self.assertEqual(response.status_code, 201)
        order = Order.objects.get(id=response.data["id"])
        self.assertEqual(order.amount_payable, self.game.price)
        self.assertIsNone(order.sale)


    @patch("backend.views.process_payment")
    def test_checkout_applies_the_sale_to_every_order(self, mock_pay):
        mock_pay.return_value = {"outcome": "success", "payment_provider_ref": "pi_test"}
        sale = self.start_sale(percent=25)
        cart = Cart.objects.create(user=self.gamer)
        CartItem.objects.create(cart=cart, game=self.game)
        self.client.force_authenticate(user=self.gamer)

        response = self.client.post("/api/cart/items/checkout/")

        self.assertEqual(response.status_code, 201)
        order = Order.objects.get(user=self.gamer)
        self.assertEqual(order.amount_payable, Decimal("15.00"))
        self.assertEqual(order.sale, sale)
        # the whole cart is charged once, at the discounted total
        self.assertEqual(mock_pay.call_args.args[0].amount_payable, Decimal("15.00"))


    # END

    def test_gamer_cannot_end_a_sale(self):
        self.start_sale()
        self.client.force_authenticate(user=self.gamer)

        response = self.client.post("/api/sales/end/")

        self.assertEqual(response.status_code, 403)
        self.assertIsNotNone(Sale.current())


    def test_admin_can_end_a_sale(self):
        self.start_sale()
        self.client.force_authenticate(user=self.admin)

        response = self.client.post("/api/sales/end/")

        self.assertEqual(response.status_code, 200)
        self.assertIsNone(Sale.current())


    def test_end_sale_when_none_running_is_rejected(self):
        self.client.force_authenticate(user=self.admin)

        response = self.client.post("/api/sales/end/")

        self.assertEqual(response.status_code, 400)


    @patch("backend.views.notify_sale_changed")
    def test_websocket_hook_fires_on_start_and_end(self, mock_notify):
        self.client.force_authenticate(user=self.admin)

        self.client.post("/api/sales/start/", {"name": "Spring Sale", "percent_off": 25})
        self.client.post("/api/sales/end/")

        self.assertEqual(mock_notify.call_count, 2)


    def test_sale_change_is_broadcast_to_the_store_group(self):
        # the broadcast actually reaches every connected client, not a no-op
        from asgiref.sync import async_to_sync
        from channels.layers import get_channel_layer
        from backend.realtime import notify_sale_changed, STORE_GROUP

        layer = get_channel_layer()
        async_to_sync(layer.group_add)(STORE_GROUP, "probe-channel")

        sale = self.start_sale(percent=40)
        notify_sale_changed(sale)

        message = async_to_sync(layer.receive)("probe-channel")
        self.assertEqual(message["type"], "sale_changed")
        self.assertEqual(message["sale"]["percent_off"], 40)

        notify_sale_changed(None)
        ended = async_to_sync(layer.receive)("probe-channel")
        self.assertIsNone(ended["sale"])


class StripeCheckoutTests(APITestCase):

    def create_test_image(self):
        image = Image.new("RGB", (100, 100), "black")

        image_io = BytesIO()
        image.save(image_io, format="JPEG")
        image_io.seek(0)

        return SimpleUploadedFile(
            name="test.jpg",
            content=image_io.read(),
            content_type="image/jpeg"
        )


    def setUp(self):

        self.developer = User.objects.create_user(
            username="developer1",
            email="developer1@test.com",
            password="password123",
            role="developer",
            display_name="Developer One"
        )

        self.gamer = User.objects.create_user(
            username="gamer1",
            email="gamer1@test.com",
            password="password123",
            role="gamer",
            display_name="Gamer One"
        )

        self.game = Game.objects.create(
            title="Game One",
            description="First test game",
            price=20.00,
            developer=self.developer,
            is_published=True,
            cover_image=self.create_test_image()
        )

        self.cart = Cart.objects.create(user=self.gamer)
        CartItem.objects.create(cart=self.cart, game=self.game)
        self.client.force_authenticate(user=self.gamer)


    @patch("backend.views.create_payment_intent")
    def test_create_payment_intent_prices_the_cart(self, mock_intent):
        mock_intent.return_value = {"client_secret": "cs_test", "payment_intent_id": "pi_test", "free": False}

        response = self.client.post("/api/cart/items/create-payment-intent/")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data["client_secret"], "cs_test")
        self.assertEqual(response.data["amount"], "20.00")
        # the view priced the cart and handed Stripe the total, tagged with the user
        mock_intent.assert_called_once_with(Decimal("20.00"), "AUD", metadata={"user_id": str(self.gamer.id)})


    def test_create_payment_intent_empty_cart_returns_400(self):
        CartItem.objects.all().delete()

        response = self.client.post("/api/cart/items/create-payment-intent/")

        self.assertEqual(response.status_code, 400)


    def test_create_payment_intent_removes_owned_game(self):
        Library.objects.create(user=self.gamer, game=self.game)

        response = self.client.post("/api/cart/items/create-payment-intent/")

        self.assertEqual(response.status_code, 409)
        self.assertFalse(CartItem.objects.filter(cart=self.cart).exists())


    @patch("backend.views.confirm_payment_intent")
    def test_checkout_with_confirmed_intent_fulfils(self, mock_confirm):
        mock_confirm.return_value = {"outcome": "success", "payment_provider_ref": "pi_test"}

        response = self.client.post("/api/cart/items/checkout/", {"payment_intent_id": "pi_test"})

        self.assertEqual(response.status_code, 201)
        mock_confirm.assert_called_once_with("pi_test", Decimal("20.00"), "AUD", user_id=self.gamer.id)
        self.assertTrue(Library.objects.filter(user=self.gamer, game=self.game).exists())
        self.assertEqual(CartItem.objects.filter(cart=self.cart).count(), 0)


    @patch("backend.views.confirm_payment_intent")
    def test_checkout_rejects_an_unverified_intent(self, mock_confirm):
        mock_confirm.return_value = {"outcome": "failure", "payment_provider_ref": ""}

        response = self.client.post("/api/cart/items/checkout/", {"payment_intent_id": "pi_wrong"})

        self.assertEqual(response.status_code, 402)
        self.assertEqual(Order.objects.filter(user=self.gamer).count(), 0)
        self.assertEqual(CartItem.objects.filter(cart=self.cart).count(), 1)


    @patch("backend.views.confirm_payment_intent")
    def test_checkout_rejects_a_replayed_intent(self, mock_confirm):
        # a paid intent must not fund a second cart (replay protection)
        mock_confirm.return_value = {"outcome": "success", "payment_provider_ref": "pi_test"}

        first = self.client.post("/api/cart/items/checkout/", {"payment_intent_id": "pi_test"})
        self.assertEqual(first.status_code, 201)

        other = Game.objects.create(
            title="Game Two", description="second", price=20.00,
            developer=self.developer, is_published=True, cover_image=self.create_test_image(),
        )
        CartItem.objects.create(cart=self.cart, game=other)

        replay = self.client.post("/api/cart/items/checkout/", {"payment_intent_id": "pi_test"})

        self.assertEqual(replay.status_code, 409)
        self.assertFalse(Library.objects.filter(user=self.gamer, game=other).exists())
        self.assertEqual(Order.objects.filter(game=other).count(), 0)


    @override_settings(STRIPE_SECRET_KEY="sk_test_dummy")
    @patch("backend.payments.stripe.PaymentIntent.retrieve")
    def test_confirm_rejects_intent_created_for_another_user(self, mock_retrieve):
        from types import SimpleNamespace
        from backend.payments import confirm_payment_intent
        mock_retrieve.return_value = SimpleNamespace(
            status="succeeded", amount=2000, currency="aud", id="pi_x",
            metadata=stripe.StripeObject.construct_from({"user_id": "999"}, "sk_test_dummy"),
        )
        # right amount and currency, but the intent belongs to user 999
        wrong = confirm_payment_intent("pi_x", Decimal("20.00"), "AUD", user_id=1)
        self.assertEqual(wrong["outcome"], "failure")
        # same intent, matching user, is accepted
        right = confirm_payment_intent("pi_x", Decimal("20.00"), "AUD", user_id=999)
        self.assertEqual(right["outcome"], "success")


    @override_settings(STRIPE_SECRET_KEY="sk_test_dummy")
    def test_mock_provider_rejected_when_a_real_key_is_set(self):
        from backend.payments import confirm_payment_intent
        self.assertEqual(confirm_payment_intent("mock_provider", Decimal("20.00"), "AUD")["outcome"], "failure")


    @override_settings(STRIPE_SECRET_KEY="sk_test_dummy")
    def test_free_no_charge_only_valid_on_a_zero_total(self):
        from backend.payments import confirm_payment_intent
        self.assertEqual(confirm_payment_intent("free_no_charge", Decimal("20.00"), "AUD")["outcome"], "failure")
        self.assertEqual(confirm_payment_intent("free_no_charge", Decimal("0"), "AUD")["outcome"], "success")


    @override_settings(STRIPE_SECRET_KEY="sk_test_dummy")
    @patch("backend.payments.stripe.Refund.create")
    @patch("backend.payments.stripe.PaymentIntent.retrieve")
    def test_amount_mismatch_refunds_the_users_own_intent(self, mock_retrieve, mock_refund):
        from types import SimpleNamespace
        from backend.payments import confirm_payment_intent
        mock_retrieve.return_value = SimpleNamespace(
            status="succeeded", amount=9999, currency="aud", id="pi_x", metadata={"user_id": "5"},
        )
        result = confirm_payment_intent("pi_x", Decimal("20.00"), "AUD", user_id=5)
        self.assertEqual(result["outcome"], "failure")
        mock_refund.assert_called_once_with(payment_intent="pi_x")


    @override_settings(STRIPE_SECRET_KEY="sk_test_dummy")
    def test_checkout_with_fake_ref_gives_nothing_when_key_set(self):
        # Repro: posting a fake payment_intent_id must not hand over a paid cart
        response = self.client.post("/api/cart/items/checkout/", {"payment_intent_id": "mock_provider"})
        self.assertEqual(response.status_code, 402)
        self.assertFalse(Library.objects.filter(user=self.gamer, game=self.game).exists())
        self.assertEqual(Order.objects.filter(user=self.gamer).count(), 0)


    @override_settings(STRIPE_SECRET_KEY="sk_test_dummy")
    def test_checkout_without_an_intent_is_rejected_when_key_set(self):
        # a paid cart must go through the Payment Element, not slip past it with no intent
        response = self.client.post("/api/cart/items/checkout/")
        self.assertEqual(response.status_code, 402)
        self.assertFalse(Library.objects.filter(user=self.gamer, game=self.game).exists())
        self.assertEqual(Order.objects.filter(user=self.gamer).count(), 0)


    @override_settings(STRIPE_SECRET_KEY="sk_test_dummy")
    @patch("backend.payments.stripe.PaymentIntent.retrieve")
    def test_refunded_intent_cannot_be_reused(self, mock_retrieve):
        # an intent we reversed for a stale total stays "succeeded" at Stripe, so a resubmit
        # must be rejected once its charge is refunded
        from types import SimpleNamespace
        from backend.payments import confirm_payment_intent
        charge = SimpleNamespace(refunded=True, amount_refunded=2000)
        mock_retrieve.return_value = SimpleNamespace(
            status="succeeded", amount=2000, currency="aud", id="pi_x",
            metadata={"user_id": "5"}, latest_charge=charge,
        )
        result = confirm_payment_intent("pi_x", Decimal("20.00"), "AUD", user_id=5)
        self.assertEqual(result["outcome"], "failure")


@override_settings(MEDIA_ROOT=TEST_MEDIA_ROOT, PRIVATE_MEDIA_ROOT=TEST_PRIVATE_MEDIA_ROOT)
class OrdersPageTests(TestCase):
    """The My orders page (purchase history + refund requests) and the order list it loads."""

    def setUp(self):
        self.developer = User.objects.create_user(
            username="dev", email="dev@example.test", display_name="Dev",
            role=User.Role.DEVELOPER, password="StrongPass123!",
        )
        self.gamer = User.objects.create_user(
            username="gamer", email="gamer@example.test", display_name="Gamer",
            password="StrongPass123!",
        )
        self.other = User.objects.create_user(
            username="other", email="other@example.test", display_name="Other",
            password="StrongPass123!",
        )
        self.api = APIClient()

    def make_order(self, title, user=None, status="completed"):
        game = Game.objects.create(
            developer=self.developer, title=title, description="A game.", price="9.99",
            cover_image=SimpleUploadedFile("cover.gif", TINY_GIF, content_type="image/gif"),
            game_file=SimpleUploadedFile("build.zip", zip_bytes(), content_type="application/zip"),
            is_published=True,
        )
        return Order.objects.create(
            user=user or self.gamer, game=game, amount_payable="7.02", currency="USD", status=status,
        )

    def test_page_requires_login(self):
        response = self.client.get(reverse("orders"))
        self.assertRedirects(response, f"{reverse('login')}?next={reverse('orders')}")

    def test_page_renders_with_api_endpoints(self):
        self.client.force_login(self.gamer)
        response = self.client.get(reverse("orders"))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, f'data-endpoint="{reverse("order-list")}"')
        self.assertContains(response, f'data-refund-url-template="{reverse("order-refund", args=[0])}"')
        self.assertContains(response, "backend/js/orders.js")

    def test_nav_shows_my_orders_to_gamers_only(self):
        self.client.force_login(self.gamer)
        self.assertContains(self.client.get(reverse("home")), f'href="{reverse("orders")}"')
        self.client.force_login(self.developer)
        self.assertNotContains(self.client.get(reverse("home")), f'href="{reverse("orders")}"')

    def test_list_shows_game_and_refund_status_newest_first(self):
        first = self.make_order("First")
        second = self.make_order("Second")
        RefundRequest.objects.create(order=first, reason="Does not run")
        self.make_order("Not mine", user=self.other)
        self.api.force_authenticate(self.gamer)
        rows = self.api.get(reverse("order-list")).json()["results"]
        self.assertEqual([row["game_title"] for row in rows], ["Second", "First"])
        self.assertIsNone(rows[0]["refund"])
        self.assertEqual(rows[1]["refund"]["status"], "requested")
        self.assertEqual(rows[1]["refund"]["reason"], "Does not run")
        self.assertEqual((rows[0]["amount_payable"], rows[0]["currency"]), ("7.02", "USD"))
        self.assertTrue(rows[0]["game_cover"].endswith(".gif"))
        self.assertEqual(rows[0]["game"], second.game_id)

    def test_refund_request_shows_up_in_the_list(self):
        order = self.make_order("Refund me")
        self.api.force_authenticate(self.gamer)
        response = self.api.post(reverse("order-refund", args=[order.pk]), {"reason": "Changed my mind"}, format="json")
        self.assertEqual(response.status_code, 201)
        row = self.api.get(reverse("order-list")).json()["results"][0]
        self.assertEqual(row["refund"]["status"], "requested")

    def test_creating_an_order_still_returns_the_plain_order(self):
        game = self.make_order("Template").game
        Order.objects.all().delete()
        self.api.force_authenticate(self.gamer)
        response = self.api.post(reverse("order-list"), {"game": game.pk}, format="json")
        self.assertEqual(response.status_code, 201)
        self.assertNotIn("refund", response.json())

    def test_list_query_count_does_not_grow_with_orders(self):
        self.make_order("Only")
        self.api.force_authenticate(self.gamer)
        with CaptureQueriesContext(connection) as before:
            self.api.get(reverse("order-list"))
        for i in range(4):
            RefundRequest.objects.create(order=self.make_order(f"Extra {i}"))
        with CaptureQueriesContext(connection) as after:
            response = self.api.get(reverse("order-list"))
        self.assertEqual(response.json()["count"], 5)
        self.assertEqual(len(after.captured_queries), len(before.captured_queries))


@override_settings(STRIPE_SECRET_KEY="sk_test_dummy")
class BuyNowStripeTests(APITestCase):
    """Buy now goes through the same verified-intent flow as the cart, via the shared
    _settle_payment helper and the per-order create-payment-intent endpoint."""

    def setUp(self):
        self.developer = User.objects.create_user(
            username="bn_dev", email="bn_dev@test.com", password="password123",
            role="developer", display_name="BN Dev",
        )
        self.gamer = User.objects.create_user(
            username="bn_gamer", email="bn_gamer@test.com", password="password123",
            role="gamer", display_name="BN Gamer",
        )
        self.game = Game.objects.create(
            title="BN Game", description="buy now game", price=20.00,
            developer=self.developer, is_published=True,
        )
        self.client.force_authenticate(user=self.gamer)

    def _order(self, game=None):
        game = game or self.game
        return Order.objects.create(user=self.gamer, game=game, amount_payable=game.price, currency="AUD")

    @patch("backend.views.create_payment_intent")
    def test_create_payment_intent_for_an_order(self, mock_intent):
        mock_intent.return_value = {"client_secret": "cs_test", "payment_intent_id": "pi_test", "free": False}
        order = self._order()

        response = self.client.post(f"/api/orders/{order.id}/create-payment-intent/")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data["client_secret"], "cs_test")
        self.assertEqual(response.data["amount"], "20.00")
        # the intent is priced from the order and tagged with the buyer, same as the cart
        mock_intent.assert_called_once_with(Decimal("20.00"), "AUD", metadata={"user_id": str(self.gamer.id)})

    def test_create_payment_intent_rejects_a_paid_order(self):
        order = self._order()
        Transaction.objects.create(order=order, outcome="success", payment_provider_ref="pi_old")

        response = self.client.post(f"/api/orders/{order.id}/create-payment-intent/")

        self.assertEqual(response.status_code, 400)

    @patch("backend.views.confirm_payment_intent")
    def test_pay_with_a_confirmed_intent_fulfils(self, mock_confirm):
        mock_confirm.return_value = {"outcome": "success", "payment_provider_ref": "pi_test"}
        order = self._order()

        response = self.client.post(f"/api/orders/{order.id}/pay/", {"payment_intent_id": "pi_test"})

        self.assertEqual(response.status_code, 200)
        order.refresh_from_db()
        self.assertEqual(order.status, Order.Status.COMPLETED)
        mock_confirm.assert_called_once()
        self.assertTrue(Library.objects.filter(user=self.gamer, game=self.game).exists())

    @patch("backend.views.confirm_payment_intent")
    def test_pay_rejects_a_replayed_intent(self, mock_confirm):
        # a paid intent must not fund a second order (replay protection)
        mock_confirm.return_value = {"outcome": "success", "payment_provider_ref": "pi_test"}
        first = self._order()
        self.assertEqual(self.client.post(f"/api/orders/{first.id}/pay/", {"payment_intent_id": "pi_test"}).status_code, 200)

        game2 = Game.objects.create(title="BN Game 2", description="x", price=20.00, developer=self.developer, is_published=True)
        second = self._order(game2)
        replay = self.client.post(f"/api/orders/{second.id}/pay/", {"payment_intent_id": "pi_test"})

        self.assertEqual(replay.status_code, 409)
        self.assertFalse(Library.objects.filter(user=self.gamer, game=game2).exists())

    def test_pay_without_an_intent_is_rejected_when_key_set(self):
        # a paid order must go through the card step, not slip past it with no intent
        order = self._order()

        response = self.client.post(f"/api/orders/{order.id}/pay/")

        self.assertEqual(response.status_code, 402)
        self.assertFalse(Library.objects.filter(user=self.gamer, game=self.game).exists())
        self.assertFalse(Transaction.objects.filter(order=order).exists())

    @patch("backend.views.confirm_payment_intent")
    def test_pay_records_a_failed_transaction_on_an_unverified_intent(self, mock_confirm):
        mock_confirm.return_value = {"outcome": "failure", "payment_provider_ref": ""}
        order = self._order()

        response = self.client.post(f"/api/orders/{order.id}/pay/", {"payment_intent_id": "pi_bad"})

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data["status"], Order.Status.FAILED)
        self.assertFalse(Library.objects.filter(user=self.gamer, game=self.game).exists())


class GameFilterValidationTests(APITestCase):
    """A malformed filter on the public games list is ignored, not a 500."""

    def test_bad_price_and_category_filters_return_200(self):
        for query in ("min_price=abc", "max_price=xyz", "category=abc", "min_price=%27%3B+DROP--"):
            response = self.client.get(f"/api/games/?{query}")
            self.assertEqual(response.status_code, 200, query)
