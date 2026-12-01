"""SQLite のバックアップと復元。

バックアップは SQLite のオンラインバックアップAPIで一貫したコピーを取り、
integrity_check を通したものだけを gzip で保存する。収集中でも実行できる。
"""

from __future__ import annotations

import gzip
import os
import shutil
import sqlite3
from datetime import datetime
from pathlib import Path

from .timeutil import now_jst

BACKUP_GLOB = "kazami-*.sqlite3.gz"


class BackupError(RuntimeError):
    pass


def _integrity_ok(path: Path) -> str:
    conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    try:
        return conn.execute("PRAGMA integrity_check").fetchone()[0]
    finally:
        conn.close()


def create_backup(db_path: Path, backup_dir: Path, *, keep: int, now: datetime | None = None) -> Path:
    db_path, backup_dir = Path(db_path), Path(backup_dir)
    if not db_path.is_file():
        raise BackupError(f"DBがありません: {db_path}")
    backup_dir.mkdir(parents=True, exist_ok=True)
    os.chmod(backup_dir, 0o700)
    stamp = (now or now_jst()).strftime("%Y%m%dT%H%M%S")
    final = backup_dir / f"kazami-{stamp}.sqlite3.gz"
    tmp_db = backup_dir / f".kazami-{stamp}.sqlite3.tmp"
    tmp_gz = backup_dir / f".kazami-{stamp}.sqlite3.gz.tmp"
    try:
        src = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
        dst = sqlite3.connect(tmp_db)
        try:
            src.backup(dst)
        finally:
            dst.close()
            src.close()
        result = _integrity_ok(tmp_db)
        if result != "ok":
            raise BackupError(f"バックアップの整合性検査に失敗: {result}")
        with open(tmp_db, "rb") as fin, gzip.open(tmp_gz, "wb", compresslevel=6) as fout:
            shutil.copyfileobj(fin, fout, length=1024 * 1024)
        os.chmod(tmp_gz, 0o600)
        os.replace(tmp_gz, final)
    finally:
        for leftover in (tmp_db, tmp_gz):
            leftover.unlink(missing_ok=True)
    prune_backups(backup_dir, keep=keep)
    return final


def list_backups(backup_dir: Path) -> list[Path]:
    return sorted(Path(backup_dir).glob(BACKUP_GLOB))


def prune_backups(backup_dir: Path, *, keep: int) -> list[Path]:
    if keep < 1:
        raise ValueError("keep は1以上")
    backups = list_backups(backup_dir)
    removed = backups[:-keep]
    for path in removed:
        path.unlink()
    return removed


def restore_backup(backup_file: Path, target: Path, *, force: bool = False, now: datetime | None = None) -> Path | None:
    """バックアップを target に展開する。

    target が既にある場合は force=True のときだけ置き換え、元のDB（-wal/-shm含む）は
    <name>.pre-restore-<日時> として残す（削除はしない）。退避先のパスを返す。
    収集タイマーを止めてから実行すること。
    """
    backup_file, target = Path(backup_file), Path(target)
    if not backup_file.is_file():
        raise BackupError(f"バックアップがありません: {backup_file}")
    if target.exists() and not force:
        raise BackupError(f"{target} は既に存在します。置き換える場合は --force を指定してください")
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_name(target.name + ".restore.tmp")
    try:
        with gzip.open(backup_file, "rb") as fin, open(tmp, "wb") as fout:
            shutil.copyfileobj(fin, fout, length=1024 * 1024)
        result = _integrity_ok(tmp)
        if result != "ok":
            raise BackupError(f"展開したDBの整合性検査に失敗: {result}")
        moved_aside: Path | None = None
        if target.exists():
            stamp = (now or now_jst()).strftime("%Y%m%dT%H%M%S")
            moved_aside = target.with_name(f"{target.name}.pre-restore-{stamp}")
            os.replace(target, moved_aside)
            for suffix in ("-wal", "-shm"):
                side = target.with_name(target.name + suffix)
                if side.exists():
                    os.replace(side, moved_aside.with_name(moved_aside.name + suffix))
        os.chmod(tmp, 0o600)
        os.replace(tmp, target)
        return moved_aside
    finally:
        tmp.unlink(missing_ok=True)
