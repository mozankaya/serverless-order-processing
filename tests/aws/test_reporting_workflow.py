"""Reporting scenarios evaluated by the real Step Functions engine."""

import boto3
import pytest

from aws.workflow_runner import StateError, WorkflowRunner, load

pytestmark = pytest.mark.aws

EVENT = {"scheduledTime": "2026-12-25T20:00:00Z", "periodMinutes": 1440}


@pytest.fixture
def workflow(step_functions, reports_bucket, template):
    return WorkflowRunner(step_functions, *load(template, "ReportingStateMachine"))


def test_report_is_created(workflow):
    workflow.run(EVENT)
    assert workflow.path == ["AggregateOrders", "WriteReport", "ReportCreated"]
    assert boto3.client("s3").list_objects_v2(Bucket="reports")["KeyCount"] == 1


def test_failed_step_stops_the_execution(workflow):
    def fail(call, arguments):
        raise StateError("KeyError")

    workflow.interceptors["WriteReport"] = fail
    assert workflow.run(EVENT)["status"] == "FAILED"
    assert workflow.path[-1] == "WriteReport"
    assert workflow.calls["WriteReport"] == 3
