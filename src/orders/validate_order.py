"""Read an uploaded order file and validate its content."""

import hashlib
import json
import re
from functools import lru_cache

import boto3

MAX_FILE_BYTES = 100_000
MAX_PRODUCTS = 20
MAX_QUANTITY = 100
PAYMENT_METHODS = {"CREDIT_CARD", "DEBIT_CARD"}
DELIVERY_TYPES = {"STANDARD", "EXPRESS"}
# Optional field used to demonstrate failures with repeatable test orders.
SIMULATIONS = {
    "payment": {
        "TEMPORARY_FAILURE",
        "PERSISTENT_TEMPORARY_FAILURE",
        "PERMANENT_FAILURE",
    },
    "confirmation": {"FAILURE"},
    "notification": {"FAILURE"},
}
ID_PATTERN = re.compile(r"[A-Za-z0-9_-]{1,64}")


@lru_cache(maxsize=None)
def _s3():
    return boto3.client("s3")


def handler(event, context):
    bucket, key, version_id = event["bucket"], event["key"], event["versionId"]
    document, errors = _read_document(bucket, key, version_id)
    if not errors:
        order, errors = _validate(document)
    if not errors:
        return {"valid": True, "order": order}

    return {
        "valid": False,
        "invalidOrder": {
            "orderId": _invalid_order_id(bucket, key, version_id),
            "submittedOrderId": _submitted_order_id(document),
            "errors": errors[:10],
        },
    }


def _read_document(bucket, key, version_id):
    response = _s3().get_object(Bucket=bucket, Key=key, VersionId=version_id)
    if response["ContentLength"] > MAX_FILE_BYTES:
        return None, [f"file must not exceed {MAX_FILE_BYTES} bytes"]
    try:
        # utf-8-sig also accepts files saved with a byte order mark on Windows.
        return json.loads(response["Body"].read().decode("utf-8-sig")), []
    except (ValueError, RecursionError):
        return None, ["file must contain valid JSON"]


def _validate(document):
    if not isinstance(document, dict):
        return None, ["order must be a JSON object"]

    errors = []
    for field in ("orderId", "customerId"):
        if not _is_id(document.get(field)):
            errors.append(f"{field} is missing or invalid")
    if not _is_one_of(document.get("paymentMethod"), PAYMENT_METHODS):
        errors.append("paymentMethod is missing or not supported")
    if not _is_one_of(document.get("deliveryType"), DELIVERY_TYPES):
        errors.append("deliveryType is missing or not supported")

    items, item_errors = _validate_items(document.get("items"))
    simulation = document.get("simulation", {})
    errors += item_errors + _validate_simulation(simulation)
    if errors:
        return None, errors

    return {
        "orderId": document["orderId"],
        "customerId": document["customerId"],
        "items": items,
        "paymentMethod": document["paymentMethod"],
        "deliveryType": document["deliveryType"],
        "simulation": simulation,
    }, []


def _validate_items(items):
    if not isinstance(items, list) or not items:
        return None, ["items must be a non-empty list"]

    quantities = {}
    for position, item in enumerate(items):
        if not isinstance(item, dict) or not _is_id(item.get("productId")):
            return None, [f"items[{position}].productId is missing or invalid"]
        quantity = item.get("quantity")
        # type() is used because bool is a subclass of int.
        if type(quantity) is not int or quantity < 1:
            return None, [f"items[{position}].quantity must be a positive integer"]
        # A transaction cannot contain the same product twice, so lines are merged.
        product_id = item["productId"]
        quantities[product_id] = quantities.get(product_id, 0) + quantity

    if len(quantities) > MAX_PRODUCTS:
        return None, [f"items must not contain more than {MAX_PRODUCTS} products"]
    if max(quantities.values()) > MAX_QUANTITY:
        return None, [f"quantity per product must not exceed {MAX_QUANTITY}"]
    return [
        {"productId": product_id, "quantity": quantity}
        for product_id, quantity in quantities.items()
    ], []


def _validate_simulation(simulation):
    if not isinstance(simulation, dict):
        return ["simulation must be a JSON object"]
    return [
        f"simulation.{name} is not supported"
        for name, value in simulation.items()
        if not _is_one_of(value, SIMULATIONS.get(name, set()))
    ]


def _is_id(value):
    return isinstance(value, str) and ID_PATTERN.fullmatch(value) is not None


def _is_one_of(value, allowed):
    return isinstance(value, str) and value in allowed


def _submitted_order_id(document):
    order_id = document.get("orderId") if isinstance(document, dict) else None
    return order_id if _is_id(order_id) else None


def _invalid_order_id(bucket, key, version_id):
    """Identify the file, so that a repeated event maps to the same record.

    IDs in valid orders cannot contain '#', so this never matches a real order.
    """
    identity = json.dumps([bucket, key, version_id])
    return "INVALID#" + hashlib.sha256(identity.encode()).hexdigest()[:32]
