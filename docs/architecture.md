# Architecture: Codex RPI Harness

English | [日本語](architecture.ja.md)

`codex-rpi-harness` is a personal, repository-agnostic harness for **Codex CLI** designed around 2025–2026 best practices in **Context Engineering** and **Harness Engineering**.

## 1. Problems Addressed

Running Research → Plan → Implement inside a single continuous chat thread degrades over non-trivial tasks due to three compounding failure modes:

1. **Context Rot ("Dumb Zone")**: Raw file dumps, failed probes, and intermediate reasoning accumulate across phases, diluting attention and causing drift before implementation even begins.
2. **Intent Debt & Cognitive Debt**: Plausible AI plans invite passive approval ("rubber-stamping"). Why alternatives were rejected, which assumptions hold, and what is out of scope are lost from both the developer's head and durable artifacts.
3. **Self-Leniency & Unverified Claims**: When the same context that wrote code also evaluates it, LLMs rationalize gaps or skip edge cases.

## 2. Core Design Principles

### A. Ephemeral Sessions × Durable Work Records
Sessions are disposable; verified facts, decisions, and state locks live on disk outside the target repository under `~/.codex/work/<repo-slug>/<task-id>/`:

- `state.json`: Deterministic state machine (`phase`, `cycle`, `head_sha`, `plan_approved`, `plan_hash`, `eval_rounds`, `total_eval_rounds`, `eval_in_progress`, `last_failure_class`, `recommended_next`, `stashes`, `dead_ends`).
- `research.md`: Hypotheses, empirical probe commands, raw outputs, `PROVED`/`FALSIFIED` conclusions, dead ends, and `## Cycle <N> Follow-up Research` sections when returning from `blocked`.
- `plan.md`: Two-layer specification locked by SHA-256 hash on human approval. When retreating from `blocked`, the failed plan is cold-archived to `plan.cycle-<N>.md` (excluded from default Plan re-entry reads to avoid anchoring bias) and `plan.md` is reset to a clean template.
- `evaluation.md`: Append-only two-layer record (`Human Judgment Brief` + `Evidence & Working Tree Snapshot`) of independent Evaluator verdicts, manual `block` entries, and `--stash` references.

Active task selection per repository is stored in `~/.codex/work/<repo-slug>/CURRENT`.

### B. Guides (Feedforward) + Sensors (Feedback)
- **Guides**: Thin `~/.codex/AGENTS.md` (universal invariants only; trivial tasks stay fast), explicit skills (`$rpi-research`, `$rpi-plan`, `$rpi-implement`), and custom subagent prompts (`explorer.toml`, `evaluator.toml`).
- **Sensors**: Deterministic Python scripts (`rpi_ctl.py`, `hook_pre_tool_use.py`, `hook_stop.py`) that enforce state transitions, hash integrity, clean-tree boundaries, and read-only evaluation without relying on LLM compliance.

### C. Two-Layer Plan for Intent & Cognitive Debt Reduction
`plan.md` enforces two mandatory sections (`## Layer 1` and `## Layer 2`):
- **Layer 1: Human Judgment Brief** — Written in plain, general software engineering terms without dropping substance: 3-sentence problem/goal, design decision, rejected alternatives & reasons, assumptions/constraints, non-goals & blast radius, and observable acceptance criteria.
- **Layer 2: Execution Spec** — Exact files, symbols, ordered steps, verification commands, and re-plan triggers for a cold Implement session and Evaluator.

### D. Two-Layer Read-Only Evaluator Enforcement (Codex CLI 0.115+ Constraint)
In Codex CLI 0.115+, custom agent `.toml` files inherit the parent session's sandbox and ignore per-agent `sandbox_mode` settings. To prevent the `evaluator` subagent from editing files while running inside an Implement session (`workspace-write`):

