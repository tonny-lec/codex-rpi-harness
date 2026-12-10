import json
import subprocess
import tempfile
import unittest
from pathlib import Path

REPO_DIR = Path(__file__).resolve().parent.parent
INSTALL_SH = REPO_DIR / "install.sh"


class TestInstall(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def run_install(self, codex_home: Path, *extra: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            ["bash", str(INSTALL_SH), "--codex-home", str(codex_home), *extra],
            cwd=str(REPO_DIR),
            capture_output=True,
            text=True,
            check=False,
        )

    def test_fresh_install_and_idempotency(self) -> None:
        codex_home = self.root / "fresh_codex"
        res1 = self.run_install(codex_home)
        self.assertEqual(res1.returncode, 0, res1.stderr)

        for rel in (
            "scripts/rpi_ctl.py",
            "scripts/hook_pre_tool_use.py",
            "scripts/hook_stop.py",
            "agents/explorer.toml",
            "agents/evaluator.toml",
            "templates/rpi/research.md",
            "templates/rpi/plan.md",
            "templates/rpi/evaluation.md",
            "skills/rpi-research/SKILL.md",
            "skills/rpi-plan/SKILL.md",
            "skills/rpi-implement/SKILL.md",
            "hooks.json",
            "AGENTS.md",
            "config.toml",
        ):
            self.assertTrue((codex_home / rel).is_file(), f"Missing {rel}")

        self.assertTrue((codex_home / "work").is_dir())
        cfg_text = (codex_home / "config.toml").read_text(encoding="utf-8")
        self.assertIn(str((codex_home / "work").resolve()), cfg_text)
        self.assertIn("codex_hooks = true", cfg_text)
        self.assertIn("multi_agent = true", cfg_text)

        # Second run must be idempotent (no duplicate hooks or AGENTS markers)
        res2 = self.run_install(codex_home)
        self.assertEqual(res2.returncode, 0, res2.stderr)

        hooks_data = json.loads((codex_home / "hooks.json").read_text(encoding="utf-8"))
        self.assertEqual(len(hooks_data["hooks"]["PreToolUse"]), 1)
        self.assertEqual(len(hooks_data["hooks"]["Stop"]), 1)

        agents_text = (codex_home / "AGENTS.md").read_text(encoding="utf-8")
        self.assertEqual(agents_text.count("<!-- codex-rpi-harness:start -->"), 1)
        self.assertEqual(agents_text.count("<!-- codex-rpi-harness:end -->"), 1)

    def test_non_destructive_merge_on_existing_codex_home(self) -> None:
        codex_home = self.root / "existing_codex"
        codex_home.mkdir()

        (codex_home / "AGENTS.md").write_text("# My Existing Rules\n- Keep my custom rule.\n", encoding="utf-8")
        (codex_home / "hooks.json").write_text(
            json.dumps(
                {
                    "hooks": {
                        "PreToolUse": [
                            {
                                "matcher": "^Bash$",
                                "hooks": [{"type": "command", "command": "echo existing-hook"}],
                            }
                        ]
                    }
                },
                indent=2,
            )
            + "\n",
            encoding="utf-8",
        )
        (codex_home / "config.toml").write_text(
            'model = "gpt-5.6"\n\n[sandbox_workspace_write]\nwritable_roots = ["/tmp/custom"]\n',
            encoding="utf-8",
        )

        res = self.run_install(codex_home)
        self.assertEqual(res.returncode, 0, res.stderr)

        # Backups created
        self.assertTrue(list(codex_home.glob("AGENTS.md.bak.*")))
        self.assertTrue(list(codex_home.glob("hooks.json.bak.*")))
        self.assertTrue(list(codex_home.glob("config.toml.bak.*")))

        # Existing AGENTS.md preserved
        agents_text = (codex_home / "AGENTS.md").read_text(encoding="utf-8")
        self.assertIn("Keep my custom rule.", agents_text)
        self.assertIn("<!-- codex-rpi-harness:start -->", agents_text)

        # Existing hook preserved + new hooks added
        hooks_data = json.loads((codex_home / "hooks.json").read_text(encoding="utf-8"))
        self.assertEqual(len(hooks_data["hooks"]["PreToolUse"]), 2)
        self.assertEqual(hooks_data["hooks"]["PreToolUse"][0]["hooks"][0]["command"], "echo existing-hook")
        self.assertEqual(len(hooks_data["hooks"]["Stop"]), 1)

        # Existing config.toml preserved + required settings merged
        cfg_text = (codex_home / "config.toml").read_text(encoding="utf-8")
        self.assertIn('model = "gpt-5.6"', cfg_text)
        self.assertIn('"/tmp/custom"', cfg_text)
        self.assertIn(str((codex_home / "work").resolve()), cfg_text)
        self.assertIn("codex_hooks = true", cfg_text)
        self.assertIn("multi_agent = true", cfg_text)


if __name__ == "__main__":
    unittest.main()
