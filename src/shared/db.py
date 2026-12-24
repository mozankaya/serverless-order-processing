"""DynamoDB access shared by the Lambda functions."""

import os
from functools import lru_cache

import boto3
from boto3.dynamodb.conditions import Key
from botocore.config import Config
from botocore.exceptions import ClientError

from shared.errors import TransientDatabaseError

CONDITION_FAILED = "ConditionalCheckFailed"
TRANSIENT_CODES = {
    "TransactionConflict",
    "ThrottlingError",
    "ProvisionedThroughputExceeded",
}


class TransactionCancelled(Exception):
    """A cancelled transaction. codes has one entry per action, in order."""

    def __init__(self, codes):
        super().__init__(f"Transaction cancelled: {codes}")
        self.codes = codes

    def raise_if_transient(self):
        if TRANSIENT_CODES.intersection(self.codes):
            raise TransientDatabaseError(str(self)) from self


@lru_cache(maxsize=None)
def _resource():
    config = Config(
        connect_timeout=2,
        read_timeout=4,
        retries={"mode": "standard", "total_max_attempts": 3},
    )
    return boto3.resource("dynamodb", config=config)


def customers():
    return _resource().Table(os.environ["CUSTOMERS_TABLE"])


def products():
    return _resource().Table(os.environ["PRODUCTS_TABLE"])


def orders():
    return _resource().Table(os.environ["ORDERS_TABLE"])


def order_items():
    return _resource().Table(os.environ["ORDER_ITEMS_TABLE"])


def payments():
    return _resource().Table(os.environ["PAYMENTS_TABLE"])


def get(table, **key):
    """Read one record with a consistent read. Return None if it is missing."""
    return table.get_item(Key=key, ConsistentRead=True).get("Item")


def get_order_items(order_id):
    # An order has at most 20 small items, so the result always fits in one page.
    response = order_items().query(
        KeyConditionExpression=Key("orderId").eq(order_id), ConsistentRead=True
    )
    return response["Items"]


def is_condition_failure(error):
    return error.response["Error"]["Code"] == "ConditionalCheckFailedException"


def transact_write(actions):
    """Apply all actions or none of them."""
    try:
        _resource().meta.client.transact_write_items(TransactItems=actions)
    except ClientError as error:
        code = error.response["Error"]["Code"]
        if code == "TransactionCanceledException":
            reasons = error.response.get("CancellationReasons", [])
            raise TransactionCancelled(
                [reason.get("Code", "None") for reason in reasons]
            ) from error
        if code == "TransactionInProgressException":
            raise TransientDatabaseError(str(error)) from error
        raise