1. `rpi_ctl.py eval-begin` snapshots `git status --porcelain`, `git diff`, and `git diff --cached` as `pre_eval_tree_hash` and sets `eval_in_progress = true`.
2. While `eval_in_progress == true`, `hook_pre_tool_use.py` blocks any repository file mutation with `exit 2`.
3. `rpi_ctl.py eval-end` recomputes the working-tree hash and, if any repository file changed during evaluation, transitions immediately to `phase = "blocked"`, records the violation and working-tree snapshot in `evaluation.md` and `dead_ends`, and fails non-zero.

### E. Post-Evaluation Failure Recovery & Anti-Debt Controls
- **Failure Classification & Early Retreat**: `eval-end --verdict FAIL` accepts `--failure-class <impl_gap|plan_flaw|research_gap>`. Only `impl_gap` permits a 2nd fix round in the same Implement session (`max_eval_rounds = 2` per cycle). `plan_flaw`, `research_gap`, a 2nd `impl_gap` failure, or a Read-Only violation transitions directly to `blocked`.
- **Two-Layer `evaluation.md` & Clean Re-entry**: Every `blocked` transition logs a plain-terms `Human Judgment Brief` (broken assumption, dead end, recommended next phase, human decision needed) plus a `git diff --stat` / `git status --short` snapshot so humans never have to reverse-engineer failed diffs. Failed changes stay in the working tree for inspection while `blocked`, and returning via `rpi_ctl.py start-plan` or `start-research` enforces a clean tree (with `--stash` for non-destructive `git stash push -u` archiving).
- **Cycle Accounting & Cold Plan Archival**: Returning from `blocked` increments `cycle`, resets per-cycle `eval_rounds` to `0` (while tracking `total_eval_rounds`), cold-archives `plan.md` to `plan.cycle-<N>.md`, and resets `plan.md` to a blank template so the new Plan session drafts cleanly from `research.md`, `evaluation.md`, and `dead_ends` without anchoring bias.

## 3. State Machine

```mermaid
stateDiagram-v2
    [*] --> research_in_progress: rpi_ctl init
    research_in_progress --> research_done: rpi_ctl finish-research (clean git tree required)
    research_done --> plan_draft: rpi_ctl start-plan
    plan_draft --> plan_approved: rpi_ctl approve (Layer 1+2, plan_hash, head_sha)
    plan_approved --> implementing: rpi_ctl start-implement (hash + HEAD verified)
    implementing --> evaluating: rpi_ctl eval-begin (snapshot tree hash)
    evaluating --> done: rpi_ctl eval-end --verdict PASS (clears CURRENT)
    evaluating --> implementing: eval-end FAIL (impl_gap, round < 2)
    evaluating --> blocked: eval-end FAIL (round == 2 / plan_flaw / research_gap / read-only violation)
    implementing --> blocked: rpi_ctl block (re-plan trigger / broken assumption)
    blocked --> plan_draft: rpi_ctl start-plan [--stash] (cycle+1, eval_rounds=0, archive plan)
    blocked --> research_in_progress: rpi_ctl start-research [--stash] (cycle+1, eval_rounds=0, archive plan)
```

## 4. Hook Enforcement Matrix

| Event | When Active | Condition | Action |
| :--- | :--- | :--- | :--- |
| `PreToolUse` | Always | Catastrophic shell command (`rm -rf /`, `rm -rf ~`, `git push -f`, `git reset --hard` on `main`/`master`) | `exit 2` (block) |
| `PreToolUse` | Active RPI task | Repo mutation (including mutating `git` / `git stash` commands) while `eval_in_progress == true` | `exit 2` (block) |
| `PreToolUse` | Active RPI task | Repo mutation (including mutating `git` / `git stash` commands) while `phase == plan_draft` or `blocked` | `exit 2` (block) |
| `PreToolUse` | Active RPI task | Repo mutation while `phase == implementing` and `plan.md` unapproved or hash mismatch | `exit 2` (block) |
| `PreToolUse` | Any | Edits inside `$RPI_WORK_ROOT` (`~/.codex/work`) or `rpi_ctl.py` calls | `exit 0` (allow) |
| `Stop` | `phase == research_in_progress` | `git status --porcelain` non-empty (and `stop_hook_active` false) | `exit 2` (block) |
