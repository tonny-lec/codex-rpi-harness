# アーキテクチャ: Codex RPI Harness

[English](architecture.md) | 日本語

`codex-rpi-harness` は、2025〜2026 年の **コンテキストエンジニアリング** と **ハーネスエンジニアリング** のベストプラクティスに基づき設計された、**Codex CLI** 向けのリポジトリ非依存・個人用ハーネスです。

## 1. 解消する課題

Research → Plan → Implement を単一の連続チャットスレッド内で完結させると、一定以上の規模・複雑さのタスクでは次の 3 つの失敗モードが重なり品質が劣化します：

1. **Context Rot（"Dumb Zone"）**: ファイル全文の読み込み結果、失敗した調査コマンドの出力、試行錯誤の中間推論がコンテキストに蓄積し、実装に入る前から注意力劣化や設計ドリフトを引き起こします。
2. **Intent Debt と Cognitive Debt**: 整って見える AI の計画書は受動的な「思考停止承認（Rubber-Stamping）」を招きます。なぜ代替案を却下したのか、どの前提条件が置かれているのか、何がスコープ外なのかが開発者の頭の中にも永続ドキュメントにも残りません。
3. **自己評価バイアス（Self-Leniency）と未検証の完了主張**: コードを書いたのと同じコンテキストで自己評価させると、LLM は抜け漏れを正当化したりエッジケース検証を省略しやすくなります。

## 2. コア設計原則

### A. Ephemeral Sessions × Durable Work Records
セッション自体は使い捨てとし、検証済みの事実・意思決定・承認ロックだけをリポジトリ外の `~/.codex/work/<repo-slug>/<task-id>/` に永続化します：

- `state.json`: 決定論的ステートマシン（`phase`, `head_sha`, `plan_approved`, `plan_hash`, `eval_rounds`, `eval_in_progress`, `dead_ends`）。
- `research.md`: 仮説、実証／反証コマンドと生出力、`PROVED`/`FALSIFIED` の結論、および行き止まり（Dead Ends）。
- `plan.md`: 人間承認時に SHA-256 ハッシュでロックされる二層構造の計画書。
- `evaluation.md`: 独立した Evaluator の判定結果を追記保存するログ。

リポジトリごとのアクティブタスクは `~/.codex/work/<repo-slug>/CURRENT` で管理します。

### B. Guides（事前誘導）＋ Sensors（事後フィードバック）
- **Guides（Feedforward）**: 薄い `~/.codex/AGENTS.md`（普遍不変条件のみ記載し、軽微タスクの速度を落とさない）、明示起動スキル（`$rpi-research`, `$rpi-plan`, `$rpi-implement`）、および役割特化サブエージェント（`explorer.toml`, `evaluator.toml`）。
- **Sensors（Feedback）**: LLM の自己規律に頼らず、状態遷移・ハッシュ整合性・クリーンツリー境界・Read-Only 検品を機械的に強制する Python スクリプト群（`rpi_ctl.py`, `hook_pre_tool_use.py`, `hook_stop.py`）。

### C. Intent / Cognitive Debt を抑える二層構造 `plan.md`
`plan.md` には `## Layer 1` と `## Layer 2` の両方を必須とします：
- **Layer 1: Human Judgment Brief（判断サマリ）** — 技術的本質を落とさずに一般的なソフトウェア工学用語のみで記述します（3 文の問題・ゴール、設計判断、却下した代替案と理由、前提・制約、非スコープと影響範囲、観察可能な完了条件）。
- **Layer 2: Execution Spec（実装仕様）** — まっさらな状態で起動される Implement セッションと Evaluator 向けに、正確なファイルパス・シンボル名・実装手順・検証コマンド・再計画トリガーを記述します。

### D. 二層による Read-Only Evaluator 強制（Codex CLI 0.115+ 制約への対応）
Codex CLI 0.115 以降では、カスタムエージェントの `.toml` 内に `sandbox_mode` を書いても無視され、サブエージェントは親セッションのサンドボックス権限を継承します。そのため、`workspace-write` な Implement セッションから起動する `evaluator` サブエージェントがファイル改変できないよう、2 段階で機械強制しています：

1. `rpi_ctl.py eval-begin` が `git status --porcelain`・`git diff`・`git diff --cached` のハッシュを `pre_eval_tree_hash` として記録し、`eval_in_progress = true` にします。
2. `eval_in_progress == true` の間、`hook_pre_tool_use.py` がリポジトリへのあらゆる書き込み・編集を `exit 2` でブロックします。
3. `rpi_ctl.py eval-end` が作業ツリーハッシュを再計算し、検品中にリポジトリファイルが 1 バイトでも変化していれば非ゼロで失敗させます。

## 3. 状態遷移

```mermaid
stateDiagram-v2
    [*] --> research_in_progress: rpi_ctl init
    research_in_progress --> research_done: rpi_ctl finish-research (clean git tree required)
    research_done --> plan_draft: rpi_ctl start-plan
    plan_draft --> plan_approved: rpi_ctl approve (Layer 1+2, plan_hash, head_sha)
    plan_approved --> implementing: rpi_ctl start-implement (hash + HEAD verified)
    implementing --> evaluating: rpi_ctl eval-begin (snapshot tree hash)
    evaluating --> done: rpi_ctl eval-end --verdict PASS (clears CURRENT)
    evaluating --> implementing: eval-end FAIL (round < 2)
    evaluating --> blocked: eval-end FAIL (round == 2)
    implementing --> blocked: rpi_ctl block (re-plan trigger / broken assumption)
    blocked --> plan_draft: rpi_ctl start-plan (new cold session)
```

## 4. フック強制マトリクス

| イベント | 発火条件 | 判定条件 | 動作 |
| :--- | :--- | :--- | :--- |
| `PreToolUse` | 常時 | 破壊的シェルコマンド（`rm -rf /`, `rm -rf ~`, `git push -f`, `main`/`master` への `git reset --hard`） | `exit 2`（ブロック） |
| `PreToolUse` | RPI タスク稼働中 | `eval_in_progress == true` 中のリポジトリ変更 | `exit 2`（ブロック） |
| `PreToolUse` | RPI タスク稼働中 | `phase == plan_draft` または `blocked` 中のリポジトリ変更 | `exit 2`（ブロック） |
| `PreToolUse` | RPI タスク稼働中 | `phase == implementing` 中で未承認または `plan.md` ハッシュ不一致時のリポジトリ変更 | `exit 2`（ブロック） |
| `PreToolUse` | 任意 | `$RPI_WORK_ROOT`（`~/.codex/work`）内の編集または `rpi_ctl.py` 呼び出し | `exit 0`（許可） |
| `Stop` | `phase == research_in_progress` | `git status --porcelain` が非空（かつ `stop_hook_active` が false） | `exit 2`（ブロック） |
