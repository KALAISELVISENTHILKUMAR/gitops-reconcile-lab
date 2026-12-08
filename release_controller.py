"""Offline, durable release admission and simulated health-gated promotion."""

import argparse
import json
from pathlib import Path
import re
import sys

from release_store import HEX, Rejected, Store, digest, head, read_json, read_limited, sha, unique

VERSION = re.compile(r"v[0-9]{1,6}\.[0-9]{1,6}\.[0-9]{1,6}")
RINGS = (10, 50, 100)
MIN_REQUESTS = 100
MAX_P95_MS = 300
MAX_ERRORS_PCT = 2


def schema(value, keys, label):
    if not isinstance(value, dict) or set(value) != set(keys.split()):
        raise Rejected(f"{label} must contain exactly: {keys}")


def integer(value, label, minimum=0, maximum=1_000_000_000):
    if type(value) is not int or not minimum <= value <= maximum:
        raise Rejected(f"{label} must be an integer from {minimum} to {maximum}")
    return value


def version(value):
    if not isinstance(value, str) or not VERSION.fullmatch(value):
        raise Rejected("version must look like v2.0.0")
    return value


def bundle_file(root, filename, ceiling):
    requested = root / filename
    if requested.is_symlink() or not requested.is_file():
        raise Rejected(f"missing regular bundle file: {filename}")
    return read_limited(requested, ceiling)


def checked_bundle(root, expected=None):
    if root.is_symlink() or not root.is_dir():
        raise Rejected("bundle must be a local directory")
    manifest = json.loads(bundle_file(root, "manifest.json", 16_384), object_pairs_hook=unique)
    schema(manifest, "version environment artifact_sha256 evidence_sha256", "manifest")
    identifier = version(manifest["version"])
    if manifest["environment"] != "staging":
        raise Rejected("only the synthetic staging environment is admitted")
    for key in ("artifact_sha256", "evidence_sha256"):
        if not isinstance(manifest[key], str) or not HEX.fullmatch(manifest[key]):
            raise Rejected(f"invalid {key}")
    manifest_sha = digest(manifest)
    if expected is not None and (not HEX.fullmatch(expected) or manifest_sha != expected):
        raise Rejected("manifest differs from the planned digest")
    artifact = bundle_file(root, "artifact.txt", 1_000_000)
    evidence_bytes = bundle_file(root, "evidence.json", 65_536)
    if not artifact or sha(artifact) != manifest["artifact_sha256"]:
        raise Rejected("artifact integrity check failed")
    if sha(evidence_bytes) != manifest["evidence_sha256"]:
        raise Rejected("evidence integrity check failed")
    evidence = json.loads(evidence_bytes, object_pairs_hook=unique)
    schema(evidence, "artifact_sha256 outcome tests_passed", "evidence")
    if evidence["artifact_sha256"] != manifest["artifact_sha256"]:
        raise Rejected("test evidence does not bind to the artifact")
    if evidence["outcome"] != "pass" or integer(evidence["tests_passed"], "tests_passed") < 3:
        raise Rejected("admission requires passing evidence for at least three tests")
    return {"version": identifier, "manifest_sha256": manifest_sha,
            "artifact_sha256": manifest["artifact_sha256"],
            "evidence_sha256": manifest["evidence_sha256"]}


def begin(state, release):
    if state["rollout"] is not None:
        raise Rejected("an active rollout already exists")
    seen = {entry["detail"]["version"] for entry in state["audit"]
            if entry["event"] in ("bootstrap", "rollout_started")}
    if release["version"] in seen:
        raise Rejected("release version has already been used")
    state["rollout"] = {"release": release, "ring": RINGS[0]}
    return "rollout_started", {"version": release["version"],
                               "manifest_sha256": release["manifest_sha256"], "ring": RINGS[0]}


