"""Check that the customer exists and is allowed to order."""

from shared import db


def handler(event, context):
    customer = db.get(db.customers(), customerId=event["customerId"])
    if customer is None:
        return {"eligible": False, "reason": "CUSTOMER_NOT_FOUND"}
    if customer["eligibilityStatus"] != "ELIGIBLE":
        return {"eligible": False, "reason": "CUSTOMER_BLOCKED"}
    return {"eligible": True, "reason": None}
