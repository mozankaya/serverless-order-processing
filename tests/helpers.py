"""Runs the functions in workflow order and reads the resulting records."""

from orders import (
    calculate_total,
    check_product,
    confirm_order,
    process_payment,
    register_order,
    reject_order,
    reserve_inventory,
)
from shared import db

ITEMS = [{"productId": "P100", "quantity": 2}, {"productId": "P200", "quantity": 1}]


def register(order_id="ORD-1", execution="execution-1"):
    order = {
        "orderId": order_id,
        "customerId": "CUST-101",
        "paymentMethod": "CREDIT_CARD",
        "deliveryType": "EXPRESS",
    }
    event = {"order": order, "executionArn": execution}
    return register_order.handler(event, None)


def reservation(order_id="ORD-1", items=ITEMS):
    checked = [check_product.handler(item, None) for item in items]
    totals = calculate_total.handler(
        {"items": checked, "deliveryType": "EXPRESS"}, None
    )
    return {"orderId": order_id, "items": checked, "totals": totals}


def reserve(order_id="ORD-1", items=ITEMS):
    return reserve_inventory.handler(reservation(order_id, items), None)


def pay(order_id="ORD-1", simulated=None):
    event = {
        "orderId": order_id,
        "amountCents": int(order(order_id)["totalCents"]),
        "paymentMethod": "CREDIT_CARD",
        "simulation": {"payment": simulated} if simulated else {},
    }
    return process_payment.handler(event, None)


def confirm(order_id="ORD-1", simulation=None):
    event = {"orderId": order_id, "simulation": simulation or {}}
    return confirm_order.handler(event, None)


def reject(order_id="ORD-1", reason="TEST", failure_type="BUSINESS"):
    event = {"orderId": order_id, "reason": reason, "failureType": failure_type}
    return reject_order.handler(event, None)


def order(order_id="ORD-1"):
    return db.get(db.orders(), orderId=order_id)


def payment(order_id="ORD-1"):
    return db.get(db.payments(), orderId=order_id)


def stock(product_id):
    """Return (available, reserved)."""
    product = db.get(db.products(), productId=product_id)
    return int(product["availableQuantity"]), int(product["reservedQuantity"])
