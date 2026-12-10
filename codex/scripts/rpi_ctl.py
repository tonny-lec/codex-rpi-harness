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
        "max_eval_rounds": 2,
        "eval_in_progress": False,
        "pre_eval_tree_hash": None,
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


def cmd_start_plan(args: argparse.Namespace) -> None:
    repo_root = require_repo(args.repo)
    try:
        _, task_dir = resolve_task_dir(repo_root, args.task_id)
    except FileNotFoundError as exc:
        fail(str(exc))

    state = load_state(task_dir)
    allowed = ("research_done", "plan_draft", "blocked")
    if state.get("phase") not in allowed:
        fail(f"Cannot start plan from phase '{state.get('phase')}'; expected one of {allowed}.")

    state["phase"] = "plan_draft"
    state["plan_approved"] = False
    state["approved_at"] = None
    state["plan_hash"] = None
    state["eval_in_progress"] = False
    state["pre_eval_tree_hash"] = None
    save_state(task_dir, state)

    plan_path = task_dir / "plan.md"
    if not plan_path.is_file():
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
        plan_text = (
            plan_text.replace("{{TITLE}}", str(state.get("title", state["task_id"])))
            .replace("{{TASK_ID}}", state["task_id"])
        )
        plan_path.write_text(plan_text, encoding="utf-8")

    print(
        json.dumps(
            {
                "task_id": state["task_id"],
                "phase": state["phase"],
                "research_path": str(task_dir / "research.md"),
                "plan_path": str(plan_path),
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
                "eval_round_next": int(state.get("eval_rounds", 0)) + 1,
                "max_eval_rounds": int(state.get("max_eval_rounds", 2)),
            },
            indent=2,
            ensure_ascii=False,
        )
    )


def append_evaluation_log(task_dir: Path, round_num: int, verdict: str, summary: str, dead_end: str | None) -> None:
    eval_path = task_dir / "evaluation.md"
    if not eval_path.is_file():
        header = load_template("evaluation.md", "# Evaluation Log\n\n")
        eval_path.write_text(header, encoding="utf-8")
    entry = [
        f"## Round {round_num} — {verdict} ({utc_now()})",
        f"- Summary: {summary}",
    ]
    if dead_end:
        entry.append(f"- Dead End: {dead_end}")
    entry.append("")
    with eval_path.open("a", encoding="utf-8") as fh:
        fh.write("\n".join(entry) + "\n")


def cmd_eval_end(args: argparse.Namespace) -> None:
    repo_root = require_repo(args.repo)
    try:
        _, task_dir = resolve_task_dir(repo_root, args.task_id)
    except FileNotFoundError as exc:
        fail(str(exc))

    state = load_state(task_dir)
    if not state.get("eval_in_progress"):
        fail("No evaluation in progress. Run `rpi_ctl.py eval-begin` first.")

    post_tree_hash = compute_tree_hash(repo_root)
    pre_tree_hash = state.get("pre_eval_tree_hash")
    state["eval_in_progress"] = False
    state["pre_eval_tree_hash"] = None

    if post_tree_hash != pre_tree_hash:
        state["dead_ends"].append(
            {
                "at": utc_now(),
                "reason": "Repository working tree changed during read-only evaluation.",
            }
        )
        save_state(task_dir, state)
        fail(
            "Evaluator read-only violation: repository changed between eval-begin and eval-end "
            f"(pre={pre_tree_hash}, post={post_tree_hash})."
        )

    round_num = int(state.get("eval_rounds", 0)) + 1
    verdict = args.verdict.upper()
    append_evaluation_log(task_dir, round_num, verdict, args.summary, args.dead_end)

    if verdict == "PASS":
        state["eval_rounds"] = round_num
        state["phase"] = "done"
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
                    "eval_rounds": round_num,
                    "current_cleared": True,
                },
                indent=2,
                ensure_ascii=False,
            )
        )
        return

    state["eval_rounds"] = round_num
    if args.dead_end:
        state["dead_ends"].append({"at": utc_now(), "round": round_num, "note": args.dead_end})
    max_rounds = int(state.get("max_eval_rounds", 2))
    if round_num >= max_rounds:
        state["phase"] = "blocked"
        state["dead_ends"].append(
            {
                "at": utc_now(),
                "round": round_num,
                "reason": f"Reached max evaluation rounds ({max_rounds}) with FAIL verdict.",
            }
        )
    save_state(task_dir, state)

    print(
        json.dumps(
            {
                "task_id": state["task_id"],
                "verdict": "FAIL",
                "phase": state["phase"],
                "eval_rounds": round_num,
                "max_eval_rounds": max_rounds,
                "retreat_required": state["phase"] == "blocked",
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
    state["phase"] = "blocked"
    state["eval_in_progress"] = False
    state["pre_eval_tree_hash"] = None
    entry: dict[str, Any] = {"at": utc_now(), "reason": args.reason}
    if args.dead_end:
        entry["note"] = args.dead_end
    state.setdefault("dead_ends", []).append(entry)
    save_state(task_dir, state)

    print(
        json.dumps(
            {
                "task_id": state["task_id"],
                "phase": "blocked",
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

    p_plan = sub.add_parser("start-plan", help="Transition to plan_draft and seed plan.md.")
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
    p_ee.add_argument("--dead-end", help="Optional dead-end note to record.")
    p_ee.add_argument("--task-id", help="Optional explicit task id.")
    p_ee.add_argument("--repo", help="Path inside target git repository.")
    p_ee.set_defaults(func=cmd_eval_end)

    p_blk = sub.add_parser("block", help="Mark task blocked and append dead_ends entry.")
    p_blk.add_argument("--reason", required=True, help="Why the task was blocked.")
    p_blk.add_argument("--dead-end", help="Additional dead-end detail.")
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
