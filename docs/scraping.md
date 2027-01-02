# 取得・抽出仕様

atwiki からの取得、機体データの抽出・正規化、別配布データ（兵装・カスタムパーツ）、取得元抜粋の仕様の正本です。
守るべき原則は [AGENTS.md](../AGENTS.md)、各フィールドの意味は [フィールドリファレンス](msdata_reference.md)、Actions の実行条件は[運用詳細](automation_overview.md#運用詳細)を参照してください。

## 取得

- キャッシュ: `ms_data/net/cache_http.py`（TTL・If-None-Match/If-Modified-Since 対応）。保存先 `cache/html/<slug>.html` + `*.meta.json`。本体変化の判定には `ms_data/scraping/semantic_hash.py` のハッシュ関数を `CacheHTTP(semantic_hash=...)` へ渡す。メタが読めない・JSON オブジェクトでない（`null`・配列等）場合は警告を出してキャッシュミスとして扱い、取り直してメタを作り直す。注意: atwiki は ETag/Last-Modified を返さない（2026-06 実測）ため 304 は期待できず、負荷軽減は取得対象の絞り込み（`detect-changed` / `REVALIDATE`）で行う。
- レート制限: tasks 既定 2.0 req/sec（`ms_data/scraping/defaults.py` の `DEFAULT_RATE`）、直接CLIは既定1.0 req/sec（`DEFAULT_CLI_RATE`）。atwiki への負荷を考慮し過度な緩和は避ける。待機は実際のネットワーク取得時のみ（キャッシュヒットは待機しない）。2回目以降は `NO_NET=1` でキャッシュのみ利用可。
- 再試行: 一覧ページ（index）の取得だけ、一過性の失敗（通信例外・HTTP 403/429/5xx）を最大 2 回、10 秒・20 秒空けて再試行する（`defaults.py` の `INDEX_FETCH_RETRIES` / `INDEX_RETRY_WAIT_SECONDS`、実装は `CacheHTTP.get(retries=...)`）。一覧は実行の起点で、Cloudflare の一過性 403 が 1 回出るだけで `data update` 全体が失敗するため。詳細ページは件数が多く負荷が増えるため再試行しない。失敗した試行は `failures` に数える。

### 403 時の代替取得（Browser Rendering）

- 直接取得（cloudscraper）が HTTP 403（Cloudflare チャレンジ）で終わった URL だけ、Cloudflare Browser Rendering の REST API（`/browser-rendering/content`）で描画後の HTML を取り直す（実装 `ms_data/net/browser_rendering.py`、`CacheHTTP(fallback=...)`）。まず通常取得を試し、一覧は上記の再試行を使い切ってから切り替える。403 以外の失敗には使わない。対象は `scrape_msdata`（一覧・詳細）とカスタムパーツ一覧の取得。atwiki が Actions からの取得を 403 で拒否し続けることがあるため。
- 有効化: 環境変数 `CLOUDFLARE_API_TOKEN` と `CLOUDFLARE_ACCOUNT_ID` が両方あるときだけ。`data update` は GitHub Secrets（同名）から該当ステップの `env` にだけ渡す。未設定なら従来どおり 403 で失敗する。
- 無料枠: ブラウザ時間は 1 日 10 分。1 ページ約 3 秒（画像・CSS 等を読まず `domcontentloaded` で打ち切る）。1 プロセスあたり、応答ヘッダー `X-Browser-Ms-Used` の累計が `MSDATA_BROWSER_RENDERING_MAX_SECONDS`（既定 480 秒。同日の他ステップ・手動実行の分を残す）に達するか、`MSDATA_BROWSER_RENDERING_MAX_PAGES`（既定 120 件。取得間隔と 429 の待機込みで 1 ページ約 16 秒のため、所要時間をジョブの 60 分に収める上限）に達したら打ち切る。取得間隔は `MSDATA_BROWSER_RENDERING_MIN_INTERVAL`（既定 10 秒）。429 は 1 回だけ待って取り直し、それも 429 ならその日の枠切れとみなして以降は取得しない。上限超過分は通常の取得失敗として扱い、前回の値を維持して次回以降に取り直す。使用ページ数・ブラウザ時間・上限による見送り数は `fetch_stats.json` の `browser_rendering_*` に残り、品質レポート経由で通知メール（差分なし・部分保留・マージ後）に載る。失敗率が `ATWIKI_QUALITY_MAX_FAILURE_RATE` を超えた日は、差分なしでも件名が【要対応】になる。月 1 の真全量（約 600 ページ）で詳細も 403 が続く場合は 1 回で取り切れず、残りは翌日以降の差分取得が `stale_detail_cache` として拾う（既知の制約）。直接取得が全件 403 になる日と通る日があり、`data update` の `Log runner egress IP` ステップが Cloudflare から見た接続元（`runner egress: ip=… colo=…`）をログに残す。403 の多寡と突き合わせて、拒否が接続元で決まるかを切り分けるための記録。
- 不正な数値の扱い: `MSDATA_BROWSER_RENDERING_MAX_PAGES` / `MSDATA_BROWSER_RENDERING_MAX_SECONDS` / `MSDATA_BROWSER_RENDERING_MIN_INTERVAL` が数値として読めない、または非有限値（`inf` / `nan`）のときは、警告を出して既定値を使う（`int()` 変換や `time.sleep` の例外で取得処理ごと落とさないため）。429 の `Retry-After` が数値でない・非有限のときは既定の待機（20 秒）で 1 回だけ取り直す。有限値の扱いは変えない。`tests/test_browser_rendering.py` で `inf` / `-inf` / `nan` / `1e999` を検証する。
- 代替取得した HTML も `cache/html` に保存し、メタに `fetched_via: browser_rendering` を記録する。統計は直接取得の 403 を `failures`、代替取得の成功を `status_200` に数える。チャレンジ画面が返った場合は本文として保存せず失敗にする。
- トークン・アカウント ID とエラー出力の扱いは [AGENTS.md](../AGENTS.md#スクレイピングとデータ仕様) に従う。

### 取得計測と解析失敗の記録

- 取得計測: 実行ごとに `cache/fetch_stats.json` へフェーズ別（index/details）のリクエスト数・200/304件数・失敗数・受信バイト数・所要秒数を記録。`reports/YYYY/MM/atwiki_quality_YYYYMMDD.json` の `fetch` セクションに転記され、負荷削減の検証に使う。`body_bytes` は Content-Encoding 展開後のボディ長（実転送量は圧縮分小さい。実行間の相対比較には影響なし）。index フェーズ書き込み時に前回実行分をリセットする。
- 詳細ページの解析失敗は URL ごとに前回と今回の取得記録を比較する。取得後に抽出が 0 件（`parse_status=failed`）または解析例外（`failure_stage=parse_failed`）が 2 回以上続くと、`cache/detail_fetch_state.json` に `repeated_parse_failure: true` を記録する。同一実行の重複 URL は 1 回とし、取得失敗・解析省略・解析成功で連続判定をリセットする。今回の対象外の機体は前回の記録を維持し、通知には含めない。

## データ構造と抽出・正規化

MS名の正本（index）・データ構造・必須項目は [AGENTS.md](../AGENTS.md#スクレイピングとデータ仕様) にあります。

- 行見出しの軽正規化: 余白圧縮、半角()注記のみ除去（全角（）は保持）。行見出しの照合時に半角の山括弧（`<通常時>`、`<変形時>` など）を全角に揃え、取得元抜粋は原文を残す。FIELD_MAP で正規キーへ、KEY_ALIASES で誤記キー（射撃補則/射撃補生→射撃補正 等）を補正。
- 環境別の通常スピード: `スピード（地上）＜通常時＞` は必須の `スピード`、`スピード（宇宙）＜通常時＞` は任意の `スピード_宇宙_通常時` に対応させる。ここでの `(地上)`・`(宇宙)` は半角でも保持する。LVごとに表の値を使い、宇宙値から基本値を補完せず、スキルの加算もしない。宇宙値も数値の増減を監査する。行順・表記揺れ・空欄・取得元抜粋は `tests/test_invariants_environment_speed.py` で検証する。
- 旋回値: `78（盾装備時：75.7）` → 先頭整数（78）を採用。
- 出撃可否・環境適正: atwiki 固有ID（`label_sortie_*`, `label_env_*`）を最優先で解析。不明時は旋回項目の有無から補完。宇宙専用/地上専用で単一見出しが逆側にある場合は適切側へ寄せ替え（実装: `ms_data/scraping/deployment.py`。補完・寄せ替えは取得時と正規化時の両方で適用）。
- fullst（強化リスト）: `[{name, level, points?}]`。「MSレベル毎必要強化値」に数値がある行のみ採用。高Lv未掲載は直前Lvで補完（`points: null`）。「強行出撃」は `-`/空欄でも `points: null` で生成。
- MS名の正規化: `[]`→`［］`、`II/III`→`Ⅱ/Ⅲ`、`Z/ZZ`→`Ζ/ΖΖ`（ガンダム直前のみ）、`Ｖ`→`V`。
- PC版のみの機体（index未収載）は例外として維持（監査では msData のみとして残る想定）。

## 兵装名の一覧（`data/weapons.json`）

- `msData.json` とは別配布（受け手が使わないデータを `msData.json` に混ぜないため）。`ms_data/scraping/weapons.py` が機体ページの HTML から主兵装（include された「武器名 | LV | …」表の行見出し）と副兵装（「LV | …」表またはシールドの「（空） | LV1 | …」表が続く見出し）を、見出しの文言ではなく表の形で判別して抜き出す（「主兵装」「副兵装」の h2 が欠けるページがあるため）。範囲は `#pagetitle` 以降、h2「スキル情報」「強化リスト情報」「備考」の手前まで。キーは `ms_name`（index の `name`）/ `kind` / `category`（射撃・格闘、判別時のみ）/ `name`（ページ表記のまま）/ `levels` / `wiki_url`。レア度はページに無いため持たない。
- 更新: `ms_data/pipeline/update_weapons.py`（`update-weapons`）が `cache/html` にある機体ページだけを読み直して該当機体の行を差し替え、HTML が無い機体は既存の行を残す（atwiki への追加取得なし）。兵装を1件も読めなかったページ・200 以外のページは既存の行を維持。`msData.json` に無い機体は読み直さない（index に名前だけ載った新規ページは雛形のままのことがあり、雛形の「副兵装1」「シールド名」などを実データとして配らないため。機体が `msData.json` に入った回から兵装も入る）。index から消えた機体は削除するが、既存機体数の 5%（最低5件）を超える場合は解析欠けとみなして削除を見送る。
- `data update` では msData.json の差分がある日だけ `weapons` ステップで更新し、同じ PR に相乗りさせる（`continue-on-error`、失敗時は前回の一覧を維持）。msData.json の差分がない日に取得したページの兵装変化は持ち越されず、月1の全量取得（全ページ再読込）で追いつく。`auto_ci_approval.EXTRA_DATA_FILES` で msData.json と同時の場合のみ CI 自動承認の対象。検証は `validate-weapons`（`ci` に含む）。

## カスタムパーツ一覧（`data/custom_parts.json`）

- 配布中の `msData.json` に未使用データを混ぜないため別ファイルで管理する（本人方針 2026-11-08）。1要素 = パーツ1種類の1LV で、`name`（名称）・`level`（LV）・`rarity`（レア度＝☆の数）・`category`（系統: 攻撃系/防御系/移動系/補助系/特殊系）・`wiki_url`（出典URL）を持つ。キー名は `data/weapons.json` と揃えて英語、値はページの表記のまま日本語。スキーマは `schema/custom_parts.schema.json`。
- 取得元は atwiki pages/263（1ページに全系統）。`uv run python -m ms_data.tasks custom-parts`（`NO_NET` / `FORCE` / `TTL` 対応）で更新し、`validate-custom-parts` で検証する（`ci` にも含む）。
- 解析は rowspan/colspan を展開して行い、系統見出しの欠落・LV/レア度の書式違い・名称+LV の重複・前回件数の80%未満への急減は、黙って捨てずに失敗として既存ファイルを維持する。
- 自動更新: `data update` で msData.json に差分がある日だけ1ページ取得し、同じ自動更新 PR に相乗りさせる（パーツのみの差分では PR を作らない。次に msData の差分が出た日に反映される）。失敗は `continue-on-error` で msData 更新を止めず、PR 本文の「カスタムパーツ一覧」に件数・追加/削除/変更数を出す。CI 実行承認の許可ファイルは `ms_data/gh/review/auto_ci_approval.py` の `EXTRA_DATA_FILES`（msData.json と同時の場合のみ許可）。

## 取得元抜粋での `fullst` の照合

- 取得元抜粋の `fullst` は、保存HTMLを既存の強化リストパーサーで直接解析した機体LV別の公開形式と採用値を、順序・同名重複・強化Lv・必要強化値を含めて比較・表示する。`fullst` の比較前後・取得元・全LV明細は全項目を省略せず表示する。監査側だけを対象とし、前LV補完を直接記載として扱わない。直接行欠損とHTML欠損は従来の区別を保つ。この照合を変えるときの回帰検証は、最小fixtureの一致・不一致・欠損・補完値と、Python 3.11・固定依存の総合CIを使う。機体値・過去監査レポート・抽出/補完ルール・ワークフロー稼働設定は変更しない。
- 新規LVの `fullst` は前LV補完を見落とさないよう、取得元に直接行がなくても「表に行なし」として抜粋・集計する。PR本文の件数上限を超える場合はこの行を優先し、全件はレポートに残す。他項目の省略条件は維持する。新規LVの補完値と本文上限を組み合わせた回帰テストで確認する。
