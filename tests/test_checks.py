from datetime import datetime, timezone

import pytest

from helpers import order, register
from orders import calculate_total, check_customer, check_product
from shared import clock


@pytest.mark.parametrize(
    ("customer_id", "eligible", "reason"),
    [
        ("CUST-101", True, None),
        ("CUST-102", False, "CUSTOMER_BLOCKED"),
        ("CUST-999", False, "CUSTOMER_NOT_FOUND"),
    ],
)
def test_check_customer(store, customer_id, eligible, reason):
    result = check_customer.handler({"customerId": customer_id}, None)
    assert result == {"eligible": eligible, "reason": reason}


@pytest.mark.parametrize(
    ("product_id", "quantity", "reason"),
    [
        ("P100", 10, None),
        ("P100", 11, "INSUFFICIENT_STOCK"),
        ("P999", 1, "PRODUCT_NOT_FOUND"),
    ],
)
def test_check_product(store, product_id, quantity, reason):
    event = {"productId": product_id, "quantity": quantity}
    result = check_product.handler(event, None)
    assert result["reason"] == reason
    assert result["available"] is (reason is None)


@pytest.mark.parametrize(
    ("price", "quantity", "delivery", "total"),
    [
        (250_00, 2, "STANDARD", 500_00),  # exactly $500: no discount
        (500_01, 1, "STANDARD", 450_01),  # above $500: discount of 5000.1 cents
        (500_05, 1, "STANDARD", 450_04),  # half a cent is rounded up
        (300_00, 2, "EXPRESS", 555_00),  # delivery is not discounted
        (490_00, 1, "EXPRESS", 505_00),  # delivery does not trigger the discount
    ],
)
def test_calculate_total(price, quantity, delivery, total):
    items = [{"unitPriceCents": price, "quantity": quantity}]
    result = calculate_total.handler({"items": items, "deliveryType": delivery}, None)
    assert result["totalCents"] == total


def test_register_order_detects_duplicates(store):
    assert register(execution="execution-1") == {"duplicate": False}
    assert register(execution="execution-1") == {"duplicate": False}
    assert register(execution="execution-2") == {"duplicate": True}
    assert order()["executionArn"] == "execution-1"
    assert order()["duplicateCount"] == 1


def test_report_date_uses_istanbul_time():
    before = datetime(2026, 12, 24, 20, 59, 59, tzinfo=timezone.utc)
    midnight = datetime(2026, 12, 24, 21, 0, tzinfo=timezone.utc)
    assert clock.to_report_date(before) == "2026-12-24"
    assert clock.to_report_date(midnight) == "2026-12-25"
    assert clock.to_timestamp(midnight) == "2026-12-24T21:00:00.000Z"
