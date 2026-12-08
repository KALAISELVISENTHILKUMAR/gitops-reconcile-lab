"""Plan or simulate declarative GitOps reconciliation entirely in memory."""
import argparse
import heapq
import json
from pathlib import Path
import re
import sys

NAME = re.compile(r"[a-z][a-z0-9-]{0,62}")
VERSION = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9._-]{0,63}")


def unique(pairs):
    out = {}
    for key, value in pairs:
        if key in out:
            raise ValueError(f"duplicate key: {key}")
        out[key] = value
    return out


def require_keys(value, keys, label):
    if not isinstance(value, dict) or set(value) != set(keys):
        raise ValueError(f"{label}: expected fields {', '.join(keys)}")


def resource_map(value, desired):
    if not isinstance(value, dict):
        raise ValueError("desired/current must be an object")
    if len(value) > 1000:
        raise ValueError("maximum 1000 resources per inventory")
    result = {}
    for name, resource in value.items():
        if not NAME.fullmatch(name):
            raise ValueError(f"invalid resource name: {name}")
        fields = ("version", "replicas", "depends_on") if desired else ("version", "replicas", "healthy", "managed")
        require_keys(resource, fields, name)
        version, replicas = resource["version"], resource["replicas"]
        if not isinstance(version, str) or not VERSION.fullmatch(version):
            raise ValueError(f"{name}: invalid version")
        if type(replicas) is not int or not 0 <= replicas <= 100:
            raise ValueError(f"{name}: replicas must be an integer from 0 to 100")
        if desired:
            dependencies = resource["depends_on"]
            if not isinstance(dependencies, list) or any(not isinstance(x, str) or x not in value for x in dependencies):
                raise ValueError(f"{name}: depends_on must reference desired resources")
            if len(set(dependencies)) != len(dependencies) or name in dependencies:
                raise ValueError(f"{name}: duplicate or self dependency")
        elif any(type(resource[key]) is not bool for key in ("healthy", "managed")):
            raise ValueError(f"{name}: healthy/managed must be JSON booleans")
        result[name] = resource.copy()
    return result


def ordered(desired):
    """Kahn ordering with lexicographic ties makes plans reproducible."""
    children = {name: [] for name in desired}
    remaining = {name: len(obj["depends_on"]) for name, obj in desired.items()}
    for name, obj in desired.items():
        for dependency in obj["depends_on"]:
            children[dependency].append(name)
    ready = [name for name, count in remaining.items() if count == 0]
    heapq.heapify(ready)
    result = []
    while ready:
        name = heapq.heappop(ready)
        result.append(name)
        for child in children[name]:
            remaining[child] -= 1
            if remaining[child] == 0:
                heapq.heappush(ready, child)
    if len(result) != len(desired):
        raise ValueError("desired dependencies contain a cycle")
    return result


def reconcile(doc, simulate=False, prune=False):
    require_keys(doc, ("desired", "current", "failed_health"), "snapshot")
    desired = resource_map(doc["desired"], True)
    current = resource_map(doc["current"], False)
    if not desired:
        raise ValueError("desired inventory cannot be empty")
    fail = doc["failed_health"]
    if not isinstance(fail, list) or any(not isinstance(x, str) or x not in desired for x in fail):
        raise ValueError("failed_health must reference desired resources")
    if len(fail) != len(set(fail)):
        raise ValueError("duplicate failed_health target")
    order = ordered(desired)
    drift, actions = [], []
    for name in order:
        want = desired[name]
        live = current.get(name)
        if live is None:
            actions.append({"resource": name, "action": "create"})
        elif not live["managed"]:
            drift.append({"resource": name, "kind": "unmanaged_conflict"})
        else:
            fields = [field for field in ("version", "replicas") if live[field] != want[field]]
            if fields:
                actions.append({"resource": name, "action": "update", "fields": fields})
            elif not live["healthy"]:
                actions.append({"resource": name, "action": "repair"})
    for name, live in sorted(current.items()):
        if name not in desired:
            if prune and live["managed"]:
                actions.append({"resource": name, "action": "prune"})
            else:
                drift.append({"resource": name, "kind": "retained_extra"})
    report = {"mode": "simulation" if simulate else "dry-run", "plan": actions,
              "drift": drift, "audit": [], "final_state": current}
    conflicts = [x["resource"] for x in drift if x["kind"] == "unmanaged_conflict"]
    if conflicts:
        report["status"] = "blocked"
        report["audit"] = [{"resource": name, "event": "unmanaged_conflict"} for name in conflicts]
        return report
    if not simulate:
        report["status"] = "changes_pending" if actions else "in_sync"
        return report

    working = {name: item.copy() for name, item in current.items()}
    changes = {item["resource"]: item["action"] for item in actions}
    for name in order:
        kind = changes.get(name)
        if kind:
            report["audit"].append({"resource": name, "event": kind})
            want = desired[name]
            working[name] = {"version": want["version"], "replicas": want["replicas"],
                             "healthy": name not in fail, "managed": True}
        if not working[name]["healthy"] or name in fail:
            report["audit"].append({"resource": name, "event": "health_failed"})
            report["audit"].append({"event": "rollback_all"})
            report["status"] = "rolled_back"
            return report
        report["audit"].append({"resource": name, "event": "healthy"})
    for item in actions:
        if item["action"] == "prune":
            del working[item["resource"]]
            report["audit"].append({"resource": item["resource"], "event": "prune"})
    report["final_state"] = working
    report["status"] = "simulated" if actions else "in_sync"
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("snapshot", type=Path)
    parser.add_argument("--simulate", action="store_true")
    parser.add_argument("--prune", action="store_true", help="Plan managed extra deletions in simulation only")
    args = parser.parse_args()
    try:
        outcome = reconcile(json.loads(args.snapshot.read_text(encoding="utf-8"), object_pairs_hook=unique),
                            simulate=args.simulate, prune=args.prune)
    except (OSError, ValueError) as error:
        print(f"Invalid snapshot: {error}", file=sys.stderr)
        return 2
    print(json.dumps(outcome, indent=2, sort_keys=True))
    return int(outcome["status"] in ("rolled_back", "blocked"))


if __name__ == "__main__":
    sys.exit(main())
