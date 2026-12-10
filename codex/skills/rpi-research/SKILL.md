---
name: rpi-research
description: Use this skill when starting the Research phase (Session 1 of 3) of an Ephemeral-Session RPI task to empirically prove or falsify hypotheses, keep the git tree clean, and write durable research.md before planning.
metadata:
  short-description: Session 1 (Research) — empirical investigation with clean-tree exit
---

# RPI Phase 1: Research (Session 1 of 3)

Goal: Investigate the problem empirically, prove or falsify hypotheses with real commands/probes, record durable facts in `research.md`, leave the repository `git status` completely clean, and hand off to a fresh Plan session.

## Rules
1. Do NOT modify repository code as a lasting change. If you write temporary probe scripts/edits to test a hypothesis, you MUST revert them before finishing.
2. Separate observed facts (`path:line` + command output) from assumptions. Never cite unverified behavior as fact.
3. Keep the parent context lean: delegate broad codebase/log searches to the `explorer` subagent and collect concise `path:line` findings.

## Procedure
1. **Check or initialize task state**:
   - Run `python3 ~/.codex/scripts/rpi_ctl.py status`.
   - If `"active": false`, initialize a new task:
     `python3 ~/.codex/scripts/rpi_ctl.py init --title "<concise task title>"`
   - Note the returned `task_dir` (`~/.codex/work/<repo-slug>/<task-id>/`) and `research_path`.
2. **Explore & formulate hypotheses**:
   - Use `explorer` subagent (if available) or targeted searches to map entry points, call sites, tests, and constraints.
   - List explicit hypotheses about root cause, feasibility, or side effects.
3. **Prove or falsify empirically**:
   - Run targeted tests, reproductions, or read-only probes.
   - If a temporary reproduction edit is needed, run the probe, capture the raw command output, and immediately revert the working tree (`git checkout -- ...` / remove untracked files).
4. **Write durable `research.md`**:
   - Populate every section of `<task_dir>/research.md`:
     - Question & Scope
     - Hypotheses & Empirical Prove/Falsify Log (command + raw result + `PROVED`/`FALSIFIED`)
     - Confirmed Facts (`path:line`)
     - Dead Ends / Rejected Assumptions
     - Open Questions & Decisions Needed for Plan Phase
5. **Enforce clean exit & transition**:
   - Verify `git status --porcelain` is empty.
   - Run `python3 ~/.codex/scripts/rpi_ctl.py finish-research`.
6. **Handoff to user**:
   - Report the concise findings summary, dead ends, open questions, and exact path to `research.md`.
   - Instruct the user to **open a fresh Codex session** and invoke `$rpi-plan` (do not continue planning in this polluted Research session).
