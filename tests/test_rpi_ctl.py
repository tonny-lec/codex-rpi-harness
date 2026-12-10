import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

REPO_DIR = Path(__file__).resolve().parent.parent
RPI_CTL = REPO_DIR / "codex" / "scripts" / "rpi_ctl.py"


def init_git_repo(path: Path) -> None:
    subprocess.run(["git", "init", "-b", "main", str(path)], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(path), "config", "user.email", "test@example.com"], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(path), "config", "user.name", "Test User"], check=True, capture_output=True)
    (path / "README.md").write_text("hello\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(path), "add", "README.md"], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(path), "commit", "-m", "init"], check=True, capture_output=True)


class TestRpiCtl(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.repo = self.root / "sample-repo"
        self.repo.mkdir()
        init_git_repo(self.repo)
        self.codex_home = self.root / "codex_home"
        self.codex_home.mkdir()
        self.work_root = self.codex_home / "work"
        self.env = os.environ.copy()
        self.env["CODEX_HOME"] = str(self.codex_home)
        self.env["RPI_WORK_ROOT"] = str(self.work_root)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def run_ctl(self, *args: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [sys.executable, str(RPI_CTL), *args],
            cwd=str(self.repo),
            env=self.env,
            capture_output=True,
            text=True,
            check=False,
        )

    def write_valid_plan(self, plan_path: Path, body_extra: str = "") -> None:
        plan_path.write_text(
            "# Plan: Sample\n\n"
            "## Layer 1: Human Judgment Brief\n"
            "Plain summary.\n\n"
            "## Layer 2: Execution Spec\n"
            "Exact steps.\n"
            + body_extra,
            encoding="utf-8",
        )

    def test_full_lifecycle_pass(self) -> None:
        res = self.run_ctl("init", "--title", "Add auth guard", "--task-id", "auth-guard")
        self.assertEqual(res.returncode, 0, res.stderr)
        data = json.loads(res.stdout)
        task_dir = Path(data["task_dir"])
        self.assertEqual(data["phase"], "research_in_progress")

        # Finish research fails when dirty
        (self.repo / "probe.txt").write_text("temp\n", encoding="utf-8")
        res_dirty = self.run_ctl("finish-research")
        self.assertNotEqual(res_dirty.returncode, 0)
        self.assertIn("probe.txt", res_dirty.stderr)

        # Clean up probe and finish research
        (self.repo / "probe.txt").unlink()
        res_fin = self.run_ctl("finish-research")
        self.assertEqual(res_fin.returncode, 0, res_fin.stderr)
        self.assertEqual(json.loads(res_fin.stdout)["phase"], "research_done")

        # Start plan & test missing Layer 2 rejection on approve
        res_plan = self.run_ctl("start-plan")
        self.assertEqual(res_plan.returncode, 0, res_plan.stderr)
        plan_path = task_dir / "plan.md"
        plan_path.write_text("# Plan\n\n## Layer 1: Only one\n", encoding="utf-8")
        res_bad_app = self.run_ctl("approve")
        self.assertNotEqual(res_bad_app.returncode, 0)

        # Valid two-layer plan approves & locks
        self.write_valid_plan(plan_path)
        res_app = self.run_ctl("approve", "--note", "Looks good")
        self.assertEqual(res_app.returncode, 0, res_app.stderr)
        self.assertTrue(json.loads(res_app.stdout)["plan_approved"])

        # Start implement
        res_impl = self.run_ctl("start-implement")
        self.assertEqual(res_impl.returncode, 0, res_impl.stderr)
        self.assertEqual(json.loads(res_impl.stdout)["phase"], "implementing")

        # Implement makes a change
        (self.repo / "README.md").write_text("updated\n", encoding="utf-8")

        # Eval begin + read-only eval end PASS
        res_eb = self.run_ctl("eval-begin")
        self.assertEqual(res_eb.returncode, 0, res_eb.stderr)
        res_ee = self.run_ctl("eval-end", "--verdict", "PASS", "--summary", "All checks passed.")
        self.assertEqual(res_ee.returncode, 0, res_ee.stderr)
        ee_data = json.loads(res_ee.stdout)
        self.assertEqual(ee_data["phase"], "done")
        self.assertTrue(ee_data["current_cleared"])

        status_after = json.loads(self.run_ctl("status").stdout)
        self.assertFalse(status_after["active"])

    def test_start_implement_rejects_unapproved_hash_mismatch_and_head_drift(self) -> None:
        res = self.run_ctl("init", "--title", "Lock checks", "--task-id", "lock-checks")
        task_dir = Path(json.loads(res.stdout)["task_dir"])
        self.assertEqual(self.run_ctl("finish-research").returncode, 0)
        self.assertEqual(self.run_ctl("start-plan").returncode, 0)
        plan_path = task_dir / "plan.md"
        self.write_valid_plan(plan_path)

        # Unapproved fails
        self.assertNotEqual(self.run_ctl("start-implement").returncode, 0)

        # Approve, then tamper plan.md -> hash mismatch fails
        self.assertEqual(self.run_ctl("approve").returncode, 0)
        self.write_valid_plan(plan_path, body_extra="tampered\n")
        res_tamper = self.run_ctl("start-implement")
        self.assertNotEqual(res_tamper.returncode, 0)
        self.assertIn("hash mismatch", res_tamper.stderr)

        # Re-approve, then advance HEAD -> drift fails unless --allow-head-drift
        self.assertEqual(self.run_ctl("approve").returncode, 0)
        (self.repo / "extra.txt").write_text("commit\n", encoding="utf-8")
        subprocess.run(["git", "-C", str(self.repo), "add", "extra.txt"], check=True, capture_output=True)
        subprocess.run(["git", "-C", str(self.repo), "commit", "-m", "drift"], check=True, capture_output=True)

        res_drift = self.run_ctl("start-implement")
        self.assertNotEqual(res_drift.returncode, 0)
        self.assertIn("HEAD drifted", res_drift.stderr)

        res_allow = self.run_ctl("start-implement", "--allow-head-drift")
        self.assertEqual(res_allow.returncode, 0, res_allow.stderr)

    def test_eval_end_fails_if_tree_mutated_during_evaluation(self) -> None:
        res = self.run_ctl("init", "--title", "Read-only eval", "--task-id", "ro-eval")
        task_dir = Path(json.loads(res.stdout)["task_dir"])
        self.assertEqual(self.run_ctl("finish-research").returncode, 0)
        self.assertEqual(self.run_ctl("start-plan").returncode, 0)
        self.write_valid_plan(task_dir / "plan.md")
        self.assertEqual(self.run_ctl("approve").returncode, 0)
        self.assertEqual(self.run_ctl("start-implement").returncode, 0)
        self.assertEqual(self.run_ctl("eval-begin").returncode, 0)

        # Mutate repo during evaluation
        (self.repo / "sneaky.txt").write_text("oops\n", encoding="utf-8")
        res_ee = self.run_ctl("eval-end", "--verdict", "PASS", "--summary", "Sneaky edit")
        self.assertNotEqual(res_ee.returncode, 0)
        self.assertIn("read-only violation", res_ee.stderr)

    def test_two_consecutive_fails_block_task_and_record_dead_ends(self) -> None:
        res = self.run_ctl("init", "--title", "Two fails", "--task-id", "two-fails")
        task_dir = Path(json.loads(res.stdout)["task_dir"])
        self.assertEqual(self.run_ctl("finish-research").returncode, 0)
        self.assertEqual(self.run_ctl("start-plan").returncode, 0)
        self.write_valid_plan(task_dir / "plan.md")
        self.assertEqual(self.run_ctl("approve").returncode, 0)
        self.assertEqual(self.run_ctl("start-implement").returncode, 0)

        # Round 1 FAIL
        self.assertEqual(self.run_ctl("eval-begin").returncode, 0)
        r1 = self.run_ctl("eval-end", "--verdict", "FAIL", "--summary", "Missing edge case", "--dead-end", "Retry loop v1")
        self.assertEqual(r1.returncode, 0, r1.stderr)
        d1 = json.loads(r1.stdout)
        self.assertEqual(d1["phase"], "implementing")
        self.assertFalse(d1["retreat_required"])

        # Round 2 FAIL -> blocked
        self.assertEqual(self.run_ctl("eval-begin").returncode, 0)
        r2 = self.run_ctl("eval-end", "--verdict", "FAIL", "--summary", "Still broken", "--dead-end", "Retry loop v2")
        self.assertEqual(r2.returncode, 0, r2.stderr)
        d2 = json.loads(r2.stdout)
        self.assertEqual(d2["phase"], "blocked")
        self.assertTrue(d2["retreat_required"])

        state = json.loads((task_dir / "state.json").read_text(encoding="utf-8"))
        self.assertEqual(state["phase"], "blocked")
        self.assertGreaterEqual(len(state["dead_ends"]), 3)


if __name__ == "__main__":
    unittest.main()
