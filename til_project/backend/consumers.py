"""WebSocket consumer for the notification bell (ws/notifications/).

Server to browser: a snapshot when the page connects, then each new
notification as it happens. Browser to server: "mark_read" and
"mark_all_read". The user comes from the session cookie (see asgi.py).
"""
from channels.db import database_sync_to_async
from channels.generic.websocket import AsyncJsonWebsocketConsumer

from . import notifications
from .realtime import STORE_GROUP


class NotificationConsumer(AsyncJsonWebsocketConsumer):

    async def connect(self):
        user = self.scope.get("user")
        if user is None or not user.is_authenticated or not user.is_active:
            await self.close()  # before accept(), so the handshake is refused
            return
        self.user_id = user.id
        self.group = notifications.user_group(user.id)
        await self.channel_layer.group_add(self.group, self.channel_name)
        await self.channel_layer.group_add(STORE_GROUP, self.channel_name)  # store wide sale broadcasts
        await self.accept()
        await self.send_json({
            "type": "snapshot",
            "unread": await database_sync_to_async(notifications.unread_count)(self.user_id),
            "notifications": await database_sync_to_async(notifications.recent)(self.user_id),
        })

    async def disconnect(self, code):
        if hasattr(self, "group"):
            await self.channel_layer.group_discard(self.group, self.channel_name)
            await self.channel_layer.group_discard(STORE_GROUP, self.channel_name)

    async def sale_changed(self, event):
        """Group message from realtime.notify_sale_changed: the sale started or ended."""
        await self.send_json({"type": "sale", "sale": event["sale"]})

    async def receive_json(self, content, **kwargs):
        kind = content.get("type") if isinstance(content, dict) else None
        if kind == "mark_read":
            notification_id = content.get("id")
            if not isinstance(notification_id, int):
                await self.send_json({"type": "error", "detail": "mark_read needs a numeric id."})
                return
            await database_sync_to_async(notifications.mark_read)(self.user_id, notification_id)
        elif kind == "mark_all_read":
            await database_sync_to_async(notifications.mark_all_read)(self.user_id)
        else:
            await self.send_json({"type": "error", "detail": "Unknown message type."})
            return
        await self.send_json({
            "type": "unread",
            "unread": await database_sync_to_async(notifications.unread_count)(self.user_id),
        })

    async def notification_new(self, event):
        """Called for group messages of type "notification.new" (sent by notify())."""
        await self.send_json({
            "type": "notification",
            "notification": event["notification"],
            "unread": event["unread"],
        })
