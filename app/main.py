"""매매일지 웹앱.  실행:  python -m app.main   →  http://127.0.0.1:8765"""
import json
import os
import threading
import time
from collections import defaultdict
from contextlib import asynccontextmanager
from datetime import datetime, timedelta
from pathlib import Path

from fastapi import Body, FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse, PlainTextResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles

from . import accounts, auth, backup, coach, config, db, envfile, review, users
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
    if auth.enabled():  # 서버에서만 (내 PC 데모 실행에서는 생략)
        threading.Thread(target=backup.loop, args=(stop,), daemon=True).start()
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
    request.state.uid = users.OWNER  # 로그인 없이 쓰는 경우(내 PC)는 주인
    if auth.enabled() and path not in PUBLIC_PATHS and not path.startswith("/static/"):
        with db.session() as conn:
            uid = auth.check_token(request.cookies.get(auth.COOKIE), lambda u: users.hash_for(conn, u))
        if not uid:
            if path.startswith("/api/"):
                return JSONResponse({"detail": "로그인이 필요합니다"}, status_code=401)
            return RedirectResponse("/login")
        request.state.uid = uid
    return await call_next(request)


def me(request: Request, conn) -> dict:
    return users.describe(conn, getattr(request.state, "uid", users.OWNER))


def require_owner(request: Request) -> None:
    if getattr(request.state, "uid", users.OWNER) != users.OWNER:
        raise HTTPException(403, "주인 계정만 바꿀 수 있습니다")


def set_session(res, request: Request, uid: str, pw_hash: str):
    res.set_cookie(auth.COOKIE, auth.make_token(uid, pw_hash), max_age=auth.SESSION_DAYS * 86400, httponly=True,
                   samesite="lax", secure=request.url.scheme == "https")
    return res


@app.get("/login")
def login_page():
    return FileResponse(STATIC / "login.html")


