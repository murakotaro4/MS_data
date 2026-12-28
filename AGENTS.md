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
- フォーマット/リンタ/テスト: `uv run black .` / `uv run ruff check .` / `uv run pytest -q`
- カバレッジ: `test-cov`（CI の `ci` ターゲットはこちらを実行）。`pyproject.toml` の `fail_under` を下回ると失敗します。閾値はテスト追加 PR ごとに「実測 -2pt」へ引き上げる運用（自動更新 PR の CI を巻き添えにしないため、実測より必ず低く保つ）

## スクレイピングとデータ仕様
- SSOT: index（`cache/index.json`）の `name` を真実のソースとし、詳細抽出の `MS名` も index 表記で固定（LVは `_LVn` を付与）。読み込み・マージ時にも index 準拠へ正規化します。
- キャッシュ: `ms_data/net/cache_http.py`（TTL・If-None-Match/If-Modified-Since 対応）。保存先 `cache/html/<slug>.html` + `*.meta.json`。メタが読めない・JSON オブジェクトでない（`null`・配列等）場合は警告を出してキャッシュミスとして扱い、取り直してメタを作り直す。注意: atwiki は ETag/Last-Modified を返さない（2026-06 実測）ため 304 は期待できず、負荷軽減は取得対象の絞り込み（`detect-changed` / `REVALIDATE`）で行う。
- レート制限: tasks 既定 2.0 req/sec（`ms_data/scraping/defaults.py` の `DEFAULT_RATE`）、直接CLIは既定1.0 req/sec（`DEFAULT_CLI_RATE`）。atwiki への負荷を考慮し過度な緩和は避ける。待機は実際のネットワーク取得時のみ（キャッシュヒットは待機しない）。2回目以降は `NO_NET=1` でキャッシュのみ利用可。
- 再試行: 一覧ページ（index）の取得だけ、一過性の失敗（通信例外・HTTP 403/429/5xx）を最大 2 回、10 秒・20 秒空けて再試行する（`defaults.py` の `INDEX_FETCH_RETRIES` / `INDEX_RETRY_WAIT_SECONDS`、実装は `CacheHTTP.get(retries=...)`）。一覧は実行の起点で、Cloudflare の一過性 403 の 1 回で `data update` 全体が失敗したため（2026-11-13、Issue #402）。詳細ページは件数が多く負荷が増えるため再試行しない。失敗した試行は `failures` に数える。
- 403 時の代替取得（Browser Rendering）: 直接取得（cloudscraper）が HTTP 403（Cloudflare チャレンジ）で終わった URL だけ、Cloudflare Browser Rendering の REST API（`/browser-rendering/content`）で描画後の HTML を取り直す（実装 `ms_data/net/browser_rendering.py`、`CacheHTTP(fallback=...)`）。まず通常取得を試し、一覧は上記の再試行を使い切ってから切り替える。403 以外の失敗には使わない。対象は `scrape_msdata`（一覧・詳細）とカスタムパーツ一覧の取得。atwiki が Actions からの取得を 403 で拒否し続けたため（2026-11-13〜、Issue #405）。
  - 有効化: 環境変数 `CLOUDFLARE_API_TOKEN` と `CLOUDFLARE_ACCOUNT_ID` が両方あるときだけ。`data update` は GitHub Secrets（同名）から該当ステップの `env` にだけ渡す。未設定なら従来どおり 403 で失敗する。
  - 無料枠: ブラウザ時間は 1 日 10 分。1 ページ約 3 秒（画像・CSS 等を読まず `domcontentloaded` で打ち切る）。1 プロセスあたり、応答ヘッダー `X-Browser-Ms-Used` の累計が `MSDATA_BROWSER_RENDERING_MAX_SECONDS`（既定 480 秒。同日の他ステップ・手動実行の分を残す）に達するか、`MSDATA_BROWSER_RENDERING_MAX_PAGES`（既定 120 件。取得間隔と 429 の待機込みで 1 ページ約 16 秒のため、所要時間をジョブの 60 分に収める上限）に達したら打ち切る。取得間隔は `MSDATA_BROWSER_RENDERING_MIN_INTERVAL`（既定 10 秒）。429 は 1 回だけ待って取り直し、それも 429 ならその日の枠切れとみなして以降は取得しない。上限超過分は通常の取得失敗として扱い、前回の値を維持して次回以降に取り直す。使用ページ数・ブラウザ時間・上限による見送り数は `fetch_stats.json` の `browser_rendering_*` に残り、品質レポート経由で通知メール（差分なし・部分保留・マージ後）に載る。失敗率が `ATWIKI_QUALITY_MAX_FAILURE_RATE` を超えた日は、差分なしでも件名が【要対応】になる。月 1 の真全量（約 600 ページ）で詳細も 403 が続く場合は 1 回で取り切れず、残りは翌日以降の差分取得が `stale_detail_cache` として拾う（既知の制約）。直接取得が全件 403 になる日と通る日があり、`data update` の `Log runner egress IP` ステップが Cloudflare から見た接続元（`runner egress: ip=… colo=…`）をログに残す。403 の多寡と突き合わせて、拒否が接続元で決まるかを切り分けるための記録。
  - 不正な数値の扱い: `MSDATA_BROWSER_RENDERING_MAX_PAGES` / `MSDATA_BROWSER_RENDERING_MAX_SECONDS` / `MSDATA_BROWSER_RENDERING_MIN_INTERVAL` が数値として読めない、または非有限値（`inf` / `nan`）のときは、警告を出して既定値を使う（`int()` 変換や `time.sleep` の例外で取得処理ごと落とさないため）。429 の `Retry-After` が数値でない・非有限のときは既定の待機（20 秒）で 1 回だけ取り直す。有限値の扱いは変えない。`tests/test_browser_rendering.py` で `inf` / `-inf` / `nan` / `1e999` を検証する。
  - 代替取得した HTML も `cache/html` に保存し、メタに `fetched_via: browser_rendering` を記録する。統計は直接取得の 403 を `failures`、代替取得の成功を `status_200` に数える。チャレンジ画面が返った場合は本文として保存せず失敗にする。
  - 公開リポジトリのため、トークン・アカウント ID はコード・ログ・PR・Issue に出さない。例外・警告メッセージには対象 URL と HTTP ステータスのみを含め、API の URL やヘッダー・レスポンス本文は出力しない。ワークフローで `echo` や `vars.` に移さない。
