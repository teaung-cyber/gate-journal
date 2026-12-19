"""Gate.io → 로컬 DB 동기화.

    python -m app.sync            # 마지막 동기화 이후 새 포지션
    python -m app.sync --days 180 # 최근 180일 전체 다시 받기
"""
import argparse
import json
import time
from datetime import datetime

from . import config, db
from .gate import GateClient, GateError

DAY = 86400
WINDOW = 30 * DAY  # API 조회 구간 단위


def position_id(p: dict) -> str:
    return f"{p['contract']}-{int(p['first_open_time'])}-{int(p['time'])}"


def candle_ranges(open_t: int, close_t: int, now: int) -> dict[str, tuple[int, int]]:
    """차트별로 진입 전후 얼마나 보여줄지."""
    return {
        "7d": (open_t - 104 * 7 * DAY, min(close_t + 8 * 7 * DAY, now)),
        "1d": (open_t - 180 * DAY, min(close_t + 20 * DAY, now)),
        "15m": (open_t - 24 * 3600, min(close_t + 8 * 3600, now)),
    }


def local_day(ts: float) -> str:
    return datetime.fromtimestamp(ts, config.TZ).strftime("%Y-%m-%d")


def sync(days: int | None = None, log=print) -> dict:
    gate = GateClient()
    now = int(time.time())
    with db.session() as conn:
        last = db.get_setting(conn, "last_sync")
        start = now - days * DAY if days else (last - DAY if last else now - 90 * DAY)

        multipliers = {c["name"]: float(c.get("quanto_multiplier") or 1) for c in gate.contracts()}

        # 1) 청산된 포지션
        closed: list[dict] = []
        t = start
        while t < now:
            closed += gate.position_close(t, min(t + WINDOW, now))
            t += WINDOW
        log(f"청산 포지션 {len(closed)}건 조회")

        new_count = 0
        for p in closed:
            pid = position_id(p)
            exists = conn.execute("SELECT 1 FROM positions WHERE id=?", (pid,)).fetchone()
            side = p["side"]
            long_px, short_px = float(p.get("long_price") or 0), float(p.get("short_price") or 0)
            entry, exit_ = (long_px, short_px) if side == "long" else (short_px, long_px)
            row = (
                pid, p["contract"], side, int(p["first_open_time"]), int(p["time"]),
                entry, exit_, float(p.get("max_size") or 0), multipliers.get(p["contract"], 1.0),
                float(p.get("pnl") or 0), float(p.get("pnl_pnl") or 0),
                float(p.get("pnl_fee") or 0), float(p.get("pnl_fund") or 0),
                json.dumps(p),
            )
            conn.execute(
                """INSERT INTO positions VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                   ON CONFLICT(id) DO UPDATE SET raw=excluded.raw, pnl=excluded.pnl""",
                row,
            )
            if exists:
                continue
            new_count += 1
            open_t, close_t = int(p["first_open_time"]), int(p["time"])
            log(f"  + {p['contract']} {side} {local_day(open_t)}")

            # 2) 체결 내역 (분할 진입/청산 마커)
            try:
                for f in gate.my_trades(p["contract"], open_t - 2, close_t + 2):
                    conn.execute(
                        "INSERT OR IGNORE INTO fills VALUES (?,?,?,?)",
                        (pid, float(f["create_time"]), float(f["size"]), float(f["price"])),
                    )
            except GateError as e:
                log(f"    체결 내역 실패: {e}")

            # 3) 차트 스냅샷 (주봉/일봉/15분봉)
            for interval, (a, b) in candle_ranges(open_t, close_t, now).items():
                try:
                    data = gate.candles(p["contract"], interval, a, b)
                except GateError as e:
                    log(f"    {interval} 캔들 실패: {e}")
                    data = []
                conn.execute(
                    "INSERT OR REPLACE INTO candles VALUES (?,?,?)",
                    (pid, interval, json.dumps(data, separators=(",", ":"))),
                )

        # 4) 일간 수익률 계산용 — 그날 시작 잔고
        diag = {"t": now, "book_entries": None, "book_error": None, "equity": None, "equity_error": None}
        try:
            acc = gate.account()
            diag["equity"] = float(acc.get("total") or 0)
            db.set_setting(conn, "equity_snapshot", {"t": now, "total": diag["equity"]})
        except GateError as e:
            diag["equity_error"] = str(e)[:300]
        try:
            book: list[dict] = []
            t = start
            while t < now:
                book += gate.account_book(t, min(t + WINDOW, now))
                t += WINDOW
            book.sort(key=lambda e: float(e["time"]))
            diag["book_entries"] = len(book)
            if not book:
                log("잔고 내역이 비어 있습니다 → 수익률은 현재 잔고 기준 추정치로 표시합니다")
            seen: set[str] = set()
            for e in book:
                d = local_day(float(e["time"]))
                if d in seen:
                    continue
                seen.add(d)
                start_bal = float(e["balance"]) - float(e["change"])
                conn.execute(
                    "INSERT OR REPLACE INTO daily_balance VALUES (?,?)", (d, start_bal)
                )
        except GateError as e:
            diag["book_error"] = str(e)[:300]
            log(f"잔고 내역 실패 → 수익률은 현재 잔고 기준 추정치로 표시합니다: {e}")
        db.set_setting(conn, "balance_diag", diag)

        db.set_setting(conn, "last_sync", now)
    log(f"완료: 새 포지션 {new_count}건")
    return {"fetched": len(closed), "new": new_count}


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--days", type=int, default=None, help="최근 N일 다시 받기")
    sync(ap.parse_args().days)
