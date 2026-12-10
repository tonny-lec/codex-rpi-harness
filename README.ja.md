# codex-rpi-harness

[English](README.md) | 日本語

**Codex CLI** 向けの、コンテキストエンジニアリングとハーネスエンジニアリングを組み合わせた Ephemeral-Session（セッション使い捨て）型 **RPI（Research → Plan → Implement）** 個人ハーネスです。

- **Context Rot ゼロ**: Research・Plan・Implement を物理的に別々の Codex セッションへ分離し、検証済みの状態と決定だけをリポジトリ外（`~/.codex/work/<repo-slug>/<task-id>/`）の Durable Work Records で引き継ぎます。
- **Intent Debt / Cognitive Debt の削減**: 二層構造の `plan.md`（一般的な技術用語による判断サマリ＋正確な実装仕様）により、却下した代替案・前提条件・影響範囲を明文化し、SHA-256 承認ハッシュでロックします。
- **懐疑的な独立検証**: 試行錯誤の履歴を持たない Fresh Context の `evaluator` サブエージェントが Default-FAIL 契約で検品します。`eval-begin`/`eval-end` の作業ツリーハッシュ検証と `PreToolUse` フックによって機械的に Read-Only を強制し、最大 2 ラウンドの撤退ルールを備えています。
- **通常タスクは摩擦ゼロ**: 薄い `~/.codex/AGENTS.md` により日常の 1〜2 ステップ作業はそのまま高速に実行でき、`$rpi-research` / `$rpi-plan` / `$rpi-implement` を呼んだときだけ RPI ハーネスが有効になります。

設計の全体像は [docs/architecture.ja.md](docs/architecture.ja.md) を参照してください。

## クイックスタート（実務 PC への導入）

```bash
git clone https://github.com/tonny-lec/codex-rpi-harness.git
cd codex-rpi-harness
./install.sh
```

導入後、`codex` を起動して `/hooks` を 1 度実行し、インストールされたフック（`hook_pre_tool_use.py` と `hook_stop.py`）を Trust 承認してください。

### ドライラン / カスタム Codex Home 指定

```bash
./install.sh --dry-run
./install.sh --codex-home /path/to/custom/.codex
```

`install.sh` はべき等かつ非破壊で動作します：
- `scripts/`、`agents/`、`templates/rpi/`、`skills/rpi-*` を `~/.codex/` 配下へコピーします。
- 既存の `hooks.json` を上書きせずマージします（変更時は `.bak.<timestamp>` を作成）。
- `AGENTS.md` にはマーカー区間（`<!-- codex-rpi-harness:start -->`）として追記・更新します。
- `config.toml` に `codex_hooks = true`、`multi_agent = true`、および `[sandbox_workspace_write].writable_roots` への `~/.codex/work` 追加が行われていることを確認・反映します。

## 日常の 3 セッション RPI ワークフロー

軽微な修正や単発の質問は、通常どおり Codex をそのまま使います。複数ファイルにまたがる機能実装、不具合調査、リファクタリングでは以下の 3 セッションで進めます：

### Session 1 — Research (`$rpi-research`)
```text
$rpi-research <依頼内容>
```
- `~/.codex/work/<repo-slug>/<task-id>/`（`state.json`, `research.md`）を初期化します。
- 仮説に対する実証・反証コマンドを実行し、生出力と行き止まり（Dead Ends）を記録します。
- 一時的な検証用変更をすべて元に戻します（`finish-research` および `Stop` フックが作業ツリーの無変更を機械検査します）。
- 完了したらこのセッションを閉じます。

### Session 2 — Plan (`$rpi-plan`)
**新しい（まっさらな）** Codex セッションを開いて実行します：
```text
$rpi-plan
```
- `research.md` を読み込み、未解決の設計トレードオフがあれば最大 2〜3 点まで先に確認します。
- 二層構造の `plan.md`（Layer 1：一般的な技術用語のみの判断サマリ、Layer 2：正確なファイル・シンボル・コマンド）を作成します。
- 人間の明示的な承認を待ってから、`state.json` に `plan_hash` と `head_sha` をロックします。
- 完了したらこのセッションを閉じます。

### Session 3 — Implement & Evaluate (`$rpi-implement`)
**新しい（まっさらな）** Codex セッションを開いて実行します：
```text
$rpi-implement
```
- リポジトリ編集前に `plan_approved`、`plan_hash`、`HEAD` の一致を機械検証します。
- Layer 2 の手順に沿って実装し、検証コマンドを実行します。
- `eval-begin` → Fresh Context の `evaluator` サブエージェント起動 → `eval-end` を実行します。
- 修正ラウンドは 1 サイクルにつき最大 **2 回**までです（`impl_gap` のみ）。`plan_flaw`・`research_gap`・2 回目の `impl_gap` `FAIL`・Read-Only 違反・計画前提の崩壊時は、`evaluation.md` へ平易な判断サマリとツリー差分スナップショットを記録して `phase = "blocked"` に遷移し停止します（セッションを破棄し、新しいセッションで `$rpi-plan` または `$rpi-research` から再突入します。復帰時は `--stash` で失敗差分を非破壊退避し、旧計画を `plan.cycle-<N>.md` へ退避・リセットできます）。

## トラブルシューティング

- **現在のタスク状態を確認する**:
  ```bash
  python3 ~/.codex/scripts/rpi_ctl.py status
  ```
- **`blocked` 状態から未コミット差分を残したまま Plan / Research へ戻る**:
  `evaluation.md` を確認後、手動でツリーをクリーンにするか、`--stash` で非破壊退避しつつ次サイクルへ復帰します：
  ```bash
  python3 ~/.codex/scripts/rpi_ctl.py start-plan --stash
  # 調査前提が崩れた場合:
  python3 ~/.codex/scripts/rpi_ctl.py start-research --stash
  ```
- **中断・放棄した `CURRENT` ポインタを解除する**（`~/.codex/work/` 配下の履歴自体は残ります）:
  ```bash
  python3 ~/.codex/scripts/rpi_ctl.py clear
  ```
- **Codex CLI 上でフックが発火しない**:
  Codex CLI 内で `/hooks` を実行して `~/.codex/hooks.json` を Trust 承認し、`~/.codex/config.toml` の `[features]` に `codex_hooks = true` と `multi_agent = true` が入っていることを確認してください。
- **Plan 承認後に意図的に `HEAD` を進めた場合**:
  スコープが変わっていれば `$rpi-plan` をやり直し、変更が意図通りで差し支えない場合のみ以下で許可します：
  ```bash
  python3 ~/.codex/scripts/rpi_ctl.py start-implement --allow-head-drift
  ```

## ハーネスのテスト実行

```bash
python3 -m unittest discover -s tests -v
```

## アンインストール

1. `~/.codex/scripts/{rpi_ctl,hook_pre_tool_use,hook_stop}.py`、`~/.codex/agents/{explorer,evaluator}.toml`、`~/.codex/templates/rpi/`、`~/.codex/skills/rpi-*` を削除します。
2. `~/.codex/hooks.json` から `codex-rpi-harness` のエントリを削除し、`~/.codex/AGENTS.md` から `<!-- codex-rpi-harness:start --> ... <!-- codex-rpi-harness:end -->` の区間を削除します。
3. 保存された作業記録が不要であれば `~/.codex/work/` を削除します。
