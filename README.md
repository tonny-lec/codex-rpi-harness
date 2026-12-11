# codex-rpi-harness

English | [日本語](README.ja.md)

Ephemeral-Session **RPI (Research → Plan → Implement)** personal harness for **Codex CLI**, combining Context Engineering and Harness Engineering:

- **Zero Context Rot**: Separate physical Codex sessions for Research, Plan, and Implement, bridged by durable work records outside your repo (`~/.codex/work/<repo-slug>/<task-id>/`).
- **Reduced Intent & Cognitive Debt**: Two-layer `plan.md` (plain-terms Judgment Brief + exact Execution Spec) with explicit rejected alternatives, assumptions, and SHA-256 approval lock.
- **Skeptical Independent Verification**: Fresh-context `evaluator` subagent under a Default-FAIL contract, mechanically kept read-only via `eval-begin`/`eval-end` tree hashing and `PreToolUse` hooks, with a 2-round retreat rule.
- **Zero Friction for Normal Tasks**: Thin `~/.codex/AGENTS.md` leaves everyday 1–2 step tasks fast; RPI activates only when you invoke `$rpi-research`, `$rpi-plan`, and `$rpi-implement`.

See [docs/architecture.md](docs/architecture.md) for the full design blueprint.

## Quickstart (Work PC Setup)

```bash
git clone https://github.com/tonny-lec/codex-rpi-harness.git
cd codex-rpi-harness
./install.sh
```

Then start `codex` and run `/hooks` once to trust the installed hooks (`hook_pre_tool_use.py` and `hook_stop.py`).

### Dry Run / Custom Codex Home

```bash
./install.sh --dry-run
./install.sh --codex-home /path/to/custom/.codex
```

`install.sh` is idempotent and non-destructive:
- Copies `scripts/`, `agents/`, `templates/rpi/`, and `skills/rpi-*` into `~/.codex/`.
- Merges `hooks.json` without overwriting your existing hooks (creates `.bak.<timestamp>` on change).
- Appends/updates a marked section in `AGENTS.md` (`<!-- codex-rpi-harness:start -->`).
- Ensures `codex_hooks = true`, `multi_agent = true`, and `[sandbox_workspace_write].writable_roots` includes `~/.codex/work` in `config.toml`.

## Daily 3-Session RPI Workflow

For small fixes or direct questions, just use Codex normally. For multi-file features, bug investigations, or refactors:

### Session 1 — Research (`$rpi-research`)
```text
$rpi-research <your task description>
```
- Initializes `~/.codex/work/<repo-slug>/<task-id>/` (`state.json`, `research.md`).
- Runs empirical prove/falsify probes and records raw results + dead ends.
- Reverts any temporary probe edits (enforced by `finish-research` and `Stop` hook).
- Close this session when done.

### Session 2 — Plan (`$rpi-plan`)
Open a **fresh** Codex session:
```text
$rpi-plan
```
- Reads `research.md`, surfaces up to 2–3 unresolved design trade-offs if needed.
- Writes Two-Layer `plan.md` (Layer 1 in plain general engineering terms; Layer 2 exact files/symbols/commands).
- Waits for your explicit approval, then locks `plan_hash` and `head_sha` in `state.json`.
- Close this session when done.

### Session 3 — Implement & Evaluate (`$rpi-implement`)
Open a **fresh** Codex session:
```text
$rpi-implement
```
- Verifies `plan_approved`, `plan_hash`, and `HEAD` match before editing any repo file.
- Implements Layer 2 steps and runs verification commands.
- Runs `eval-begin` → spawns fresh `evaluator` subagent → runs `eval-end`.
- Allows at most **2** fix rounds per cycle (only for `impl_gap`); on a `plan_flaw`, `research_gap`, 2nd `impl_gap` `FAIL`, Read-Only violation, or broken plan assumption, marks `phase = "blocked"`, writes a plain-terms Human Judgment Brief + working-tree snapshot to `evaluation.md`, and stops cleanly so you can re-enter `$rpi-plan` or `$rpi-research` in a fresh session (use `--stash` on `start-plan` / `start-research` to non-destructively stash failed changes and archive the old `plan.md` to `plan.cycle-<N>.md`).

## Troubleshooting

- **Inspect current task state**:
  ```bash
  python3 ~/.codex/scripts/rpi_ctl.py status
  ```
- **Return to Plan or Research from `blocked` with dirty changes**:
  Inspect `evaluation.md`, then either clean your working tree manually or let `rpi_ctl.py` non-destructively stash failed changes and start Cycle N+1:
  ```bash
  python3 ~/.codex/scripts/rpi_ctl.py start-plan --stash
  # or, if factual assumptions broke:
  python3 ~/.codex/scripts/rpi_ctl.py start-research --stash
  ```
- **Clear a stuck or abandoned `CURRENT` pointer** (history in `~/.codex/work/` is preserved):
  ```bash
  python3 ~/.codex/scripts/rpi_ctl.py clear
  ```
- **Hooks don't fire in Codex CLI**:
  Run `/hooks` inside Codex CLI to trust `~/.codex/hooks.json`, and verify `[features]` in `~/.codex/config.toml` has `codex_hooks = true` and `multi_agent = true`.
- **HEAD moved intentionally between Plan approval and Implement**:
  Re-run `$rpi-plan` if scope changed, or explicitly allow drift via:
  ```bash
  python3 ~/.codex/scripts/rpi_ctl.py start-implement --allow-head-drift
  ```

## Running Harness Tests

```bash
python3 -m unittest discover -s tests -v
```

## Uninstall

1. Remove `~/.codex/scripts/{rpi_ctl,hook_pre_tool_use,hook_stop}.py`, `~/.codex/agents/{explorer,evaluator}.toml`, `~/.codex/templates/rpi/`, and `~/.codex/skills/rpi-*`.
2. Remove the `codex-rpi-harness` entries from `~/.codex/hooks.json` and the `<!-- codex-rpi-harness:start --> ... <!-- codex-rpi-harness:end -->` block from `~/.codex/AGENTS.md`.
3. Optionally delete `~/.codex/work/` if you no longer need saved task records.
