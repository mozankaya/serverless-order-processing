# Serverless Order Processing: Implementation Plan

SE 4458 Assignment 3. Technologies: AWS SAM, Python, DynamoDB, Step Functions Standard Workflows.

**Status:** Implemented and deployed. The current documentation is in [README.md](README.md).

## 1. Lambda functions

| Function | Responsibility |
|---|---|
| `ValidateOrder` | Reads the file from S3, validates the schema, merges lines with the same product |
| `RegisterOrder` | Claims the `orderId` with a conditional write and detects duplicates |
| `CheckCustomer` | Checks that the customer exists and is eligible |
| `CheckProduct` | Reads the price and stock of a single product (runs inside the Map state) |
| `CalculateTotal` | Calculates the subtotal, discount and delivery charge |
| `ReserveInventory` | Reserves all products in one transaction and stores the items with their prices |
| `ProcessPayment` | Takes a simulated payment; `orderId` is the idempotency key |
| `ConfirmOrder` | Sets the order to `CONFIRMED` and turns the reservation into a final sale |
| `RejectOrder` | Refunds the payment and releases stock when needed, then sets the order to `REJECTED`. Also stores invalid orders |
| `SendNotification` | Sends a simulated notification for confirmed and rejected orders |
| `AggregateOrders` | Queries and summarises the orders in the reporting period |
| `WriteReport` | Writes the report to S3 |

## 2. Workflows

### 2.1 Order processing workflow

Trigger: a file is uploaded to `incoming/*.json` in the order bucket and an EventBridge rule starts the workflow. Reports are written to a separate bucket, so the workflow cannot trigger itself.

1. `ValidateOrder`. Choice: if invalid, go to `RejectOrder`.
2. `RegisterOrder`. Choice: if duplicate, go to `DuplicateIgnored`.
3. Parallel: `CheckCustomer`, and a Map state that runs `CheckProduct` with `MaxConcurrency: 5`.
4. Choice: if the customer is not eligible or stock is insufficient, go to `RejectOrder`.
5. `CalculateTotal`
6. `ReserveInventory`. If stock is insufficient, go to `RejectOrder`.
7. `ProcessPayment`. Temporary failures are retried with exponential backoff.
8. `ConfirmOrder`
9. `SendNotification`
10. Choice: select the final state from the result.

**Concurrency and throttling**

- `MaxConcurrency: 5` limits how many Lambda invocations a single order can start at once.
- The Retry configuration of every Lambda task includes `Lambda.TooManyRequestsException`, together with the other transient Lambda service errors.
- The Lambda concurrency limit of the account is checked before deployment. The limit in `eu-north-1` was 400 on 2026-12-25.

**Error routing**

| Step | Error | Result |
|---|---|---|
| `ValidateOrder`, `RegisterOrder` | Unexpected error | Retry; when retries are exhausted, the execution fails at this step. There is nothing to compensate yet, and the execution can be redriven |
| Parallel/Map, `CalculateTotal`, `ReserveInventory`, `ProcessPayment`, `ConfirmOrder` | Unexpected error | Retry; then Catch to `RejectOrder`, followed by `ProcessingFailed` |
| `ReserveInventory` | Insufficient stock | `RejectOrder`, followed by `OrderRejected` |
| `ProcessPayment` | Permanent payment failure | No retry; `RejectOrder`, followed by `OrderRejected` |
| `ProcessPayment` | Temporary failure, retries exhausted | `RejectOrder`, followed by `OrderRejected` |
| `RejectOrder` | Any error | Retry; when retries are exhausted there is **no Catch**, so the execution fails at this step |
| `SendNotification` | Any error | Retry; then Catch to `RecordNotificationFailure` |
| `RecordNotificationFailure` | Any error | Retry; then Catch to the final Choice state. The order result does not change |

**Retry rules**

