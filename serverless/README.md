# lab-serverless
Lambda functions for the DevOps lab. Infrastructure lives in `lab-terraform/envs/extension`;
this repo ships the code through Jenkins.

| Function | Trigger | Does |
|---|---|---|
| `export_processor` | S3 `exports/*.json` (async, 2 retries, then SQS dead-letter queue) | Validates the daily orders export, writes a summary, quarantines bad files, emails via SNS |
| `lab_scheduler` | EventBridge Scheduler (23:00 stop, optional 08:00 start) | Stops/starts EC2 (AutoStop tag), RDS and EKS node groups |

```bash
pip install -r requirements-dev.txt && pytest --cov=functions
```

Deployment (`scripts/deploy.sh`): upload zip -> publish version -> smoke-test that version ->
move the `live` alias -> verify -> automatic rollback of the alias on failure.
