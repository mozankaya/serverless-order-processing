"""Reject an order and undo its payment and stock reservation.

Every step can be repeated safely, so a retry or a redrive continues from the
point where an earlier call stopped.
"""

from botocore.exceptions import ClientError

from shared import clock, db
from shared.errors import OrderStateError


def handler(event, context):
    if "invalidOrder" in event:
        return _store_invalid_order(event["invalidOrder"], event["executionArn"])

    order_id = event["orderId"]
    order = _start_rejection(order_id, event["reason"], event["failureType"])
    if order["status"] == "REJECTING":
        _finish_rejection(order)
        return _result(order_id, "REJECTED")
    return _result(order_id, order["status"])


def _result(order_id, status):
    return {"orderId": order_id, "status": status}


def _store_invalid_order(invalid_order, execution_arn):
    record = {
        "orderId": invalid_order["orderId"],
        "status": "REJECTED",
        "inventoryStatus": "NONE",
        "rejectionReason": "INVALID_ORDER",
        "failureType": "BUSINESS",
        "validationErrors": invalid_order["errors"],
        "totalCents": 0,
        "executionArn": execution_arn,
        **clock.result_time(),
    }
    if invalid_order["submittedOrderId"]:
        record["submittedOrderId"] = invalid_order["submittedOrderId"]
    try:
        db.orders().put_item(
            Item=record, ConditionExpression="attribute_not_exists(orderId)"
        )
    except ClientError as error:
        # The record exists after a retry or a repeated event for the same file.
        if not db.is_condition_failure(error):
            raise
    return _result(record["orderId"], "REJECTED")


def _start_rejection(order_id, reason, failure_type):
    """Move the order to REJECTING, which blocks late payments and confirmations."""
    try:
        response = db.orders().update_item(
            Key={"orderId": order_id},
            UpdateExpression=(
                "SET #status = :rejecting, rejectionReason = :reason, "
                "failureType = :failureType"
            ),
            ConditionExpression="#status = :processing",
            ExpressionAttributeNames={"#status": "status"},
            ExpressionAttributeValues={
                ":rejecting": "REJECTING",
                ":processing": "PROCESSING",
                ":reason": reason,
                ":failureType": failure_type,
            },
            ReturnValues="ALL_NEW",
        )
        return response["Attributes"]
    except ClientError as error:
        if not db.is_condition_failure(error):
            raise
    order = db.get(db.orders(), orderId=order_id)
    if order is None:
        raise OrderStateError(f"Order {order_id} does not exist")
    return order


def _finish_rejection(order):
    order_id = order["orderId"]
    actions = [_reject_order(order)]

    payment = db.get(db.payments(), orderId=order_id)
    if payment and payment["status"] == "SUCCEEDED":
        actions.append(_change_payment(order_id, "SUCCEEDED", "REFUNDED"))
    elif payment and payment["status"] == "PENDING":
        actions.append(_change_payment(order_id, "PENDING", "FAILED"))

    if order["inventoryStatus"] == "RESERVED":
        actions += [_release_product(item) for item in db.get_order_items(order_id)]

    try:
        db.transact_write(actions)
    except db.TransactionCancelled as cancelled:
        cancelled.raise_if_transient()
        # The order is already rejected if the response of an earlier call was lost.
        if db.get(db.orders(), orderId=order_id)["status"] != "REJECTED":
            raise OrderStateError(f"Cannot reject {order_id}") from cancelled


def _reject_order(order):
    time = clock.result_time()
    reserved = order["inventoryStatus"] == "RESERVED"
    return {
        "Update": {
            "TableName": db.orders().name,
            "Key": {"orderId": order["orderId"]},
            "UpdateExpression": (
                "SET #status = :rejected, inventoryStatus = :newInventoryStatus, "
                "totalCents = if_not_exists(totalCents, :zero), "
                "processedAt = :processedAt, reportDate = :reportDate"
            ),
            "ConditionExpression": (
                "#status = :rejecting AND inventoryStatus = :inventoryStatus"
            ),
            "ExpressionAttributeNames": {"#status": "status"},
            "ExpressionAttributeValues": {
                ":rejected": "REJECTED",
                ":rejecting": "REJECTING",
                ":inventoryStatus": order["inventoryStatus"],
                ":newInventoryStatus": "RELEASED" if reserved else "NONE",
                ":zero": 0,
                ":processedAt": time["processedAt"],
                ":reportDate": time["reportDate"],
            },
        }
    }


def _change_payment(order_id, current, new):
    return {
        "Update": {
            "TableName": db.payments().name,
            "Key": {"orderId": order_id},
            "UpdateExpression": "SET #status = :new",
            "ConditionExpression": "#status = :current",
            "ExpressionAttributeNames": {"#status": "status"},
            "ExpressionAttributeValues": {":new": new, ":current": current},
        }
    }


def _release_product(item):
    return {
        "Update": {
            "TableName": db.products().name,
            "Key": {"productId": item["productId"]},
            "UpdateExpression": (
                "SET availableQuantity = availableQuantity + :quantity, "
                "reservedQuantity = reservedQuantity - :quantity"
            ),
            "ConditionExpression": "reservedQuantity >= :quantity",
            "ExpressionAttributeValues": {":quantity": item["quantity"]},
        }
    }
