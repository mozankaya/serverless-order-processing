# Test Scenarios

Order files are in [`data/orders`](../data/orders) and expected results are in [`data/expected_results.json`](../data/expected_results.json). 
The actual results below were recorded on AWS in `eu-north-1` on 2026-12-25 (Istanbul time). All scenarios passed.

## Run the scenarios

T1–T10 and the additional order scenarios are automated. The script resets the sample data, uploads the files to S3, waits for the workflows and compares the results. It adds a suffix to the order IDs, so it can be repeated:

```powershell
.venv\Scripts\python scripts/run_scenarios.py
```

To run a scenario manually, load the sample data with `scripts/seed_data.py` and upload the file to the `incoming/` prefix of the order bucket.

## Mandatory scenarios

| Test | Input | Expected result | Actual result |
|---|---|---|---|
| T1 Valid order | `t01-valid-order.json` | `CONFIRMED`, total $91.00, order stored | `CONFIRMED`, total $91.00 |
| T2 Invalid order | `t02-invalid-order.json` (negative quantity) | `REJECTED`, `INVALID_ORDER` | `REJECTED`, `INVALID_ORDER` |
| T3 Insufficient availability | `t03-insufficient-stock.json` (2 requested, 1 available) | `REJECTED`, `INSUFFICIENT_STOCK`, stock unchanged | `REJECTED`, `INSUFFICIENT_STOCK` |
| T4 Blocked customer | `t04-blocked-customer.json` | `REJECTED`, `CUSTOMER_BLOCKED` | `REJECTED`, `CUSTOMER_BLOCKED` |
| T5 Multiple products | `t05-multiple-products.json` (3 products, express) | `CONFIRMED`, total $631.05 | `CONFIRMED`, total $631.05 |
| T6 Temporary payment failure | `t06-temporary-payment-failure.json` | Two failed attempts, then `CONFIRMED` on the third | `CONFIRMED` after 3 payment attempts |
| T7 Permanent payment failure | `t07-permanent-payment-failure.json` | `REJECTED`, `PAYMENT_DECLINED` after one attempt, stock released | `REJECTED`, `PAYMENT_DECLINED`, 1 payment attempt |
| T8 Duplicate submission | `t08-duplicate-order.json`, uploaded twice | First `CONFIRMED`, second `DuplicateIgnored`; one payment and one stock deduction | First `CONFIRMED`, second `DuplicateIgnored`; 1 payment attempt; stock of `P100` stayed at 44 |
| T9 Inventory update | `t09-inventory-update.json` | `CONFIRMED`, available quantity of `P100` decreases by 3 | `CONFIRMED`; available quantity of `P100` changed from 50 to 47 |
| T10 Price change | `t10-price-change.json`, then change the price of `P300` | Stored order total and unit price stay at $399.00 | Price changed to $449.00; order total and unit price stayed at $399.00 |
| T11 Scheduled report | `ReportScheduleState=ENABLED`, `ReportMode=DEMO` | A report appears in S3 every five minutes without manual action | Reports created automatically at 01:20 and 01:25 |

T5 calculation: subtotal 2 × $120.00 + $45.50 + $399.00 = $684.50; 10% discount = $68.45; express delivery = $15.00; total = $631.05.

## Additional scenarios

| Scenario | Input | Expected result | Actual result |
|---|---|---|---|
| Failure after payment | `extra-failure-after-payment.json` | Payment refunded, stock released, execution ends in `ProcessingFailed` | `ProcessingFailed`, order `REJECTED`, payment `REFUNDED` |
| Notification failure | `extra-notification-failure.json` | `CONFIRMED` with `notificationStatus=FAILED`; payment not repeated | `CONFIRMED`, `notificationStatus=FAILED` |
| Payment provider unavailable | `extra-payment-unavailable.json` | `REJECTED`, `PAYMENT_UNAVAILABLE` after four attempts | `REJECTED`, `PAYMENT_UNAVAILABLE`, 4 payment attempts |
| Last unit requested twice | `extra-last-unit-a.json` and `extra-last-unit-b.json`, uploaded together | Exactly one order is `CONFIRMED`; the other is `REJECTED`, `INSUFFICIENT_STOCK` | One `CONFIRMED`, one `REJECTED` with `INSUFFICIENT_STOCK` |

After all orders were processed, the stock was `P100` 44, `P200` 25, `P300` 8 and `P400` 0, with nothing reserved. This equals the initial stock minus the confirmed orders, so rejected and refunded orders returned their stock.

## Scheduled report (T11)

The first report covered 16 orders: 8 confirmed and 8 rejected.

| Source | Confirmed | Rejected |
|---|---|---|
| T1–T10 | 6 (T1, T5, T6, T8, T9, T10) | 4 (T2, T3, T4, T7) |
| Additional scenarios | 2 (notification failure, one last-unit order) | 3 (failure after payment, payment unavailable, the other last-unit order) |
| [Redrive test](#failed-compensation-and-redrive) | 0 | 1 (`ORD-REDRIVE-*`, `PAYMENT_DECLINED`) |
| **Total** | **8** | **8** |

The eighth rejected order comes from the redrive test, which is not part of `run_scenarios.py`. It was redriven and rejected at about 01:18 Istanbul time, before the period ended at 01:19. The second upload of T8 is a duplicate and is not counted.

```json
{
  "generatedAt": "2026-12-24T22:20:15.744Z",
  "periodStart": "2026-12-24T22:14:00.000Z",
  "periodEnd": "2026-12-24T22:19:00.000Z",
  "totalOrders": 16,
  "successfulOrders": 8,
  "rejectedOrders": 8,
  "totalRevenue": 1942.05,
  "currency": "USD"
}
```

The second report covered a period without orders and contained zero values. The schedule was disabled after the test.

## Failed compensation and redrive

`RejectOrder` was made unavailable by setting its reserved concurrency to 0 while an order with a declined payment was processed.

| Moment | Execution | Order | Stock of `P200` (available, reserved) |
|---|---|---|---|
| `RejectOrder` retries exhausted | `FAILED` at `RejectOrder`, `Lambda.TooManyRequestsException` | `PROCESSING`, inventory `RESERVED` | 24, 1 |
| After the function was restored and the execution redriven | `SUCCEEDED` | `REJECTED`, inventory `RELEASED` | 25, 0 |

The redrive continued from `RejectOrder`; earlier steps did not run again. The `OrderProcessingFailedAlarm` alarm changed from `OK` to `ALARM` during the test run.
