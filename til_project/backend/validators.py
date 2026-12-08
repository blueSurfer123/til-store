import re

from django.core.exceptions import ValidationError


class PasswordComplexityValidator:
    """Require a mix of character types on top of Django's length/common checks.

    Registered in AUTH_PASSWORD_VALIDATORS, so registration, both password
    reset flows and any future change-password form all enforce it.
    """

    RULES = (
        (r"[A-Z]", "an uppercase letter"),
        (r"[a-z]", "a lowercase letter"),
        (r"\d", "a digit"),
        (r"[^A-Za-z0-9]", "a symbol (for example ! ? # @)"),
    )

    def validate(self, password, user=None):
        missing = [label for pattern, label in self.RULES if not re.search(pattern, password)]
        if missing:
            raise ValidationError(
                "Your password must contain " + ", ".join(missing) + ".",
                code="password_too_simple",
            )

    def get_help_text(self):
        return (
            "Your password must contain an uppercase letter, a lowercase letter, "
            "a digit and a symbol."
        )
