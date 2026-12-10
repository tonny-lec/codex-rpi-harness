---
name: rpi-implement
description: Use this skill when starting the Implement phase (Session 3 of 3) of an Ephemeral-Session RPI task to execute an approved plan.md and pass a fresh-context, read-only Evaluator subagent.
metadata:
  short-description: Session 3 (Implement) — locked execution + read-only evaluator
---

# RPI Phase 3: Implement & Evaluate (Session 3 of 3)

Goal: Execute ONLY the approved `plan.md` in a clean context, verify all commands pass without Rule Beating, and pass an independent, fresh-context, strictly read-only `evaluator` subagent (max 2 rounds).

## Rules
1. Never proceed if `start-implement` fails (unapproved plan, `plan.md` hash mismatch, or `HEAD` drift).
2. Follow `plan.md` Layer 2 strictly. If a **Re-plan Trigger** fires or an assumption breaks, STOP immediately, run `rpi_ctl.py block --reason "..."`, and hand back to the user for a cold re-plan.
3. **Evaluator Isolation & Read-Only Contract**:
   - Run `rpi_ctl.py eval-begin` BEFORE invoking `evaluator`.
   - Pass `evaluator` ONLY `plan.md`, `git status` / `git diff`, and raw verification command outputs—never pass your own rationalization narrative.
   - `evaluator` MUST NOT edit any file (`eval-end` mechanically fails if the working tree changes during evaluation).
4. **Max 2 Rounds**: If `evaluator` returns `FAIL`, fix within `plan.md` scope and re-evaluate once (`max_eval_rounds = 2`). On a 2nd `FAIL`, `rpi_ctl.py eval-end` automatically sets `phase = "blocked"`—stop cleanly and discard this session.

## Procedure
1. **Verify approval lock & start**:
   - Run `python3 ~/.codex/scripts/rpi_ctl.py start-implement`.
   - If `HEAD` moved intentionally (e.g. merged a prerequisite), ask user before using `--allow-head-drift`.
   - Read `<task_dir>/state.json` and `<task_dir>/plan.md` completely.
2. **Implement Layer 2 steps**:
   - Execute steps in order. Keep changes minimal and free of Rule Beating (`@ts-ignore`, `eslint-disable`, `.skip`, weakened tests).
   - Run all verification commands in `plan.md` Layer 2 and collect full raw outputs.
3. **Independent Evaluation Loop (up to 2 rounds)**:
   - Run `python3 ~/.codex/scripts/rpi_ctl.py eval-begin`.
   - Spawn the `evaluator` subagent with:
     - Path to `<task_dir>/plan.md`
     - Instruction to inspect `git status` and `git diff` directly and run safe non-mutating verification commands
     - Raw verification command outputs you observed
   - When `evaluator` finishes, record the verdict:
     `python3 ~/.codex/scripts/rpi_ctl.py eval-end --verdict <PASS|FAIL> --summary "<1-line summary>"` (add `--dead-end "..."` on `FAIL` if an approach failed).
   - If `FAIL` and `"retreat_required": false`: fix the blocking findings within `plan.md` scope, re-run verification commands, and repeat Step 3 once more.
   - If `"retreat_required": true` (`phase == "blocked"`): STOP immediately. Report the `dead_ends` and evaluator findings; instruct the user to discard this session and run `$rpi-plan` (or `$rpi-research`) in a fresh session.
4. **Completion report (only after `PASS`)**:
   - Summarize changes made, exact verification commands and observed results, evaluator round count, and any remaining manual steps (e.g. git commit / PR creation).
