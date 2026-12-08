"""Safety rules shared by the demo seed commands (A3 security requirement 1).

Demo accounts must never reach a production site with a password anyone can
read in this repository, so:

* the seed commands only run with DJANGO_DEBUG on, unless --allow-production is
  given on purpose;
* no password is hard-coded. Locally, DEMO_PASSWORD in .env sets one (it is read
  from the environment, never typed on the command line, so it can't end up in
  shell history). Otherwise, and always in production, a random password is
  generated and shown once.
"""
import os
import secrets
import string

from django.conf import settings
from django.contrib.auth.password_validation import validate_password
from django.core.exceptions import ValidationError
from django.core.management.base import CommandError

from backend.models import Category, User

CATEGORIES = (
    "Action", "Adventure", "Casual", "Indie", "Puzzle",
    "Racing", "Role-Playing", "Simulation", "Sports", "Strategy",
)

DEV_ACCOUNTS = (
    {"username": "demo_gamer", "email": "gamer@example.test",
     "display_name": "Demo Gamer", "role": User.Role.GAMER},
    {"username": "demo_developer", "email": "developer@example.test",
     "display_name": "Demo Developer", "role": User.Role.DEVELOPER},
)

_SYMBOLS = "!@#$%^&*-_=+?"


def check_allowed(command_name, allow_production):
    if settings.DEBUG or allow_production:
        return
    raise CommandError(
        f"{command_name} creates demo accounts, so it only runs with DJANGO_DEBUG on. "
        "To seed a production database on purpose, add --allow-production: every new "
        "account then gets a random password, shown once."
    )


def random_password(length=16):
    """A random password that passes every validator in AUTH_PASSWORD_VALIDATORS."""
    pools = (string.ascii_uppercase, string.ascii_lowercase, string.digits, _SYMBOLS)
    alphabet = "".join(pools)
    rng = secrets.SystemRandom()
    while True:
        chars = [rng.choice(pool) for pool in pools]
        chars += [rng.choice(alphabet) for _ in range(length - len(pools))]
        rng.shuffle(chars)
        password = "".join(chars)
        try:
            validate_password(password)
        except ValidationError:
            continue
        return password


class DemoPassword:
    """The password given to accounts created in one run of a seed command."""

    def __init__(self):
        chosen = os.environ.get("DEMO_PASSWORD", "") if settings.DEBUG else ""
        self.generated = not chosen
        self.value = chosen or random_password()
        self.created = []

    def create_account(self, details):
        """Create the account if it doesn't exist. Existing passwords are never changed."""
        user, created = User.objects.get_or_create(username=details["username"], defaults=details)
        if created:
            user.set_password(self.value)
            user.save(update_fields=["password"])
            self.created.append(user.username)
        return user

    def report(self, command):
        if not self.created:
            command.stdout.write("Demo accounts already exist; their passwords were not changed.")
            return
        names = ", ".join(self.created)
        if self.generated:
            command.stdout.write(command.style.WARNING(
                f"Created {names}. Their password is shown once and not stored anywhere else:\n"
                f"    {self.value}"
            ))
        else:
            command.stdout.write(f"Created {names} with the password set in DEMO_PASSWORD.")


def ensure_dev_data(password):
    """Categories plus demo_gamer and demo_developer."""
    for name in CATEGORIES:
        Category.objects.get_or_create(name=name)
    return [password.create_account(details) for details in DEV_ACCOUNTS]
