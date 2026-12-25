import getpass
import os
import re

from eth_account import Account

from ..envfile import load_env, write_env_updates
from ..util import get_json

PUSD = "0xC011a7E12a19f7B1f670d46F03B03f3342E82DFB"
DEFAULT_SAFE_WALLET = os.environ.get("PM_SAFE_WALLET", "").strip()
DEFAULT_OWNER_EOA = os.environ.get("PM_OWNER_ADDRESS", "").strip()
CLOB_SCOPE = "CLOB"


def generate_session_keypair():
    acct = Account.create()
    return acct.address, acct.key.hex()


def address_from_private_key(pk_hex):
    pk = pk_hex if pk_hex.startswith("0x") else "0x" + pk_hex
    return Account.from_key(pk).address


def _prompt_hidden(label):
    val = getpass.getpass(label).strip()
    if not val:
        raise RuntimeError(f"Empty input for {label}")
    return val


def read_owner_key_interactively():
    env_pk = os.environ.get("PM_OWNER_PRIVATE_KEY_ONESHOT", "").strip()
    if env_pk:
        return env_pk
    pk = _prompt_hidden("Owner master private key (input hidden, NEVER stored or printed): ")
    pk_clean = pk[2:] if pk.startswith("0x") else pk
    if not re.fullmatch(r"[0-9a-fA-F]{64}", pk_clean):
        raise RuntimeError("Invalid private key format (expected 64 hex chars).")
    return "0x" + pk_clean


def make_relayer_api_key_interactive(owner_addr):
    load_env()
    key = os.environ.get("PM_RELAYER_API_KEY", "").strip() or _prompt_hidden("Relayer API Key secret (from polymarket.com Settings -> API Keys, hidden): ")
    addr = os.environ.get("PM_RELAYER_API_ADDRESS", "").strip()
    if not addr:
        entered = input(f"Relayer API Key Signer Address [default {owner_addr}]: ").strip()
        addr = entered or owner_addr
    return key, addr


def _relayer_creds(owner_pk):
    owner_addr = address_from_private_key(owner_pk)
    rel_key, rel_addr = make_relayer_api_key_interactive(owner_addr)
    if rel_addr.lower() != owner_addr.lower():
        raise RuntimeError(
            f"Relayer key signer address {rel_addr} does not match owner key address {owner_addr}. "
            "Pass the Relayer key created by the owner account that owns the Deposit Wallet."
        )
    return rel_key, rel_addr


def _make_owner_client(owner_pk, wallet=None, rel_creds=None):
    from polymarket import RelayerApiKey, SecureClient

    from .live_client import get_pm_environment

    rel_key, rel_addr = rel_creds or _relayer_creds(owner_pk)
    return SecureClient.create(
        private_key=owner_pk,
        wallet=wallet,
        api_key=RelayerApiKey(key=rel_key, address=rel_addr),
        environment=get_pm_environment(),
    ), (rel_key, rel_addr)


def _target_deposit_wallet(client):
    wallet = client.wallet
    if client.wallet_type != "DEPOSIT_WALLET":
        raise RuntimeError(f"Expected DEPOSIT_WALLET, got {client.wallet_type} for {wallet}.")
    return wallet


def deploy_deposit_wallet(wallet_addr=None):
    owner_pk = read_owner_key_interactively()
    target = (wallet_addr or "").strip() or None
    client, _ = _make_owner_client(owner_pk, wallet=target)
    try:
        dw = _target_deposit_wallet(client)
        write_env_updates({"PM_DEPOSIT_WALLET_ADDRESS": dw})
        return {"wallet": dw, "wallet_type": client.wallet_type, "env_written": True}
    finally:
        client.close()


