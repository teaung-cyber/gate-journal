"""매매일지 웹앱.  실행:  python -m app.main   →  http://127.0.0.1:8765"""
import json
import os
import threading
import time
from collections import defaultdict
from contextlib import asynccontextmanager
from datetime import datetime, timedelta

from fastapi import Body, FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse, PlainTextResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles

from . import auth, config, db, envfile, review
from .gate import GateError

STATIC = config.ROOT / "static"

# ---------- 동기화 (수동 + 자동) ----------
SYNC_LOCK = threading.Lock()
AUTO = {"last_run": None, "last_result": None, "last_error": None}


def do_sync(days=None, log=print):
    from .sync import sync

    if not SYNC_LOCK.acquire(blocking=False):
        raise HTTPException(409, "이미 동기화 중입니다. 잠시 후 다시 시도하세요.")
    try:
        return sync(days, log=log)
    finally:
        SYNC_LOCK.release()


def auto_sync_loop(stop: threading.Event):
    while not stop.wait(timeout=max(5, int(os.getenv("AUTO_SYNC_MINUTES", "0") or 0)) * 60):
        if not (config.GATE_API_KEY and config.GATE_API_SECRET):
            continue
        AUTO["last_run"] = int(time.time())
        try:
            AUTO["last_result"] = do_sync(log=lambda m: None)
            AUTO["last_error"] = None
        except HTTPException:
            pass  # 수동 동기화가 돌고 있음
        except Exception as e:  # 네트워크 오류 등 — 다음 주기에 다시 시도
            AUTO["last_error"] = str(e)[:300]


@asynccontextmanager
async def lifespan(app):
    stop = threading.Event()
    if int(os.getenv("AUTO_SYNC_MINUTES", "0") or 0) > 0:
        threading.Thread(target=auto_sync_loop, args=(stop,), daemon=True).start()
    yield
    stop.set()


app = FastAPI(title="Gate 선물 매매일지", lifespan=lifespan)
app.mount("/static", StaticFiles(directory=STATIC), name="static")

PUBLIC_PATHS = {"/login", "/api/login", "/manifest.webmanifest"}


@app.middleware("http")
async def no_stale_cache(request: Request, call_next):
    # 휴대폰(홈 화면 앱)이 예전 화면을 계속 쓰지 않도록 매번 새 버전 확인
    resp = await call_next(request)
    path = request.url.path
    if path == "/" or path == "/login" or path.endswith((".html", ".js", ".css", ".webmanifest")):
        if "/vendor/" not in path:
            resp.headers["Cache-Control"] = "no-cache"
    return resp


@app.middleware("http")
async def require_login(request: Request, call_next):
    path = request.url.path
    if auth.enabled() and path not in PUBLIC_PATHS and not path.startswith("/static/"):
        if not auth.check_token(request.cookies.get(auth.COOKIE)):
            if path.startswith("/api/"):
                return JSONResponse({"detail": "로그인이 필요합니다"}, status_code=401)
            return RedirectResponse("/login")
    return await call_next(request)


@app.get("/login")
def login_page():
    return FileResponse(STATIC / "login.html")


@app.post("/api/login")
def login(request: Request, password: str = Body(..., embed=True)):
    ip = request.client.host if request.client else "?"
    if auth.too_many_attempts(ip):
        raise HTTPException(429, "시도가 너무 많습니다. 10분 뒤에 다시 시도하세요.")
    if not auth.enabled() or not auth.verify_password(password, os.getenv("APP_PASSWORD_HASH", "")):
        auth.record_failure(ip)
        time.sleep(1)
        raise HTTPException(401, "비밀번호가 틀렸습니다")
    res = JSONResponse({"ok": True})
    res.set_cookie(auth.COOKIE, auth.make_token(), max_age=auth.SESSION_DAYS * 86400, httponly=True,
                   samesite="lax", secure=request.url.scheme == "https")
    return res


@app.post("/api/logout")
def logout():
    res = JSONResponse({"ok": True})
    res.delete_cookie(auth.COOKIE)
    return res


def local_dt(ts: float) -> datetime:
    return datetime.fromtimestamp(ts, config.TZ)


def day_bounds(day: str) -> tuple[int, int]:
    d = datetime.strptime(day, "%Y-%m-%d").replace(tzinfo=config.TZ)
    return int(d.timestamp()), int((d + timedelta(days=1)).timestamp())


def symbol(contract: str) -> str:
    return contract.removesuffix("_USDT")


