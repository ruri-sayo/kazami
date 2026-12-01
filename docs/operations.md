# 導入・運用・復旧手順

すべてユーザー権限で行う（sudo 不要）。前提: Ubuntu、Python 3.12 以上（`python3-venv`）、Node.js 20.19 以上（画面のビルド用）、ユーザーの linger が有効。

## 導入

```bash
git clone https://github.com/ruri-sayo/kazami.git ~/apps/kazami
cd ~/apps/kazami
deploy/install.sh            # venv作成・依存導入・設定ファイル作成・DB初期化・unit配置
```

設定は `~/.config/kazami/kazami.env`（権限600）。既定のままで動く。
データの既定の置き場は `~/.local/share/kazami/`（`kazami.sqlite3`、`raw/`、`backups/`）。

初回の取得と旧DBの取り込み:

```bash
set -a; source ~/.config/kazami/kazami.env; set +a
K=~/apps/kazami/backend/.venv/bin/kazami
$K refresh-stations
$K collect --no-wait          # 約1週間分を補完（1時刻ごとに1秒あけるので数分かかる）
$K import-legacy --hokkaido ~/Hokkaido_snow.db --uwano ~/weather_history.db
$K status
```

旧DBは読み取り専用で開くので、旧スクリプトの動作には影響しない。

タイマーの有効化:

```bash
systemctl --user enable --now kazami-collect.timer kazami-daily.timer kazami-backup.timer kazami-web.service
systemctl --user list-timers 'kazami-*'
```

`deploy/install.sh --enable` でも同じことを行う。

| unit | 時刻 | 内容 |
|---|---|---|
| `kazami-collect.timer` | 毎時 :10 | 全国の毎正時の値（終了後に `kazami-notify.service`） |
| `kazami-daily.timer` | 毎日 00:40 | 前日の日別値（日最大瞬間風速・日最高/最低気温）。約920地点で約16分 |
| `kazami-backup.timer` | 毎日 03:40 | DB のバックアップ |
| `kazami-web.service` | 常駐 | Web ダッシュボード（127.0.0.1:8090） |

## Web ダッシュボード

`kazami serve` がループバック（127.0.0.1:8090）で API と画面（`frontend/dist`）を配信する。
ループバック以外のアドレスでは起動しない。tailnet 内への公開は Tailscale Serve で行う（Funnel は使わない）。

```bash
tailscale serve status                                  # 既存の設定を確認（上書きしない）
tailscale serve --bg --https=443 http://127.0.0.1:8090  # tailnet 内にだけ HTTPS で公開
```

`tailscale serve` に権限が要る環境では `sudo tailscale set --operator=$USER` を一度だけ本人が実行する。
公開をやめるときは `tailscale serve --https=443 off`。

DB は読み取り専用で開くので、Web から観測データを書き換えることはない。画面の作り直しは
`cd ~/apps/kazami/frontend && npm ci && npm run build`（install.sh が行う）。
API の一覧は `/api/docs`。死活監視には `/api/health`（最新観測が3時間以内なら 200、それ以外は 503）。

## Discord 定点通知

設定・文面・旧通知からの切り替え手順は [notifications.md](notifications.md)。
通知は収集の後に自動で実行される（`kazami-notify.service`）。`KAZAMI_NOTIFY_SEND=1` にするまでは投稿しない。

## 更新

```bash
cd ~/apps/kazami && git pull --ff-only && deploy/install.sh
```

DBのマイグレーションは install.sh（`kazami init-db`）と各コマンドの起動時に自動で行われる。
スキーマを変える更新の前にはバックアップを取る（`kazami backup`）。

## 日常の確認

```bash
kazami status                                   # 最終取得・成功率・項目別の値なし件数・直近のエラー
journalctl --user -u kazami-collect --since today
journalctl --user -u kazami-daily --since yesterday
journalctl --user -u kazami-web -n 50
systemctl --user status kazami-collect.service  # 対象時刻を取れなかった回は failed になる
```

`kazami collect` の終了コード: 0 = 今回の正時を取得、1 = 取得できず、75 = 別の収集が実行中。
取れなかった時刻は、気象庁の公開範囲（約1週間）内なら次回以降に自動で補完される。

## バックアップ

- `kazami-backup.timer` が毎日 03:40 に `~/.local/share/kazami/backups/kazami-<日時>.sqlite3.gz` を作る。
- SQLite のオンラインバックアップで取り、整合性検査（integrity_check）を通したものだけを保存する。
- 保持数は `KAZAMI_BACKUP_KEEP`（既定14）。同じディスク上にあるため、別媒体への複製は別途行うこと。

## 復元

```bash
systemctl --user stop kazami-collect.timer kazami-daily.timer kazami-backup.timer kazami-web.service
kazami list-backups
kazami restore ~/.local/share/kazami/backups/kazami-YYYYMMDDTHHMMSS.sqlite3.gz --force
kazami status
systemctl --user start kazami-collect.timer kazami-daily.timer kazami-backup.timer kazami-web.service
```

`--force` を付けると、現在のDBは削除せず `kazami.sqlite3.pre-restore-<日時>`（-wal/-shm も同様）に退避する。
別の場所に展開して中身を確かめるだけなら `--target /tmp/check.sqlite3` を使う。
復元後、バックアップ時刻以降の欠けは、約1週間以内なら次回の収集で自動補完される。

## 障害時

| 症状 | 確認・対処 |
|---|---|
| `failed` が続く | `kazami status` の直近のエラーを見る。HTTP 5xx・通信エラーは自動再試行される。形式エラーは気象庁の形式変更の可能性があるため `backend/src/kazami/jma/` を確認 |
| 今回の正時が「公開待ちを打ち切り」 | 気象庁側の遅延。次回の実行で補完される |
| 404 が続く時刻 | 3回で補完をあきらめる（公開範囲外とみなす）。`kazami collect --no-wait --backfill-hours N` で個別に再試行可 |
| サーバ再起動後 | タイマーは `Persistent=true` のため、止まっていた間の回を起動後に1回実行し、欠けた時刻を補完する |
| 日別値が欠ける | `kazami-daily` は未取得（success でない）日を直近 `KAZAMI_DAILY_BACKFILL_DAYS`（既定7）日分まで遡って取り直す。個別には `kazami collect-daily --date YYYY-MM-DD` |
| 画面が開かない | `systemctl --user status kazami-web`（`Restart=always` で自動再起動）。`curl -s 127.0.0.1:8090/api/health`。tailnet から見えないときは `tailscale serve status` |
| ディスク逼迫 | `KAZAMI_RAW_DIR=off` で原データ保存を止める。バックアップの保持数を減らす |

## アンインストール

```bash
tailscale serve --https=443 off
systemctl --user disable --now kazami-collect.timer kazami-daily.timer kazami-backup.timer kazami-web.service
rm ~/.config/systemd/user/kazami-*.{service,timer}
systemctl --user daemon-reload
# データ（~/.local/share/kazami）と設定（~/.config/kazami）は必要に応じて手動で削除
```
