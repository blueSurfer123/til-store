from django.contrib.auth.models import Group
from django.core.management.base import BaseCommand, CommandError

from backend.models import User
from backend.permissions import ADMIN_GROUP


class Command(BaseCommand):
    help = "Give an account access to the admin panel, or remove it with --remove."

    def add_arguments(self, parser):
        parser.add_argument("username")
        parser.add_argument("--remove", action="store_true")

    def handle(self, *args, **options):
        try:
            user = User.objects.get(username=options["username"])
        except User.DoesNotExist:
            raise CommandError(f"No account with username '{options['username']}'.")

        group, _ = Group.objects.get_or_create(name=ADMIN_GROUP)
        if options["remove"]:
            user.groups.remove(group)
            self.stdout.write(self.style.SUCCESS(f"{user.username} is no longer an admin."))
        else:
            user.groups.add(group)
            self.stdout.write(self.style.SUCCESS(f"{user.username} is now an admin."))