def approve_trading():
    load_env()
    dw = (os.environ.get("PM_DEPOSIT_WALLET_ADDRESS") or "").strip()
    if not dw:
        raise RuntimeError("Set/deploy Deposit Wallet first (`pm-owner deploy`).")
    owner_pk = read_owner_key_interactively()
    client, _ = _make_owner_client(owner_pk, wallet=dw)
    try:
        dw = _target_deposit_wallet(client)
        client.setup_trading_approvals()
        state = client.get_trading_approvals_state()
        extra_erc20 = 0
        extra_erc1155 = 0
        if not state.is_fully_approved:
            for a in state.missing.erc20 or ():
                h = client.approve_erc20(token_address=a.token_address, spender_address=a.spender, amount="max")
                h.wait()
                extra_erc20 += 1
            for a in state.missing.erc1155 or ():
                h = client.approve_erc1155_for_all(token_address=a.token_address, operator_address=a.operator, approved=True)
                h.wait()
                extra_erc1155 += 1
        after = client.get_trading_approvals_state()
        return {
            "wallet": dw,
            "is_fully_approved": bool(after.is_fully_approved),
            "extra_erc20": extra_erc20,
            "extra_erc1155": extra_erc1155,
        }
    finally:
        client.close()


def owner_verified_wallets(owner_addr):
    from polymarket._internal.environment import PRODUCTION_CONFIG
    from polymarket._internal.wallet import derive_beacon_deposit_wallet_address, derive_uups_deposit_wallet_address

    cfg = PRODUCTION_CONFIG.wallet_derivation
    wallets = {
        derive_beacon_deposit_wallet_address(owner_addr, cfg).lower(): "owner Deposit Wallet (beacon)",
        derive_uups_deposit_wallet_address(owner_addr, cfg).lower(): "owner Deposit Wallet (legacy UUPS)",
    }
    safe = os.environ.get("PM_SAFE_WALLET", DEFAULT_SAFE_WALLET).strip()
    if safe:
        wallets[safe.lower()] = "owner Safe (PM_SAFE_WALLET)"
    return wallets


def assert_recipient_owned_by_owner(recipient, owner_addr):
    label = owner_verified_wallets(owner_addr).get((recipient or "").strip().lower())
    if not label:
        raise RuntimeError(
            f"REFUSING transfer to {recipient}: not derived from owner {owner_addr} and not your Safe. "
            "Destination is restricted to owner-controlled wallets only."
        )
    return label


def transfer_pusd(amount_usd, from_wallet=None, to_wallet=None, confirm=False):
    if amount_usd <= 0:
        raise RuntimeError("Amount must be positive.")
    if not confirm:
        raise RuntimeError("Refusing value transfer without confirm=True (CLI --confirm TRANSFER).")
    load_env()
    to_w = (to_wallet or os.environ.get("PM_DEPOSIT_WALLET_ADDRESS") or "").strip()
    if not to_w:
        raise RuntimeError("Destination Deposit Wallet unknown; run `pm-owner deploy` or pass --to-wallet.")
    from_w = (from_wallet or os.environ.get("PM_SAFE_WALLET", "")).strip()
    if not from_w:
        raise RuntimeError("Source wallet unknown; pass --from-wallet or set PM_SAFE_WALLET.")
    owner_pk = read_owner_key_interactively()
    owner_addr = address_from_private_key(owner_pk)
    assert_recipient_owned_by_owner(to_w, owner_addr)
    print(f"[guard] VERIFIED recipient {to_w} is owner-controlled (owner EOA: {owner_addr}). Moving ${amount_usd:.6f} from {from_w}.")
    client, rel_creds = _make_owner_client(owner_pk, wallet=from_w)
    try:
        raw_amt = int(round(amount_usd * 1e6))
        handle = client.transfer_erc20(token_address=PUSD, recipient_address=to_w, amount=raw_amt)
        tx = handle.wait()
        dw_owner_client, _ = _make_owner_client(owner_pk, wallet=to_w, rel_creds=rel_creds)
        try:
            bal_after = None
            from .live_client import fetch_cash_usd
            try:
                bal_after = fetch_cash_usd(dw_owner_client)
            except Exception:
                pass
        finally:
            dw_owner_client.close()
        return {"from": from_wallet, "to": to_w, "amount_usd": amount_usd, "tx": str(tx), "dest_balance_usd": bal_after}
    finally:
        client.close()


