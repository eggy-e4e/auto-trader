"""macOS Keychain storage for trading keys (service com.autotrader.keys).

Secrets are never printed, placed in process argv, or returned by CLI status
commands. Both reads and writes use `/usr/bin/security`; items are created with
`-T /usr/bin/security` (no `-A`) so only Apple's security tool — invoked as a
subprocess by both Python and the SwiftUI widget — is on the item's ACL, and any
prior unrestricted ACL is replaced via delete + re-create on overwrite.
"""
import functools
import json
import os
import re
import subprocess
import sys

SERVICE = "com.autotrader.keys"
SECURITY_BIN = "/usr/bin/security"
_KEY_RE = re.compile(r"^[A-Z][A-Z0-9_]{2,60}$")

KEY_SPECS = {
    "PM_SESSION_PRIVATE_KEY": {
        "group": "Polymarket",
        "label": "CLOB Session Private Key",
        "secret": True,
        "kind": "evm_key",
        "tip": "CLOB-scoped session key (no withdrawals). Master EOA key is NEVER accepted or stored.",
    },
    "PM_DEPOSIT_WALLET_ADDRESS": {
        "group": "Polymarket",
        "label": "Deposit Wallet Address",
        "secret": False,
        "kind": "address",
        "tip": "Public Deposit Wallet (or Safe) address paired with the session key.",
    },
    "HL_AGENT_PRIVATE_KEY": {
        "group": "Hyperliquid",
        "label": "API / Agent Private Key",
        "secret": True,
        "kind": "evm_key",
        "tip": "Used for testnet orders only when data/hl_testnet_agent.json is absent. Loop hard-refuses mainnet URLs.",
    },
    "HL_MASTER_ADDRESS": {
        "group": "Hyperliquid",
        "label": "Master Public Address",
        "secret": False,
        "kind": "address",
        "tip": "Public wallet address for balance/account reads.",
    },
    "DYDX_PRIVATE_KEY": {
        "group": "dYdX Chain",
        "label": "Wallet Private Key (hex)",
        "secret": True,
        "kind": "evm_key",
        "tip": "Reserved for future live opt-in. Paper sleeves need no key.",
    },
    "ASTER_API_KEY": {
        "group": "Aster",
        "label": "API Key",
        "secret": True,
        "kind": "masked",
        "tip": "Reserved for future live opt-in. Paper sleeves need no key.",
    },
    "ASTER_API_SECRET": {
        "group": "Aster",
        "label": "API Secret",
        "secret": True,
        "kind": "masked",
        "tip": "Reserved for future live opt-in. Paper sleeves need no key.",
    },
    "LIGHTER_API_PRIVATE_KEY": {
        "group": "Lighter",
        "label": "API Private Key",
        "secret": True,
        "kind": "evm_key",
        "tip": "Reserved for future live opt-in. Paper sleeves need no key.",
    },
}


def is_available():
    return sys.platform == "darwin" and os.path.exists(SECURITY_BIN)


def _validate_key(key):
    if not _KEY_RE.match(key or "") or key not in KEY_SPECS:
        raise ValueError(f"Unsupported keychain key name: {key!r}")


@functools.lru_cache(maxsize=64)
def get_secret(key):
    _validate_key(key)
    if not is_available():
        return None
    try:
        p = subprocess.run(
            [SECURITY_BIN, "find-generic-password", "-s", SERVICE, "-a", key, "-w"],
            capture_output=True, text=True, timeout=5,
        )
    except Exception:
        return None
    if p.returncode != 0:
        return None
    val = p.stdout.rstrip("\r\n")
    return val or None


def set_secret(key, value):
    _validate_key(key)
    value = (value or "").strip()
    if not value or "\n" in value or "\r" in value or "\x00" in value:
        raise ValueError("Value must be non-empty single-line text")
    if not is_available():
        raise RuntimeError("macOS Keychain is only available on macOS")
    # Delete + create (instead of -U) strips any legacy `-A` ACL and lets bare
    # `-w` read from stdin without re-prompts; never put the secret in argv.
    subprocess.run(
        [SECURITY_BIN, "delete-generic-password", "-s", SERVICE, "-a", key],
        capture_output=True, text=True, timeout=10,
    )
    p = subprocess.run(
        [SECURITY_BIN, "add-generic-password", "-s", SERVICE, "-a", key, "-T", SECURITY_BIN, "-w"],
        input=f"{value}\n{value}\n", capture_output=True, text=True, timeout=10,
    )
    if p.returncode != 0:
        raise RuntimeError("Keychain write failed: " + (p.stderr or p.stdout).strip()[:120])
    get_secret.cache_clear()
    if get_secret(key) != value:
        raise RuntimeError("Keychain write verification failed")


def delete_secret(key):
    _validate_key(key)
    get_secret.cache_clear()
    if not is_available():
        return False
    p = subprocess.run(
        [SECURITY_BIN, "delete-generic-password", "-s", SERVICE, "-a", key],
        capture_output=True, text=True, timeout=10,
    )
    return p.returncode == 0


def key_status_json():
    from .config import DATA_DIR
    from .envfile import load_env

    load_env()
    agent_file = DATA_DIR / "hl_testnet_agent.json"
    agent_json = None
    if agent_file.exists():
        try:
            agent_json = json.loads(agent_file.read_text(encoding="utf-8"))
        except Exception:
            agent_json = None
    out = {}
    for key, spec in KEY_SPECS.items():
        kc_val = get_secret(key)
        src = None
        val = None
        info_override = None
        if kc_val:
            src, val = "keychain", kc_val
        elif os.environ.get(key):
            src, val = "env", os.environ[key].strip()
        elif agent_json and key in ("HL_AGENT_PRIVATE_KEY", "HL_MASTER_ADDRESS"):
            src = "file"
            info_override = agent_json.get("agent_address") if key == "HL_AGENT_PRIVATE_KEY" else agent_json.get("master")
        present = bool(val or info_override)
        info = None
        if info_override:
            info = info_override
        elif val:
            if spec["kind"] == "evm_key":
                try:
                    from eth_account import Account
                    pk = val if val.startswith("0x") else "0x" + val
                    info = Account.from_key(pk).address
                except Exception:
                    info = "invalid key format"
            elif spec["kind"] == "address":
                info = val
            else:
                info = (val[:4] + "…" + val[-4:]) if len(val) >= 10 else "set"
        out[key] = {
            "present": present,
            "source": src,
            "public_info": info,
            "label": spec["label"],
            "group": spec["group"],
        }
    return json.dumps({"available": is_available(), "service": SERVICE, "keys": out})
