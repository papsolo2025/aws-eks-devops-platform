"""lab-scheduler Lambda: stop or start the whole lab to save money.

Invoked by EventBridge Scheduler with {"action": "stop" | "start" | "status", "dry_run": false}.
  stop   -> EC2 instances tagged Project=<project> and AutoStop=true, the RDS instance, EKS node groups to 0
  start  -> the reverse (node groups back to min 1 / desired 2)
  status -> report only (used by the pipeline smoke test)

Every step is idempotent: stopping something already stopped is a no-op, so retries are safe.
"""
import json
import logging
import os

import boto3

logger = logging.getLogger()
logger.setLevel(logging.INFO)

_clients = {}


def client(name):
    if name not in _clients:
        _clients[name] = boto3.client(name)
    return _clients[name]


ACTIONS = ("stop", "start", "status")
EC2_STATES = {"stop": ["running"], "start": ["stopped"], "status": ["pending", "running", "stopping", "stopped"]}


def ec2_step(action, dry_run, project):
    resp = client("ec2").describe_instances(
        Filters=[
            {"Name": "tag:Project", "Values": [project]},
            {"Name": "tag:AutoStop", "Values": ["true"]},
            {"Name": "instance-state-name", "Values": EC2_STATES[action]},
        ]
    )
    ids = [i["InstanceId"] for r in resp["Reservations"] for i in r["Instances"]]
    if ids and not dry_run:
        if action == "stop":
            client("ec2").stop_instances(InstanceIds=ids)
        elif action == "start":
            client("ec2").start_instances(InstanceIds=ids)
    return {"instances": ids, "changed": bool(ids) and not dry_run and action != "status"}


def rds_step(action, dry_run, db_instance):
    status = client("rds").describe_db_instances(DBInstanceIdentifier=db_instance)["DBInstances"][0]["DBInstanceStatus"]
    changed = False
    if not dry_run:
        if action == "stop" and status == "available":
            client("rds").stop_db_instance(DBInstanceIdentifier=db_instance)
            changed = True
        elif action == "start" and status == "stopped":
            client("rds").start_db_instance(DBInstanceIdentifier=db_instance)
            changed = True
    return {"instance": db_instance, "status_before": status, "changed": changed}


def eks_step(action, dry_run, cluster):
    results = []
    for ng in client("eks").list_nodegroups(clusterName=cluster)["nodegroups"]:
        current = client("eks").describe_nodegroup(clusterName=cluster, nodegroupName=ng)["nodegroup"]["scalingConfig"]
        target = None
        if action == "stop":
            target = {"minSize": 0, "desiredSize": 0, "maxSize": current["maxSize"]}
        elif action == "start":
            target = {"minSize": 1, "desiredSize": min(2, current["maxSize"]), "maxSize": current["maxSize"]}
        changed = bool(target) and target != current and not dry_run
        if changed:
            client("eks").update_nodegroup_config(clusterName=cluster, nodegroupName=ng, scalingConfig=target)
        results.append({"nodegroup": ng, "before": current, "target": target, "changed": changed})
    return results


def handler(event, context):
    action = event.get("action")
    if action not in ACTIONS:
        raise ValueError(f"action must be one of {ACTIONS}, got {action!r}")
    dry_run = bool(event.get("dry_run", False))

    report = {
        "action": action,
        "dry_run": dry_run,
        "ec2": ec2_step(action, dry_run, os.environ["PROJECT"]),
        "rds": rds_step(action, dry_run, os.environ["DB_INSTANCE"]),
        "eks": eks_step(action, dry_run, os.environ["CLUSTER_NAME"]),
    }
    logger.info(json.dumps(report, default=str))
    return report
