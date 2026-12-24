"""In-memory AWS services, created from the resources in template.yaml."""

from pathlib import Path

import boto3
import pytest
from botocore.config import Config
from cfnlint.decode import cfn_yaml
from moto import mock_aws

from shared import db, storage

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
        storage.s3.cache_clear()
        client = boto3.client("dynamodb")
        for table in TABLES.values():
            client.create_table(
                TableName=table, **template["Resources"][table]["Properties"]
            )
        yield
    db._resource.cache_clear()
    storage.s3.cache_clear()


@pytest.fixture
def reports_bucket(aws, monkeypatch):
    monkeypatch.setenv("REPORTS_BUCKET", "reports")
    boto3.client("s3").create_bucket(
        Bucket="reports",
        CreateBucketConfiguration={"LocationConstraint": "eu-north-1"},
    )


@pytest.fixture(scope="session")
def step_functions():
    """A real client. It keeps its credentials when the other services are mocked."""
    credentials = boto3.Session().get_credentials().get_frozen_credentials()
    return boto3.client(
        "stepfunctions",
        region_name="eu-north-1",
        aws_access_key_id=credentials.access_key,
        aws_secret_access_key=credentials.secret_key,
        aws_session_token=credentials.token,
        # TestState has a low request rate limit, so the client slows down when throttled.
        config=Config(retries={"mode": "adaptive", "total_max_attempts": 10}),
    )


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
