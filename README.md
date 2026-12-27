# Serverless Order Processing

An event-driven order processing system for an e-commerce company, built with AWS Step Functions, AWS Lambda, Amazon EventBridge, Amazon DynamoDB and Amazon S3. SE 4458 – Software for Large Scale Systems, Assignment 3.

**Contents:** [Overview](#overview) · [Architecture](#architecture) · [Workflows](#workflows) · [Database](#database) · [Business assumptions and design decisions](#business-assumptions-and-design-decisions) · [Deployment](#deployment-and-configuration) · [Testing](#testing) · [Monitoring](#monitoring) · [Architecture and scalability questions](#architecture-and-scalability-questions) · [Known limitations](#known-limitations)

## Overview

A customer order is submitted by uploading a JSON file to S3. The upload starts a workflow that validates the order, checks the customer and the products, calculates the total, reserves stock, takes the payment, confirms or rejects the order and notifies the customer. A second workflow creates a summary report of processed orders on a schedule.

Payments and notifications are simulated. Customers, prices and stock are read from the database.

### Repository layout

| Path | Content |
|---|---|
| [`template.yaml`](template.yaml) | All AWS resources, including the EventBridge rule and the EventBridge Scheduler schedule |
| [`statemachines/`](statemachines) | Workflow definitions in Amazon States Language (JSON) |
| [`src/orders/`](src/orders), [`src/reports/`](src/reports) | Lambda functions |
| [`src/shared/`](src/shared) | Code shared by the functions: database access, time and error types |
| [`data/`](data) | Sample customers, products, order files and expected results |
| [`scripts/`](scripts) | Database initialization, scenario tests on AWS and cleanup |
| [`docs/architecture.png`](docs/architecture.png), [`.drawio`](docs/architecture.drawio) | Architecture diagram and its editable source |
| [`docs/TEST_SCENARIOS.md`](docs/TEST_SCENARIOS.md) | Test inputs, expected results and actual results |
| [`tests/`](tests) | Automated tests |

## Architecture

![System architecture diagram](docs/architecture.png)

The editable source is [`docs/architecture.drawio`](docs/architecture.drawio).

**Order processing**

1. An order file is uploaded to `incoming/` in the order bucket.
2. S3 sends an `Object Created` event to EventBridge.
3. An EventBridge rule matches the bucket and the key pattern `incoming/*.json` and starts the order processing workflow.
4. The workflow invokes ten Lambda functions, which read and update five DynamoDB tables.

**Reporting**

1. EventBridge Scheduler starts the reporting workflow and passes the scheduled time.
2. Two Lambda functions summarise the orders in DynamoDB and write a report to a separate S3 bucket.

The report bucket does not send events and the rule matches only the order bucket, so a workflow can never trigger itself.

### Lambda functions

| Function | Responsibility |
|---|---|
| `ValidateOrder` | Reads the order file from S3 and validates it |
| `RegisterOrder` | Claims the order ID and detects duplicates |
| `CheckCustomer` | Checks that the customer exists and is not blocked |
| `CheckProduct` | Reads the price and stock of one product |
| `CalculateTotal` | Applies the discount and the delivery charge |
| `ReserveInventory` | Reserves all products in one transaction |
| `ProcessPayment` | Takes the simulated payment |
| `ConfirmOrder` | Confirms the order and makes the stock deduction final |
| `RejectOrder` | Rejects the order, refunds the payment and releases reserved stock |
| `SendNotification` | Sends the simulated notification |
| `AggregateOrders` | Summarises the orders in the reporting period |
| `WriteReport` | Stores the report in S3 |

Each function has its own IAM role that allows only the actions and tables it uses.

## Workflows

### Order processing

Definition: [`order_processing.asl.json`](statemachines/order_processing.asl.json)

```mermaid
flowchart TD
    Validate[ValidateOrder] --> Valid{IsOrderValid}
    Valid -- no --> Reject[RejectOrder]
    Valid -- yes --> Register[RegisterOrder]
    Register --> Duplicate{IsDuplicate}
    Duplicate -- yes --> Ignored([DuplicateIgnored])
    Duplicate -- no --> Checks["CheckOrder (Parallel): CheckCustomer and Map of CheckProduct"]
    Checks --> Passed{AreChecksPassed}
    Passed -- no --> Reject
    Passed -- yes --> Total[CalculateTotal]
    Total --> Reserve[ReserveInventory]
    Reserve --> Reserved{IsStockReserved}
    Reserved -- no --> Reject
    Reserved -- yes --> Payment[ProcessPayment]
    Payment -- failed --> Reject
    Payment --> Confirm[ConfirmOrder]
    Confirm -- failed --> Reject
    Confirm --> Notify[SendNotification]
    Reject --> Notify
    Notify -- failed --> Record[RecordNotificationFailure]
    Notify --> Result{SelectResult}
    Record --> Result
    Result --> Confirmed([OrderConfirmed])
    Result --> Rejected([OrderRejected])
    Result --> Failed([ProcessingFailed])
```

| Element | Use |
|---|---|
| Parallel | `CheckOrder` checks the customer and the products at the same time |
| Map | `CheckProducts` checks every product, at most five at a time (`MaxConcurrency: 5`) |
| Choice | Valid order, duplicate, check results, stock reservation and final result |
| Retry | Every task. Lambda throttling and transient errors use exponential backoff with jitter. A temporary payment failure is retried three times. A declined payment is not retried |
| Catch | Unexpected errors from `CheckOrder` to `ConfirmOrder` lead to `RejectOrder`, which reverts the order |

| Final state | Type | Meaning |
|---|---|---|
| `OrderConfirmed` | Succeed | The order was paid and confirmed |
| `OrderRejected` | Succeed | A business rule rejected the order |
| `DuplicateIgnored` | Succeed | Another execution already owns the order ID |
| `ProcessingFailed` | Fail | A technical failure occurred and the order was reverted |

A business rejection is a correct result, so its execution succeeds. Only technical failures are shown as failed executions and trigger an alarm.

`RejectOrder` intentionally has no Catch. If it fails after its retries, the execution stops at this step. After the problem is fixed, a [redrive](https://docs.aws.amazon.com/step-functions/latest/dg/redrive-executions.html) continues from `RejectOrder`. With a Catch to a Fail state, a redrive would only enter the Fail state again.

Data such as the order ID, product prices and totals is passed between states with workflow variables. The functions exchange only small JSON objects.

### Scheduled reporting

Definition: [`reporting.asl.json`](statemachines/reporting.asl.json)

`AggregateOrders` → `WriteReport` → `ReportCreated`

The schedule is defined in `template.yaml` and has two parameters:

| Parameter | Default | Alternative |
|---|---|---|
| `ReportScheduleState` | `DISABLED` | `ENABLED` |
| `ReportMode` | `DAILY`: every day at 23:00 Istanbul time, last 24 hours | `DEMO`: every 5 minutes, last 5 minutes |

A report contains the number of processed, successful and rejected orders, the total revenue, the period and the generation time. It is stored as `reports/YYYY/MM/DD/report-<end of period>.json`. An example is in the [test results](docs/TEST_SCENARIOS.md#scheduled-report-t11).

## Database

The system uses Amazon DynamoDB with five on-demand tables. The reasons for this selection are in [question 2](#2-database-selection).

| Table | Key | Attributes |
|---|---|---|
| Customers | `customerId` | `name`, `eligibilityStatus` |
| Products | `productId` | `name`, `unitPriceCents`, `availableQuantity`, `reservedQuantity` |
| Orders | `orderId` | `customerId`, `status`, `inventoryStatus`, `subtotalCents`, `discountCents`, `deliveryCents`, `totalCents`, `processedAt`, `reportDate`, `rejectionReason`, `failureType`, `notificationStatus`, `executionArn`, `duplicateCount` |
| Order Items | `orderId` + `productId` | `quantity`, `unitPriceCents` at the time of purchase |
| Payments | `orderId` | `status`, `amountCents`, `attempts` |

- **Index:** `ReportDateIndex` on the Orders table uses `reportDate` and `processedAt`. These attributes are written only when an order has a final result, so orders in progress are not in the index. Reports use Query instead of scanning the table.
- **Money:** amounts are integer cents, which avoids rounding errors. Reports show dollars.
- **Order status:** `PROCESSING` → `CONFIRMED`, or `PROCESSING` → `REJECTING` → `REJECTED`.
- **Inventory status:** `NONE` → `RESERVED` → `COMMITTED` or `RELEASED`.

Sample data is in [`customers.json`](data/customers.json) and [`products.json`](data/products.json).

## Business assumptions and design decisions

### 1. What is a valid order?

- **Ambiguity:** The assignment shows a sample order but does not define validity.
- **Decision:** `orderId` and `customerId` contain 1–64 letters, digits, `-` or `_`. `paymentMethod` is `CREDIT_CARD` or `DEBIT_CARD`, and `deliveryType` is `STANDARD` or `EXPRESS`. An order has 1–20 different products with an integer quantity of 1–100 each. Repeated lines for the same product are merged.
- **Reason:** Incorrect data is rejected before any stock or payment operation. The product limit keeps an order within one DynamoDB transaction of at most 100 actions.
- **Implementation:** `ValidateOrder`.
- **Consequence:** Larger orders must be split by the customer.

### 2. How are invalid orders stored?

- **Ambiguity:** An invalid file may have no usable order ID, or it may contain the ID of an existing order.
- **Decision:** The order is stored as `REJECTED` with a generated key, `INVALID#<hash of the file identity>`. It is included in the report. The original ID is kept in `submittedOrderId`.
- **Reason:** Rejected orders remain visible and an existing order is never overwritten. The customer can correct the file and use the same order ID.
- **Implementation:** `ValidateOrder` creates the key and `RejectOrder` stores the record.
- **Consequence:** Uploading the same invalid file twice creates two rejected records.

### 3. How are duplicates identified?

- **Ambiguity:** The same order can arrive in several files, and AWS can deliver the same event more than once.
- **Decision:** Two orders with the same `orderId` are duplicates, even if their content differs. The first one is processed. This also applies if the first order was rejected.
- **Reason:** The order ID is the only stable identity that the customer provides.
- **Implementation:** `RegisterOrder` writes the order only if the ID does not exist. If the stored execution is the current one, the call is a retry and processing continues. `ProcessPayment` also uses the order ID as an idempotency key.
- **Consequence:** After a declined payment, the customer must submit a new order ID.

### 4. How are the total and the discount calculated?

- **Ambiguity:** It is not stated whether the $500 limit includes delivery, or in which order the rules apply.
- **Decision:** The 10% discount applies if the product subtotal is above $500. A subtotal of exactly $500 has no discount. The $15 express charge is added afterwards. Standard delivery is free.
- **Reason:** The rule says "above $500", and a delivery charge should not make an order eligible for a product discount.
- **Implementation:** `CalculateTotal`.
- **Consequence:** An order slightly above $500 can cost less than an order of exactly $500.

### 5. Which price applies?

- **Ambiguity:** A price can change during or after order processing.
- **Decision:** The price read by `CheckProduct` applies to the whole order and is copied to the order items.
- **Reason:** Completed orders must keep their historical amounts.
- **Implementation:** `ReserveInventory` stores the unit prices and totals. No function recalculates them from the Products table.
- **Consequence:** A price change within the short time between the check and the payment does not affect the order.

### 6. When is inventory updated?

- **Ambiguity:** Stock could be deducted before or after the payment.
- **Decision:** Stock is reserved before the payment. Confirmation makes the deduction final and rejection releases it.
- **Reason:** A customer is never charged for a product that is no longer available.
- **Implementation:** `ReserveInventory`, `ConfirmOrder` and `RejectOrder` move quantities between `availableQuantity` and `reservedQuantity`.
- **Consequence:** A product can appear unavailable for a short time while another customer's payment is still being processed.

### 7. What if several executions use the same product?

- **Ambiguity:** Two executions can both see the last unit as available.
- **Decision:** The first reservation gets the unit and the other order is rejected.
- **Reason:** The stock must never become negative.
- **Implementation:** `ReserveInventory` uses a transaction with the condition `availableQuantity >= quantity`. A transaction conflict is retried and is not treated as insufficient stock.
- **Consequence:** Very popular products cause conflicts and retries. If all retries fail, the order ends in `ProcessingFailed`.

### 8. How are payment failures distinguished?

- **Ambiguity:** The assignment requires both types of failure but no real payment provider.
- **Decision:** An unavailable provider is a temporary failure and is retried three times. A declined payment is permanent and is not retried. If the temporary failure continues, the order is rejected.
- **Reason:** Repeating a declined payment does not change the result.
- **Implementation:** `ProcessPayment` raises `TemporaryPaymentError` or `PermanentPaymentError`, and the workflow has separate Retry and Catch rules. An optional `simulation` field in the order file selects the failure.
- **Consequence:** A real system must not accept the `simulation` field from customers.

### 9. What if an operation fails after the payment?

- **Ambiguity:** The customer has paid but the order is not confirmed.
- **Decision:** The confirmation is retried. If it still fails, the payment is refunded, the stock is released and the order is rejected.
- **Reason:** The order must not remain paid but unfulfilled.
- **Implementation:** `RejectOrder` first sets the order to `REJECTING`, which blocks late payments and confirmations. It then reverts everything in one transaction. If the order is already confirmed because only the response was lost, nothing is reverted.
- **Consequence:** If `RejectOrder` itself fails, an operator must redrive the execution.

### 10. What if the notification fails?

- **Ambiguity:** The order is complete but the customer was not informed.
- **Decision:** The notification is retried. After that, the failure is recorded and the order result stays unchanged.
- **Reason:** A notification problem is not a reason to repeat or cancel a payment.
- **Implementation:** `RecordNotificationFailure` writes `notificationStatus=FAILED` directly to DynamoDB. If this write also fails, the workflow continues to the same result.
- **Consequence:** Failed notifications are not sent again automatically.

### 11. Which period does the report cover?

- **Ambiguity:** The assignment lets the student choose the period.
- **Decision:** In production, the report runs daily at 23:00 Istanbul time and covers 24 hours. The demonstration mode runs every five minutes. The period ends one minute before the scheduled time.
- **Reason:** The one-minute margin gives the index time to receive the latest results. Consecutive periods have no gaps or overlaps.
- **Implementation:** `ReportMode` sets the interval and the period together. `AggregateOrders` queries every calendar day that the period covers.
- **Consequence:** An index delay longer than one minute could omit an order from the report.

### 12. Which orders are in the report, and what if there are none?

- **Ambiguity:** "Processed" is not defined, and a period can be empty.
- **Decision:** Confirmed and rejected orders are counted, including invalid ones. Duplicates and orders in progress are not. An empty period creates a report with zero values.
- **Reason:** A processed order has a final result. A missing report would look like a failure.
- **Implementation:** Only final results are written to `ReportDateIndex`.
- **Consequence:** The number of uploaded files can be higher than the number of processed orders.

## Deployment and configuration

### Requirements

- An AWS account, [AWS CLI](https://docs.aws.amazon.com/cli/latest/userguide/getting-started-install.html) 2.32.0 or later, and the [AWS SAM CLI](https://docs.aws.amazon.com/serverless-application-model/latest/developerguide/install-sam-cli.html)
- Python 3.12

The commands are for PowerShell. The Region is `eu-north-1` and is set in [`samconfig.toml`](samconfig.toml).

### 1. Prepare the environment

```powershell
git clone https://github.com/mozankaya/serverless-order-processing.git
cd serverless-order-processing
python -m venv .venv
.venv\Scripts\python -m pip install -r requirements-dev.txt
```

### 2. Sign in to AWS

```powershell
aws login
```

This uses temporary credentials. No access keys are created or stored in the repository.

### 3. Build and deploy

```powershell
sam build
sam deploy
```

SAM shows the changes and asks for confirmation.

### 4. Load the sample data

```powershell
.venv\Scripts\python scripts/seed_data.py
```

### 5. Submit an order

```powershell
$bucket = aws cloudformation describe-stacks --stack-name serverless-order-processing --region eu-north-1 --query "Stacks[0].Outputs[?OutputKey=='OrdersBucketName'].OutputValue" --output text
aws s3 cp data/orders/t01-valid-order.json "s3://$bucket/incoming/"
```

The execution appears in the Step Functions console within a few seconds.

### 6. Enable the scheduled report

For the demonstration:

```powershell
sam deploy --parameter-overrides ReportScheduleState=ENABLED ReportMode=DEMO
```

Disable it afterwards:

```powershell
sam deploy --parameter-overrides ReportScheduleState=DISABLED ReportMode=DAILY
```

### 7. Remove the resources

These commands permanently delete all orders, reports and tables. The buckets must be empty before the stack can be deleted.

```powershell
.venv\Scripts\python scripts/empty_buckets.py
sam delete --stack-name serverless-order-processing --region eu-north-1
```

## Testing

All mandatory scenarios (T1–T11) passed on AWS. Inputs, expected results and actual results are in [TEST_SCENARIOS.md](docs/TEST_SCENARIOS.md).

| Command | What it tests |
|---|---|
| `.venv\Scripts\python -m pytest` | Lambda functions, workflow structure and template with in-memory AWS services. No AWS account is needed |
| `.venv\Scripts\python -m pytest -m aws` | Both workflows with the Step Functions `TestState` API. Requires `aws login` but creates no resources |
| `.venv\Scripts\python scripts/run_scenarios.py` | The deployed system, by uploading the sample orders to S3 |

## Monitoring

- **Step Functions console:** The execution graph shows which step failed. The event history shows the error, every retry and the path taken by Catch.
- **Order record:** `rejectionReason` identifies the failed operation, for example `PAYMENT_DECLINED` or `CONFIRMATION_FAILED`. `failureType` separates business rejections from technical failures.
- **CloudWatch Logs:** All functions write JSON logs to one log group, and both workflows write their events to a second one. Logs are kept for 14 days.
- **CloudWatch alarms:** One alarm per workflow is triggered when an execution fails.

## Architecture and scalability questions

Measurements in this section come from executions of the deployed system on 2026-12-25. Quotas are the values of the AWS account in `eu-north-1`.

### 1. Workflow selection

**Both workflows are Standard Workflows.**

- **Reliability:** The order workflow handles payments. Standard Workflows have [exactly-once execution semantics](https://docs.aws.amazon.com/step-functions/latest/dg/choosing-workflow-type.html), while asynchronous Express Workflows are at-least-once. Standard also supports redrive, which is how a failed `RejectOrder` is recovered. The functions are idempotent in addition, because Retry can still repeat a task.
- **Duration:** Most executions without retries finished in 1–3 seconds. The first order after an idle period took 10–13 seconds because of Lambda cold starts. An order whose payment kept failing took about 15 seconds. This would also fit the five-minute limit of Express Workflows, so duration was not the deciding factor.
- **Volume:** 100,000 orders per hour is about 28 executions per second, below the quota of 150 new Standard executions per second.
- **Cost:** A confirmed order with one product uses about 17 state transitions. At $0.000025 per transition, this is about $0.0004 per order, or about $42.50 for 100,000 orders. Express Workflows would cost less than $1 for the same orders. The additional cost is accepted for the execution history, redrive and exactly-once semantics.
- **Reporting:** This workflow runs once a day in production, so its cost is negligible and the execution history is useful.

### 2. Database selection

**DynamoDB was selected.**

- **Access pattern:** Orders, customers, products and payments are read by their ID. The only other query is the report, which has its own index. No joins are needed.
- **Consistency:** Conditional writes and transactions provide the guarantees that the system needs: one order per ID, no negative stock, and an atomic change of the order, payment and stock.
- **Concurrent Lambda invocations:** DynamoDB is called over HTTPS and has no connection pool. With Amazon RDS, every concurrent Lambda environment could open a database connection, so RDS Proxy and connection limits would have to be managed.
- **Growth:** On-demand tables adjust to the request volume without capacity planning. Orders, items and payments are distributed by order ID.
- **Limit:** A single popular product is one item. All its reservations update the same record, so concurrent transactions conflict. The workflow retries conflicts with backoff and jitter.

RDS would be the better choice for ad hoc queries across customers, products and orders.

### 3. Parallel processing

**In parallel:**

- `CheckCustomer` and the product checks only read data and do not depend on each other.
- Products are checked in a Map state, up to five at a time.
- Different orders run in separate executions.

**In sequence:**

| Step | Depends on |
|---|---|
| `RegisterOrder` | A valid order ID. It must finish before any other step so that duplicates stop early |
| `CalculateTotal` | The prices from all product checks |
| `ReserveInventory` | The check results and the calculated amounts, which it stores |
| `ProcessPayment` | The total and a successful reservation |
| `ConfirmOrder` | A successful payment |
| `SendNotification` | The final order result |

The reservation is one transaction rather than a Map state. Otherwise, some products of an order could be reserved while others fail.

### 4. Scalability

100,000 files in one hour are about 28 orders per second on average.

| Resource | Estimated demand | Quota | Assessment |
|---|---|---|---|
| Step Functions state transitions | 28 × 17 ≈ 470 per second | 800 per second | The first limit to be reached, at about 47 orders per second |
| Step Functions new executions | 28 per second | 150 per second | Sufficient on average, but not for a large burst |
| Lambda concurrency | About 8 on average, from about 0.27 seconds of function time per order | 400 | Sufficient. Cold starts and bursts need more |
| DynamoDB, one popular product | Depends on the sales of the product | One item | Transaction conflicts increase and can exhaust the retries |

The average load fits within the quotas. The main risk is uneven arrival. If the files arrive within a few minutes, state transitions are throttled and executions become slower, Lambda invocations may be throttled and retried, and EventBridge retries starting executions. This load was not tested.

The daily report would also grow. At this rate, a full day contains 2.4 million orders, and one `AggregateOrders` invocation might not read them within its five-minute timeout. The period could then be divided among parallel invocations.

**How Amazon SQS would help**

EventBridge would send the events to an SQS queue, and a consumer such as EventBridge Pipes or a Lambda function with limited concurrency would start the executions.

- **Buffering:** A burst waits in the queue instead of reaching all services at once.
- **Controlled rate:** The consumer starts executions at a rate that stays below the state transition quota.
- **Failure isolation:** Events that repeatedly fail move to a dead-letter queue and can be processed later.
- **Visibility:** The age of the oldest message shows whether processing keeps up.

Customers would wait longer for their result during a burst. Standard queues can deliver a message more than once, which `RegisterOrder` already handles. SQS does not solve the conflicts on one popular product.

### 5. Data consistency and reliability

**Two customers buy the last unit**

1. Both executions may see one available unit in `CheckProduct`.
2. Both call `ReserveInventory`, which deducts stock only if `availableQuantity >= quantity`.
3. DynamoDB accepts one transaction. The other one fails its condition, or conflicts and is retried until the condition fails.
4. The second order is rejected with `INSUFFICIENT_STOCK` before the payment step, so this customer is not charged.

This was tested on AWS with two orders uploaded together. Exactly one was confirmed.

**The payment succeeds but a later operation fails**

1. `ConfirmOrder` is retried. It is idempotent, so a repeated call cannot deduct stock twice.
2. If it still fails, Catch leads to `RejectOrder`.
3. `RejectOrder` sets the order to `REJECTING`, then refunds the payment, releases the stock and rejects the order in one transaction.
4. The workflow ends in `ProcessingFailed` and the alarm is triggered.
5. If `RejectOrder` fails, the execution stops there and can be redriven for 14 days.

This was also tested on AWS, including the redrive. The payment was refunded and the stock returned to its previous value.

With a real payment provider, the refund would be an external call that cannot be part of the DynamoDB transaction. It would need the provider's idempotency key and a separate refund state.

## Known limitations

- Payments, refunds and notifications are simulated. The `simulation` field is only for demonstrations.
- A failed `RejectOrder` needs a manual redrive. Until then, the stock stays reserved.
- Alarms are visible in CloudWatch but do not send messages.
- Failed notifications are not sent again.
- If EventBridge cannot start a workflow after its own retries, the event is lost because there is no dead-letter queue. The order file remains in S3.
- Reports read an eventually consistent index with a one-minute margin.
- `reportDate` uses a fixed UTC+3 offset. A change to the Turkish time zone would require a code change.
- The first order after an idle period is slower because every function has a cold start.
- High-volume behaviour is estimated from quotas and measurements. It was not load tested.
- There is no authentication or API for customers. Access depends on permission to upload to the order bucket.
