"""Inventory, payment, confirmation and rejection working on the same records."""

import pytest

from conftest import add_product
from helpers import (
    confirm,
    order,
    pay,
    payment,
    register,
    reject,
    reservation,
    reserve,
    stock,
)
from orders import reject_order, reserve_inventory, send_notification
from shared import db
from shared.errors import (
    NotificationError,
    OrderStateError,
    PermanentPaymentError,
    SimulatedConfirmationError,
    TemporaryPaymentError,
    TransientDatabaseError,
)

RESERVED = {"reserved": True, "reason": None}
INSUFFICIENT = {"reserved": False, "reason": "INSUFFICIENT_STOCK"}


@pytest.fixture
def registered(store):
    register()


@pytest.fixture
def reserved(registered):
    assert reserve() == RESERVED


def set_status(status):
    db.orders().update_item(
        Key={"orderId": "ORD-1"},
        UpdateExpression="SET #status = :status",
        ExpressionAttributeNames={"#status": "status"},
        ExpressionAttributeValues={":status": status},
    )


def cancel_transactions(monkeypatch, codes):
    def cancel(actions):
        raise db.TransactionCancelled(codes)

    monkeypatch.setattr(db, "transact_write", cancel)


# ---------- Inventory ----------


def test_reservation_updates_stock_order_and_items(reserved):
    assert stock("P100") == (8, 2)
    assert stock("P200") == (0, 1)
    assert order()["inventoryStatus"] == "RESERVED"
    assert order()["totalCents"] == 265_00
    assert [item["unitPriceCents"] for item in db.get_order_items("ORD-1")] == [
        100_00,
        50_00,
    ]


def test_repeated_reservation_succeeds_without_a_second_deduction(registered):
    event = reservation()
    assert reserve_inventory.handler(event, None) == RESERVED
    # P200 now has no stock left, but this order already owns the last unit.
    assert reserve_inventory.handler(event, None) == RESERVED
    assert stock("P100") == (8, 2)
    assert stock("P200") == (0, 1)


def test_only_one_of_two_orders_gets_the_last_unit(registered):
    register("ORD-2", "execution-2")
    # Both orders see the last unit as available before either one reserves it.
    first, second = reservation("ORD-1"), reservation("ORD-2")

    assert reserve_inventory.handler(first, None) == RESERVED
    assert reserve_inventory.handler(second, None) == INSUFFICIENT
    assert stock("P100") == (8, 2)
    assert stock("P200") == (0, 1)
    assert order("ORD-2")["inventoryStatus"] == "NONE"


def test_order_with_the_maximum_number_of_products(registered):
    items = [{"productId": f"M{n}", "quantity": 1} for n in range(20)]
    for item in items:
        add_product(item["productId"], price=1_00, available=1)

    assert reserve(items=items) == RESERVED
    pay()
    confirm()
    assert all(stock(item["productId"]) == (0, 0) for item in items)


def test_reservation_is_refused_after_rejection_started(registered):
    set_status("REJECTING")
    with pytest.raises(OrderStateError):
        reserve()
    assert stock("P100") == (10, 0)


@pytest.mark.parametrize(
    "codes",
    [
        ["None", "TransactionConflict", "None", "None", "None"],
        ["None", "ConditionalCheckFailed", "TransactionConflict", "None", "None"],
        ["None", "ThrottlingError", "None", "None", "None"],
    ],
)
def test_conflicts_are_not_reported_as_insufficient_stock(
    registered, monkeypatch, codes
):
    cancel_transactions(monkeypatch, codes)
    with pytest.raises(TransientDatabaseError):
        reserve()


def test_unknown_cancellation_reason_is_an_unexpected_error(registered, monkeypatch):
    cancel_transactions(monkeypatch, ["None", "ValidationError", "None", "None", "None"])
    with pytest.raises(db.TransactionCancelled):
        reserve()


# ---------- Payment ----------


def test_repeated_payment_charges_once(reserved):
    assert pay() == pay()
    assert payment()["status"] == "SUCCEEDED"
    assert payment()["attempts"] == 1


def test_temporary_payment_failure_recovers_on_the_third_attempt(reserved):
    for _ in range(2):
        with pytest.raises(TemporaryPaymentError):
            pay(simulated="TEMPORARY_FAILURE")
    pay(simulated="TEMPORARY_FAILURE")
    assert payment()["status"] == "SUCCEEDED"
    assert payment()["attempts"] == 3


def test_permanent_payment_failure_is_not_attempted_again(reserved):
    for _ in range(2):
        with pytest.raises(PermanentPaymentError):
            pay(simulated="PERMANENT_FAILURE")
    assert payment()["status"] == "FAILED"
    assert payment()["attempts"] == 1


@pytest.mark.parametrize("status", ["REJECTING", "REJECTED"])
def test_late_payment_is_refused(reserved, status):
    set_status(status)
    with pytest.raises(OrderStateError):
        pay()
    assert payment()["status"] == "PENDING"


# ---------- Confirmation ----------


