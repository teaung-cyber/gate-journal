"""API 키 없이 화면을 둘러볼 수 있는 가짜 데이터 생성.

    python -m app.demo          # data/demo.db 생성
    python -m app.main --demo   # 데모 DB로 실행
"""
import json
import math
import random
import time

from . import config, db
from .sync import candle_ranges, local_day

DEMO_DB = config.ROOT / "data" / "demo.db"
M15, DAY, WEEK = 900, 86400, 7 * 86400

SYMBOLS = {  # contract: (시작가, 15분 변동성, 계약 승수)
    "BTC_USDT": (96000, 0.0028, 0.0001),
    "ETH_USDT": (3400, 0.0035, 0.01),
    "SOL_USDT": (190, 0.0045, 1),
    "TSLA_USDT": (410, 0.0030, 0.01),
    "NVDA_USDT": (180, 0.0028, 0.01),
}

JOURNALS = [
    dict(reason="일봉 상승추세 중 15분봉 전고점 돌파 후 리테스트 확인하고 진입. 거래량 동반.",
         setup="돌파 리테스트", plan="손절: 리테스트 저점 아래 / 익절: 1:2 지점 절반, 나머지 트레일링",
         emotion="차분함", reflection="계획대로 절반 익절. 나머지는 본절 근처에서 정리됨.", tags="돌파,추세추종", rating=4,
         side="long"),
    dict(reason="주봉 저항 근처에서 15분봉 윗꼬리 연속 출현. 숏.",
         setup="저항 반전", plan="손절: 직전 고점 위", emotion="약간 조급",
         reflection="진입이 너무 빨랐음. 확인 캔들 기다렸어야.", tags="역추세", rating=2, side="short"),
    dict(reason="손실 만회하려고 바로 반대로 들어감", setup="", plan="", emotion="화남, 복구하고 싶음",
         reflection="뇌동매매. 다음엔 손실 후 30분 쉬기.", tags="뇌동매매", rating=1, side=None),
    dict(reason="미국장 개장 직후 갭 메우기 기대. 일봉 지지선 위.", setup="갭 메우기",
         plan="손절: 시가 아래 0.8%", emotion="보통", reflection="", tags="개장,주식", rating=3, side="long"),
]

SAMPLE_REVIEW = """## 한 줄 요약
(예시 리뷰입니다 — 실제 리뷰는 '리뷰 생성' 버튼으로 만듭니다.) 근거는 명확했고 손절 계획도 있었지만, 청산이 계획보다 일렀습니다.

## 진입 근거 평가
일봉 상승추세와 15분봉 돌파 리테스트를 함께 본 점은 좋습니다. 다만 '거래량 동반'의 기준(평균 대비 몇 배인지)이 적혀 있지 않아 다음에 같은 판단을 재현하기 어렵습니다.

## 판정
과정 점수 7/10 · 좋은 매매 / 보통 결과

## 다음 매매에서 바꿀 것
1. 거래량 조건을 숫자로 적기 (예: 20봉 평균의 1.5배 이상)
2. 트레일링 기준을 미리 정하기 (예: 15분봉 직전 저점)
"""


def walk(start: float, n: int, vol: float, rng: random.Random, drift: float = 0.0) -> list[float]:
    out, p = [], start
    for _ in range(n):
        p *= math.exp(rng.gauss(drift, vol))
        out.append(p)
    return out


