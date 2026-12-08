"""Reproduce admission, restart-safe canary promotion, health rollback and audit."""

import argparse
import json
from pathlib import Path
import subprocess
import sys
import tempfile

from release_store import canonical, sha

HERE = Path(__file__).resolve().parent


def bundle(root, version):
    root.mkdir()
    artifact = f"synthetic plain-text build marker for {version}\n".encode()
    artifact_sha = sha(artifact)
    evidence = canonical({"artifact_sha256": artifact_sha, "outcome": "pass", "tests_passed": 4})
    manifest = {"version": version, "environment": "staging", "artifact_sha256": artifact_sha,
                "evidence_sha256": sha(evidence)}
    (root / "artifact.txt").write_bytes(artifact)
    (root / "evidence.json").write_bytes(evidence)
    (root / "manifest.json").write_bytes(canonical(manifest))


def observation(path, status, requests=200, errors=2, p95=120):
    active = status["rollout"]
    path.write_bytes(canonical({"version": active["release"]["version"], "ring": active["ring"],
                                 "generation": status["generation"], "requests": requests,
                                 "errors": errors, "p95_ms": p95}))
    return path


def execute(directory):
    state = directory / "release-state.json"

    def run(*args, expect=0):
        result = subprocess.run([sys.executable, str(HERE / "release_controller.py"), "--state", str(state),
                                 *map(str, args)], text=True, capture_output=True, check=False)
        if result.returncode != expect:
            raise RuntimeError(f"{args}: exit {result.returncode}: {result.stderr or result.stdout}")
        return json.loads(result.stdout)

    for folder, identifier in (("good", "v2.0.0"), ("bad", "v3.0.0")):
        bundle(directory / folder, identifier)

    print("Bootstrap:", run("init", "--version", "v1.0.0")["stable"]["version"])

    def start(path):
        plan = run("plan", "--bundle", path)
        return run("start", "--bundle", path, "--expected-generation", plan["base_generation"],
                   "--expected-manifest-sha256", plan["release"]["manifest_sha256"])

    def advance(report, *args, expect=0):
        file = observation(directory / "health.json", report, *args)
        return run("advance", "--health", file, "--expected-generation", report["generation"], expect=expect)

    current = start(directory / "good")
    for ring in (10, 50, 100):
        current = advance(current)
        print(f"Healthy {ring}%:", current["event"])
    current = start(directory / "bad")
    current = advance(current, 200, 20, 120, expect=3)
    print("Unhealthy 10%:", current["event"], "| stable:", current["stable"]["version"])
    current = run("rollback", "--expected-generation", current["generation"], "--reason",
                  "synthetic operator rollback drill")
    print("Manual rollback:", current["stable"]["version"])
    checkpoint = directory / "checkpoint.txt"
    checkpoint.write_text(current["audit_head"] + "\n", encoding="utf-8")
    sys.stdout.flush()
    subprocess.run([sys.executable, str(HERE / "verify_audit.py"), str(state),
                    "--expected-head", checkpoint.read_text().strip()], check=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output-dir", type=Path, help="Preserve fixtures and final state in a new directory")
    args = parser.parse_args()
    if args.output_dir:
        args.output_dir.mkdir()
        execute(args.output_dir)
    else:
        with tempfile.TemporaryDirectory() as work:
            execute(Path(work))


if __name__ == "__main__":
    main()
