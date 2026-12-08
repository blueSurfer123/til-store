"""Live websocket broadcast for sales.

notify_sale_changed is called whenever a sale starts or ends. It pushes the new
state to every connected client (the "store" group the notification consumer joins)
so the sale banner and prices can update live without a refresh. Clients that connect
later read the current state from GET /api/sales/current/.
"""
from asgiref.sync import async_to_sync
from channels.layers import get_channel_layer

STORE_GROUP = "store"


def notify_sale_changed(sale):
    """Broadcast the active sale (or None when one just ended) to the store group."""
    layer = get_channel_layer()
    if layer is None:
        return  # no channel layer configured (e.g. some test setups) - nothing to broadcast

    payload = None
    if sale is not None:
        payload = {"id": sale.id, "name": sale.name, "percent_off": sale.percent_off}
    async_to_sync(layer.group_send)(STORE_GROUP, {"type": "sale_changed", "sale": payload})