def make_series(contract: str, now: int, rng: random.Random):
    base, vol, _ = SYMBOLS[contract]
    start15 = (now - 120 * DAY) // DAY * DAY
    n15 = (now - start15) // M15
    closes = walk(base, n15, vol, rng)
    c15 = []
    prev = base
    for i, c in enumerate(closes):
        hi = max(prev, c) * (1 + abs(rng.gauss(0, vol / 2)))
        lo = min(prev, c) * (1 - abs(rng.gauss(0, vol / 2)))
        c15.append({"t": start15 + i * M15, "o": prev, "h": hi, "l": lo, "c": c, "v": round(rng.uniform(50, 500))})
        prev = c

    def agg(rows, step):
        out: dict[int, dict] = {}
        for r in rows:
            k = r["t"] // step * step
            if k not in out:
                out[k] = dict(r, t=k)
            else:
                b = out[k]
                b["h"], b["l"], b["c"], b["v"] = max(b["h"], r["h"]), min(b["l"], r["l"]), r["c"], b["v"] + r["v"]
        return [out[k] for k in sorted(out)]

    # 과거 일봉 (15분봉 시작 이전 700일)
    back = walk(base, 700, vol * 6, rng)[::-1]
    d_old, p = [], back[0]
    for i, c in enumerate(back[1:] + [base]):
        t = start15 - (700 - i) * DAY
        d_old.append({"t": t, "o": p, "h": max(p, c) * 1.01, "l": min(p, c) * 0.99, "c": c, "v": rng.uniform(1e4, 5e4)})
        p = c
    daily = d_old + agg(c15, DAY)
    # 주봉: Gate 주봉은 목요일 00:00 UTC 시작 (유닉스 시간 0 기준 7일 단위)
    weekly_raw: dict[int, dict] = {}
    for r in daily:
        k = r["t"] // WEEK * WEEK
        if k not in weekly_raw:
            weekly_raw[k] = dict(r, t=k)
        else:
            b = weekly_raw[k]
            b["h"], b["l"], b["c"], b["v"] = max(b["h"], r["h"]), min(b["l"], r["l"]), r["c"], b["v"] + r["v"]
    weekly = [weekly_raw[k] for k in sorted(weekly_raw)]
    return {"15m": c15, "1d": daily, "7d": weekly}


def refine(rows, step, k, rng):
    """큰 캔들을 k개의 작은 캔들로 쪼갠 가짜 데이터 (데모용 5분·1분봉)."""
    out = []
    for r in rows:
        prev = r["o"]
        for i in range(k):
            c = r["c"] if i == k - 1 else prev + (r["c"] - r["o"]) / k + rng.gauss(0, (r["h"] - r["l"]) / (2 * k))
            c = min(max(c, r["l"]), r["h"])
            hi = min(r["h"], max(prev, c) * (1 + abs(rng.gauss(0, 0.0004))))
            lo = max(r["l"], min(prev, c) * (1 - abs(rng.gauss(0, 0.0004))))
            out.append({"t": r["t"] + i * step, "o": prev, "h": hi, "l": lo, "c": c, "v": round(r["v"] / k)})
            prev = c
    return out


def cut(rows, a, b):
    return [r for r in rows if a <= r["t"] <= b]


