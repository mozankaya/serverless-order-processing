"""Delete every object version in the order and report buckets of a stack.

CloudFormation cannot delete buckets that contain objects. This cannot be undone.
"""

import argparse

import boto3


def empty(s3, bucket):
    """Delete all versions and return how many were deleted."""
    results = s3.Bucket(bucket).object_versions.delete()
    errors = [error for result in results for error in result.get("Errors", [])]
    if errors:
        raise RuntimeError(f"Could not empty {bucket}: {errors[0]}")
    return sum(len(result.get("Deleted", [])) for result in results)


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
    buckets = [outputs["OrdersBucketName"], outputs["ReportsBucketName"]]

    print("All objects in these buckets will be permanently deleted:")
    print("\n".join(f"  {bucket}" for bucket in buckets))
    if input("Type 'delete' to continue: ") != "delete":
        raise SystemExit("Nothing was deleted.")
    for bucket in buckets:
        print(f"{bucket}: {empty(session.resource('s3'), bucket)} versions deleted")


if __name__ == "__main__":
    main()
