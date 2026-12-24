"""Load the sample customers and products into the deployed tables.

Running it again restores the original prices and stock. Orders are not changed.
Do not run it while orders are being processed.
"""

import argparse
import json
from pathlib import Path

import boto3

DATA = Path(__file__).parent.parent / "data"


def seed(dynamodb, customers_table, products_table):
    """Write the sample records and return how many were written."""
    count = 0
    for table, file in [
        (customers_table, "customers.json"),
        (products_table, "products.json"),
    ]:
        records = json.loads((DATA / file).read_text(encoding="utf-8"))
        with dynamodb.Table(table).batch_writer() as batch:
            for record in records:
                batch.put_item(Item=record)
        count += len(records)
    return count


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--stack-name", default="serverless-order-processing")
    parser.add_argument("--region", default="eu-north-1")
    arguments = parser.parse_args()

    session = boto3.Session(region_name=arguments.region)
    stacks = session.client("cloudformation").describe_stacks(
        StackName=arguments.stack_name
    )
    outputs = {
        output["OutputKey"]: output["OutputValue"]
        for output in stacks["Stacks"][0]["Outputs"]
    }
    count = seed(
        session.resource("dynamodb"),
        outputs["CustomersTableName"],
        outputs["ProductsTableName"],
    )
    print(f"Loaded {count} records into {arguments.stack_name}.")


if __name__ == "__main__":
    main()
