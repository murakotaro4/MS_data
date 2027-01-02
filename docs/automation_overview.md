# 自動化・検証フロー全体マップ

本リポジトリで稼働している自動化（GitHub Actions・Claude Code 定期ルーティン・GitHub Codex）と、品質検証基盤の全体像をまとめた俯瞰マップです。  
作業規約とレビュー条件は [AGENTS.md](../AGENTS.md)、取得・抽出の仕様は[取得・抽出仕様](scraping.md)、各ワークフローの実行条件・例外と復旧手順は[運用詳細](#運用詳細)を参照してください。

---

## 1. 実行主体の役割分担

| 主体 | 担当範囲 | 備考 |
|---|---|---|
| **GitHub Actions**（全 8 ワークフロー） | 日次データ取得・検証・PR 作成・CI 実行・自動マージ・Release 保存・メール通知・障害監視・定期整理 | すべてのマージは `github.token` で実行 |
| **Claude Code 定期ルーティン** | 改善 PR（`claude/*`）の作成と Codex 指摘への修正対応 | マージと手動再判定は行わない |
| **GitHub Codex**（`chatgpt-codex-connector[bot]`） | PR の自動コードレビュー／取得元抜粋の照合 | スケジューラーやマージは担当しない |

---

## 2. 全体フロー

### A. 日次データ更新フロー（`data/auto-update-*`）

```mermaid
flowchart LR
    A["data_update.yml<br/>毎日 18:00 JST"] -->|差分あり: PR 作成| B["ci.yml + GitHub Codex<br/>抜粋照合・CI 検証"]
    A -->|差分なし| N0["差分なしメール通知"]
    B --> C["auto_review_merge.yml<br/>review-and-merge ジョブ"]
    C -->|必要時: CI 自動承認| C
    C -->|CI 成功 & 指摘 0 件| D["自動マージ"]
    C -->|停止時| E["本人へ停止メール通知"]
    E -->|翌朝 09:00 JST| F["auto_review_merge.yml<br/>resume ジョブで回収"]
    F -->|回収成功| D
    D --> G["post_merge_notify.yml<br/>Release 保存 & 更新メール"]
```

### B. 改善 PR 自動マージフロー（`claude/*`）

```mermaid
flowchart LR
    A["Claude 定期ルーティン<br/>PR 作成・指摘修正"] --> B["ci.yml + GitHub Codex<br/>並行チェック"]
    B -->|コメント作成/編集 または CI 完了| C["daily_improve_merge.yml"]
    E["手動再判定<br/>main で PR 番号を指定"] --> C
    C -->|CI 成功 & 指摘 0 件| D["自動マージ"]
```

---

## 3. GitHub Actions ワークフロー一覧（全 8 本）

| ワークフロー | ファイル | 主なトリガー / 実行時刻（JST） | 役割 |
|---|---|---|---|
| **data update** | `.github/workflows/data_update.yml` | 毎日 18:00（日曜は月1全量／週次再検証）、手動 | atwiki 取得・正規化・監査・更新 PR 作成 |
| **ci** | `.github/workflows/ci.yml` | `push(main)` / `pull_request` | lint・テスト・カバレッジ・スキーマ/契約検証・actionlint |
| **auto review merge** | `.github/workflows/auto_review_merge.yml` | `data update` 完了後（`review-and-merge`）、毎日 09:00 / 手動（`resume`） | データ更新 PR の Codex レビュー待ち・CI 自動承認・自動マージ・翌朝回収 |
| **post merge notify** | `.github/workflows/post_merge_notify.yml` | PR `closed`（マージ時）、手動 | Release アセット作成・更新反映メール送信 |
| **daily improve merge** | `.github/workflows/daily_improve_merge.yml` | Codex コメント作成/編集、`ci` 完了、PR 番号を指定した手動実行 | `claude/*` 改善 PR のゲート判定・自動マージ |
| **cleanup auto update prs** | `.github/workflows/cleanup_auto_update_prs.yml` | 毎日 20:30、手動 | 期限超過の未マージ自動更新 PR を close・ブランチ削除 |
| **reports prune** | `.github/workflows/reports_prune.yml` | 毎月 1 日 18:00、手動 | 期限切れレポート削除 PR の作成（手動マージ対象） |
| **notify failure** | `.github/workflows/notify_failure.yml` | 主要 5 ワークフローの失敗完了時 | 失敗メール通知・`pipeline-failure` Issue 起票 |

### 関連フォルダの役割分担

| フォルダ | 役割 | 主なモジュール |
|---|---|---|
| `ms_data/reporting/` | 差分・品質・抜粋レポートの生成と整理 | `report_msdata_diff` / `build_atwiki_quality_report` / `build_source_excerpt` / `prune_reports` |
| `ms_data/notify/` | 更新・停止通知の本文・HTML・件名生成と送信 | `build_update_mail_body` / `update_mail_*` / `review_stop` / `notice_html` / `subjects` / `send_gmail` / `templates/` |
| `ms_data/gh/` | PR・Issue・Release 等の GitHub 連携共通部品と単独ワークフロー入口 | `gh_json` / `pr_payload` / `outputs` / `issue_upsert` / `repo_labels` / `post_merge_assets` / `cleanup_auto_update_prs` / `notify_failure` / `notify_override_due` |
| `ms_data/gh/review/` | 自動レビュー待ち・CI 自動承認・自動マージ | `auto_review_*` / `auto_ci_approval` / `daily_improve_merge` / `pr_merge` / `review_threads` / `argtypes` |

---

## 4. 品質検証・不変条件テストの構成

`uv run python -m ms_data.tasks ci` で以下を一括検証します。

- **フォーマット・リンタ検証**: `format-check`（`black --check .`）・`lint`（`ruff check .`）
- **スキーマ・契約検証**: `msData.json`（厳格検証）、`data/custom_parts.json`、`data/weapons.json`、`official_overrides`、レポート契約、スナップショット復元検証
- **不変条件（プロパティベース）テスト（`Hypothesis`）**:
  - `tests/test_invariants_text_and_names.py`: MS 名・記号正規化の冪等性・可逆性・否定優先
  - `tests/test_invariants_review_and_approval.py`: レビューゲート・CI 承認の安全性・非 Codex 無影響性
  - `tests/test_invariants_rollbacks_and_overrides.py`: 公式オーバーライドの冪等性・非破壊性・巻き戻り保護の健全性
  - `tests/test_invariants_diff_model.py`: 差分サマリ・詳細・`fullst` 比較の保存則と整合性
  - `tests/test_invariants_weapons_update.py`: 兵装一覧の差し替え更新
  - `tests/test_invariants_environment_speed.py`: 環境別の通常スピードの対応付け
- **状態遷移モデルのステートフル検証（`RuleBasedStateMachine`）**:
  - `tests/test_invariants_merge_state_machine.py`: 自動レビュー〜CI 承認〜マージのランダム遷移で、未通過マージ禁止・非信頼 PR 承認禁止・二重マージ禁止・正当経路の到達性を検証
  - `tests/test_invariants_parse_failure_streak.py`: 詳細ページの解析失敗の連続判定（`repeated_parse_failure`）について、実行をまたぐ付与・リセット・対象外 URL の記録維持を検証
- **ユニット・回帰・ワークフロー契約テスト**: `tests/test_*.py`（カバレッジ下限は `pyproject.toml` で管理）

## 運用詳細

### 日次更新とマージ対象

- 定期実行: `data update` は毎日 18:00 JST に実行（cron は月〜土 `0 9 * * 1-6` と日曜 `0 9 * * 0` の2本）で実行し、差分があれば `data/auto-update-YYYYMMDD` の PR を作成します。日曜は第1日曜（JST）のみ真の全量取得（`FORCE_FULL=1`+`FORCE=1`）、それ以外の日曜は週次再検証（`REVALIDATE=1`: 更新があったページのみ再取得）で atwiki への負荷を抑えます（判定は Prepare ステップの `UPDATE_MODE`）。`workflow_dispatch` の `mode` 入力（auto/full/revalidate）で手動指定も可能。注意: 第1日曜判定は実行時の日付に基づくため、失敗した第1日曜の run を後日 re-run すると revalidate になります。その場合は `mode=full` の手動 dispatch で全量を補完してください（補完しなくても `STALE_DETAIL_DAYS` 超過後に平日更新が順次取り直す自己修復はあります）。
- 自動レビュー/マージ: `auto review merge` は `data update` 成功後の `workflow_run` で起動する。Codex 側 Automatic reviews を優先し、ファイル指摘が 0 件なら自動マージする。attempt 1 から `@codex review` を投稿する（初回は review マーカー、リトライは retry マーカー）。投稿名義は Secret `CODEX_TRIGGER_PAT`（fine-grained: Issues read/write・Pull requests read/write・Metadata read）があれば PAT（人間）名義、なければ bot（github-actions）名義（2026-07-20〜27 の Codex 側 bot 名義拒絶が解消したことを確認済み。再発時は停止メール→手動 `@codex review` → resume 回収で運用）。merge は常に `github.token`（PAT は使わない）。merge 直前に HEAD SHA を再確認し、不一致ならスキップする。共通 merge 経路で同一 HEAD・ブランチの最新 pull_request `ci.yml` run の completed/success を必須とする（auto review / resume 共通）。HEAD・event で絞り込んだ一覧が空のときは、絞り込みなしの最新 100 件から同じ HEAD・pull_request の run を探し、同じ検証（HEAD・ブランチ・workflow 一致、最新 run の状態、承認待ちなら自動承認）を適用する（実行承認待ち `action_required` の run が絞り込み付き一覧にだけ出ず、`ci_not_found` で停止したため。2026-11-17、PR #410 / Issue #411。`daily improve merge` も同じ経路）。未検出・未完了・失敗・対象不一致・API取得異常は停止し、停止理由を Step Summary に記録する。data-only PR の checks スキップは workflow 全体の成功で判定する。
- 対象PRの解決: `data/auto-update-YYYYMMDD`（workflow_run.created_at の JST 日付）を優先し、無ければ open な最新 `data/auto-update-*` にフォールバック。 PR payload のアクセサ（head/base ref・sha、REST/GraphQL 両キー対応）と `source_run_id:N` マーカー解釈は `ms_data/gh/pr_payload.py` に集約（auto_review / cleanup / post_merge で共用）。
- dry-run: `data update` の `workflow_dispatch` で `dry_run=true` を指定すると、取得・監査・artifact 作成まで実行し PR 作成と通知は行いません。

### 整理と保持期間

- 古いPR整理: `cleanup auto update prs` が毎日 20:30 JST に実行され、`keep_days` 超過の open PR を close（head ブランチも削除）。
- レポート整理: `reports prune` が毎月1日 18:00 JST に実行され、`reports_manifest.json` の `prune`（max_age_days / keep_min）に基づき期限切れレポートの削除 PR を作成します。この PR は自動マージ対象外のため人間がレビューしてマージします。
  - ファイル名の日付は実在する8桁ASCIIの `YYYYMMDD` だけを整理対象とし、無効な日付のファイルは保持して `keep_min` の対象数にも含めない。無効名による整理全体の停止を防ぐ。影響範囲はレポート名の選別のみで、`--today` の不正入力は引き続きエラーにする。無効名・有効名の混在、閏日、dry-run / --apply をfixtureで検証する（Issue #357）。

### PR ラベルとレポート契約

- PRラベル: 自動更新 PR には `data-update` / `rollback-guard` / `official-overrides` / `atwiki-quality` を付与。ラベル名・説明・色の SSOT は `ms_data/gh/repo_labels.py`（`uv run python -m ms_data.gh.repo_labels <names...>` で冪等作成、Issue 通知モジュールも同定義を参照）。
- reports 運用SSOT: 命名規約・分類・保持方針は `reports_manifest.json` が正。契約検証は `uv run python -m ms_data.validation.validate_report_contract`、生成物検証は `uv run python -m ms_data.tasks validate-generated-reports`。
- 手動更新レポート: 手動でデータ更新した場合は `reports/YYYY/MM/msdata_update_YYYYMMDD.md` を `reports/msdata_update_template.md` に沿って作成（新規追加機体は主要パラメータを網羅、既存更新は変更前後の値を明記）。

### Codex レビューの依頼と完了判定

- 依頼の流れ: 対象 PR か確認 → 最新 HEAD に Codex レビューが実行中（👀）または完了済みでないか確認 → どちらもない場合に `@codex review` を投稿 → 指摘に対応 → 新 HEAD のレビュー結果と必要 CI を確認 → 承認された範囲でマージ。
- レビュー対象の HEAD は、Review Summary の Commit 列か受領コメントの `Reviewed commit` が現 HEAD と一致するかで判断する。インライン指摘の `commit_id` は push 後に新 HEAD へ付け替えられるため（[持ち越し指摘](#レビュー停止と翌朝の再開)）、`original_commit_id` が旧 HEAD の未解決指摘があっても、現 HEAD のレビュー完了とはみなさない。
- Codex のサマリーだけが届いた場合、自動判定では [構造化データ](#レビュー停止と翌朝の再開) で現 HEAD の完全な SHA とコードレビュー完了・指摘なしを確認する。見出しやリアクションだけではマージしない。未解決の有効な指摘と同一 HEAD の CI は別に確認する。
- 必要なレビューは回数を制限しない（新 HEAD への再依頼、無応答・失敗時の再依頼を含む）。ただし、同じ HEAD でレビューが実行中のときと、すでに完了していて変更がないときは依頼を重ねない。Draft→Ready の往復、空コミット、workflow 再実行をレビュー再起動の目的で使わない。
- 無応答時は実行中・完了・失敗の表示を確認してから再依頼し、PR に理由を残す。失敗・利用量不足で進められない場合は停止して本人に伝え、レビューや CI を省略してマージしない。
- 対象は本リポジトリで本人が依頼・承認した PR に限る。Codex 側の対象リポジトリ・Review trigger・利用量の設定は Codex の設定画面で管理し、AGENTS.md や本書の文言をアクセス制御とみなさない。
- データ自動更新 PR（`data/auto-update-*`）は[auto review / resume の手順](#レビュー停止と翌朝の再開)（対象選定・マーカーによる投稿抑止・既定 3 試行）をそのまま使う。コード変更が混ざった PR はデータ更新扱いにしない。

### レビュー停止と翌朝の再開

- Codex の完了サマリー（#460）: `daily improve merge` と `auto review merge`（再開を含む）は、Codex が投稿した `codex-pull-request-review-summary` の直後にある `codex-review-state:v1` の JSON を読む。`code_review` の `commit_sha` が現 HEAD の完全な SHA と一致し、`status` が `completed`、`has_any_findings` と `has_unresolved_findings` がともに `false` の場合だけ、サマリーを指摘なしの完了通知として数える。表示文・セキュリティレビュー欄・壊れた JSON では完了と判定しない。
  - 同じサマリーを編集して結果を更新するため、サマリーには `updated_at`（省略時は作成時刻）、従来の受領コメントには作成時刻を使う。いずれも `resolve_review_since` で求めた基準時刻以降に限る。
  - #459 の実コメントで、修正前の `codex_no_response` と修正後の完了判定を再現した。旧 HEAD・基準時刻前の結果は採用せず、現 HEAD の未解決指摘や CI 失敗時はマージしないことをテストで確認した。
- 失敗時の挙動: findings / no_response / disconnected で停止した場合は自動マージせず PR を残し、`GMAIL_ADDRESS` 宛（本人のみ）に停止メールを送信して手動対応。
- 翌朝レスキュー: `auto review merge` 内の `resume` ジョブが毎朝 09:00 JST（cron `0 0 * * *`）と `workflow_dispatch` で起動し、停止 PR を自動回収する（手動 `@codex review` 後のマージ回収を含む）。回収対象の停止理由は `codex_no_response` / `codex_disconnected` / `ci_approval_timeout`。`ci_approval_timeout`（CI 承認後の完了待ちだけで停止）は merge ステップが停止マーカーを投稿し、resume が最新 HEAD CI の成功を共通 merge 経路で再確認してからマージする。`review-and-merge` ジョブと同一 concurrency group（`msdata-auto-review-merge`）を共有。
- 持ち越し指摘: GitHub は行が変わらない未解決レビューコメントの `commit_id` を新しい HEAD へ付け替える（`original_commit_id` は投稿時のまま）。旧 HEAD から持ち越された未解決指摘だけでは即停止せず、現 HEAD の Codex 結果を待つ。現 HEAD で終端シグナル（no-issue 受領コメント等）が出れば持ち越し指摘は無視し、出ないまま打ち切られた場合は従来どおり findings で停止する（`ms_data/gh/review/auto_review_gate.py`、PR #339 の 2026-10-20 停止が実例）。
- Codexレビュー待ち: 既定 3 回まで試行。調整は repository variables の `CODEX_REVIEW_MAX_ATTEMPTS` / `CODEX_REVIEW_ATTEMPT_TIMEOUT_SECONDS` / `CODEX_REVIEW_POLL_SECONDS` / `CODEX_REVIEW_SETTLE_SECONDS`。

### 通知と機密情報

- 通知メールは 80 KiB を超えると確定した本文候補の装飾を省く。表やカードの固定タグだけで上限を超える場合は解析も省く。文字参照で長くなった候補は整形後のサイズを確認する。採用候補には従来どおり装飾を付けてから上限を検査する。監査の対象・対応・省略件数、本文の選択順、テキスト版は変えない。`uv run pytest tests/test_update_mail_size.py` で大量の保留や文字参照を含む候補を確認する。

- 通知: マージ後に `post merge notify` が Release アセット作成とメール送信を行います。本文は `reports/YYYY/MM/diff_msdata_YYYYMMDD.md` から生成。`msData.json` は添付せず、同じ Release のアセットにアップロードして本文のリンク（`build_update_mail_body --msdata-url`）で渡す。差分ゼロの定期実行時は `data update` から「差分なし」報告メールを送信。idempotency キーは `source_run_id + head_ref`。なお、`post merge notify` は指定された `merge_commit_sha` を checkout して実行するため、モジュール再配置より前のコミットを指定した手動再実行（`workflow_dispatch`）は新しいモジュール名（`ms_data.notify.build_update_mail_body`）を見つけられず失敗する（旧パスの互換コードは置かない）。
- 通知メールの件名: 全通知を `【状態】msData 種類 日付やPR番号（要点）` に統一する（状態は `要対応` / `変更あり` / `変更なし` / `失敗`、カッコは全角）。日次・部分保留・更新反映は `build_update_mail_body --subject-out` が本文と同じ対応要否判定から件名を作り、`send_gmail --subject-file` で送る。共通形式は `ms_data/notify/subjects.py`（Issue #350）。自動マージ停止・パイプライン失敗の通知は `ms_data/notify/notice_html.py` で日次と同じ見た目の HTML カードとテキスト版を同じ表示モデルから作り、Codex 指摘は優先度・要点・ファイル:行・指摘コメントへのリンクのみを出す（本文の GitHub 記法は出さない。`notify failure` は依存未導入の python3 で動くため、`notice_html.py` は標準ライブラリだけで HTML を組み立てる。Issue #351）。日次メールの技術情報は平常時「取得の概要」1行にまとめ、一覧の更新経過時間読み取り率が `detect-changed` の実際のしきい値（`MIN_AGE_COVERAGE`、既定 0.95）未満のときは、上部の要確認カードと【要対応】件名で知らせる。しきい値と読み取り率は検出サマリの出力として変更なし・部分保留メールへ、atwiki品質レポートの `index` 経由で更新反映メールへ渡す。期限到達・補正維持がない日は「補正値の維持と期限」を出さない（Issue #352）。msData.json は 2026-10-24 に添付をやめ、Release アセットへのリンクに切り替えた（宛先確認済み）。
- 同じ詳細ページで取得後の解析失敗が 2 回以上続くと、品質レポートは今回の候補のうち該当する機体名を `detail_fetch.repeated_parse_failures` にまとめ、`repeated_parse_failure` 警告を出す。差分なし・部分保留・更新反映のメールは【要対応】になり、テキスト版と HTML 版の「要確認の対象と次の対応」に機体名と確認箇所を表示する。更新の可否には影響しない。
  - 取得に成功して抽出が 0 件のときは取得成功として数える。解析例外は従来どおり失敗件数（`failed_url_count`）に含め、その内数を `parse_exception_count` に記録する。解析例外を含む場合、メールでは「詳細ページの処理失敗」として解析エラーの件数を併記する。
- メール秘匿運用（重要）: `GMAIL_ADDRESS` / `GMAIL_APP_PASSWORD` / `GMAIL_TO` / `CODEX_TRIGGER_PAT` は必ず GitHub **Secrets** 経由で渡します（public リポジトリではログが公開されるため、`vars.` への変更や `echo` でのデバッグ出力は禁止。Secrets はログで自動マスクされます）。`GMAIL_TO` はカンマ区切りで複数宛先可。値の参照は不可のため変更時は最終文字列で上書き。自動レビュー停止メールは宛先を `GMAIL_ADDRESS`（本人のみ）に固定する。

### 来歴と巻き戻り検出

- 生成元追跡: 実行ごとに `reports/YYYY/MM/provenance_YYYYMMDD.json`（index/details/html のハッシュ・件数・source_run_id）を生成。
- 巻き戻り対策: `reports/YYYY/MM/rollback_guard_YYYYMMDD.md` と `reports/YYYY/MM/official_overrides_audit_YYYYMMDD.md` を生成。protected rollback は自動更新を失敗させます。
- 取得元スロット異常: `source_slot_audit_YYYYMMDD.md` と `SOURCE_SLOT_AUDIT_OUT` に原値・比較・処置を保存。限定LV検査の未承認異常は対象機体＋LV全体だけ更新保留し、正常候補は既存ゲートで継続。正常な前値がない既存レコードは `previous_unverified_retained` と明示し推測修正・削除しない。schema/意味エラー・従来protected rollbackは隔離で隠さない。本人通知は `GMAIL_ADDRESS` のみ、dry-runは送信しない。検査範囲・補正の適用期限は [README.md](../README.md) と [data/README.md](../data/README.md) を参照。
- 取得元抜粋（レビュー照合用）: atwiki は Cloudflare のチャレンジ（403）を返すため、Codex やクラウドのエージェントからは wiki を直接閲覧できない（Actions からの取得は成功する）。そのため `data update` は `ms_data.reporting.build_source_excerpt` で、変更・追加項目ごとに Actions が取得した `cache/html` の該当行（行見出し原文・LV別セル）、取得時刻・HTTP・wiki_url を `reports/YYYY/MM/source_excerpt_YYYYMMDD.md` に保存し、PR 本文にも上限20件で載せる。照合の `不一致` は公式調整オーバーライド・LV単位保留・前LV補完などの後処理の可能性を示し、直ちに誤りではない。

### アーカイブと復元

- 生データアーカイブ: 実行ごとに `raw_snapshot_*.tar.xz` を artifact（90日）へ、マージ後に Release tag `raw-snapshot-YYYYMMDD-run-<run_id>` へ恒久保存。
- 復元手順: 対象コミットの provenance から `release.tag` を取得し、`uv run python -m ms_data.tasks restore-snapshot SNAPSHOT=... OUT_DIR=restore_tmp` で `cache/` と `reports/` を再構成（ファイルが HEAD から prune 済みでも `git log -- <path>` + `git show` で provenance 自体を辿れます）。復元CI: `verify-snapshot-restore`。

### 公式補正の期限

- official_overrides 期限管理: 各 entry に `review_after` / `remove_after` を設定。期限到達時は `data update` が Step Summary に件数を出し、protected rollback 0 件なら Issue `official_overrides 期限確認` を作成/追記（`ms_data/gh/notify_override_due.py`）。直前の通知と `review_due` / `remove_due` および監査出力 `due_fingerprint`（期限対象・補正値・期限設定の SHA256）がすべて同じなら skipped にして日次の同文コメントを抑止。件数が同じでも対象や設定の変更時は通知する。本文末尾の `<!-- override-due ... fingerprint=... -->` マーカーで追跡し、識別子のない旧通知には一度追記して比較基準を確立する。識別子未指定の呼出しでは抑止しない。スキーマは `schema/official_overrides.schema.json`（`MS名` / `values` / `stale_values` 必須）。
- official_overrides 期限確認 Issue の対応手順（大規模調整のたびに繰り返す）: 監査レポートの状態別に、`upstream_current`（atwiki 反映済み）と `source_changed`（stale 不一致で不発化）は entry を撤去、`protected_by_override`（未反映）は存続させ `review_after` を延長。全 entry 撤去後はファイルごと削除する（ディレクトリは `.gitkeep` で維持。空でも `validate-official-overrides-schema` は OK）。例: Issue #113 → PR #145。

### 取得品質と失敗通知

- atwiki取得品質: `reports/YYYY/MM/atwiki_quality_YYYYMMDD.json` に HTTP 状態・304件数・失敗推定・レコード数・差分件数を記録。しきい値超過は warnings として PR 本文・Step Summary に警告（`ATWIKI_QUALITY_*` 変数で調整）。
  - 補助ファイル破損時の扱い: 品質レポートは監視用の記録のため、補助ファイルの値が壊れていても生成を続ける（`data update` ごと止めない）。`cache/index_changed_meta.json` の `candidate_count` が整数として読めない（`null`・数値でない文字列・配列・非有限値）ときは、`cache/index_changed.json` の候補 URL 数（重複排除後）で代替する。`cache/fetch_stats.json` の `totals` / `phases` が JSON オブジェクトでないときは空（`{}`）として記録する（Step Summary と通知メールがオブジェクト前提で読むため）。整数として読める `candidate_count` とオブジェクトの `totals` / `phases` の扱いは変えず、msData.json の更新可否・品質警告のしきい値にも影響しない。`tests/test_build_atwiki_quality_report.py` で検証する。
- notify failure: `workflow_run` で 5 ワークフロー（`data update` / `auto review merge` / `post merge notify` / `cleanup auto update prs` / `reports prune`）の `failure` / `timed_out` / `startup_failure` / `action_required` を監視し、GMAIL Secrets によるメール送信と `pipeline-failure` ラベル付き Issue 起票を行う（`ms_data/gh/notify_failure.py`、stdlib のみで動作、重複 Issue の自己修復あり）。

### CI と共通アクション

- ci の changes ジョブ: PR がデータ・レポート・md のみの変更なら checks（ubuntu/windows マトリクス）をスキップ。`tests/` 配下と削除は `code=true`。changes ジョブ自身が report-contract / msData / generated-reports の軽量検証を実施。actionlint は checks ジョブ（ubuntu）で実行。
- フォーマット検証（`format-check`）: `black` フォーマット崩れの再発防止を目的に、`ci` ターゲット（`checks` ジョブ、`code=true` の PR と `main` push で実行）で `uv run python -m ms_data.tasks format-check`（`black --check .`）を検証する。データ・レポート・md のみの自動更新 PR には影響しない。失敗時は `uv run python -m ms_data.tasks format`（または `uv run black .`）で整形する（既存未整形 8 ファイルの検出・整形と `ci` 通過を `tests/test_tasks_scrape_argv.py` とあわせて確認済み）。
- `.github/actions/resolve-codex-pat`: `CODEX_TRIGGER_PAT` のログイン解決（`pat_available` / `pat_login` を出力、失敗時は警告のみで bot 名義へフォールバック）。`auto review merge` の `review-and-merge` / `resume` ジョブで共用。
- `.github/actions/setup-uv-env`: Python 3.11 + uv + `uv sync --dev` の composite action。`ci` / `data update` / `auto review merge` / `post merge notify` / `reports prune` で共用（Python バージョン変更はここが主変更点）。`notify failure` と `cleanup auto update prs` は uv 不要のため未使用。
- CI runner: Windows は `windows-2025-vs2026` を明示使用。`windows-latest` へ戻す場合は GitHub の runner image 移行状況を確認。
- 互換期間: レポート再編時の旧パス互換は原則検討するが、v3 の年月階層化（`reports/YYYY/MM/`）は破壊的移行として実施済み（`legacy_path_support: false`、旧パスへの転送なし）。日付付きレポートの旧フラット `path_patterns` は撤去済み（直下に残す undated / テンプレートのみ許容）。

### 自動マージ停止時の切り分けと復旧

Issue #328 / PR #329

- 最初に対象 PR の現在の HEAD SHA・ブランチと、失敗した auto review run の時刻を固定する。通常ログの `Latest HEAD CI`（run_id / attempt / status / conclusion）、`Merge stopped`（reason / pr_state）、Step Summary、auto review report を照合する。レビューゲートの `merge_ok=true` だけでは CI 成功やマージ完了を意味しない。
- CI を再実行すると同じ run ID の最新表示が更新される。障害時の原因は `GET /repos/{owner}/{repo}/actions/runs/{run_id}/attempts/{attempt_number}` と同 attempt の `/jobs` まで調べ、当時の状態と復旧後の状態を分けて記録する。最新の success だけで障害時も成功していたと判断しない。
- `GITHUB_TOKEN` で作成・更新した PR の `pull_request` CI は実行承認待ちになり得る。`action_required`・ジョブ0件なら、PR の「Approve workflows to run」と初回 attempt を優先確認する。これは直ちにマージ権限不足やコード不具合を意味しない。本人了承（2026-10-16）により、同一リポジトリ・Bot作成・main向けの定期更新ブランチで、msData.jsonと所定の当日レポートのみを変更するPRはCI実行承認を自動化する（msData.json と同時に限り `EXTRA_DATA_FILES` の別配布データも許可。2026-11-08 #375）。元処理が未完了なら最大2分待ち、元data updateのmainブランチ実行（ref接尾辞はなし/@main/@refs/heads/mainのみ）と成功、対象CI/HEAD/作成者、ジョブ0件を検証して承認APIを1回だけ呼び、最大15分CI成功を待つ（2026-10-22 #359 でジョブ自体は20秒で終わったが run の完了確定に約12分かかり、5分で停止したため延長）。対象外、API拒否、失敗、タイムアウトは停止する。PATへの置換や権限の拡大は行わない。API拒否時は対象リンクと必要なActions write権限・write権限者による実行承認を具体的に伝える。
- 自動承認の本線は `auto review merge`（`review-and-merge` / `resume` 共通 merge 経路）で、承認待ちを検出すると `ms_data.gh.review.auto_ci_approval` で対象検証・実行承認し、承認後に最新 HEAD CI を再取得する。Codex レビュー判定を通過するまで到達しないため、レビューで停止した PR の CI は承認待ちのまま残る。なお、データ更新 PR の CI は `GITHUB_TOKEN` 由来のため、ci の完了を受ける `workflow_run` は発火しない（Issue #341: 10/16〜10/20 の 4 件すべて未起動）。緊急時の手動承認は GitHub Web UI または `gh` CLI で行い、承認は CI 実行の許可であり Codex レビューやマージ承認を代替しない。
- CI 成功後は、現在の HEAD がレビュー済み SHA と一致し、同一 HEAD・ブランチの最新 `ci.yml` が completed/success であることを確認し、既存の auto review merge の失敗ジョブを再実行する。古い成功 run へのフォールバックや手動の直接マージでゲートを飛ばさない。レビュー対象 HEAD が変わっていたら新 HEAD の CI とレビューを必要とする。
- 完了判定は PR の merged / merge commit SHA、auto review run、post merge notify の Release 公開・メール送信処理まで確認する。メール送信成功と端末への配達確認は区別する。修正は Issue → PR → CI → レビューで進め、別件のデータ補正 PR と混在させない。
- 2026-10-15 の実例: PR #327 の CI run 38746722160 は attempt 1 が action_required、attempt 2 が success。既存ゲート維持のまま auto review run 38746738277 の attempt 2 で復旧した。PR #329 は診断ログのみ追加したもので、承認待ち自体を自動解消する変更ではない。
- 仕様確認先: [GITHUB_TOKEN](https://docs.github.com/en/actions/concepts/security/github_token)、[Bot-created pull requests can run workflows if approved](https://github.blog/changelog/2026-06-11-bot-created-pull-requests-can-run-workflows-if-approved/)。実際の状態は毎回 GitHub の最新情報を確認する。

### 毎日の改善 PR のマージ（daily improve merge）

- 背景: Claude の定期ルーティン「毎日の改善」は、Codex 指摘なし・CI 成功を確認したあと自分で `PUT .../pulls/{n}/merge` を実行していた。実行環境（Claude Code の auto mode）の安全分類器は、人間が承認していない PR のマージを「Merge Without Review」として拒否することがあり、2026-10-25 の PR #368 はゲートを満たしたまま手動マージ待ちで止まった。
- 2026-11-04: ルーティンによるラベル付与も、同じ安全分類器に拒否された（PR #386）。マージにつながる操作をルーティンにさせる限り止まり得るため、本人の方針（2026-11-05「人のレビューがなくてもマージする」）に従い、ルーティンは PR 作成と Codex 指摘対応までを行い、マージ判断は Actions 側で自動的に行う。
- 方針: マージは `daily improve merge`（`.github/workflows/daily_improve_merge.yml`）がゲートを確認してから `github.token` で行う。ルーティンはマージも手動再判定も行わない。
- 手動起動の変更（#462）: [実行 #371](https://github.com/murakotaro4/MS_data/actions/runs/50711104866) では、[公開リポジトリの既定ポリシー](https://docs.github.com/en/actions/reference/security/securely-using-pull_request_target#default-policy-for-pull_request_target) により `pull_request_target` がジョブ開始前に拒否された。ポリシーは維持し、手動起動を `workflow_dispatch` に移した。`daily-improve-merge` ラベルの付け外しでは起動しない。
- 起動（いずれも `main` のコードで動き、PR 側のコードは実行しない）:
  - 自動判定: Codex（`chatgpt-codex-connector[bot]`）が PR にコメントを投稿・編集したとき（`issue_comment` の created / edited。Codex はレビュー完了時にサマリーコメントを編集するため、レビュー提出だけで終わった場合もここで拾う。PR 側の workflow で動く `pull_request_review` は使わない）と、`claude/` ブランチの pull_request `ci` が成功したとき（`workflow_run`）。Codex と CI のどちらが後に終わっても、その時点でゲートを判定する。ゲート未達（CI 未完了・Codex 未応答・指摘あり等）は何もせず成功終了し、次のシグナルを待つ。
  - 手動: GitHub の **Actions → daily improve merge → Run workflow** でブランチに `main` を選び、`pr_number` に対象の PR 番号だけを入力する（半角数字、先頭のゼロや `#` は付けない）。**条件をすべて満たすと、そのままマージされる。** 実行元はチェックアウト前に `refs/heads/main` と完全一致することを確認し、自動・手動を通じて同じ PR の処理を同時に走らせない。
- ゲート（`ms_data/gh/review/daily_improve_merge.py`、すべて満たしたときだけマージ）:
  - 指定番号の PR が open・非 Draft、base が `main`、head が同一リポジトリの `claude/` 始まりのブランチ（`data/auto-update-*` は対象外）、作成者がリポジトリ所有者。
  - 現在の HEAD に対して Codex の終端シグナル（指摘なしの完了サマリー、指摘なし受領コメント、または HEAD 宛てレビュー）があり、未解決の有効な指摘が 0 件（[共通のレビュー判定](#レビュー停止と翌朝の再開)を参照）。
  - 同一 HEAD・ブランチの最新 pull_request `ci.yml` が completed/success（`ms_data/gh/review/pr_merge.py` の `merge_pull_request` による共通 merge 経路。`--match-head-commit` で HEAD を固定し、マージ後に head ブランチを削除）。
- 手動で停止した場合はジョブのログと Step Summary を確認する。番号の形式が不正なら API を呼ばない。対象の改善 PR と確認できない場合は書き込まない。対象を確認した後のレビュー・CI 未達や例外ではジョブを失敗にし、PR に理由と再判定方法をコメントする。すでに閉じた PR にはコメントしない。自動判定では例外だけをジョブ失敗とし、PR へのコメントはしない。
- 影響範囲: `data/auto-update-*` の自動レビュー・マージ（`auto review merge`）には影響しない。`github.token` によるマージのため、main への push で `ci` は起動しない（PR 上の CI 成功をゲートにしている）。
