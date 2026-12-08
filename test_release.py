import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from demo_release import bundle, observation
from release_store import append_event, canonical, GENESIS, sha

HERE = Path(__file__).resolve().parent


class ReleaseIntegration(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.root = Path(self.folder.name)
        self.state = self.root / "state.json"
        self.good = self.root / "bundle"
        bundle(self.good, "v2.0.0")
        self.health = self.root / "health.json"
        self.cli("init", "--version", "v1.0.0")

    def command(self, *args):
        return [sys.executable, str(HERE / "release_controller.py"), "--state", str(self.state),
                *map(str, args)]

    def cli(self, *args, expect=0):
        result = subprocess.run(self.command(*args), text=True, capture_output=True, check=False)
        self.assertEqual(result.returncode, expect, result.stderr or result.stdout)
        return json.loads(result.stdout) if result.stdout else result.stderr

    def plan(self):
        return self.cli("plan", "--bundle", self.good)

    def start_args(self, plan):
        return ("start", "--bundle", self.good, "--expected-generation", plan["base_generation"],
                "--expected-manifest-sha256", plan["release"]["manifest_sha256"])

    def start(self):
        return self.cli(*self.start_args(self.plan()))

    def step(self, state, *, requests=200, errors=0, p95=120, expect=0):
        observation(self.health, state, requests, errors, p95)
        return self.cli("advance", "--health", self.health,
                        "--expected-generation", state["generation"], expect=expect)

    def verify(self, checkpoint):
        return subprocess.run([sys.executable, str(HERE / "verify_audit.py"), str(self.state),
                               "--expected-head", checkpoint], text=True, capture_output=True,
                              check=False)

    def test_restart_per_command_promotes_then_manual_rollback(self):
        state = self.start()
        self.assertEqual((state["generation"], state["rollout"]["ring"]), (1, 10))
        for percentage in (50, 100):
            # CLI status is a separate process loading the committed state.
            self.assertEqual(self.cli("status")["rollout"], state["rollout"])
            state = self.step(state, requests=100, errors=2, p95=300)
            self.assertEqual(state["rollout"]["ring"], percentage)
            self.assertEqual(state["stable"]["version"], "v1.0.0")
        state = self.step(state)
        self.assertEqual(state["event"], "release_promoted")
        self.assertEqual(state["stable"]["version"], "v2.0.0")
        self.assertEqual(state["previous"]["version"], "v1.0.0")
        state = self.cli("rollback", "--expected-generation", state["generation"],
                         "--reason", "restore previously verified version")
        self.assertEqual(state["stable"]["version"], "v1.0.0")
        self.assertIsNone(state["previous"])
        self.assertEqual(self.verify(state["audit_head"]).returncode, 0)

    def test_failed_canary_keeps_stable_version_and_persists_audit(self):
        state = self.step(self.start(), errors=7, expect=3)
        self.assertEqual(state["event"], "health_rollback")
        self.assertIsNone(state["rollout"])
        self.assertEqual(self.cli("status")["stable"]["version"], "v1.0.0")
        self.assertEqual(self.verify(state["audit_head"]).returncode, 0)

    def test_artifact_tampering_after_plan_is_rejected(self):
        plan = self.plan()
        before = self.state.read_bytes()
        (self.good / "artifact.txt").write_text("altered", encoding="utf-8")
        self.assertIn("artifact integrity check failed", self.cli(*self.start_args(plan), expect=2))
        self.assertEqual(self.state.read_bytes(), before)

    def test_evidence_cannot_claim_unverified_artifact(self):
        manifest_path = self.good / "manifest.json"
        manifest = json.loads(manifest_path.read_text())
        wrong = canonical({"artifact_sha256": "0" * 64, "outcome": "pass", "tests_passed": 4})
        (self.good / "evidence.json").write_bytes(wrong)
        manifest["evidence_sha256"] = sha(wrong)
        manifest_path.write_bytes(canonical(manifest))
        self.assertIn("does not bind to the artifact", self.cli("plan", "--bundle", self.good, expect=2))

    def test_unapproved_manifest_swap_is_rejected(self):
        plan = self.plan()
        manifest_path = self.good / "manifest.json"
        manifest = json.loads(manifest_path.read_text())
        manifest["version"] = "v9.0.0"
        manifest_path.write_bytes(canonical(manifest))
        self.assertIn("planned digest", self.cli(*self.start_args(plan), expect=2))

    def test_stale_plan_after_another_writer_is_rejected(self):
        plan = self.plan()
        self.start()
        before = self.state.read_bytes()
        self.assertIn("stale generation", self.cli(*self.start_args(plan), expect=2))
        self.assertEqual(self.state.read_bytes(), before)

    def test_concurrent_writers_admit_exactly_one(self):
        args = self.start_args(self.plan())
        processes = [
            subprocess.Popen(self.command(*args), text=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
            for _ in range(2)
        ]
        results = [proc.communicate(timeout=10) for proc in processes]
        self.assertCountEqual([proc.returncode for proc in processes], [0, 2])
        self.assertIn("stale generation", " ".join(error for _, error in results))
        self.assertEqual(self.cli("status")["generation"], 1)

    def test_stale_health_and_insufficient_sample_cannot_advance(self):
        state = self.start()
        before = self.state.read_bytes()
        self.assertIn("insufficient health", self.step(state, requests=99, expect=2))
        self.assertEqual(self.state.read_bytes(), before)
        stale = {**state, "generation": 0}
        observation(self.health, stale)
        self.assertIn("does not match", self.cli("advance", "--health", self.health,
                                                "--expected-generation", 1, expect=2))
        self.assertEqual(self.state.read_bytes(), before)

    def test_audit_tamper_is_rejected_and_checkpoint_required(self):
        pinned = self.cli("status")["audit_head"]
        clean = json.loads(self.state.read_text())
        changed = json.loads(self.state.read_text())
        changed["stable"]["version"] = "v9.0.0"
        self.state.write_bytes(canonical(changed))
        result = self.verify(pinned)
        self.assertEqual(result.returncode, 2)
        self.assertIn("current state digest mismatch", result.stderr)
        changed["audit"] = []
        append_event(changed, "bootstrap", {"version": "v9.0.0"})
        self.assertEqual(changed["audit"][0]["previous"], GENESIS)
        self.state.write_bytes(canonical(changed))
        self.assertIn("independent checkpoint", self.verify(pinned).stderr)
        clean["audit"][0]["detail"]["version"] = "v9.0.0"
        self.state.write_bytes(canonical(clean))
        self.assertIn("entry digest mismatch", self.verify(pinned).stderr)


if __name__ == "__main__":
    unittest.main()
