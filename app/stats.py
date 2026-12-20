"""매매 통계: 어디서 벌고 어디서 잃는지."""
from collections import defaultdict
from datetime import datetime

from . import config


def _bucket_hold(sec: float) -> str:
    m = sec / 60
    if m < 15:
        return "15분 미만"
    if m < 60:
        return "15분~1시간"
    if m < 240:
        return "1~4시간"
    if m < 1440:
        return "4~24시간"
    return "1일 이상"


HOLD_ORDER = ["15분 미만", "15분~1시간", "1~4시간", "4~24시간", "1일 이상"]


def _agg(rows):
    n = len(rows)
    wins = [r["pnl"] for r in rows if r["pnl"] > 0]
    losses = [r["pnl"] for r in rows if r["pnl"] <= 0]
    gross_win, gross_loss = sum(wins), -sum(losses)
    return {
        "trades": n,
        "wins": len(wins),
        "win_rate": len(wins) / n * 100 if n else None,
        "pnl": sum(r["pnl"] for r in rows),
        "avg": sum(r["pnl"] for r in rows) / n if n else None,
        "avg_win": gross_win / len(wins) if wins else None,
        "avg_loss": -gross_loss / len(losses) if losses else None,
        "profit_factor": gross_win / gross_loss if gross_loss > 0 else None,
    }


def compute(rows: list[dict]) -> dict:
    """rows: positions + trader/setup/tags/rating/has_journal."""
    rows = sorted(rows, key=lambda r: r["close_time"])
    overall = _agg(rows)
    # 연속 손실 / 최대 낙폭(실현 손익 누적 기준)
    streak = worst = 0
    peak = cum = mdd = 0.0
    for r in rows:
        streak = streak + 1 if r["pnl"] <= 0 else 0
        worst = max(worst, streak)
        cum += r["pnl"]
        peak = max(peak, cum)
        mdd = max(mdd, peak - cum)
    overall.update({
        "max_loss_streak": worst,
        "max_drawdown": mdd,
        "fees": sum(r["pnl_fee"] or 0 for r in rows),
        "funding": sum(r["pnl_fund"] or 0 for r in rows),
        "best": max((r["pnl"] for r in rows), default=None),
        "worst": min((r["pnl"] for r in rows), default=None),
    })

    def group(keyfn, order=None, min_n=1):
        g = defaultdict(list)
        for r in rows:
            for k in keyfn(r):
                g[k].append(r)
        out = [{"key": k, **_agg(v)} for k, v in g.items() if len(v) >= min_n]
        if order:
            out.sort(key=lambda x: order.index(x["key"]) if x["key"] in order else 99)
        else:
            out.sort(key=lambda x: x["pnl"])
        return out

    hour = lambda r: [f"{datetime.fromtimestamp(r['open_time'], config.TZ).hour:02d}시"]
    tags = lambda r: [t.strip() for t in (r.get("tags") or "").split(",") if t.strip()] or []
    return {
        "overall": overall,
        "by_trader": group(lambda r: [r.get("trader") or "미지정"]),
        "by_account": group(lambda r: [r.get("account_name") or "메인"]),
        "by_symbol": group(lambda r: [r["contract"].removesuffix("_USDT")]),
        "by_side": group(lambda r: ["롱" if r["side"] == "long" else "숏"], ["롱", "숏"]),
        "by_hour": group(hour, [f"{h:02d}시" for h in range(24)]),
        "by_hold": group(lambda r: [_bucket_hold(r["close_time"] - r["open_time"])], HOLD_ORDER),
        "by_setup": group(lambda r: [(r.get("setup") or "").strip()] if (r.get("setup") or "").strip() else []),
        "by_tag": group(tags),
        "by_journal": group(lambda r: ["일지 씀" if r.get("has_journal") else "일지 안 씀"], ["일지 씀", "일지 안 씀"]),
        "by_rating": group(lambda r: [f"★{r['rating']}"] if r.get("rating") else [], [f"★{i}" for i in range(1, 6)]),
    }
