---
name: rpi-implement
description: Use this skill when starting the Implement phase (Session 3 of 3) of an Ephemeral-Session RPI task to execute an approved plan.md and pass a fresh-context, read-only Evaluator subagent.
metadata:
  short-description: Session 3 (Implement) — locked execution + read-only evaluator
---

# RPI Phase 3: Implement & Evaluate (Session 3 of 3)

Goal: Execute ONLY the approved `plan.md` in a clean context, verify all commands pass without Rule Beating, and pass an independent, fresh-context, strictly read-only `evaluator` subagent (max 2 rounds per cycle).

## Rules
1. Never proceed if `start-implement` fails (unapproved plan, `plan.md` hash mismatch, or `HEAD` drift).
2. Follow `plan.md` Layer 2 strictly. If a **Re-plan Trigger** fires or an assumption breaks, STOP immediately, run `rpi_ctl.py block --reason "..." --failure-class <plan_flaw|research_gap> [--broken-assumption "..."] [--dead-end "..."] [--human-decision "..."]`, and hand back to the user for a cold re-plan or follow-up research.
3. **Evaluator Isolation & Read-Only Contract**:
   - Run `rpi_ctl.py eval-begin` BEFORE invoking `evaluator`.
   - Pass `evaluator` ONLY `plan.md`, `git status` / `git diff`, and raw verification command outputs—never pass your own rationalization narrative.
   - `evaluator` MUST NOT edit any file (`eval-end` mechanically fails and immediately transitions to `phase = "blocked"` if the working tree changes during evaluation).
4. **Failure Classification & Retreat Rules**:
   - On `FAIL`, pass `evaluator`'s `--failure-class <impl_gap|plan_flaw|research_gap>` along with `--broken-assumption`, `--dead-end`, `--human-decision`, and `--evidence` to `rpi_ctl.py eval-end`.
   - Only `impl_gap` on Round 1 allows a 2nd fix round in the same session (`max_eval_rounds = 2`).
   - `plan_flaw`, `research_gap`, a 2nd `impl_gap` `FAIL`, or a Read-Only violation immediately transitions to `phase = "blocked"` (`retreat_required: true`)—stop cleanly and discard this session.

## Procedure
1. **Verify approval lock & start**:
   - Run `python3 ~/.codex/scripts/rpi_ctl.py start-implement`.
   - If `HEAD` moved intentionally (e.g. merged a prerequisite), ask user before using `--allow-head-drift`.
   - Read `<task_dir>/state.json` and `<task_dir>/plan.md` completely.
2. **Implement Layer 2 steps**:
   - Execute steps in order. Keep changes minimal and free of Rule Beating (`@ts-ignore`, `eslint-disable`, `.skip`, weakened tests).
   - Run all verification commands in `plan.md` Layer 2 and collect full raw outputs.
3. **Independent Evaluation Loop (up to 2 rounds for `impl_gap`)**:
   - Run `python3 ~/.codex/scripts/rpi_ctl.py eval-begin`.
   - Spawn the `evaluator` subagent with:
     - Path to `<task_dir>/plan.md`
     - Instruction to inspect `git status` and `git diff` directly and run safe non-mutating verification commands
     - Raw verification command outputs you observed
   - When `evaluator` finishes, record the verdict:
     - On `PASS`: `python3 ~/.codex/scripts/rpi_ctl.py eval-end --verdict PASS --summary "<1-line summary>" [--evidence "<short evidence>"]`
     - On `FAIL`: `python3 ~/.codex/scripts/rpi_ctl.py eval-end --verdict FAIL --failure-class <impl_gap|plan_flaw|research_gap> --summary "<1-line summary>" [--broken-assumption "..."] [--dead-end "..."] [--human-decision "..."] [--evidence "..."]`
   - If `FAIL` and `"retreat_required": false`: fix the blocking findings within `plan.md` scope, re-run verification commands, and repeat Step 3 once more.
   - If `"retreat_required": true` (`phase == "blocked"`), or if `eval-end` failed due to Read-Only violation:
     - STOP immediately.
     - Present `evaluator`'s plain-terms **Human Judgment Brief** and `<task_dir>/evaluation.md` path FIRST (before referencing raw `git diff`) to avoid Intent/Cognitive/Comprehension Debt.
     - State `recommended_next` (`$rpi-plan` or `$rpi-research`), instruct the user to discard this session and open a fresh session, and note that failed uncommitted changes remain in the tree for inspection and can be non-destructively archived with `--stash` (`start-plan --stash` / `start-research --stash`) on re-entry.
4. **Completion report (only after `PASS`)**:
   - Summarize changes made, exact verification commands and observed results, cycle and evaluator round counts, and any remaining manual steps (e.g. git commit / PR creation).
