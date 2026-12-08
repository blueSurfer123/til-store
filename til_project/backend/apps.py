from django.apps import AppConfig
from django.core.management import call_command
from django.db.models.signals import post_migrate


def create_cache_table(sender, using, **kwargs):
    # The database cache (settings.CACHES) needs its own table. Creating it after
    # every migrate means nobody has to remember `createcachetable`; it does
    # nothing when the table already exists.
    call_command("createcachetable", database=using, verbosity=0)


class BackendConfig(AppConfig):
    default_auto_field = 'django.db.models.BigAutoField'
    name = 'backend'

    def ready(self):
        post_migrate.connect(create_cache_table, sender=self)
