"""Processes every sample order file and compares it with the expected result."""

import json

import boto3
import pytest

import seed_data
from aws.workflow_runner import WorkflowRunner, load
from helpers import payment
from shared import db

pytestmark = pytest.mark.aws

EXPECTED = json.loads(
    (seed_data.DATA / "expected_results.json").read_text(encoding="utf-8")
)


@pytest.mark.parametrize("name", EXPECTED)
def test_sample_order(step_functions, aws, template, name):
    seed_data.seed(boto3.resource("dynamodb"), "CustomersTable", "ProductsTable")
    s3 = boto3.client("s3")
    s3.create_bucket(
        Bucket="orders",
        CreateBucketConfiguration={"LocationConstraint": "eu-north-1"},
    )
    s3.put_bucket_versioning(
        Bucket="orders", VersioningConfiguration={"Status": "Enabled"}
    )
    key = f"incoming/{name}.json"
    body = (seed_data.DATA / "orders" / f"{name}.json").read_bytes()
    version = s3.put_object(Bucket="orders", Key=key, Body=body)["VersionId"]

    workflow = WorkflowRunner(
        step_functions, *load(template, "OrderProcessingStateMachine")
    )
    workflow.run(
        {
            "detail": {
                "bucket": {"name": "orders"},
                "object": {"key": key, "version-id": version},
            }
        }
    )

    (record,) = db.orders().scan()["Items"]
    paid = payment(record["orderId"]) or {}
    actual = record | {
        "result": workflow.path[-1],
        "paymentAttempts": paid.get("attempts"),
        "paymentStatus": paid.get("status"),
    }
    expected = EXPECTED[name]
    assert {field: actual.get(field) for field in expected} == expected