def main():
    rng = random.Random(7)
    if DEMO_DB.exists():
        DEMO_DB.unlink()
    config.DB_PATH = DEMO_DB
    now = int(time.time()) // M15 * M15
    series = {c: make_series(c, now, rng) for c in SYMBOLS}

    positions = []
    for _ in range(70):
        contract = rng.choice(list(SYMBOLS))
        s = series[contract]["15m"]
        i = rng.randrange(len(s) - 60 * 96, len(s) - 20)
        hold = rng.choice([2, 3, 4, 6, 8, 12, 16, 24, 40, 96])
        j = min(i + hold, len(s) - 1)
        side = rng.choice(["long", "short"])
        entry, exit_ = s[i]["c"], s[j]["c"]
        mult = SYMBOLS[contract][2]
        size = max(1, round(rng.uniform(800, 4000) / (entry * mult)))
        d = 1 if side == "long" else -1
        pnl_pnl = (exit_ - entry) * size * mult * d
        fee = -(entry + exit_) * size * mult * 0.0005
        positions.append(dict(contract=contract, side=side, open_t=s[i]["t"] + rng.randint(30, 800),
                              close_t=s[j]["t"] + rng.randint(30, 800), entry=entry, exit=exit_,
                              size=size, mult=mult, pnl_pnl=pnl_pnl, fee=fee))
    positions.sort(key=lambda p: p["close_t"])

    with db.session() as conn:
        balance = 10000.0
        for n, p in enumerate(positions):
            pid = f"{p['contract']}-{p['open_t']}-{p['close_t']}"
            pnl = p["pnl_pnl"] + p["fee"]
            day = local_day(p["close_t"])
            conn.execute("INSERT OR IGNORE INTO daily_balance VALUES (?,?)", (day, balance))
            balance += pnl
            raw = {"demo": True}
            conn.execute(
                "INSERT INTO positions(id, contract, side, open_time, close_time, entry_price, exit_price, max_size, multiplier, pnl, pnl_pnl, pnl_fee, pnl_fund, raw) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (pid, p["contract"], p["side"], p["open_t"], p["close_t"], p["entry"], p["exit"],
                 p["size"], p["mult"], pnl, p["pnl_pnl"], p["fee"], 0.0, json.dumps(raw)),
            )
            d = 1 if p["side"] == "long" else -1
            # 일부는 분할 진입/청산
            if rng.random() < 0.35 and p["size"] >= 2:
                half = p["size"] // 2
                mid_t = (p["open_t"] + p["close_t"]) / 2
                fills = [(p["open_t"], d * half, p["entry"] * (1 + 0.001 * d)),
                         (p["open_t"] + 1800, d * (p["size"] - half), p["entry"] * (1 - 0.001 * d)),
                         (mid_t, -d * half, (p["entry"] + p["exit"]) / 2),
                         (p["close_t"], -d * (p["size"] - half), p["exit"])]
            else:
                fills = [(p["open_t"], d * p["size"], p["entry"]), (p["close_t"], -d * p["size"], p["exit"])]
            for f in fills:
                conn.execute("INSERT OR IGNORE INTO fills VALUES (?,?,?,?)", (pid, *f))
            ranges = candle_ranges(p["open_t"], p["close_t"], now)
            for interval in ("7d", "1d", "15m"):
                data = [r for a, b in ranges[interval] for r in cut(series[p["contract"]][interval], a, b)]
                conn.execute("INSERT INTO candles VALUES (?,?,?)", (pid, interval, json.dumps(data)))
            # 5분·1분봉은 실제처럼 최근 포지션에만
            if p["open_t"] > now - 30 * DAY:
                a, b = ranges["5m"][0]
                m5 = refine(cut(series[p["contract"]]["15m"], a, b), 300, 3, rng)
                conn.execute("INSERT INTO candles VALUES (?,?,?)", (pid, "5m", json.dumps(m5)))
                if p["open_t"] > now - 6 * DAY:
                    m1 = [r for a, b in ranges["1m"] for r in refine(cut(m5, a, b), 60, 5, rng)]
                    conn.execute("INSERT INTO candles VALUES (?,?,?)", (pid, "1m", json.dumps(m1)))
            if rng.random() < 0.45:
                jr = rng.choice([j for j in JOURNALS if j["side"] in (None, p["side"])])
                conn.execute(
                    """INSERT INTO journals(position_id, reason, setup, plan, emotion, reflection, tags, rating, updated_at)
                       VALUES (?,?,?,?,?,?,?,?,?)""",
                    (pid, jr["reason"], jr["setup"], jr["plan"], jr["emotion"], jr["reflection"], jr["tags"],
                     jr["rating"], now),
                )
                if n % 5 == 0:
                    inp, out = rng.randint(7000, 12000), rng.randint(1500, 3500)
                    conn.execute(
                        """INSERT INTO reviews(position_id, content, model, created_at, input_tokens, output_tokens, cost_usd)
                           VALUES (?,?,?,?,?,?,?)""",
                        (pid, SAMPLE_REVIEW, "예시", now, inp, out, inp / 1e6 * 4 + out / 1e6 * 20),
                    )
        db.set_setting(conn, "rules", "1. 손절가 없이 진입하지 않는다\n2. 일봉 추세 반대 방향은 포지션 절반만\n3. 연속 2번 손절하면 그날 매매 종료")
        db.set_setting(conn, "last_sync", now)
    print(f"데모 DB 생성: {DEMO_DB} (포지션 {len(positions)}건)")
    print("실행: python -m app.main --demo")


if __name__ == "__main__":
    main()
