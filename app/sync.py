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


INTERVALS = ("7d", "1d", "15m", "5m", "1m")
# Gate 는 각 간격의 최근 10000개 캔들만 줍니다 → 1분봉 ≈ 6.9일, 5분봉 ≈ 34일 전까지만 받을 수 있음
HISTORY_LIMIT = {"1m": 9900 * 60, "5m": 9900 * 300}


def candle_ranges(open_t: int, close_t: int, now: int) -> dict[str, list[tuple[int, int]]]:
    """차트별로 진입 전후 얼마나 보여줄지. 오래 들고 있던 1분봉은 진입 쪽 + 청산 쪽 두 구간만."""
    one_min = [(open_t - 2 * 3600, min(close_t + 3600, now))]
    if close_t - open_t > 2 * DAY:
        one_min = [(open_t - 2 * 3600, open_t + DAY), (close_t - DAY, min(close_t + 3600, now))]
    return {
        "7d": [(open_t - 104 * 7 * DAY, min(close_t + 8 * 7 * DAY, now))],
        "1d": [(open_t - 180 * DAY, min(close_t + 20 * DAY, now))],
        "15m": [(open_t - 24 * 3600, min(close_t + 8 * 3600, now))],
        "5m": [(open_t - 8 * 3600, min(close_t + 3 * 3600, now))],
        "1m": one_min,
    }


def store_candles(conn, gate, pid: str, contract: str, open_t: int, close_t: int, now: int,
                  intervals=INTERVALS, log=print) -> None:
    ranges = candle_ranges(open_t, close_t, now)
    for interval in intervals:
        data: dict[int, dict] = {}
        try:
            for a, b in ranges[interval]:
                for c in gate.candles(contract, interval, a, b):
                    data[c["t"]] = c
        except GateError as e:
            log(f"    {interval} 캔들 실패: {e}")
        conn.execute(
            "INSERT OR REPLACE INTO candles VALUES (?,?,?)",
            (pid, interval, json.dumps([data[k] for k in sorted(data)], separators=(",", ":"))),
        )


def backfill_short_intervals(conn, gate, now: int, log=print, limit: int = 80) -> int:
    """1분·5분봉이 없는 최근 포지션에 채워 넣기 (기능 추가 전에 받은 포지션용). 한 번에 limit건까지."""
    done = 0
    for interval in ("5m", "1m"):
        oldest = now - HISTORY_LIMIT[interval] + 3 * 3600
        rows = conn.execute(
            """SELECT id, contract, open_time, close_time FROM positions p
               WHERE open_time >= ? AND NOT EXISTS
                 (SELECT 1 FROM candles c WHERE c.position_id=p.id AND c.interval=?)
               ORDER BY close_time DESC""",
            (oldest, interval),
        ).fetchall()
        for r in rows:
            if done >= limit:
                return done
            store_candles(conn, gate, r["id"], r["contract"], r["open_time"], r["close_time"], now, (interval,), log)
            done += 1
    if done:
        log(f"1분·5분봉 채우기: {done}건")
    return done


def local_day(ts: float) -> str:
    return datetime.fromtimestamp(ts, config.TZ).strftime("%Y-%m-%d")


def sync(days: int | None = None, log=print) -> dict:
    """모든 게이트 계정을 차례로 동기화. 한 계정이 실패해도 나머지는 계속."""
    from . import accounts

    now = int(time.time())
    with db.session() as conn:
        accs = [a for a in accounts.all_accounts(conn, with_keys=True) if a["key"] and a["secret"]]
    if not accs:
        raise GateError("게이트 API 키가 없습니다. 설정에서 키를 넣어 주세요.")
    multi = len(accs) > 1
    public = accounts.client(accs[0])
    multipliers = {c["name"]: float(c.get("quanto_multiplier") or 1) for c in public.contracts()}
    fetched = new = 0
    errors = []
    for acc in accs:
        say = (lambda m, n=acc["name"]: log(f"[{n}] {m}")) if multi else log
        try:
            r = _sync_account(acc, accounts.client(acc), days, now, multipliers, say)
            fetched += r["fetched"]
            new += r["new"]
        except GateError as e:
            errors.append(f"{acc['name']}: {e}")
            say(f"실패: {e}")
    if len(errors) == len(accs):
        raise GateError(errors[0] if len(errors) == 1 else " / ".join(errors))
    with db.session() as conn:
        db.set_setting(conn, "last_sync", now)
        db.set_setting(conn, "sync_errors", errors)
    log(f"완료: 새 포지션 {new}건" + (f" (실패한 계정 {len(errors)}개)" if errors else ""))
    return {"fetched": fetched, "new": new, "errors": errors}


