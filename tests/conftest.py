"""In-memory AWS services, created from the resources in template.yaml."""

from pathlib import Path

import boto3
import pytest
from cfnlint.decode import cfn_yaml
from moto import mock_aws

from orders import validate_order
from shared import db

TEMPLATE_PATH = Path(__file__).parent.parent / "template.yaml"
TABLES = {
    "CUSTOMERS_TABLE": "CustomersTable",
    "PRODUCTS_TABLE": "ProductsTable",
    "ORDERS_TABLE": "OrdersTable",
    "ORDER_ITEMS_TABLE": "OrderItemsTable",
    "PAYMENTS_TABLE": "PaymentsTable",
}

# Step Functions calls are not mocked. Only the tests in tests/aws make them.
MOTO_CONFIG = {"core": {"passthrough": {"urls": [r"https://[^/]*states\."]}}}


@pytest.fixture(scope="session")
def template():
    return cfn_yaml.load(str(TEMPLATE_PATH))


@pytest.fixture
def aws(monkeypatch, template):
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "testing")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "testing")
    monkeypatch.setenv("AWS_DEFAULT_REGION", "eu-north-1")
    monkeypatch.delenv("AWS_PROFILE", raising=False)
    for variable, table in TABLES.items():
        monkeypatch.setenv(variable, table)

    with mock_aws(config=MOTO_CONFIG):
        db._resource.cache_clear()
        validate_order._s3.cache_clear()
        client = boto3.client("dynamodb")
        for table in TABLES.values():
            client.create_table(
                TableName=table, **template["Resources"][table]["Properties"]
            )
        yield
    db._resource.cache_clear()
    validate_order._s3.cache_clear()


@pytest.fixture
def store(aws):
    """Two products and two customers."""
    db.customers().put_item(
        Item={"customerId": "CUST-101", "name": "Ada", "eligibilityStatus": "ELIGIBLE"}
    )
    db.customers().put_item(
        Item={"customerId": "CUST-102", "name": "Bob", "eligibilityStatus": "BLOCKED"}
    )
    add_product("P100", price=100_00, available=10)
    add_product("P200", price=50_00, available=1)


def add_product(product_id, price, available):
    db.products().put_item(
        Item={
            "productId": product_id,
            "name": product_id,
            "unitPriceCents": price,
            "availableQuantity": available,
            "reservedQuantity": 0,
        }
    )
