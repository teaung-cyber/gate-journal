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
