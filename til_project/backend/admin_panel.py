"""Admin panel: refunds, game takedowns and account suspension for site admins.

Not to be confused with admin.py, which configures Django's built-in /admin/.
"""
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.db.models import Q
from django.shortcuts import get_object_or_404, render
from django.utils import timezone
from rest_framework import serializers, status
from rest_framework.decorators import api_view, permission_classes
from rest_framework.response import Response

from . import notifications
from .models import AdminAction, Game, GameTakedown, Library, Order, RefundRequest, User
from .payments import refund_payment
from .permissions import IsAdmin, is_admin

LIST_LIMIT = 100
ACTIVITY_LIMIT = 50


# --- Actions ---------------------------------------------------------------

class ActionNotAllowed(Exception):
    """Raised when an action doesn't fit the item's current state."""


class RefundFailed(Exception):
    """Stripe couldn't process the refund, so nothing was changed."""


def _log(admin, action, target_label, reason):
    AdminAction.objects.create(admin=admin, action=action, target_label=target_label, reason=reason)


def _refund_label(refund):
    return f"Refund #{refund.pk}: {refund.order.game.title} for {refund.order.user.username}"


def _game_label(game):
    return f"{game.title} by {game.developer.username}"


def _lock_pending_refund(refund_id):
    # Row lock so two admins can't both process the same refund.
    refund = (
        RefundRequest.objects.select_for_update()
        .select_related("order__user", "order__game")
        .get(pk=refund_id)
    )
    if refund.status != RefundRequest.Status.REQUESTED:
        raise ActionNotAllowed(f"This refund has already been {refund.get_status_display().lower()}.")
    return refund


@transaction.atomic
def approve_refund(refund_id, admin, reason=""):
    refund = _lock_pending_refund(refund_id)
    order = refund.order

    # Money goes back first; if Stripe fails, raising here rolls everything back.
    # The idempotency key is fixed per refund request, so if Stripe succeeds but saving
    # below fails, the admin's retry gets the same Stripe refund back instead of a second
    # one (which Stripe would refuse as an over-refund, leaving the request stuck).
    transaction_record = getattr(order, "transaction", None)
    payment_ref = transaction_record.payment_provider_ref if transaction_record else ""
    result = refund_payment(
        payment_ref, order.amount_payable, order.currency,
        idempotency_key=f"til-refund-{refund.pk}",
    )
    if result["outcome"] != "success":
        raise RefundFailed("The payment provider couldn't process this refund. Nothing was changed.")

    order.status = Order.Status.REFUNDED
    order.save(update_fields=["status"])
    Library.objects.filter(user=order.user, game=order.game).delete()
    refund.status = RefundRequest.Status.COMPLETED
    refund.resolved_at = timezone.now()
    refund.save(update_fields=["status", "resolved_at"])
    _log(admin, AdminAction.Action.APPROVE_REFUND, _refund_label(refund), reason)
    notifications.refund_approved(refund, reason)
    return refund


@transaction.atomic
def reject_refund(refund_id, admin, reason=""):
    refund = _lock_pending_refund(refund_id)
    refund.status = RefundRequest.Status.REJECTED
    refund.resolved_at = timezone.now()
    refund.save(update_fields=["status", "resolved_at"])
    _log(admin, AdminAction.Action.REJECT_REFUND, _refund_label(refund), reason)
    notifications.refund_rejected(refund, reason)
    return refund


@transaction.atomic
def take_down_game(game_id, admin, reason=""):
    game = Game.objects.select_for_update().select_related("developer").get(pk=game_id)
    if GameTakedown.objects.filter(game=game).exists():
        raise ActionNotAllowed("This game has already been taken down.")
    GameTakedown.objects.create(game=game, admin=admin, reason=reason)
    if game.is_published:
        game.is_published = False
        game.save(update_fields=["is_published"])
    _log(admin, AdminAction.Action.TAKE_DOWN_GAME, _game_label(game), reason)
    notifications.game_taken_down(game, reason)
    return game


