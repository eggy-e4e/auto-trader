import getpass
import json
import os
from pathlib import Path

from eth_account import Account
from hyperliquid.exchange import Exchange
import hyperliquid.utils.constants as C

from .config import DATA_DIR

EXPECTED_MASTER = os.environ.get("HL_MASTER_ADDRESS", "").strip()
AGENT_PATH = DATA_DIR / "hl_testnet_agent.json"
RESULT_PATH = DATA_DIR / "hl_testnet_auth_result.json"


def _write_json_0600(path: Path, payload: dict) -> None:
    fd = os.open(str(path), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(payload, f)
    finally:
        os.chmod(path, 0o600)


def main() -> int:
    print("Hyperliquid TESTNET agent authorization ONLY (zero real money).")
    master = EXPECTED_MASTER or input("Expected master wallet address (public 0x address): ").strip()
    if not master.startswith("0x") or len(master) != 42:
        print("Invalid master wallet address format. Nothing signed.")
        return 2
    pk = getpass.getpass("Enter master private key (hidden, never saved, testnet signatures only): ").strip()
    try:
        acct = Account.from_key(pk)
    except Exception:
        print("Invalid key format. Nothing signed.")
        return 2
    pk = None
    if acct.address.lower() != master.lower():
        print(f"Address mismatch: key belongs to {acct.address}, aborting without signing anything.")
        return 3

    assert C.TESTNET_API_URL != C.MAINNET_API_URL
    ex = Exchange(acct, base_url=C.TESTNET_API_URL)
    pk = None

    out = {"testnet_url": C.TESTNET_API_URL, "master": master}
    try:
        resp, agent_key = ex.approve_agent("at-testnet")
        out["approve_agent_resp"] = resp
        print("approve_agent response:", resp)
        if resp.get("status") != "ok":
            _write_json_0600(RESULT_PATH, {**out, "ok": False})
            return 4
        agent_acct = Account.from_key(agent_key)
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        _write_json_0600(AGENT_PATH, {"private_key": agent_key, "agent_address": agent_acct.address, "master": master})
        out["agent_address"] = agent_acct.address
        print("Agent key saved locally (0600):", AGENT_PATH, "agent:", agent_acct.address)

        tr = ex.usd_class_transfer(100.0, True)
        out["master_usd_class_transfer_100_resp"] = tr
        print("Internal testnet spot->perp transfer (100 mock USDC to own perp):", tr)
    except Exception as e:
        out["exception"] = f"{type(e).__name__}: {e}"
        print("Exception:", out["exception"])

    ok = out.get("approve_agent_resp", {}).get("status") == "ok"
    _write_json_0600(RESULT_PATH, {**out, "ok": ok})
    print("\nDONE — master key was never written to disk and is discarded now. You can close this window.")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
