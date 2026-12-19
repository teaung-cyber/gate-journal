"""코칭: 사람별 습관·패턴 찾기, 나아지고 있는지 추이, Claude 코칭 리포트."""
import json
import re
import time
from collections import defaultdict
from datetime import datetime, timedelta

from . import config, db, users

DAY = 86400
SCORE_RE = re.compile(r"과정\s*점수\s*[:：]?\s*(\d+(?:\.\d+)?)\s*/\s*10")


def process_score(text: str) -> float | None:
    m = SCORE_RE.search(text or "")
    return float(m.group(1)) if m else None


def load_rows(conn, since: int = 0, trader: str = "") -> list[dict]:
    """포지션 + 매매자 + 손절 정보 + 최신 리뷰의 과정 점수."""
    rows = conn.execute(
        """SELECT p.id, p.contract, p.side, p.open_time, p.close_time, p.entry_price, p.exit_price,
                  p.max_size, p.multiplier, p.pnl, p.pnl_fee,
                  COALESCE(j.trader,'') AS trader, j.sl_price, j.reason, j.reflection, j.emotion, j.tags, j.setup,
                  pr.sl AS g_sl, pr.sl_hit, pr.detail AS pr_detail,
                  (SELECT content FROM reviews r WHERE r.position_id=p.id ORDER BY created_at DESC LIMIT 1) AS review
           FROM positions p
           LEFT JOIN journals j ON j.position_id = p.id
           LEFT JOIN protect pr ON pr.position_id = p.id
           WHERE p.close_time >= ? ORDER BY p.open_time""",
        (since,),
    ).fetchall()
    out = []
    for r in rows:
        d = dict(r)
        if trader and d["trader"] != trader:
            continue
        d["notional"] = (d["entry_price"] or 0) * (d["max_size"] or 0) * (d["multiplier"] or 1)
        d["has_sl"] = bool(d["sl_price"] or d["g_sl"])
        hist = json.loads(d["pr_detail"] or "{}").get("sl_history") or []
        # 손절을 손실 쪽으로 밀었나 (롱은 더 아래로, 숏은 더 위로)
        d["sl_widened"] = any((b < a) if d["side"] == "long" else (b > a) for a, b in zip(hist, hist[1:]))
        d["review_text"] = d.pop("review")
        d["score"] = process_score(d["review_text"] or "")
        out.append(d)
    return out


def _tag_behaviors(rows: list[dict]) -> None:
    """각 매매에 행동 표시: 복수 매매, 연속 손실 뒤, 그날 몇 번째, 손실 뒤 크기 키움. (사람별 순서로)"""
    by_t = defaultdict(list)
    for r in rows:
        by_t[r["trader"]].append(r)
    for lst in by_t.values():
        lst.sort(key=lambda r: r["open_time"])
        per_day = defaultdict(int)
        for i, r in enumerate(lst):
            day = datetime.fromtimestamp(r["open_time"], config.TZ).strftime("%Y-%m-%d")
            per_day[day] += 1
            r["nth_today"] = per_day[day]
            prev = [p for p in lst[:i] if p["close_time"] <= r["open_time"]]
            last = max(prev, key=lambda p: p["close_time"]) if prev else None
            r["revenge"] = bool(last and last["pnl"] < 0 and r["open_time"] - last["close_time"] <= 30 * 60)
            streak = 0
            for p in sorted(prev, key=lambda p: p["close_time"], reverse=True):
                if p["pnl"] >= 0:
                    break
                streak += 1
            r["after_streak"] = streak >= 2
            r["upsized"] = bool(last and last["pnl"] < 0 and last["notional"] and r["notional"] > last["notional"] * 1.5)


def _agg(rs: list[dict]) -> dict:
    n = len(rs)
    if not n:
        return {"n": 0}
    wins = [r["pnl"] for r in rs if r["pnl"] > 0]
    loss = [r["pnl"] for r in rs if r["pnl"] <= 0]
    gl = -sum(loss)
    scores = [r["score"] for r in rs if r["score"] is not None]
    return {
        "n": n, "pnl": sum(r["pnl"] for r in rs), "win_rate": len(wins) / n * 100,
        "pf": sum(wins) / gl if gl > 0 else None, "avg": sum(r["pnl"] for r in rs) / n,
        "score": sum(scores) / len(scores) if scores else None, "scored": len(scores),
        "revenge_pct": sum(r["revenge"] for r in rs) / n * 100,
        "no_sl_pct": sum(not r["has_sl"] for r in rs) / n * 100,
        "overtrade_pct": sum(r["nth_today"] > 3 for r in rs) / n * 100,
    }


