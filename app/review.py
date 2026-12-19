"""Claude 매매 리뷰.

ANTHROPIC_API_KEY (또는 `ant auth login`) 가 있으면 API로 바로 리뷰를 만들고,
없으면 같은 내용을 프롬프트 텍스트로 만들어 claude.ai 대화창에 붙여넣을 수 있게 합니다.
"""
import json
import os
import time
from datetime import datetime

from . import config, db

SYSTEM = """당신은 암호화폐·주식 무기한 선물 트레이더의 매매 코치입니다. 사용자가 실제로 진입했던 포지션 한 건과 \
사용자가 직접 적은 진입 근거·복기를 받고, 솔직하고 구체적인 리뷰를 한국어로 작성합니다.

원칙:
- 결과가 아니라 과정을 평가하세요. 수익이 났어도 근거가 약했으면 그렇게 말하고, 손실이 났어도 근거와 실행이 좋았다면 \
"좋은 매매, 나쁜 결과"라고 구분하세요.
- 진입 판단은 진입 시점까지 보였던 정보(캔들 표의 '진입전' 구간)로만 평가하세요. '보유중'·'청산후' 구간은 실행(손절·익절·청산) \
평가와 복기에만 쓰고, 사후확신 편향을 경계하세요.
- 사용자의 매매 원칙이 주어지면 각 원칙을 지켰는지 하나씩 확인하세요.
- 주봉 → 일봉 → 15분봉 순으로 큰 흐름과 진입 위치가 맞았는지 보세요 (추세, 주요 지지/저항, 직전 고점/저점, 변동성).
- 근거가 비어 있거나 모호하면 그 자체를 지적하고, 다음에 무엇을 적어야 하는지 알려주세요.
- 가격 예측이나 다음 매매 추천은 하지 마세요. 사용자의 의사결정 습관을 개선하는 것이 목적입니다.
- 근거 없는 칭찬, 장황한 서론 없이 핵심부터.

형식 (마크다운):
## 한 줄 요약
## 진입 근거 평가
## 차트 대조 (주봉 / 일봉 / 15분봉)
## 실행 평가 (진입 위치 · 손절 · 청산)
## 원칙 준수 체크  (원칙이 없으면 생략)
## 판정
과정 점수 N/10 · "좋은 매매/나쁜 결과" 같은 2×2 분류 한 줄
## 다음 매매에서 바꿀 것  (최대 3개, 구체적인 행동으로)
"""


def _fmt_time(ts: float) -> str:
    return datetime.fromtimestamp(ts, config.TZ).strftime("%Y-%m-%d %H:%M")


def _candle_table(rows: list[dict], open_t: int, close_t: int, before: int, after: int, daily: bool) -> str:
    """진입 전 before개 + 보유 구간 + 청산 후 after개."""
    if not rows:
        return "(데이터 없음)\n"
    # 진입 시각이 들어 있는 캔들의 위치
    idx_open = max(0, next((i for i, r in enumerate(rows) if r["t"] > open_t), len(rows)) - 1)
    idx_close = next((i for i, r in enumerate(rows) if r["t"] > close_t), len(rows))
    sel = rows[max(0, idx_open - before): min(len(rows), idx_close + after)]
    # 보유 구간이 매우 길면 가운데를 줄인다
    if len(sel) > before + after + 300:
        sel = sel[: before + 150] + sel[-(after + 150):]
    step = rows[1]["t"] - rows[0]["t"] if len(rows) > 1 else 0
    lines = ["time,open,high,low,close,volume,phase"]
    for r in sel:
        if r["t"] + step <= open_t:
            phase = "진입전"
        elif r["t"] <= open_t:
            phase = "진입봉"  # 진입 시점이 포함된 캔들 (진입 이후 움직임도 섞여 있음)
        elif r["t"] <= close_t:
            phase = "보유중"
        else:
            phase = "청산후"
        fmt = "%Y-%m-%d" if daily else "%m-%d %H:%M"
        t = datetime.fromtimestamp(r["t"], config.TZ).strftime(fmt)
        lines.append(f"{t},{r['o']:g},{r['h']:g},{r['l']:g},{r['c']:g},{r['v']:g},{phase}")
    return "\n".join(lines) + "\n"