def test_confirmation_is_final_and_repeatable(reserved):
    pay()
    confirm()
    processed_at = order()["processedAt"]
    assert confirm()["status"] == "CONFIRMED"

    assert order()["inventoryStatus"] == "COMMITTED"
    assert order()["processedAt"] == processed_at
    assert order()["reportDate"]
    assert stock("P100") == (8, 0)
    assert stock("P200") == (0, 0)


def test_unpaid_order_cannot_be_confirmed(reserved):
    with pytest.raises(OrderStateError):
        confirm()
    assert order()["status"] == "PROCESSING"
    assert stock("P100") == (8, 2)


def test_price_change_does_not_affect_a_completed_order(reserved):
    pay()
    confirm()
    add_product("P100", price=999_00, available=8)
    assert order()["totalCents"] == 265_00
    assert db.get_order_items("ORD-1")[0]["unitPriceCents"] == 100_00


# ---------- Rejection ----------


def test_rejection_without_a_reservation_does_not_add_stock(registered):
    assert reject()["status"] == "REJECTED"
    assert stock("P100") == (10, 0)
    assert order()["inventoryStatus"] == "NONE"
    assert order()["totalCents"] == 0
    assert order()["reportDate"]


def test_rejection_releases_stock_only_if_this_order_reserved_it(registered):
    register("ORD-2", "execution-2")
    reserve("ORD-2")
    # Items alone must not be treated as a reservation.
    db.order_items().put_item(
        Item={"orderId": "ORD-1", "productId": "P100", "quantity": 2}
    )
    reject("ORD-1")
    assert stock("P100") == (8, 2)


@pytest.mark.parametrize(
    "simulated", ["PERMANENT_FAILURE", "PERSISTENT_TEMPORARY_FAILURE"]
)
def test_rejection_after_failed_payment_releases_stock(reserved, simulated):
    with pytest.raises((PermanentPaymentError, TemporaryPaymentError)):
        pay(simulated=simulated)
    reject(reason="PAYMENT_FAILED")

    assert stock("P100") == (10, 0)
    assert stock("P200") == (1, 0)
    assert payment()["status"] == "FAILED"
    assert order()["inventoryStatus"] == "RELEASED"


def test_failure_after_payment_is_refunded_once(reserved):
    pay()
    with pytest.raises(SimulatedConfirmationError):
        confirm(simulation={"confirmation": "FAILURE"})
    for _ in range(2):
        assert reject(failure_type="TECHNICAL")["status"] == "REJECTED"

    assert payment()["status"] == "REFUNDED"
    assert stock("P100") == (10, 0)
    assert stock("P200") == (1, 0)
    assert order()["failureType"] == "TECHNICAL"


def test_interrupted_rejection_continues(reserved, monkeypatch):
    pay()
    with monkeypatch.context() as patch:
        cancel_transactions(patch, ["TransactionConflict"])
        with pytest.raises(TransientDatabaseError):
            reject(reason="FIRST")
    assert order()["status"] == "REJECTING"

    assert reject(reason="SECOND")["status"] == "REJECTED"
    assert order()["rejectionReason"] == "FIRST"
    assert payment()["status"] == "REFUNDED"
    assert stock("P100") == (10, 0)


def test_confirmed_order_is_not_reverted(reserved):
    pay()
    confirm()
    assert reject()["status"] == "CONFIRMED"
    assert payment()["status"] == "SUCCEEDED"
    assert stock("P100") == (8, 0)


def test_unknown_order_cannot_be_rejected(store):
    with pytest.raises(OrderStateError):
        reject("ORD-404")


def test_invalid_order_is_stored_once_and_keeps_the_real_order(registered):
    event = {
        "invalidOrder": {
            "orderId": "INVALID#1",
            "submittedOrderId": "ORD-1",
            "errors": ["items must be a non-empty list"],
        },
        "executionArn": "execution-2",
    }
    reject_order.handler(event, None)
    first = order("INVALID#1")
    reject_order.handler(event | {"executionArn": "execution-3"}, None)

    assert order("INVALID#1") == first
    assert first["status"] == "REJECTED"
    assert first["reportDate"]
    assert order("ORD-1")["status"] == "PROCESSING"


# ---------- Notification ----------


def test_notification_is_sent_once(reserved, caplog):
    pay()
    confirm()
    for _ in range(2):
        send_notification.handler({"orderId": "ORD-1"}, None)
    assert caplog.messages == [
        "Notification to customer CUST-101: Order ORD-1 is confirmed. Total: $265.00"
    ]
    assert order()["notificationStatus"] == "SENT"


def test_rejected_invalid_order_can_be_notified(store, caplog):
    invalid = {"orderId": "INVALID#1", "submittedOrderId": None, "errors": ["x"]}
    reject_order.handler({"invalidOrder": invalid, "executionArn": "e"}, None)
    send_notification.handler({"orderId": "INVALID#1"}, None)
    assert "INVALID_ORDER" in caplog.text


def test_notification_failure_does_not_change_the_order(reserved):
    pay()
    confirm()
    event = {"orderId": "ORD-1", "simulation": {"notification": "FAILURE"}}
    with pytest.raises(NotificationError):
        send_notification.handler(event, None)
    assert order()["status"] == "CONFIRMED"
