# GitOps Reconcile Lab

A local, deterministic simulator for declarative reconciliation. Compare synthetic desired and current resource inventories, see a dependency-ordered plan, simulate health checks, and inspect an audit trail. No Kubernetes cluster, GitOps server, cloud account, deployment or live changes are involved.

## Setup and demo

Requires Python 3.10+ and no packages. Clone/download this repo, then run from its root. Use `py -3` on Windows if needed.

```bash
python3 reconcile.py demo.json
python3 reconcile.py demo.json --simulate --prune
python3 reconcile.py unhealthy.json --simulate --prune
python3 -m unittest discover -v
```

- Dry-run shows the database create before the API update and leaves the original state untouched.
- Successful simulation applies the proposed actions **in memory**, prunes the stale managed resource, and retains the unmanaged resource.
- Unhealthy simulation shows database creation, API update and health failure, then returns the original state in the report. Input files never change.

Status code **0** means a valid plan or successful simulation, **1** means conflict or failed simulation, and **2** means invalid input. Stdout is JSON for valid input.

## Model and safeguards

A snapshot contains `desired`, `current`, and `failed_health`. Desired entries use `version`, `replicas`, and `depends_on`; current entries use `version`, `replicas`, `healthy`, and `managed`. See the demo for the complete format. The dependency graph must be acyclic, and ties are sorted lexically. Desired resources that collide with existing unmanaged resources block simulation. Extra resources are retained unless both `--prune` and `managed: true` apply. Pruning happens after desired resources pass health checks.

A snapshot’s `failed_health` names the resources whose synthetic probes fail. Rollback is atomic **in this simulator**; no transaction or rollback guarantee for a real controller is implied. An unmanaged extra is reported but never pruned. This lab does not implement live probes, controller ownership, namespaces, rollout strategies, network I/O, or deployment.

Status: AI-assisted portfolio starter. Run the healthy and unhealthy demos and explain why health must gate pruning before discussing it in an interview.
