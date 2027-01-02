# Repository Guidelines

## 言語ポリシー
- 本リポジトリのコミュニケーションは原則「日本語」です（Issue/PR/コメント/ドキュメント/コミットメッセージ）。

## 正本と入口

- `ms_data/tasks.py` は開発・ワークフロー共通の入口。atwiki から機体ステータスを取得し、正規化・検証して `msData.json` を更新する。取得条件の既定値は `ms_data/scraping/defaults.py`、共通パスは `ms_data/core/paths.py` に置く。
- [スキーマ対応表](schema/README.md)、[監査許容リストと公式補正](data/README.md)、[レポート契約](reports_manifest.json) が各データの正本。
- GitHub Actions を変更・調査するときは[運用詳細](docs/automation_overview.md#運用詳細)の該当節を先に読む。

## ビルド・テスト・開発コマンド（uv）
- 環境作成: `uv venv` → `uv sync --dev`。実行は基本 `uv run <cmd>`。
- 第一コマンド: `uv run python -m ms_data.tasks <target>`。
- 主要ターゲット:
  - 品質チェック一括: `uv run python -m ms_data.tasks ci`
  - 検証: `validate` / 厳格: `validate-strict`
  - 一覧取得: `scrape-index TTL=7d` / 詳細取得: `scrape-details TTL=7d RATE=2.0 LIMIT=0`
  - 取り込み: `import-details` / 正規化のみ: `normalize`
  - ラベル監査: `labels LIMIT=0` → `audit-labels` / index監査: `audit-index`
- 環境変数: `TTL`（キャッシュ既定7日）/ `RATE`（既定2.0 req/sec）/ `LIMIT`（0=全件）/ `NO_NET=1`（オフライン）/ `FORCE=1`（強制再取得）/ `FORCE_FULL=1`（差分検出を無視して全量）/ `REVALIDATE=1`（週次再検証: 一覧の更新経過と前回取得時刻の比較で対象を絞る）/ `STALE_DETAIL_DAYS`（詳細キャッシュ陳腐化しきい値・既定14日、本番は40日）
- フォーマット/リンタ/テスト: `uv run black .`（確認は `format-check` = `black --check .`、CI の `ci` ターゲットでコード変更 PR に対して自動検証。失敗時は `uv run python -m ms_data.tasks format` または `uv run black .` で修正） / `uv run ruff check .` / `uv run pytest -q`
- カバレッジ: `test-cov`（CI の `ci` ターゲットはこちらを実行）。`pyproject.toml` の `fail_under` を下回ると失敗します。閾値はテスト追加 PR ごとに「実測 -2pt」へ引き上げる運用（自動更新 PR の CI を巻き添えにしないため、実測より必ず低く保つ）

## スクレイピングとデータ仕様
- 取得・抽出・正規化・兵装一覧・カスタムパーツ一覧・取得元抜粋を変更またはレビューする前に、正本の[取得・抽出仕様](docs/scraping.md)の該当節を読む。
- SSOT: index（`cache/index.json`）の `name` を真実のソースとし、詳細抽出の `MS名` も index 表記で固定（LVは `_LVn` を付与）。読み込み・マージ時にも index 準拠へ正規化します。
- データ構造: 配列（各要素=MSの1レベル）。主キー相当は `MS名`（例: `XXX_LV1`）。
- 必須項目: `MS名`, `属性`（汎用/強襲/支援）, `コスト`, `HP`, `スピード`, `スラスター`, `高速移動`, `射撃補正`, `格闘補正`, `耐ビーム補正`, `耐実弾補正`, `耐格闘補正`, `近/中/遠スロット`。旋回は anyOf（`旋回_地上_通常時` または `旋回_宇宙_通常時`）で宇宙専用機を許容。
- atwiki への負荷: 取得間隔の既定値（`ms_data/scraping/defaults.py`）を過度に緩めず、詳細ページは再試行しない。2回目以降は `NO_NET=1` でキャッシュを使う。
- 403 時の代替取得（Cloudflare Browser Rendering）は、直接取得が 403 で終わった URL だけに使い、無料枠に収める上限を外さない。
- 公開リポジトリのため、トークン・アカウント ID はコード・ログ・PR・Issue に出さない。例外・警告メッセージには対象 URL と HTTP ステータスのみを含め、API の URL やヘッダー・レスポンス本文は出力しない。ワークフローで `echo` や `vars.` に移さない。
- 解析の欠け・急減・書式違いは黙って捨てず、失敗として扱うか既存の値を維持する。
- 利用者が使わないデータは `msData.json` に混ぜず、`data/weapons.json`・`data/custom_parts.json` のように別配布にする（本人方針）。

## GitHub Actions 運用

- `data update` は毎日 18:00 JST。第1日曜は全量、それ以外の日曜は再検証。`dry_run=true` でも取得・監査・artifact 作成は実行し、PR 作成・通知は行わない。手動のデータ変更は `reports/msdata_update_template.md` に従う。
- `data/auto-update-*` は `auto review merge`、同一リポジトリの `claude/*` 改善 PR は `daily improve merge` が担当する。レビュー済み SHA と現 HEAD が一致し、未解決の有効な指摘がなく、同一 HEAD・ブランチの最新 `pull_request` の `ci.yml` が成功した場合だけマージする。不明なら停止する。
- 改善 PR の手動再判定は [`daily improve merge` の手順](docs/automation_overview.md#毎日の改善-pr-のマージdaily-improve-merge)に従い、`main` の `workflow_dispatch` で `pr_number` を指定する。自動判定と同じ条件でマージする。ラベルは使わない。
- 停止時は [復旧手順](docs/automation_overview.md#自動マージ停止時の切り分けと復旧) を参照する。再実行後の成功で初回の失敗を上書きせず、失敗時の attempt で判断する。自動更新の翌朝回収は 09:00 JST。
- `GMAIL_ADDRESS`、`GMAIL_APP_PASSWORD`、`GMAIL_TO`、`CODEX_TRIGGER_PAT` は GitHub Secrets 限定。`vars.` やログへ出さない。自動レビュー停止通知は `GMAIL_ADDRESS` の本人だけに送る。

## Code Review Rules
- 取得元抜粋の `fullst` は全LV明細を省略せず表示し、前LV補完を取得元の直接記載として扱わない。直接行がない新規LVは「表に行なし」として優先して載せる。詳細は[照合の仕様](docs/scraping.md#取得元抜粋での-fullst-の照合)に従う。
- 自動更新 PR（`data/auto-update-*`）の取得元照合は、PR 本文の「取得元抜粋」と `reports/YYYY/MM/source_excerpt_YYYYMMDD.md` を根拠に行う。atwiki はレビュー環境から直接閲覧できない前提とし、記憶や過去の値だけを根拠に「取得元と一致しない」と指摘しない。
- 抜粋で `一致` の項目は、値の増減だけを理由に差し戻さない（atwiki 側の誤記修正で値が下がることがある）。`不一致` や `HTMLなし` の項目は、後処理（公式調整オーバーライド・LV単位保留・前LV補完）で説明できるかを確認して指摘する。

## 仕様・挙動変更時のドキュメント先行

- コード・ワークフローの変更前に目的・期待動作・影響範囲・検証計画を記す。取得・抽出の仕様は[取得・抽出仕様](docs/scraping.md)、レビュー条件は本書、Actions の詳細は [運用手順](docs/automation_overview.md#運用詳細)を更新する。利用者向けの説明は `README.md` と `docs/msdata_reference.md`、データ運用は `data/README.md` に合わせる。
- 変更予定（未実装）を区別し、実装後に実際の挙動と結果を反映する。PR に正本、検証結果、未実施・失敗・未完了の項目を記す。
- 通常の日次データ・生成レポート・誤字だけなら先行更新は不要。抽出・補正・検証・通知・自動更新の規則変更は対象。来歴・監査・schema・意味検証・protected rollback・異常値の保留とレビュー・CI の条件は維持する。

## コーディング規約・テスト
- JSON: 2スペース、UTF-8、LF。キーは、`msData.json` は既存の日本語キー（必須項目を参照）を維持し、`data/*.json` など別配布のデータは英語の `snake_case`。
- Python: インデント4スペース、型ヒント必須（`str | None` 形式を推奨）。命名はファイル/関数 lower_snake_case、クラス CapWords。
- ツール: `black`（88列）/ `ruff` / `pytest` を uv で管理。
- テスト: `tests/test_*.py`。変換/検証ロジックは目安80%以上をカバーし、エッジケースと不正入力を含める。
- 不変条件（プロパティベース）テスト: 中核ロジックの仕様・安全条件は、個別ケースの羅列より「全入力で成り立つべき不変条件」を優先し、`Hypothesis` を用いた `tests/test_invariants_*.py` で検証する。実行や状態をまたぐ処理は `RuleBasedStateMachine` を使う。対象の一覧は[テストの構成](docs/automation_overview.md#4-品質検証不変条件テストの構成)を参照する。
- テスト共有ヘルパーは `tests/helpers.py`（レコード factory）・`tests/workflow_contract.py`（ワークフロー契約）・`tests/auto_review_helpers.py`（auto_review のスタブ）を使い、`from helpers import ...` のように素の名前で import する（`__init__.py` は置かない）。
- 既定パスは `ms_data/core/paths.py` を SSOT とし、各 CLI の argparse `default=` はそこを参照する（`tests/test_path_defaults_sync.py` が直書きの再発を検出する）。
- 通知メールなどの HTML は補足を減らしても、対応要否・状態・件数を残す。

## コミット・プルリクエスト
- コミットメッセージは日本語。Conventional Commits を採用: `feat:` `fix:` `docs:` `chore:` `refactor:` `test:` `data:`（データのみ変更）。
- PR は小さく焦点を絞り、変更概要・データ来歴・検証結果（`validate-strict` / 差分統計 `records: A -> B | +X -Y ~Z`）・影響範囲を記載。
- `gh pr create` で本文にバッククォートを含める場合は `--body-file` を推奨。
- Issue / PR テンプレート: `.github/ISSUE_TEMPLATE/` と `.github/PULL_REQUEST_TEMPLATE.md` を使用（すべて日本語）。

### Codexレビュー依頼手順
- コード・文書変更 PR のレビューは GitHub 上の Codex（Automatic reviews または PR コメント `@codex review`）を標準経路とする。ローカルの `codex exec` は任意の事前確認に限り、GitHub レビューと重ねて起動しない。
- 依頼・再依頼・完了判定の前に[詳細手順](docs/automation_overview.md#codex-レビューの依頼と完了判定)を読む。
- 同じ HEAD でレビューが実行中、または完了済みで変更がないときは依頼を重ねない。それ以外の必要な再依頼は回数を制限しない。
- 現 HEAD のレビュー完了、未解決の有効な指摘がないこと、同一 HEAD の CI 成功をそれぞれ確認し、承認された範囲でマージする。見出しやリアクションだけで完了と判断しない。
- 失敗・利用量不足で進められない場合は停止して本人に伝え、レビューや CI を省略してマージしない。
- 対象は本リポジトリで本人が依頼・承認した PR に限る。コード変更が混ざった `data/auto-update-*` PR はデータ更新扱いにしない。

CLI のモデルと推論設定は本人の指定を優先し、T3 での委任は共有の振り分け表を参照する。GitHub の必須レビューと CI は維持する。

## セキュリティ・データ運用
- 秘密情報や個人情報をコミットしない。認証情報はすべて GitHub Secrets / 環境変数経由（[メール秘匿運用](docs/automation_overview.md#通知と機密情報)を参照）。
- 10MB 超やバイナリは Git LFS を使用。
- 再現性を重視: 依存はピン留め、デフォルト実行での外部ネットワーク依存を回避（`NO_NET=1` で検証可能に保つ）。

## Cursor Cloud specific instructions

常駐サーバーはない。VM 起動時に `uv sync --dev` 済み。CLI は上記の `ms_data.tasks` を使う。VM は Python 3.12、Actions は 3.11。ライブ取得は原則避け、取得系は `NO_NET=1` でキャッシュのみに限定する。`ci` と単体テストはネットワーク不要。