def _fmt_hold(sec: float) -> str:
    m = sec / 60
    return f"{m:.0f}분" if m < 120 else f"{m / 60:.1f}시간"


def patterns(rows: list[dict], limit: int = 8) -> list[dict]:
    """조심할 패턴. 표본이 적은 것은 빼고, 손해가 큰 순으로."""
    if len(rows) < 5:
        return []
    base = _agg(rows)
    found = []

    def compare(title, flag, why, min_n=3):
        a = [r for r in rows if flag(r)]
        b = [r for r in rows if not flag(r)]
        if len(a) < min_n:
            return
        A, B = _agg(a), _agg(b)
        if A["avg"] < (B["avg"] if B["n"] else 0) and A["pnl"] < 0:
            found.append({
                "title": title, "why": why, "n": A["n"], "pnl": A["pnl"],
                "detail": f"{A['n']}건 · 승률 {A['win_rate']:.0f}% · 건당 {A['avg']:+.2f} (나머지는 건당 {B['avg']:+.2f})" if B["n"] else
                          f"{A['n']}건 · 승률 {A['win_rate']:.0f}% · 건당 {A['avg']:+.2f}",
            })

    compare("손실 직후 30분 안에 다시 진입 (복수 매매)", lambda r: r["revenge"], "감정이 남은 상태의 재진입")
    compare("2연속 이상 손실 뒤의 매매", lambda r: r["after_streak"], "연패 중에는 쉬거나 크기를 줄이기")
    compare("하루 4번째 이후 매매 (과매매)", lambda r: r["nth_today"] > 3, "하루 매매 횟수 상한 정하기")
    compare("손실 뒤 크기를 1.5배 이상 키운 매매", lambda r: r["upsized"], "만회하려는 베팅")
    compare("손절 없이 들어간 매매", lambda r: not r["has_sl"], "게이트 손절 주문이나 손절가를 먼저")
    compare("손절가를 손실 쪽으로 옮긴 매매", lambda r: r["sl_widened"], "정한 손절은 넓히지 않기", min_n=2)

    # 손실은 오래, 수익은 짧게
    w = [r for r in rows if r["pnl"] > 0]
    l = [r for r in rows if r["pnl"] <= 0]
    if len(w) >= 3 and len(l) >= 3:
        hw = sum(r["close_time"] - r["open_time"] for r in w) / len(w)
        hl = sum(r["close_time"] - r["open_time"] for r in l) / len(l)
        if hl > hw * 1.8:
            found.append({"title": "손실 매매를 수익 매매보다 오래 들고 있음", "why": "손절은 빨리, 수익은 길게",
                          "n": len(l), "pnl": sum(r["pnl"] for r in l),
                          "detail": f"손실 평균 {_fmt_hold(hl)} vs 수익 평균 {_fmt_hold(hw)}"})

    # 약한 시간대 / 종목 / 방향 / 요일
    def weak(name, keyfn, why, min_n=4):
        g = defaultdict(list)
        for r in rows:
            g[keyfn(r)].append(r)
        for k, rs in g.items():
            A = _agg(rs)
            if A["n"] >= min_n and A["pnl"] < 0 and (A["pf"] is None or A["pf"] < 0.7) and A["avg"] < base["avg"]:
                found.append({"title": f"{name}: {k}", "why": why, "n": A["n"], "pnl": A["pnl"],
                              "detail": f"{A['n']}건 · 승률 {A['win_rate']:.0f}% · 손익비 {A['pf']:.2f}" if A["pf"] is not None
                                        else f"{A['n']}건 · 전부 손실"})

    hour = lambda r: datetime.fromtimestamp(r["open_time"], config.TZ).hour
    weak("시간대", lambda r: f"{hour(r) // 3 * 3:02d}~{hour(r) // 3 * 3 + 3:02d}시", "이 시간대엔 쉬거나 크기를 줄이기")
    weak("요일", lambda r: "월화수목금토일"[datetime.fromtimestamp(r["open_time"], config.TZ).weekday()] + "요일", "이 요일엔 기준을 더 엄격하게")
    weak("종목", lambda r: r["contract"].removesuffix("_USDT"), "이 종목은 진입 기준을 더 엄격하게 (또는 쉬기)")
    weak("방향", lambda r: "롱" if r["side"] == "long" else "숏", "이 방향은 확인 근거를 하나 더", min_n=5)
    found.sort(key=lambda f: f["pnl"])
    return found[:limit]