def advance(state, observation):
    active = state["rollout"]
    if active is None:
        raise Rejected("no active rollout")
    schema(observation, "version generation ring requests errors p95_ms", "health observation")
    integer(observation["generation"], "health generation")
    integer(observation["ring"], "health ring", 1, 100)
    if (observation["version"] != active["release"]["version"]
            or observation["generation"] != state["generation"]
            or observation["ring"] != active["ring"]):
        raise Rejected("health observation does not match active release, ring, and generation")
    requests = integer(observation["requests"], "requests")
    errors = integer(observation["errors"], "errors", maximum=requests)
    p95 = integer(observation["p95_ms"], "p95_ms")
    if requests < MIN_REQUESTS:
        raise Rejected("insufficient health samples; the rollout is unchanged")
    detail = {"version": active["release"]["version"], "ring": active["ring"],
              "requests": requests, "errors": errors, "p95_ms": p95,
              "observation_sha256": digest(observation)}
    if errors * 100 > requests * MAX_ERRORS_PCT or p95 > MAX_P95_MS:
        state["rollout"] = None
        detail["retained_version"] = state["stable"]["version"]
        return "health_rollback", detail
    index = RINGS.index(active["ring"])
    if index + 1 < len(RINGS):
        active["ring"] = RINGS[index + 1]
        detail["next_ring"] = active["ring"]
        return "ring_advanced", detail
    state["previous"] = state["stable"]
    state["stable"] = active["release"]
    state["rollout"] = None
    return "release_promoted", detail


def rollback(state, reason):
    if state["rollout"] is not None:
        raise Rejected("manual rollback is only available after a rollout ends")
    if state["previous"] is None:
        raise Rejected("no previous stable release is available")
    before = state["stable"]["version"]
    state["stable"], state["previous"] = state["previous"], None
    return "manual_rollback", {"reason": reason, "from": before, "to": state["stable"]["version"]}


def status(state):
    return {key: state[key] for key in ("generation", "stable", "previous", "rollout")} | {
        "audit_head": head(state)}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--state", required=True, type=Path, help="Local state file")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("status")
    init = commands.add_parser("init", help="Explicitly seed a synthetic baseline")
    init.add_argument("--version", required=True)
    plan = commands.add_parser("plan")
    plan.add_argument("--bundle", required=True, type=Path)
    start = commands.add_parser("start")
    start.add_argument("--bundle", required=True, type=Path)
    start.add_argument("--expected-manifest-sha256", required=True)
    step = commands.add_parser("advance")
    step.add_argument("--health", required=True, type=Path)
    back = commands.add_parser("rollback")
    back.add_argument("--reason", required=True)
    for command in (start, step, back):
        command.add_argument("--expected-generation", required=True, type=int)
    args = parser.parse_args()
    store = Store(args.state)
    event = None
    try:
        if args.command == "init":
            state = store.init({"version": version(args.version), "source": "synthetic_bootstrap"})
            report = status(state)
        elif args.command == "status":
            report = status(store.read())
        elif args.command == "plan":
            state = store.read()
            if state["rollout"] is not None:
                raise Rejected("an active rollout already exists")
            release = checked_bundle(args.bundle)
            # Exercise the same admission rule without persisting the hypothetical state.
            begin(state, release)
            report = {"base_generation": state["generation"], "release": release, "rings": RINGS}
        else:
            expected = integer(args.expected_generation, "expected_generation")
            if args.command == "start":
                def transition(state):
                    return begin(state, checked_bundle(args.bundle, args.expected_manifest_sha256))
            elif args.command == "advance":
                observation = read_json(args.health, 65_536)

                def transition(state):
                    return advance(state, observation)
            else:
                reason = args.reason.strip()
                if not reason or len(reason) > 160:
                    raise Rejected("rollback reason must contain 1 to 160 characters")

                def transition(state):
                    return rollback(state, reason)
            state, event = store.update(expected, transition)
            report = {**status(state), "event": event}
        print(json.dumps(report, indent=2))
        return 3 if event == "health_rollback" else 0
    except (OSError, ValueError) as error:
        print(f"Controller error: {error}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
