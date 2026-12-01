# 導入・運用・復旧手順

すべてユーザー権限で行う（sudo 不要）。前提: Ubuntu、Python 3.12 以上（`python3-venv`）、ユーザーの linger が有効。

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
systemctl --user enable --now kazami-collect.timer kazami-backup.timer
systemctl --user list-timers 'kazami-*'
```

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
systemctl --user stop kazami-collect.timer kazami-backup.timer
kazami list-backups
kazami restore ~/.local/share/kazami/backups/kazami-YYYYMMDDTHHMMSS.sqlite3.gz --force
kazami status
systemctl --user start kazami-collect.timer kazami-backup.timer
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
| ディスク逼迫 | `KAZAMI_RAW_DIR=off` で原データ保存を止める。バックアップの保持数を減らす |

## アンインストール

```bash
systemctl --user disable --now kazami-collect.timer kazami-backup.timer
rm ~/.config/systemd/user/kazami-*.{service,timer}
systemctl --user daemon-reload
# データ（~/.local/share/kazami）と設定（~/.config/kazami）は必要に応じて手動で削除
```