def strengths(rows: list[dict]) -> list[str]:
    out = []
    g = defaultdict(list)
    for r in rows:
        g[r["contract"].removesuffix("_USDT") + (" 롱" if r["side"] == "long" else " 숏")].append(r)
    for k, rs in g.items():
        A = _agg(rs)
        if A["n"] >= 4 and A["pnl"] > 0 and (A["pf"] or 99) > 1.5:
            out.append(f"{k}: {A['n']}건 · 승률 {A['win_rate']:.0f}% · {A['pnl']:+.2f}")
    return out[:4]


def periods(rows: list[dict], unit: str = "month", count: int = 6) -> list[dict]:
    now = datetime.now(config.TZ)
    out = []
    for i in range(count - 1, -1, -1):
        if unit == "week":
            start = (now - timedelta(days=now.weekday(), weeks=i)).replace(hour=0, minute=0, second=0, microsecond=0)
            end = start + timedelta(weeks=1)
            label = f"{start.month}/{start.day}주"
        else:
            y, m = now.year, now.month - i
            while m <= 0:
                y, m = y - 1, m + 12
            start = now.replace(year=y, month=m, day=1, hour=0, minute=0, second=0, microsecond=0)
            end = (start + timedelta(days=32)).replace(day=1)
            label = f"{y % 100}.{m:02d}"
        a, b = start.timestamp(), end.timestamp()
        out.append({"label": label, **_agg([r for r in rows if a <= r["close_time"] < b])})
    return out


# 좋아지는 방향: +1 = 클수록 좋음, -1 = 작을수록 좋음
METRICS = [("win_rate", "승률", 1, "%"), ("pf", "손익비", 1, ""), ("avg", "건당 손익", 1, ""),
           ("score", "리뷰 과정 점수", 1, "/10"), ("revenge_pct", "복수 매매 비율", -1, "%"),
           ("no_sl_pct", "손절 없이 진입 비율", -1, "%"), ("overtrade_pct", "과매매(하루 4번째~) 비율", -1, "%")]


def _trim(ps: list[dict]) -> list[dict]:
    while len(ps) > 1 and not ps[0]["n"]:
        ps = ps[1:]
    return ps


def verdict(rows: list[dict], days: int = 30) -> dict:
    now = time.time()
    cur = _agg([r for r in rows if r["close_time"] >= now - days * DAY])
    prev = _agg([r for r in rows if now - 2 * days * DAY <= r["close_time"] < now - days * DAY])
    items, better, worse = [], 0, 0
    for key, label, good, unit in METRICS:
        a, b = cur.get(key), prev.get(key)
        if a is None or b is None or not cur["n"] or not prev["n"]:
            items.append({"key": key, "label": label, "cur": a, "prev": b, "unit": unit, "trend": None})
            continue
        diff = a - b
        thresh = {"win_rate": 3, "pf": 0.1, "avg": 0.5, "score": 0.3}.get(key, 3)
        trend = 0 if abs(diff) < thresh else (1 if diff * good > 0 else -1)
        better += trend == 1
        worse += trend == -1
        items.append({"key": key, "label": label, "cur": a, "prev": b, "unit": unit, "trend": trend})
    if not cur["n"] or not prev["n"]:
        summary = "비교할 기록이 아직 부족해요 (최근 두 기간 모두 매매가 있어야 해요)."
    elif better > worse:
        summary = f"나아지고 있어요 — 지표 {better}개 개선, {worse}개 악화"
    elif worse > better:
        summary = f"나빠지고 있어요 — 지표 {worse}개 악화, {better}개 개선"
    else:
        summary = f"비슷해요 — 개선 {better}개, 악화 {worse}개"
    if cur["n"] and prev["n"] and min(cur["n"], prev["n"]) < 15:
        summary += " (매매 수가 적어서 아직은 참고용)"
    return {"days": days, "cur_n": cur["n"], "prev_n": prev["n"], "items": items, "summary": summary,
            "better": better, "worse": worse}


