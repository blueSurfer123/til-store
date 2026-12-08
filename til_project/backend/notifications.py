"""Live notifications: the bell in the header.

notify() saves a Notification and, once the surrounding database transaction
has committed, pushes it to the recipient's open pages through the channel
layer. consumers.py receives those pushes and handles "mark as read".

The event functions at the bottom (purchase_completed, refund_approved, ...)
write the messages, so the code that triggers them only needs one line.
"""
import logging
from functools import partial

from asgiref.sync import async_to_sync
from channels.layers import get_channel_layer
from django.db import transaction
from django.urls import reverse

from .models import Notification, User
from .permissions import ADMIN_GROUP

logger = logging.getLogger(__name__)

RECENT_LIMIT = 20


# --- Sending -----------------------------------------------------------------

def user_group(user_id):
    """Channel layer group holding every open page of one user."""
    return f"notifications.user.{user_id}"


def serialize(notification):
    return {
        "id": notification.id,
        "kind": notification.kind,
        "message": notification.message,
        "link": notification.link,
        "is_read": notification.is_read,
        "created_at": notification.created_at.isoformat(),
    }


def notify(user, kind, message, link=""):
    notification = Notification.objects.create(
        recipient=user, kind=kind, message=message[:500], link=link,
    )
    # Push only after the save is final: if the action that triggered this is
    # rolled back (e.g. Stripe refuses a refund), nothing is sent. robust=True
    # logs a failed push instead of breaking the request that caused it.
    transaction.on_commit(partial(_push, notification), robust=True)
    return notification


def notify_admins(kind, message, link=""):
    admins = User.objects.filter(groups__name=ADMIN_GROUP, is_active=True)
    return [notify(admin, kind, message, link) for admin in admins]


def _push(notification):
    layer = get_channel_layer()
    if layer is None:
        return
    async_to_sync(layer.group_send)(user_group(notification.recipient_id), {
        "type": "notification.new",
        "notification": serialize(notification),
        "unread": unread_count(notification.recipient_id),
    })


# --- Reading (used by consumers.py) -------------------------------------------

def unread_count(user_id):
    return Notification.objects.filter(recipient_id=user_id, is_read=False).count()


def recent(user_id, limit=RECENT_LIMIT):
    return [serialize(n) for n in Notification.objects.filter(recipient_id=user_id)[:limit]]


def mark_read(user_id, notification_id):
    # Filtering by recipient means nobody can mark someone else's notification.
    Notification.objects.filter(recipient_id=user_id, id=notification_id).update(is_read=True)


def mark_all_read(user_id):
    Notification.objects.filter(recipient_id=user_id, is_read=False).update(is_read=True)


# --- Events --------------------------------------------------------------------

def _money(amount, currency):
    decimals = 0 if currency == "JPY" else 2
    return f"{currency} {amount:.{decimals}f}"


def _with_reason(sentence, reason, label="Note from the admin"):
    """'Sentence.' plus the admin's reason, if they gave one."""
    reason = (reason or "").strip()
    return f"{sentence} {label}: {reason}" if reason else sentence


def _library_link():
    return reverse("library")


def _developer_link():
    return reverse("developer-games")


def purchase_completed(user, orders):
    """One message to the buyer, and one to the developer of each game."""
    if not orders:
        return
    titles = [order.game.title for order in orders]
    if len(titles) == 1:
        message = f"{titles[0]} is now in your library."
    else:
        listed = ", ".join(titles[:-1]) + f" and {titles[-1]}"
        message = f"{len(titles)} games added to your library: {listed}."
    notify(user, Notification.Kind.PURCHASE_COMPLETE, message, _library_link())

    for order in orders:
        developer = order.game.developer
        if developer.pk == user.pk:
            continue
        notify(
            developer,
            Notification.Kind.GAME_SOLD,
            f"{order.game.title} was just bought ({_money(order.amount_payable, order.currency)}).",
            _developer_link(),
        )


def refund_approved(refund, reason=""):
    order = refund.order
    amount = _money(order.amount_payable, order.currency)
    notify(
        order.user,
        Notification.Kind.REFUND_APPROVED,
        _with_reason(f"Your refund for {order.game.title} was approved. {amount} is on its way back.", reason),
        _library_link(),
    )
    if order.game.developer.pk != order.user.pk:
        notify(
            order.game.developer,
            Notification.Kind.PURCHASE_REFUNDED,
            f"A purchase of {order.game.title} was refunded ({amount}).",
            _developer_link(),
        )


def refund_rejected(refund, reason=""):
    title = refund.order.game.title
    reason = (reason or "").strip()
    message = (
        f"Your refund request for {title} was rejected: {reason}"
        if reason else f"Your refund request for {title} was rejected."
    )
    notify(refund.order.user, Notification.Kind.REFUND_REJECTED, message, _library_link())


def game_taken_down(game, reason=""):
    reason = (reason or "").strip()
    because = f": {reason}" if reason else ""
    notify(
        game.developer,
        Notification.Kind.GAME_TAKEN_DOWN,
        f"An admin took down {game.title}{because}. You can't republish it until it's restored.",
        _developer_link(),
    )


def game_restored(game, reason=""):
    notify(
        game.developer,
        Notification.Kind.GAME_RESTORED,
        _with_reason(f"{game.title} was restored. You can publish it again.", reason),
        _developer_link(),
    )


def refund_requested(refund):
    order = refund.order
    message = (
        f"@{order.user.username} requested a refund for {order.game.title} "
        f"({_money(order.amount_payable, order.currency)})"
    )
    reason = (refund.reason or "").strip()
    message += f": \u201c{reason}\u201d" if reason else "."
    notify_admins(Notification.Kind.REFUND_REQUESTED, message, reverse("admin-panel"))
