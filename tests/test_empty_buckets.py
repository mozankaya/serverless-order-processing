import boto3

from empty_buckets import empty


def test_all_versions_are_deleted(aws):
    s3 = boto3.resource("s3")
    bucket = s3.create_bucket(
        Bucket="orders",
        CreateBucketConfiguration={"LocationConstraint": "eu-north-1"},
    )
    bucket.Versioning().enable()
    for body in (b"1", b"2"):
        bucket.put_object(Key="incoming/order.json", Body=body)

    assert empty(s3, "orders") == 2
    assert empty(s3, "orders") == 0
    bucket.delete()
