"""End-to-end order scenarios evaluated by the real Step Functions engine."""

import json

import boto3
import pytest

from aws.workflow_runner import StateError, WorkflowRunner, load
from helpers import order, payment, stock
from shared import db

pytestmark = pytest.mark.aws

ORDER = {
    "orderId": "ORD-1",
    "customerId": "CUST-101",
    "items": [
        {"productId": "P100", "quantity": 2},
        {"productId": "P200", "quantity": 1},
    ],
    "paymentMethod": "CREDIT_CARD",
    "deliveryType": "EXPRESS",
}
ALL_STOCK = {"P100": (10, 0), "P200": (1, 0)}


@pytest.fixture(scope="module")
def step_functions():
    """A real client. It keeps its credentials when the other services are mocked."""
    credentials = boto3.Session().get_credentials().get_frozen_credentials()
    return boto3.client(
        "stepfunctions",
        region_name="eu-north-1",
        aws_access_key_id=credentials.access_key,
        aws_secret_access_key=credentials.secret_key,
        aws_session_token=credentials.token,
    )


@pytest.fixture
def workflow(step_functions, store, template):
    s3 = boto3.client("s3")
    s3.create_bucket(
        Bucket="orders",
        CreateBucketConfiguration={"LocationConstraint": "eu-north-1"},
    )
    s3.put_bucket_versioning(
        Bucket="orders", VersioningConfiguration={"Status": "Enabled"}
    )
    return WorkflowRunner(
        step_functions, *load(template, "OrderProcessingStateMachine")
    )


def submit(workflow, execution="execution-1", **changes):
    key = "incoming/order.json"
    upload = boto3.client("s3").put_object(
        Bucket="orders", Key=key, Body=json.dumps(ORDER | changes)
    )
    event = {
        "detail": {
            "bucket": {"name": "orders"},
            "object": {"key": key, "version-id": upload["VersionId"]},
        }
    }
    return workflow.run(event, execution)


def all_stock():
    return {product: stock(product) for product in ALL_STOCK}


def always(error):
    def intercept(call, arguments):
        raise StateError(error)

    return intercept


def test_valid_order_with_multiple_products(workflow):
    submit(workflow)
    assert workflow.path == [
        "ValidateOrder",
        "IsOrderValid",
        "RegisterOrder",
        "IsDuplicate",
        "CheckOrder",
        "AreChecksPassed",
        "CalculateTotal",
        "ReserveInventory",
        "IsStockReserved",
        "ProcessPayment",
        "ConfirmOrder",
        "SendNotification",
        "SelectResult",
        "OrderConfirmed",
    ]
    assert order()["status"] == "CONFIRMED"
    assert order()["totalCents"] == 265_00
    assert order()["notificationStatus"] == "SENT"
    assert all_stock() == {"P100": (8, 0), "P200": (0, 0)}


def test_order_with_one_product(workflow):
    submit(workflow, items=[{"productId": "P100", "quantity": 1}])
    assert workflow.path[-1] == "OrderConfirmed"


def test_invalid_order(workflow):
    submit(workflow, items=[])
    assert workflow.path == [
        "ValidateOrder",
        "IsOrderValid",
        "RejectOrder",
        "SendNotification",
        "SelectResult",
        "OrderRejected",
    ]
    (record,) = db.orders().scan()["Items"]
    assert record["rejectionReason"] == "INVALID_ORDER"
    assert record["executionArn"] == "execution-1"


@pytest.mark.parametrize(
    ("changes", "reason"),
    [
        ({"customerId": "CUST-102"}, "CUSTOMER_BLOCKED"),
        ({"items": [{"productId": "P200", "quantity": 2}]}, "INSUFFICIENT_STOCK"),
        (
            {
                "items": [
                    {"productId": "P100", "quantity": 1},
                    {"productId": "P999", "quantity": 1},
                ]
            },
            "PRODUCT_NOT_FOUND",
        ),
    ],
)
def test_order_rejected_by_the_checks(workflow, changes, reason):
    submit(workflow, **changes)
    assert workflow.path[-1] == "OrderRejected"
    assert "CalculateTotal" not in workflow.path
    assert order()["rejectionReason"] == reason
    assert all_stock() == ALL_STOCK


def test_stock_sold_to_another_order_after_the_check(workflow):
    def sell_last_unit(call, arguments):
        db.products().update_item(
            Key={"productId": "P200"},
            UpdateExpression="SET availableQuantity = :zero",
            ExpressionAttributeValues={":zero": 0},
        )

    workflow.interceptors["ReserveInventory"] = sell_last_unit
    submit(workflow)
    assert workflow.path[-1] == "OrderRejected"
    assert order()["rejectionReason"] == "INSUFFICIENT_STOCK"
    assert payment() is None
    assert stock("P100") == (10, 0)


def test_temporary_payment_failure_recovers(workflow):
    submit(workflow, simulation={"payment": "TEMPORARY_FAILURE"})
    assert workflow.path[-1] == "OrderConfirmed"
    assert workflow.calls["ProcessPayment"] == 3


