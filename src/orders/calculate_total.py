"""Calculate the order amount in integer cents."""

DISCOUNT_THRESHOLD_CENTS = 500_00
DISCOUNT_PERCENT = 10
EXPRESS_DELIVERY_CENTS = 15_00


def handler(event, context):
    subtotal = sum(
        item["unitPriceCents"] * item["quantity"] for item in event["items"]
    )
    discount = 0
    if subtotal > DISCOUNT_THRESHOLD_CENTS:
        # Adding 50 rounds half a cent up.
        discount = (subtotal * DISCOUNT_PERCENT + 50) // 100
    delivery = EXPRESS_DELIVERY_CENTS if event["deliveryType"] == "EXPRESS" else 0

    return {
        "subtotalCents": subtotal,
        "discountCents": discount,
        "deliveryCents": delivery,
        "totalCents": subtotal - discount + delivery,
    }
