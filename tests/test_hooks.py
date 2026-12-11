import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

REPO_DIR = Path(__file__).resolve().parent.parent
RPI_CTL = REPO_DIR / "codex" / "scripts" / "rpi_ctl.py"
PRE_HOOK = REPO_DIR / "codex" / "scripts" / "hook_pre_tool_use.py"
STOP_HOOK = REPO_DIR / "codex" / "scripts" / "hook_stop.py"


def init_git_repo(path: Path) -> None:
    subprocess.run(["git", "init", "-b", "main", str(path)], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(path), "config", "user.email", "test@example.com"], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(path), "config", "user.name", "Test User"], check=True, capture_output=True)
    (path / "app.py").write_text("print('ok')\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(path), "add", "app.py"], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(path), "commit", "-m", "init"], check=True, capture_output=True)


class TestHooks(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.repo = self.root / "repo"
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

    def run_hook(self, script: Path, payload: dict) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [sys.executable, str(script)],
            input=json.dumps(payload),
            cwd=str(self.repo),
            env=self.env,
            capture_output=True,
            text=True,
            check=False,
        )

    def test_pre_tool_use_catastrophic_and_non_rpi(self) -> None:
        # Catastrophic commands blocked even outside RPI
        for cmd in (
            "rm -rf /",
            "rm -rf ~",
            "git push --force origin main",
            "git reset --hard HEAD~1",
        ):
            res = self.run_hook(
                PRE_HOOK,
                {"tool_name": "Bash", "tool_input": {"command": cmd}, "cwd": str(self.repo)},
            )
            self.assertEqual(res.returncode, 2, f"Expected block for {cmd}")

        # Safe command and normal non-RPI repo edit allowed
        res_safe = self.run_hook(
            PRE_HOOK,
            {"tool_name": "Bash", "tool_input": {"command": "git status"}, "cwd": str(self.repo)},
        )
        self.assertEqual(res_safe.returncode, 0, res_safe.stderr)

        res_edit = self.run_hook(
            PRE_HOOK,
            {"tool_name": "Edit", "tool_input": {"file_path": str(self.repo / "app.py")}, "cwd": str(self.repo)},
        )
        self.assertEqual(res_edit.returncode, 0, res_edit.stderr)

    def test_pre_tool_use_phase_write_locks(self) -> None:
        init_res = json.loads(self.run_ctl("init", "--title", "Hook test", "--task-id", "hook-test").stdout)
        task_dir = Path(init_res["task_dir"])
        self.assertEqual(self.run_ctl("finish-research").returncode, 0)
        self.assertEqual(self.run_ctl("start-plan").returncode, 0)

        # In plan_draft: repo edits blocked, work_root edits allowed
        res_repo_block = self.run_hook(
            PRE_HOOK,
            {"tool_name": "Write", "tool_input": {"file_path": str(self.repo / "app.py")}, "cwd": str(self.repo)},
        )
        self.assertEqual(res_repo_block.returncode, 2)

        res_work_allow = self.run_hook(
            PRE_HOOK,
            {"tool_name": "Write", "tool_input": {"file_path": str(task_dir / "plan.md")}, "cwd": str(self.repo)},
        )
        self.assertEqual(res_work_allow.returncode, 0, res_work_allow.stderr)

        # Approve and start implement
        plan_path = task_dir / "plan.md"
        plan_path.write_text(
            "# Plan\n\n## Layer 1: Human Judgment Brief\nOk.\n\n## Layer 2: Execution Spec\nOk.\n",
            encoding="utf-8",
        )
        self.assertEqual(self.run_ctl("approve").returncode, 0)
        self.assertEqual(self.run_ctl("start-implement").returncode, 0)

        # Valid implementing allows repo edits
        res_impl_allow = self.run_hook(
            PRE_HOOK,
            {"tool_name": "Edit", "tool_input": {"file_path": str(self.repo / "app.py")}, "cwd": str(self.repo)},
        )
        self.assertEqual(res_impl_allow.returncode, 0, res_impl_allow.stderr)

        # Tamper plan.md during implementing -> blocks repo edits
        plan_path.write_text(plan_path.read_text(encoding="utf-8") + "\ntampered\n", encoding="utf-8")
        res_tamper_block = self.run_hook(
            PRE_HOOK,
            {"tool_name": "Edit", "tool_input": {"file_path": str(self.repo / "app.py")}, "cwd": str(self.repo)},
        )
        self.assertEqual(res_tamper_block.returncode, 2)

        # Block on broken assumption, re-enter plan_draft, re-approve & enter eval-begin -> blocks repo edits
        self.assertEqual(self.run_ctl("block", "--reason", "Plan changed").returncode, 0)
        res_blocked_edit = self.run_hook(
            PRE_HOOK,
            {"tool_name": "Edit", "tool_input": {"file_path": str(self.repo / "app.py")}, "cwd": str(self.repo)},
        )
        self.assertEqual(res_blocked_edit.returncode, 2)
        self.assertEqual(self.run_ctl("start-plan").returncode, 0)
        self.assertEqual(self.run_ctl("approve").returncode, 0)
        self.assertEqual(self.run_ctl("start-implement").returncode, 0)
        self.assertEqual(self.run_ctl("eval-begin").returncode, 0)

        res_eval_edit = self.run_hook(
            PRE_HOOK,
            {"tool_name": "Edit", "tool_input": {"file_path": str(self.repo / "app.py")}, "cwd": str(self.repo)},
        )
        self.assertEqual(res_eval_edit.returncode, 2)

        patch_payload = "*** Begin Patch\n*** Update File: app.py\n@@\n-print('ok')\n+print('bad')\n*** End Patch"
        res_eval_patch = self.run_hook(
            PRE_HOOK,
            {"tool_name": "apply_patch", "tool_input": {"patch": patch_payload}, "cwd": str(self.repo)},
        )
        self.assertEqual(res_eval_patch.returncode, 2)

        res_eval_shell = self.run_hook(
            PRE_HOOK,
            {"tool_name": "Bash", "tool_input": {"command": "echo bad > app.py"}, "cwd": str(self.repo)},
        )
        self.assertEqual(res_eval_shell.returncode, 2)

        res_eval_read = self.run_hook(
            PRE_HOOK,
            {"tool_name": "Bash", "tool_input": {"command": "git diff"}, "cwd": str(self.repo)},
        )
        self.assertEqual(res_eval_read.returncode, 0, res_eval_read.stderr)

        # Mutating git/stash commands blocked during eval_in_progress; read-only stash inspection allowed
        for cmd in (
            "git stash",
            "git stash push -u",
            "git checkout main",
            "git switch -c foo",
            "git cherry-pick HEAD",
        ):
            res_block = self.run_hook(
                PRE_HOOK,
                {"tool_name": "Bash", "tool_input": {"command": cmd}, "cwd": str(self.repo)},
            )
            self.assertEqual(res_block.returncode, 2, f"Expected block during eval for {cmd}")

        for cmd in ("git stash list", "git stash show"):
            res_allow = self.run_hook(
                PRE_HOOK,
                {"tool_name": "Bash", "tool_input": {"command": cmd}, "cwd": str(self.repo)},
            )
            self.assertEqual(res_allow.returncode, 0, f"Expected allow during eval for {cmd}: {res_allow.stderr}")

        # Block phase also blocks mutating git/stash commands while allowing read-only stash inspection
        self.assertEqual(self.run_ctl("block", "--reason", "Check blocked git guards").returncode, 0)
        for cmd in (
            "git stash",
            "git stash push",
            "git checkout main",
            "git switch -c foo",
            "git cherry-pick HEAD",
        ):
            res_block = self.run_hook(
                PRE_HOOK,
                {"tool_name": "Bash", "tool_input": {"command": cmd}, "cwd": str(self.repo)},
            )
            self.assertEqual(res_block.returncode, 2, f"Expected block during blocked phase for {cmd}")

        for cmd in ("git stash list", "git stash show"):
            res_allow = self.run_hook(
                PRE_HOOK,
                {"tool_name": "Bash", "tool_input": {"command": cmd}, "cwd": str(self.repo)},
            )
            self.assertEqual(res_allow.returncode, 0, f"Expected allow during blocked phase for {cmd}: {res_allow.stderr}")

    def test_stop_hook_research_clean_tree(self) -> None:
        # Outside RPI: exit 0
        self.assertEqual(self.run_hook(STOP_HOOK, {"cwd": str(self.repo)}).returncode, 0)

        # In research_in_progress with clean tree: exit 0
        self.assertEqual(self.run_ctl("init", "--title", "Stop check", "--task-id", "stop-check").returncode, 0)
        self.assertEqual(self.run_hook(STOP_HOOK, {"cwd": str(self.repo)}).returncode, 0)

        # Dirty tree -> exit 2
        (self.repo / "dirty.txt").write_text("probe\n", encoding="utf-8")
        res_dirty = self.run_hook(STOP_HOOK, {"cwd": str(self.repo)})
        self.assertEqual(res_dirty.returncode, 2)
        self.assertIn("dirty.txt", res_dirty.stderr)

        # stop_hook_active=True -> exit 0 (prevent loop)
        res_loop = self.run_hook(STOP_HOOK, {"cwd": str(self.repo), "stop_hook_active": True})
        self.assertEqual(res_loop.returncode, 0)


if __name__ == "__main__":
    unittest.main()
