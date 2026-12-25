import hashlib
import json
import os
import re
from decimal import Decimal

from ..config import DATA_DIR
from ..envfile import load_env
from ..util import parse_iso

CREDS_CACHE_PATH = DATA_DIR / "pm_session_clob_creds.json"
MIN_GTD_LEAD_SEC = 195
CLOB_EARLY_EXPIRY_SEC = 60


class SessionConfigError(RuntimeError):
    pass


def parse_cash_usd(raw_balance):
    d = Decimal(str(raw_balance))
    if d == d.to_integral_value():
        return float(d) / 1e6
    return float(d)


def compute_gtd_expiration(now_ts, ttl_minutes, game_start_iso=None, cutoff_minutes=45):
    now_ts = int(now_ts)
    target_end = now_ts + int(ttl_minutes * 60)
    if game_start_iso:
        gdt = parse_iso(game_start_iso)
        if gdt:
            cutoff_ts = int(gdt.timestamp()) - int(cutoff_minutes * 60)
            target_end = min(target_end, cutoff_ts)
    stated_exp = int(target_end) + CLOB_EARLY_EXPIRY_SEC
    if stated_exp < now_ts + MIN_GTD_LEAD_SEC:
        return None
    return stated_exp


def _save_creds_cache(fingerprint, wallet, creds):
    payload = {
        "fingerprint": fingerprint,
        "wallet": wallet.lower(),
        "credentials": {"key": creds.key, "secret": creds.secret, "passphrase": creds.passphrase},
    }
    CREDS_CACHE_PATH.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(str(CREDS_CACHE_PATH), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(payload, f)
    finally:
        os.chmod(CREDS_CACHE_PATH, 0o600)


def _load_creds_cache(fingerprint, wallet):
    if not CREDS_CACHE_PATH.exists():
        return None
    try:
        data = json.loads(CREDS_CACHE_PATH.read_text(encoding="utf-8"))
        if data.get("fingerprint") != fingerprint or (data.get("wallet") or "").lower() != wallet.lower():
            return None
        from polymarket.models.clob.api_key import ApiKeyCreds
        return ApiKeyCreds(**data["credentials"])
    except Exception:
        return None


DEFAULT_POLYGON_RPC_URL = "https://polygon-bor-rpc.publicnode.com"


def get_pm_environment():
    from dataclasses import replace

    from polymarket._internal.environment import get_environment_config, with_environment_config
    from polymarket.environments import PRODUCTION

    rpc_url = (os.environ.get("PM_POLYGON_RPC_URL") or "").strip() or DEFAULT_POLYGON_RPC_URL
    cfg = replace(get_environment_config(PRODUCTION), rpc_url=rpc_url)
    return with_environment_config(PRODUCTION, config=cfg)


def get_session_client(wallet_addr=None, session_key=None):
    load_env()
    sk = (session_key or os.environ.get("PM_SESSION_PRIVATE_KEY") or "").strip()
    wallet = (wallet_addr or os.environ.get("PM_DEPOSIT_WALLET_ADDRESS") or "").strip()
    if not sk or not wallet:
        missing = []
        if not sk:
            missing.append("PM_SESSION_PRIVATE_KEY (run `python -m autotrader pm-session-keygen`)")
        if not wallet:
            missing.append("PM_DEPOSIT_WALLET_ADDRESS (run `python -m autotrader pm-owner deploy` with Relayer API key)")
        raise SessionConfigError("Missing in .env: " + " and ".join(missing))
    sk_clean = sk[2:] if sk.startswith("0x") else sk
    if not re.fullmatch(r"[0-9a-fA-F]{64}", sk_clean) or not re.fullmatch(r"0x[0-9a-fA-F]{40}", wallet):
        raise SessionConfigError("Malformed PM_SESSION_PRIVATE_KEY or PM_DEPOSIT_WALLET_ADDRESS in .env.")

    from polymarket import SecureClient

    env = get_pm_environment()
    sk_norm = "0x" + sk_clean
    fp = hashlib.sha256(sk_norm.encode()).hexdigest()
    cached = _load_creds_cache(fp, wallet)
    client = None
    if cached is not None:
        try:
            client = SecureClient.create(private_key=sk_norm, wallet=wallet, credentials=cached, environment=env)
        except Exception:
            client = None
    if client is None:
        try:
            client = SecureClient.create(private_key=sk_norm, wallet=wallet, environment=env)
        except Exception as e:
            raise SessionConfigError(f"Could not initialize Polymarket session client: {e}") from e
        if getattr(client, "credentials", None):
            try:
                _save_creds_cache(fp, wallet, client.credentials)
            except Exception:
                pass

    if client.wallet_type != "DEPOSIT_WALLET":
        wt = client.wallet_type
        client.close()
        raise SessionConfigError(
            f"Refusing to trade: wallet {wallet} resolved to wallet_type={wt}, expected DEPOSIT_WALLET. "
            "Option A requires a Deposit Wallet + CLOB-only Session Key."
        )
    return client


def fetch_cash_usd(client):
    bal = client.get_balance_allowance(asset_type="COLLATERAL")
    return parse_cash_usd(bal.balance)


def fetch_approvals_ok(client):
    st = client.get_trading_approvals_state()
    return bool(st.is_fully_approved)


def fetch_session_open_orders(client):
    page = client.list_open_orders().first_page()
    return list(page.items or [])


def fetch_wallet_open_orders(client):
    page = client.list_wallet_open_orders().first_page()
    return list(page.items or [])


def get_order_safe(client, order_id):
    try:
        return client.get_order(order_id=order_id)
    except Exception:
        return None


def place_post_only_buy(client, cand, expiration_ts):
    try:
        r = client.place_limit_order(
            asset_id=str(cand["token_id"]),
            side="BUY",
            price=f"{cand['limit_price']:.2f}",
            size=f"{int(cand['shares'])}",
            post_only=True,
            expiration=int(expiration_ts),
        )
    except Exception as e:
        return {"ok": False, "code": type(e).__name__, "reason": str(e)[:200], "status": "rejected"}
    if getattr(r, "ok", False):
        return {"ok": True, "order_id": r.order_id, "status": r.status, "code": "", "reason": ""}
    return {
        "ok": False,
        "code": getattr(r, "code", "rejected") or "rejected",
        "reason": getattr(r, "message", "order rejected") or "order rejected",
        "status": "rejected",
    }


def place_post_only_sell(client, token_id, price, size, expiration_ts):
    try:
        r = client.place_limit_order(
            asset_id=str(token_id),
            side="SELL",
            price=f"{float(price):.2f}",
            size=f"{int(size)}",
            post_only=True,
            expiration=int(expiration_ts),
        )
    except Exception as e:
        return {"ok": False, "code": type(e).__name__, "reason": str(e)[:200], "status": "rejected"}
    if getattr(r, "ok", False):
        return {"ok": True, "order_id": r.order_id, "status": r.status, "code": "", "reason": ""}
    return {
        "ok": False,
        "code": getattr(r, "code", "rejected") or "rejected",
        "reason": getattr(r, "message", "order rejected") or "order rejected",
        "status": "rejected",
    }


def cancel_orders_safe(client, order_ids):
    ids = [str(i) for i in order_ids if i]
    if not ids:
        return []
    try:
        res = client.cancel_orders(order_ids=ids)
        return list(res.canceled or [])
    except Exception:
        return []


def cancel_all_own_orders(client):
    try:
        res = client.cancel_all()
        return list(res.canceled or [])
    except Exception:
        return []
