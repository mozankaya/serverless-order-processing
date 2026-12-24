"""Read the price of one product and check its stock.

This early check avoids unnecessary work. ReserveInventory makes the final
decision, because stock can change after this read.
"""

from shared import db


def handler(event, context):
    product_id, quantity = event["productId"], event["quantity"]
    result = {"productId": product_id, "quantity": quantity}

    product = db.get(db.products(), productId=product_id)
    if product is None:
        return result | {"available": False, "reason": "PRODUCT_NOT_FOUND"}

    available = product["availableQuantity"] >= quantity
    return result | {
        "unitPriceCents": int(product["unitPriceCents"]),
        "available": available,
        "reason": None if available else "INSUFFICIENT_STOCK",
    }
