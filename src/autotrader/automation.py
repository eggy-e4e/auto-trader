import os
import plistlib
import subprocess
import time
from pathlib import Path

from .config import DATA_DIR, ROOT

LABEL = "com.autotrader.pm-live"
PLIST_PATH = Path.home() / "Library" / "LaunchAgents" / f"{LABEL}.plist"
LOG_DIR = DATA_DIR / "logs"


def _domain():
    return f"gui/{os.getuid()}"


def _run(args, timeout=20):
    try:
        p = subprocess.run(args, capture_output=True, text=True, timeout=timeout)
        return p.returncode, (p.stdout or "") + (p.stderr or "")
    except Exception as e:
        return 1, str(e)


def write_plist(interval_sec=60):
    PLIST_PATH.parent.mkdir(parents=True, exist_ok=True)
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    py = ROOT / ".venv" / "bin" / "python"
    payload = {
        "Label": LABEL,
        "ProgramArguments": [
            str(py), "-m", "autotrader",
            "pm-live-loop", "--interval", str(int(interval_sec)), "--confirm", "LIVE",
        ],
        "WorkingDirectory": str(ROOT),
        "EnvironmentVariables": {"PYTHONPATH": str(ROOT / "src")},
        "RunAtLoad": True,
        "KeepAlive": {"SuccessfulExit": False},
        "ThrottleInterval": 30,
        "StandardOutPath": str(LOG_DIR / "pm-live.out.log"),
        "StandardErrorPath": str(LOG_DIR / "pm-live.err.log"),
    }
    with PLIST_PATH.open("wb") as f:
        plistlib.dump(payload, f)
    os.chmod(PLIST_PATH, 0o644)
    return PLIST_PATH


def is_loaded():
    rc, _ = _run(["launchctl", "print", f"{_domain()}/{LABEL}"], timeout=5)
    return rc == 0


def automation_state():
    out = ""
    if is_loaded():
        _, out = _run(["launchctl", "print", f"{_domain()}/{LABEL}"], timeout=5)
    running = "state = running" in out
    pid = None
    for line in out.splitlines():
        s = line.strip()
        if s.startswith("pid = "):
            try:
                pid = int(s.split("=", 1)[1].strip())
            except ValueError:
                pass
    return {"installed": PLIST_PATH.exists(), "loaded": is_loaded(), "running": running, "pid": pid}


def start_automation(interval_sec=60):
    write_plist(interval_sec)
    _run(["launchctl", "enable", f"{_domain()}/{LABEL}"])
    if is_loaded():
        _run(["launchctl", "bootout", f"{_domain()}/{LABEL}"])
        for _ in range(20):
            if not is_loaded():
                break
            time.sleep(0.25)
    rc, out = _run(["launchctl", "bootstrap", _domain(), str(PLIST_PATH)])
    if rc != 0 and "already bootstrapped" not in out.lower():
        time.sleep(0.6)
        rc, out = _run(["launchctl", "bootstrap", _domain(), str(PLIST_PATH)])
    if rc != 0 and "already bootstrapped" not in out.lower():
        raise RuntimeError(f"launchctl bootstrap failed: {out.strip()[:200]}")
    return automation_state()


def stop_automation():
    if is_loaded():
        _run(["launchctl", "bootout", f"{_domain()}/{LABEL}"])
    _run(["launchctl", "disable", f"{_domain()}/{LABEL}"])
    return automation_state()
