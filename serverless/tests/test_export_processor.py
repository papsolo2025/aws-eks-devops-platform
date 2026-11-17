import io
import json

import boto3
import pytest
from botocore.stub import ANY, Stubber

from conftest import ROOT, load

app = load("export_processor")
SAMPLE = json.loads((ROOT / "events" / "sample-export.json").read_text())


def s3_event(key, bucket="exports-bucket"):
    return {"Records": [{"s3": {"bucket": {"name": bucket}, "object": {"key": key}}}]}


@pytest.fixture()
def stubs(monkeypatch):
    s3 = boto3.client("s3")
    sns = boto3.client("sns")
    monkeypatch.setattr(app, "_clients", {"s3": s3, "sns": sns})
    monkeypatch.setenv("SNS_TOPIC_ARN", "arn:aws:sns:us-west-2:123456789012:alerts")
    with Stubber(s3) as s3_stub, Stubber(sns) as sns_stub:
        yield s3_stub, sns_stub
        s3_stub.assert_no_pending_responses()
        sns_stub.assert_no_pending_responses()


def body(data):
    raw = data if isinstance(data, bytes) else json.dumps(data).encode()
    return {"Body": io.BytesIO(raw)}


def test_valid_export_is_summarized_and_notified(stubs):
    s3_stub, sns_stub = stubs
    key = "exports/prod/orders-2026-11-17.json"
    s3_stub.add_response("get_object", body(SAMPLE), {"Bucket": "exports-bucket", "Key": key})
    s3_stub.add_response("put_object", {}, {"Bucket": "exports-bucket", "Key": "summaries/prod/orders-2026-11-17.json",
                                             "Body": ANY, "ContentType": "application/json"})
    sns_stub.add_response("publish", {"MessageId": "1"}, {"TopicArn": ANY, "Subject": ANY, "Message": ANY})

    result = app.handler(s3_event(key), None)
    assert result["results"][0]["status"] == "summarized"
    assert result["results"][0]["order_count"] == 4


def test_invalid_export_is_quarantined_not_retried(stubs):
    s3_stub, sns_stub = stubs
    key = "exports/dev/orders-2026-11-17.json"
    bad = {"orders": [{"id": 1, "item": "pen", "quantity": "two"}]}
    s3_stub.add_response("get_object", body(bad), {"Bucket": "exports-bucket", "Key": key})
    s3_stub.add_response("put_object", {}, {"Bucket": "exports-bucket", "Key": "quarantine/dev/orders-2026-11-17.json",
                                             "Body": ANY, "ContentType": "application/json"})
    sns_stub.add_response("publish", {"MessageId": "2"}, {"TopicArn": ANY, "Subject": ANY, "Message": ANY})

    result = app.handler(s3_event(key), None)  # must NOT raise: bad data never succeeds on retry
    assert result["results"][0]["status"] == "quarantined"
    assert "quantity" in result["results"][0]["reason"]


def test_not_json_is_quarantined(stubs):
    s3_stub, sns_stub = stubs
    key = "exports/dev/broken.json"
    s3_stub.add_response("get_object", body(b"{not json"), {"Bucket": "exports-bucket", "Key": key})
    s3_stub.add_response("put_object", {}, {"Bucket": "exports-bucket", "Key": "quarantine/dev/broken.json",
                                             "Body": ANY, "ContentType": "application/json"})
    sns_stub.add_response("publish", {"MessageId": "3"}, {"TopicArn": ANY, "Subject": ANY, "Message": ANY})
    assert app.handler(s3_event(key), None)["results"][0]["status"] == "quarantined"


def test_transient_s3_error_raises_so_lambda_retries(stubs):
    s3_stub, _ = stubs
    s3_stub.add_client_error("get_object", service_error_code="SlowDown", http_status_code=503)
    with pytest.raises(Exception):
        app.handler(s3_event("exports/prod/x.json"), None)


def test_smoke_files_do_not_send_email(stubs):
    s3_stub, _ = stubs  # no SNS response queued: publishing would fail the test
    key = "smoke/build-42.json"
    s3_stub.add_response("get_object", body(SAMPLE), {"Bucket": "exports-bucket", "Key": key})
    s3_stub.add_response("put_object", {}, {"Bucket": "exports-bucket", "Key": "summaries/smoke/build-42.json",
                                             "Body": ANY, "ContentType": "application/json"})
    assert app.handler(s3_event(key), None)["results"][0]["status"] == "summarized"


def test_url_encoded_keys_are_decoded(stubs):
    s3_stub, sns_stub = stubs
    s3_stub.add_response("get_object", body(SAMPLE), {"Bucket": "exports-bucket", "Key": "exports/prod/my file.json"})
    s3_stub.add_response("put_object", {}, {"Bucket": "exports-bucket", "Key": "summaries/prod/my file.json",
                                             "Body": ANY, "ContentType": "application/json"})
    sns_stub.add_response("publish", {"MessageId": "4"}, {"TopicArn": ANY, "Subject": ANY, "Message": ANY})
    app.handler(s3_event("exports/prod/my+file.json"), None)


def test_summary_math():
    s = app.summarize(SAMPLE)
    assert s["total_quantity"] == 6
    assert s["top_items"][0] == {"item": "book", "quantity": 3}


@pytest.mark.parametrize("doc", [[], {"orders": "x"}, {"orders": [1]}, {"orders": [{"id": True, "item": "a", "quantity": 1}]},
                                 {"orders": [{"id": 1, "item": "a", "quantity": 0}]}])
def test_validation_rejects(doc):
    with pytest.raises(app.InvalidExport):
        app.validate(doc)
