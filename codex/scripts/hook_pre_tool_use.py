#!/usr/bin/env python3
"""PreToolUse hook for Codex RPI harness: safety guards and phase write locks."""

from __future__ import annotations

import json
import os
import re
import sys
from pathlib import Path
from typing import Any

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

import rpi_ctl  # noqa: E402

WRITE_TOOL_NAMES = {
    "write",
    "edit",
    "multiedit",
    "write_file",
    "edit_file",
    "create_file",
    "delete_file",
    "apply_patch",
    "replace_file_content",
    "multi_replace_file_content",
}

SHELL_TOOL_NAMES = {
    "bash",
    "shell",
    "shell_command",
    "command",
    "run_command",
    "exec_command",
}


def block(reason: str) -> None:
    print(f"BLOCKED by codex-rpi-harness PreToolUse hook: {reason}", file=sys.stderr)
    sys.exit(2)


def is_within(path: Path, parent: Path) -> bool:
    try:
        resolved_path = path.resolve()
        resolved_parent = parent.resolve()
        return resolved_path == resolved_parent or resolved_parent in resolved_path.parents
    except OSError:
        return False


def extract_tool_input(payload: dict[str, Any]) -> dict[str, Any]:
    raw = payload.get("tool_input") or payload.get("arguments") or payload.get("input") or {}
    if isinstance(raw, str):
        try:
            parsed = json.loads(raw)
            if isinstance(parsed, dict):
                return parsed
        except json.JSONDecodeError:
            return {"raw": raw}
    if isinstance(raw, dict):
        return raw
    return {}


def check_catastrophic_command(cmd: str, cwd: Path) -> str | None:
    # Normalize whitespace for matching
    normalized = " ".join(cmd.strip().split())

    # 1. rm -rf / or rm -rf /*
    if re.search(r"\brm\s+(-[A-Za-z]*[rf][A-Za-z]*\s+)+(/\*?|\"/\"|'/')(\s|$|;|&&|\|)", normalized):
        return "Catastrophic `rm` targeting filesystem root `/` is forbidden."
    if re.search(r"\brm\s+.*--no-preserve-root", normalized):
        return "Catastrophic `rm --no-preserve-root` is forbidden."

    # 2. rm -rf ~ or $HOME
    if re.search(r"\brm\s+(-[A-Za-z]*[rf][A-Za-z]*\s+)+(~/?|\$HOME/?|\"\$\{?HOME\}?/?\")(\s|$|;|&&|\|)", normalized):
        return "Catastrophic `rm` targeting home directory is forbidden."

    # 3. git push --force / -f (without --force-with-lease)
    if re.search(r"\bgit\s+push\b", normalized):
        has_force_flag = bool(re.search(r"(?:^|\s)(?:-f|--force)(?:\s|$)", normalized))
        if has_force_flag:
            return "Destructive `git push --force` / `-f` is forbidden."

    # 4. git reset --hard on main/master
    if re.search(r"\bgit\s+reset\s+--hard\b", normalized):
        targets_protected = bool(re.search(r"\b(origin/)?(main|master)\b", normalized))
        branch = None
        repo_root = rpi_ctl.resolve_repo_root(cwd)
        if repo_root is not None:
            branch = rpi_ctl.get_current_branch(repo_root)
        if targets_protected or branch in ("main", "master"):
            return "Destructive `git reset --hard` on `main`/`master` is forbidden."

    return None


def extract_patch_paths(patch_text: str, cwd: Path) -> list[Path]:
    paths: list[Path] = []
    for line in patch_text.splitlines():
        m = re.match(r"^\*\*\*\s+(?:Update|Add|Delete)\s+File:\s+(.+?)\s*$", line)
        if not m:
            m = re.match(r"^\*\*\*\s+Move\s+to:\s+(.+?)\s*$", line)
        if m:
            p = Path(m.group(1)).expanduser()
            if not p.is_absolute():
                p = cwd / p
            paths.append(p)
    return paths


def extract_write_tool_paths(tool_name: str, tool_input: dict[str, Any], cwd: Path) -> list[Path]:
    if "patch" in tool_name or "patch" in tool_input or "raw" in tool_input:
        patch_text = str(
            tool_input.get("patch")
            or tool_input.get("input")
            or tool_input.get("diff")
            or tool_input.get("raw")
            or ""
        )
        extracted = extract_patch_paths(patch_text, cwd)
        if extracted:
            return extracted

    paths: list[Path] = []
    for key in ("file_path", "path", "target_file", "TargetFile", "Path", "filename"):
        val = tool_input.get(key)
        if isinstance(val, str) and val.strip():
            p = Path(val).expanduser()
            if not p.is_absolute():
                p = cwd / p
            paths.append(p)
    return paths


