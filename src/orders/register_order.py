"""Claim the order ID so that each order is processed only once."""

from botocore.exceptions import ClientError

from shared import clock, db


def handler(event, context):
    order, execution_arn = event["order"], event["executionArn"]
    order_id = order["orderId"]
    try:
        db.orders().put_item(
            Item={
                "orderId": order_id,
                "customerId": order["customerId"],
                "paymentMethod": order["paymentMethod"],
                "deliveryType": order["deliveryType"],
                "status": "PROCESSING",
                "inventoryStatus": "NONE",
                "executionArn": execution_arn,
                "createdAt": clock.to_timestamp(clock.utc_now()),
                "duplicateCount": 0,
            },
            ConditionExpression="attribute_not_exists(orderId)",
        )
        return {"duplicate": False}
    except ClientError as error:
        if not db.is_condition_failure(error):
            raise

    # The same execution finds its own record after a retry or a redrive.
    if db.get(db.orders(), orderId=order_id)["executionArn"] == execution_arn:
        return {"duplicate": False}

    db.orders().update_item(
        Key={"orderId": order_id},
        UpdateExpression="ADD duplicateCount :one",
        ExpressionAttributeValues={":one": 1},
    )
    return {"duplicate": True}
