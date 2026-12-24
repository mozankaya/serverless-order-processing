# Test Scenarios

Order files are in [`data/orders`](../data/orders) and expected results are in [`data/expected_results.json`](../data/expected_results.json). Load the sample data with `scripts/seed_data.py` before running the scenarios. Upload each file to the `incoming/` prefix of the order bucket.

The actual results will be recorded after the scenarios are run on AWS.

## Mandatory scenarios

| Test | Input | Expected result | Actual result |
|---|---|---|---|
| T1 Valid order | `t01-valid-order.json` | `CONFIRMED`, total $91.00, order stored | Pending |
| T2 Invalid order | `t02-invalid-order.json` (negative quantity) | `REJECTED`, `INVALID_ORDER` | Pending |
| T3 Insufficient availability | `t03-insufficient-stock.json` (2 requested, 1 available) | `REJECTED`, `INSUFFICIENT_STOCK`, stock unchanged | Pending |
| T4 Blocked customer | `t04-blocked-customer.json` | `REJECTED`, `CUSTOMER_BLOCKED` | Pending |
| T5 Multiple products | `t05-multiple-products.json` (3 products, express) | `CONFIRMED`, total $631.05 | Pending |
| T6 Temporary payment failure | `t06-temporary-payment-failure.json` | Two failed attempts, then `CONFIRMED` on the third | Pending |
| T7 Permanent payment failure | `t07-permanent-payment-failure.json` | `REJECTED`, `PAYMENT_DECLINED` after one attempt, stock released | Pending |
| T8 Duplicate submission | `t08-duplicate-order.json`, uploaded twice | First `CONFIRMED`, second `DuplicateIgnored`; one payment and one stock deduction | Pending |
| T9 Inventory update | `t09-inventory-update.json` | `CONFIRMED`, available quantity of `P100` decreases by 3 | Pending |
| T10 Price change | `t10-price-change.json`, then change the price of `P300` | Stored order total and unit price stay at $399.00 | Pending |
| T11 Scheduled report | `ReportScheduleState=ENABLED`, `ReportMode=DEMO` | A report appears in S3 every five minutes without manual action | Pending |

T5 calculation: subtotal 2 × $120.00 + $45.50 + $399.00 = $684.50; 10% discount = $68.45; express delivery = $15.00; total = $631.05.

## Additional scenarios

| Scenario | Input | Expected result | Actual result |
|---|---|---|---|
| Failure after payment | `extra-failure-after-payment.json` | Payment refunded, stock released, execution ends in `ProcessingFailed` | Pending |
| Notification failure | `extra-notification-failure.json` | `CONFIRMED` with `notificationStatus=FAILED`; payment not repeated | Pending |
| Payment provider unavailable | `extra-payment-unavailable.json` | `REJECTED`, `PAYMENT_UNAVAILABLE` after four attempts | Pending |
| Last unit requested twice | `extra-last-unit-a.json` and `extra-last-unit-b.json`, uploaded together | Exactly one order is `CONFIRMED`; the other is `REJECTED`, `INSUFFICIENT_STOCK` | Pending |