def summarize(row, conn) -> dict:
    p = dict(row)
    p.pop("raw", None)
    p["symbol"] = symbol(p["contract"])
    p["notional"] = (p["entry_price"] or 0) * (p["max_size"] or 0) * (p["multiplier"] or 1)
    move = ((p["exit_price"] - p["entry_price"]) / p["entry_price"] * 100) if p["entry_price"] else 0
    p["move_pct"] = -move if p["side"] == "short" else move
    j = conn.execute("SELECT reason FROM journals WHERE position_id=?", (p["id"],)).fetchone()
    p["has_journal"] = bool(j and (j["reason"] or "").strip())
    p["has_review"] = bool(conn.execute("SELECT 1 FROM reviews WHERE position_id=?", (p["id"],)).fetchone())
    return p


@app.get("/")
def index():
    return FileResponse(STATIC / "index.html")


@app.get("/manifest.webmanifest")
def manifest():
    """휴대폰 홈 화면에 앱처럼 추가하기 위한 설정."""
    return JSONResponse(
        {
            "name": "선물 매매일지",
            "short_name": "매매일지",
            "start_url": "/",
            "display": "standalone",
            "background_color": "#0f1115",
            "theme_color": "#171a21",
            "icons": [
                {"src": "/static/icon-192.png", "sizes": "192x192", "type": "image/png"},
                {"src": "/static/icon-512.png", "sizes": "512x512", "type": "image/png"},
            ],
        },
        media_type="application/manifest+json",
    )


@app.get("/api/status")
def status():
    with db.session() as conn:
        return {
            "has_gate_keys": bool(config.GATE_API_KEY and config.GATE_API_SECRET),
            "has_claude": review.api_available(),
            "model": config.CLAUDE_MODEL,
            "last_sync": db.get_setting(conn, "last_sync"),
            "timezone": str(config.TZ),
            "positions": conn.execute("SELECT COUNT(*) c FROM positions").fetchone()["c"],
            "auth": auth.enabled(),
            "auto_sync_minutes": int(os.getenv("AUTO_SYNC_MINUTES", "0") or 0),
            "auto_sync": AUTO,
            "syncing": SYNC_LOCK.locked(),
        }


@app.post("/api/sync")
def run_sync(days: int | None = Body(default=None, embed=True)):
    logs: list[str] = []
    try:
        result = do_sync(days, log=logs.append)
    except GateError as e:
        raise HTTPException(400, str(e))
    return {**result, "log": logs}


@app.get("/api/calendar")
def calendar(month: str):
    """month=YYYY-MM → 날짜별 손익. 청산일 기준으로 묶습니다."""
    first = datetime.strptime(month + "-01", "%Y-%m-%d").replace(tzinfo=config.TZ)
    nxt = (first + timedelta(days=32)).replace(day=1)
    with db.session() as conn:
        rows = conn.execute(
            "SELECT * FROM positions WHERE close_time >= ? AND close_time < ? ORDER BY close_time",
            (int(first.timestamp()), int(nxt.timestamp())),
        ).fetchall()
        balances = {r["day"]: r["start_balance"] for r in conn.execute("SELECT * FROM daily_balance")}
        snap = db.get_setting(conn, "equity_snapshot")
        # 추정용: 스냅샷 이전에 청산된 포지션들의 (청산시각, 손익)
        closed_all = conn.execute(
            "SELECT close_time, pnl FROM positions WHERE close_time <= ? ORDER BY close_time",
            (snap["t"] if snap else 0,),
        ).fetchall() if snap else []

    def estimate_start(ts_start: int) -> float | None:
        """잔고 내역이 없을 때: 현재 잔고 − 그 시점 이후 실현손익 (입출금·이체는 반영 안 됨)."""
        if not snap or not snap.get("total"):
            return None
        later = sum(r["pnl"] for r in closed_all if r["close_time"] >= ts_start)
        v = snap["total"] - later
        return v if v > 0 else None

    with db.session() as conn:
        written = {r["position_id"] for r in conn.execute("SELECT position_id FROM journals WHERE TRIM(reason) != ''")}
    days: dict[str, dict] = defaultdict(lambda: {"pnl": 0.0, "count": 0, "wins": 0, "unwritten": 0, "symbols": []})
    for r in rows:
        d = local_dt(r["close_time"]).strftime("%Y-%m-%d")
        e = days[d]
        e["pnl"] += r["pnl"]
        e["count"] += 1
        e["wins"] += r["pnl"] > 0
        e["unwritten"] += r["id"] not in written
        tag = f"{symbol(r['contract'])} {'롱' if r['side'] == 'long' else '숏'}"
        if tag not in e["symbols"]:
            e["symbols"].append(tag)
    for d, e in days.items():
        bal = balances.get(d)
        e["pct_estimated"] = False
        if not bal:
            bal = estimate_start(day_bounds(d)[0])
            e["pct_estimated"] = bal is not None
        e["pct"] = (e["pnl"] / bal * 100) if bal else None

    total = sum(e["pnl"] for e in days.values())
    trades = sum(e["count"] for e in days.values())
    wins = sum(e["wins"] for e in days.values())
    month_start_bal = next((balances[d] for d in sorted(balances) if d.startswith(month)), None)
    month_estimated = False
    if not month_start_bal:
        month_start_bal = estimate_start(int(first.timestamp()))
        month_estimated = month_start_bal is not None
    return {
        "month": month,
        "days": days,
        "summary": {
            "pnl": total,
            "pct": (total / month_start_bal * 100) if month_start_bal else None,
            "pct_estimated": month_estimated,
            "trades": trades,
            "win_rate": (wins / trades * 100) if trades else None,
            "green_days": sum(1 for e in days.values() if e["pnl"] > 0),
            "red_days": sum(1 for e in days.values() if e["pnl"] < 0),
        },
    }


