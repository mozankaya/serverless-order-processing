"""Amazon S3 access shared by the Lambda functions."""

from functools import lru_cache

import boto3


@lru_cache(maxsize=None)
def s3():
    return boto3.client("s3")
