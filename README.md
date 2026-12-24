# Serverless Order Processing

Event-driven order processing on AWS with Step Functions, Lambda, EventBridge, DynamoDB and S3.

This project is under development. See [PLAN.md](PLAN.md) for the design and implementation steps.

## Repository layout

| Path | Content |
|---|---|
| `template.yaml` | AWS SAM template |
| `samconfig.toml` | SAM CLI settings (no credentials) |
| `src/` | Lambda function source code |
| `statemachines/` | Step Functions workflow definitions |
| `data/` | Sample customers, products, order files and expected results |
| `docs/` | Test scenarios and results |
| `scripts/` | Database initialization and scenario tests on AWS |
| `tests/` | Automated tests |

## Run the tests

Requires Python 3.12 and the AWS SAM CLI. In PowerShell:

```powershell
python -m venv .venv
.venv\Scripts\python -m pip install -r requirements-dev.txt
.venv\Scripts\python -m pytest
sam validate
```

The workflow tests run the real definition through the Step Functions `TestState` API. They need an active `aws login` session, but they create no AWS resources:

```powershell
.venv\Scripts\python -m pytest -m aws
```
