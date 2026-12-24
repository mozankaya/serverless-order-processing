"""Runs a workflow locally, one state at a time.

The Step Functions TestState API evaluates every state, including its Retry and
Catch rules. The Lambda functions run in this process against in-memory tables.
No AWS resources are created or changed.
"""

import json
from importlib import import_module

import boto3

from conftest import TEMPLATE_PATH

ACCOUNT = "000000000000"


class WorkflowRunner:
    def __init__(self, client, definition, handlers):
        self.client = client
        self.definition = definition
        self.handlers = handlers
        self.states = json.loads(definition)["States"]
        self.interceptors = {}

    def run(self, event, execution="execution-1"):
        self.context = json.dumps({"Execution": {"Id": execution}})
        self.path = []
        self.calls = {}
        name, data, variables = json.loads(self.definition)["StartAt"], event, {}
        while True:
            self.path.append(name)
            result = self._run_state(name, self.states[name], data, variables)
            if result["status"] == "FAILED" or "nextState" not in result:
                return result
            name = result["nextState"]
            data = json.loads(result.get("output", "{}"))
            variables = _variables(result)

    def _run_state(self, name, state, data, variables):
        runner = {
            "Task": self._run_task,
            "Parallel": self._run_parallel,
            "Map": self._run_map,
        }.get(state["Type"])
        if runner:
            return runner(name, state, data, variables)
        return self._test(name, data, variables)

    def _run_task(self, name, state, data, variables):
        # The error is only used to read the arguments that the state would send.
        probe = self._test(name, data, variables, _error("Probe"))
        arguments = json.loads(probe["inspectionData"]["afterArguments"])
        retries = {}
        while True:
            mock, error = self._invoke(name, state, arguments)
            retry = self._matching_retrier(state, error)
            result = self._test(
                name, data, variables, mock, retries=retries.get(retry, 0)
            )
            if result["status"] != "RETRIABLE":
                return result
            retries[retry] = retries.get(retry, 0) + 1

    def _run_parallel(self, name, state, data, variables):
        branches = state["Branches"]
        inputs = [data] * len(branches)
        return self._run_children(name, branches, inputs, data, variables)

    def _run_map(self, name, state, data, variables):
        assert state["Items"] == "{% $order.items %}"
        items = variables["order"]["items"]
        children = [state["ItemProcessor"]] * len(items)
        return self._run_children(name, children, items, data, variables)

    def _run_children(self, name, children, inputs, data, variables):
        """Run nested workflows that have one state each."""
        outputs = []
        for child, child_input in zip(children, inputs, strict=True):
            ((child_name, child_state),) = child["States"].items()
            result = self._run_state(child_name, child_state, child_input, variables)
            if result["status"] != "SUCCEEDED":
                mock = _error(result["error"], result.get("cause", ""))
                return self._test(name, data, variables, mock)
            outputs.append(json.loads(result["output"]))
        return self._test(name, data, variables, {"result": json.dumps(outputs)})

    def _invoke(self, name, state, arguments):
        self.calls[name] = self.calls.get(name, 0) + 1
        try:
            if name in self.interceptors:
                self.interceptors[name](self.calls[name], arguments)
            if state["Resource"].endswith("dynamodb:updateItem"):
                boto3.client("dynamodb").update_item(**arguments)
                result = {}
            else:
                function = arguments["FunctionName"].rsplit(":", 1)[1]
                payload = self.handlers[function](arguments["Payload"], None)
                # The JSON round trip fails for values that Lambda cannot return.
                result = {"Payload": json.loads(json.dumps(payload))}
        except StateError as error:
            return _error(error.name), error.name
        except Exception as error:
            return _error(type(error).__name__, str(error)), type(error).__name__
        return {"result": json.dumps(result), "fieldValidationMode": "NONE"}, None

    @staticmethod
    def _matching_retrier(state, error):
        for index, retrier in enumerate(state["Retry"]):
            if error in retrier["ErrorEquals"] or "States.ALL" in retrier["ErrorEquals"]:
                return index
        return None

    def _test(self, name, data, variables, mock=None, retries=0):
        request = {
            "definition": self.definition,
            "stateName": name,
            "input": json.dumps(data),
            "variables": json.dumps(variables),
            "inspectionLevel": "DEBUG",
        }
        if mock:
            request |= {"mock": mock, "context": self.context}
            if "errorOutput" in mock:
                request["stateConfiguration"] = {"retrierRetryCount": retries}
        return self.client.test_state(**request)


class StateError(Exception):
    """Raised by interceptors to simulate an error with any name."""

    def __init__(self, name):
        super().__init__(name)
        self.name = name


def load(template, state_machine):
    """Return the workflow definition and handlers of a state machine."""
    resources = template["Resources"]
    properties = resources[state_machine]["Properties"]
    path = TEMPLATE_PATH.parent / properties["DefinitionUri"]
    definition = path.read_text(encoding="utf-8")
    handlers = {}
    for name, value in properties["DefinitionSubstitutions"].items():
        if "Ref" in value:
            replacement = value["Ref"]
        else:
            function = value["Fn::GetAtt"][0]
            replacement = f"arn:aws:lambda:eu-north-1:{ACCOUNT}:function:{function}"
            module, attribute = resources[function]["Properties"]["Handler"].rsplit(
                ".", 1
            )
            handlers[function] = getattr(import_module(module), attribute)
        definition = definition.replace(f"${{{name}}}", replacement)
    return definition, handlers


def _error(name, cause=""):
    return {"errorOutput": {"error": name, "cause": cause}}


def _variables(result):
    return json.loads(result.get("inspectionData", {}).get("variables", "{}"))
