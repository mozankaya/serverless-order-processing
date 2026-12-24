import json

import boto3

import seed_data
from helpers import stock
from orders import validate_order
from shared import db

ORDERS = {
    path.stem: json.loads(path.read_text(encoding="utf-8"))
    for path in (seed_data.DATA / "orders").glob("*.json")
}
EXPECTED = json.loads(
    (seed_data.DATA / "expected_results.json").read_text(encoding="utf-8")
)


def test_seed_restores_the_original_stock(aws):
    dynamodb = boto3.resource("dynamodb")
    assert seed_data.seed(dynamodb, "CustomersTable", "ProductsTable") == 7
    db.products().update_item(
        Key={"productId": "P100"},
        UpdateExpression="SET availableQuantity = :zero",
        ExpressionAttributeValues={":zero": 0},
    )
    seed_data.seed(dynamodb, "CustomersTable", "ProductsTable")
    assert stock("P100") == (50, 0)


def test_every_order_file_has_an_expected_result():
    assert ORDERS.keys() == EXPECTED.keys()


def test_only_the_invalid_order_file_fails_validation():
    invalid = {
        name for name, order in ORDERS.items() if validate_order._validate(order)[1]
    }
    assert invalid == {"t02-invalid-order"}


def test_order_ids_are_unique():
    assert len({order["orderId"] for order in ORDERS.values()}) == len(ORDERS)
