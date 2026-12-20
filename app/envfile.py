"""화면에서 입력한 키/설정을 .env 파일에 저장."""
import os

from . import config

ENV_PATH = config.ROOT / ".env"


def update(values: dict[str, str]) -> None:
    lines = ENV_PATH.read_text().splitlines() if ENV_PATH.exists() else []
    seen = set()
    out = []
    for line in lines:
        key = line.split("=", 1)[0].strip() if "=" in line and not line.lstrip().startswith("#") else None
        if key in values:
            out.append(f"{key}={values[key]}")
            seen.add(key)
        else:
            out.append(line)
    out += [f"{k}={v}" for k, v in values.items() if k not in seen]
    ENV_PATH.write_text("\n".join(out) + "\n")
    os.chmod(ENV_PATH, 0o600)
    for k, v in values.items():
        os.environ[k] = v
    # 실행 중인 설정에도 반영
    config.GATE_API_KEY = os.getenv("GATE_API_KEY", "").strip()
    config.GATE_API_SECRET = os.getenv("GATE_API_SECRET", "").strip()


def remove(keys: list[str]) -> None:
    if not ENV_PATH.exists():
        return
    lines = ENV_PATH.read_text().splitlines()
    keep = [l for l in lines if not ("=" in l and l.split("=", 1)[0].strip() in keys)]
    ENV_PATH.write_text("\n".join(keep) + "\n")
    os.chmod(ENV_PATH, 0o600)
    for k in keys:
        os.environ.pop(k, None)
