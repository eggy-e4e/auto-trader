import os
import stat
from pathlib import Path

from .config import ROOT

ENV_PATH = ROOT / ".env"


def parse_env_text(text):
    out = {}
    for line in (text or "").splitlines():
        s = line.strip()
        if not s or s.startswith("#") or "=" not in s:
            continue
        if s.startswith("export "):
            s = s[len("export "):].strip()
        k, v = s.split("=", 1)
        k = k.strip()
        v = v.strip()
        if len(v) >= 2 and v[0] == v[-1] and v[0] in ("'", '"'):
            v = v[1:-1]
        if k:
            out[k] = v
    return out


def ensure_private(path=ENV_PATH):
    path = Path(path)
    if path.exists() and stat.S_IMODE(path.stat().st_mode) & 0o077:
        os.chmod(path, 0o600)


KEYCHAIN_OVERRIDABLE = ("PM_SESSION_PRIVATE_KEY", "PM_DEPOSIT_WALLET_ADDRESS")


def load_env(path=ENV_PATH, override=False):
    path = Path(path)
    initial_env = dict(os.environ)
    vals = {}
    if path.exists():
        ensure_private(path)
        vals = parse_env_text(path.read_text(encoding="utf-8"))
        for k, v in vals.items():
            if override or not os.environ.get(k):
                os.environ[k] = v
    if sys_platform_darwin():
        from .keychain import get_secret
        for k in KEYCHAIN_OVERRIDABLE:
            if k not in initial_env:
                kv = get_secret(k)
                if kv:
                    os.environ[k] = kv
                    vals[k] = kv
    return vals


def sys_platform_darwin():
    import sys
    return sys.platform == "darwin"


def write_env_updates(updates, path=ENV_PATH):
    path = Path(path)
    existing_lines = path.read_text(encoding="utf-8").splitlines() if path.exists() else []
    remaining = dict(updates)
    out_lines = []
    for line in existing_lines:
        s = line.strip()
        if s and not s.startswith("#") and "=" in s:
            k = s.split("=", 1)[0].strip().removeprefix("export ").strip()
            if k in remaining:
                out_lines.append(f"{k}={remaining.pop(k)}")
                continue
        out_lines.append(line)
    if remaining and out_lines and out_lines[-1].strip():
        out_lines.append("")
    for k, v in remaining.items():
        out_lines.append(f"{k}={v}")
    fd = os.open(str(path), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write("\n".join(out_lines) + "\n")
    finally:
        os.chmod(path, 0o600)
