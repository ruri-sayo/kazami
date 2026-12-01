#!/usr/bin/env bash
# かざみ（Kazami）をユーザー権限でインストール・更新する。sudo は不要。
#
#   ~/apps/kazami で実行する想定（systemd unit が %h/apps/kazami を参照するため）。
#   使い方: deploy/install.sh [--enable]
#     --enable  収集・日別値・バックアップのタイマーと Web サービスを有効化して開始する
#
# 何度実行してもよい（venv の更新、unit の再配置、DBのマイグレーションのみ行う）。
set -euo pipefail

APP_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
EXPECTED_DIR="$HOME/apps/kazami"
VENV="$APP_DIR/backend/.venv"
CONFIG_DIR="$HOME/.config/kazami"
ENV_FILE="$CONFIG_DIR/kazami.env"
UNIT_DIR="$HOME/.config/systemd/user"
ENABLE=0
[[ "${1:-}" == "--enable" ]] && ENABLE=1

if [[ "$APP_DIR" != "$EXPECTED_DIR" ]]; then
  echo "警告: $APP_DIR にあります。systemd unit は $EXPECTED_DIR を参照します。" >&2
fi

echo "== Python 仮想環境"
if [[ ! -x "$VENV/bin/python" ]]; then
  python3 -m venv "$VENV"
fi
"$VENV/bin/python" -m pip install --quiet --upgrade pip
"$VENV/bin/python" -m pip install --quiet --require-hashes -r "$APP_DIR/backend/requirements.lock"
"$VENV/bin/python" -m pip install --quiet --no-deps --force-reinstall "$APP_DIR/backend"
"$VENV/bin/kazami" --version

echo "== Web フロントエンド（frontend/dist）"
if command -v npm >/dev/null 2>&1; then
  (cd "$APP_DIR/frontend" && npm ci --no-audit --no-fund --silent && npm run --silent build)
else
  echo "警告: npm が無いため frontend をビルドしません（API のみ動きます）" >&2
fi

echo "== 設定ファイル"
mkdir -p "$CONFIG_DIR"
chmod 700 "$CONFIG_DIR"
if [[ ! -f "$ENV_FILE" ]]; then
  install -m 600 "$APP_DIR/.env.example" "$ENV_FILE"
  echo "作成しました: $ENV_FILE"
else
  chmod 600 "$ENV_FILE"
  echo "既存の設定を使います: $ENV_FILE"
fi

NOTIFY_FILE="$CONFIG_DIR/notifications.toml"
if [[ ! -f "$NOTIFY_FILE" ]]; then
  install -m 600 "$APP_DIR/config/notifications.example.toml" "$NOTIFY_FILE"
  echo "作成しました: $NOTIFY_FILE"
fi

echo "== DB 初期化・マイグレーション"
set -a
# shellcheck disable=SC1090
source "$ENV_FILE"
set +a
"$VENV/bin/kazami" init-db

echo "== systemd user unit"
mkdir -p "$UNIT_DIR"
for unit in "$APP_DIR"/deploy/systemd/*.service "$APP_DIR"/deploy/systemd/*.timer; do
  install -m 644 "$unit" "$UNIT_DIR/"
done
systemctl --user daemon-reload

if [[ "$(loginctl show-user "$USER" -p Linger --value 2>/dev/null || true)" != "yes" ]]; then
  echo "注意: linger が無効です。ログアウト中もタイマーを動かすには次を実行してください:" >&2
  echo "  sudo loginctl enable-linger $USER" >&2
fi

if [[ $ENABLE -eq 1 ]]; then
  systemctl --user enable --now kazami-collect.timer kazami-daily.timer kazami-backup.timer kazami-web.service
fi
# Web が動いていれば新しいコード・画面を読み込ませる
if systemctl --user is-active --quiet kazami-web.service; then
  systemctl --user restart kazami-web.service
fi
systemctl --user list-timers 'kazami-*' --no-pager || true
echo "完了"