@transaction.atomic
def restore_game(game_id, admin, reason=""):
    game = Game.objects.select_for_update().select_related("developer").get(pk=game_id)
    deleted, _ = GameTakedown.objects.filter(game=game).delete()
    if not deleted:
        raise ActionNotAllowed("This game hasn't been taken down.")
    # Left unpublished; the developer chooses when to publish it again.
    _log(admin, AdminAction.Action.RESTORE_GAME, _game_label(game), reason)
    notifications.game_restored(game, reason)
    return game


def protected_reason(target, admin):
    """Return why this account can't be changed by the admin, or None."""
    if target.pk == admin.pk:
        return "You can't change your own account."
    if target.is_superuser or target.is_staff:
        return "Staff accounts are managed by the site's developers."
    if is_admin(target):
        return "Other admins can only be changed by a site developer."
    return None


@transaction.atomic
def set_user_active(user_id, admin, active, reason=""):
    target = User.objects.select_for_update().get(pk=user_id)
    blocked = protected_reason(target, admin)
    if blocked:
        raise ActionNotAllowed(blocked)
    if target.is_active == active:
        raise ActionNotAllowed(f"This account is already {'active' if active else 'deactivated'}.")
    # ModelBackend won't load an inactive user from a session, so this also signs them out.
    target.is_active = active
    target.save(update_fields=["is_active"])
    action = AdminAction.Action.REACTIVATE_USER if active else AdminAction.Action.DEACTIVATE_USER
    _log(admin, action, f"{target.display_name} (@{target.username})", reason)
    return target


# --- Serializers -------------------------------------------------------------

class ReasonSerializer(serializers.Serializer):
    reason = serializers.CharField(required=False, allow_blank=True, max_length=500, default="")


class AdminRefundSerializer(serializers.ModelSerializer):
    status_display = serializers.CharField(source="get_status_display")
    order_id = serializers.IntegerField(source="order.id")
    gamer = serializers.CharField(source="order.user.username")
    game_title = serializers.CharField(source="order.game.title")
    amount = serializers.DecimalField(source="order.amount_payable", max_digits=12, decimal_places=2)
    currency = serializers.CharField(source="order.currency")
    gamer_reason = serializers.CharField(source="reason")

    class Meta:
        model = RefundRequest
        fields = [
            "id", "status", "status_display", "requested_at", "resolved_at",
            "order_id", "gamer", "game_title", "amount", "currency", "gamer_reason",
        ]


class AdminGameSerializer(serializers.ModelSerializer):
    developer = serializers.CharField(source="developer.display_name")
    developer_username = serializers.CharField(source="developer.username")
    taken_down = serializers.SerializerMethodField()
    takedown_reason = serializers.SerializerMethodField()

    class Meta:
        model = Game
        fields = [
            "id", "title", "developer", "developer_username", "price",
            "is_published", "created_at", "taken_down", "takedown_reason",
        ]

    def get_taken_down(self, game):
        return getattr(game, "takedown", None) is not None

    def get_takedown_reason(self, game):
        takedown = getattr(game, "takedown", None)
        return takedown.reason if takedown else None


class AdminUserSerializer(serializers.ModelSerializer):
    is_admin = serializers.SerializerMethodField()
    protected_reason = serializers.SerializerMethodField()

    class Meta:
        model = User
        fields = [
            "id", "username", "display_name", "email", "role",
            "is_active", "date_joined", "is_admin", "protected_reason",
        ]

    def get_is_admin(self, user):
        return is_admin(user)

    def get_protected_reason(self, user):
        return protected_reason(user, self.context["request"].user)


class AdminActionSerializer(serializers.ModelSerializer):
    admin = serializers.SerializerMethodField()
    action_display = serializers.CharField(source="get_action_display")

    class Meta:
        model = AdminAction
        fields = ["id", "admin", "action", "action_display", "target_label", "reason", "created_at"]

    def get_admin(self, entry):
        return entry.admin.username if entry.admin else "Deleted account"


# --- Views -------------------------------------------------------------------

@login_required
def admin_panel_page(request):
    if not is_admin(request.user):
        raise PermissionDenied("An admin account is required for this page.")
    return render(request, "backend/admin_panel.html")


