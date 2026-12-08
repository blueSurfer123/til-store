import uuid

from django.conf import settings
from django.contrib.auth.models import AbstractUser
from django.db import models
from django.utils import timezone

from .storage import private_storage


class User(AbstractUser):
    class Role(models.TextChoices):
        GAMER = "gamer", "Gamer"
        DEVELOPER = "developer", "Developer"

    email = models.EmailField(unique = True)
    display_name = models.CharField(max_length = 50)
    role = models.CharField(max_length = 20, choices = Role.choices, default = Role.GAMER)
    profile_image = models.ImageField(upload_to = "profile_images/", blank = True, null = True)
    preferred_currency = models.CharField(max_length = 3, default = "AUD")
    # Set the first time the user enters a code we emailed them, which proves
    # they own the address (backend/mfa.py verify_email_otp).
    email_verified = models.BooleanField(default = False)

    def __str__(self):
        return f"{self.display_name} ({self.get_role_display()})"


def normalise_new_email(email, error_class):
    """Lower-case a registration email and refuse it if any account already uses it
    in any letter case. The unique=True column alone would let Foo@x.com and
    foo@x.com be two accounts, while password reset matches either one.
    Shared by the registration form and the API serializer; error_class is the
    ValidationError type the caller's framework expects."""
    email = (email or "").strip().lower()
    if User.objects.filter(email__iexact = email).exists():
        raise error_class("A user with that email already exists.")
    return email


class LoginThrottle(models.Model):
    """An anonymised, server-side counter used to slow password guessing and
    to rate limit registration and password-reset requests."""

    class Scope(models.TextChoices):
        IP = "ip", "IP address"
        IDENTITY = "identity", "Username and IP address"
        REGISTER = "register", "Registrations from an IP address"
        PASSWORD_RESET = "password_reset", "Password resets from an IP address"

    scope = models.CharField(max_length=16, choices=Scope.choices)
    key_hash = models.CharField(max_length=64)
    failure_count = models.PositiveSmallIntegerField(default=0)
    window_started_at = models.DateTimeField(default=timezone.now)
    locked_until = models.DateTimeField(null=True, blank=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["scope", "key_hash"], name="unique_login_throttle_key"
            )
        ]

    def __str__(self):
        return f"Login throttle ({self.scope}, {self.failure_count} failures)"


class EmailOTPChallenge(models.Model):
    """A short-lived, single-use second factor for an authenticated identity."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="email_otp_challenges",
    )
    code_digest = models.CharField(max_length=64)
    attempt_count = models.PositiveSmallIntegerField(default=0)
    created_at = models.DateTimeField(auto_now_add=True)
    expires_at = models.DateTimeField()
    consumed_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        indexes = [models.Index(fields=["user", "consumed_at"])]

    def __str__(self):
        return f"Email OTP challenge for user {self.user_id}"


class Category(models.Model):
    name = models.CharField(max_length = 50, unique = True)

    class Meta:
        verbose_name_plural = "categories"

    def __str__(self):
        return self.name


class Game(models.Model):
    # PROTECT: a game with orders/library entries can't be hard-deleted out from under
    # buyers (that would wipe their purchase history) - developers take it down instead
    developer = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete = models.PROTECT, related_name = "games")
    title = models.CharField(max_length = 200)
    description = models.TextField()
    price = models.DecimalField(max_digits = 8, decimal_places = 2)
    cover_image = models.ImageField(upload_to = "cover_images/")
    game_file = models.FileField(upload_to = "game_files/", storage = private_storage)
    is_published = models.BooleanField(default = False)
    categories = models.ManyToManyField(Category, related_name = "games", blank = True)
    created_at = models.DateTimeField(auto_now_add = True)

    def __str__(self):
        return self.title


class Order(models.Model):
    class Status(models.TextChoices):
        PENDING = "pending", "Pending"
        COMPLETED = "completed", "Completed"
        FAILED = "failed", "Failed"
        REFUNDED = "refunded", "Refunded"

    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete = models.CASCADE, related_name = "orders")
    # PROTECT: deleting a game must not cascade away buyers' orders (and their transactions)
    game = models.ForeignKey(Game, on_delete = models.PROTECT, related_name = "orders")
    # 12 digits, not 8: this holds the price after currency conversion, which for a high
    # base price in a weak currency (e.g. JPY) can exceed 8 digits and overflow the column
    amount_payable = models.DecimalField(max_digits = 12, decimal_places = 2)
    currency = models.CharField(max_length = 3, default = "AUD")
    status = models.CharField(max_length = 20, choices = Status.choices, default = Status.PENDING)
    created_at = models.DateTimeField(auto_now_add = True)
    # the sale the order was bought under, or null if it was full price. amount_payable
    # already holds the discounted amount, so this just records that it was a sale buy.
    sale = models.ForeignKey("Sale", on_delete = models.SET_NULL, null = True, blank = True, related_name = "orders")

    def __str__(self):
        return f"Order #{self.pk} · {self.user} · {self.game} ({self.status})"


class Transaction(models.Model):
    class Outcome(models.TextChoices):
        SUCCESS = "success", "Success"
        FAILURE = "failure", "Failure"

    order = models.OneToOneField(Order, on_delete = models.CASCADE, related_name = "transaction")
    payment_provider_ref = models.CharField(max_length = 255, blank = True)
    outcome = models.CharField(max_length = 20, choices = Outcome.choices)
    processed_at = models.DateTimeField(auto_now_add = True)

    def __str__(self):
        return f"Txn · Order #{self.order_id} · {self.outcome}"


class Library(models.Model):
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete = models.CASCADE, related_name = "library")
    # PROTECT: deleting a game must not silently revoke it from everyone who owns it
    game = models.ForeignKey(Game, on_delete = models.PROTECT, related_name = "library_entries")
    acquired_at = models.DateTimeField(auto_now_add = True)

    class Meta:
        verbose_name_plural = "libraries"
        constraints = [models.UniqueConstraint(fields = ["user", "game"], name = "unique_user_game_library")]

    def __str__(self):
        return f"{self.user} owns {self.game}"


class RefundRequest(models.Model):
    class Status(models.TextChoices):
        REQUESTED = "requested", "Requested"
        APPROVED = "approved", "Approved"
        REJECTED = "rejected", "Rejected"
        COMPLETED = "completed", "Completed"

    order = models.OneToOneField(Order, on_delete = models.CASCADE, related_name = "refund_request")
    reason = models.TextField(blank = True)
    status = models.CharField(max_length = 20, choices = Status.choices, default = Status.REQUESTED)
    requested_at = models.DateTimeField(auto_now_add = True)
    resolved_at = models.DateTimeField(null = True, blank = True)

    def __str__(self):
        return f"Refund · Order #{self.order_id} · {self.status}"


class Cart(models.Model):
    user = models.OneToOneField(settings.AUTH_USER_MODEL, on_delete = models.CASCADE, related_name = "cart")
    created_at = models.DateTimeField(auto_now_add = True)

    def __str__(self):
        return f"Cart · {self.user}"


class CartItem(models.Model):
    cart = models.ForeignKey(Cart, on_delete = models.CASCADE, related_name = "items")
    game = models.ForeignKey(Game, on_delete = models.CASCADE, related_name = "cart_items")
    added_at = models.DateTimeField(auto_now_add = True)

    class Meta:
        constraints = [models.UniqueConstraint(fields = ["cart", "game"], name = "unique_cart_game")]

    def __str__(self):
        return f"{self.game} in {self.cart}"


class Sale(models.Model):
    """A store wide percentage discount an admin or developer switches on and off.
    At most one sale is active at a time and the live price of every published game
    reflects it. Andy's websocket broadcasts when this starts or ends."""

    name = models.CharField(max_length = 100)
    percent_off = models.PositiveSmallIntegerField()        # 20 means 20% off
    is_active = models.BooleanField(default = False)
    activated_at = models.DateTimeField(null = True, blank = True)
    deactivated_at = models.DateTimeField(null = True, blank = True)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete = models.SET_NULL, null = True, blank = True, related_name = "sales")
    created_at = models.DateTimeField(auto_now_add = True)

    @classmethod
    def current(cls):
        # the one active sale or None. its own query so the pricing code and the
        # websocket can both just ask "is there a sale on right now".
        return cls.objects.filter(is_active = True).order_by("-activated_at").first()

    def __str__(self):
        return f"{self.name} ({self.percent_off}% off, {'active' if self.is_active else 'ended'})"


