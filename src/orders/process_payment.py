"""Take a simulated payment. The order ID is the idempotency key."""

from botocore.exceptions import ClientError

from shared import db
from shared.errors import (
    OrderStateError,
    PermanentPaymentError,
    TemporaryPaymentError,
    TransientDatabaseError,
)

SIMULATED_TEMPORARY_FAILURES = 2


def handler(event, context):
    order_id, amount = event["orderId"], event["amountCents"]
    simulated = event.get("simulation", {}).get("payment")

    status = _payment_status(order_id)
    if status == "SUCCEEDED":
        return _success(order_id)
    if status == "FAILED":
        raise PermanentPaymentError(f"Payment for {order_id} was declined")
    if status == "REFUNDED":
        raise OrderStateError(f"Payment for {order_id} was already refunded")

    attempt = _start_attempt(order_id, amount, event["paymentMethod"])
    if simulated == "PERMANENT_FAILURE":
        _mark_failed(order_id)
        raise PermanentPaymentError(f"Payment for {order_id} was declined")
    if simulated == "PERSISTENT_TEMPORARY_FAILURE" or (
        simulated == "TEMPORARY_FAILURE" and attempt <= SIMULATED_TEMPORARY_FAILURES
    ):
        raise TemporaryPaymentError(
            f"Payment provider is unavailable for {order_id}, attempt {attempt}"
        )

    _complete(order_id, amount)
    return _success(order_id)


def _success(order_id):
    return {"paymentStatus": "SUCCEEDED", "transactionId": f"PAY-{order_id}"}


def _payment_status(order_id):
    payment = db.get(db.payments(), orderId=order_id)
    return payment["status"] if payment else None


def _start_attempt(order_id, amount, payment_method):
    try:
        response = db.payments().update_item(
            Key={"orderId": order_id},
            UpdateExpression=(
                "SET #status = :pending, amountCents = :amount, "
                "paymentMethod = :method ADD attempts :one"
            ),
            ConditionExpression="attribute_not_exists(orderId) OR #status = :pending",
            ExpressionAttributeNames={"#status": "status"},
            ExpressionAttributeValues={
                ":pending": "PENDING",
                ":amount": amount,
                ":method": payment_method,
                ":one": 1,
            },
            ReturnValues="UPDATED_NEW",
        )
    except ClientError as error:
        if db.is_condition_failure(error):
            # Another call finished in the meantime. A retry reads its result.
            raise TransientDatabaseError(
                f"Payment for {order_id} changed during processing"
            ) from error
        raise
    return int(response["Attributes"]["attempts"])


def _mark_failed(order_id):
    db.payments().update_item(
        Key={"orderId": order_id},
        UpdateExpression="SET #status = :failed",
        ConditionExpression="#status = :pending",
        ExpressionAttributeNames={"#status": "status"},
        ExpressionAttributeValues={":failed": "FAILED", ":pending": "PENDING"},
    )


def _complete(order_id, amount):
    """Record the payment only while the order is still waiting for it."""
    try:
        db.transact_write(
            [
                {
                    "ConditionCheck": {
                        "TableName": db.orders().name,
                        "Key": {"orderId": order_id},
                        "ConditionExpression": (
                            "#status = :processing AND inventoryStatus = :reserved "
                            "AND totalCents = :amount"
                        ),
                        "ExpressionAttributeNames": {"#status": "status"},
                        "ExpressionAttributeValues": {
                            ":processing": "PROCESSING",
                            ":reserved": "RESERVED",
                            ":amount": amount,
                        },
                    }
                },
                {
                    "Update": {
                        "TableName": db.payments().name,
                        "Key": {"orderId": order_id},
                        "UpdateExpression": "SET #status = :succeeded",
                        "ConditionExpression": "#status = :pending",
                        "ExpressionAttributeNames": {"#status": "status"},
                        "ExpressionAttributeValues": {
                            ":succeeded": "SUCCEEDED",
                            ":pending": "PENDING",
                        },
                    }
                },
            ]
        )
    except db.TransactionCancelled as cancelled:
        cancelled.raise_if_transient()
        if _payment_status(order_id) != "SUCCEEDED":
            raise OrderStateError(
                f"Order {order_id} does not accept this payment"
            ) from cancelled