def _run_action(request, action, serializer_class, *args):
    reason = ReasonSerializer(data=request.data)
    reason.is_valid(raise_exception=True)
    try:
        item = action(*args, request.user, reason=reason.validated_data["reason"])
    except ActionNotAllowed as error:
        return Response({"detail": str(error)}, status=status.HTTP_409_CONFLICT)
    except RefundFailed as error:
        return Response({"detail": str(error)}, status=status.HTTP_502_BAD_GATEWAY)
    return Response(serializer_class(item, context={"request": request}).data)


def _search_term(request):
    return request.query_params.get("search", "").strip()


@api_view(["GET"])
@permission_classes([IsAdmin])
def api_admin_summary(request):
    return Response({
        "pending_refunds": RefundRequest.objects.filter(status=RefundRequest.Status.REQUESTED).count(),
        "published_games": Game.objects.filter(is_published=True).count(),
        "taken_down_games": GameTakedown.objects.count(),
        "active_users": User.objects.filter(is_active=True).count(),
        "deactivated_users": User.objects.filter(is_active=False).count(),
    })


@api_view(["GET"])
@permission_classes([IsAdmin])
def api_admin_refunds(request):
    wanted = request.query_params.get("status", RefundRequest.Status.REQUESTED)
    refunds = RefundRequest.objects.select_related("order__user", "order__game")
    if wanted != "all":
        if wanted not in RefundRequest.Status.values:
            return Response(
                {"detail": f"Unknown refund status: {wanted}."},
                status=status.HTTP_400_BAD_REQUEST,
            )
        refunds = refunds.filter(status=wanted)
    refunds = refunds.order_by("-requested_at")[:LIST_LIMIT]
    return Response(AdminRefundSerializer(refunds, many=True).data)


@api_view(["POST"])
@permission_classes([IsAdmin])
def api_admin_approve_refund(request, pk):
    get_object_or_404(RefundRequest, pk=pk)
    return _run_action(request, approve_refund, AdminRefundSerializer, pk)


@api_view(["POST"])
@permission_classes([IsAdmin])
def api_admin_reject_refund(request, pk):
    get_object_or_404(RefundRequest, pk=pk)
    return _run_action(request, reject_refund, AdminRefundSerializer, pk)


@api_view(["GET"])
@permission_classes([IsAdmin])
def api_admin_games(request):
    games = Game.objects.select_related("developer", "takedown").order_by("-created_at")
    term = _search_term(request)
    if term:
        games = games.filter(
            Q(title__icontains=term)
            | Q(developer__username__icontains=term)
            | Q(developer__display_name__icontains=term)
        )
    return Response(AdminGameSerializer(games[:LIST_LIMIT], many=True).data)


@api_view(["POST"])
@permission_classes([IsAdmin])
def api_admin_take_down_game(request, pk):
    get_object_or_404(Game, pk=pk)
    return _run_action(request, take_down_game, AdminGameSerializer, pk)


@api_view(["POST"])
@permission_classes([IsAdmin])
def api_admin_restore_game(request, pk):
    get_object_or_404(Game, pk=pk)
    return _run_action(request, restore_game, AdminGameSerializer, pk)


@api_view(["GET"])
@permission_classes([IsAdmin])
def api_admin_users(request):
    users = User.objects.prefetch_related("groups").order_by("username")
    term = _search_term(request)
    if term:
        users = users.filter(
            Q(username__icontains=term)
            | Q(display_name__icontains=term)
            | Q(email__icontains=term)
        )
    serializer = AdminUserSerializer(users[:LIST_LIMIT], many=True, context={"request": request})
    return Response(serializer.data)


def _set_active(request, pk, active):
    get_object_or_404(User, pk=pk)

    def action(user_id, admin, reason=""):
        return set_user_active(user_id, admin, active, reason)

    return _run_action(request, action, AdminUserSerializer, pk)


@api_view(["POST"])
@permission_classes([IsAdmin])
def api_admin_deactivate_user(request, pk):
    return _set_active(request, pk, active=False)


@api_view(["POST"])
@permission_classes([IsAdmin])
def api_admin_reactivate_user(request, pk):
    return _set_active(request, pk, active=True)


@api_view(["GET"])
@permission_classes([IsAdmin])
def api_admin_activity(request):
    entries = AdminAction.objects.select_related("admin")[:ACTIVITY_LIMIT]
    return Response(AdminActionSerializer(entries, many=True).data)