@app.post("/api/login")
def login(request: Request, password: str = Body(..., embed=True)):
    ip = request.client.host if request.client else "?"
    if auth.too_many_attempts(ip):
        raise HTTPException(429, "시도가 너무 많습니다. 10분 뒤에 다시 시도하세요.")
    with db.session() as conn:
        uid = users.find_by_password(conn, password) if auth.enabled() else None
        if not uid:
            auth.record_failure(ip)
            time.sleep(1)
            raise HTTPException(401, "비밀번호가 틀렸습니다")
        return set_session(JSONResponse({"ok": True}), request, uid, users.hash_for(conn, uid))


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
    j = conn.execute("SELECT reason, trader FROM journals WHERE position_id=?", (p["id"],)).fetchone()
    p["has_journal"] = bool(j and (j["reason"] or "").strip())
    p["trader"] = (j["trader"] if j else "") or ""
    p["has_review"] = bool(conn.execute("SELECT 1 FROM reviews WHERE position_id=?", (p["id"],)).fetchone())
    p["account"] = p.get("account") or ""
    p["account_name"] = accounts.names(conn).get(p["account"], "?") if accounts.multi(conn) else ""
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
def status(request: Request):
    with db.session() as conn:
        return {
            "me": me(request, conn),
            "traders": users.names(conn),
            "accounts": [{"id": a["id"], "name": a["name"]} for a in accounts.all_accounts(conn)] if accounts.multi(conn) else [],
            "sync_errors": db.get_setting(conn, "sync_errors", []),
            "has_gate_keys": any(a["has_key"] for a in accounts.all_accounts(conn)),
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


TRADER_NONE = "__none__"  # 매매자 미지정


def trader_filter(trader: str) -> tuple[str, tuple]:
    if not trader:
        return "", ()
    if trader == TRADER_NONE:
        return " AND COALESCE((SELECT trader FROM journals j WHERE j.position_id=positions.id),'')=''", ()
    return " AND (SELECT trader FROM journals j WHERE j.position_id=positions.id)=?", (trader,)


def account_filter(account: str | None) -> tuple[str, tuple]:
    if account is None or account == "*":
        return "", ()
    return " AND COALESCE(positions.account,'')=?", (account,)


def balance_lookup(conn, account: str | None):
    """day → 그날 시작 잔고 (계정 여러 개면 합계). 기록이 없는 날은 직전 날의 끝 잔고로 이어서 계산."""
    accs = [a["id"] for a in accounts.all_accounts(conn)] if account in (None, "*") else [account]
    legacy = {r["day"]: r["start_balance"] for r in conn.execute("SELECT * FROM daily_balance")}
    if not accounts.multi(conn):
        return lambda d: legacy.get(d)
    series = {}
    for a in accs:
        rows = {r["day"]: (r["start_balance"], r["end_balance"]) for r in
                conn.execute("SELECT day, start_balance, end_balance FROM acct_balance WHERE account=?", (a,))}
        if a == accounts.MAIN:
            for d, v in legacy.items():
                rows.setdefault(d, (v, None))
        series[a] = sorted(rows.items())

    def at(a, d):
        prev = None
        for day_, (st, en) in series[a]:
            if day_ == d:
                return st
            if day_ > d:
                break
            prev = en if en is not None else st
        return prev

    def lookup(d):
        vals = [at(a, d) for a in accs]
        known = [v for v in vals if v]
        if not known:
            return None
        if account in (None, "*") and vals[0] is None:  # 메인 기록이 없으면 합계가 크게 틀리니 추정으로
            return None
        return sum(known)
    return lookup


def equity_snapshot(conn, account: str | None):
    accs = [a["id"] for a in accounts.all_accounts(conn)] if account in (None, "*") else [account]
    snaps = [db.get_setting(conn, accounts.setting_key("equity_snapshot", a)) for a in accs]
    snaps = [x for x in snaps if x and x.get("total")]
    if not snaps:
        return None
    return {"t": min(x["t"] for x in snaps), "total": sum(x["total"] for x in snaps)}


@app.get("/api/calendar")
def calendar(month: str, trader: str = "", account: str = "*"):
    """month=YYYY-MM → 날짜별 손익. 청산일 기준으로 묶습니다."""
    first = datetime.strptime(month + "-01", "%Y-%m-%d").replace(tzinfo=config.TZ)
    nxt = (first + timedelta(days=32)).replace(day=1)
    with db.session() as conn:
        tf, targs = trader_filter(trader)
        af, aargs = account_filter(account)
        rows = conn.execute(
            "SELECT * FROM positions WHERE close_time >= ? AND close_time < ?" + tf + af + " ORDER BY close_time",
            (int(first.timestamp()), int(nxt.timestamp()), *targs, *aargs),
        ).fetchall()
        bal_of = balance_lookup(conn, account)
        month_days = [(first + timedelta(days=i)).strftime("%Y-%m-%d") for i in range((nxt - first).days)]
        balances = {d: v for d in month_days if (v := bal_of(d))}
        snap = equity_snapshot(conn, account)
        # 추정용: 스냅샷 이전에 청산된 포지션들의 (청산시각, 손익)
        closed_all = conn.execute(
            "SELECT close_time, pnl FROM positions WHERE close_time <= ?" + af + " ORDER BY close_time",
            (snap["t"] if snap else 0, *aargs),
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


@app.get("/api/stats")
def get_stats(days: int = 0, month: str = "", trader: str = "", account: str = "*"):
    """days=30 → 최근 30일, month=YYYY-MM → 그 달, 둘 다 없으면 전체."""
    from . import stats

    now = int(time.time())
    if month:
        first = datetime.strptime(month + "-01", "%Y-%m-%d").replace(tzinfo=config.TZ)
        a, b = int(first.timestamp()), int(((first + timedelta(days=32)).replace(day=1)).timestamp())
    else:
        a, b = (now - days * 86400 if days else 0), now + 86400
    with db.session() as conn:
        tf, targs = trader_filter(trader)
        af, aargs = account_filter(account)
        rows = conn.execute(
            """SELECT positions.*, j.trader, j.setup, j.tags, j.rating,
                      (TRIM(COALESCE(j.reason,'')) != '') AS has_journal
               FROM positions LEFT JOIN journals j ON j.position_id = positions.id
               WHERE close_time >= ? AND close_time < ?""" + tf + af,
            (a, b, *targs, *aargs),
        ).fetchall()
        names = accounts.names(conn)
        multi = accounts.multi(conn)
    out = stats.compute([{**dict(r), "account_name": names.get(r["account"] or "", "?")} for r in rows])
    if not multi:
        out["by_account"] = []
    return out


@app.get("/api/day/{day}")
def day(day: str, trader: str = "", account: str = "*"):
    a, b = day_bounds(day)
    with db.session() as conn:
        tf, targs = trader_filter(trader)
        af, aargs = account_filter(account)
        rows = conn.execute(
            "SELECT * FROM positions WHERE close_time >= ? AND close_time < ?" + tf + af + " ORDER BY open_time",
            (a, b, *targs, *aargs),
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
            "review_job": _job_view(pid, REVIEW_JOBS[pid]) if pid in REVIEW_JOBS else None,
            "protect": (lambda r: {**dict(r), "detail": json.loads(r["detail"] or "{}")} if r else None)(
                conn.execute("SELECT * FROM protect WHERE position_id=?", (pid,)).fetchone()),
            "reviews": [
                dict(r)
                for r in conn.execute(
                    "SELECT * FROM reviews WHERE position_id=? ORDER BY created_at DESC", (pid,)
                )
            ],
        }


JOURNAL_FIELDS = ("reason", "setup", "plan", "emotion", "reflection", "tags", "rating", "sl_price", "tp_price")


def _num(v):
    try:
        f = float(str(v).replace(",", "").strip())
        return f if f > 0 else None
    except (TypeError, ValueError):
        return None


@app.put("/api/position/{pid}/journal")
def save_journal(pid: str, request: Request, data: dict = Body(...)):
    vals = {k: data.get(k, "" if k != "rating" else 0) for k in JOURNAL_FIELDS}
    vals["sl_price"], vals["tp_price"] = _num(data.get("sl_price")), _num(data.get("tp_price"))
    with db.session() as conn:
        if not conn.execute("SELECT 1 FROM positions WHERE id=?", (pid,)).fetchone():
            raise HTTPException(404, "포지션을 찾을 수 없습니다")
        # 매매자를 안 골랐으면 일지를 쓴 사람으로
        cur = conn.execute("SELECT trader FROM journals WHERE position_id=?", (pid,)).fetchone()
        trader = str(data.get("trader") or "").strip() or ((cur["trader"] if cur else "") or me(request, conn)["name"])
        if trader not in users.names(conn):
            raise HTTPException(400, "모르는 매매자입니다")
        set_trader(conn, pid, trader)
        conn.execute(
            f"""INSERT INTO journals(position_id, {', '.join(JOURNAL_FIELDS)}, updated_at)
                VALUES (?, {', '.join('?' * len(JOURNAL_FIELDS))}, ?)
                ON CONFLICT(position_id) DO UPDATE SET
                {', '.join(f'{k}=excluded.{k}' for k in JOURNAL_FIELDS)}, updated_at=excluded.updated_at""",
            (pid, *vals.values(), int(time.time())),
        )
    return {"ok": True, "trader": trader}


def set_trader(conn, pid: str, trader: str) -> None:
    conn.execute(
        """INSERT INTO journals(position_id, trader, updated_at) VALUES (?,?,?)
           ON CONFLICT(position_id) DO UPDATE SET trader=excluded.trader""",
        (pid, trader, int(time.time())),
    )


@app.put("/api/position/{pid}/trader")
def put_trader(pid: str, trader: str = Body(..., embed=True)):
    with db.session() as conn:
        if not conn.execute("SELECT 1 FROM positions WHERE id=?", (pid,)).fetchone():
            raise HTTPException(404, "포지션을 찾을 수 없습니다")
        if trader and trader not in users.names(conn):
            raise HTTPException(400, "모르는 매매자입니다")
        set_trader(conn, pid, trader)
    return {"ok": True}


# ---------- 리뷰는 서버에서 따로 작성 (휴대폰이 다른 앱으로 가도 계속) ----------
REVIEW_JOBS: dict[str, dict] = {}
JOBS_LOCK = threading.Lock()


def _run_review(pid: str) -> None:
    try:
        result = review.generate(pid)
        job = {"status": "done", "result": result}
    except KeyError:
        job = {"status": "error", "error": "포지션을 찾을 수 없습니다"}
    except Exception as e:  # RuntimeError(안내 문구) 포함
        job = {"status": "error", "error": str(e)[:500]}
    with JOBS_LOCK:
        REVIEW_JOBS[pid].update(job, finished=int(time.time()))


def _job_view(pid: str, j: dict) -> dict:
    return {"pid": pid, **{k: j.get(k) for k in ("status", "started", "finished", "error", "label")}}


@app.post("/api/position/{pid}/review")
def make_review(pid: str, request: Request, data: dict = Body(default={})):
    """리뷰 작성을 시작하고 바로 돌아옵니다. 결과는 /api/reviews/jobs 로 확인."""
    if not review.api_available():
        raise HTTPException(400, "Claude API 키가 없습니다. '프롬프트 복사'를 사용하세요.")
    if data.get("journal") is not None:  # 버튼 누를 때의 일지 내용까지 한 번에 저장
        save_journal(pid, request, data=data["journal"])
    with db.session() as conn:
        row = conn.execute("SELECT contract, side FROM positions WHERE id=?", (pid,)).fetchone()
        if not row:
            raise HTTPException(404, "포지션을 찾을 수 없습니다")
    label = f"{symbol(row['contract'])} {'롱' if row['side'] == 'long' else '숏'}"
    with JOBS_LOCK:
        cur = REVIEW_JOBS.get(pid)
        if cur and cur["status"] == "running":
            return _job_view(pid, cur)
        # 오래된 완료 기록 정리
        for k in [k for k, j in REVIEW_JOBS.items() if j["status"] != "running" and time.time() - j.get("finished", 0) > 1800]:
            REVIEW_JOBS.pop(k, None)
        REVIEW_JOBS[pid] = {"status": "running", "started": int(time.time()), "label": label}
        view = _job_view(pid, REVIEW_JOBS[pid])
    threading.Thread(target=_run_review, args=(pid,), daemon=True).start()
    return view


@app.get("/api/reviews/jobs")
def review_jobs():
    with JOBS_LOCK:
        return {"jobs": [_job_view(pid, j) for pid, j in REVIEW_JOBS.items()]}


# ---------- 코칭: 습관 패턴 · 나아지고 있나요 · Claude 코칭 리포트 ----------
COACH_JOB: dict = {}


@app.get("/api/coach")
def coach_view(trader: str = "", unit: str = "month"):
    with db.session() as conn:
        if trader and trader not in users.names(conn):
            raise HTTPException(400, "모르는 매매자입니다")
        data = coach.overview(conn, trader, "week" if unit == "week" else "month")
        data["reports"] = [dict(r) for r in conn.execute(
            """SELECT id, created_at, scope, days, cost_usd, substr(content, 1, 140) AS preview
               FROM coach_reports ORDER BY created_at DESC LIMIT 20""")]
    with JOBS_LOCK:
        data["job"] = dict(COACH_JOB) if COACH_JOB else None
    return data


@app.get("/api/coach/report/{rid}")
def coach_report(rid: int):
    with db.session() as conn:
        r = conn.execute("SELECT * FROM coach_reports WHERE id=?", (rid,)).fetchone()
    if not r:
        raise HTTPException(404, "리포트를 찾을 수 없습니다")
    return dict(r)


def _run_coach(scope: str, days: int) -> None:
    try:
        res = coach.generate_report(scope, days)
        job = {"status": "done", "report_id": res["id"], "cost_usd": res["cost_usd"]}
    except Exception as e:
        job = {"status": "error", "error": str(e)[:500]}
    with JOBS_LOCK:
        COACH_JOB.update(job, finished=int(time.time()))


@app.post("/api/coach/report")
def make_coach_report(data: dict = Body(default={})):
    """코칭 리포트 작성을 시작하고 바로 돌아옵니다. 진행은 /api/coach 의 job 으로 확인."""
    if not review.api_available():
        raise HTTPException(400, "Claude API 키가 없습니다.")
    scope = (data.get("trader") or "").strip()
    days = int(data.get("days") or 30)
    days = days if days in (14, 30, 60, 90) else 30
    with db.session() as conn:
        if scope and scope not in users.names(conn):
            raise HTTPException(400, "모르는 매매자입니다")
    with JOBS_LOCK:
        if COACH_JOB.get("status") == "running":
            return dict(COACH_JOB)
        COACH_JOB.clear()
        COACH_JOB.update(status="running", started=int(time.time()), scope=scope, days=days)
        view = dict(COACH_JOB)
    threading.Thread(target=_run_coach, args=(scope, days), daemon=True).start()
    return view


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
               FROM (SELECT cost_usd, input_tokens, output_tokens, created_at FROM reviews
                     UNION ALL SELECT cost_usd, input_tokens, output_tokens, created_at FROM coach_reports)
               WHERE cost_usd IS NOT NULL AND created_at >= ?""",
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
def set_budget(request: Request, budget: float = Body(..., embed=True)):
    require_owner(request)
    with db.session() as conn:
        db.set_setting(conn, "monthly_budget", budget)
    return {"ok": True}


@app.get("/api/diagnostics")
def diagnostics(request: Request):
    """Gate 연결 상태 점검 (키 값은 보여주지 않음)."""
    require_owner(request)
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

    def price_orders():
        rows = g.price_orders_finished(now - 30 * 86400, max_pages=3)
        kinds = sorted({f"{r.get('order_type') or '?'}/{r.get('finish_as') or r.get('status') or '?'}" for r in rows})
        return f"{len(rows)}건 · {', '.join(kinds[:8]) or '-'}"

    check("손절/익절 주문 (최근 30일)", price_orders)
    with db.session() as conn:
        extra = [a for a in accounts.all_accounts(conn, with_keys=True) if a["id"] != accounts.MAIN]
        mname = accounts.main_name(conn) if extra else ""
    if extra:
        for o in out:
            o["name"] = f"[{mname}] {o['name']}"
    for a in extra:
        ga = accounts.client(a)
        check(f"[{a['name']}] 선물 계정 잔고", lambda ga=ga: {k: v for k, v in ga.account().items()
                                                       if k in ("total", "available", "position_mode", "in_dual_mode")})
        check(f"[{a['name']}] 청산 포지션 (최근 30일)", lambda ga=ga: f"{len(ga.position_close(now - 30 * 86400, now))}건")
        check(f"[{a['name']}] 잔고 내역 (최근 30일)", lambda ga=ga: f"{len(ga.account_book(now - 30 * 86400, now))}건")
    c = review.check_key()
    out.append({"name": "Claude API 키", "ok": c["ok"], "detail": f"{c['shape']}\n   {c['detail']}"})
    with db.session() as conn:
        out.append({"name": "마지막 동기화 기록", "ok": True, "detail": db.get_setting(conn, "balance_diag")})
        for a in accounts.extras(conn):
            out.append({"name": f"[{a['name']}] 마지막 동기화 기록", "ok": True,
                        "detail": db.get_setting(conn, accounts.setting_key("balance_diag", a["id"]))})
        errs = db.get_setting(conn, "sync_errors", [])
        if errs:
            out.append({"name": "지난 동기화에서 실패한 계정", "ok": False, "detail": "\n".join(errs)})
    return {"checks": out}


def _mask(v: str) -> str:
    return ("••••" + v[-4:]) if v else ""


@app.get("/api/settings")
def get_settings(request: Request):
    with db.session() as conn:
        who = me(request, conn)
        if not who["owner"]:
            return {"auth": auth.enabled(), "me": who}
        mem = [m["name"] for m in users.members(conn)]
    return {
        "me": who,
        "members": mem,
        "gate_key": _mask(config.GATE_API_KEY),
        "gate_secret": _mask(config.GATE_API_SECRET),
        "anthropic_key": _mask(os.getenv("ANTHROPIC_API_KEY", "")),
        "auto_sync_minutes": int(os.getenv("AUTO_SYNC_MINUTES", "0") or 0),
        "auth": auth.enabled(),
    }


@app.put("/api/settings")
def put_settings(request: Request, data: dict = Body(...)):
    """비워 둔 칸은 바꾸지 않습니다."""
    require_owner(request)
    mapping = {"gate_key": "GATE_API_KEY", "gate_secret": "GATE_API_SECRET", "anthropic_key": "ANTHROPIC_API_KEY"}
    # 복사할 때 딸려 오는 공백·따옴표·줄바꿈 제거
    clean = lambda v: "".join(str(v).split()).strip("'\"")
    values = {env: clean(data[k]) for k, env in mapping.items() if clean(data.get(k) or "")}
    if values:
        envfile.update(values)
    res = get_settings(request)
    if "ANTHROPIC_API_KEY" in values:
        res["claude_check"] = review.check_key()
    return res


@app.put("/api/settings/password")
def change_password(request: Request, current: str = Body(""), new: str = Body(...)):
    """내 비밀번호 변경 (형이든 동생이든 자기 것)."""
    if len(new) < 8:
        raise HTTPException(400, "비밀번호는 8자 이상으로 해주세요")
    with db.session() as conn:
        uid = request.state.uid
        old = users.hash_for(conn, uid)
        if auth.enabled() and not auth.verify_password(current, old or ""):
            raise HTTPException(401, "현재 비밀번호가 틀렸습니다")
        if users.find_by_password(conn, new) not in (None, uid):
            raise HTTPException(400, "다른 사람과 같은 비밀번호는 쓸 수 없습니다")
        h = auth.hash_password(new)
        if uid == users.OWNER:
            envfile.update({"APP_PASSWORD_HASH": h})
        else:
            db.set_setting(conn, "members", [
                {**m, "hash": h} if m["name"] == uid[2:] else m for m in users.members(conn)])
        return set_session(JSONResponse({"ok": True}), request, uid, h)


# ---------- 함께 쓰는 사람 (주인만) ----------
def _check_name(conn, name: str) -> str:
    name = name.strip()
    if not name or len(name) > 12 or any(c in name for c in "./\\:"):
        raise HTTPException(400, "이름은 1~12자로 해주세요 (. / : 제외)")
    return name


@app.post("/api/members")
def add_member(request: Request, name: str = Body(...), password: str = Body(...)):
    require_owner(request)
    with db.session() as conn:
        name = _check_name(conn, name)
        if name in users.names(conn):
            raise HTTPException(400, "이미 있는 이름입니다")
        if len(password) < 8:
            raise HTTPException(400, "비밀번호는 8자 이상으로 해주세요")
        if users.find_by_password(conn, password):
            raise HTTPException(400, "다른 사람과 같은 비밀번호는 쓸 수 없습니다")
        db.set_setting(conn, "members", users.members(conn) + [{"name": name, "hash": auth.hash_password(password)}])
    return {"ok": True}


@app.delete("/api/members/{name}")
def delete_member(request: Request, name: str):
    """계정만 지웁니다. 그 사람이 쓴 일지·매매자 표시는 그대로 남습니다."""
    require_owner(request)
    with db.session() as conn:
        db.set_setting(conn, "members", [m for m in users.members(conn) if m["name"] != name])
    return {"ok": True}


@app.put("/api/members/{name}/password")
def reset_member_password(request: Request, name: str, password: str = Body(..., embed=True)):
    require_owner(request)
    if len(password) < 8:
        raise HTTPException(400, "비밀번호는 8자 이상으로 해주세요")
    with db.session() as conn:
        if users.find_by_password(conn, password) not in (None, "m:" + name):
            raise HTTPException(400, "다른 사람과 같은 비밀번호는 쓸 수 없습니다")
        db.set_setting(conn, "members", [
            {**m, "hash": auth.hash_password(password)} if m["name"] == name else m for m in users.members(conn)])
    return {"ok": True}


@app.get("/api/backup")
def download_backup(request: Request):
    """지금 DB를 통째로 내려받기 (일지·리뷰·설정 전부. 키는 .env 에 있어서 들어있지 않음)."""
    require_owner(request)
    import tempfile

    name = f"journal-backup-{datetime.now(config.TZ).strftime('%Y%m%d-%H%M')}.db"
    tmp = backup.make_copy(Path(tempfile.mkdtemp()) / name)
    return FileResponse(tmp, filename=name, media_type="application/octet-stream")


@app.get("/api/backup/status")
def backup_status(request: Request):
    require_owner(request)
    return {"latest": backup.latest(), "keep": backup.KEEP}


# ---------- 게이트 계정 여러 개 (주인만) ----------
@app.get("/api/accounts")
def list_accounts(request: Request):
    require_owner(request)
    with db.session() as conn:
        out = accounts.all_accounts(conn)
        for a in out:
            a["positions"] = conn.execute("SELECT COUNT(*) c FROM positions WHERE COALESCE(account,'')=?", (a["id"],)).fetchone()["c"]
            a["last_sync"] = db.get_setting(conn, accounts.setting_key("last_sync_acct", a["id"]))
        return {"accounts": out}


def _clean_key(v) -> str:
    return "".join(str(v or "").split()).strip("'\"")


def _try_keys(key: str, secret: str) -> dict:
    from .gate import GateClient
    try:
        a = GateClient(key, secret).account()
    except GateError as e:
        msg = str(e)
        hint = ""
        if "IP" in msg.upper() or "FORBIDDEN" in msg.upper():
            hint = " → 이 키의 IP 허용 목록에 서버 IP(3.37.194.51)를 넣었는지 확인하세요."
        elif "INVALID_KEY" in msg.upper() or "SIGNATURE" in msg.upper():
            hint = " → Key / Secret 을 바꿔 넣었거나 잘못 복사했어요."
        raise HTTPException(400, f"이 키로 게이트에 접속하지 못했어요: {msg[:200]}{hint}")
    return {"total": a.get("total"), "position_mode": a.get("position_mode")}


@app.post("/api/accounts")
def add_account(request: Request, name: str = Body(...), key: str = Body(...), secret: str = Body(...)):
    require_owner(request)
    name, key, secret = name.strip(), _clean_key(key), _clean_key(secret)
    if not accounts.valid_name(name):
        raise HTTPException(400, "계정 이름은 1~12자로 해주세요")
    if not key or not secret:
        raise HTTPException(400, "API Key 와 Secret 을 모두 넣어 주세요")
    with db.session() as conn:
        existing = accounts.all_accounts(conn, with_keys=True)
        if any(a["name"] == name for a in existing):
            raise HTTPException(400, "이미 있는 계정 이름입니다")
        if any(a["key"] == key for a in existing):
            raise HTTPException(400, "이미 넣은 키예요")
    info = _try_keys(key, secret)
    with db.session() as conn:
        acc_id = accounts.add(conn, name, key, secret)
    return {"ok": True, "id": acc_id, "check": info}


@app.put("/api/accounts/{acc_id}")
def edit_account(request: Request, acc_id: str, data: dict = Body(...)):
    """이름 바꾸기, 또는 키 교체 (비워 두면 그대로)."""
    require_owner(request)
    if acc_id == "main":
        acc_id = accounts.MAIN
    with db.session() as conn:
        ids = accounts.names(conn)
        if acc_id not in ids:
            raise HTTPException(404, "계정을 찾을 수 없습니다")
        name = (data.get("name") or "").strip()
        if name and name != ids[acc_id]:
            if not accounts.valid_name(name) or name in ids.values():
                raise HTTPException(400, "계정 이름은 1~12자, 다른 계정과 겹치지 않게 해주세요")
            accounts.rename(conn, acc_id, name)
    key, secret = _clean_key(data.get("key")), _clean_key(data.get("secret"))
    if key or secret:
        if not (key and secret):
            raise HTTPException(400, "키를 바꾸려면 Key 와 Secret 을 둘 다 넣어 주세요")
        _try_keys(key, secret)
        if acc_id == accounts.MAIN:
            envfile.update({"GATE_API_KEY": key, "GATE_API_SECRET": secret})
        else:
            accounts.update_keys(acc_id, key, secret)
    return {"ok": True}


@app.delete("/api/accounts/{acc_id}")
def delete_account(request: Request, acc_id: str, purge: bool = False):
    """계정 연결 끊기. purge=true 면 그 계정에서 받은 포지션·일지·리뷰도 지움."""
    require_owner(request)
    with db.session() as conn:
        if acc_id not in {a["id"] for a in accounts.extras(conn)}:
            raise HTTPException(400, "처음 넣은 메인 계정은 지울 수 없어요 (키만 바꿀 수 있어요)")
        accounts.remove(conn, acc_id)
        n = 0
        if purge:
            ids = [r["id"] for r in conn.execute("SELECT id FROM positions WHERE account=?", (acc_id,))]
            for t, col in (("fills", "position_id"), ("candles", "position_id"), ("journals", "position_id"),
                           ("reviews", "position_id"), ("protect", "position_id"), ("positions", "id")):
                conn.executemany(f"DELETE FROM {t} WHERE {col}=?", [(i,) for i in ids])
            conn.execute("DELETE FROM acct_balance WHERE account=?", (acc_id,))
            n = len(ids)
        rule = users.auto_assign(conn)
        if acc_id in rule.get("by_account", {}):
            rule["by_account"].pop(acc_id)
            db.set_setting(conn, "auto_assign", rule)
    return {"ok": True, "deleted_positions": n}


@app.get("/api/auto-assign")
def get_auto_assign(request: Request):
    with db.session() as conn:
        return users.auto_assign(conn)


@app.put("/api/auto-assign")
def put_auto_assign(request: Request, default: str = Body(""), by_symbol: dict = Body({}), by_account: dict = Body({})):
    require_owner(request)
    with db.session() as conn:
        valid = users.names(conn)
        if default and default not in valid:
            raise HTTPException(400, "모르는 매매자입니다")
        clean = {}
        for sym, who in by_symbol.items():
            sym = str(sym).strip().upper().replace("_USDT", "")
            if sym and who in valid:
                clean[sym] = who
        acc_ids = set(accounts.names(conn))
        by_acc = {a: who for a, who in by_account.items() if a in acc_ids and who in valid}
        db.set_setting(conn, "auto_assign", {"default": default, "by_symbol": clean, "by_account": by_acc})
    return {"ok": True}


@app.post("/api/auto-assign/apply")
def run_auto_assign(request: Request):
    """매매자가 비어 있는 기존 포지션에 지금 규칙을 적용."""
    require_owner(request)
    with db.session() as conn:
        return {"assigned": users.apply_auto_assign(conn)}


@app.put("/api/owner-name")
def rename_owner(request: Request, name: str = Body(..., embed=True)):
    require_owner(request)
    with db.session() as conn:
        name, old = _check_name(conn, name), users.owner_name(conn)
        if name != old and name in users.names(conn):
            raise HTTPException(400, "이미 있는 이름입니다")
        db.set_setting(conn, "owner_name", name)
        conn.execute("UPDATE journals SET trader=? WHERE trader=?", (name, old))
        rule = users.auto_assign(conn)
        rule["default"] = name if rule.get("default") == old else rule.get("default", "")
        rule["by_symbol"] = {k: (name if v == old else v) for k, v in rule.get("by_symbol", {}).items()}
        rule["by_account"] = {k: (name if v == old else v) for k, v in rule.get("by_account", {}).items()}
        db.set_setting(conn, "auto_assign", rule)
    return {"ok": True}


@app.get("/api/rules")
def get_rules(request: Request, trader: str = ""):
    with db.session() as conn:
        name = trader or me(request, conn)["name"]
        return {"trader": name, "rules": db.get_setting(conn, users.rules_key(conn, name), "")}


@app.put("/api/rules")
def put_rules(request: Request, rules: str = Body(...), trader: str = Body("")):
    with db.session() as conn:
        who = me(request, conn)
        name = trader or who["name"]
        if name not in users.names(conn):
            raise HTTPException(400, "모르는 매매자입니다")
        if name != who["name"] and not who["owner"]:
            raise HTTPException(403, "자기 원칙만 바꿀 수 있습니다")
        db.set_setting(conn, users.rules_key(conn, name), rules)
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