def _sync_account(acc: dict, gate: GateClient, days: int | None, now: int, multipliers: dict, log) -> dict:
    from . import accounts

    aid = acc["id"]
    K = lambda base: accounts.setting_key(base, aid)  # noqa: E731
    with db.session() as conn:
        last = db.get_setting(conn, K("last_sync_acct")) or (db.get_setting(conn, "last_sync") if aid == accounts.MAIN else None)
        start = now - days * DAY if days else (last - DAY if last else now - 180 * DAY)

        # 1) 청산된 포지션
        closed: list[dict] = []
        t = start
        while t < now:
            closed += gate.position_close(t, min(t + WINDOW, now))
            t += WINDOW
        log(f"청산 포지션 {len(closed)}건 조회")

        new_count = 0
        new_ids: list[str] = []
        for p in closed:
            pid = position_id(p) if aid == accounts.MAIN else f"{aid}:{position_id(p)}"
            exists = conn.execute("SELECT 1 FROM positions WHERE id=?", (pid,)).fetchone()
            side = p["side"]
            long_px, short_px = float(p.get("long_price") or 0), float(p.get("short_price") or 0)
            entry, exit_ = (long_px, short_px) if side == "long" else (short_px, long_px)
            row = (
                pid, p["contract"], side, int(p["first_open_time"]), int(p["time"]),
                entry, exit_, float(p.get("max_size") or 0), multipliers.get(p["contract"], 1.0),
                float(p.get("pnl") or 0), float(p.get("pnl_pnl") or 0),
                float(p.get("pnl_fee") or 0), float(p.get("pnl_fund") or 0),
                json.dumps(p), aid,
            )
            conn.execute(
                """INSERT INTO positions(id, contract, side, open_time, close_time, entry_price, exit_price, max_size,
                                         multiplier, pnl, pnl_pnl, pnl_fee, pnl_fund, raw, account)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                   ON CONFLICT(id) DO UPDATE SET raw=excluded.raw, pnl=excluded.pnl""",
                row,
            )
            if exists:
                continue
            new_count += 1
            new_ids.append(pid)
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

            # 3) 차트 스냅샷 (주봉/일봉/15분/5분/1분봉)
            store_candles(conn, gate, pid, p["contract"], open_t, close_t, now, log=log)
            conn.commit()

        # 3-0) 새 포지션 매매자 자동 분류 (설정의 규칙대로)
        from . import users

        if new_ids:
            n = users.apply_auto_assign(conn, new_ids)
            if n:
                log(f"매매자 자동 분류: {n}건")

        # 3-0b) 손절/익절 주문 연결 (처음 한 번은 90일치)
        from . import protect

        try:
            backfilled = db.get_setting(conn, K("protect_backfilled"))
            since = (start - DAY) if backfilled else now - 90 * DAY
            orders = gate.price_orders_finished(since)
            n = protect.match(conn, orders, account=aid)
            db.set_setting(conn, K("protect_backfilled"), True)
            if n:
                log(f"손절/익절 주문 연결: {n}건")
        except GateError as e:
            log(f"손절/익절 주문 조회 실패 (차트에 손절선이 안 나올 수 있음): {e}")

        # 3-1) 예전에 받은 포지션에 1분·5분봉 채우기
        if aid == accounts.MAIN:
            backfill_short_intervals(conn, gate, now, log=log)
        conn.commit()

        # 4) 일간 수익률 계산용 — 그날 시작/끝 잔고
        diag = {"t": now, "book_entries": None, "book_error": None, "equity": None, "equity_error": None}
        try:
            acc_info = gate.account()
            diag["equity"] = float(acc_info.get("total") or 0)
            db.set_setting(conn, K("equity_snapshot"), {"t": now, "total": diag["equity"]})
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
            first: dict[str, float] = {}
            end: dict[str, float] = {}
            for e in book:
                d = local_day(float(e["time"]))
                first.setdefault(d, float(e["balance"]) - float(e["change"]))
                end[d] = float(e["balance"])
            for d in first:
                if aid == accounts.MAIN:
                    conn.execute("INSERT OR REPLACE INTO daily_balance VALUES (?,?)", (d, first[d]))
                conn.execute("INSERT OR REPLACE INTO acct_balance VALUES (?,?,?,?)", (aid, d, first[d], end[d]))
        except GateError as e:
            diag["book_error"] = str(e)[:300]
            log(f"잔고 내역 실패 → 수익률은 현재 잔고 기준 추정치로 표시합니다: {e}")
        db.set_setting(conn, K("balance_diag"), diag)
        db.set_setting(conn, K("last_sync_acct"), now)
    return {"fetched": len(closed), "new": new_count}


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--days", type=int, default=None, help="최근 N일 다시 받기")
    sync(ap.parse_args().days)
