"""DB 백업. 손으로 쓴 일지는 다시 받을 수 없으니 매일 한 벌씩 남깁니다.

data/backups/journal-YYYY-MM-DD.db  (최근 KEEP개 보관)
"""
import sqlite3
import threading
import time
from datetime import datetime
from pathlib import Path

from . import config

KEEP = 14


def backup_dir() -> Path:
    d = config.DB_PATH.parent / "backups"
    d.mkdir(parents=True, exist_ok=True)
    return d


def make_copy(dest: Path) -> Path:
    """쓰는 중에도 안전한 SQLite 온라인 백업."""
    src = sqlite3.connect(config.DB_PATH)
    try:
        out = sqlite3.connect(dest)
        with out:
            src.backup(out)
        out.close()
    finally:
        src.close()
    return dest


def daily() -> Path | None:
    if not config.DB_PATH.exists():
        return None
    today = datetime.now(config.TZ).strftime("%Y-%m-%d")
    dest = backup_dir() / f"journal-{today}.db"
    if not dest.exists():
        tmp = dest.with_suffix(".tmp")
        make_copy(tmp)
        tmp.replace(dest)
    files = sorted(backup_dir().glob("journal-*.db"))
    for old in files[:-KEEP]:
        old.unlink(missing_ok=True)
    return dest


def latest() -> dict | None:
    files = sorted(backup_dir().glob("journal-*.db"))
    if not files:
        return None
    f = files[-1]
    return {"name": f.name, "size": f.stat().st_size, "count": len(files), "mtime": int(f.stat().st_mtime)}


def loop(stop: threading.Event) -> None:
    while True:
        try:
            daily()
        except Exception as e:  # 디스크 문제 등 — 다음 시간에 다시
            print("backup failed:", e)
        if stop.wait(timeout=3600):
            return