def authorize_session(session_address=None, reuse_existing_env_key=True):
    load_env()
    dw = (os.environ.get("PM_DEPOSIT_WALLET_ADDRESS") or "").strip()
    existing_sk = (os.environ.get("PM_SESSION_PRIVATE_KEY") or "").strip()

    if session_address:
        sess_addr = session_address.strip()
        pk_to_save = None
    elif reuse_existing_env_key and existing_sk:
        pk_to_save = existing_sk if existing_sk.startswith("0x") else "0x" + existing_sk
        sess_addr = address_from_private_key(pk_to_save)
    else:
        sess_addr, pk_hex = generate_session_keypair()
        pk_to_save = pk_hex if pk_hex.startswith("0x") else "0x" + pk_hex

    if not dw:
        raise RuntimeError("PM_DEPOSIT_WALLET_ADDRESS missing; run `pm-owner deploy` first.")

    owner_pk = read_owner_key_interactively()
    client, _ = _make_owner_client(owner_pk, wallet=dw)
    try:
        dw = _target_deposit_wallet(client)
        client.authorize_session_key(address=sess_addr, scopes=[CLOB_SCOPE])
        keys = client.fetch_session_keys()
        match = next((k for k in keys if str(k.address).lower() == sess_addr.lower()), None)
        if match is None:
            raise RuntimeError(f"Session key {sess_addr} did not appear in fetch_session_keys after authorization.")
        scopes_norm = sorted(str(getattr(s, "value", s)).upper() for s in match.scopes)
        if scopes_norm != [CLOB_SCOPE]:
            raise RuntimeError(f"Unexpected session scopes {scopes_norm}; refusing to save key (wanted exactly ['CLOB']).")

        updates = {"PM_DEPOSIT_WALLET_ADDRESS": dw}
        if pk_to_save:
            updates["PM_SESSION_PRIVATE_KEY"] = pk_to_save
        write_env_updates(updates)
        return {
            "wallet": dw,
            "session_address": sess_addr,
            "scopes": scopes_norm,
            "valid_until": str(match.valid_until),
            "private_key_saved_to_env": bool(pk_to_save),
        }
    finally:
        client.close()


def revoke_session(session_address=None):
    load_env()
    dw = (os.environ.get("PM_DEPOSIT_WALLET_ADDRESS") or "").strip()
    addr = (session_address or "").strip()
    if not addr:
        sk = (os.environ.get("PM_SESSION_PRIVATE_KEY") or "").strip()
        if sk:
            addr = address_from_private_key(sk)
    if not dw or not addr:
        raise RuntimeError("Need Deposit Wallet address and session address to revoke.")
    owner_pk = read_owner_key_interactively()
    client, _ = _make_owner_client(owner_pk, wallet=dw)
    try:
        dw = _target_deposit_wallet(client)
        client.revoke_session_key(address=addr)
        return {"revoked": addr, "wallet": dw}
    finally:
        client.close()


def redeem_resolved(wallet_addr=None):
    load_env()
    w = (wallet_addr or os.environ.get("PM_DEPOSIT_WALLET_ADDRESS") or "").strip()
    if not w:
        raise RuntimeError("No wallet address provided and PM_DEPOSIT_WALLET_ADDRESS missing.")
    owner_pk = read_owner_key_interactively()
    client, _ = _make_owner_client(owner_pk, wallet=w)
    try:
        positions = list(client.list_positions(user=w, status="REDEEMABLE", page_size=100).iter_items())
        redeemed = []
        for p in positions:
            size = float(getattr(p, "current_size", 0) or 0)
            cid = getattr(p, "condition_id", None)
            if cid and size > 1e-9:
                handle = client.redeem_positions(condition_id=cid)
                handle.wait()
                redeemed.append({"condition_id": cid, "size": size, "title": getattr(p, "title", "")})
        return {"wallet": w, "redeemed_count": len(redeemed), "positions": redeemed}
    finally:
        client.close()
