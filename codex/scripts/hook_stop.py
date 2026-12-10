#!/usr/bin/env python3
"""Stop hook for Codex RPI harness: enforce clean git working tree after Research."""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

import rpi_ctl  # noqa: E402


def main() -> None:
    raw = sys.stdin.read().strip()
    if not raw:
        sys.exit(0)
    try:
        payload = json.loads(raw)
    except json.JSONDecodeError:
        sys.exit(0)

    if not isinstance(payload, dict):
        sys.exit(0)

    if payload.get("stop_hook_active"):
        sys.exit(0)

    cwd = Path(payload.get("cwd") or os.getcwd()).expanduser().resolve()
    active = rpi_ctl.load_active_context(cwd)
    if active is None:
        sys.exit(0)

    repo_root, _, state = active
    if state.get("phase") != "research_in_progress":
        sys.exit(0)

    dirty = rpi_ctl.get_git_status_porcelain(repo_root)
    if dirty.strip():
        print(
            "BLOCKED by codex-rpi-harness Stop hook: "
            "Active RPI task is in `research_in_progress` and the repository has uncommitted changes.\n"
            "Revert temporary research probes (keep findings in research.md) and finish with `rpi_ctl.py finish-research`:\n"
            + dirty.rstrip(),
            file=sys.stderr,
        )
        sys.exit(2)

    sys.exit(0)


if __name__ == "__main__":
    main()
