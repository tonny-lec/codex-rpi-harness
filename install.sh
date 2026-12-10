#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
SOURCE_CODEX_DIR="$SCRIPT_DIR/codex"
CODEX_HOME="${CODEX_HOME:-$HOME/.codex}"
DRY_RUN=0

usage() {
  cat <<'EOF'
Usage: install.sh [--codex-home <dir>] [--dry-run]

Installs the codex-rpi-harness into your Codex CLI home directory (default: ~/.codex).
Existing AGENTS.md, hooks.json, and config.toml are backed up and merged non-destructively.
EOF
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --codex-home)
      if [[ $# -lt 2 ]]; then
        echo "ERROR: --codex-home requires a directory argument" >&2
        exit 1
      fi
      CODEX_HOME="$2"
      shift 2
      ;;
    --dry-run)
      DRY_RUN=1
      shift
      ;;
    -h|--help)
      usage
      exit 0
      ;;
    *)
      echo "ERROR: Unknown argument: $1" >&2
      usage >&2
      exit 1
      ;;
  esac
done

if [[ ! -d "$SOURCE_CODEX_DIR" ]]; then
  echo "ERROR: Missing source directory: $SOURCE_CODEX_DIR" >&2
  exit 1
fi

TIMESTAMP="$(date -u +%Y%m%dT%H%M%SZ)"

log() {
  if [[ "$DRY_RUN" -eq 1 ]]; then
    echo "[dry-run] $*"
  else
    echo "$*"
  fi
}

ensure_dir() {
  local dir="$1"
  if [[ "$DRY_RUN" -eq 1 ]]; then
    log "mkdir -p $dir"
  else
    mkdir -p "$dir"
  fi
}

copy_file() {
  local src="$1"
  local dst="$2"
  local mode="${3:-0644}"
  if [[ "$DRY_RUN" -eq 1 ]]; then
    log "install -m $mode $src -> $dst"
  else
    mkdir -p "$(dirname "$dst")"
    cp "$src" "$dst"
    chmod "$mode" "$dst"
  fi
}

log "Installing codex-rpi-harness into: $CODEX_HOME"

ensure_dir "$CODEX_HOME/scripts"
ensure_dir "$CODEX_HOME/agents"
ensure_dir "$CODEX_HOME/templates/rpi"
ensure_dir "$CODEX_HOME/skills"
ensure_dir "$CODEX_HOME/work"

# 1. Scripts
for script in rpi_ctl.py hook_pre_tool_use.py hook_stop.py; do
  copy_file "$SOURCE_CODEX_DIR/scripts/$script" "$CODEX_HOME/scripts/$script" 0755
done

# 2. Agents
for agent in explorer.toml evaluator.toml; do
  copy_file "$SOURCE_CODEX_DIR/agents/$agent" "$CODEX_HOME/agents/$agent" 0644
done

# 3. Templates
for tpl in research.md plan.md evaluation.md; do
  copy_file "$SOURCE_CODEX_DIR/templates/$tpl" "$CODEX_HOME/templates/rpi/$tpl" 0644
done

# 4. Skills
for skill in rpi-research rpi-plan rpi-implement; do
  ensure_dir "$CODEX_HOME/skills/$skill"
  copy_file "$SOURCE_CODEX_DIR/skills/$skill/SKILL.md" "$CODEX_HOME/skills/$skill/SKILL.md" 0644
done

# 5. Non-destructive merges for hooks.json, AGENTS.md, and config.toml via Python stdlib
python3 - "$SOURCE_CODEX_DIR" "$CODEX_HOME" "$DRY_RUN" "$TIMESTAMP" <<'PYEOF'
import json
import re
import shutil
import sys
from pathlib import Path

try:
    import tomllib  # Python 3.11+
except ImportError:  # pragma: no cover
    tomllib = None

src_dir = Path(sys.argv[1])
codex_home = Path(sys.argv[2]).expanduser().resolve()
dry_run = sys.argv[3] == "1"
timestamp = sys.argv[4]


def backup_file(path: Path) -> None:
    if path.exists() and not dry_run:
        bak = path.with_name(f"{path.name}.bak.{timestamp}")
        shutil.copy2(path, bak)
        print(f"Backed up {path} -> {bak}")


