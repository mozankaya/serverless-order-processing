"""Summarise the orders that received a final result in the reporting period."""

from datetime import datetime, timedelta

from boto3.dynamodb.conditions import Key

from shared import clock, db

# Leaves time for new results to reach the secondary index.
INDEX_DELAY = timedelta(minutes=1)
# Timestamps have millisecond precision, so this is the step between two values.
TICK = timedelta(milliseconds=1)


def handler(event, context):
    end = datetime.fromisoformat(event["scheduledTime"]) - INDEX_DELAY
    start = end - timedelta(minutes=event["periodMinutes"])

    successful = rejected = revenue = 0
    for order in _find_orders(start, end):
        if order["status"] == "CONFIRMED":
            successful += 1
            revenue += int(order["totalCents"])
        else:
            rejected += 1

    return {
        "periodStart": clock.to_timestamp(start),
        "periodEnd": clock.to_timestamp(end),
        "totalOrders": successful + rejected,
        "successfulOrders": successful,
        "rejectedOrders": rejected,
        "totalRevenueCents": revenue,
    }


def _find_orders(start, end):
    """Yield orders from start (inclusive) to end (exclusive)."""
    last = end - TICK
    between = Key("processedAt").between(
        clock.to_timestamp(start), clock.to_timestamp(last)
    )
    for report_date in _report_dates(start, last):
        query = {
            "IndexName": "ReportDateIndex",
            "KeyConditionExpression": Key("reportDate").eq(report_date) & between,
        }
        while True:
            page = db.orders().query(**query)
            yield from page["Items"]
            if "LastEvaluatedKey" not in page:
                break
            query["ExclusiveStartKey"] = page["LastEvaluatedKey"]


def _report_dates(start, last):
    """Return every Istanbul calendar day in the period."""
    day = start.astimezone(clock.ISTANBUL).date()
    last_day = last.astimezone(clock.ISTANBUL).date()
    dates = []
    while day <= last_day:
        dates.append(day.isoformat())
        day += timedelta(days=1)
    return dates