@pytest.mark.parametrize(
    ("simulated", "calls", "reason"),
    [
        ("PERMANENT_FAILURE", 1, "PAYMENT_DECLINED"),
        ("PERSISTENT_TEMPORARY_FAILURE", 4, "PAYMENT_UNAVAILABLE"),
    ],
)
def test_failed_payment(workflow, simulated, calls, reason):
    submit(workflow, simulation={"payment": simulated})
    assert workflow.path[-1] == "OrderRejected"
    assert workflow.calls["ProcessPayment"] == calls
    assert order()["rejectionReason"] == reason
    assert all_stock() == ALL_STOCK


def test_duplicate_order(workflow):
    submit(workflow)
    submit(workflow, execution="execution-2")
    assert workflow.path[-1] == "DuplicateIgnored"
    assert payment()["attempts"] == 1
    assert order()["duplicateCount"] == 1
    assert all_stock() == {"P100": (8, 0), "P200": (0, 0)}


def test_failure_after_payment_is_reverted(workflow):
    result = submit(workflow, simulation={"confirmation": "FAILURE"})
    assert workflow.path[-1] == "ProcessingFailed"
    assert result["status"] == "FAILED"
    assert "CONFIRMATION_FAILED" in result["cause"]
    assert payment()["status"] == "REFUNDED"
    assert all_stock() == ALL_STOCK


@pytest.mark.parametrize(
    ("step", "reason"),
    [
        ("CheckCustomer", "CHECKS_FAILED"),
        ("CheckProduct", "CHECKS_FAILED"),
        ("CalculateTotal", "PRICING_FAILED"),
        ("ReserveInventory", "RESERVATION_FAILED"),
        ("ProcessPayment", "PAYMENT_FAILED"),
    ],
)
def test_unexpected_error_is_reverted(workflow, step, reason):
    workflow.interceptors[step] = always("KeyError")
    submit(workflow)
    assert workflow.path[-1] == "ProcessingFailed"
    assert workflow.calls[step] == 3
    assert order()["rejectionReason"] == reason
    assert order()["failureType"] == "TECHNICAL"
    assert all_stock() == ALL_STOCK


def test_lost_confirmation_response_does_not_revert_the_order(workflow):
    confirm = workflow.handlers["ConfirmOrderFunction"]

    def confirm_and_fail(event, context):
        confirm(event, context)
        raise TimeoutError

    workflow.handlers["ConfirmOrderFunction"] = confirm_and_fail
    submit(workflow)
    assert "RejectOrder" in workflow.path
    assert workflow.path[-1] == "OrderConfirmed"
    assert payment()["status"] == "SUCCEEDED"


def test_failed_rejection_stops_at_reject_order(workflow):
    workflow.interceptors["RejectOrder"] = always("KeyError")
    result = submit(workflow, customerId="CUST-102")
    assert result["status"] == "FAILED"
    assert workflow.path[-1] == "RejectOrder"
    assert workflow.calls["RejectOrder"] == 3


def test_notification_failure_is_recorded(workflow):
    submit(workflow, simulation={"notification": "FAILURE"})
    assert workflow.path[-1] == "OrderConfirmed"
    assert order()["notificationStatus"] == "FAILED"
    assert workflow.calls["ProcessPayment"] == 1


def test_unrecorded_notification_failure_does_not_change_the_result(workflow):
    workflow.interceptors["RecordNotificationFailure"] = always("DynamoDB.Error")
    submit(workflow, simulation={"notification": "FAILURE"})
    assert workflow.path[-1] == "OrderConfirmed"
    assert "notificationStatus" not in order()


def test_lambda_throttling_is_retried(workflow):
    def throttle(call, arguments):
        if call <= 5:
            raise StateError("Lambda.TooManyRequestsException")

    workflow.interceptors["ReserveInventory"] = throttle
    submit(workflow)
    assert workflow.path[-1] == "OrderConfirmed"
    assert workflow.calls["ReserveInventory"] == 6


@pytest.mark.parametrize(
    ("source", "bucket", "key", "matches"),
    [
        ("aws.s3", "OrdersBucket", "incoming/order.json", True),
        ("aws.s3", "OrdersBucket", "incoming/order.txt", False),
        ("aws.s3", "OrdersBucket", "archive/order.json", False),
        ("aws.s3", "ReportsBucket", "incoming/order.json", False),
        ("custom", "OrdersBucket", "incoming/order.json", False),
    ],
)
def test_event_rule(template, source, bucket, key, matches):
    state_machine = template["Resources"]["OrderProcessingStateMachine"]
    rule = state_machine["Properties"]["Events"]["OrderUploaded"]["Properties"]
    pattern = json.dumps(rule["Pattern"]).replace(
        '{"Ref": "OrdersBucket"}', '"OrdersBucket"'
    )
    event = {
        "id": "1",
        "account": "000000000000",
        "source": source,
        "time": "2026-12-25T00:00:00Z",
        "region": "eu-north-1",
        "resources": [],
        "detail-type": "Object Created",
        "detail": {"bucket": {"name": bucket}, "object": {"key": key}},
    }
    result = boto3.client("events", region_name="eu-north-1").test_event_pattern(
        EventPattern=pattern, Event=json.dumps(event)
    )
    assert result["Result"] is matches
