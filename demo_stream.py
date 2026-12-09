"""Exercise the local intake over a long-lived pipe using only synthetic fixtures."""
import json
from pathlib import Path
import select
import subprocess
import sys
import tempfile

HERE = Path(__file__).resolve().parent


def receive(proc, request_id, model):
    payload = json.dumps({"request_id": request_id, "model": model}).encode()
    proc.stdin.write(payload + b"\n")
    proc.stdin.flush()
    if not select.select([proc.stdout], [], [], 3)[0]:
        raise RuntimeError("did not receive a live decision")
    result = json.loads(proc.stdout.readline())
    if result["request_id"] != request_id:
        raise RuntimeError("mis-correlated response")
    return result


def run(args, checker):
    with subprocess.Popen([sys.executable, "-B", "stream.py", *args], cwd=HERE,
                          stdin=subprocess.PIPE, stdout=subprocess.PIPE) as proc:
        try:
            result = checker(proc)
            proc.stdin.close()
            if proc.wait(timeout=3) != 2:
                raise RuntimeError("invalid input must be reflected in the EOF status")
            return result
        finally:
            if proc.poll() is None:
                proc.kill()


from demo_release import bundle
from release_controller import checked_bundle


def demo():
    with tempfile.TemporaryDirectory() as tmp:
        work = Path(tmp)
        state = work / "state.json"

        def command(*args):
            result = subprocess.check_output([sys.executable, "-B", "release_controller.py",
                                              "--state", str(state), *map(str, args)], cwd=HERE)
            return json.loads(result)

        command("init", "--version", "v1.0.0")
        candidate = work / "release"
        bundle(candidate, "v2.0.0")
        manifest = checked_bundle(candidate)["manifest_sha256"]
        command("start", "--bundle", candidate, "--expected-generation", 0,
                "--expected-manifest-sha256", manifest)
        sample = {"version": "v2.0.0", "generation": 1, "ring": 10, "requests": 200,
                  "errors": 2, "p95_ms": 120}

        def check(proc):
            first = receive(proc, "advance", sample)
            if first["report"]["event"] != "ring_advanced" or command("status")["generation"] != 2:
                raise RuntimeError("the accepted record did not durably advance the ring")
            stale = receive(proc, "stale", sample)
            if command("status")["generation"] != 2:
                raise RuntimeError("stale report mutated state")
            failure = dict(sample, generation=2, ring=50, errors=40)
            rollback = receive(proc, "rollback", failure)
            durable = command("status")
            if (rollback["report"]["event"] != "health_rollback" or durable["generation"] != 3
                    or durable["stable"]["version"] != "v1.0.0" or durable["rollout"] is not None):
                raise RuntimeError("unhealthy ring did not retain stable release")
            return [first["decision"], stale["decision"], rollback["decision"]]

        return run(["--state", str(state)], check)


if __name__ == "__main__":
    print(json.dumps(demo()))