- Lambda throttling, Lambda service errors and `TransientDatabaseError`: up to 6 retries with exponential backoff and jitter.
- `TemporaryPaymentError`: up to 3 retries.
- `PermanentPaymentError` and `OrderStateError`: no retry in the inventory, payment and confirmation steps, because the result would not change.
- Any other error: up to 2 retries.

**Rejection reasons set by the workflow**

- Business: `PAYMENT_DECLINED`, `PAYMENT_UNAVAILABLE`, and the reasons returned by the checks and by `ReserveInventory`.
- Technical: `CHECKS_FAILED`, `PRICING_FAILED`, `RESERVATION_FAILED`, `PAYMENT_FAILED`, `CONFIRMATION_FAILED`. Each one identifies the step that failed.

`RejectOrder` receives a `failureType` field, either `BUSINESS` or `TECHNICAL`. This field determines the final state.

**Notification failure**

- `RecordNotificationFailure` is the step that writes `notificationStatus=FAILED`. It is a Task state that calls DynamoDB `UpdateItem` directly, without a Lambda function.
- If this write also fails, the workflow continues to the same final state. The order result, payment and inventory are not affected. The failure remains visible in the execution history.

**Final states**

- `OrderConfirmed` (Succeed)
- `OrderRejected` (Succeed): rejected by a business rule
- `DuplicateIgnored` (Succeed)
- `ProcessingFailed` (Fail): technical failure, compensation completed

Exception: if `ConfirmOrder` stored the confirmation but its response was lost, `RejectOrder` finds the order in `CONFIRMED`. No compensation is performed and the workflow ends in `OrderConfirmed`.

### 2.2 Reporting workflow

1. EventBridge Scheduler starts the workflow and passes the scheduled time.
2. `AggregateOrders` calculates the period and summarises the orders.
3. `WriteReport` writes the report under `reports/YYYY/MM/DD/`.
4. Succeed. If an error persists after retries, the execution fails at that step and can be redriven.

**Enabling the schedule**

The template parameter `ReportScheduleState` turns the schedule on or off. It is **`DISABLED` by default**, so a deployment does not create recurring executions or charges. It is enabled for the demonstration and disabled again afterwards.

The parameter `ReportMode` selects the interval and the period together, so that reports have no gaps or overlaps:

| `ReportMode` | Schedule | Period |
|---|---|---|
| `DAILY` (default) | Every day at 23:00 | 24 hours |
| `DEMO` | Every 5 minutes | 5 minutes |

**Period rules**

- `processedAt` is stored in UTC. `reportDate` is the calendar day of the same instant in **`Europe/Istanbul`** (UTC+3). The schedule uses the same time zone.
- The start of the period is inclusive and the end is exclusive. Consecutive reports never count the same order twice.
- `AggregateOrders` runs a separate Query for **every** `reportDate` covered by the period and merges the results. For example, the daily 23:00 report covers two days, and so does a five-minute report that crosses midnight.
- Every Query applies the `processedAt` range and reads all pages.
- The report file name is derived from the end of the period in Istanbul time. Repeating the same run overwrites the same file instead of creating a new one.

### 2.3 Why Standard

The workflow handles payments. Standard Workflows provide exactly-once workflow execution, visual history and redrive. Express Workflows are cheaper, but asynchronous Express executions are at-least-once and do not support redrive. Even in Standard Workflows, Lambda invocations can repeat because of Retry, so the functions are also idempotent.

## 3. DynamoDB data model

### 3.1 Tables

Five tables with on-demand capacity.

| Table | Key | Main attributes |
|---|---|---|
| `Customers` | `customerId` | `name`, `eligibilityStatus` |
| `Products` | `productId` | `name`, `unitPriceCents`, `availableQuantity`, `reservedQuantity` |
| `Orders` | `orderId` | `customerId`, `status`, `inventoryStatus`, `totalCents`, `processedAt`, `reportDate`, `executionArn`, `rejectionReason`, `failureType`, `notificationStatus`, `duplicateCount` |
| `OrderItems` | `orderId` + `productId` | `quantity`, `unitPriceCents` (price at the time of purchase) |
| `Payments` | `orderId` | `status`, `amountCents`, `attempts` |

