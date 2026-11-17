import boto3
import pytest
from botocore.stub import Stubber

from conftest import load

app = load("lab_scheduler")


@pytest.fixture()
def stubs(monkeypatch):
    clients = {n: boto3.client(n) for n in ("ec2", "rds", "eks")}
    monkeypatch.setattr(app, "_clients", clients)
    monkeypatch.setenv("PROJECT", "devops-lab")
    monkeypatch.setenv("DB_INSTANCE", "devops-lab-orders-db")
    monkeypatch.setenv("CLUSTER_NAME", "devops-lab")
    stubbers = {n: Stubber(c) for n, c in clients.items()}
    for s in stubbers.values():
        s.activate()
    yield stubbers
    for s in stubbers.values():
        s.assert_no_pending_responses()
        s.deactivate()


def instances(*ids):
    return {"Reservations": [{"Instances": [{"InstanceId": i} for i in ids]}]}


def nodegroup(desired, minimum=1, maximum=4):
    return {"nodegroup": {"scalingConfig": {"minSize": minimum, "desiredSize": desired, "maxSize": maximum}}}


def test_stop_everything(stubs):
    stubs["ec2"].add_response("describe_instances", instances("i-1", "i-2"))
    stubs["ec2"].add_response("stop_instances", {}, {"InstanceIds": ["i-1", "i-2"]})
    stubs["rds"].add_response("describe_db_instances", {"DBInstances": [{"DBInstanceStatus": "available"}]})
    stubs["rds"].add_response("stop_db_instance", {}, {"DBInstanceIdentifier": "devops-lab-orders-db"})
    stubs["eks"].add_response("list_nodegroups", {"nodegroups": ["default"]})
    stubs["eks"].add_response("describe_nodegroup", nodegroup(2))
    stubs["eks"].add_response("update_nodegroup_config", {}, {
        "clusterName": "devops-lab", "nodegroupName": "default",
        "scalingConfig": {"minSize": 0, "desiredSize": 0, "maxSize": 4}})

    report = app.handler({"action": "stop"}, None)
    assert report["ec2"]["changed"] and report["rds"]["changed"] and report["eks"][0]["changed"]


def test_stop_is_idempotent_when_already_stopped(stubs):
    stubs["ec2"].add_response("describe_instances", instances())
    stubs["rds"].add_response("describe_db_instances", {"DBInstances": [{"DBInstanceStatus": "stopped"}]})
    stubs["eks"].add_response("list_nodegroups", {"nodegroups": ["default"]})
    stubs["eks"].add_response("describe_nodegroup", nodegroup(0, minimum=0))
    report = app.handler({"action": "stop"}, None)  # no stop/update calls queued = none may happen
    assert not report["ec2"]["changed"] and not report["rds"]["changed"] and not report["eks"][0]["changed"]


def test_start(stubs):
    stubs["ec2"].add_response("describe_instances", instances("i-1"))
    stubs["ec2"].add_response("start_instances", {}, {"InstanceIds": ["i-1"]})
    stubs["rds"].add_response("describe_db_instances", {"DBInstances": [{"DBInstanceStatus": "stopped"}]})
    stubs["rds"].add_response("start_db_instance", {}, {"DBInstanceIdentifier": "devops-lab-orders-db"})
    stubs["eks"].add_response("list_nodegroups", {"nodegroups": ["default"]})
    stubs["eks"].add_response("describe_nodegroup", nodegroup(0, minimum=0))
    stubs["eks"].add_response("update_nodegroup_config", {}, {
        "clusterName": "devops-lab", "nodegroupName": "default",
        "scalingConfig": {"minSize": 1, "desiredSize": 2, "maxSize": 4}})
    assert app.handler({"action": "start"}, None)["eks"][0]["changed"]


def test_dry_run_changes_nothing(stubs):
    stubs["ec2"].add_response("describe_instances", instances("i-1"))
    stubs["rds"].add_response("describe_db_instances", {"DBInstances": [{"DBInstanceStatus": "available"}]})
    stubs["eks"].add_response("list_nodegroups", {"nodegroups": ["default"]})
    stubs["eks"].add_response("describe_nodegroup", nodegroup(2))
    report = app.handler({"action": "stop", "dry_run": True}, None)
    assert report["ec2"]["instances"] == ["i-1"] and not report["ec2"]["changed"]


def test_rejects_unknown_action(stubs):
    with pytest.raises(ValueError):
        app.handler({"action": "reboot"}, None)
