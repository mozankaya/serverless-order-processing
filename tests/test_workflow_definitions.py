"""Checks the workflow definitions without calling AWS."""

import json
import re

import pytest

from conftest import TEMPLATE_PATH


def read_definition(name):
    path = TEMPLATE_PATH.parent / "statemachines" / name
    return path.read_text(encoding="utf-8")


DEFINITIONS = {
    "OrderProcessingStateMachine": read_definition("order_processing.asl.json"),
    "ReportingStateMachine": read_definition("reporting.asl.json"),
}
STATES = json.loads(DEFINITIONS["OrderProcessingStateMachine"])["States"]


def all_states(states):
    for name, state in states.items():
        yield name, state
        for child in [*state.get("Branches", []), state.get("ItemProcessor")]:
            if child:
                yield from all_states(child["States"])


LAMBDA_TASKS = {
    name: state
    for definition in DEFINITIONS.values()
    for name, state in all_states(json.loads(definition)["States"])
    if state.get("Resource") == "arn:aws:states:::lambda:invoke"
}


def test_required_state_types_are_used():
    types = {state["Type"] for _, state in all_states(STATES)}
    assert {"Task", "Choice", "Parallel", "Map", "Succeed", "Fail"} <= types


@pytest.mark.parametrize("name", LAMBDA_TASKS)
def test_lambda_throttling_is_retried(name):
    errors = [set(rule["ErrorEquals"]) for rule in LAMBDA_TASKS[name]["Retry"]]
    assert any("Lambda.TooManyRequestsException" in names for names in errors)


@pytest.mark.parametrize(
    "name",
    [
        "CheckOrder",
        "CalculateTotal",
        "ReserveInventory",
        "ProcessPayment",
        "ConfirmOrder",
    ],
)
def test_unexpected_errors_lead_to_reject_order(name):
    last = STATES[name]["Catch"][-1]
    assert last["ErrorEquals"] == ["States.ALL"]
    assert last["Next"] == "RejectOrder"


def test_reject_order_has_no_catch():
    assert "Catch" not in STATES["RejectOrder"]


def test_map_concurrency_is_limited():
    states = dict(all_states(STATES))
    assert states["CheckProducts"]["MaxConcurrency"] == 5


@pytest.mark.parametrize("name", DEFINITIONS)
def test_every_placeholder_has_a_value(template, name):
    state_machine = template["Resources"][name]
    values = state_machine["Properties"]["DefinitionSubstitutions"]
    assert set(re.findall(r"\$\{(\w+)\}", DEFINITIONS[name])) == set(values)