# --- A. Merge hooks.json ---
hooks_src_raw = (src_dir / "hooks.json").read_text(encoding="utf-8")
hooks_src_raw = hooks_src_raw.replace("$HOME/.codex/scripts", str(codex_home / "scripts"))
hooks_src = json.loads(hooks_src_raw)

hooks_dst = codex_home / "hooks.json"
if hooks_dst.is_file():
    existing_hooks = json.loads(hooks_dst.read_text(encoding="utf-8"))
else:
    existing_hooks = {}

if not isinstance(existing_hooks, dict):
    raise SystemExit(f"ERROR: Existing {hooks_dst} is not a JSON object.")

existing_map = existing_hooks.setdefault("hooks", {})
if not isinstance(existing_map, dict):
    raise SystemExit(f"ERROR: Existing {hooks_dst} 'hooks' field is not a JSON object.")


def rule_script_names(rule: dict) -> set[str]:
    names: set[str] = set()
    for item in rule.get("hooks", []):
        cmd = str(item.get("command", ""))
        for target in ("hook_pre_tool_use.py", "hook_stop.py"):
            if target in cmd:
                names.add(target)
    return names


for event_name, desired_rules in hooks_src.get("hooks", {}).items():
    current_rules = existing_map.setdefault(event_name, [])
    if not isinstance(current_rules, list):
        raise SystemExit(f"ERROR: Existing {hooks_dst} hooks.{event_name} is not a list.")
    for desired_rule in desired_rules:
        desired_names = rule_script_names(desired_rule)
        replaced = False
        for idx, cur in enumerate(current_rules):
            if isinstance(cur, dict) and rule_script_names(cur) & desired_names:
                current_rules[idx] = desired_rule
                replaced = True
                break
        if not replaced:
            current_rules.append(desired_rule)

rendered_hooks = json.dumps(existing_hooks, indent=2, ensure_ascii=False) + "\n"
current_hooks_raw = hooks_dst.read_text(encoding="utf-8") if hooks_dst.is_file() else ""
if rendered_hooks != current_hooks_raw:
    if dry_run:
        print(f"[dry-run] would update {hooks_dst}")
    else:
        if hooks_dst.exists():
            backup_file(hooks_dst)
        hooks_dst.write_text(rendered_hooks, encoding="utf-8")
        print(f"Updated {hooks_dst}")
else:
    print(f"Unchanged {hooks_dst}")


# --- B. Merge AGENTS.md with idempotent markers ---
START_MARKER = "<!-- codex-rpi-harness:start -->"
END_MARKER = "<!-- codex-rpi-harness:end -->"
agents_block = (
    f"{START_MARKER}\n"
    + (src_dir / "AGENTS.md").read_text(encoding="utf-8").strip()
    + f"\n{END_MARKER}\n"
)
agents_dst = codex_home / "AGENTS.md"
if agents_dst.is_file():
    existing_agents = agents_dst.read_text(encoding="utf-8")
    pattern = re.compile(
        re.escape(START_MARKER) + r".*?" + re.escape(END_MARKER) + r"\n?",
        re.DOTALL,
    )
    if pattern.search(existing_agents):
        new_agents = pattern.sub(agents_block, existing_agents, count=1)
    else:
        sep = "" if (not existing_agents or existing_agents.endswith("\n\n")) else ("\n" if existing_agents.endswith("\n") else "\n\n")
        new_agents = existing_agents + sep + agents_block
else:
    existing_agents = ""
    new_agents = agents_block

if new_agents != existing_agents:
    if dry_run:
        print(f"[dry-run] would update {agents_dst}")
    else:
        if agents_dst.exists():
            backup_file(agents_dst)
        agents_dst.write_text(new_agents, encoding="utf-8")
        print(f"Updated {agents_dst}")
else:
    print(f"Unchanged {agents_dst}")


# --- C. Safely check/update config.toml ---
work_root_str = str(codex_home / "work")
config_dst = codex_home / "config.toml"
snippet_raw = (src_dir / "config.snippet.toml").read_text(encoding="utf-8")
snippet_rendered = snippet_raw.replace("$HOME/.codex/work", work_root_str)

if not config_dst.is_file():
    if dry_run:
        print(f"[dry-run] would create {config_dst}")
    else:
        config_dst.write_text(snippet_rendered, encoding="utf-8")
        print(f"Created {config_dst}")