- 取得計測: 実行ごとに `cache/fetch_stats.json` へフェーズ別（index/details）のリクエスト数・200/304件数・失敗数・受信バイト数・所要秒数を記録。`reports/YYYY/MM/atwiki_quality_YYYYMMDD.json` の `fetch` セクションに転記され、負荷削減の検証に使う。`body_bytes` は Content-Encoding 展開後のボディ長（実転送量は圧縮分小さい。実行間の相対比較には影響なし）。index フェーズ書き込み時に前回実行分をリセットする。
- 詳細ページの解析失敗は URL ごとに前回と今回の取得記録を比較する。取得後に抽出が 0 件（`parse_status=failed`）または解析例外（`failure_stage=parse_failed`）が 2 回以上続くと、`cache/detail_fetch_state.json` に `repeated_parse_failure: true` を記録する。同一実行の重複 URL は 1 回とし、取得失敗・解析省略・解析成功で連続判定をリセットする。今回の対象外の機体は前回の記録を維持し、通知には含めない。
- データ構造: 配列（各要素=MSの1レベル）。主キー相当は `MS名`（例: `XXX_LV1`）。
- 必須項目: `MS名`, `属性`（汎用/強襲/支援）, `コスト`, `HP`, `スピード`, `スラスター`, `高速移動`, `射撃補正`, `格闘補正`, `耐ビーム補正`, `耐実弾補正`, `耐格闘補正`, `近/中/遠スロット`。旋回は anyOf（`旋回_地上_通常時` または `旋回_宇宙_通常時`）で宇宙専用機を許容。
- 主な抽出・正規化ルール:
  - 行見出しの軽正規化: 余白圧縮、半角()注記のみ除去（全角（）は保持）。行見出しの照合時に半角の山括弧（`<通常時>`、`<変形時>` など）を全角に揃え、取得元抜粋は原文を残す。FIELD_MAP で正規キーへ、KEY_ALIASES で誤記キー（射撃補則/射撃補生→射撃補正 等）を補正。
  - 環境別の通常スピード: `スピード（地上）＜通常時＞` は必須の `スピード`、`スピード（宇宙）＜通常時＞` は任意の `スピード_宇宙_通常時` に対応させる。ここでの `(地上)`・`(宇宙)` は半角でも保持する。LVごとに表の値を使い、宇宙値から基本値を補完せず、スキルの加算もしない。宇宙値も数値の増減を監査する。行順・表記揺れ・空欄・取得元抜粋は `tests/test_invariants_environment_speed.py` で検証する。
  - 旋回値: `78（盾装備時：75.7）` → 先頭整数（78）を採用。
  - 出撃可否・環境適正: atwiki 固有ID（`label_sortie_*`, `label_env_*`）を最優先で解析。不明時は旋回項目の有無から補完。宇宙専用/地上専用で単一見出しが逆側にある場合は適切側へ寄せ替え。
  - fullst（強化リスト）: `[{name, level, points?}]`。「MSレベル毎必要強化値」に数値がある行のみ採用。高Lv未掲載は直前Lvで補完（`points: null`）。「強行出撃」は `-`/空欄でも `points: null` で生成。
  - MS名の正規化: `[]`→`［］`、`II/III`→`Ⅱ/Ⅲ`、`Z/ZZ`→`Ζ/ΖΖ`（ガンダム直前のみ）、`Ｖ`→`V`。
