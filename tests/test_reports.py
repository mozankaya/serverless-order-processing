import json
from datetime import datetime

import boto3
import pytest

from helpers import confirm, order, pay, register, reject, reserve
from reports import aggregate_orders, write_report
from shared import clock, db

DAILY = {"scheduledTime": "2026-12-25T20:00:00Z", "periodMinutes": 1440}
# 00:03 in Istanbul, so the period is 23:57 - 00:02.
ACROSS_MIDNIGHT = {"scheduledTime": "2026-12-24T21:03:00Z", "periodMinutes": 5}


def add_order(processed_at, status="CONFIRMED", total=100_00):
    moment = datetime.fromisoformat(processed_at)
    db.orders().put_item(
        Item={
            "orderId": f"{status}-{processed_at}",
            "status": status,
            "totalCents": total,
            "processedAt": clock.to_timestamp(moment),
            "reportDate": clock.to_report_date(moment),
        }
    )


def aggregate(event):
    return aggregate_orders.handler(event, None)


def test_daily_report_covers_two_calendar_days(aws):
    add_order("2026-12-24T20:30:00Z")  # 23:30 on 24 December in Istanbul
    add_order("2026-12-25T10:00:00Z", total=50_50)
    add_order("2026-12-25T11:00:00Z", status="REJECTED", total=999_00)

    assert aggregate(DAILY) == {
        "periodStart": "2026-12-24T19:59:00.000Z",
        "periodEnd": "2026-12-25T19:59:00.000Z",
        "totalOrders": 3,
        "successfulOrders": 2,
        "rejectedOrders": 1,
        "totalRevenueCents": 150_50,
    }


def test_short_report_across_midnight_covers_both_days(aws):
    add_order("2026-12-24T20:59:59.999Z")
    add_order("2026-12-24T21:00:00Z")
    assert aggregate(ACROSS_MIDNIGHT)["totalOrders"] == 2


def test_period_includes_its_start_and_excludes_its_end(aws):
    add_order("2026-12-24T19:58:59.999Z")  # before the period
    add_order("2026-12-24T19:59:00Z")  # start
    add_order("2026-12-25T19:58:59.999Z")  # last moment
    add_order("2026-12-25T19:59:00Z")  # end: belongs to the next report
    assert aggregate(DAILY)["totalOrders"] == 2

    next_day = DAILY | {"scheduledTime": "2026-12-26T20:00:00Z"}
    assert aggregate(next_day)["totalOrders"] == 1


def test_all_pages_are_read(monkeypatch):
    confirmed = {"status": "CONFIRMED", "totalCents": 1_00}

    class TwoPages:
        def query(self, ExclusiveStartKey=None, **arguments):
            if ExclusiveStartKey is None:
                return {"Items": [confirmed], "LastEvaluatedKey": "next"}
            return {"Items": [confirmed]}

    monkeypatch.setattr(db, "orders", TwoPages)
    # Two calendar days with two pages each.
    assert aggregate(DAILY)["totalOrders"] == 4


def test_orders_written_by_the_order_functions_are_reported(store):
    register("ORD-1")
    reserve("ORD-1")
    pay("ORD-1")
    confirm("ORD-1")
    register("ORD-2")
    reject("ORD-2")
    register("ORD-3")  # still in progress

    after = datetime.fromisoformat(order("ORD-2")["processedAt"])
    after += aggregate_orders.INDEX_DELAY + aggregate_orders.TICK
    summary = aggregate({"scheduledTime": after.isoformat(), "periodMinutes": 5})
    assert summary["successfulOrders"] == 1
    assert summary["rejectedOrders"] == 1
    assert summary["totalRevenueCents"] == 265_00


@pytest.mark.parametrize(("totals", "revenue"), [([], 0), ([265_05, 100_00], 365.05)])
def test_report_is_stored_once_per_period(reports_bucket, totals, revenue):
    for number, total in enumerate(totals):
        add_order(f"2026-12-25T10:0{number}:00Z", total=total)
    for _ in range(2):
        location = write_report.handler(aggregate(DAILY), None)

    s3 = boto3.client("s3")
    (stored,) = s3.list_objects_v2(Bucket="reports")["Contents"]
    assert stored["Key"] == location["key"]
    assert location["key"] == "reports/2026/12/25/report-2026-12-25T22-59-00.json"

    report = json.loads(
        s3.get_object(Bucket="reports", Key=location["key"])["Body"].read()
    )
    assert report.pop("generatedAt").endswith("Z")
    assert report == {
        "periodStart": "2026-12-24T19:59:00.000Z",
        "periodEnd": "2026-12-25T19:59:00.000Z",
        "totalOrders": len(totals),
        "successfulOrders": len(totals),
        "rejectedOrders": 0,
        "totalRevenue": revenue,
        "currency": "USD",
    }
