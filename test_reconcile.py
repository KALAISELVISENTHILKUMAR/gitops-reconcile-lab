import copy
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from reconcile import reconcile

ROOT = Path(__file__).resolve().parent


def run(file, *args):
    return subprocess.run([sys.executable, str(ROOT / "reconcile.py"), str(file), *args],
                          capture_output=True, text=True, check=False)


class ReconcileTests(unittest.TestCase):
    def setUp(self):
        self.demo = json.loads((ROOT / "demo.json").read_text(encoding="utf-8"))

    def test_cli_dry_run_does_not_change_snapshot(self):
        path = ROOT / "demo.json"
        before = path.read_bytes()
        result = run(path)
        self.assertEqual(result.returncode, 0, result.stderr)
        report = json.loads(result.stdout)
        self.assertEqual([x["resource"] for x in report["plan"]], ["db", "api"])
        self.assertEqual(report["final_state"], self.demo["current"])
        self.assertEqual(path.read_bytes(), before)

    def test_simulate_prunes_only_managed_extra(self):
        result = run(ROOT / "demo.json", "--simulate", "--prune")
        self.assertEqual(result.returncode, 0, result.stderr)
        report = json.loads(result.stdout)
        self.assertEqual(report["status"], "simulated")
        self.assertEqual(set(report["final_state"]), {"db", "api", "shared"})
        self.assertEqual(report["audit"][-1], {"resource": "retired", "event": "prune"})

    def test_failed_health_rolls_back_all(self):
        result = run(ROOT / "unhealthy.json", "--simulate", "--prune")
        self.assertEqual(result.returncode, 1, result.stderr)
        report = json.loads(result.stdout)
        self.assertEqual(report["status"], "rolled_back")
        self.assertEqual(report["final_state"], self.demo["current"])
        self.assertEqual(report["audit"][-1], {"event": "rollback_all"})

    def test_second_simulation_is_idempotent(self):
        final = reconcile(self.demo, simulate=True)["final_state"]
        followup = copy.deepcopy(self.demo)
        followup["current"] = final
        self.assertEqual(reconcile(followup, simulate=True)["status"], "in_sync")

    def test_unmanaged_collision_blocks_mutation(self):
        self.demo["current"]["api"]["managed"] = False
        result = reconcile(self.demo, simulate=True)
        self.assertEqual(result["status"], "blocked")
        self.assertEqual(result["final_state"], self.demo["current"])

    def test_dependency_cycle_invalid(self):
        self.demo["desired"]["db"]["depends_on"] = ["api"]
        with self.assertRaisesRegex(ValueError, "cycle"):
            reconcile(self.demo)

    def test_bad_file_returns_two(self):
        with tempfile.TemporaryDirectory() as folder:
            result = run(Path(folder) / "missing.json")
        self.assertEqual(result.returncode, 2)

    def test_bad_health_names_invalid(self):
        self.demo["failed_health"] = ["unknown"]
        with self.assertRaisesRegex(ValueError, "failed_health"):
            reconcile(self.demo)


if __name__ == "__main__":
    unittest.main()