def overview(conn, trader: str = "", unit: str = "month") -> dict:
    """코칭 화면 데이터 (무료)."""
    rows = load_rows(conn, since=int(time.time()) - 400 * DAY)
    _tag_behaviors(rows)
    names = users.names(conn)
    pick = (lambda r: r["trader"] == trader) if trader else (lambda r: True)
    mine = [r for r in rows if pick(r)]
    recent = [r for r in mine if r["close_time"] >= time.time() - 90 * DAY]
    people = []
    if not trader and len(names) > 1:
        for n in names:
            rs = [r for r in rows if r["trader"] == n and r["close_time"] >= time.time() - 90 * DAY]
            people.append({"name": n, "patterns": patterns(rs, 5), "strengths": strengths(rs), "n": len(rs)})
    return {
        "trader": trader,
        "verdict": verdict(mine),
        "periods": _trim(periods(mine, unit, 6 if unit == "month" else 8)),
        "patterns": patterns(recent),
        "strengths": strengths(recent),
        "people": people,
        "untagged": sum(1 for r in recent if not r["trader"]) if len(names) > 1 else 0,
    }


# ---------------- Claude 코칭 리포트 ----------------
REPORT_SYSTEM = """당신은 선물 트레이더의 매매 코치입니다. 한 사람 또는 계좌를 같이 쓰는 여러 사람(예: 형과 동생)의 \
최근 매매 통계, 자동으로 찾은 습관 패턴, 기간별 추이, 매매별 리뷰에서 나온 개선점, 지난 코칭 리포트를 받고 \
한국어로 코칭 리포트를 씁니다.

원칙:
- 숫자로 뒷받침되는 말만 하세요. 표본이 적으면(5건 미만) "아직 판단하기 이르다"고 말하세요.
- 가격 예측, 종목 추천은 하지 마세요. 행동·습관·시간대·리스크 관리에 집중하세요.
- 조언은 "다음에 ~할 때 ~한다"처럼 바로 실천할 수 있고, 다음 리포트에서 지켰는지 숫자로 확인할 수 있게 쓰세요.
- 지난 리포트의 실천 항목이 있으면 이번 데이터로 지켜졌는지, 효과가 있었는지 하나씩 판정하세요.
- 사람마다 따로 보고, 둘 다에게 해당하는 것은 공통으로 모으세요. 사람을 비교하며 깎아내리지 마세요.
- 서론 없이 핵심부터, 짧게.

형식 (마크다운). 사람이 한 명이면 그 사람 섹션과 판정만 쓰세요:
## 한 줄 진단
## <이름>  (사람마다)
**잘하고 있는 점** / **조심할 행동 · 시간대 · 습관** / **다음 2주 실천 3가지**
## 공통 조언  (두 사람 이상일 때)
## 나아지고 있나요?
지난 기간 대비 개선/악화를 숫자로, 지난 리포트 실천 항목별 판정(지킴/못 지킴/판단 불가)
"""

NEXT_RE = re.compile(r"##\s*다음 매매에서 바꿀 것[^\n]*\n(.*?)(?=\n##\s|\Z)", re.S)


def _fmt_agg(A: dict) -> str:
    if not A.get("n"):
        return "매매 없음"
    pf = f"{A['pf']:.2f}" if A["pf"] is not None else "-"
    sc = f" · 과정점수 {A['score']:.1f}/10({A['scored']}건)" if A.get("score") is not None else ""
    return (f"{A['n']}건 · 승률 {A['win_rate']:.0f}% · 손익 {A['pnl']:+.2f} USDT · 건당 {A['avg']:+.2f} · 손익비 {pf}"
            f" · 복수매매 {A['revenge_pct']:.0f}% · 손절없음 {A['no_sl_pct']:.0f}% · 과매매 {A['overtrade_pct']:.0f}%{sc}")