def _history(conn, p, trader: str | None) -> list[str]:
    """이 매매 이전 30일 기록 요약 — 반복되는 패턴을 짚을 수 있게 (토큰은 조금만)."""
    q = """SELECT positions.*, j.trader, j.tags, j.setup FROM positions
           LEFT JOIN journals j ON j.position_id = positions.id
           WHERE close_time < ? AND close_time >= ?"""
    args = [p["open_time"], p["open_time"] - 30 * 86400]
    if trader:
        q += " AND j.trader = ?"
        args.append(trader)
    rows = conn.execute(q + " ORDER BY close_time", args).fetchall()
    if not rows:
        return []
    def line(rs):
        w = sum(1 for r in rs if r["pnl"] > 0)
        return f"{len(rs)}건, 승률 {w / len(rs) * 100:.0f}%, 순손익 {sum(r['pnl'] for r in rs):+.2f} USDT"
    same = [r for r in rows if r["contract"] == p["contract"] and r["side"] == p["side"]]
    out = [f"\n# {'이 매매자의 ' if trader else ''}최근 30일 기록 (이 매매 이전, 참고용)",
           f"- 전체: {line(rows)}"]
    if same:
        out.append(f"- 같은 종목·같은 방향({p['contract']} {'롱' if p['side'] == 'long' else '숏'}): {line(same)}")
    streak = 0
    for r in reversed(rows):
        if r["pnl"] > 0:
            break
        streak += 1
    if streak >= 2:
        out.append(f"- 이 매매 직전 연속 손실 {streak}건")
    last = rows[-1]
    gap = (p["open_time"] - last["close_time"]) / 60
    out.append(f"- 직전 매매와 간격: {gap:.0f}분 (직전 결과 {last['pnl']:+.2f} USDT)")
    out.append("- 최근 5건: " + " / ".join(
        f"{r['contract'].removesuffix('_USDT')} {'롱' if r['side'] == 'long' else '숏'} {r['pnl']:+.1f}" for r in rows[-5:]))
    out.append("(복수 매매·과매매·같은 실수 반복 같은 패턴이 보이면 짚어 주세요. 없으면 언급하지 않아도 됩니다.)")
    return out


