from django.core.management.base import BaseCommand

from backend.management.demo_accounts import DemoPassword, check_allowed, ensure_dev_data


class Command(BaseCommand):
    help = "Create idempotent categories and local development accounts."

    def add_arguments(self, parser):
        parser.add_argument(
            "--allow-production", action="store_true",
            help="Run even with DJANGO_DEBUG off. New accounts get a random password.",
        )

    def handle(self, *args, **options):
        check_allowed("seed_dev_data", options["allow_production"])
        password = DemoPassword()
        ensure_dev_data(password)
        password.report(self)
        self.stdout.write(self.style.SUCCESS("Development data is ready."))
