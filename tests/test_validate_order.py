import json

import boto3
import pytest

from orders import validate_order

VALID = {
    "orderId": "ORD-1001",
    "customerId": "CUST-101",
    "items": [
        {"productId": "P100", "quantity": 2},
        {"productId": "P200", "quantity": 1},
    ],
    "paymentMethod": "CREDIT_CARD",
    "deliveryType": "EXPRESS",
}


@pytest.fixture
def upload(aws):
    s3 = boto3.client("s3")
    s3.create_bucket(
        Bucket="orders",
        CreateBucketConfiguration={"LocationConstraint": "eu-north-1"},
    )
    s3.put_bucket_versioning(
        Bucket="orders", VersioningConfiguration={"Status": "Enabled"}
    )

    def put(body):
        key = "incoming/order.json"
        version = s3.put_object(Bucket="orders", Key=key, Body=body)["VersionId"]
        return {"bucket": "orders", "key": key, "versionId": version}

    return put


def validate(event):
    return validate_order.handler(event, None)


def test_valid_order(upload):
    result = validate(upload(json.dumps(VALID)))
    assert result == {"valid": True, "order": VALID | {"simulation": {}}}


def test_file_with_byte_order_mark_is_accepted(upload):
    assert validate(upload(json.dumps(VALID).encode("utf-8-sig")))["valid"]


def test_repeated_products_are_merged(upload):
    items = [{"productId": "P100", "quantity": 2}, {"productId": "P100", "quantity": 3}]
    result = validate(upload(json.dumps(VALID | {"items": items})))
    assert result["order"]["items"] == [{"productId": "P100", "quantity": 5}]


@pytest.mark.parametrize(
    "change",
    [
        {"orderId": None},
        {"orderId": "INVALID#1"},
        {"orderId": "ORD-1\n"},
        {"customerId": ""},
        {"paymentMethod": "CASH"},
        {"paymentMethod": []},
        {"deliveryType": None},
        {"items": []},
        {"items": "P100"},
        {"items": ["P100"]},
        {"items": [{"productId": "P100"}]},
        {"items": [{"productId": "P100", "quantity": 0}]},
        {"items": [{"productId": "P100", "quantity": 1.5}]},
        {"items": [{"productId": "P100", "quantity": True}]},
        {"items": [{"productId": "P100", "quantity": 60}] * 2},
        {"items": [{"productId": f"P{n}", "quantity": 1} for n in range(21)]},
        {"simulation": {"payment": "UNKNOWN"}},
        {"simulation": {"other": "FAILURE"}},
        {"simulation": "FAILURE"},
    ],
)
def test_invalid_field(upload, change):
    result = validate(upload(json.dumps(VALID | change)))
    assert result["valid"] is False
    assert result["invalidOrder"]["errors"]


@pytest.mark.parametrize(
    "body", ["", "{", "[]", "null", b"\xff\xfe\x00", "[" * 90_000, " " * 100_001]
)
def test_unreadable_file(upload, body):
    result = validate(upload(body))
    assert result["valid"] is False
    assert result["invalidOrder"]["submittedOrderId"] is None


def test_invalid_order_id_identifies_the_uploaded_file(upload):
    broken = json.dumps(VALID | {"items": []})
    first, second = upload(broken), upload(broken)

    invalid = validate(first)["invalidOrder"]
    assert invalid["orderId"].startswith("INVALID#")
    assert invalid["submittedOrderId"] == "ORD-1001"
    assert validate(first)["invalidOrder"]["orderId"] == invalid["orderId"]
    assert validate(second)["invalidOrder"]["orderId"] != invalid["orderId"]