- `Orders` has a GSI on `reportDate` + `processedAt`. These attributes are written only when an order reaches a final result. Orders in progress are not in the index, and the report does not use Scan.
- Money is stored as integer cents. Reports show dollars.

**State transitions**

- `status`: `PROCESSING` → `CONFIRMED`, or `PROCESSING` → `REJECTING` → `REJECTED`
- `inventoryStatus`: `NONE` → `RESERVED` → `COMMITTED` (confirmed) or `RELEASED` (rejected)
- `Payments.status`: `PENDING` → `SUCCEEDED` or `FAILED`; a refund changes `SUCCEEDED` → `REFUNDED`

### 3.2 Invalid order records

- Key: `INVALID#<hash of bucket, key and versionId>`. Versioning is enabled on the bucket. If EventBridge delivers the same event twice, the invalid order is still counted once.
- `status=REJECTED`, `rejectionReason=INVALID_ORDER`, `totalCents=0`, `processedAt` and `reportDate` are stored, so the order is included in the report.
- If the file contains a readable `orderId`, it is stored in `submittedOrderId`. The customer can submit a corrected order with the same `orderId`, and an existing order is never overwritten.

## 4. Consistency and failure handling

### 4.1 Duplicate orders

- `RegisterOrder` writes with the condition `attribute_not_exists(orderId)`. Only the first execution continues.
- If the stored `executionArn` is the same, this is a Lambda retry or a redrive and the workflow continues. If it is different, the order is a duplicate.
- `ProcessPayment` does not charge again if it finds an existing `SUCCEEDED` record.

### 4.2 Concurrent inventory updates

`ReserveInventory` performs the following in one `TransactWriteItems` call:

1. **Orders:** sets `inventoryStatus=RESERVED`. Condition: `status=PROCESSING` and `inventoryStatus=NONE`.
2. **Products (each product):** decreases `availableQuantity` and increases `reservedQuantity`. Condition: `availableQuantity >= quantity`.
3. **OrderItems (each product):** stores the quantity and unit price.

Either everything is written or nothing is. One customer gets the last unit and the other order is rejected.

If the transaction is cancelled, `CancellationReasons` is examined in this order:

1. **The order condition failed:** the order is read again with a consistent read. If it has `status=PROCESSING` and `inventoryStatus=RESERVED`, an earlier attempt succeeded and the function **returns success**. Any other state raises an unexpected error. This check comes first because, on a retry, stock can appear insufficient due to the order's own reservation.
2. **`TransactionConflict` or throttling is present:** a transient error is raised and Step Functions retries.
3. **All remaining failures are product stock conditions:** the function returns **insufficient stock**.
4. **Any other reason:** an unexpected error is raised.

### 4.3 Payment and failures after payment

- `ProcessPayment` stores the success in a transaction that also requires the order to be `PROCESSING` and `RESERVED`.
- `ConfirmOrder` uses one transaction to verify that the payment is `SUCCEEDED`, set the order to `CONFIRMED` and the inventory to `COMMITTED`, and decrease `reservedQuantity`. If the order is already `CONFIRMED`, it returns success.

`RejectOrder` works in this order:

1. If the order is `CONFIRMED`, it reverts nothing and reports this. If the order is `REJECTED`, it returns success.
2. It changes the status from `PROCESSING` to `REJECTING`. From this point, a late payment or confirmation call fails its condition.
3. In one transaction:
   - If the payment is `SUCCEEDED`, it is set to `REFUNDED`. If it is still `PENDING`, it is set to `FAILED`.
   - **Only if `inventoryStatus=RESERVED`**, stock is returned and `RELEASED` is stored.
   - The order is set to `REJECTED`, and `processedAt` and `reportDate` are stored.

If it is interrupted between steps, the same call safely continues from `REJECTING`. Stock and payment are never returned twice.

### 4.4 When compensation fails