class AdminAction(models.Model):
    """Activity log for the admin panel. target_label is stored as text so
    entries still make sense after the game or user is deleted."""

    class Action(models.TextChoices):
        APPROVE_REFUND = "approve_refund", "Approved refund"
        REJECT_REFUND = "reject_refund", "Rejected refund"
        TAKE_DOWN_GAME = "take_down_game", "Took down game"
        RESTORE_GAME = "restore_game", "Restored game"
        DEACTIVATE_USER = "deactivate_user", "Deactivated user"
        REACTIVATE_USER = "reactivate_user", "Reactivated user"

    admin = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True,
        related_name="admin_actions",
    )
    action = models.CharField(max_length=30, choices=Action.choices)
    target_label = models.CharField(max_length=255)
    reason = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at", "-id"]

    def __str__(self):
        return f"{self.get_action_display()}: {self.target_label}"


class GameTakedown(models.Model):
    """While this exists the developer can't republish the game."""

    game = models.OneToOneField(Game, on_delete=models.CASCADE, related_name="takedown")
    admin = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True,
        related_name="game_takedowns",
    )
    reason = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    def __str__(self):
        return f"Takedown · {self.game}"

class Notification(models.Model):
    """A message for one user, shown in the header's bell (see notifications.py).

    Saved first and then pushed over the WebSocket, so anything that arrives
    while the user is offline is still there when they next load a page.
    """

    class Kind(models.TextChoices):
        PURCHASE_COMPLETE = "purchase_complete", "Purchase complete"
        REFUND_APPROVED = "refund_approved", "Refund approved"
        REFUND_REJECTED = "refund_rejected", "Refund rejected"
        GAME_SOLD = "game_sold", "Game sold"
        GAME_TAKEN_DOWN = "game_taken_down", "Game taken down"
        GAME_RESTORED = "game_restored", "Game restored"
        PURCHASE_REFUNDED = "purchase_refunded", "Purchase refunded"
        REFUND_REQUESTED = "refund_requested", "Refund requested"

    recipient = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="notifications",
    )
    kind = models.CharField(max_length=30, choices=Kind.choices)
    message = models.CharField(max_length=500)
    link = models.CharField(max_length=200, blank=True)
    is_read = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at", "-id"]
        indexes = [models.Index(fields=["recipient", "is_read"])]

    def __str__(self):
        return f"{self.get_kind_display()} for {self.recipient}: {self.message}"


class StripeEvent(models.Model):
    """One row per Stripe webhook event we've processed, keyed by Stripe's own event id.
    Stripe delivers at-least-once and retries on any non-2xx, so the webhook must be
    idempotent: we record the id and ignore an event we've already handled."""

    event_id = models.CharField(max_length=255, unique=True)
    type = models.CharField(max_length=100)
    received_at = models.DateTimeField(auto_now_add=True)

    def __str__(self):
        return f"{self.type} ({self.event_id})"
