"""Demo data for the admin panel: an admin account, two games and a pending
refund request. For local development only (see demo_accounts.py for the
password and production rules)."""
import io
import zipfile

from django.contrib.auth.models import Group
from django.core.files.base import ContentFile
from django.core.management.base import BaseCommand
from PIL import Image

from backend.management.demo_accounts import DemoPassword, check_allowed, ensure_dev_data
from backend.models import Category, Game, GameTakedown, Library, Order, RefundRequest, User
from backend.permissions import ADMIN_GROUP

DEMO_GAMES = (
    ("Lantern Drift", "A slow, glowing river journey.", "9.99", (234, 179, 8)),
    ("Tidepool Tactics", "Turn-based battles between rock-pool creatures.", "14.50", (14, 165, 233)),
)


def _cover(colour):
    buffer = io.BytesIO()
    Image.new("RGB", (8, 6), colour).save(buffer, format="PNG")
    return ContentFile(buffer.getvalue(), name="demo-cover.png")


def _game_zip():
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("README.txt", "Demo build for local testing.")
    return ContentFile(buffer.getvalue(), name="demo-build.zip")


class Command(BaseCommand):
    help = "Create a demo admin, demo games and a pending refund request."

    def add_arguments(self, parser):
        parser.add_argument(
            "--reset", action="store_true",
            help="Undo any admin actions taken on the demo data.",
        )
        parser.add_argument(
            "--allow-production", action="store_true",
            help="Run even with DJANGO_DEBUG off. New accounts get a random password.",
        )

    def handle(self, *args, **options):
        check_allowed("seed_admin_demo", options["allow_production"])
        password = DemoPassword()
        gamer, developer = ensure_dev_data(password)
        admin_user = password.create_account({
            "username": "demo_admin",
            "email": "admin@example.test",
            "display_name": "Demo Admin",
            "role": User.Role.GAMER,
        })
        group, _ = Group.objects.get_or_create(name=ADMIN_GROUP)
        admin_user.groups.add(group)

        category = Category.objects.first()
        games = []
        for title, description, price, colour in DEMO_GAMES:
            game = Game.objects.filter(title=title, developer=developer).first()
            if game is None:
                game = Game(
                    developer=developer, title=title, description=description,
                    price=price, is_published=True,
                )
                game.cover_image.save("demo-cover.png", _cover(colour), save=False)
                game.game_file.save("demo-build.zip", _game_zip(), save=False)
                game.save()
                if category:
                    game.categories.add(category)
            games.append(game)

        bought = games[0]
        order = Order.objects.filter(user=gamer, game=bought).first()
        if order is None:
            order = Order.objects.create(
                user=gamer, game=bought, amount_payable=bought.price,
                status=Order.Status.COMPLETED,
            )
        refund, _ = RefundRequest.objects.get_or_create(
            order=order, defaults={"reason": "Bought it by mistake."},
        )

        if options["reset"]:
            refund.status = RefundRequest.Status.REQUESTED
            refund.resolved_at = None
            refund.save(update_fields=["status", "resolved_at"])
            Order.objects.filter(pk=order.pk).update(status=Order.Status.COMPLETED)
            GameTakedown.objects.filter(game__in=games).delete()
            Game.objects.filter(pk__in=[game.pk for game in games]).update(is_published=True)
            User.objects.filter(pk=gamer.pk).update(is_active=True)

        # Only give the game back if the refund hasn't been approved.
        if refund.status == RefundRequest.Status.REQUESTED:
            Library.objects.get_or_create(user=gamer, game=bought)

        password.report(self)
        self.stdout.write(self.style.SUCCESS("Admin demo data is ready. Sign in as demo_admin."))