def _person_block(name: str, rs: list[dict], days: int) -> list[str]:
    now = time.time()
    cur = [r for r in rs if r["close_time"] >= now - days * DAY]
    prev = [r for r in rs if now - 2 * days * DAY <= r["close_time"] < now - days * DAY]
    L = [f"## {name}", f"- 최근 {days}일: {_fmt_agg(_agg(cur))}", f"- 그 전 {days}일: {_fmt_agg(_agg(prev))}"]
    L.append("- 월별: " + " | ".join(f"{p['label']} {p['n']}건 {p.get('pnl', 0):+.0f}" for p in periods(rs) if p["n"]))
    recent = [r for r in rs if r["close_time"] >= now - 90 * DAY]
    pats = patterns(recent)
    if pats:
        L.append("- 자동으로 찾은 주의 패턴 (최근 90일):")
        L += [f"  - {p['title']} — {p['detail']} · 합계 {p['pnl']:+.2f}" for p in pats]
    st = strengths(recent)
    if st:
        L.append("- 잘 되는 조합: " + "; ".join(st))
    hold = defaultdict(list)
    for r in recent:
        h = (r["close_time"] - r["open_time"]) / 60
        hold["10분 이하" if h <= 10 else "1시간 이하" if h <= 60 else "하루 이하" if h <= 1440 else "하루 넘게"].append(r)
    L.append("- 보유시간별: " + " | ".join(f"{k} {_agg(v)['n']}건 {_agg(v)['pnl']:+.0f}" for k, v in hold.items()))
    # 매매별 리뷰에서 나온 개선점 / 복기
    nexts = []
    for r in sorted(cur, key=lambda r: -r["close_time"]):
        if r.get("review_text"):
            m = NEXT_RE.search(r["review_text"])
            if m:
                nexts.append(f"  - [{datetime.fromtimestamp(r['close_time'], config.TZ):%m/%d} {r['contract'].removesuffix('_USDT')}] "
                             + " / ".join(x.strip(" -*0123456789.") for x in m.group(1).strip().splitlines() if x.strip())[:300])
        if len(nexts) >= 8:
            break
    if nexts:
        L.append("- 최근 매매 리뷰의 '다음 매매에서 바꿀 것':")
        L += nexts
    refl = list(dict.fromkeys(f"  - {r['reflection'].strip()[:200]}" for r in sorted(cur, key=lambda r: -r["close_time"])
                              if (r.get("reflection") or "").strip()))[:6]
    if refl:
        L.append("- 본인이 적은 복기:")
        L += refl
    return L


def build_report_prompt(conn, scope: str = "", days: int = 30) -> str:
    rows = load_rows(conn, since=int(time.time()) - 400 * DAY)
    _tag_behaviors(rows)
    names = users.names(conn)
    people = [scope] if scope else (names if len(names) > 1 else [names[0]])
    L = [f"# 코칭 리포트 요청 (기준 {datetime.now(config.TZ):%Y-%m-%d}, 최근 {days}일 vs 그 전 {days}일)", ""]
    if len(names) > 1 and not scope:
        L.append(f"계좌를 {', '.join(names)} 가 같이 씁니다. 사람마다 따로 코칭해 주세요.")
        L.append(f"- 전체: 최근 {days}일 {_fmt_agg(_agg([r for r in rows if r['close_time'] >= time.time() - days * DAY]))}")
        untag = sum(1 for r in rows if not r["trader"] and r["close_time"] >= time.time() - days * DAY)
        if untag:
            L.append(f"- 누가 했는지 안 정한 매매 {untag}건은 사람별 통계에서 빠졌습니다.")
        L.append("")
    for name in people:
        rs = [r for r in rows if (r["trader"] == name or len(names) == 1)]
        L += _person_block(name, rs, days)
        rules = (db.get_setting(conn, users.rules_key(conn, name), "") or "").strip()
        if rules:
            L.append(f"- {name}의 매매 원칙:\n" + "\n".join("  " + x for x in rules.splitlines()))
        L.append("")
    prev = conn.execute("SELECT created_at, content FROM coach_reports WHERE scope=? ORDER BY created_at DESC LIMIT 1",
                        (scope,)).fetchone()
    if prev:
        L.append(f"# 지난 코칭 리포트 ({datetime.fromtimestamp(prev['created_at'], config.TZ):%Y-%m-%d})")
        L.append(prev["content"][:6000])
    else:
        L.append("# 지난 코칭 리포트: 없음 (첫 리포트)")
    return "\n".join(L)


def generate_report(scope: str = "", days: int = 30) -> dict:
    from . import review
    with db.session() as conn:
        prompt = build_report_prompt(conn, scope, days)
    text, resp = review.call_claude(REPORT_SYSTEM, prompt)
    inp, out, cost = review.estimate_cost(resp.model, resp.usage)
    now = int(time.time())
    with db.session() as conn:
        cur = conn.execute(
            """INSERT INTO coach_reports(created_at, scope, days, content, model, input_tokens, output_tokens, cost_usd)
               VALUES (?,?,?,?,?,?,?,?)""", (now, scope, days, text, resp.model, inp, out, cost))
        rid = cur.lastrowid
    return {"id": rid, "created_at": now, "scope": scope, "content": text, "cost_usd": cost}
