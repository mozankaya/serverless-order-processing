"""Run the sample orders on the deployed stack and compare the results.

Orders are only uploaded to S3, so every workflow must start automatically.
A suffix is added to each order ID, so the script can be run more than once.
The sample customers and products are reset first.
"""

import argparse
import json
import time
from datetime import datetime, timedelta, timezone

import boto3

from seed_data import DATA, seed

EXPECTED = json.loads((DATA / "expected_results.json").read_text(encoding="utf-8"))
LAST_UNIT = ("extra-last-unit-a", "extra-last-unit-b")
TIMEOUT_SECONDS = 180


class Stack:
    def __init__(self, name, region):
        session = boto3.Session(region_name=region)
        self.s3 = session.client("s3")
        self.step_functions = session.client("stepfunctions")
        self.dynamodb = session.resource("dynamodb")
        stacks = session.client("cloudformation").describe_stacks(StackName=name)
        self.outputs = {
            output["OutputKey"]: output["OutputValue"]
            for output in stacks["Stacks"][0]["Outputs"]
        }
        self.started = datetime.now(timezone.utc) - timedelta(seconds=5)
        self.executions = {}

    def reset_products(self):
        seed(
            self.dynamodb,
            self.outputs["CustomersTableName"],
            self.outputs["ProductsTableName"],
        )

    def record(self, table, **key):
        name = self.outputs[f"{table}TableName"]
        response = self.dynamodb.Table(name).get_item(Key=key, ConsistentRead=True)
        return response.get("Item", {})

    def stock(self, product_id):
        """Return (available, reserved)."""
        product = self.record("Products", productId=product_id)
        return int(product["availableQuantity"]), int(product["reservedQuantity"])

    def upload(self, key, order):
        self.s3.put_object(
            Bucket=self.outputs["OrdersBucketName"], Key=key, Body=json.dumps(order)
        )

    def wait(self, keys):
        """Wait until the workflow of every uploaded file has ended."""
        deadline = time.monotonic() + TIMEOUT_SECONDS
        while missing := set(keys) - self.executions.keys():
            if time.monotonic() > deadline:
                raise TimeoutError(f"No finished execution for {sorted(missing)}")
            time.sleep(3)
            self._collect_finished_executions()
        return [self.executions[key] for key in keys]

    def _collect_finished_executions(self):
        known = {execution["arn"] for execution in self.executions.values()}
        pages = self.step_functions.get_paginator("list_executions").paginate(
            stateMachineArn=self.outputs["OrderProcessingStateMachineArn"]
        )
        for page in pages:
            for summary in page["executions"]:
                if summary["startDate"] < self.started:
                    return
                arn = summary["executionArn"]
                if summary["status"] == "RUNNING" or arn in known:
                    continue
                self._store_execution(arn)

    def _store_execution(self, arn):
        execution = self.step_functions.describe_execution(executionArn=arn)
        key = json.loads(execution["input"])["detail"]["object"]["key"]
        events = self.step_functions.get_execution_history(
            executionArn=arn, reverseOrder=True, maxResults=1000
        )["events"]
        last_state = next(
            event["stateEnteredEventDetails"]["name"]
            for event in events
            if "stateEnteredEventDetails" in event
        )
        self.executions[key] = {
            "arn": arn,
            "status": execution["status"],
            "result": last_state,
        }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--stack-name", default="serverless-order-processing")
    parser.add_argument("--region", default="eu-north-1")
    arguments = parser.parse_args()

    stack = Stack(arguments.stack_name, arguments.region)
    suffix = datetime.now(timezone.utc).strftime("%H%M%S")
    checks = []

    def check(name, passed, detail):
        checks.append(passed)
        print(f"{'PASS' if passed else 'FAIL'}  {name}: {detail}", flush=True)

    def key(name):
        return f"incoming/{suffix}-{name}.json"

    def upload(name):
        order = json.loads(
            (DATA / "orders" / f"{name}.json").read_text(encoding="utf-8")
        )
        order["orderId"] += f"-{suffix}"
        stack.upload(key(name), order)
        return order["orderId"]

    def actual(name, order_id):
        (execution,) = stack.wait([key(name)])
        if execution["result"] == "OrderRejected" and name == "t02-invalid-order":
            order_id = invalid_order_id(stack, execution["arn"])
        order = stack.record("Orders", orderId=order_id)
        payment = stack.record("Payments", orderId=order_id)
        return order | {
            "result": execution["result"],
            "paymentAttempts": payment.get("attempts"),
            "paymentStatus": payment.get("status"),
        }

    stack.reset_products()

    # T9 runs alone, so the stock change belongs only to this order.
    before = stack.stock("P100")
    order_id = upload("t09-inventory-update")
    compare(check, "t09-inventory-update", actual("t09-inventory-update", order_id))
    after = stack.stock("P100")
    check("T9 stock", after == (before[0] - 3, 0), f"{before} -> {after}")

    # All other orders are uploaded together and run concurrently.
    names = [name for name in EXPECTED if name != "t09-inventory-update"]
    order_ids = {name: upload(name) for name in names}
    stack.wait([key(name) for name in names])
    for name in names:
        if name not in LAST_UNIT:
            compare(check, name, actual(name, order_ids[name]))

    results = sorted(
        (order["result"], order.get("rejectionReason", "-"))
        for order in (actual(name, order_ids[name]) for name in LAST_UNIT)
    )
    check(
        "Last unit requested twice",
        results == [("OrderConfirmed", "-"), ("OrderRejected", "INSUFFICIENT_STOCK")],
        results,
    )

    # T8: the same order arrives again in a second file.
    before = stack.stock("P100")
    order = json.loads(
        (DATA / "orders" / "t08-duplicate-order.json").read_text(encoding="utf-8")
    )
    order["orderId"] = order_ids["t08-duplicate-order"]
    stack.upload(key("t08-second-upload"), order)
    (execution,) = stack.wait([key("t08-second-upload")])
    payment = stack.record("Payments", orderId=order["orderId"])
    stored = stack.record("Orders", orderId=order["orderId"])
    check(
        "T8 second upload",
        execution["result"] == "DuplicateIgnored"
        and payment["attempts"] == 1
        and stored["duplicateCount"] == 1
        and stack.stock("P100") == before,
        f"{execution['result']}, payment attempts {payment['attempts']}, "
        f"stock {before} -> {stack.stock('P100')}",
    )

    # T10: the price changes after the order was completed.
    order_id = order_ids["t10-price-change"]
    stack.dynamodb.Table(stack.outputs["ProductsTableName"]).update_item(
        Key={"productId": "P300"},
        UpdateExpression="SET unitPriceCents = :price",
        ExpressionAttributeValues={":price": 44900},
    )
    total = stack.record("Orders", orderId=order_id)["totalCents"]
    item = stack.record("OrderItems", orderId=order_id, productId="P300")
    check(
        "T10 after the price change",
        total == item["unitPriceCents"] == 39900,
        f"product price 44900, order total {total}, item price {item['unitPriceCents']}",
    )

    # Rejected and refunded orders must have returned their stock.
    expected = {"P100": (44, 0), "P200": (25, 0), "P300": (8, 0), "P400": (0, 0)}
    stocks = {product: stack.stock(product) for product in expected}
    check("Final stock (available, reserved)", stocks == expected, stocks)

    print(f"{sum(checks)} of {len(checks)} checks passed. Order ID suffix: {suffix}")
    raise SystemExit(0 if all(checks) else 1)


def compare(check, name, order):
    expected = EXPECTED[name]
    found = {field: order.get(field) for field in expected}
    check(name, found == expected, ", ".join(f"{k}={v}" for k, v in found.items()))


def invalid_order_id(stack, execution_arn):
    """Read the generated ID of an invalid order from the workflow history."""
    pages = stack.step_functions.get_paginator("get_execution_history").paginate(
        executionArn=execution_arn
    )
    for page in pages:
        for event in page["events"]:
            details = event.get("stateExitedEventDetails", {})
            if details.get("name") == "ValidateOrder":
                return json.loads(details["output"])["invalidOrder"]["orderId"]
    raise LookupError(f"ValidateOrder did not finish in {execution_arn}")


if __name__ == "__main__":
    main()
