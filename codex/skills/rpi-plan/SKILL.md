---
name: rpi-plan
description: Use this skill when starting the Plan phase (Session 2 of 3) of an Ephemeral-Session RPI task to draft a Two-Layer plan.md (plain-terms Judgment Brief + Execution Spec) from research.md and lock human approval.
metadata:
  short-description: Session 2 (Plan) — two-layer plan and approval lock
---

# RPI Phase 2: Plan (Session 2 of 3)

Goal: Read the durable `research.md`, resolve ambiguities with the user, produce a Two-Layer `plan.md` that minimizes Intent Debt and Cognitive Debt without losing technical precision, obtain explicit human approval, and lock `state.json`.

## Rules
1. Do NOT edit any repository files during Plan (`PreToolUse` hook enforces this).
2. Read `<task_dir>/research.md`, `<task_dir>/state.json` (including `cycle` and `dead_ends`), and `<task_dir>/evaluation.md` (if it exists) first. Only inspect repo files for targeted confirmation where `research.md` or `evaluation.md` left an explicit gap.
3. **Avoid Anchoring Bias on Re-plan**: When retreating from `blocked`, `start-plan` archives the failed plan to `plan.cycle-<N>.md` and seeds a clean `plan.md` template. Do NOT read `plan.cycle-*.md` by default—draft the new `plan.md` cleanly from `research.md`, `evaluation.md`, and `state.json` `dead_ends` so failed assumptions do not leak back in.
4. **Reduce Cognitive & Intent Debt explicitly**:
   - **Layer 1 (`## Layer 1: Human Judgment Brief`)** MUST use only plain, general software engineering terminology (no repo-specific internal jargon without plain-language meaning), while preserving all substantive trade-offs, rejected alternatives, assumptions, non-goals, blast radius, and observable acceptance criteria.
   - **Layer 2 (`## Layer 2: Execution Spec`)** MUST capture exact file paths, symbol names, ordered implementation steps, verification commands, and re-plan triggers so a cold Implement session and Evaluator can execute without guessing.

## Procedure
1. **Check state & transition to `plan_draft`**:
   - Run `python3 ~/.codex/scripts/rpi_ctl.py status`.
   - If `phase == "blocked"` and `live.git_dirty` is `true`, stop and ask the user whether to clean the working tree manually or run `python3 ~/.codex/scripts/rpi_ctl.py start-plan --stash` (non-destructive `git stash push -u` logged in `evaluation.md`).
   - Run `python3 ~/.codex/scripts/rpi_ctl.py start-plan` (or `--stash` once approved).
   - Read `<task_dir>/state.json`, `<task_dir>/research.md`, and `<task_dir>/evaluation.md` (if present). Do NOT load `plan.cycle-*.md` unless the user explicitly asks to inspect an old cycle.
2. **Surface unresolved decisions BEFORE finalizing (if any)**:
   - If `research.md` reveals genuine architectural trade-offs or ambiguous requirements, present at most 2-3 crisp decision points (with your recommended option and rejected alternatives) to the user and get their call before locking the plan.
3. **Author Two-Layer `<task_dir>/plan.md`**:
   - Ensure both `## Layer 1: Human Judgment Brief` and `## Layer 2: Execution Spec` are complete and internally consistent.
   - Do NOT invent unverified files or commands; every target in Layer 2 must trace back to `research.md` or direct file reads.
4. **Present Layer 1 for human approval**:
   - Show Layer 1 clearly in chat (plus the path to `plan.md` if the user wants Layer 2 details) and ask for explicit approval.
   - **STOP and wait** for the user's explicit approval. Never run `approve` preemptively.
5. **Lock approval**:
   - Once the user explicitly approves, run:
     `python3 ~/.codex/scripts/rpi_ctl.py approve --note "<concise summary of user approval>"`
6. **Handoff to user**:
   - Confirm `plan_approved=true` and `plan_hash` are locked.
   - Instruct the user to **open a fresh Codex session** and invoke `$rpi-implement` (do not implement inside this Plan session).
