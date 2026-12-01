# データ仕様（スキーマ v3）

DB は SQLite（WALモード）。スキーマ版は `PRAGMA user_version` で管理し、
`backend/src/kazami/db.py` の `MIGRATIONS` に追記していく。時刻はすべて JST の ISO 8601
（例 `2026-12-01T19:00:00+09:00`）。オフセットが固定なので文字列順がそのまま時刻順になる。

## stations（観測所）

| 列 | 内容 |
|---|---|
| `station_id` | 5桁の観測所番号（主キー） |
| `name_ja` / `name_kana` / `name_en` | 名称 |
| `station_type` | 気象庁の種別（A〜G） |
| `pref_number` | 観測所番号の先頭2桁 |
| `pref_name` / `area_name` / `region_name` | 都道府県 / 地域（北海道は「石狩地方」など） / 地方（予報の地方区分） |
| `lat` / `lon` / `alt_m` | 緯度・経度（度）・標高（m） |
| `elems` | 気象庁の観測項目コード（8桁、原文のまま） |
| `has_temp` ほか | elems から解読した観測項目の有無 |
| `active` | 最新の観測所一覧に載っていれば 1。消えた地点は削除せず 0 |
| `first_seen_at` / `last_seen_at` / `updated_at` | 初出・最終確認・最終変更 |

## observations（観測値）

主キーは `(station_id, observed_at)`（地点別の時系列検索用、WITHOUT ROWID）。
全国の同時刻検索用に `observed_at` の索引がある。

各項目は値列と品質フラグ列（`<項目>_aq`）の組:

| 値列 | 単位 | 気象庁キー |
|---|---|---|
| `temp` | ℃ | temp |
| `humidity` | % | humidity |
| `precip_1h` / `precip_3h` / `precip_24h` | mm（前1・3・24時間） | precipitation1h ほか |
| `wind_speed` | m/s（10分平均） | wind |
| `wind_dir` | 16方位コード（1=北北東 … 16=北、0=静穏） | windDirection |
| `sun_1h` | 時間（前1時間、0.0〜1.0） | sun1h |
| `snow_depth` | cm（積雪深） | snow |
| `snowfall_1h` / `_6h` / `_12h` / `_24h` | cm（気象庁が算出した降雪量） | snow1h ほか |
| `pressure` / `sea_level_pressure` | hPa（現地・海面） | pressure / normalPressure |

### 値と品質フラグの組み合わせ

| 値 | フラグ | 意味 |
|---|---|---|
| NULL | NULL | 未観測（その地点が観測していない項目、または品質フラグの無い値） |
| NULL | 数値 | 値なし（欠測など。フラグは原文のまま） |
| 数値 | 数値 | 観測値。0 は正常な 0 |
| 数値 | NULL | 旧スクリプト由来の値（`source` が `legacy_*`。品質フラグは記録されていない） |

積雪深を観測しない地点を 0cm として扱わないこと。ランキングなどで「正常値」に絞る場合は
`<項目>_aq = 0` を条件にする（フラグ 1・4 の扱いは未確定）。

`snowfall_*` は気象庁が積雪深の増加から算出した降雪量で、積雪深の差分とは別の値として保存している。

### メタ列

| 列 | 内容 |
|---|---|
| `source` | `jma_map`（気象庁の全国データ）／`legacy_hokkaido_bot`／`legacy_uwano_bot` |
| `fetched_at` | その値を取得した時刻（観測時刻とは別） |
| `updated_at` | 行を最後に変更した時刻。値が変わらない再取得では更新しない |

## observation_revisions（訂正履歴）

再取得で値またはフラグが変わったとき、変更前の行を JSON で退避する。
旧スクリプト由来の行を気象庁の値で置き換えた場合もここに残る。

## ingestion_logs（取得履歴）

1回の取得（時刻ごと・観測所一覧・旧DB取り込み）につき1行。

| 列 | 内容 |
|---|---|
| `run_id` | 1回の `kazami collect` 実行の識別子 |
| `kind` | `map` / `stations` / `legacy` / `daily`（日別値。`target_time` は日付 YYYY-MM-DD） |
| `target_time` | 対象の観測時刻 |
| `status` | `success` / `not_available`（404）/ `failed`（通信・形式エラー、公開待ちの打ち切り） |
| `http_status` / `attempts` | 最後のHTTPステータスと試行回数 |
| `latest_time` | その時点の気象庁の最新観測時刻 |
| `station_count` / `inserted` / `updated` / `unchanged` / `skipped` | 件数 |
| `message` | エラー内容など（秘密情報は含まない） |

## 通知（スキーマ v2）

設定の正本は `~/.config/kazami/notifications.toml`。`kazami notify` の実行ごとにDBへ同期する。

| テーブル | 内容 |
|---|---|
| `notification_groups` | グループID・見出し・Webhook の環境変数名（URL は保存しない）・メンション・有効/無効・日報の時刻・グラフ有無。設定から消えたグループは `in_config=0, enabled=0` |
| `notification_stations` | グループごとの地点と並び順・表示名 |
| `notification_logs` | 通知1件ごとの履歴。`kind`（hourly/daily）・`target_time`（観測時刻、日報は日付）・`status`（sent/failed/dry_run）・試行回数・送った本文・エラー。`status='sent'` は (group, kind, target_time) で一意＝二重送信防止 |

## daily_extremes（日別値、スキーマ v3）

気象庁が10分間隔の観測から求めた日別の極値。全国の map には瞬間風速が無いため、地点別の point ファイル
（`point/{地点}/{翌日}_00.json` の翌日0時＝当日24時のレコード）から1日1回取得する（`kazami collect-daily`）。
日界は気象庁と同じ 1時〜24時。気温か風を観測する稼働中の地点（約920）が対象。

| 列 | 内容 |
|---|---|
| `station_id`, `obs_date` | 主キー。`obs_date` は JST の日付 |
| `max_temp`, `max_temp_aq`, `max_temp_time` | 日最高気温・品質フラグ・起時（JST の HH:MM） |
| `min_temp`, `min_temp_aq`, `min_temp_time` | 日最低気温 |
| `gust`, `gust_aq`, `gust_dir`, `gust_time` | 日最大瞬間風速（m/s）・フラグ・風向（16方位、0=静穏）・起時 |
| `source` | `jma_point` |
| `fetched_at`, `updated_at` | 取得時刻と、値が変わったときだけ更新する変更時刻 |

起時は point ファイルでは UTC の時・分で届くため、+9時間して JST に直して保存する。
未観測・欠測は観測値と同じく NULL とフラグで区別する。毎正時の値から本システムが算出する
「毎正時からの日最高・最低」（Web の地点別ページ）とは別物で、一致しないことがある。

## 容量の目安

1,286地点 × 24時刻 ≈ 3.1万行/日、約1,130万行/年。2026-12 の実測で1行あたり約270バイト（索引込み）、
年間およそ 3GB。日別値は約920行/日。
原データ（gzip）は1時刻あたり数十KB。
