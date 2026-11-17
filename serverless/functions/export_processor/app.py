"""export-processor Lambda.

Trigger: S3 ObjectCreated on exports/<namespace>/*.json (asynchronous invocation through the "live" alias).
For each new export file it:
  1. validates the JSON (schema written by the orders-export CronJob in lab-app)
  2. writes a summary to summaries/<namespace>/<same file name>
  3. sends an SNS notification

Error handling design (a favourite interview topic):
  * Bad DATA (invalid JSON or schema) will never succeed on retry -> copy to quarantine/, notify, return normally.
  * Transient failures (S3/SNS throttling, timeouts) raise -> Lambda retries twice -> then the event goes
    to the SQS dead-letter queue (configured in Terraform) where it can be inspected and replayed.
  * Idempotent: the output key is derived from the input key, so a retry or replay overwrites the same summary.
"""
import json
import logging
import os
import urllib.parse
from collections import Counter

import boto3

logger = logging.getLogger()
logger.setLevel(logging.INFO)

_clients = {}


def client(name):
    """Create AWS clients lazily (faster cold start for unused clients, easy to replace in tests)."""
    if name not in _clients:
        _clients[name] = boto3.client(name)
    return _clients[name]


REQUIRED_FIELDS = {"id": int, "item": str, "quantity": int}


class InvalidExport(ValueError):
    """The file can never be processed - retrying will not help."""


def validate(doc):
    if not isinstance(doc, dict) or not isinstance(doc.get("orders"), list):
        raise InvalidExport("document must be an object with an 'orders' list")
    for i, order in enumerate(doc["orders"]):
        if not isinstance(order, dict):
            raise InvalidExport(f"order {i} is not an object")
        for field, kind in REQUIRED_FIELDS.items():
            value = order.get(field)
            if isinstance(value, bool) or not isinstance(value, kind):
                raise InvalidExport(f"order {i}: '{field}' missing or not {kind.__name__}")
        if order["quantity"] < 1:
            raise InvalidExport(f"order {i}: quantity must be at least 1")


def summarize(doc):
    per_item = Counter()
    for order in doc["orders"]:
        per_item[order["item"]] += order["quantity"]
    return {
        "environment": doc.get("environment", "unknown"),
        "generated_at": doc.get("generated_at"),
        "order_count": len(doc["orders"]),
        "total_quantity": sum(per_item.values()),
        "top_items": [{"item": k, "quantity": v} for k, v in per_item.most_common(3)],
    }


def output_key(key, prefix):
    """exports/prod/orders-2026-11-17.json -> <prefix>/prod/orders-2026-11-17.json
    smoke/build-7.json                   -> <prefix>/smoke/build-7.json"""
    rest = key.split("/", 1)[1] if key.startswith("exports/") else key
    return f"{prefix}/{rest}"


def notify(subject, message, key):
    topic = os.environ.get("SNS_TOPIC_ARN")
    if not topic or key.startswith("smoke/"):  # pipeline smoke tests must not email anyone
        return
    client("sns").publish(TopicArn=topic, Subject=subject[:100], Message=message)


def process_record(record):
    bucket = record["s3"]["bucket"]["name"]
    key = urllib.parse.unquote_plus(record["s3"]["object"]["key"])

    body = client("s3").get_object(Bucket=bucket, Key=key)["Body"].read()  # transient errors raise -> retry

    try:
        doc = json.loads(body)
        validate(doc)
    except (json.JSONDecodeError, UnicodeDecodeError, InvalidExport) as exc:
        quarantine_key = output_key(key, "quarantine")
        client("s3").put_object(Bucket=bucket, Key=quarantine_key, Body=body, ContentType="application/json")
        logger.warning(json.dumps({"event": "quarantined", "key": key, "reason": str(exc)}))
        notify(f"Invalid orders export quarantined: {key}", f"{exc}\n\nCopy kept at s3://{bucket}/{quarantine_key}", key)
        return {"key": key, "status": "quarantined", "reason": str(exc)}

    summary = summarize(doc)
    summary_key = output_key(key, "summaries")
    client("s3").put_object(
        Bucket=bucket, Key=summary_key, Body=json.dumps(summary, indent=2).encode(), ContentType="application/json"
    )
    logger.info(json.dumps({"event": "summarized", "key": key, "summary_key": summary_key, "orders": summary["order_count"]}))
    notify(f"Orders export processed ({summary['environment']})", json.dumps(summary, indent=2), key)
    return {"key": key, "status": "summarized", "summary_key": summary_key, "order_count": summary["order_count"]}


def handler(event, context):
    results = [process_record(r) for r in event.get("Records", [])]
    return {"processed": len(results), "results": results}
