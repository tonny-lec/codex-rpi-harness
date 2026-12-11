#!/usr/bin/env python3
"""Deterministic state machine and durable work-record manager for Codex RPI harness."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


VALID_PHASES = (
    "research_in_progress",
    "research_done",
    "plan_draft",
    "plan_approved",
    "implementing",
    "done",
    "blocked",
)

VALID_FAILURE_CLASSES = ("impl_gap", "plan_flaw", "research_gap")


def utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def get_codex_home() -> Path:
    env_home = os.environ.get("CODEX_HOME")
    if env_home:
        return Path(env_home).expanduser().resolve()
    return (Path.home() / ".codex").resolve()


def get_work_root() -> Path:
    env_work = os.environ.get("RPI_WORK_ROOT")
    if env_work:
        return Path(env_work).expanduser().resolve()
    return (get_codex_home() / "work").resolve()


def get_templates_dir() -> Path:
    return get_codex_home() / "templates" / "rpi"


def run_git(repo_dir: Path, args: list[str], binary: bool = False) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["git", "-C", str(repo_dir), *args],
        capture_output=True,
        text=not binary,
        check=False,
    )


def resolve_repo_root(start_dir: Path | None = None) -> Path | None:
    target = (start_dir or Path.cwd()).expanduser().resolve()
    if target.is_file():
        target = target.parent
    if not target.exists():
        return None
    proc = run_git(target, ["rev-parse", "--show-toplevel"])
    if proc.returncode != 0:
        return None
    return Path(os.path.realpath(proc.stdout.strip()))


def compute_repo_slug(repo_root: Path) -> str:
    real = os.path.realpath(str(repo_root))
    digest = hashlib.sha256(real.encode("utf-8")).hexdigest()[:8]
    base = re.sub(r"[^A-Za-z0-9._-]+", "-", Path(real).name).strip("-") or "repo"
    return f"{base}-{digest}"


def get_head_sha(repo_root: Path) -> str | None:
    proc = run_git(repo_root, ["rev-parse", "HEAD"])
    if proc.returncode != 0:
        return None
    return proc.stdout.strip()


def get_current_branch(repo_root: Path) -> str | None:
    proc = run_git(repo_root, ["rev-parse", "--abbrev-ref", "HEAD"])
    if proc.returncode != 0:
        return None
    return proc.stdout.strip()


def get_git_status_porcelain(repo_root: Path) -> str:
    proc = run_git(repo_root, ["status", "--porcelain"])
    if proc.returncode != 0:
        raise RuntimeError(f"git status failed: {proc.stderr.strip()}")
    return proc.stdout


def get_working_tree_summary(repo_root: Path) -> str:
    """Summarize uncommitted working tree changes for durable evaluation logs."""
    sections: list[str] = []
    for label, git_args in (
        ("git status --short", ["status", "--short"]),
        ("git diff --stat", ["diff", "--stat"]),
        ("git diff --cached --stat", ["diff", "--cached", "--stat"]),
    ):
        proc = run_git(repo_root, git_args)
        if proc.returncode == 0 and proc.stdout.strip():
            sections.append(f"[{label}]\n{proc.stdout.rstrip()}")
    return "\n\n".join(sections) if sections else "Clean working tree."


def compute_tree_hash(repo_root: Path) -> str:
    status = run_git(repo_root, ["status", "--porcelain"], binary=True)
    diff_unstaged = run_git(repo_root, ["diff"], binary=True)
    diff_cached = run_git(repo_root, ["diff", "--cached"], binary=True)
    for proc, name in (
        (status, "status"),
        (diff_unstaged, "diff"),
        (diff_cached, "diff --cached"),
    ):
        if proc.returncode != 0:
            raise RuntimeError(f"git {name} failed")
    payload = b"\n---STATUS---\n" + status.stdout + b"\n---DIFF---\n" + diff_unstaged.stdout + b"\n---CACHED---\n" + diff_cached.stdout
    return hashlib.sha256(payload).hexdigest()


def sha256_file(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def slugify_title(title: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", title.lower()).strip("-")
    slug = slug[:40].strip("-") or "task"
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
    return f"{stamp}-{slug}"


def sanitize_task_id(task_id: str) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9._-]+", "-", task_id).strip("-")
    if not cleaned or cleaned in (".", ".."):
        raise ValueError(f"Invalid task_id: {task_id!r}")
    return cleaned


def get_repo_work_dir(repo_root: Path) -> Path:
    return get_work_root() / compute_repo_slug(repo_root)


def get_current_pointer_path(repo_root: Path) -> Path:
    return get_repo_work_dir(repo_root) / "CURRENT"


def read_current_task_id(repo_root: Path) -> str | None:
    pointer = get_current_pointer_path(repo_root)
    if not pointer.is_file():
        return None
    val = pointer.read_text(encoding="utf-8").strip()
    return val or None


def resolve_task_dir(repo_root: Path, task_id: str | None = None) -> tuple[str, Path]:
    resolved_id = sanitize_task_id(task_id) if task_id else read_current_task_id(repo_root)
    if not resolved_id:
        raise FileNotFoundError("No active RPI task (CURRENT pointer not found). Run `rpi_ctl.py init` first.")
    task_dir = get_repo_work_dir(repo_root) / resolved_id
    if not task_dir.is_dir():
        raise FileNotFoundError(f"Task directory not found: {task_dir}")
    return resolved_id, task_dir


def load_state(task_dir: Path) -> dict[str, Any]:
    state_path = task_dir / "state.json"
    if not state_path.is_file():
        raise FileNotFoundError(f"state.json not found in {task_dir}")
    return json.loads(state_path.read_text(encoding="utf-8"))


def get_total_eval_rounds(state: dict[str, Any]) -> int:
    val = state.get("total_eval_rounds")
    if val is not None:
        return int(val)
    return int(state.get("eval_rounds", 0))


def save_state(task_dir: Path, state: dict[str, Any]) -> None:
    state["updated_at"] = utc_now()
    state_path = task_dir / "state.json"
    tmp_path = task_dir / "state.json.tmp"
    tmp_path.write_text(json.dumps(state, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    tmp_path.replace(state_path)


def load_active_context(cwd: Path | None = None) -> tuple[Path, Path, dict[str, Any]] | None:
    """Resolve active (repo_root, task_dir, state) for hooks; return None if inactive."""
    repo_root = resolve_repo_root(cwd)
    if repo_root is None:
        return None
    task_id = read_current_task_id(repo_root)
    if not task_id:
        return None
    task_dir = get_repo_work_dir(repo_root) / task_id
    state_path = task_dir / "state.json"
    if not state_path.is_file():
        return None
    try:
        state = json.loads(state_path.read_text(encoding="utf-8"))
    except json.JSONDecodeError:
        return None
    return repo_root, task_dir, state


def load_template(name: str, fallback: str) -> str:
    tpl_path = get_templates_dir() / name
    if tpl_path.is_file():
        return tpl_path.read_text(encoding="utf-8")
    return fallback


def fail(message: str, code: int = 1) -> None:
    print(f"ERROR: {message}", file=sys.stderr)
    sys.exit(code)


def require_repo(repo_arg: str | None) -> Path:
    start = Path(repo_arg).expanduser().resolve() if repo_arg else Path.cwd()
    repo_root = resolve_repo_root(start)
    if repo_root is None:
        fail(f"Not inside a git repository: {start}")
    assert repo_root is not None
    return repo_root


def cmd_init(args: argparse.Namespace) -> None:
    repo_root = require_repo(args.repo)
    task_id = sanitize_task_id(args.task_id) if args.task_id else slugify_title(args.title)
    repo_work_dir = get_repo_work_dir(repo_root)
    task_dir = repo_work_dir / task_id
    if task_dir.exists():
        fail(f"Task directory already exists: {task_dir}")
    task_dir.mkdir(parents=True, exist_ok=False)

    head_sha = get_head_sha(repo_root)
    now = utc_now()
    state: dict[str, Any] = {
        "task_id": task_id,
        "title": args.title,
        "repo_root": str(repo_root),
        "repo_slug": compute_repo_slug(repo_root),
        "phase": "research_in_progress",
        "head_sha": head_sha,
        "plan_approved": False,
        "approved_at": None,
        "plan_hash": None,
        "approval_note": None,
        "eval_rounds": 0,
        "total_eval_rounds": 0,
        "max_eval_rounds": 2,
        "cycle": 1,
        "eval_in_progress": False,
        "pre_eval_tree_hash": None,
        "last_failure_class": None,
        "recommended_next": None,
        "stashes": [],
        "dead_ends": [],
        "created_at": now,
        "updated_at": now,
    }
    save_state(task_dir, state)

    default_research = (
        f"# Research: {args.title}\n\n"
        f"- Task ID: `{task_id}`\n"
        f"- Base HEAD: `{head_sha or 'UNBORN'}`\n\n"
        "## 1. Question & Scope\n\n"
        "## 2. Hypotheses & Empirical Prove/Falsify Log\n"
        "### Hypothesis 1\n"
        "- Hypothesis:\n"
        "- Probe / Command:\n"
        "- Raw Result:\n"
        "- Conclusion (PROVED / FALSIFIED):\n\n"
        "## 3. Confirmed Facts (with file:line)\n\n"
        "## 4. Dead Ends / Rejected Assumptions\n\n"
        "## 5. Open Questions for Plan Phase\n"
    )
    research_text = load_template("research.md", default_research)
    research_text = (
        research_text.replace("{{TITLE}}", args.title)
        .replace("{{TASK_ID}}", task_id)
        .replace("{{HEAD_SHA}}", head_sha or "UNBORN")
    )
    (task_dir / "research.md").write_text(research_text, encoding="utf-8")

    pointer = get_current_pointer_path(repo_root)
    pointer.parent.mkdir(parents=True, exist_ok=True)
    pointer.write_text(task_id + "\n", encoding="utf-8")

    print(
        json.dumps(
            {
                "active": True,
                "task_id": task_id,
                "task_dir": str(task_dir),
                "phase": state["phase"],
                "head_sha": head_sha,
                "research_path": str(task_dir / "research.md"),
            },
            indent=2,
            ensure_ascii=False,
        )
    )


def cmd_status(args: argparse.Namespace) -> None:
    repo_root = require_repo(args.repo)
    try:
        task_id, task_dir = resolve_task_dir(repo_root, args.task_id)
    except FileNotFoundError:
        print(
            json.dumps(
                {
                    "active": False,
                    "repo_root": str(repo_root),
                    "repo_slug": compute_repo_slug(repo_root),
                    "work_dir": str(get_repo_work_dir(repo_root)),
                },
                indent=2,
                ensure_ascii=False,
            )
        )
        return

    state = load_state(task_dir)
    current_head = get_head_sha(repo_root)
    dirty_output = get_git_status_porcelain(repo_root)
    plan_path = task_dir / "plan.md"
    current_plan_hash = sha256_file(plan_path) if plan_path.is_file() else None
    plan_hash_matches = (
        state.get("plan_hash") is not None and current_plan_hash == state.get("plan_hash")
    )

    print(
        json.dumps(
            {
                "active": True,
                "task_id": task_id,
                "task_dir": str(task_dir),
                "state": state,
                "live": {
                    "current_head_sha": current_head,
                    "head_sha_matches": current_head == state.get("head_sha"),
                    "git_dirty": bool(dirty_output.strip()),
                    "current_plan_hash": current_plan_hash,
                    "plan_hash_matches": plan_hash_matches,
                },
            },
            indent=2,
            ensure_ascii=False,
        )
    )


def cmd_finish_research(args: argparse.Namespace) -> None:
    repo_root = require_repo(args.repo)
    try:
        _, task_dir = resolve_task_dir(repo_root, args.task_id)
    except FileNotFoundError as exc:
        fail(str(exc))

    state = load_state(task_dir)
    if state.get("phase") != "research_in_progress":
        fail(f"Cannot finish research from phase '{state.get('phase')}'; expected 'research_in_progress'.")

    research_path = task_dir / "research.md"
    if not research_path.is_file() or not research_path.read_text(encoding="utf-8").strip():
        fail(f"research.md is missing or empty: {research_path}")

    dirty = get_git_status_porcelain(repo_root)
    if dirty.strip():
        fail(
            "Repository working tree is dirty. Revert temporary research probes before finishing research:\n"
            + dirty.rstrip()
        )

    state["phase"] = "research_done"
    state["head_sha"] = get_head_sha(repo_root)
    save_state(task_dir, state)

    print(
        json.dumps(
            {
                "task_id": state["task_id"],
                "phase": state["phase"],
                "head_sha": state["head_sha"],
                "research_path": str(research_path),
            },
            indent=2,
            ensure_ascii=False,
        )
    )


def render_plan_template(state: dict[str, Any]) -> str:
    default_plan = (
        f"# Plan: {state.get('title', state['task_id'])}\n\n"
        "## Layer 1: Human Judgment Brief\n"
        "### 1. Problem & Goal (3 sentences)\n\n"
        "### 2. Proposed Design Decision\n\n"
        "### 3. Rejected Alternatives & Reasons\n\n"
        "### 4. Key Assumptions & Constraints\n\n"
        "### 5. Non-Goals & Blast Radius\n\n"
        "### 6. Acceptance Criteria\n\n"
        "## Layer 2: Execution Spec\n"
        "### 1. Target Files & Symbols\n\n"
        "### 2. Ordered Implementation Steps\n\n"
        "### 3. Verification Commands\n\n"
        "### 4. Re-plan Triggers\n"
    )
    plan_text = load_template("plan.md", default_plan)
    return (
        plan_text.replace("{{TITLE}}", str(state.get("title", state["task_id"])))
        .replace("{{TASK_ID}}", state["task_id"])
    )


def ensure_evaluation_file(task_dir: Path) -> Path:
    eval_path = task_dir / "evaluation.md"
    if not eval_path.is_file():
        header = load_template("evaluation.md", "# Evaluation Log\n\n")
        eval_path.write_text(header, encoding="utf-8")
    return eval_path


def append_evaluation_entry(
    task_dir: Path,
    *,
    heading: str,
    verdict: str | None = None,
    summary: str,
    failure_class: str | None = None,
    recommended_next: str | None = None,
    broken_assumption: str | None = None,
    dead_end: str | None = None,
    human_decision: str | None = None,
    evidence: str | None = None,
    tree_summary: str | None = None,
) -> None:
    eval_path = ensure_evaluation_file(task_dir)
    lines = [f"## {heading}", "", "### Human Judgment Brief"]
    if verdict:
        lines.append(f"- Verdict: {verdict}")
    if failure_class:
        lines.append(f"- Failure Class: `{failure_class}`")
    if recommended_next:
        lines.append(f"- Recommended Next Phase: `{recommended_next}`")
    lines.append(f"- Summary: {summary}")
    if broken_assumption:
        lines.append(f"- Broken Assumption: {broken_assumption}")
    if dead_end:
        lines.append(f"- Dead End: {dead_end}")
    if human_decision:
        lines.append(f"- Human Decision Needed: {human_decision}")

    if evidence or tree_summary:
        lines.extend(["", "### Evidence & Working Tree Snapshot"])
        if evidence:
            lines.append(f"- Evidence: {evidence}")
        if tree_summary:
            lines.extend(["```text", tree_summary, "```"])

    lines.append("")
    with eval_path.open("a", encoding="utf-8") as fh:
        fh.write("\n".join(lines) + "\n")


def append_stash_log(task_dir: Path, record: dict[str, Any]) -> None:
    eval_path = ensure_evaluation_file(task_dir)
    lines = [
        f"### Stashed Failed Working Tree ({record['at']})",
        f"- Cycle: {record['cycle']}",
        f"- Ref: `{record['ref']}`",
        f"- Stash SHA: `{record.get('sha') or 'UNKNOWN'}`",
        f"- Message: `{record['message']}`",
        "",
    ]
    with eval_path.open("a", encoding="utf-8") as fh:
        fh.write("\n".join(lines) + "\n")


def stash_dirty_tree(
    repo_root: Path,
    task_dir: Path,
    state: dict[str, Any],
    label_cycle: int,
) -> dict[str, Any]:
    message = f"codex-rpi-harness: blocked {state['task_id']} cycle-{label_cycle}"
    proc = run_git(repo_root, ["stash", "push", "-u", "-m", message])
    if proc.returncode != 0:
        fail(f"Failed to stash working tree: {(proc.stderr or proc.stdout).strip()}")

    remaining = get_git_status_porcelain(repo_root)
    if remaining.strip():
        fail("Working tree is still dirty after `git stash push -u`:\n" + remaining.rstrip())

    sha_proc = run_git(repo_root, ["rev-parse", "stash@{0}"])
    stash_sha = sha_proc.stdout.strip() if sha_proc.returncode == 0 and sha_proc.stdout.strip() else None
    record: dict[str, Any] = {
        "at": utc_now(),
        "cycle": label_cycle,
        "ref": "stash@{0}",
        "sha": stash_sha,
        "message": message,
    }
    state.setdefault("stashes", []).append(record)
    append_stash_log(task_dir, record)
    return record


def ensure_clean_tree_for_retreat(
    repo_root: Path,
    task_dir: Path,
    state: dict[str, Any],
    allow_stash: bool,
    label_cycle: int,
) -> dict[str, Any] | None:
    dirty = get_git_status_porcelain(repo_root)
    if not dirty.strip():
        return None
    if allow_stash:
        return stash_dirty_tree(repo_root, task_dir, state, label_cycle)
    fail(
        "Repository working tree has uncommitted changes from the failed cycle.\n"
        "Inspect `evaluation.md` first, then either re-run with `--stash` to run non-destructive "
        "`git stash push -u` or clean the working tree manually:\n"
        + dirty.rstrip()
    )


def archive_plan_file(task_dir: Path, old_cycle: int) -> Path | None:
    plan_path = task_dir / "plan.md"
    if not plan_path.is_file():
        return None
    archive_path = task_dir / f"plan.cycle-{old_cycle}.md"
    if archive_path.exists():
        stamp = datetime.now(timezone.utc).strftime("%Y%m%d%H%M%S")
        archive_path = task_dir / f"plan.cycle-{old_cycle}-{stamp}.md"
    plan_path.replace(archive_path)
    return archive_path


def cmd_start_research(args: argparse.Namespace) -> None:
    repo_root = require_repo(args.repo)
    try:
        _, task_dir = resolve_task_dir(repo_root, args.task_id)
    except FileNotFoundError as exc:
        fail(str(exc))

    state = load_state(task_dir)
    allowed = ("blocked", "plan_draft", "research_done")
    prev_phase = state.get("phase")
    if prev_phase not in allowed:
        fail(f"Cannot start research from phase '{prev_phase}'; expected one of {allowed}.")

    old_cycle = int(state.get("cycle", 1))
    stash_info = ensure_clean_tree_for_retreat(
        repo_root,
        task_dir,
        state,
        allow_stash=args.stash,
        label_cycle=old_cycle,
    )

    archived_plan: Path | None = None
    if prev_phase == "blocked":
        archived_plan = archive_plan_file(task_dir, old_cycle)
        state["total_eval_rounds"] = get_total_eval_rounds(state)
        state["cycle"] = old_cycle + 1
        state["eval_rounds"] = 0
    else:
        state["cycle"] = old_cycle

    state["phase"] = "research_in_progress"
    state["plan_approved"] = False
    state["approved_at"] = None
    state["plan_hash"] = None
    state["eval_in_progress"] = False
    state["pre_eval_tree_hash"] = None
    state["recommended_next"] = None
    state["head_sha"] = get_head_sha(repo_root)

    research_path = task_dir / "research.md"
    follow_up = (
        f"\n\n## Cycle {state['cycle']} Follow-up Research ({utc_now()})\n"
        f"- Trigger: Returned from `{prev_phase}`. Review `evaluation.md` and `state.json` `dead_ends`, "
        "and explicitly mark any disproved prior facts as `INVALIDATED`.\n"
    )
    if research_path.is_file():
        existing = research_path.read_text(encoding="utf-8").rstrip()
        research_path.write_text(existing + follow_up, encoding="utf-8")
    else:
        research_path.write_text(
            f"# Research: {state.get('title', state['task_id'])}{follow_up}",
            encoding="utf-8",
        )

    save_state(task_dir, state)
    eval_path = task_dir / "evaluation.md"
    print(
        json.dumps(
            {
                "task_id": state["task_id"],
                "phase": state["phase"],
                "cycle": state["cycle"],
                "eval_rounds": state.get("eval_rounds", 0),
                "research_path": str(research_path),
                "evaluation_path": str(eval_path) if eval_path.is_file() else None,
                "archived_plan_path": str(archived_plan) if archived_plan else None,
                "stash": stash_info,
            },
            indent=2,
            ensure_ascii=False,
        )
    )


def cmd_start_plan(args: argparse.Namespace) -> None:
    repo_root = require_repo(args.repo)
    try:
        _, task_dir = resolve_task_dir(repo_root, args.task_id)
    except FileNotFoundError as exc:
        fail(str(exc))

    state = load_state(task_dir)
    allowed = ("research_done", "plan_draft", "blocked")
    prev_phase = state.get("phase")
    if prev_phase not in allowed:
        fail(f"Cannot start plan from phase '{prev_phase}'; expected one of {allowed}.")

    old_cycle = int(state.get("cycle", 1))
    stash_info: dict[str, Any] | None = None
    archived_plan: Path | None = None
    plan_path = task_dir / "plan.md"

    if prev_phase == "blocked":
        stash_info = ensure_clean_tree_for_retreat(
            repo_root,
            task_dir,
            state,
            allow_stash=args.stash,
            label_cycle=old_cycle,
        )
        archived_plan = archive_plan_file(task_dir, old_cycle)
        plan_path.write_text(render_plan_template(state), encoding="utf-8")
        state["total_eval_rounds"] = get_total_eval_rounds(state)
        state["cycle"] = old_cycle + 1
        state["eval_rounds"] = 0
        state["recommended_next"] = None
    else:
        state["cycle"] = old_cycle
        if not plan_path.is_file():
            plan_path.write_text(render_plan_template(state), encoding="utf-8")

    state["phase"] = "plan_draft"
    state["plan_approved"] = False
    state["approved_at"] = None
    state["plan_hash"] = None
    state["eval_in_progress"] = False
    state["pre_eval_tree_hash"] = None
    save_state(task_dir, state)

    eval_path = task_dir / "evaluation.md"
    print(
        json.dumps(
            {
                "task_id": state["task_id"],
                "phase": state["phase"],
                "cycle": state["cycle"],
                "eval_rounds": state.get("eval_rounds", 0),
                "research_path": str(task_dir / "research.md"),
                "plan_path": str(plan_path),
                "evaluation_path": str(eval_path) if eval_path.is_file() else None,
                "archived_plan_path": str(archived_plan) if archived_plan else None,
                "stash": stash_info,
            },
            indent=2,
            ensure_ascii=False,
        )
    )


def validate_plan_structure(plan_text: str) -> None:
    has_l1 = bool(re.search(r"^##\s+Layer 1\b", plan_text, re.MULTILINE))
    has_l2 = bool(re.search(r"^##\s+Layer 2\b", plan_text, re.MULTILINE))
    if not has_l1 or not has_l2:
        fail("plan.md must contain both '## Layer 1' and '## Layer 2' headings before approval.")


def cmd_approve(args: argparse.Namespace) -> None:
    repo_root = require_repo(args.repo)
    try:
        _, task_dir = resolve_task_dir(repo_root, args.task_id)
    except FileNotFoundError as exc:
        fail(str(exc))

    state = load_state(task_dir)
    if state.get("phase") not in ("plan_draft", "plan_approved"):
        fail(f"Cannot approve plan from phase '{state.get('phase')}'; expected 'plan_draft'.")

    plan_path = task_dir / "plan.md"
    if not plan_path.is_file() or not plan_path.read_text(encoding="utf-8").strip():
        fail(f"plan.md is missing or empty: {plan_path}")

    plan_text = plan_path.read_text(encoding="utf-8")
    validate_plan_structure(plan_text)

    plan_hash = sha256_file(plan_path)
    head_sha = get_head_sha(repo_root)
    state["plan_approved"] = True
    state["approved_at"] = utc_now()
    state["plan_hash"] = plan_hash
    state["head_sha"] = head_sha
    state["approval_note"] = args.note
    state["phase"] = "plan_approved"
    save_state(task_dir, state)

    print(
        json.dumps(
            {
                "task_id": state["task_id"],
                "phase": state["phase"],
                "plan_approved": True,
                "plan_hash": plan_hash,
                "head_sha": head_sha,
            },
            indent=2,
            ensure_ascii=False,
        )
    )


def cmd_start_implement(args: argparse.Namespace) -> None:
    repo_root = require_repo(args.repo)
    try:
        _, task_dir = resolve_task_dir(repo_root, args.task_id)
    except FileNotFoundError as exc:
        fail(str(exc))

    state = load_state(task_dir)
    if not state.get("plan_approved"):
        fail("Plan is not approved. Run `rpi_ctl.py approve` after human approval.")
    if state.get("phase") not in ("plan_approved", "implementing"):
        fail(f"Cannot start implement from phase '{state.get('phase')}'; expected 'plan_approved' or 'implementing'.")

    plan_path = task_dir / "plan.md"
    if not plan_path.is_file():
        fail(f"plan.md not found: {plan_path}")
    current_plan_hash = sha256_file(plan_path)
    if current_plan_hash != state.get("plan_hash"):
        fail(
            "plan.md was modified after approval (hash mismatch). "
            "Re-review and run `rpi_ctl.py approve` again."
        )

    current_head = get_head_sha(repo_root)
    if current_head != state.get("head_sha") and not args.allow_head_drift:
        fail(
            f"HEAD drifted since approval (approved={state.get('head_sha')}, current={current_head}). "
            "Re-plan or pass --allow-head-drift if intentional."
        )

    if args.allow_head_drift and current_head != state.get("head_sha"):
        state["head_sha"] = current_head
    state["phase"] = "implementing"
    state["eval_in_progress"] = False
    save_state(task_dir, state)

    print(
        json.dumps(
            {
                "task_id": state["task_id"],
                "phase": state["phase"],
                "plan_path": str(plan_path),
                "head_sha": state["head_sha"],
            },
            indent=2,
            ensure_ascii=False,
        )
    )


def cmd_eval_begin(args: argparse.Namespace) -> None:
    repo_root = require_repo(args.repo)
    try:
        _, task_dir = resolve_task_dir(repo_root, args.task_id)
    except FileNotFoundError as exc:
        fail(str(exc))

    state = load_state(task_dir)
    if state.get("phase") != "implementing":
        fail(f"Cannot begin evaluation from phase '{state.get('phase')}'; expected 'implementing'.")

    tree_hash = compute_tree_hash(repo_root)
    state["eval_in_progress"] = True
    state["pre_eval_tree_hash"] = tree_hash
    save_state(task_dir, state)

    print(
        json.dumps(
            {
                "task_id": state["task_id"],
                "eval_in_progress": True,
                "pre_eval_tree_hash": tree_hash,
                "cycle": int(state.get("cycle", 1)),
                "eval_round_next": int(state.get("eval_rounds", 0)) + 1,
                "total_eval_rounds": get_total_eval_rounds(state),
                "max_eval_rounds": int(state.get("max_eval_rounds", 2)),
            },
            indent=2,
            ensure_ascii=False,
        )
    )


def cmd_eval_end(args: argparse.Namespace) -> None:
    verdict = args.verdict.upper()
    if verdict == "PASS" and args.failure_class:
        fail("--failure-class is only valid when --verdict is FAIL.")

    repo_root = require_repo(args.repo)
    try:
        _, task_dir = resolve_task_dir(repo_root, args.task_id)
    except FileNotFoundError as exc:
        fail(str(exc))

    state = load_state(task_dir)
    if not state.get("eval_in_progress"):
        fail("No evaluation in progress. Run `rpi_ctl.py eval-begin` first.")

    cycle = int(state.get("cycle", 1))
    post_tree_hash = compute_tree_hash(repo_root)
    pre_tree_hash = state.get("pre_eval_tree_hash")
    state["eval_in_progress"] = False
    state["pre_eval_tree_hash"] = None

    if post_tree_hash != pre_tree_hash:
        state["phase"] = "blocked"
        state["last_failure_class"] = "read_only_violation"
        state["recommended_next"] = "plan"
        state.setdefault("dead_ends", []).append(
            {
                "at": utc_now(),
                "cycle": cycle,
                "reason": "Repository working tree changed during read-only evaluation.",
                "pre_eval_tree_hash": pre_tree_hash,
                "post_eval_tree_hash": post_tree_hash,
            }
        )
        tree_summary = get_working_tree_summary(repo_root)
        append_evaluation_entry(
            task_dir,
            heading=f"Cycle {cycle} / Read-Only Violation — BLOCKED ({utc_now()})",
            verdict="BLOCKED",
            failure_class="read_only_violation",
            recommended_next="plan",
            summary="Repository working tree mutated during strictly read-only evaluation.",
            evidence=f"pre={pre_tree_hash}, post={post_tree_hash}",
            tree_summary=tree_summary,
        )
        save_state(task_dir, state)
        fail(
            "Evaluator read-only violation: repository changed between eval-begin and eval-end; "
            f"transitioned to phase 'blocked' (pre={pre_tree_hash}, post={post_tree_hash})."
        )

    round_num = int(state.get("eval_rounds", 0)) + 1
    total_rounds = get_total_eval_rounds(state) + 1

    if verdict == "PASS":
        append_evaluation_entry(
            task_dir,
            heading=f"Cycle {cycle} / Round {round_num} — PASS ({utc_now()})",
            verdict="PASS",
            summary=args.summary,
            evidence=args.evidence,
        )
        state["cycle"] = cycle
        state["eval_rounds"] = round_num
        state["total_eval_rounds"] = total_rounds
        state["phase"] = "done"
        state["last_failure_class"] = None
        state["recommended_next"] = None
        save_state(task_dir, state)
        pointer = get_current_pointer_path(repo_root)
        if pointer.exists():
            pointer.unlink()
        print(
            json.dumps(
                {
                    "task_id": state["task_id"],
                    "verdict": "PASS",
                    "phase": "done",
                    "cycle": cycle,
                    "eval_rounds": round_num,
                    "total_eval_rounds": total_rounds,
                    "current_cleared": True,
                },
                indent=2,
                ensure_ascii=False,
            )
        )
        return

    failure_class = args.failure_class or "impl_gap"
    max_rounds = int(state.get("max_eval_rounds", 2))
    if failure_class == "research_gap":
        retreat = True
        recommended_next = "research"
        retreat_reason = "Evaluator classified failure as research_gap (broken factual assumption)."
    elif failure_class == "plan_flaw":
        retreat = True
        recommended_next = "plan"
        retreat_reason = "Evaluator classified failure as plan_flaw (design/spec defect)."
    elif round_num >= max_rounds:
        retreat = True
        recommended_next = "plan"
        retreat_reason = f"Reached max evaluation rounds ({max_rounds}) in cycle {cycle} with FAIL verdict."
    else:
        retreat = False
        recommended_next = "implement_retry"
        retreat_reason = None

    state["cycle"] = cycle
    state["eval_rounds"] = round_num
    state["total_eval_rounds"] = total_rounds
    state["last_failure_class"] = failure_class
    state["recommended_next"] = recommended_next
    if args.dead_end:
        state.setdefault("dead_ends", []).append(
            {
                "at": utc_now(),
                "cycle": cycle,
                "round": round_num,
                "failure_class": failure_class,
                "note": args.dead_end,
            }
        )

    tree_summary: str | None = None
    if retreat:
        state["phase"] = "blocked"
        state.setdefault("dead_ends", []).append(
            {
                "at": utc_now(),
                "cycle": cycle,
                "round": round_num,
                "failure_class": failure_class,
                "reason": retreat_reason,
            }
        )
        tree_summary = get_working_tree_summary(repo_root)

    append_evaluation_entry(
        task_dir,
        heading=f"Cycle {cycle} / Round {round_num} — FAIL ({utc_now()})",
        verdict="FAIL",
        failure_class=failure_class,
        recommended_next=recommended_next,
        summary=args.summary,
        broken_assumption=args.broken_assumption,
        dead_end=args.dead_end,
        human_decision=args.human_decision,
        evidence=args.evidence,
        tree_summary=tree_summary,
    )
    save_state(task_dir, state)

    print(
        json.dumps(
            {
                "task_id": state["task_id"],
                "verdict": "FAIL",
                "failure_class": failure_class,
                "phase": state["phase"],
                "cycle": cycle,
                "eval_rounds": round_num,
                "total_eval_rounds": total_rounds,
                "max_eval_rounds": max_rounds,
                "retreat_required": retreat,
                "recommended_next": recommended_next,
            },
            indent=2,
            ensure_ascii=False,
        )
    )


def cmd_block(args: argparse.Namespace) -> None:
    repo_root = require_repo(args.repo)
    try:
        _, task_dir = resolve_task_dir(repo_root, args.task_id)
    except FileNotFoundError as exc:
        fail(str(exc))

    state = load_state(task_dir)
    cycle = int(state.get("cycle", 1))
    failure_class = args.failure_class or "plan_flaw"
    recommended_next = "research" if failure_class == "research_gap" else "plan"

    state["cycle"] = cycle
    state["phase"] = "blocked"
    state["eval_in_progress"] = False
    state["pre_eval_tree_hash"] = None
    state["last_failure_class"] = failure_class
    state["recommended_next"] = recommended_next

    entry: dict[str, Any] = {
        "at": utc_now(),
        "cycle": cycle,
        "failure_class": failure_class,
        "reason": args.reason,
    }
    if args.dead_end:
        entry["note"] = args.dead_end
    state.setdefault("dead_ends", []).append(entry)

    tree_summary = get_working_tree_summary(repo_root)
    append_evaluation_entry(
        task_dir,
        heading=f"Cycle {cycle} / Blocked ({utc_now()})",
        verdict="BLOCKED",
        failure_class=failure_class,
        recommended_next=recommended_next,
        summary=args.reason,
        broken_assumption=args.broken_assumption,
        dead_end=args.dead_end,
        human_decision=args.human_decision,
        tree_summary=tree_summary,
    )
    save_state(task_dir, state)

    print(
        json.dumps(
            {
                "task_id": state["task_id"],
                "phase": "blocked",
                "cycle": cycle,
                "failure_class": failure_class,
                "recommended_next": recommended_next,
                "dead_ends_count": len(state["dead_ends"]),
            },
            indent=2,
            ensure_ascii=False,
        )
    )


def cmd_clear(args: argparse.Namespace) -> None:
    repo_root = require_repo(args.repo)
    pointer = get_current_pointer_path(repo_root)
    removed = False
    if pointer.exists():
        pointer.unlink()
        removed = True
    print(json.dumps({"cleared": removed, "repo_slug": compute_repo_slug(repo_root)}, indent=2))


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Codex RPI harness deterministic state controller.")
    sub = parser.add_subparsers(dest="command", required=True)

    p_init = sub.add_parser("init", help="Initialize a new RPI task in research_in_progress.")
    p_init.add_argument("--title", required=True, help="Short human task title.")
    p_init.add_argument("--task-id", help="Optional explicit task id slug.")
    p_init.add_argument("--repo", help="Path inside target git repository.")
    p_init.set_defaults(func=cmd_init)

    p_status = sub.add_parser("status", help="Show active RPI task state and drift checks.")
    p_status.add_argument("--task-id", help="Optional explicit task id.")
    p_status.add_argument("--repo", help="Path inside target git repository.")
    p_status.set_defaults(func=cmd_status)

    p_fin = sub.add_parser("finish-research", help="Verify clean git tree and mark research_done.")
    p_fin.add_argument("--task-id", help="Optional explicit task id.")
    p_fin.add_argument("--repo", help="Path inside target git repository.")
    p_fin.set_defaults(func=cmd_finish_research)

    p_sr = sub.add_parser("start-research", help="Re-enter research_in_progress from blocked/plan_draft/research_done.")
    p_sr.add_argument("--stash", action="store_true", help="Stash dirty working tree non-destructively before returning.")
    p_sr.add_argument("--task-id", help="Optional explicit task id.")
    p_sr.add_argument("--repo", help="Path inside target git repository.")
    p_sr.set_defaults(func=cmd_start_research)

    p_plan = sub.add_parser("start-plan", help="Transition to plan_draft and seed plan.md.")
    p_plan.add_argument("--stash", action="store_true", help="Stash dirty working tree non-destructively when retreating from blocked.")
    p_plan.add_argument("--task-id", help="Optional explicit task id.")
    p_plan.add_argument("--repo", help="Path inside target git repository.")
    p_plan.set_defaults(func=cmd_start_plan)

    p_app = sub.add_parser("approve", help="Lock approved two-layer plan.md hash and HEAD SHA.")
    p_app.add_argument("--note", help="Optional approval note.")
    p_app.add_argument("--task-id", help="Optional explicit task id.")
    p_app.add_argument("--repo", help="Path inside target git repository.")
    p_app.set_defaults(func=cmd_approve)

    p_impl = sub.add_parser("start-implement", help="Verify approval lock and transition to implementing.")
    p_impl.add_argument("--allow-head-drift", action="store_true", help="Allow starting if HEAD moved since approval.")
    p_impl.add_argument("--task-id", help="Optional explicit task id.")
    p_impl.add_argument("--repo", help="Path inside target git repository.")
    p_impl.set_defaults(func=cmd_start_implement)

    p_eb = sub.add_parser("eval-begin", help="Snapshot git tree and lock repo for read-only evaluator.")
    p_eb.add_argument("--task-id", help="Optional explicit task id.")
    p_eb.add_argument("--repo", help="Path inside target git repository.")
    p_eb.set_defaults(func=cmd_eval_begin)

    p_ee = sub.add_parser("eval-end", help="Verify read-only tree integrity and record evaluator verdict.")
    p_ee.add_argument("--verdict", required=True, choices=["PASS", "FAIL", "pass", "fail"])
    p_ee.add_argument("--summary", required=True, help="Concise evaluator verdict summary.")
    p_ee.add_argument("--failure-class", choices=list(VALID_FAILURE_CLASSES), help="Failure root cause classification (FAIL only).")
    p_ee.add_argument("--broken-assumption", help="Assumption that broke during evaluation.")
    p_ee.add_argument("--dead-end", help="Optional dead-end note to record.")
    p_ee.add_argument("--human-decision", help="Key human decision needed before continuing.")
    p_ee.add_argument("--evidence", help="Short file:line or command output evidence.")
    p_ee.add_argument("--task-id", help="Optional explicit task id.")
    p_ee.add_argument("--repo", help="Path inside target git repository.")
    p_ee.set_defaults(func=cmd_eval_end)

    p_blk = sub.add_parser("block", help="Mark task blocked and append dead_ends entry.")
    p_blk.add_argument("--reason", required=True, help="Why the task was blocked.")
    p_blk.add_argument("--failure-class", choices=list(VALID_FAILURE_CLASSES), default="plan_flaw", help="Failure root cause classification.")
    p_blk.add_argument("--broken-assumption", help="Assumption that broke during implementation.")
    p_blk.add_argument("--dead-end", help="Additional dead-end detail.")
    p_blk.add_argument("--human-decision", help="Key human decision needed before continuing.")
    p_blk.add_argument("--task-id", help="Optional explicit task id.")
    p_blk.add_argument("--repo", help="Path inside target git repository.")
    p_blk.set_defaults(func=cmd_block)

    p_clr = sub.add_parser("clear", help="Remove CURRENT pointer without deleting task history.")
    p_clr.add_argument("--repo", help="Path inside target git repository.")
    p_clr.set_defaults(func=cmd_clear)

    return parser


def main(argv: list[str] | None = None) -> None:
    parser = build_parser()
    args = parser.parse_args(argv)
    args.func(args)


if __name__ == "__main__":
    main()