@app.get("/api/day/{day}")
def day(day: str):
    a, b = day_bounds(day)
    with db.session() as conn:
        rows = conn.execute(
            "SELECT * FROM positions WHERE close_time >= ? AND close_time < ? ORDER BY open_time",
            (a, b),
        ).fetchall()
        return {"day": day, "positions": [summarize(r, conn) for r in rows]}


@app.get("/api/position/{pid}")
def position(pid: str):
    with db.session() as conn:
        row = conn.execute("SELECT * FROM positions WHERE id=?", (pid,)).fetchone()
        if not row:
            raise HTTPException(404, "포지션을 찾을 수 없습니다")
        j = conn.execute("SELECT * FROM journals WHERE position_id=?", (pid,)).fetchone()
        return {
            "position": summarize(row, conn),
            "fills": [dict(f) for f in conn.execute("SELECT * FROM fills WHERE position_id=? ORDER BY t", (pid,))],
            "candles": {
                r["interval"]: json.loads(r["data"])
                for r in conn.execute("SELECT * FROM candles WHERE position_id=?", (pid,))
            },
            "journal": dict(j) if j else None,
            "reviews": [
                dict(r)
                for r in conn.execute(
                    "SELECT * FROM reviews WHERE position_id=? ORDER BY created_at DESC", (pid,)
                )
            ],
        }


JOURNAL_FIELDS = ("reason", "setup", "plan", "emotion", "reflection", "tags", "rating")


@app.put("/api/position/{pid}/journal")
def save_journal(pid: str, data: dict = Body(...)):
    vals = {k: data.get(k, "" if k != "rating" else 0) for k in JOURNAL_FIELDS}
    with db.session() as conn:
        if not conn.execute("SELECT 1 FROM positions WHERE id=?", (pid,)).fetchone():
            raise HTTPException(404, "포지션을 찾을 수 없습니다")
        conn.execute(
            f"""INSERT INTO journals(position_id, {', '.join(JOURNAL_FIELDS)}, updated_at)
                VALUES (?, {', '.join('?' * len(JOURNAL_FIELDS))}, ?)
                ON CONFLICT(position_id) DO UPDATE SET
                {', '.join(f'{k}=excluded.{k}' for k in JOURNAL_FIELDS)}, updated_at=excluded.updated_at""",
            (pid, *vals.values(), int(time.time())),
        )
    return {"ok": True}


@app.post("/api/position/{pid}/review")
def make_review(pid: str):
    if not review.api_available():
        raise HTTPException(400, "Claude API 키가 없습니다. '프롬프트 복사'를 사용하세요.")
    try:
        return review.generate(pid)
    except KeyError:
        raise HTTPException(404, "포지션을 찾을 수 없습니다")
    except RuntimeError as e:
        raise HTTPException(502, str(e))


@app.post("/api/position/{pid}/review/manual")
def save_manual_review(pid: str, content: str = Body(..., embed=True)):
    """claude.ai에서 받은 리뷰를 붙여넣어 저장."""
    with db.session() as conn:
        conn.execute(
            "INSERT INTO reviews(position_id, content, model, created_at) VALUES (?,?,?,?)",
            (pid, content.strip(), "claude.ai (붙여넣기)", int(time.time())),
        )
    return {"ok": True}


@app.get("/api/position/{pid}/prompt", response_class=PlainTextResponse)
def prompt(pid: str):
    with db.session() as conn:
        try:
            return review.export_text(conn, pid)
        except KeyError:
            raise HTTPException(404, "포지션을 찾을 수 없습니다")


@app.get("/api/usage")
def usage():
    """이번 달(로컬 시간대) Claude API 리뷰 비용."""
    now = datetime.now(config.TZ)
    first = now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    with db.session() as conn:
        r = conn.execute(
            """SELECT COUNT(*) n, COALESCE(SUM(cost_usd),0) cost,
                      COALESCE(SUM(input_tokens),0) inp, COALESCE(SUM(output_tokens),0) out
               FROM reviews WHERE cost_usd IS NOT NULL AND created_at >= ?""",
            (int(first.timestamp()),),
        ).fetchone()
        budget = db.get_setting(conn, "monthly_budget", 20)
    n, cost = r["n"], r["cost"]
    return {
        "month": first.strftime("%Y-%m"),
        "reviews": n,
        "cost_usd": cost,
        "avg_usd": cost / n if n else None,
        "input_tokens": r["inp"],
        "output_tokens": r["out"],
        "budget_usd": budget,
    }


