"""Checks the storage design in template.yaml without calling AWS."""

from importlib import import_module
from pathlib import Path

import pytest
from cfnlint.decode import cfn_yaml

TEMPLATE_PATH = Path(__file__).parent.parent / "template.yaml"
RESOURCES = cfn_yaml.load(str(TEMPLATE_PATH))["Resources"]


def properties(name):
    return RESOURCES[name]["Properties"]


def key_schema(schema):
    return [(key["AttributeName"], key["KeyType"]) for key in schema]


@pytest.mark.parametrize(
    ("table", "expected_keys"),
    [
        ("CustomersTable", [("customerId", "HASH")]),
        ("ProductsTable", [("productId", "HASH")]),
        ("OrdersTable", [("orderId", "HASH")]),
        ("OrderItemsTable", [("orderId", "HASH"), ("productId", "RANGE")]),
        ("PaymentsTable", [("orderId", "HASH")]),
    ],
)
def test_table_keys_and_billing(table, expected_keys):
    assert key_schema(properties(table)["KeySchema"]) == expected_keys
    assert properties(table)["BillingMode"] == "PAY_PER_REQUEST"


def test_orders_can_be_queried_by_report_date():
    (index,) = properties("OrdersTable")["GlobalSecondaryIndexes"]

    assert key_schema(index["KeySchema"]) == [
        ("reportDate", "HASH"),
        ("processedAt", "RANGE"),
    ]
    assert set(index["Projection"]["NonKeyAttributes"]) == {"status", "totalCents"}


def test_orders_bucket_is_versioned_and_sends_events():
    bucket = properties("OrdersBucket")

    assert bucket["VersioningConfiguration"]["Status"] == "Enabled"
    events = bucket["NotificationConfiguration"]["EventBridgeConfiguration"]
    assert events["EventBridgeEnabled"] is True


def test_reports_bucket_sends_no_events():
    assert "NotificationConfiguration" not in properties("ReportsBucket")


@pytest.mark.parametrize("bucket", ["OrdersBucket", "ReportsBucket"])
def test_buckets_block_public_access(bucket):
    settings = properties(bucket)["PublicAccessBlockConfiguration"]

    assert len(settings) == 4
    assert all(value is True for value in settings.values())


def functions():
    return {
        name: resource["Properties"]
        for name, resource in RESOURCES.items()
        if resource["Type"] == "AWS::Serverless::Function"
    }


def test_every_function_has_its_own_handler():
    handlers = [function["Handler"] for function in functions().values()]

    assert len(handlers) == len(set(handlers)) == 12
    for handler in handlers:
        module, name = handler.rsplit(".", 1)
        assert callable(getattr(import_module(module), name))


def test_schedule_is_disabled_by_default(template):
    schedule = properties("ReportingStateMachine")["Events"]["ReportSchedule"]

    assert template["Parameters"]["ReportScheduleState"]["Default"] == "DISABLED"
    assert schedule["Properties"]["State"] == {"Ref": "ReportScheduleState"}
    assert schedule["Properties"]["ScheduleExpressionTimezone"] == "Europe/Istanbul"


@pytest.mark.parametrize(
    ("alarm", "state_machine"),
    [
        ("OrderProcessingFailedAlarm", "OrderProcessingStateMachine"),
        ("ReportingFailedAlarm", "ReportingStateMachine"),
    ],
)
def test_failed_executions_trigger_an_alarm(alarm, state_machine):
    assert properties(alarm)["MetricName"] == "ExecutionsFailed"
    (dimension,) = properties(alarm)["Dimensions"]
    assert dimension["Value"] == {"Ref": state_machine}
