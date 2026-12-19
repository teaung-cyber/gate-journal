"""비밀번호 로그인 (서버에 올릴 때용).

.env 에 APP_PASSWORD_HASH 가 있으면 로그인을 요구하고, 없으면(내 PC에서 실행) 로그인 없이 열립니다.
"""
import base64
import hashlib
import hmac
import os
import secrets
import time
from collections import defaultdict, deque

COOKIE = "journal_session"
SESSION_DAYS = 30


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    dk = hashlib.scrypt(password.encode(), salt=salt, n=2**14, r=8, p=1)
    return "scrypt$" + base64.b64encode(salt).decode() + "$" + base64.b64encode(dk).decode()


def verify_password(password: str, stored: str) -> bool:
    try:
        _, salt_b64, dk_b64 = stored.split("$")
        salt, dk = base64.b64decode(salt_b64), base64.b64decode(dk_b64)
    except ValueError:
        return False
    test = hashlib.scrypt(password.encode(), salt=salt, n=2**14, r=8, p=1)
    return hmac.compare_digest(test, dk)


def enabled() -> bool:
    return bool(os.getenv("APP_PASSWORD_HASH"))


def _secret() -> bytes:
    s = os.getenv("SESSION_SECRET")
    if not s:
        # 재시작하면 다시 로그인해야 하지만 동작은 함
        s = _secret.fallback = getattr(_secret, "fallback", None) or secrets.token_hex(32)
    return s.encode()


def _pw_tag() -> str:
    # 비밀번호를 바꾸면 기존 세션이 모두 무효가 되도록
    return hashlib.sha256(os.getenv("APP_PASSWORD_HASH", "").encode()).hexdigest()[:12]


def make_token() -> str:
    exp = int(time.time()) + SESSION_DAYS * 86400
    body = f"{exp}.{_pw_tag()}"
    sig = hmac.new(_secret(), body.encode(), hashlib.sha256).hexdigest()
    return f"{body}.{sig}"


def check_token(token: str | None) -> bool:
    if not token:
        return False
    try:
        exp, tag, sig = token.split(".")
    except ValueError:
        return False
    good = hmac.new(_secret(), f"{exp}.{tag}".encode(), hashlib.sha256).hexdigest()
    return hmac.compare_digest(sig, good) and tag == _pw_tag() and int(exp) > time.time()


# 로그인 시도 제한: IP당 10분에 5번
_fails: dict[str, deque] = defaultdict(deque)


def too_many_attempts(ip: str) -> bool:
    q = _fails[ip]
    while q and q[0] < time.time() - 600:
        q.popleft()
    return len(q) >= 5


def record_failure(ip: str) -> None:
    _fails[ip].append(time.time())