@app.put("/api/usage/budget")
def set_budget(budget: float = Body(..., embed=True)):
    with db.session() as conn:
        db.set_setting(conn, "monthly_budget", budget)
    return {"ok": True}


@app.get("/api/diagnostics")
def diagnostics():
    """Gate 연결 상태 점검 (키 값은 보여주지 않음)."""
    from .gate import GateClient

    g = GateClient()
    now = int(time.time())
    out = []

    def check(name, fn):
        try:
            out.append({"name": name, "ok": True, "detail": fn()})
        except Exception as e:
            out.append({"name": name, "ok": False, "detail": str(e)[:300]})

    def acc():
        a = g.account()
        keep = ("total", "available", "unrealised_pnl", "currency", "in_dual_mode", "enable_credit",
                "margin_mode", "position_mode", "enable_new_dual_mode")
        return {k: a[k] for k in keep if k in a}

    def book(days):
        def f():
            rows = g.account_book(now - days * 86400, now)
            types = sorted({r.get("type", "?") for r in rows})
            return f"{len(rows)}건 · 종류: {', '.join(types) or '-'}"
        return f

    check("선물 계정 잔고", acc)
    check("잔고 내역 (최근 7일)", book(7))
    check("잔고 내역 (최근 30일)", book(30))
    check("청산 포지션 (최근 30일)", lambda: f"{len(g.position_close(now - 30 * 86400, now))}건")
    check("통합 계정 모드", lambda: g.unified_mode())
    with db.session() as conn:
        out.append({"name": "마지막 동기화 기록", "ok": True, "detail": db.get_setting(conn, "balance_diag")})
    return {"checks": out}


def _mask(v: str) -> str:
    return ("••••" + v[-4:]) if v else ""


@app.get("/api/settings")
def get_settings():
    return {
        "gate_key": _mask(config.GATE_API_KEY),
        "gate_secret": _mask(config.GATE_API_SECRET),
        "anthropic_key": _mask(os.getenv("ANTHROPIC_API_KEY", "")),
        "auto_sync_minutes": int(os.getenv("AUTO_SYNC_MINUTES", "0") or 0),
        "auth": auth.enabled(),
    }


@app.put("/api/settings")
def put_settings(data: dict = Body(...)):
    """비워 둔 칸은 바꾸지 않습니다."""
    mapping = {"gate_key": "GATE_API_KEY", "gate_secret": "GATE_API_SECRET", "anthropic_key": "ANTHROPIC_API_KEY"}
    values = {env: str(data[k]).strip() for k, env in mapping.items() if str(data.get(k) or "").strip()}
    if values:
        envfile.update(values)
    return get_settings()


@app.put("/api/settings/password")
def change_password(current: str = Body(""), new: str = Body(...)):
    if auth.enabled() and not auth.verify_password(current, os.getenv("APP_PASSWORD_HASH", "")):
        raise HTTPException(401, "현재 비밀번호가 틀렸습니다")
    if len(new) < 8:
        raise HTTPException(400, "비밀번호는 8자 이상으로 해주세요")
    envfile.update({"APP_PASSWORD_HASH": auth.hash_password(new)})
    res = JSONResponse({"ok": True})
    res.set_cookie(auth.COOKIE, auth.make_token(), max_age=auth.SESSION_DAYS * 86400, httponly=True, samesite="lax")
    return res


@app.get("/api/rules")
def get_rules():
    with db.session() as conn:
        return {"rules": db.get_setting(conn, "rules", "")}


@app.put("/api/rules")
def put_rules(rules: str = Body(..., embed=True)):
    with db.session() as conn:
        db.set_setting(conn, "rules", rules)
    return {"ok": True}


if __name__ == "__main__":
    import argparse
    import webbrowser

    import uvicorn

    ap = argparse.ArgumentParser()
    ap.add_argument("--demo", action="store_true", help="가짜 데이터(data/demo.db)로 실행")
    ap.add_argument("--port", type=int, default=8765)
    ap.add_argument("--no-browser", action="store_true")
    args = ap.parse_args()
    if args.demo:
        config.DB_PATH = config.ROOT / "data" / "demo.db"
        if not config.DB_PATH.exists():
            from . import demo

            demo.main()
    url = f"http://127.0.0.1:{args.port}"
    print(f"매매일지: {url}  (DB: {config.DB_PATH})")
    if not args.no_browser:
        webbrowser.open(url)
    uvicorn.run(app, host="127.0.0.1", port=args.port)
