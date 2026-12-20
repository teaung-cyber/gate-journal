"""사용자 (형 = 주인, 동생 등 = 함께 쓰는 사람).

- 주인 비밀번호: .env 의 APP_PASSWORD_HASH (기존 그대로)
- 함께 쓰는 사람: DB settings 의 members = [{"name": "동생", "hash": "scrypt$..."}]
- 매매자(trader)는 이름으로 일지에 저장합니다.
"""
import os

from . import auth, db

OWNER = "@owner"


def owner_name(conn) -> str:
    return db.get_setting(conn, "owner_name", "형")


def members(conn) -> list[dict]:
    return db.get_setting(conn, "members", [])


def names(conn) -> list[str]:
    return [owner_name(conn)] + [m["name"] for m in members(conn)]


def hash_for(conn, uid: str) -> str | None:
    if uid == OWNER:
        return os.getenv("APP_PASSWORD_HASH") or None
    if uid.startswith("m:"):
        return next((m["hash"] for m in members(conn) if m["name"] == uid[2:]), None)
    return None


def find_by_password(conn, password: str) -> str | None:
    if auth.verify_password(password, os.getenv("APP_PASSWORD_HASH", "")):
        return OWNER
    for m in members(conn):
        if auth.verify_password(password, m["hash"]):
            return "m:" + m["name"]
    return None


def describe(conn, uid: str) -> dict:
    if uid == OWNER:
        return {"uid": uid, "name": owner_name(conn), "owner": True}
    return {"uid": uid, "name": uid[2:], "owner": False}


def rules_key(conn, name: str) -> str:
    return "rules" if name == owner_name(conn) else f"rules:{name}"


def auto_assign(conn) -> dict:
    """새 포지션 자동 분류 규칙: {"default": "형" 또는 "", "by_symbol": {"NVDA": "동생", ...}}"""
    return db.get_setting(conn, "auto_assign", {"default": "", "by_symbol": {}})


def guess_trader(conn, contract: str, rule: dict | None = None, account: str = "") -> str:
    rule = rule or auto_assign(conn)
    sym = contract.split("_")[0].upper()
    t = rule.get("by_symbol", {}).get(sym) or rule.get("by_account", {}).get(account or "") or rule.get("default") or ""
    return t if t in names(conn) else ""


def apply_auto_assign(conn, only_ids: list[str] | None = None) -> int:
    """매매자가 비어 있는 포지션에 규칙 적용. 이미 고른 것은 건드리지 않음."""
    rule = auto_assign(conn)
    rows = conn.execute(
        """SELECT id, contract, COALESCE(account,'') account FROM positions p WHERE COALESCE(
             (SELECT trader FROM journals j WHERE j.position_id=p.id), '') = ''"""
    ).fetchall()
    n = 0
    for r in rows:
        if only_ids is not None and r["id"] not in only_ids:
            continue
        t = guess_trader(conn, r["contract"], rule, r["account"])
        if t:
            conn.execute(
                """INSERT INTO journals(position_id, trader, updated_at) VALUES (?,?,strftime('%s','now'))
                   ON CONFLICT(position_id) DO UPDATE SET trader=excluded.trader""",
                (r["id"], t),
            )
            n += 1
    return n