def build_prompt(conn, pid: str) -> str:
    p = conn.execute("SELECT * FROM positions WHERE id=?", (pid,)).fetchone()
    if not p:
        raise KeyError(pid)
    j = conn.execute("SELECT * FROM journals WHERE position_id=?", (pid,)).fetchone()
    fills = conn.execute("SELECT * FROM fills WHERE position_id=? ORDER BY t", (pid,)).fetchall()
    candles = {
        r["interval"]: json.loads(r["data"])
        for r in conn.execute("SELECT * FROM candles WHERE position_id=?", (pid,))
    }
    from . import users

    trader = ((j["trader"] if j else "") or "").strip()
    owner = users.owner_name(conn)
    rules = db.get_setting(conn, users.rules_key(conn, trader or owner), "")
    shared = len(users.names(conn)) > 1

    notional = (p["entry_price"] or 0) * (p["max_size"] or 0) * (p["multiplier"] or 1)
    move = ((p["exit_price"] - p["entry_price"]) / p["entry_price"] * 100) if p["entry_price"] else 0
    if p["side"] == "short":
        move = -move
    hold_min = (p["close_time"] - p["open_time"]) / 60

    parts = []
    if shared:
        parts += [
            "# 매매자",
            f"- 매매자: {trader} (이 사람이 직접 판단하고 실행한 매매)" if trader else "- 매매자: 미지정",
            f"- 계좌 하나를 {', '.join(users.names(conn))} 여러 명이 같이 쓰지만 매매는 각자 합니다. "
            "리뷰는 이 매매자 한 사람에게 하는 말로 쓰고, 아래 원칙도 이 사람의 원칙입니다.",
            "",
        ]
    parts += [
        "# 포지션",
        f"- 종목: {p['contract']} (USDT 무기한, 크로스 마진, 단방향 모드)",
        f"- 방향: {'롱' if p['side'] == 'long' else '숏'}",
        f"- 진입: {_fmt_time(p['open_time'])} @ {p['entry_price']:g} (평균)",
        f"- 청산: {_fmt_time(p['close_time'])} @ {p['exit_price']:g} (평균)",
        f"- 보유 시간: {hold_min:.0f}분",
        f"- 최대 포지션: {p['max_size']:g}계약 ≈ {notional:,.2f} USDT 명목가",
        f"- 가격 변동(방향 기준): {move:+.2f}%",
        f"- 실현 손익: {p['pnl']:+.4f} USDT (가격손익 {p['pnl_pnl']:+.4f}, 수수료 {p['pnl_fee']:+.4f}, 펀딩 {p['pnl_fund']:+.4f})",
    ]
    pr = conn.execute("SELECT * FROM protect WHERE position_id=?", (pid,)).fetchone()
    msl, mtp = (j["sl_price"], j["tp_price"]) if j else (None, None)
    if pr or msl or mtp:
        parts.append("\n# 손절 / 익절")
        if pr:
            d = json.loads(pr["detail"] or "{}")
            if pr["sl"]:
                moved = d.get("sl_history") or []
                parts.append(f"- 게이트 손절 주문: {pr['sl']:g}" + (" (이 주문이 체결돼 청산됨)" if pr["sl_hit"] else "")
                             + (f" · 손절가 변경 기록: {' → '.join(f'{x:g}' for x in moved)}" if len(moved) > 1 else ""))
            if pr["tp"]:
                parts.append(f"- 게이트 익절 주문: {pr['tp']:g}" + (" (이 주문이 체결돼 청산됨)" if pr["tp_hit"] else ""))
        else:
            parts.append("- 게이트에 걸어 둔 손절/익절 주문 없음")
        if msl:
            parts.append(f"- 트레이더가 적은 손절가: {msl:g}")
        if mtp:
            parts.append(f"- 트레이더가 적은 익절가: {mtp:g}")
    else:
        parts.append("\n# 손절 / 익절\n- 게이트 손절 주문도, 적어 둔 손절가도 없음")

    if fills:
        parts.append("\n# 체결 내역 (+매수 / -매도)")
        for f in fills:
            parts.append(f"- {_fmt_time(f['t'])}  {f['size']:+g}계약 @ {f['price']:g}")

    parts.append("\n# 트레이더가 작성한 일지")
    if j:
        for label, key in [("진입 근거", "reason"), ("셋업", "setup"), ("손절/익절 계획", "plan"),
                           ("감정 상태", "emotion"), ("복기", "reflection"), ("태그", "tags")]:
            parts.append(f"## {label}\n{(j[key] or '').strip() or '(비어 있음)'}")
        if j["rating"]:
            parts.append(f"## 스스로 매긴 점수\n{j['rating']}/5")
    else:
        parts.append("(아직 작성하지 않음)")

    if rules and rules.strip():
        who = f" ({trader})" if shared and trader else ""
        parts.append(f"\n# 트레이더의 매매 원칙{who}\n{rules.strip()}")

    parts += _history(conn, p, trader if shared else None)

    parts.append("\n# 차트 데이터 (시간대: " + str(config.TZ) + ")")
    parts.append("## 주봉\n" + _candle_table(candles.get("7d", []), p["open_time"], p["close_time"], 52, 4, True))
    parts.append("## 일봉\n" + _candle_table(candles.get("1d", []), p["open_time"], p["close_time"], 90, 10, True))
    parts.append("## 15분봉\n" + _candle_table(candles.get("15m", []), p["open_time"], p["close_time"], 64, 16, False))
    parts.append("\n위 매매를 리뷰해 주세요.")
    return "\n".join(parts)


def export_text(conn, pid: str) -> str:
    """API 키 없이 claude.ai에 붙여넣을 전체 텍스트."""
    return SYSTEM + "\n---\n\n" + build_prompt(conn, pid)


# 1M 토큰당 달러 (입력, 출력) — https://platform.claude.com/docs/en/about-claude/pricing
PRICES = {
    "claude-opus-5-5": (4.0, 20.0),
    "claude-opus-5": (5.0, 25.0),
    "claude-opus-4-8": (5.0, 25.0),
    "claude-sonnet-5-5": (2.0, 10.0),
    "claude-sonnet-5": (2.0, 10.0),
    "claude-haiku-5-5": (0.10, 0.50),
    "claude-fable-5-2": (8.0, 40.0),
}


def estimate_cost(model: str, usage) -> tuple[int, int, float]:
    """응답 usage 로 대략적인 비용 계산 (생각 토큰은 출력에 포함되어 청구됨)."""
    inp = (usage.input_tokens or 0) + (getattr(usage, "cache_creation_input_tokens", 0) or 0) \
        + (getattr(usage, "cache_read_input_tokens", 0) or 0)
    out = usage.output_tokens or 0
    pin, pout = next((v for k, v in sorted(PRICES.items(), key=lambda kv: -len(kv[0])) if model.startswith(k)),
                     PRICES["claude-opus-5-5"])
    return inp, out, inp / 1e6 * pin + out / 1e6 * pout


