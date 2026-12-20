"""게이트 가격 조건 주문(포지션 TP/SL)을 포지션에 연결."""
import json


def _closes_side(o: dict) -> str | None:
    """이 주문이 정리하는 포지션 방향 (long/short)."""
    t = (o.get("order_type") or "").lower()
    if "long" in t:
        return "long"
    if "short" in t:
        return "short"
    ini = o.get("initial") or {}
    auto = (ini.get("auto_size") or "").lower()
    if auto in ("close_long", "close_short"):
        return auto.split("_")[1]
    try:
        size = float(ini.get("size") or 0)
    except (TypeError, ValueError):
        size = 0
    if size < 0:
        return "long"
    if size > 0:
        return "short"
    return None


def _pick(cands: list[dict], close_t: int) -> dict | None:
    if not cands:
        return None
    hit = [c for c in cands if c["hit"]]
    if hit:
        return max(hit, key=lambda c: c["t"])
    alive = [c for c in cands if c["finish"] >= close_t - 120]  # 청산 시점까지 살아 있던 주문
    return max(alive or cands, key=lambda c: c["t"])


def match(conn, orders: list[dict], only_missing: bool = True, account: str = "") -> int:
    """orders 를 각 포지션에 연결해 protect 테이블에 저장. 연결한 포지션 수를 돌려줌."""
    if not orders:
        return 0
    by_contract: dict[str, list[dict]] = {}
    for o in orders:
        c = (o.get("initial") or {}).get("contract") or o.get("contract")
        if c:
            by_contract.setdefault(c, []).append(o)
    lo = min(float(o.get("create_time") or 0) for o in orders)
    q = ("SELECT id, contract, side, open_time, close_time, entry_price FROM positions"
         " WHERE close_time >= ? AND COALESCE(account,'') = ?")
    if only_missing:
        q += " AND id NOT IN (SELECT position_id FROM protect WHERE sl IS NOT NULL OR tp IS NOT NULL)"
    n = 0
    for p in conn.execute(q, (lo, account)).fetchall():
        sl, tp = [], []
        for o in by_contract.get(p["contract"], []):
            t = float(o.get("create_time") or 0)
            if not (p["open_time"] - 60 <= t <= p["close_time"] + 5):
                continue
            if _closes_side(o) not in (None, p["side"]):
                continue
            try:
                price = float((o.get("trigger") or {}).get("price") or 0)
            except (TypeError, ValueError):
                continue
            if price <= 0 or not p["entry_price"]:
                continue
            c = {"price": price, "t": t, "finish": float(o.get("finish_time") or 0),
                 "hit": (o.get("finish_as") or o.get("status")) == "succeeded"}
            below = price < p["entry_price"]
            ((sl if below else tp) if p["side"] == "long" else (tp if below else sl)).append(c)
        if not sl and not tp:
            continue
        s, t = _pick(sl, p["close_time"]), _pick(tp, p["close_time"])
        detail = {"sl_history": [c["price"] for c in sorted(sl, key=lambda c: c["t"])],
                  "tp_history": [c["price"] for c in sorted(tp, key=lambda c: c["t"])]}
        conn.execute(
            "INSERT OR REPLACE INTO protect VALUES (?,?,?,?,?,?)",
            (p["id"], s and s["price"], t and t["price"], int(bool(s and s["hit"])), int(bool(t and t["hit"])),
             json.dumps(detail)),
        )
        n += 1
    return n