- PC版のみの機体（index未収載）は例外として維持（監査では msData のみとして残る想定）。
- 兵装名の一覧（`data/weapons.json`、Issue #374）: `msData.json` とは別配布（受け手が使わないデータを `msData.json` に混ぜないため）。`ms_data/scraping/weapons.py` が機体ページの HTML から主兵装（include された「武器名 | LV | …」表の行見出し）と副兵装（「LV | …」表またはシールドの「（空） | LV1 | …」表が続く見出し）を、見出しの文言ではなく表の形で判別して抜き出す（「主兵装」「副兵装」の h2 が欠けるページがあるため）。範囲は `#pagetitle` 以降、h2「スキル情報」「強化リスト情報」「備考」の手前まで。キーは `ms_name`（index の `name`）/ `kind` / `category`（射撃・格闘、判別時のみ）/ `name`（ページ表記のまま）/ `levels` / `wiki_url`。レア度はページに無いため持たない。
  - 更新: `ms_data/pipeline/update_weapons.py`（`update-weapons`）が `cache/html` にある機体ページだけを読み直して該当機体の行を差し替え、HTML が無い機体は既存の行を残す（atwiki への追加取得なし）。兵装を1件も読めなかったページ・200 以外のページは既存の行を維持。`msData.json` に無い機体は読み直さない（index に名前だけ載った新規ページは雛形のままのことがあり、雛形の「副兵装1」「シールド名」などを実データとして配らないため。機体が `msData.json` に入った回から兵装も入る）。index から消えた機体は削除するが、既存機体数の 5%（最低5件）を超える場合は解析欠けとみなして削除を見送る。
  - `data update` では msData.json の差分がある日だけ `weapons` ステップで更新し、同じ PR に相乗りさせる（`continue-on-error`、失敗時は前回の一覧を維持）。msData.json の差分がない日に取得したページの兵装変化は持ち越されず、月1の全量取得（全ページ再読込）で追いつく。`auto_ci_approval.EXTRA_DATA_FILES` で msData.json と同時の場合のみ CI 自動承認の対象。検証は `validate-weapons`（`ci` に含む）。

