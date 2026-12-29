# AWS EKS DevOps Platform

A complete DevOps platform on AWS, built and run end to end: infrastructure as code, configuration management, CI/CD with security gates, Kubernetes on EKS, monitoring and alerting, serverless data processing, and day-to-day operations automated, with incident drills, runbooks and a postmortem.

Most teams can deploy to Kubernetes. Far fewer can say what happens when it breaks at 2 a.m., who gets the alert, what they do next, and how they know the fix worked. This project shows how I build for that: every task as code, alerts that point to a runbook, and failures practised before they happen for real.

## Key results

Everything below was applied to my own AWS account, broken on purpose, and fixed:

| Area | Result |
| --- | --- |
| Components | 6, from the network up to the app |
| Pipeline gates | Tests, SonarQube quality gate, Trivy scans of the code and the image; a CRITICAL finding stops the release |
| Environments | dev, staging and prod on one EKS cluster, promoted by the same Helm chart |
| Operations | 17 scheduled jobs, from a daily health check to a monthly restore of the database |
| Incident drills | 12, across Kubernetes, servers, Terraform, Lambda and S3, with 9 runbooks and a written postmortem |
| Alerts | 14 alert rules; 11 link straight to the runbook that fixes them |
| Secrets in the code | None. Gitleaks found no leaks across the full history |
| Cost control | Budget alerts, a nightly stop schedule and one-command stop and start |

## Features

- Infrastructure in Terraform with remote state in S3: VPC, EC2, EKS with Pod Identity, RDS PostgreSQL 16, ECR, IAM, AWS Backup, S3, Lambda, SNS, SQS, KMS and EFS
- Servers built by Ansible from their AWS tags, so a new server needs no manual setup: hardening, monitoring agent, Docker, Jenkins (configuration as code), Nexus, SonarQube and nginx
- A sample service, `orders-api`, with Prometheus metrics and switches to make it fail on purpose, shipped as a multi-stage, non-root image
- A shared Kubernetes platform: gp3 and EFS storage, metrics-server, the AWS Load Balancer Controller, and Prometheus, Alertmanager and Grafana with alert rules and dashboards
- Least privilege throughout: Jenkins can deploy to the cluster and nothing more, and only the export job's service account can write to S3
- Lambda functions deployed safely: each new version is smoke-tested before traffic moves to it, and rolled back automatically if the check fails
- Serverless processing that survives bad input: retries, a dead-letter queue, a quarantine for bad files and a replay script

## Architecture

```mermaid
flowchart TD
    Dev[Engineer: git push] --> J[Jenkins on EC2]
    J -->|test, SonarQube, Trivy| ECR[(Amazon ECR)]
    J -->|Helm chart| NX[(Nexus)]
    J -->|helm upgrade dev, staging, prod| EKS

    subgraph AWS["AWS us-west-2 (Terraform)"]
      subgraph VPC
        EKS[EKS cluster: orders-api<br/>HPA, PDB, ALB Ingress]
        EC2[EC2: Jenkins, Nexus + SonarQube, nginx<br/>built by Ansible]
        RDS[(RDS PostgreSQL 16)]
      end
      S3[(S3 exports)] --> L[Lambda: export-processor]
      L --> SNS[SNS email]
      L --> DLQ[(SQS dead-letter queue)]
      SCH[EventBridge Scheduler] --> L2[Lambda: lab-scheduler<br/>nightly stop / start]
    end

    EKS --> RDS
    EKS -->|daily export CronJob| S3
    P[Prometheus + Alertmanager + Grafana] --> EKS
    P --> EC2
    P -->|alerts| SL[Slack]
    SL --> RB[Runbooks in ops/]
```

## How it works

Each part in plain terms, with the technical detail underneath.

1. The foundation is built from code. Nothing is clicked together in the console.

   [`terraform/`](terraform/) creates the network, servers, EKS cluster, database, registry, backups and budget alerts. State lives in S3, and every change is a reviewed plan. A daily drift check runs `terraform plan` against the real account and flags anything changed by hand.

2. The servers set themselves up. A new server becomes a working Jenkins or Nexus without anyone logging in.

   [`ansible/`](ansible/) finds servers by their AWS tags and applies hardening, node_exporter, Docker and each tool. Jenkins is configured as code, so its jobs and settings are rebuilt the same way every time. A separate playbook patches servers one at a time, with checks before and after.

3. Every change is tested before it ships. A failing check stops the release.

   [`app/`](app/) holds `orders-api` and its Jenkins pipeline: tests, a SonarQube quality gate, Trivy scans of the code and the built image, then the image to ECR and the Helm chart to Nexus. CRITICAL vulnerabilities and secret findings fail the build; HIGH findings in the chart are reported, not yet blocking. The same chart deploys to dev, staging and prod.

4. The platform keeps the app running and watched.

   [`platform/`](platform/) installs storage, autoscaling metrics, the load balancer controller and the monitoring stack. The app runs with a HorizontalPodAutoscaler and a PodDisruptionBudget. Prometheus scrapes the cluster and the servers, blackbox probes check the tools are up, and Alertmanager sends alerts to Slack.

5. Routine work runs on a schedule. No one has to remember it.

   [`ops/`](ops/) has one script per task, run by Jenkins: health, backups, drift, patching, security scans, access review, cost, capacity, the SLO report, the EKS version check, and a monthly disaster recovery drill that restores the database from a snapshot and measures how long it took. Each script exits 0 for OK, 1 for a warning and 2 for a failure.

6. When something breaks, there is a plan, and it has been practised.

   `ops/chaos/break.sh` breaks something on purpose: a crashing pod, an out-of-memory kill, a bad image, slow or failing requests, a full disk, a lost node, Terraform drift, a bad file, a throttled Lambda, or an attempt to make a bucket public. It shows only what users would notice, not the cause. The alert links to the runbook in `ops/runbooks/`, and the postmortem in `ops/postmortems/` shows how a real outage was written up.

7. Data processing runs without servers.

   [`serverless/`](serverless/) holds two Lambda functions: one checks the daily orders export from S3 and emails a summary, and one stops and starts the lab overnight to save cost. A deploy publishes a new version, smoke-tests it, moves the `live` alias, and moves it back if the check fails.

## How it ran

I built the lab as six separate repositories, one per folder here, and combined them into this repository to publish it, keeping each one's history. Two things still show that:

- Jenkins clones the original repositories. The job definitions in `ansible/` and `ops/jobs/` point at one repository per component. To run it from here, point them at this repository and set each job's script path to its folder, for example `app/Jenkinsfile`.
- Private values were replaced with placeholders. The state bucket is `devops-lab-tfstate-111122223333` and the allowed IPs are `203.0.113.x`, both reserved for documentation. Use your own bucket from `terraform/bootstrap/` and your own IP.

Why six repositories? Each component got its own pipeline, access and release pace. One repository is easier to read and to change across components. In production I would choose by team: a platform repository with pipelines that run only for the folder that changed, and separate repositories for service teams that release on their own.

## Build order

1. `terraform/bootstrap/`, then `terraform/envs/lab/`, and `envs/extension/` for the serverless and storage parts
2. `ansible/`: `playbooks/site.yml` builds Jenkins, Nexus, SonarQube and nginx
3. `platform/install.sh` on the EKS cluster
4. `app/` and `serverless/` through their Jenkins pipelines
5. `ops/`: the `seed-jobs` job creates every scheduled job

Each folder's README has its own steps.

## Related

[Northwind Platform](https://github.com/papsolo2025/northwind-platform): a FinOps platform that brings AWS and Azure billing into FOCUS, checks it against the invoice, and answers cost questions through an AI assistant built as an MCP server.