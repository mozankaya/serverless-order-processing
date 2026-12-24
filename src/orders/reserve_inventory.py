"""Reserve all products of an order in one transaction."""

from shared import db
from shared.errors import OrderStateError


def handler(event, context):
    order_id, items, totals = event["orderId"], event["items"], event["totals"]
    try:
        # The order action must stay first: _result_after reads its code.
        db.transact_write(
            [_reserve_order(order_id, totals)]
            + [_reserve_product(item) for item in items]
            + [_store_item(order_id, item) for item in items]
        )
    except db.TransactionCancelled as cancelled:
        return _result_after(cancelled, order_id)
    return {"reserved": True, "reason": None}


def _result_after(cancelled, order_id):
    order_code = cancelled.codes[0]

    # The order is checked first. On a retry, stock can look insufficient only
    # because this order has already reserved it.
    if order_code == db.CONDITION_FAILED:
        order = db.get(db.orders(), orderId=order_id) or {}
        state = (order.get("status"), order.get("inventoryStatus"))
        if state == ("PROCESSING", "RESERVED"):
            return {"reserved": True, "reason": None}
        raise OrderStateError(f"Cannot reserve stock for {order_id}: {state}")

    cancelled.raise_if_transient()

    # Only product actions have a condition among the remaining actions.
    failures = {code for code in cancelled.codes if code != "None"}
    if failures == {db.CONDITION_FAILED}:
        return {"reserved": False, "reason": "INSUFFICIENT_STOCK"}
    raise cancelled


def _reserve_order(order_id, totals):
    return {
        "Update": {
            "TableName": db.orders().name,
            "Key": {"orderId": order_id},
            "UpdateExpression": (
                "SET inventoryStatus = :reserved, subtotalCents = :subtotal, "
                "discountCents = :discount, deliveryCents = :delivery, "
                "totalCents = :total"
            ),
            "ConditionExpression": (
                "#status = :processing AND inventoryStatus = :none"
            ),
            "ExpressionAttributeNames": {"#status": "status"},
            "ExpressionAttributeValues": {
                ":reserved": "RESERVED",
                ":processing": "PROCESSING",
                ":none": "NONE",
                ":subtotal": totals["subtotalCents"],
                ":discount": totals["discountCents"],
                ":delivery": totals["deliveryCents"],
                ":total": totals["totalCents"],
            },
        }
    }


def _reserve_product(item):
    return {
        "Update": {
            "TableName": db.products().name,
            "Key": {"productId": item["productId"]},
            "UpdateExpression": (
                "SET availableQuantity = availableQuantity - :quantity, "
                "reservedQuantity = reservedQuantity + :quantity"
            ),
            "ConditionExpression": "availableQuantity >= :quantity",
            "ExpressionAttributeValues": {":quantity": item["quantity"]},
        }
    }


def _store_item(order_id, item):
    return {
        "Put": {
            "TableName": db.order_items().name,
            "Item": {
                "orderId": order_id,
                "productId": item["productId"],
                "quantity": item["quantity"],
                "unitPriceCents": item["unitPriceCents"],
            },
        }
    }