## カスタムパーツ一覧（`data/custom_parts.json`、Issue #375）
- 配布中の `msData.json` に未使用データを混ぜないため別ファイルで管理する（本人方針 2026-11-08）。1要素 = パーツ1種類の1LV で、`name`（名称）・`level`（LV）・`rarity`（レア度＝☆の数）・`category`（系統: 攻撃系/防御系/移動系/補助系/特殊系）・`wiki_url`（出典URL）を持つ。キー名は `data/weapons.json` と揃えて英語、値はページの表記のまま日本語。スキーマは `schema/custom_parts.schema.json`。
- 取得元は atwiki pages/263（1ページに全系統）。`uv run python -m ms_data.tasks custom-parts`（`NO_NET` / `FORCE` / `TTL` 対応）で更新し、`validate-custom-parts` で検証する（`ci` にも含む）。
- 解析は rowspan/colspan を展開して行い、系統見出しの欠落・LV/レア度の書式違い・名称+LV の重複・前回件数の80%未満への急減は、黙って捨てずに失敗として既存ファイルを維持する。
- 自動更新: `data update` で msData.json に差分がある日だけ1ページ取得し、同じ自動更新 PR に相乗りさせる（パーツのみの差分では PR を作らない。次に msData の差分が出た日に反映される）。失敗は `continue-on-error` で msData 更新を止めず、PR 本文の「カスタムパーツ一覧」に件数・追加/削除/変更数を出す。CI 実行承認の許可ファイルは `ms_data/gh/auto_ci_approval.py` の `EXTRA_DATA_FILES`（msData.json と同時の場合のみ許可）。

## GitHub Actions 運用

