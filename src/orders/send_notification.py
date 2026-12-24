"""Send a simulated notification by writing it to the function log."""

import logging

from shared import db
from shared.errors import NotificationError

logger = logging.getLogger(__name__)
logger.setLevel(logging.INFO)


def handler(event, context):
    order_id = event["orderId"]
    order = db.get(db.orders(), orderId=order_id)
    if order.get("notificationStatus") == "SENT":
        return {"notificationStatus": "SENT"}
    if event.get("simulation", {}).get("notification") == "FAILURE":
        raise NotificationError(f"Notification provider rejected {order_id}")

    logger.info(
        "Notification to customer %s: %s",
        order.get("customerId", "unknown"),
        _message(order),
    )
    db.orders().update_item(
        Key={"orderId": order_id},
        UpdateExpression="SET notificationStatus = :sent",
        ExpressionAttributeValues={":sent": "SENT"},
    )
    return {"notificationStatus": "SENT"}


def _message(order):
    order_id = order.get("submittedOrderId", order["orderId"])
    if order["status"] == "CONFIRMED":
        return f"Order {order_id} is confirmed. Total: ${order['totalCents'] / 100:.2f}"
    return f"Order {order_id} was rejected. Reason: {order['rejectionReason']}"
