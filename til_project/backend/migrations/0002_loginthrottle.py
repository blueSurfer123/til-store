import django.utils.timezone
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("backend", "0001_initial")]

    operations = [
        migrations.CreateModel(
            name="LoginThrottle",
            fields=[
                (
                    "id",
                    models.BigAutoField(
                        auto_created=True,
                        primary_key=True,
                        serialize=False,
                        verbose_name="ID",
                    ),
                ),
                (
                    "scope",
                    models.CharField(
                        choices=[
                            ("ip", "IP address"),
                            ("identity", "Username and IP address"),
                        ],
                        max_length=16,
                    ),
                ),
                ("key_hash", models.CharField(max_length=64)),
                ("failure_count", models.PositiveSmallIntegerField(default=0)),
                (
                    "window_started_at",
                    models.DateTimeField(default=django.utils.timezone.now),
                ),
                ("locked_until", models.DateTimeField(blank=True, null=True)),
                ("updated_at", models.DateTimeField(auto_now=True)),
            ],
            options={
                "constraints": [
                    models.UniqueConstraint(
                        fields=("scope", "key_hash"),
                        name="unique_login_throttle_key",
                    )
                ]
            },
        )
    ]