- `data update` は毎日 18:00 JST。第1日曜は全量、それ以外の日曜は再検証。`dry_run=true` でも取得・監査・artifact 作成は実行し、PR 作成・通知は行わない。手動のデータ変更は `reports/msdata_update_template.md` に従う。
- `data/auto-update-*` は `auto review merge`、同一リポジトリの `claude/*` 改善 PR は `daily improve merge` が担当する。レビュー済み SHA と現 HEAD が一致し、未解決の有効な指摘がなく、同一 HEAD・ブランチの最新 `pull_request` の `ci.yml` が成功した場合だけマージする。不明なら停止する。
- 改善 PR の手動再判定は [`daily improve merge` の手順](docs/automation_overview.md#毎日の改善-pr-のマージdaily-improve-merge)に従い、`main` の `workflow_dispatch` で `pr_number` を指定する。自動判定と同じ条件でマージする。ラベルは使わない。
- 停止時は [復旧手順](docs/automation_overview.md#自動マージ停止時の切り分けと復旧) を参照する。再実行後の成功で初回の失敗を上書きせず、失敗時の attempt で判断する。自動更新の翌朝回収は 09:00 JST。
- `GMAIL_ADDRESS`、`GMAIL_APP_PASSWORD`、`GMAIL_TO`、`CODEX_TRIGGER_PAT` は GitHub Secrets 限定。`vars.` やログへ出さない。自動レビュー停止通知は `GMAIL_ADDRESS` の本人だけに送る。

## Code Review Rules
- 取得元抜粋（Issue #422）の `fullst` は、保存HTMLを既存の強化リストパーサーで直接解析した機体LV別の公開形式と採用値を、順序・同名重複・強化Lv・必要強化値を含めて比較・表示する。`fullst` の比較前後・取得元・全LV明細は全項目を省略せず表示する。監査側だけを対象とし、前LV補完を直接記載として扱わない。直接行欠損とHTML欠損は従来の区別を保つ。回帰検証は最小fixtureの一致・不一致・欠損・補完値と、#415の保存3ページ再照合、Python 3.11・固定依存の総合CIを使う。機体値・過去監査レポート・抽出/補完ルール・ワークフロー稼働設定は変更しない。
- 新規LVの `fullst` は前LV補完を見落とさないよう、取得元に直接行がなくても「表に行なし」として抜粋・集計する。PR本文の件数上限を超える場合はこの行を優先し、全件はレポートに残す。他項目の省略条件は維持する。新規LVの補完値と本文上限を組み合わせた回帰テストで確認する。
- 自動更新 PR（`data/auto-update-*`）の取得元照合は、PR 本文の「取得元抜粋」と `reports/YYYY/MM/source_excerpt_YYYYMMDD.md` を根拠に行う。atwiki はレビュー環境から直接閲覧できない前提とし、記憶や過去の値だけを根拠に「取得元と一致しない」と指摘しない。
- 抜粋で `一致` の項目は、値の増減だけを理由に差し戻さない（atwiki 側の誤記修正で値が下がることがある。例: PR #339 の中スロット 29→20）。`不一致` や `HTMLなし` の項目は、後処理（公式調整オーバーライド・LV単位保留・前LV補完）で説明できるかを確認して指摘する。

## 仕様・挙動変更時のドキュメント先行

- コード・ワークフローの変更前に目的・期待動作・影響範囲・検証計画を記す。仕様・抽出ルール・レビュー条件は本書、Actions の詳細は [運用手順](docs/automation_overview.md#運用詳細)を更新する。利用者向けの説明は `README.md` と `docs/msdata_reference.md`、データ運用は `data/README.md` に合わせる。
- 変更予定（未実装）を区別し、実装後に実際の挙動と結果を反映する。PR に正本、検証結果、未実施・失敗・未完了の項目を記す。
- 通常の日次データ・生成レポート・誤字だけなら先行更新は不要。抽出・補正・検証・通知・自動更新の規則変更は対象。来歴・監査・schema・意味検証・protected rollback・異常値の保留とレビュー・CI の条件は維持する。

## コーディング規約・テスト
- JSON: 2スペース、UTF-8、LF、キーは `snake_case`。
- Python: インデント4スペース、型ヒント必須（`str | None` 形式を推奨）。命名はファイル/関数 lower_snake_case、クラス CapWords。
- ツール: `black`（88列）/ `ruff` / `pytest` を uv で管理。
- テスト: `tests/test_*.py`。変換/検証ロジックは目安80%以上をカバーし、エッジケースと不正入力を含める。
- 不変条件（プロパティベース）テスト: 中核ロジック（正規化・パース、レビュー/CI承認ゲート、巻き戻りガード/公式オーバーライド、差分モデル、兵装一覧の差し替え更新）の仕様・安全条件は `Hypothesis` を用いた `tests/test_invariants_*.py` で検証する（個別ケースの羅列より「全入力で成り立つべき不変条件」を優先）。自動レビュー〜CI承認〜マージの状態遷移は `tests/test_invariants_merge_state_machine.py` の `RuleBasedStateMachine` で全経路検証する。詳細ページの解析失敗の連続判定（`repeated_parse_failure`）は `tests/test_invariants_parse_failure_streak.py` の `RuleBasedStateMachine` で、実行をまたぐ付与・リセット・対象外 URL の記録維持を検証する。
- テスト共有ヘルパー: `tests/helpers.py`（MS レコード factory `make_ms_record` / `make_minimal_ms_record`、`write_json`）、`tests/workflow_contract.py`（ワークフローのステップ切り出しと必須/禁止部分文字列アサート）、`tests/auto_review_helpers.py`（auto_review cmd_* 用スタブ）。`from helpers import ...` のように素の名前で import する（`__init__.py` は置かない）。
- 既定パスは `ms_data/core/paths.py` を SSOT とし、各 CLI の argparse `default=` はそこを参照する（`tests/test_path_defaults_sync.py` が直書きの再発を検出する）。
- 通知メールなどの HTML は補足を減らしても、対応要否・状態・件数を残す。

## コミット・プルリクエスト
- コミットメッセージは日本語。Conventional Commits を採用: `feat:` `fix:` `docs:` `chore:` `refactor:` `test:` `data:`（データのみ変更）。
- PR は小さく焦点を絞り、変更概要・データ来歴・検証結果（`validate-strict` / 差分統計 `records: A -> B | +X -Y ~Z`）・影響範囲を記載。
- `gh pr create` で本文にバッククォートを含める場合は `--body-file` を推奨。
- Issue / PR テンプレート: `.github/ISSUE_TEMPLATE/` と `.github/PULL_REQUEST_TEMPLATE.md` を使用（すべて日本語）。

### Codexレビュー依頼手順（Issue #314）
- コード・文書変更 PR のレビューは GitHub 上の Codex（Automatic reviews または PR コメント `@codex review`）を標準経路とする。ローカルの `codex exec` は任意の事前確認に限り、GitHub レビューと重ねて起動しない。
- 依頼の流れ: 対象 PR か確認 → 最新 HEAD に Codex レビューが実行中（👀）または完了済みでないか確認 → どちらもない場合に `@codex review` を投稿 → 指摘に対応 → 新 HEAD のレビュー結果と必要 CI を確認 → 承認された範囲でマージ。
- レビュー対象の HEAD は、Review Summary の Commit 列か受領コメントの `Reviewed commit` が現 HEAD と一致するかで判断する。インライン指摘の `commit_id` は push 後に新 HEAD へ付け替えられるため（[持ち越し指摘](docs/automation_overview.md#レビュー停止と翌朝の再開)）、`original_commit_id` が旧 HEAD の未解決指摘があっても、現 HEAD のレビュー完了とはみなさない。
- Codex のサマリーだけが届いた場合、自動判定では [構造化データ](docs/automation_overview.md#レビュー停止と翌朝の再開) で現 HEAD の完全な SHA とコードレビュー完了・指摘なしを確認する。見出しやリアクションだけではマージしない。未解決の有効な指摘と同一 HEAD の CI は別に確認する。
- 必要なレビューは回数を制限しない（新 HEAD への再依頼、無応答・失敗時の再依頼を含む）。ただし、同じ HEAD でレビューが実行中のときと、すでに完了していて変更がないときは依頼を重ねない。Draft→Ready の往復、空コミット、workflow 再実行をレビュー再起動の目的で使わない。
- 無応答時は実行中・完了・失敗の表示を確認してから再依頼し、PR に理由を残す。失敗・利用量不足で進められない場合は停止して本人に伝え、レビューや CI を省略してマージしない。
- 対象は本リポジトリで本人が依頼・承認した PR に限る。Codex 側の対象リポジトリ・Review trigger・利用量の設定は Codex の設定画面で管理し、本ファイルの文言をアクセス制御とみなさない。
- データ自動更新 PR（`data/auto-update-*`）は[auto review / resume の手順](docs/automation_overview.md#レビュー停止と翌朝の再開)（対象選定・マーカーによる投稿抑止・既定 3 試行）をそのまま使う。コード変更が混ざった PR はデータ更新扱いにしない。

CLI のモデルと推論設定は本人の指定を優先し、T3 での委任は共有の振り分け表を参照する。GitHub の必須レビューと CI は維持する。

## セキュリティ・データ運用
- 秘密情報や個人情報をコミットしない。認証情報はすべて GitHub Secrets / 環境変数経由（[メール秘匿運用](docs/automation_overview.md#通知と機密情報)を参照）。
- 10MB 超やバイナリは Git LFS を使用。
- 再現性を重視: 依存はピン留め、デフォルト実行での外部ネットワーク依存を回避（`NO_NET=1` で検証可能に保つ）。

## Cursor Cloud specific instructions

常駐サーバーはない。VM 起動時に `uv sync --dev` 済み。CLI は上記の `ms_data.tasks` を使う。VM は Python 3.12、Actions は 3.11。ライブ取得は原則避け、取得系は `NO_NET=1` でキャッシュのみに限定する。`ci` と単体テストはネットワーク不要。
