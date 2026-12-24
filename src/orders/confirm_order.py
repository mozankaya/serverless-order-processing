"""Confirm a paid order and turn its reservation into a final sale."""

from shared import clock, db
from shared.errors import OrderStateError, SimulatedConfirmationError


def handler(event, context):
    order_id = event["orderId"]
    if event.get("simulation", {}).get("confirmation") == "FAILURE":
        raise SimulatedConfirmationError(f"Simulated failure for {order_id}")

    try:
        db.transact_write(
            [_confirm_order(order_id), _require_payment(order_id)]
            + [_commit_product(item) for item in db.get_order_items(order_id)]
        )
    except db.TransactionCancelled as cancelled:
        cancelled.raise_if_transient()
        # The order is already confirmed if the response of an earlier call was lost.
        order = db.get(db.orders(), orderId=order_id) or {}
        if order.get("status") != "CONFIRMED":
            raise OrderStateError(f"Cannot confirm {order_id}") from cancelled
    return {"orderId": order_id, "status": "CONFIRMED"}


def _confirm_order(order_id):
    time = clock.result_time()
    return {
        "Update": {
            "TableName": db.orders().name,
            "Key": {"orderId": order_id},
            "UpdateExpression": (
                "SET #status = :confirmed, inventoryStatus = :committed, "
                "processedAt = :processedAt, reportDate = :reportDate"
            ),
            "ConditionExpression": (
                "#status = :processing AND inventoryStatus = :reserved"
            ),
            "ExpressionAttributeNames": {"#status": "status"},
            "ExpressionAttributeValues": {
                ":confirmed": "CONFIRMED",
                ":committed": "COMMITTED",
                ":processing": "PROCESSING",
                ":reserved": "RESERVED",
                ":processedAt": time["processedAt"],
                ":reportDate": time["reportDate"],
            },
        }
    }


def _require_payment(order_id):
    return {
        "ConditionCheck": {
            "TableName": db.payments().name,
            "Key": {"orderId": order_id},
            "ConditionExpression": "#status = :succeeded",
            "ExpressionAttributeNames": {"#status": "status"},
            "ExpressionAttributeValues": {":succeeded": "SUCCEEDED"},
        }
    }


def _commit_product(item):
    return {
        "Update": {
            "TableName": db.products().name,
            "Key": {"productId": item["productId"]},
            "UpdateExpression": "SET reservedQuantity = reservedQuantity - :quantity",
            "ConditionExpression": "reservedQuantity >= :quantity",
            "ExpressionAttributeValues": {":quantity": item["quantity"]},
        }
    }