else:
    raw_cfg = config_dst.read_text(encoding="utf-8")
    parsed_cfg = tomllib.loads(raw_cfg) if tomllib is not None else {}

    features = parsed_cfg.get("features", {}) if isinstance(parsed_cfg, dict) else {}
    sbx_write = parsed_cfg.get("sandbox_workspace_write", {}) if isinstance(parsed_cfg, dict) else {}
    roots = sbx_write.get("writable_roots", []) if isinstance(sbx_write, dict) else []

    need_hooks = features.get("codex_hooks") is not True
    need_multi = features.get("multi_agent") is not True
    need_work_root = work_root_str not in roots

    # Fallback check when tomllib unavailable
    if tomllib is None:
        need_hooks = "codex_hooks = true" not in raw_cfg
        need_multi = "multi_agent = true" not in raw_cfg
        need_work_root = work_root_str not in raw_cfg

    if not (need_hooks or need_multi or need_work_root):
        print(f"Unchanged {config_dst} (required settings already present)")
    else:
        updated_cfg = raw_cfg
        manual_notes = []

        # Safely add missing [features] keys
        if need_hooks or need_multi:
            if re.search(r"^\[features\]\s*$", updated_cfg, re.MULTILINE):
                insert_lines = []
                if need_hooks and not re.search(r"^\s*codex_hooks\s*=", updated_cfg, re.MULTILINE):
                    insert_lines.append("codex_hooks = true")
                elif need_hooks:
                    manual_notes.append("Set `codex_hooks = true` under [features]")
                if need_multi and not re.search(r"^\s*multi_agent\s*=", updated_cfg, re.MULTILINE):
                    insert_lines.append("multi_agent = true")
                elif need_multi:
                    manual_notes.append("Set `multi_agent = true` under [features]")
                if insert_lines:
                    updated_cfg = re.sub(
                        r"(^\[features\]\s*$)",
                        r"\1\n" + "\n".join(insert_lines),
                        updated_cfg,
                        count=1,
                        flags=re.MULTILINE,
                    )
            else:
                add_block = "\n[features]\n"
                if need_hooks:
                    add_block += "codex_hooks = true\n"
                if need_multi:
                    add_block += "multi_agent = true\n"
                updated_cfg = updated_cfg.rstrip() + "\n" + add_block

        # Safely add missing writable_roots entry
        if need_work_root:
            if re.search(r"^\[sandbox_workspace_write\]\s*$", updated_cfg, re.MULTILINE):
                m_single_line = re.search(
                    r"^(\s*writable_roots\s*=\s*\[)([^\n\]]*)(\]\s*)$",
                    updated_cfg,
                    re.MULTILINE,
                )
                if m_single_line:
                    inner = m_single_line.group(2).strip()
                    new_item = json.dumps(work_root_str)
                    joined = f"{inner}, {new_item}" if inner else new_item
                    updated_cfg = (
                        updated_cfg[: m_single_line.start()]
                        + f"{m_single_line.group(1)}{joined}{m_single_line.group(3)}"
                        + updated_cfg[m_single_line.end() :]
                    )
                elif not re.search(r"^\s*writable_roots\s*=", updated_cfg, re.MULTILINE):
                    updated_cfg = re.sub(
                        r"(^\[sandbox_workspace_write\]\s*$)",
                        r'\1\nwritable_roots = [' + json.dumps(work_root_str) + "]",
                        updated_cfg,
                        count=1,
                        flags=re.MULTILINE,
                    )
                else:
                    manual_notes.append(f'Add "{work_root_str}" to [sandbox_workspace_write].writable_roots')
            else:
                updated_cfg = (
                    updated_cfg.rstrip()
                    + f'\n\n[sandbox_workspace_write]\nwritable_roots = ["{work_root_str}"]\n'
                )

        if updated_cfg != raw_cfg:
            if dry_run:
                print(f"[dry-run] would update {config_dst}")
            else:
                backup_file(config_dst)
                config_dst.write_text(updated_cfg, encoding="utf-8")
                print(f"Updated {config_dst}")

        if manual_notes:
            print("\nNOTE: Please review ~/.codex/config.toml manually for:", file=sys.stderr)
            for note in manual_notes:
                print(f"  - {note}", file=sys.stderr)
PYEOF

echo ""
echo "Installation complete."
echo "Next step: start Codex CLI and run '/hooks' once to trust the installed hooks."