def shell_command_mutates_repo(cmd: str, work_root: Path) -> bool:
    stripped = cmd.strip()
    if not stripped:
        return False

    # Pure rpi_ctl.py invocation without shell chaining or external redirection
    if "rpi_ctl.py" in stripped and not re.search(r"[;&|`]", stripped) and ">" not in stripped:
        return False

    # Strip harmless fd-to-fd redirections (2>&1, 1>&2) and >/dev/null
    cleaned = re.sub(r"\d*>&\d+", " ", stripped)
    cleaned = re.sub(r"\d*>{1,2}\s*/dev/null\b", " ", cleaned)

    # Detect redirections outside work_root
    for m in re.finditer(r"(?:^|[^-])>{1,2}\s*([^\s;&|]+)", cleaned):
        target = m.group(1).strip("'\"")
        if not target.startswith(str(work_root)):
            return True

    # Detect common file-mutating shell commands or inline python writers
    mutating_patterns = [
        r"\btee\b",
        r"\bsed\s+-i\b",
        r"\bperl\s+-[A-Za-z]*i\b",
        r"\bgit\s+(apply|checkout|switch|restore|reset|clean|cherry-pick|revert|merge|rebase|mv|rm|add|commit)\b",
        r"\bgit\s+stash(?:\s+(?!list\b|show\b)|\s*$)",
        r"\bpatch\b",
        r"\b(mv|cp|rm|touch|truncate|install)\b",
        r"\bmkdir\b",
        r"\bpython3?\s+-c\b.*(\bopen\(|\bwrite_text\(|\bwrite_bytes\(|\bunlink\(|\brmdir\()",
    ]
    for pat in mutating_patterns:
        if re.search(pat, cleaned):
            # Allow mkdir/touch/rm strictly targeting work_root when no other target appears
            if str(work_root) in cleaned and not re.search(r"[;&|]", cleaned):
                tokens = cleaned.split()
                if all(
                    tok.startswith("-")
                    or tok in ("mkdir", "touch", "rm", "cp", "mv")
                    or tok.strip("'\"").startswith(str(work_root))
                    for tok in tokens
                ):
                    return False
            return True

    return False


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

    tool_name = str(payload.get("tool_name") or payload.get("tool") or "").strip()
    tool_name_lower = tool_name.lower()
    tool_input = extract_tool_input(payload)
    cwd = Path(payload.get("cwd") or os.getcwd()).expanduser().resolve()

    cmd = str(tool_input.get("command") or tool_input.get("cmd") or "")
    is_shell = tool_name_lower in SHELL_TOOL_NAMES or bool(cmd)
    if is_shell and cmd:
        catastrophic_reason = check_catastrophic_command(cmd, cwd)
        if catastrophic_reason:
            block(catastrophic_reason)

    active = rpi_ctl.load_active_context(cwd)
    if active is None:
        sys.exit(0)

    _, task_dir, state = active
    phase = state.get("phase")
    eval_in_progress = bool(state.get("eval_in_progress"))
    work_root = rpi_ctl.get_work_root()

    if not eval_in_progress and phase in ("done", "research_done", "plan_approved", "research_in_progress"):
        sys.exit(0)

    mutates_repo = False
    if tool_name_lower in WRITE_TOOL_NAMES or "edit" in tool_name_lower or "write" in tool_name_lower or "patch" in tool_name_lower:
        targets = extract_write_tool_paths(tool_name_lower, tool_input, cwd)
        if not targets:
            mutates_repo = True
        else:
            mutates_repo = any(not is_within(t, work_root) for t in targets)
    elif is_shell and cmd:
        mutates_repo = shell_command_mutates_repo(cmd, work_root)

    if not mutates_repo:
        sys.exit(0)

    if eval_in_progress:
        block(
            "Evaluation is in progress (`eval_in_progress=true`). "
            "Evaluator must remain strictly read-only; repository edits are forbidden."
        )

    if phase == "plan_draft":
        block(
            "Current RPI phase is `plan_draft`. "
            "Repository edits are forbidden until plan.md is approved via `rpi_ctl.py approve` "
            "and `rpi_ctl.py start-implement` is run in the Implement session."
        )

    if phase == "blocked":
        block(
            "Current RPI task is `blocked`. "
            "Start a fresh Research/Plan session (`rpi_ctl.py start-plan [--stash]`, "
            "`rpi_ctl.py start-research [--stash]`, or new `init`) "
            "or run `rpi_ctl.py clear` before editing."
        )

    if phase == "implementing":
        if not state.get("plan_approved"):
            block("Plan is not approved (`plan_approved=false`).")
        plan_path = task_dir / "plan.md"
        if not plan_path.is_file():
            block(f"Approved plan.md missing: {plan_path}")
        if rpi_ctl.sha256_file(plan_path) != state.get("plan_hash"):
            block(
                "plan.md hash does not match approved `plan_hash`. "
                "Re-review and re-approve the plan before editing repository files."
            )

    sys.exit(0)


if __name__ == "__main__":
    main()
