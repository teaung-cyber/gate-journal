"""Gate.io API v4 (USDT 무기한 선물) 최소 클라이언트.

필요한 권한: 읽기 전용(Futures read). 이 프로그램은 주문/출금 API를 호출하지 않습니다.
"""
import hashlib
import hmac
import json
import time
from urllib.parse import urlencode

import httpx

from . import config

PREFIX = "/api/v4"


class GateError(RuntimeError):
    pass


class GateClient:
    def __init__(self, key: str | None = None, secret: str | None = None, host: str | None = None):
        self.key = key if key is not None else config.GATE_API_KEY
        self.secret = secret if secret is not None else config.GATE_API_SECRET
        self.http = httpx.Client(base_url=host or config.GATE_HOST, timeout=20)

    # --- 서명 ---------------------------------------------------------------
    def _sign_headers(self, method: str, path: str, query: str, body: str = "") -> dict:
        ts = str(int(time.time()))
        body_hash = hashlib.sha512(body.encode()).hexdigest()
        payload = f"{method}\n{PREFIX}{path}\n{query}\n{body_hash}\n{ts}"
        sign = hmac.new(self.secret.encode(), payload.encode(), hashlib.sha512).hexdigest()
        return {"KEY": self.key, "Timestamp": ts, "SIGN": sign}

    def _get(self, path: str, params: dict | None = None, private: bool = False):
        params = {k: v for k, v in (params or {}).items() if v is not None}
        query = urlencode(params)
        headers = {"Accept": "application/json"}
        if private:
            if not (self.key and self.secret):
                raise GateError("GATE_API_KEY / GATE_API_SECRET 가 .env 에 설정되지 않았습니다.")
            headers.update(self._sign_headers("GET", path, query))
        for attempt in range(4):
            r = self.http.get(PREFIX + path + (f"?{query}" if query else ""), headers=headers)
            if r.status_code == 429 and attempt < 3:
                time.sleep(1.5 * (attempt + 1))
                continue
            break
        if r.status_code >= 400:
            try:
                msg = r.json()
            except json.JSONDecodeError:
                msg = r.text
            raise GateError(f"Gate API {r.status_code} {path}: {msg}")
        return r.json()

    # --- 개인 데이터 ----------------------------------------------------------
    def position_close(self, start: int, end: int) -> list[dict]:
        """청산된 포지션 기록 (start~end, 초 단위). 페이지를 끝까지 넘깁니다."""
        out, offset, limit = [], 0, 100
        while True:
            page = self._get(
                f"/futures/{config.SETTLE}/position_close",
                {"from": start, "to": end, "limit": limit, "offset": offset},
                private=True,
            )
            out.extend(page)
            if len(page) < limit:
                return out
            offset += limit

    def price_orders_finished(self, since: int, max_pages: int = 50) -> list[dict]:
        """끝난 가격 조건 주문 (포지션 손절/익절 포함). 최신순이라 since 보다 오래된 것이 나오면 멈춤."""
        out, offset, limit = [], 0, 100
        for _ in range(max_pages):
            page = self._get(
                f"/futures/{config.SETTLE}/price_orders",
                {"status": "finished", "limit": limit, "offset": offset},
                private=True,
            )
            out.extend(page)
            if len(page) < limit or min(float(o.get("create_time") or 0) for o in page) < since:
                break
            offset += limit
        return [o for o in out if float(o.get("create_time") or 0) >= since]

    def my_trades(self, contract: str, start: int, end: int) -> list[dict]:
        """체결 내역 (분할 진입/청산 표시용)."""
        out, offset, limit = [], 0, 1000
        while True:
            page = self._get(
                f"/futures/{config.SETTLE}/my_trades_timerange",
                {"contract": contract, "from": start, "to": end, "limit": limit, "offset": offset},
                private=True,
            )
            out.extend(page)
            if len(page) < limit:
                return out
            offset += limit

    def account_book(self, start: int, end: int) -> list[dict]:
        """선물 계정 잔고 변동 내역 (일간 수익률 계산용)."""
        out, offset, limit = [], 0, 1000
        while True:
            page = self._get(
                f"/futures/{config.SETTLE}/account_book",
                {"from": start, "to": end, "limit": limit, "offset": offset},
                private=True,
            )
            out.extend(page)
            if len(page) < limit:
                return out
            offset += limit

    def account(self) -> dict:
        return self._get(f"/futures/{config.SETTLE}/accounts", private=True)

    def unified_mode(self) -> dict:
        """통합 계정(Unified Account) 모드 확인 — 권한이 없으면 오류가 날 수 있음."""
        return self._get("/unified/unified_mode", private=True)

    # --- 공개 데이터 ----------------------------------------------------------
    def contracts(self) -> list[dict]:
        return self._get(f"/futures/{config.SETTLE}/contracts")

    def candles(self, contract: str, interval: str, start: int, end: int) -> list[dict]:
        """캔들 (interval: 1m, 5m, 15m, 1d, 7d ...). 2000개 제한이 있어 나눠서 받습니다."""
        step = {"1m": 60, "5m": 300, "15m": 900, "1h": 3600, "4h": 14400, "1d": 86400, "7d": 604800}[interval]
        # Gate 는 최근 10000개 캔들까지만 준다 (15분봉 ≈ 104일). 그 이전은 잘라서 요청.
        start = max(start, int(time.time()) - 9900 * step)
        if start >= end:
            return []
        chunk = step * 999
        out: dict[int, dict] = {}
        t = start
        while t < end:
            t2 = min(t + chunk, end)
            rows = self._get(
                f"/futures/{config.SETTLE}/candlesticks",
                {"contract": contract, "interval": interval, "from": t, "to": t2},
            )
            for c in rows:
                ts = int(c["t"])
                out[ts] = {
                    "t": ts,
                    "o": float(c["o"]),
                    "h": float(c["h"]),
                    "l": float(c["l"]),
                    "c": float(c["c"]),
                    "v": float(c.get("v") or 0),
                }
            t = t2 + 1
        return [out[k] for k in sorted(out)]
