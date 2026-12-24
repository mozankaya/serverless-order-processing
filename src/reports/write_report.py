"""Store an order summary in S3."""

import json
import os
from datetime import datetime

from shared import clock
from shared.storage import s3


def handler(event, context):
    report = {
        "generatedAt": clock.to_timestamp(clock.utc_now()),
        "periodStart": event["periodStart"],
        "periodEnd": event["periodEnd"],
        "totalOrders": event["totalOrders"],
        "successfulOrders": event["successfulOrders"],
        "rejectedOrders": event["rejectedOrders"],
        "totalRevenue": event["totalRevenueCents"] / 100,
        "currency": "USD",
    }
    bucket, key = os.environ["REPORTS_BUCKET"], _key(event["periodEnd"])
    s3().put_object(
        Bucket=bucket,
        Key=key,
        Body=json.dumps(report, indent=2),
        ContentType="application/json",
    )
    return {"bucket": bucket, "key": key}


def _key(period_end):
    """Derive the name from the period, so a repeated run replaces its own report."""
    end = datetime.fromisoformat(period_end).astimezone(clock.ISTANBUL)
    return end.strftime("reports/%Y/%m/%d/report-%Y-%m-%dT%H-%M-%S.json")
