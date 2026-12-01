# かざみ（Kazami）

全国のアメダス観測データを毎時取得して蓄積し、気象の地理分布と時間変化を観察するための個人用システム。
天気予報ではなく、**実測値の観察・比較・分析**が目的。

## 現状

| Phase | 内容 | 状態 |
|---|---|---|
| 0 | 既存Bot・データ形式・サーバ環境の調査 | 完了（[docs/phase0-survey.md](docs/phase0-survey.md)） |
| 1 | 全国毎時収集・SQLite・品質管理・再試行・補完・systemd timer・バックアップ | 実装済み・稼働中 |
| 2 | Discord定点通知の共通基盤への移行（北海道11地点・兎和野高原） | 実装済み（旧通知からの切替は [docs/notifications.md](docs/notifications.md)） |
| 3 | FastAPI＋React ダッシュボード（Overview・Station・Ranking）、Tailscale Serve で限定公開 | 実装済み |
| 4 | 解析（時空間ヒートマップ・散布図・ヒストグラム・地方別箱ひげ図・相関）、日最大瞬間風速 | 実装済み |
| 5 | 運用状況ページ・死活監視・手順書 | 実装済み（[docs/report.md](docs/report.md)） |

## 構成

```
backend/            Python パッケージ kazami（収集・DB・CLI・API）
  src/kazami/jma/   気象庁データの取得と解釈（形式の知識はここだけに置く）
  src/kazami/notify/ Discord 定点通知（DBを読むだけで取得はしない）
  src/kazami/api/   Web API（FastAPI。DBは読み取り専用）
  tests/            自動テスト（fixtures は気象庁の実データの一部）
frontend/           Web 画面（React + TypeScript + Vite、地図 MapLibre GL＋地理院タイル、グラフ ECharts）
config/             通知設定の例（notifications.example.toml）
deploy/
  systemd/          ユーザー権限の systemd unit（収集 毎時:10→通知、日別値 00:40、バックアップ 03:40、Web 常駐）
  install.sh        インストール・更新スクリプト
docs/               調査結果・データ仕様・運用手順
.env.example        環境変数テンプレート
```

## 使い方

インストールと運用は [docs/operations.md](docs/operations.md) を参照。

```bash
cd ~/apps/kazami && deploy/install.sh --enable   # 導入・更新（sudo 不要）
kazami status                                     # 取得状況
```

主なコマンド（`backend/.venv/bin/kazami`）:

| コマンド | 内容 |
|---|---|
| `collect` | 毎時の全国データ取得（タイマーから実行。未取得時刻の補完を含む） |
| `collect-daily [--date D] [--days N]` | 日別値（日最大瞬間風速・日最高/最低気温）の取得 |
| `serve` | Web ダッシュボード（127.0.0.1:8090） |
| `refresh-stations` | 観測所一覧の取得 |
| `import-legacy --hokkaido DB --uwano DB` | 旧通知スクリプトのDBを取り込む |
| `backup` / `list-backups` / `restore` | バックアップと復元 |
| `notify [--dry-run\|--send\|--check]` | Discord 定点通知（収集の後に自動実行） |
| `status [--json]` | 最新観測時刻・取得成功率・項目別欠損・通知状況など |

## 開発

```bash
cd backend && uv sync && uv run pytest
cd frontend && npm ci && npm run dev   # 画面の開発（API は別に `uv run kazami serve`）
```

依存を変えたら `uv export --no-dev --no-emit-project --format requirements-txt -o requirements.lock` で
サーバ用の固定リストも更新する（サーバは uv なしで pip のハッシュ検証付きインストールを行う）。

## データの出典と加工

- 観測データ・観測所情報: **気象庁ホームページ「アメダス」**（https://www.jma.go.jp/bosai/amedas/）
  のWeb表示用データを毎時取得して利用している。
- 加工の内容: 正時の値だけを保存し、緯度経度を度に換算し、観測所番号から都道府県・地域を付与している。
  観測値そのものは変更していない（未観測と欠測は NULL として区別して保持し、補間や推定はしない）。
- 気象庁は値を訂正することがあるため、直近の時刻は取り直して更新し、置き換えた値は履歴に残している。
- Web表示用データは外部向けの仕様が保証されたAPIではなく、形式が変わる可能性がある。
- 利用規約: https://www.jma.go.jp/jma/kishou/info/coment.html
- 地図: 国土地理院「地理院タイル（淡色地図）」（https://maps.gsi.go.jp/development/ichiran.html）。
- Web 画面では出典と、ランキング・差分・集計値が本システムの算出であること（公式統計値ではないこと）を常に表示している。

## セキュリティ方針

- Webダッシュボードはループバック（127.0.0.1:8090）で待ち受け、Tailscale Serve で tailnet 内にのみ公開する。Funnel は使わない。
  検索エンジン向けには noindex を付けている。
- Webhook URL などの秘密情報は `~/.config/kazami/kazami.env`（権限600）にだけ置く。DB・原データ・ログはリポジトリに含めない。