def key_shape(key: str) -> str:
    """키 값은 숨기고 모양만: 앞부분 종류, 길이, 공백·따옴표 섞임."""
    if not key:
        return "키 없음"
    kind = "API 키(sk-ant-api…)" if key.startswith("sk-ant-api") else (
        "관리자 키(sk-ant-admin…) — 리뷰에는 못 씀" if key.startswith("sk-ant-admin") else
        f"형식이 이상함 (앞부분 '{key[:6]}…', 보통 sk-ant-api 로 시작)")
    warn = []
    if key != key.strip():
        warn.append("앞뒤 공백 있음")
    if any(c in key for c in "\"' "):
        warn.append("따옴표/공백 섞임")
    return f"{kind} · 길이 {len(key)}자 · 끝 4자리 {key[-4:]}" + (f" · ⚠ {', '.join(warn)}" if warn else "")


def check_key() -> dict:
    """비용 없는 요청(모델 목록)으로 키가 실제로 되는지 확인."""
    import anthropic

    key = os.getenv("ANTHROPIC_API_KEY", "")
    out = {"shape": key_shape(key)}
    if not key:
        out.update(ok=False, detail="키가 저장돼 있지 않아요")
        return out
    try:
        anthropic.Anthropic(max_retries=0, timeout=20).models.list(limit=1)
        out.update(ok=True, detail="인증 성공")
    except anthropic.AuthenticationError as e:
        out.update(ok=False, detail=f"인증 실패(401): 틀린 키이거나 Console에서 지워진/만료된 키예요 — {e.message}")
    except anthropic.PermissionDeniedError as e:
        out.update(ok=False, detail=f"권한 없음(403): {e.message}")
    except anthropic.APIStatusError as e:
        out.update(ok=False, detail=f"오류 {e.status_code}: {e.message}")
    except anthropic.APIConnectionError:
        out.update(ok=False, detail="Anthropic 서버에 연결 못 함 (서버 인터넷 확인)")
    return out


def api_available() -> bool:
    if os.getenv("ANTHROPIC_API_KEY") or os.getenv("ANTHROPIC_AUTH_TOKEN"):
        return True
    return os.path.isdir(os.path.expanduser("~/.config/anthropic"))  # `ant auth login` 프로필


def call_claude(system: str, prompt: str, max_tokens: int = 16000):
    """Claude 호출 → (본문, 응답). 오류는 알아보기 쉬운 RuntimeError 로."""
    import anthropic

    client = anthropic.Anthropic()
    try:
        resp = client.beta.messages.create(
            model=config.CLAUDE_MODEL,
            max_tokens=max_tokens,
            system=system,
            thinking={"type": "adaptive"},
            output_config={"effort": os.getenv("CLAUDE_EFFORT", "medium")},
            # 안전 분류기가 거절하면 서버에서 다른 모델로 자동 재시도
            betas=["server-side-fallback-2026-07-01"],
            fallbacks="default",
            messages=[{"role": "user", "content": prompt}],
        )
    except anthropic.AuthenticationError:
        raise RuntimeError("Claude API 인증 실패: 키가 틀렸거나 지워진 키예요. 설정 → 연결 진단에서 키 상태를 확인하고, "
                           "Claude Console에서 새 키를 만들어 다시 넣어 보세요.")
    except anthropic.RateLimitError:
        raise RuntimeError("Claude API 사용량 한도에 걸렸습니다. 잠시 후 다시 시도하세요.")
    except anthropic.APIStatusError as e:
        raise RuntimeError(f"Claude API 오류 ({e.status_code}): {e.message}")
    except anthropic.APIConnectionError:
        raise RuntimeError("Claude API에 연결하지 못했습니다. 인터넷 연결을 확인하세요.")

    if resp.stop_reason == "refusal":
        raise RuntimeError("Claude가 이 요청에 대한 응답을 거절했습니다.")
    text = "".join(b.text for b in resp.content if b.type == "text").strip()
    if not text:
        raise RuntimeError(f"빈 응답 (stop_reason={resp.stop_reason})")
    return text, resp


def generate(pid: str) -> dict:
    with db.session() as conn:
        prompt = build_prompt(conn, pid)
    text, resp = call_claude(SYSTEM, prompt)

    now = int(time.time())
    inp, out, cost = estimate_cost(resp.model, resp.usage)
    with db.session() as conn:
        conn.execute(
            """INSERT INTO reviews(position_id, content, model, created_at, input_tokens, output_tokens, cost_usd)
               VALUES (?,?,?,?,?,?,?)""",
            (pid, text, resp.model, now, inp, out, cost),
        )
    return {"content": text, "model": resp.model, "created_at": now,
            "input_tokens": inp, "output_tokens": out, "cost_usd": cost}
