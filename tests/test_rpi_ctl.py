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

        state = json.loads((task_dir / "state.json").read_text(encoding="utf-8"))
        self.assertEqual(state["phase"], "blocked")
        self.assertEqual(state["last_failure_class"], "read_only_violation")
        self.assertEqual(state["recommended_next"], "plan")
        eval_log = (task_dir / "evaluation.md").read_text(encoding="utf-8")
        self.assertIn("Read-Only Violation", eval_log)
        self.assertIn("sneaky.txt", eval_log)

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

    def _bootstrap_to_implementing(self, task_id: str, title: str) -> Path:
        res = self.run_ctl("init", "--title", title, "--task-id", task_id)
        self.assertEqual(res.returncode, 0, res.stderr)
        task_dir = Path(json.loads(res.stdout)["task_dir"])
        self.assertEqual(self.run_ctl("finish-research").returncode, 0)
        self.assertEqual(self.run_ctl("start-plan").returncode, 0)
        self.write_valid_plan(task_dir / "plan.md", body_extra=f"\n<!-- {task_id} -->\n")
        self.assertEqual(self.run_ctl("approve").returncode, 0)
        self.assertEqual(self.run_ctl("start-implement").returncode, 0)
        return task_dir

    def test_early_retreat_on_plan_flaw_and_research_gap(self) -> None:
        # Case A: Round 1 plan_flaw -> immediate blocked + recommended_next == plan
        self._bootstrap_to_implementing("plan-flaw-task", "Plan flaw check")
        self.assertEqual(self.run_ctl("eval-begin").returncode, 0)

        # --failure-class rejected on PASS without breaking eval_in_progress
        res_bad = self.run_ctl(
            "eval-end", "--verdict", "PASS", "--failure-class", "plan_flaw", "--summary", "Invalid"
        )
        self.assertNotEqual(res_bad.returncode, 0)

        res_pf = self.run_ctl(
            "eval-end",
            "--verdict",
            "FAIL",
            "--failure-class",
            "plan_flaw",
            "--summary",
            "Wrong boundary in plan",
            "--broken-assumption",
            "Auth middleware is stateless",
            "--human-decision",
            "Choose session store or JWT",
        )
        self.assertEqual(res_pf.returncode, 0, res_pf.stderr)
        d_pf = json.loads(res_pf.stdout)
        self.assertEqual(d_pf["phase"], "blocked")
        self.assertTrue(d_pf["retreat_required"])
        self.assertEqual(d_pf["failure_class"], "plan_flaw")
        self.assertEqual(d_pf["recommended_next"], "plan")
        self.assertEqual(d_pf["eval_rounds"], 1)

        # Case B: Round 1 research_gap -> immediate blocked + recommended_next == research
        self.assertEqual(self.run_ctl("clear").returncode, 0)
        self._bootstrap_to_implementing("research-gap-task", "Research gap check")
        self.assertEqual(self.run_ctl("eval-begin").returncode, 0)
        res_rg = self.run_ctl(
            "eval-end",
            "--verdict",
            "FAIL",
            "--failure-class",
            "research_gap",
            "--summary",
            "Underlying API lacks batch endpoint",
        )
        self.assertEqual(res_rg.returncode, 0, res_rg.stderr)
        d_rg = json.loads(res_rg.stdout)
        self.assertEqual(d_rg["phase"], "blocked")
        self.assertTrue(d_rg["retreat_required"])
        self.assertEqual(d_rg["failure_class"], "research_gap")
        self.assertEqual(d_rg["recommended_next"], "research")
        self.assertEqual(d_rg["eval_rounds"], 1)

    def test_blocked_retreat_to_plan_with_stash_cycle_reset_and_plan_archive(self) -> None:
        task_dir = self._bootstrap_to_implementing("retreat-plan", "Retreat to plan")
        (self.repo / "README.md").write_text("failed attempt\n", encoding="utf-8")
        (self.repo / "untracked_tmp.txt").write_text("temp artifact\n", encoding="utf-8")

        # 2x impl_gap FAIL -> blocked
        self.assertEqual(self.run_ctl("eval-begin").returncode, 0)
        r1 = json.loads(
            self.run_ctl("eval-end", "--verdict", "FAIL", "--failure-class", "impl_gap", "--summary", "Gap 1").stdout
        )
        self.assertEqual(r1["phase"], "implementing")
        self.assertFalse(r1["retreat_required"])

        self.assertEqual(self.run_ctl("eval-begin").returncode, 0)
        r2 = json.loads(
            self.run_ctl("eval-end", "--verdict", "FAIL", "--failure-class", "impl_gap", "--summary", "Gap 2").stdout
        )
        self.assertEqual(r2["phase"], "blocked")
        self.assertTrue(r2["retreat_required"])

        # start-plan refuses dirty tree without --stash
        res_dirty_plan = self.run_ctl("start-plan")
        self.assertNotEqual(res_dirty_plan.returncode, 0)
        self.assertIn("--stash", res_dirty_plan.stderr)

        # start-plan --stash cleans tree, archives plan.cycle-1.md, resets plan.md, advances cycle
        res_sp = self.run_ctl("start-plan", "--stash")
        self.assertEqual(res_sp.returncode, 0, res_sp.stderr)
        d_sp = json.loads(res_sp.stdout)
        self.assertEqual(d_sp["phase"], "plan_draft")
        self.assertEqual(d_sp["cycle"], 2)
        self.assertEqual(d_sp["eval_rounds"], 0)
        self.assertIsNotNone(d_sp["stash"])
        self.assertFalse((self.repo / "untracked_tmp.txt").exists())
        self.assertEqual((self.repo / "README.md").read_text(encoding="utf-8"), "hello\n")

        archived = task_dir / "plan.cycle-1.md"
        self.assertTrue(archived.is_file())
        self.assertIn("retreat-plan", archived.read_text(encoding="utf-8"))
        reset_plan = (task_dir / "plan.md").read_text(encoding="utf-8")
        self.assertNotIn("<!-- retreat-plan -->", reset_plan)
        self.assertIn("## Layer 1", reset_plan)
        self.assertIn("## Layer 2", reset_plan)

        state = json.loads((task_dir / "state.json").read_text(encoding="utf-8"))
        self.assertEqual(state["cycle"], 2)
        self.assertEqual(state["eval_rounds"], 0)
        self.assertEqual(state["total_eval_rounds"], 2)
        self.assertEqual(len(state["stashes"]), 1)

        # Cycle 2 gets 2 full rounds and passes
        self.write_valid_plan(task_dir / "plan.md", body_extra="\nCycle 2 plan.\n")
        self.assertEqual(self.run_ctl("approve").returncode, 0)
        self.assertEqual(self.run_ctl("start-implement").returncode, 0)

        self.assertEqual(self.run_ctl("eval-begin").returncode, 0)
        c2_r1 = json.loads(
            self.run_ctl("eval-end", "--verdict", "FAIL", "--summary", "Minor C2 gap").stdout
        )
        self.assertEqual(c2_r1["phase"], "implementing")
        self.assertEqual(c2_r1["cycle"], 2)
        self.assertEqual(c2_r1["eval_rounds"], 1)
        self.assertEqual(c2_r1["total_eval_rounds"], 3)

        self.assertEqual(self.run_ctl("eval-begin").returncode, 0)
        c2_r2 = json.loads(
            self.run_ctl("eval-end", "--verdict", "PASS", "--summary", "Cycle 2 passed").stdout
        )
        self.assertEqual(c2_r2["phase"], "done")
        self.assertEqual(c2_r2["cycle"], 2)
        self.assertEqual(c2_r2["eval_rounds"], 2)
        self.assertEqual(c2_r2["total_eval_rounds"], 4)

        eval_md = (task_dir / "evaluation.md").read_text(encoding="utf-8")
        self.assertIn("## Cycle 2 / Round 1 — FAIL", eval_md)
        self.assertIn("## Cycle 2 / Round 2 — PASS", eval_md)
        self.assertIn("### Stashed Failed Working Tree", eval_md)

    def test_blocked_retreat_to_research_and_full_cycle_2(self) -> None:
        task_dir = self._bootstrap_to_implementing("retreat-research", "Retreat to research")
        research_path = task_dir / "research.md"
        research_path.write_text(
            research_path.read_text(encoding="utf-8") + "\nCycle 1 confirmed fact.\n",
            encoding="utf-8",
        )
        (self.repo / "README.md").write_text("broken assumption edit\n", encoding="utf-8")

        self.assertEqual(self.run_ctl("eval-begin").returncode, 0)
        res_rg = self.run_ctl(
            "eval-end",
            "--verdict",
            "FAIL",
            "--failure-class",
            "research_gap",
            "--summary",
            "Need re-investigation",
        )
        self.assertEqual(json.loads(res_rg.stdout)["phase"], "blocked")

        # start-research refuses dirty tree without --stash
        self.assertNotEqual(self.run_ctl("start-research").returncode, 0)

        res_sr = self.run_ctl("start-research", "--stash")
        self.assertEqual(res_sr.returncode, 0, res_sr.stderr)
        d_sr = json.loads(res_sr.stdout)
        self.assertEqual(d_sr["phase"], "research_in_progress")
        self.assertEqual(d_sr["cycle"], 2)
        self.assertEqual(d_sr["eval_rounds"], 0)
        self.assertTrue((task_dir / "plan.cycle-1.md").is_file())
        self.assertFalse((task_dir / "plan.md").exists())

        res_text = research_path.read_text(encoding="utf-8")
        self.assertIn("Cycle 1 confirmed fact.", res_text)
        self.assertIn("## Cycle 2 Follow-up Research", res_text)

        # finish-research -> start-plan keeps cycle=2 (no double increment) and seeds clean plan.md
        self.assertEqual(self.run_ctl("finish-research").returncode, 0)
        res_sp = self.run_ctl("start-plan")
        self.assertEqual(res_sp.returncode, 0, res_sp.stderr)
        d_sp = json.loads(res_sp.stdout)
        self.assertEqual(d_sp["cycle"], 2)
        self.assertTrue((task_dir / "plan.md").is_file())

        self.write_valid_plan(task_dir / "plan.md", body_extra="\nCycle 2 after research.\n")
        self.assertEqual(self.run_ctl("approve").returncode, 0)
        self.assertEqual(self.run_ctl("start-implement").returncode, 0)
        self.assertEqual(self.run_ctl("eval-begin").returncode, 0)
        res_pass = self.run_ctl("eval-end", "--verdict", "PASS", "--summary", "Cycle 2 green")
        self.assertEqual(res_pass.returncode, 0, res_pass.stderr)
        self.assertEqual(json.loads(res_pass.stdout)["phase"], "done")

    def test_manual_block_writes_structured_evaluation_entry(self) -> None:
        task_dir = self._bootstrap_to_implementing("manual-block", "Manual block check")
        (self.repo / "README.md").write_text("partial work\n", encoding="utf-8")

        res = self.run_ctl(
            "block",
            "--reason",
            "Re-plan trigger fired: schema migration required",
            "--failure-class",
            "research_gap",
            "--broken-assumption",
            "Existing table already has tenant_id column",
            "--dead-end",
            "Attempted query without migration",
            "--human-decision",
            "Approve adding migration in separate step",
        )
        self.assertEqual(res.returncode, 0, res.stderr)
        data = json.loads(res.stdout)
        self.assertEqual(data["phase"], "blocked")
        self.assertEqual(data["recommended_next"], "research")

        eval_md = (task_dir / "evaluation.md").read_text(encoding="utf-8")
        self.assertIn("## Cycle 1 / Blocked", eval_md)
        self.assertIn("research_gap", eval_md)
        self.assertIn("Existing table already has tenant_id column", eval_md)
        self.assertIn("Approve adding migration in separate step", eval_md)
        self.assertIn("README.md", eval_md)

    def _convert_to_legacy_blocked_state(self, task_dir: Path, eval_rounds: int = 2) -> None:
        state_path = task_dir / "state.json"
        state = json.loads(state_path.read_text(encoding="utf-8"))
        state["phase"] = "blocked"
        state["eval_rounds"] = eval_rounds
        state.pop("total_eval_rounds", None)
        state.pop("cycle", None)
        state_path.write_text(json.dumps(state, indent=2) + "\n", encoding="utf-8")

    def test_legacy_state_preserves_total_eval_rounds_on_cycle_reset(self) -> None:
        # Case 1: legacy blocked -> start-plan
        task_dir_plan = self._bootstrap_to_implementing("legacy-plan", "Legacy plan retreat")
        self._convert_to_legacy_blocked_state(task_dir_plan, eval_rounds=2)

        res_sp = self.run_ctl("start-plan")
        self.assertEqual(res_sp.returncode, 0, res_sp.stderr)
        state_after_sp = json.loads((task_dir_plan / "state.json").read_text(encoding="utf-8"))
        self.assertEqual(state_after_sp["total_eval_rounds"], 2)
        self.assertEqual(state_after_sp["eval_rounds"], 0)
        self.assertEqual(state_after_sp["cycle"], 2)

        self.write_valid_plan(task_dir_plan / "plan.md", body_extra="\nCycle 2.\n")
        self.assertEqual(self.run_ctl("approve").returncode, 0)
        self.assertEqual(self.run_ctl("start-implement").returncode, 0)
        self.assertEqual(self.run_ctl("eval-begin").returncode, 0)
        res_pass = json.loads(
            self.run_ctl("eval-end", "--verdict", "PASS", "--summary", "Passed in cycle 2").stdout
        )
        self.assertEqual(res_pass["cycle"], 2)
        self.assertEqual(res_pass["eval_rounds"], 1)
        self.assertEqual(res_pass["total_eval_rounds"], 3)

        # Case 2: legacy blocked -> start-research -> finish-research -> start-plan
        self.assertEqual(self.run_ctl("clear").returncode, 0)
        task_dir_res = self._bootstrap_to_implementing("legacy-res", "Legacy research retreat")
        self._convert_to_legacy_blocked_state(task_dir_res, eval_rounds=2)

        res_sr = self.run_ctl("start-research")
        self.assertEqual(res_sr.returncode, 0, res_sr.stderr)
        state_after_sr = json.loads((task_dir_res / "state.json").read_text(encoding="utf-8"))
        self.assertEqual(state_after_sr["total_eval_rounds"], 2)
        self.assertEqual(state_after_sr["eval_rounds"], 0)
        self.assertEqual(state_after_sr["cycle"], 2)

        self.assertEqual(self.run_ctl("finish-research").returncode, 0)
        self.assertEqual(self.run_ctl("start-plan").returncode, 0)
        self.write_valid_plan(task_dir_res / "plan.md", body_extra="\nCycle 2 after research.\n")
        self.assertEqual(self.run_ctl("approve").returncode, 0)
        self.assertEqual(self.run_ctl("start-implement").returncode, 0)
        self.assertEqual(self.run_ctl("eval-begin").returncode, 0)
        res_pass2 = json.loads(
            self.run_ctl("eval-end", "--verdict", "PASS", "--summary", "Passed after research").stdout
        )
        self.assertEqual(res_pass2["cycle"], 2)
        self.assertEqual(res_pass2["eval_rounds"], 1)
        self.assertEqual(res_pass2["total_eval_rounds"], 3)


if __name__ == "__main__":
    unittest.main()