`RejectOrder` has Retry but no Catch. When retries are exhausted, the execution fails at this step and a CloudWatch alarm is triggered. After the problem is fixed, a redrive continues from `RejectOrder`; earlier steps do not run again. If a Catch led to a Fail state, the redrive would start from that Fail state and compensation would not run again.

### 4.5 Monitoring

- All functions write JSON logs to one log group. The log stream name contains the function name.
- Both workflows write their execution events, including input and output, to a second log group. Both log groups keep data for 14 days.
- One CloudWatch alarm per workflow is triggered by `ExecutionsFailed`. Business rejections end in a Succeed state and do not trigger it.
- The alarms do not send messages. Their state is visible in the CloudWatch console.

## 5. Business assumptions

| Topic | Decision | Reason |
|---|---|---|
| Valid order | Required fields present, 1–20 different products, integer quantity 1–100, known payment and delivery type | Keeps the transaction below the 100-action limit |
| Invalid order | Stored as `REJECTED` and included in the report | Rejected orders are not undercounted |
| Resubmitting a rejected valid order | Requires a new `orderId` | Keeps the duplicate rule strict |
| Unknown customer or product | Reject | Eligibility and price cannot be verified |
| Discount | 10% when the subtotal is above $500; none at exactly $500 | The assignment says "above $500" |
| Delivery charge | EXPRESS adds $15 after the discount; STANDARD is free | Delivery is not discounted |
| Price | The price read by `CheckProduct` is copied to the order | Later price changes do not affect earlier orders |
| Inventory timing | Reserved before payment, final on confirmation | Customers are not charged for unavailable products |
| Payment failure | Temporary: 3 retries. Permanent: reject immediately | Retrying a declined card does not change the result |
| Failure simulation | Optional `simulation` field in the order | Makes T6, T7 and the refund scenario repeatable |
| Notification failure | The order result does not change | A notification is not a reason to reverse a payment |
| Reporting period | Demo: 5 minutes. Production: daily at 23:00, last 24 hours | The assignment allows both |
| Reporting window | Ends 1 minute before the scheduled time | Allows for GSI replication delay |
| Report scope | `CONFIRMED` and `REJECTED`. Duplicates and orders in progress are excluded | "Processed" means that the order has a final result |
| Period without orders | A report with zero values is written | A missing report would look like a failure |

**Values of the `simulation` field**

| Field | Value | Effect |
|---|---|---|
| `payment` | `TEMPORARY_FAILURE` | The first two attempts fail and the third succeeds |
| `payment` | `PERSISTENT_TEMPORARY_FAILURE` | Every attempt fails with a temporary error |
| `payment` | `PERMANENT_FAILURE` | The payment is declined |
| `confirmation` | `FAILURE` | `ConfirmOrder` fails after a successful payment |
| `notification` | `FAILURE` | The notification cannot be sent |

## 6. AWS environment

- **Account:** standard account, Free plan, new project-based experience.
- **Region:** `eu-north-1` (Stockholm). All resources are created in this Region.
- **Authentication:** `aws login`. No access keys are created. SAM CLI 1.176.0 was verified to use this session directly, so a `credential_process` profile is not needed.
- **EventBridge Scheduler:** verified in `eu-north-1`. The schedule started the reporting workflow automatically.
- **Sensitive information:** keys, passwords, tokens and account IDs are not added to the repository.

## 7. Implementation steps

At the end of each step, tests are run and the work is committed and pushed.

1. Repository skeleton and `template.yaml` (tables and buckets)
2. Order Lambda functions and unit tests
3. Order workflow (ASL JSON) and EventBridge rule
4. Reporting Lambda functions, workflow and schedule
5. Logs, alarm, sample data and T1–T11 files
6. `sam validate`, `sam build` and the Lambda concurrency limit check. **Deployment requires separate approval**
7. T1–T11 on AWS and documentation of the actual results
8. Architecture diagram (prepared by the student)
9. README completion, then the demonstration video, then resource cleanup
