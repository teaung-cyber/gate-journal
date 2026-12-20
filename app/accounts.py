"""여러 게이트 계정 (내 명의 다른 계정, 서브계정). 키는 .env 에만 두고 DB에는 이름만."""
import os
import re

from . import config, db, envfile

MAIN = ""  # 처음 넣은 계정 (.env 의 GATE_API_KEY)


def _env(name: str) -> str:
    return os.getenv(name, "").strip()


def extras(conn) -> list[dict]:
    return db.get_setting(conn, "gate_accounts", [])


def main_name(conn) -> str:
    return db.get_setting(conn, "account_main_name", "메인")


def all_accounts(conn, with_keys: bool = False) -> list[dict]:
    out = [{"id": MAIN, "name": main_name(conn), "key": config.GATE_API_KEY, "secret": config.GATE_API_SECRET}]
    for a in extras(conn):
        out.append({"id": a["id"], "name": a["name"],
                    "key": _env(f"GATE_KEY_{a['id'].upper()}"), "secret": _env(f"GATE_SECRET_{a['id'].upper()}")})
    if not with_keys:
        for a in out:
            k = a.pop("key")
            a.pop("secret")
            a["has_key"] = bool(k)
            a["key_tail"] = ("••••" + k[-4:]) if k else ""
    return out


def names(conn) -> dict[str, str]:
    return {a["id"]: a["name"] for a in all_accounts(conn)}


def multi(conn) -> bool:
    return bool(extras(conn))


def client(acc: dict):
    from .gate import GateClient
    return GateClient(acc["key"], acc["secret"])


def setting_key(base: str, acc_id: str) -> str:
    """계정별 동기화 상태 (메인은 예전 이름 그대로)."""
    return base if acc_id == MAIN else f"{base}:{acc_id}"


def add(conn, name: str, key: str, secret: str) -> str:
    lst = extras(conn)
    used = {a["id"] for a in lst}
    n = 2
    while f"a{n}" in used:
        n += 1
    acc_id = f"a{n}"
    envfile.update({f"GATE_KEY_{acc_id.upper()}": key, f"GATE_SECRET_{acc_id.upper()}": secret})
    lst.append({"id": acc_id, "name": name})
    db.set_setting(conn, "gate_accounts", lst)
    return acc_id


def update_keys(acc_id: str, key: str, secret: str) -> None:
    envfile.update({f"GATE_KEY_{acc_id.upper()}": key, f"GATE_SECRET_{acc_id.upper()}": secret})


def remove(conn, acc_id: str) -> None:
    db.set_setting(conn, "gate_accounts", [a for a in extras(conn) if a["id"] != acc_id])
    envfile.remove([f"GATE_KEY_{acc_id.upper()}", f"GATE_SECRET_{acc_id.upper()}"])


def rename(conn, acc_id: str, name: str) -> None:
    if acc_id == MAIN:
        db.set_setting(conn, "account_main_name", name)
        return
    db.set_setting(conn, "gate_accounts", [{**a, "name": name} if a["id"] == acc_id else a for a in extras(conn)])


def valid_name(name: str) -> bool:
    return bool(re.fullmatch(r"[^\s<>\"'&]{1}[^<>\"'&]{0,11}", name or ""))
