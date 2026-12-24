#!/usr/bin/env python3
"""Isolated native Bitcoin testnet4 batched staker payout module.

Distributes accrued BTC-leg commissions (from SeqDEX BTC rails and BTC-settled
Levo sales) pro-rata to Sequentia stakers and pool delegators on Bitcoin L1
(`testnet4`) using a strictly allowlisted dedicated wallet (`staker-fee-btc`).

Safety invariants:
  - Disabled by default (`BTC_PAYOUT_ENABLED=false`).
  - Enforces a strict wallet allowlist (`ALLOWED_BTC_WALLETS = {"staker-fee-btc"}`)
    and verifies `getwalletinfo()["walletname"] == wallet` before any fund/sign/send.
  - Allows ONLY BIP-141 P2WPKH (`0014<20B>` -> `tb1q...`) for direct
    Sequentia-to-Bitcoin-L1 address derivation (BIP-141 P2WPKH hashes the raw
    compressed secp256k1 pubkey identically on both chains). Rejects P2TR
    (`5120...`) because Sequentia uses `TapTweak/elements` rather than Bitcoin's
    `TapTweak`. Non-P2WPKH shares are tracked in a dedicated `unpayable_sats`
    bucket and never redistributed to other stakers.
  - Uses confirmed coins only (`minconf=1`), RBF (`replaceable=True`), clamped
    fee rate `[30, 500]` sat/vB, hard absolute fee cap (`MAX_BTC_BATCH_FEE_SATS`),
    and counts `total_sats + fee_sats` against `MAX_BTC_DAY_SATS`.
  - Uses crash-safe persist-with-fsync BEFORE broadcast: locks selected inputs
    via `lockunspent(False, inputs)`, stores `raw_hex` and `inputs` in the
    `"sending"` batch record, fsyncs state, broadcasts, and rebroadcasts the
    identical `raw_hex` on timeout/ambiguous errors until confirmed or an input
    is spent by a different confirmed transaction.
"""

from __future__ import annotations

import hashlib
import logging
import struct
import time
from decimal import Decimal, InvalidOperation, ROUND_DOWN
from typing import Any, Callable

COIN = 100_000_000
COIN_DEC = Decimal(COIN)
BPS_DENOM = 10_000

DEFAULT_BTC_WALLET = "staker-fee-btc"
ALLOWED_BTC_WALLETS = frozenset({"staker-fee-btc"})

DEFAULT_MAX_BTC_BATCH_SATS = 2_000_000      # 0.02 tBTC
DEFAULT_MAX_BTC_DAY_SATS = 5_000_000        # 0.05 tBTC
DEFAULT_MIN_BTC_PAYOUT_SATS = 5_000         # 5,000 sats per recipient
DEFAULT_MAX_BTC_BATCH_FEE_SATS = 250_000    # 0.0025 tBTC hard absolute fee cap
DEFAULT_BTC_BATCH_INTERVAL = 6 * 3600       # 6 hours

MIN_BTC_FEE_RATE_SAT_VB = 30
MAX_BTC_FEE_RATE_SAT_VB = 500

MAX_BATCH_RECORDS = 50
BATCH_RETENTION_DAYS = 14

# Explicit JSON-RPC consensus/policy rejection codes on sendrawtransaction.
RPC_VERIFY_ERROR = -25
RPC_VERIFY_REJECTED = -26
RPC_DESERIALIZATION_ERROR = -22
RPC_INVALID_ADDRESS_OR_KEY = -5

log = logging.getLogger("seq-fee-distributor.btc")


# --- Pure-Python RIPEMD-160 (OpenSSL 3 disables ripemd160 by default) --------

_RL_SHIFT = [
    11, 14, 15, 12, 5, 8, 7, 9, 11, 13, 14, 15, 6, 7, 9, 8,
    7, 6, 8, 13, 11, 9, 7, 15, 7, 12, 15, 9, 11, 7, 13, 12,
    11, 13, 6, 7, 14, 9, 13, 15, 14, 8, 13, 6, 5, 12, 7, 5,
    11, 12, 14, 15, 14, 15, 9, 8, 9, 14, 5, 6, 8, 6, 5, 12,
    9, 15, 5, 11, 6, 8, 13, 12, 5, 12, 13, 14, 11, 8, 5, 6,
]
_RR_SHIFT = [
    8, 9, 9, 11, 13, 15, 15, 5, 7, 7, 8, 11, 14, 14, 12, 6,
    9, 13, 15, 7, 12, 8, 9, 11, 7, 7, 12, 7, 6, 15, 13, 11,
    9, 7, 15, 11, 8, 6, 6, 14, 12, 13, 5, 14, 13, 13, 7, 5,
    15, 5, 8, 11, 14, 14, 6, 14, 6, 9, 12, 9, 12, 5, 15, 8,
    8, 5, 12, 9, 12, 5, 14, 6, 8, 13, 6, 5, 15, 13, 11, 11,
]
_RL_IDX = [
    0, 1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15,
    7, 4, 13, 1, 10, 6, 15, 3, 12, 0, 9, 5, 2, 14, 11, 8,
    3, 10, 14, 4, 9, 15, 8, 1, 2, 7, 0, 6, 13, 11, 5, 12,
    1, 9, 11, 10, 0, 8, 12, 4, 13, 3, 7, 15, 14, 5, 6, 2,
    4, 0, 5, 9, 7, 12, 2, 10, 14, 1, 3, 8, 11, 6, 15, 13,
]
_RR_IDX = [
    5, 14, 7, 0, 9, 2, 11, 4, 13, 6, 15, 8, 1, 10, 3, 12,
    6, 11, 3, 7, 0, 13, 5, 10, 14, 15, 8, 12, 4, 9, 1, 2,
    15, 5, 1, 3, 7, 14, 6, 9, 11, 8, 12, 2, 10, 0, 4, 13,
    8, 6, 4, 1, 3, 11, 15, 0, 5, 12, 2, 13, 9, 7, 10, 14,
    12, 15, 10, 4, 1, 5, 8, 7, 6, 2, 13, 14, 0, 3, 9, 11,
]


def _rol32(x: int, n: int) -> int:
    return ((x << n) | (x >> (32 - n))) & 0xFFFFFFFF


def _ripemd160_f(j: int, x: int, y: int, z: int) -> int:
    if j < 16:
        return x ^ y ^ z
    if j < 32:
        return (x & y) | (~x & z)
    if j < 48:
        return (x | ~y) ^ z
    if j < 64:
        return (x & z) | (y & ~z)
    return x ^ (y | ~z)


def ripemd160(data: bytes) -> bytes:
    """Compute RIPEMD-160 digest without requiring OpenSSL legacy providers."""
    h0, h1, h2, h3, h4 = 0x67452301, 0xEFCDAB89, 0x98BADCFE, 0x10325476, 0xC3D2E1F0
    msg = bytearray(data)
    bit_len = len(msg) * 8
    msg.append(0x80)
    while (len(msg) % 64) != 56:
        msg.append(0)
    msg += struct.pack("<Q", bit_len)

    kl = (0x00000000, 0x5A827999, 0x6ED9EBA1, 0x8F1BBCDC, 0xA953FD4E)
    kr = (0x50A28BE6, 0x5C4DD124, 0x6D703EF3, 0x7A6D76E9, 0x00000000)

    for off in range(0, len(msg), 64):
        x = struct.unpack_from("<16I", msg, off)
        al, bl, cl, dl, el = h0, h1, h2, h3, h4
        ar, br, cr, dr, er = h0, h1, h2, h3, h4
        for j in range(80):
            rnd = j // 16
            t = (_rol32((al + _ripemd160_f(j, bl, cl, dl) + x[_RL_IDX[j]] + kl[rnd]) & 0xFFFFFFFF,
                        _RL_SHIFT[j]) + el) & 0xFFFFFFFF
            al, el, dl, cl, bl = el, dl, _rol32(cl, 10), bl, t
            t = (_rol32((ar + _ripemd160_f(79 - j, br, cr, dr) + x[_RR_IDX[j]] + kr[rnd]) & 0xFFFFFFFF,
                        _RR_SHIFT[j]) + er) & 0xFFFFFFFF
            ar, er, dr, cr, br = er, dr, _rol32(cr, 10), br, t
        t = (h1 + cl + dr) & 0xFFFFFFFF
        h1 = (h2 + dl + er) & 0xFFFFFFFF
        h2 = (h3 + el + ar) & 0xFFFFFFFF
        h3 = (h4 + al + br) & 0xFFFFFFFF
        h4 = (h0 + bl + cr) & 0xFFFFFFFF
        h0 = t
    return struct.pack("<5I", h0, h1, h2, h3, h4)


def hash160(data: bytes) -> bytes:
    return ripemd160(hashlib.sha256(data).digest())


# --- BIP-173 Bech32 P2WPKH encoding ------------------------------------------

_CHARSET = "qpzry9x8gf2tvdw0s3jn54khce6mua7l"
_BECH32_CONST = 1


def _polymod(values: list[int]) -> int:
    gen = (0x3B6A57B2, 0x26508E6D, 0x1EA119FA, 0x3D4233DD, 0x2A1462B3)
    chk = 1
    for v in values:
        top = chk >> 25
        chk = ((chk & 0x1FFFFFF) << 5) ^ v
        for i in range(5):
            chk ^= gen[i] if ((top >> i) & 1) else 0
    return chk


def _hrp_expand(hrp: str) -> list[int]:
    return [ord(c) >> 5 for c in hrp] + [0] + [ord(c) & 31 for c in hrp]


def _convertbits(data: bytes, frombits: int, tobits: int) -> list[int]:
    acc = 0
    bits = 0
    ret: list[int] = []
    maxv = (1 << tobits) - 1
    for v in data:
        acc = (acc << frombits) | v
        bits += frombits
        while bits >= tobits:
            bits -= tobits
            ret.append((acc >> bits) & maxv)
    if bits:
        ret.append((acc << (tobits - bits)) & maxv)
    return ret


def encode_p2wpkh_address(hrp: str, witprog20: bytes) -> str:
    """Encode a 20-byte BIP-141 P2WPKH witness program as Bech32 (version 0)."""
    if len(witprog20) != 20:
        raise ValueError("P2WPKH witness program must be exactly 20 bytes")
    data = [0] + _convertbits(witprog20, 8, 5)
    polymod = _polymod(_hrp_expand(hrp) + data + [0, 0, 0, 0, 0, 0]) ^ _BECH32_CONST
    checksum = [(polymod >> 5 * (5 - i)) & 31 for i in range(6)]
    return hrp + "1" + "".join(_CHARSET[d] for d in data + checksum)


def script_pubkey_to_btc_address(spk_hex: str, hrp: str = "tb") -> str | None:
    """Convert a standard BIP-141 P2WPKH (`0014<20B>`) scriptPubKey to a Bitcoin
    Bech32 address (`tb1q...`).

    Explicitly rejects P2TR (`5120<32B>`) and all other scripts: Sequentia uses
    `TapTweak/elements` rather than Bitcoin's `TapTweak`, so sending Bitcoin L1
    funds to a Sequentia taproot scriptPubKey is unsafe without explicit opt-in
    Bitcoin address registration.
    """
    s = str(spk_hex or "").strip().lower()
    try:
        raw = bytes.fromhex(s)
    except ValueError:
        return None
    if len(raw) == 22 and raw[0] == 0x00 and raw[1] == 0x14:
        return encode_p2wpkh_address(hrp, raw[2:])
    return None


def compressed_pubkey_to_btc_address(pubkey_hex: str, hrp: str = "tb") -> str | None:
    """Convert a 33-byte compressed secp256k1 pubkey to its BIP-141 P2WPKH address."""
    s = str(pubkey_hex or "").strip().lower()
    if len(s) != 66:
        return None
    try:
        raw = bytes.fromhex(s)
    except ValueError:
        return None
    if len(raw) != 33 or raw[0] not in (0x02, 0x03):
        return None
    return encode_p2wpkh_address(hrp, hash160(raw))


def sats_to_btc_str(sats: int) -> str:
    d = (Decimal(int(sats)) / COIN_DEC).quantize(Decimal("0.00000001"), rounding=ROUND_DOWN)
    return format(d, "f")


def btc_amount_to_sats(val: Any) -> int:
    try:
        d = val if isinstance(val, Decimal) else Decimal(str(val))
    except (InvalidOperation, ValueError, TypeError) as e:
        raise ValueError(f"invalid BTC amount: {val!r}") from e
    if not d.is_finite() or d < 0:
        raise ValueError(f"non-finite or negative BTC amount: {val!r}")
    return int((d * COIN_DEC).to_integral_value(rounding=ROUND_DOWN))


def validate_btc_wallet_name(wallet: str) -> str:
    """Enforce strict allowlist on the Bitcoin L1 payout wallet name."""
    w = str(wallet or "").strip()
    if not w or w not in ALLOWED_BTC_WALLETS:
        allowed = ", ".join(sorted(ALLOWED_BTC_WALLETS))
        raise ValueError(
            f"BTC_FEE_WALLET={wallet!r} is not in the strict allowlist ({allowed})"
        )
    return w


def _rpc_error_code(exc: Exception) -> int | None:
    code = getattr(exc, "code", None)
    return int(code) if isinstance(code, int) else None


def compute_pro_rata_btc_shares(
    pools_payload: dict[str, Any],
    distributable_sats: int,
    hrp: str = "tb",
) -> tuple[dict[str, int], int, int, list[dict[str, Any]]]:
    """Compute pro-rata satoshi allocations per standard P2WPKH Bitcoin address
    from `listpools(include_delegators=True, include_undeclared=True)`.

    Returns `(shares_by_address, unpayable_sats, rounding_remainder_sats, skipped_entries)`:
      - `shares_by_address`: payable P2WPKH address -> satoshis
      - `unpayable_sats`: shares belonging to non-P2WPKH scripts or missing
        delegator lists (tracked separately so other stakers never double-collect)
      - `rounding_remainder_sats`: integer division floor dust kept in `pending_sats`
      - `skipped_entries`: list of skipped recipients and reasons
    """
    total_sats = int(distributable_sats)
    if total_sats <= 0:
        return {}, 0, 0, []
    pools = list((pools_payload or {}).get("pools") or [])
    total_weight = sum(max(0, int(p.get("weight") or 0)) for p in pools)
    if total_weight <= 0:
        return {}, 0, total_sats, []

    shares: dict[str, int] = {}
    skipped: list[dict[str, Any]] = []
    allocated = 0
    unpayable = 0

    def _credit(addr: str | None, sats: int, label: str, reason: str = "non_p2wpkh_script") -> None:
        nonlocal allocated, unpayable
        if sats <= 0:
            return
        if not addr:
            unpayable += sats
            skipped.append({"recipient": label, "sats": sats, "reason": reason})
            return
        shares[addr] = shares.get(addr, 0) + sats
        allocated += sats

    for pool in pools:
        pweight = max(0, int(pool.get("weight") or 0))
        if pweight <= 0:
            continue
        pool_sats = (total_sats * pweight) // total_weight
        if pool_sats <= 0:
            continue

        signer = str(pool.get("signer") or "").strip().lower()
        pol = pool.get("policy_in_force") or {}
        mode = str(pol.get("mode") or "").lower()
        payout_script = pol.get("payout_script")

        if payout_script:
            op_addr = script_pubkey_to_btc_address(payout_script, hrp=hrp)
        else:
            op_addr = compressed_pubkey_to_btc_address(signer, hrp=hrp)

        # Undeclared solo staker or explicit direct pool pays its declared destination.
        if not pool.get("declared") or mode == "direct":
            _credit(op_addr, pool_sats, signer or "unknown-pool")
            continue

        # Unknown declared payout mode -> do not silently misroute; mark unpayable.
        if mode not in ("split", "lottery"):
            _credit(None, pool_sats, signer or "unknown-pool", reason=f"unsupported_mode:{mode}")
            continue

        commission_bp = min(BPS_DENOM, max(0, int(pol.get("commission_bp") or 0)))
        own_w = max(0, int(pool.get("own_weight") or 0))
        deleg_w_reported = max(0, int(pool.get("delegated_weight") or 0))
        deleg_count_reported = max(0, int(pool.get("delegators") or 0))
        deleg_list = list(pool.get("delegator_list") or [])
        deleg_sum = sum(max(0, int(d.get("weight") or 0)) for d in deleg_list)

        # If a split/lottery pool has delegators but delegator_list is absent,
        # pay ONLY the operator's own + commission share and record the missing
        # delegators' net share as unpayable (NEVER pay 100% to the operator!).
        if deleg_sum <= 0:
            if deleg_w_reported > 0 or deleg_count_reported > 0:
                eff_total = max(own_w + deleg_w_reported, pweight)
                own_sats = (pool_sats * own_w) // eff_total
                deleg_gross = pool_sats - own_sats
                comm_sats = (deleg_gross * commission_bp) // BPS_DENOM
                deleg_net = deleg_gross - comm_sats
                _credit(op_addr, own_sats + comm_sats, signer)
                _credit(None, deleg_net, signer, reason="missing_delegator_list")
            else:
                _credit(op_addr, pool_sats, signer)
            continue

        effective_total = own_w + deleg_sum
        own_sats = (pool_sats * own_w) // effective_total
        deleg_gross_sats = pool_sats - own_sats
        commission_sats = (deleg_gross_sats * commission_bp) // BPS_DENOM
        deleg_net_sats = deleg_gross_sats - commission_sats

        _credit(op_addr, own_sats + commission_sats, signer)

        if deleg_net_sats > 0:
            for d in deleg_list:
                dw = max(0, int(d.get("weight") or 0))
                if dw <= 0:
                    continue
                dsats = (deleg_net_sats * dw) // deleg_sum
                if dsats <= 0:
                    continue
                if d.get("payout_script"):
                    daddr = script_pubkey_to_btc_address(d["payout_script"], hrp=hrp)
                else:
                    daddr = compressed_pubkey_to_btc_address(str(d.get("controller") or ""), hrp=hrp)
                _credit(daddr, dsats, str(d.get("controller") or "delegator"))

    rounding_rem = max(0, total_sats - allocated - unpayable)
    return shares, unpayable, rounding_rem, skipped


class NativeBtcPayoutManager:
    """Manages crash-safe batched native Bitcoin testnet4 payouts to stakers."""

    def __init__(
        self,
        btc_rpc: Any,
        wallet: str,
        hrp: str = "tb",
        max_batch_sats: int = DEFAULT_MAX_BTC_BATCH_SATS,
        max_day_sats: int = DEFAULT_MAX_BTC_DAY_SATS,
        min_recipient_sats: int = DEFAULT_MIN_BTC_PAYOUT_SATS,
        max_batch_fee_sats: int = DEFAULT_MAX_BTC_BATCH_FEE_SATS,
        batch_interval_seconds: int = DEFAULT_BTC_BATCH_INTERVAL,
        enabled: bool = False,
        dry_run: bool = False,
    ):
        self.wallet = validate_btc_wallet_name(wallet) if enabled else str(wallet or DEFAULT_BTC_WALLET).strip()
        if max_batch_sats <= 0 or max_day_sats <= 0 or min_recipient_sats <= 0 or max_batch_fee_sats <= 0:
            raise ValueError("BTC payout caps, fee cap, and minimum threshold must be strictly positive integers")
        self.btc_rpc = btc_rpc
        self.hrp = hrp
        self.max_batch_sats = int(max_batch_sats)
        self.max_day_sats = int(max_day_sats)
        self.min_recipient_sats = int(min_recipient_sats)
        self.max_batch_fee_sats = int(max_batch_fee_sats)
        self.batch_interval_seconds = max(60, int(batch_interval_seconds))
        self.enabled = bool(enabled)
        self.dry_run = bool(dry_run)
        self._unused_change_addr: str | None = None

    @staticmethod
    def validate_state(state: dict[str, Any]) -> None:
        """Strictly validate the btc_payout state section; raise ValueError on corruption."""
        if "btc_payout" not in state:
            return
        btc = state["btc_payout"]
        if not isinstance(btc, dict):
            raise ValueError("state.btc_payout must be an object")
        for int_field in ("pending_sats", "unpayable_sats", "all_time_paid_sats", "all_time_fee_sats"):
            if int_field in btc:
                v = btc[int_field]
                if isinstance(v, bool) or not isinstance(v, int) or v < 0:
                    raise ValueError(f"state.btc_payout.{int_field} must be a non-negative integer")
        if "last_batch_at" in btc:
            v = btc["last_batch_at"]
            if isinstance(v, bool) or not isinstance(v, (int, float)) or v < 0 or v != v or v == float("inf"):
                raise ValueError("state.btc_payout.last_batch_at must be a non-negative finite number")
        if "recipient_rollover_sats" in btc:
            ro = btc["recipient_rollover_sats"]
            if not isinstance(ro, dict):
                raise ValueError("state.btc_payout.recipient_rollover_sats must be an object")
            for addr, amt in ro.items():
                if not isinstance(addr, str) or isinstance(amt, bool) or not isinstance(amt, int) or amt < 0:
                    raise ValueError(f"state.btc_payout.recipient_rollover_sats[{addr!r}] must be a non-negative integer")
        if "batches" in btc:
            batches = btc["batches"]
            if not isinstance(batches, list):
                raise ValueError("state.btc_payout.batches must be a list")
            for idx, b in enumerate(batches):
                if not isinstance(b, dict):
                    raise ValueError(f"state.btc_payout.batches[{idx}] must be an object")
                for bf in ("total_sats", "fee_sats"):
                    if bf in b:
                        bv = b[bf]
                        if isinstance(bv, bool) or not isinstance(bv, int) or bv < 0:
                            raise ValueError(f"state.btc_payout.batches[{idx}].{bf} must be a non-negative integer")

    @staticmethod
    def ensure_state(state: dict[str, Any]) -> dict[str, Any]:
        btc = state.setdefault("btc_payout", {})
        btc.setdefault("pending_sats", 0)
        btc.setdefault("unpayable_sats", 0)
        btc.setdefault("recipient_rollover_sats", {})
        btc.setdefault("last_batch_at", 0.0)
        btc.setdefault("all_time_paid_sats", 0)
        btc.setdefault("all_time_fee_sats", 0)
        btc.setdefault("batches", [])
        return btc

    @staticmethod
    def prune_batches(state: dict[str, Any], now: float) -> None:
        btc = NativeBtcPayoutManager.ensure_state(state)
        batches = btc["batches"]
        if len(batches) <= MAX_BATCH_RECORDS:
            return
        cutoff = now - BATCH_RETENTION_DAYS * 86400
        kept = [
            b for b in batches
            if b.get("status") in ("sending", "sent") or float(b.get("ts") or 0) >= cutoff
        ]
        if len(kept) < 20:
            seen = {b.get("txid") for b in kept}
            for b in reversed(batches):
                if b.get("txid") not in seen:
                    kept.insert(0, b)
                    seen.add(b.get("txid"))
                if len(kept) >= 20:
                    break
        btc["batches"] = kept

    def rolling_24h_spend_sats(self, state: dict[str, Any], now: float) -> int:
        """Total satoshis spent (payouts + tx fees) over rolling 24h."""
        btc = self.ensure_state(state)
        cutoff = now - 86400
        total = 0
        for b in btc["batches"]:
            if b.get("status") in ("sending", "sent", "confirmed") and float(b.get("ts") or 0) >= cutoff:
                total += int(b.get("total_sats") or 0) + int(b.get("fee_sats") or 0)
        return total

    def _verify_wallet_identity(self) -> None:
        validate_btc_wallet_name(self.wallet)
        info = self.btc_rpc.call("getwalletinfo", [], wallet=self.wallet) or {}
        actual = str(info.get("walletname") or "")
        if actual != self.wallet:
            raise RuntimeError(
                f"BTC wallet mismatch: expected {self.wallet!r}, node reported {actual!r}"
            )

    def _verify_change_address(self, addr: str) -> str:
        info = self.btc_rpc.call("getaddressinfo", [addr], wallet=self.wallet) or {}
        if info.get("ismine") is not True or info.get("iswatchonly") is True:
            raise RuntimeError(f"refusing non-owned BTC change address {addr}")
        return addr

    def _clamped_fee_rate_sat_vb(self) -> int:
        rate_sat_vb = MIN_BTC_FEE_RATE_SAT_VB
        try:
            est = self.btc_rpc.call("estimatesmartfee", [6]) or {}
            feerate_btc_kvb = est.get("feerate")
            if feerate_btc_kvb is not None:
                sat_kvb = btc_amount_to_sats(feerate_btc_kvb)
                if sat_kvb > 0:
                    rate_sat_vb = max(1, (sat_kvb + 999) // 1000)
        except Exception as e:
            log.warning("BTC estimatesmartfee unavailable, using floor %d sat/vB: %s",
                        MIN_BTC_FEE_RATE_SAT_VB, e)
        return max(MIN_BTC_FEE_RATE_SAT_VB, min(MAX_BTC_FEE_RATE_SAT_VB, rate_sat_vb))

    def _inputs_spent_elsewhere(self, inputs: list[dict[str, Any]]) -> bool:
        """True if at least one locked confirmed input is no longer in the confirmed UTXO set."""
        if not inputs:
            return False
        for inp in inputs:
            try:
                utxo = self.btc_rpc.call("gettxout", [inp["txid"], int(inp["vout"]), False])
            except Exception:
                return False
            if utxo is None:
                return True
        return False

    def _unlock_inputs(self, inputs: list[dict[str, Any]]) -> None:
        if not inputs:
            return
        try:
            self.btc_rpc.call("lockunspent", [True, inputs], wallet=self.wallet)
        except Exception as e:
            log.warning("BTC lockunspent(unlock) failed: %s", e)

    def _refund_batch(self, state: dict[str, Any], batch: dict[str, Any], status: str) -> None:
        btc = self.ensure_state(state)
        rollover = btc["recipient_rollover_sats"]
        for addr, sats in (batch.get("outputs") or {}).items():
            rollover[addr] = int(rollover.get(addr, 0)) + int(sats)
        btc["all_time_paid_sats"] = max(0, int(btc["all_time_paid_sats"]) - int(batch.get("total_sats") or 0))
        btc["all_time_fee_sats"] = max(0, int(btc["all_time_fee_sats"]) - int(batch.get("fee_sats") or 0))
        self._unlock_inputs(list(batch.get("inputs") or []))
        batch["status"] = status
        batch.pop("raw_hex", None)

    def reconcile_batches(
        self,
        state: dict[str, Any],
        save_cb: Callable[[], None],
    ) -> None:
        """Reconcile both `sending` and `sent` BTC batches safely.

        - `sending`: if not in mempool and not confirmed, rebroadcasts the exact
          same `raw_hex` (idempotent!) unless one of its confirmed inputs was
          spent by a different transaction or the node explicitly rejects it.
        - `sent`: updates to `confirmed` when `confirmations >= 1`; ONLY refunds
          when conflicted (`confirmations < 0`), abandoned, or an input was spent
          by a different transaction.
        """
        if not self.enabled or self.btc_rpc is None or self.dry_run:
            return
        btc = self.ensure_state(state)
        changed = False

        for batch in btc["batches"]:
            st = batch.get("status")
            if st not in ("sending", "sent"):
                continue
            txid = str(batch.get("txid") or "")
            if not txid:
                continue

            wallet_confs: int | None = None
            wallet_abandoned = False
            wallet_absent = False
            wallet_info: dict[str, Any] = {}
            try:
                wallet_info = self.btc_rpc.call("gettransaction", [txid], wallet=self.wallet) or {}
                wallet_confs = int(wallet_info.get("confirmations") or 0)
                wallet_abandoned = bool(wallet_info.get("abandoned"))
            except Exception as e:
                if _rpc_error_code(e) == RPC_INVALID_ADDRESS_OR_KEY:
                    wallet_absent = True
                else:
                    continue

            if wallet_confs is not None and wallet_confs >= 1:
                batch["status"] = "confirmed"
                batch["blockhash"] = wallet_info.get("blockhash")
                batch["blockheight"] = wallet_info.get("blockheight")
                batch.pop("raw_hex", None)
                changed = True
                continue

            if (wallet_confs is not None and wallet_confs < 0) or wallet_abandoned:
                self._refund_batch(state, batch, "failed" if st == "sending" else "dropped")
                changed = True
                continue

            in_mempool = False
            mempool_absent = False
            try:
                self.btc_rpc.call("getmempoolentry", [txid])
                in_mempool = True
            except Exception as e:
                if _rpc_error_code(e) == RPC_INVALID_ADDRESS_OR_KEY:
                    mempool_absent = True
                else:
                    continue

            if in_mempool:
                if st == "sending":
                    batch["status"] = "sent"
                    changed = True
                continue

            # Not in mempool and not confirmed.
            inputs = list(batch.get("inputs") or [])
            if wallet_absent and mempool_absent and self._inputs_spent_elsewhere(inputs):
                self._refund_batch(state, batch, "failed" if st == "sending" else "dropped")
                changed = True
                continue

            # For `sending` batches with unspent inputs, rebroadcast the identical
            # raw_hex (idempotent) so a broadcast timeout never causes a double-pay.
            if st == "sending" and mempool_absent and batch.get("raw_hex"):
                try:
                    self.btc_rpc.call("sendrawtransaction", [batch["raw_hex"]])
                    batch["status"] = "sent"
                    changed = True
                except Exception as e:
                    code = _rpc_error_code(e)
                    if code in (RPC_VERIFY_ERROR, RPC_VERIFY_REJECTED, RPC_DESERIALIZATION_ERROR) and wallet_absent:
                        self._refund_batch(state, batch, "failed")
                        changed = True
                    else:
                        log.warning("BTC rebroadcast for %s still ambiguous: %s", txid, e)

        if changed and not self.dry_run:
            save_cb()

    def execute_batch(
        self,
        state: dict[str, Any],
        pools_payload: dict[str, Any],
        save_cb: Callable[[], None],
        now: float | None = None,
        force: bool = False,
    ) -> dict[str, Any] | None:
        now = time.time() if now is None else now
        btc = self.ensure_state(state)
        if not self.enabled or self.btc_rpc is None or self.dry_run:
            return None
        if not force and (now - float(btc.get("last_batch_at") or 0.0)) < self.batch_interval_seconds:
            return None

        self.reconcile_batches(state, save_cb)

        if any(b.get("status") == "sending" for b in btc["batches"]):
            log.warning("skipping BTC batch while an earlier sending batch is unresolved")
            return None

        self._verify_wallet_identity()

        spend_24h = self.rolling_24h_spend_sats(state, now)
        rem_day = max(0, self.max_day_sats - spend_24h)
        fee_rate_sat_vb = self._clamped_fee_rate_sat_vb()
        # Reserve conservative fee headroom under the remaining daily cap so
        # recipient allocation fits payout + fee without burning change addresses.
        fee_headroom = min(self.max_batch_fee_sats, max(1_000, 300 * fee_rate_sat_vb))
        rem_day_for_payouts = max(0, rem_day - fee_headroom)
        batch_cap = min(self.max_batch_sats, rem_day_for_payouts)
        if batch_cap < self.min_recipient_sats:
            return None

        pending_sats = max(0, int(btc.get("pending_sats") or 0))
        alloc_sats = min(pending_sats, batch_cap)
        new_shares, unpayable, rounding_rem, skipped = compute_pro_rata_btc_shares(
            pools_payload, alloc_sats, hrp=self.hrp
        )

        combined: dict[str, int] = {
            k: int(v) for k, v in (btc.get("recipient_rollover_sats") or {}).items() if int(v) > 0
        }
        for addr, sats in new_shares.items():
            combined[addr] = combined.get(addr, 0) + int(sats)

        # Select recipients meeting MIN_BTC_PAYOUT_SATS. If a recipient's rolled-over
        # balance exceeds remaining batch_cap, pay up to remaining batch_cap and roll
        # over the excess so large recipients never starve permanently.
        payable: dict[str, int] = {}
        remaining_rollover: dict[str, int] = {}
        total_out = 0
        for addr, sats in sorted(combined.items(), key=lambda kv: (-kv[1], kv[0])):
            room = batch_cap - total_out
            if sats >= self.min_recipient_sats and room >= self.min_recipient_sats:
                pay_now = min(sats, room)
                payable[addr] = pay_now
                total_out += pay_now
                excess = sats - pay_now
                if excess > 0:
                    remaining_rollover[addr] = excess
            elif sats > 0:
                remaining_rollover[addr] = sats

        new_pending_sats = pending_sats - alloc_sats + rounding_rem

        if not payable:
            if alloc_sats > 0 and not self.dry_run:
                btc["pending_sats"] = new_pending_sats
                btc["unpayable_sats"] = int(btc.get("unpayable_sats") or 0) + unpayable
                btc["recipient_rollover_sats"] = remaining_rollover
                btc["last_batch_at"] = now
                save_cb()
            return None

        if self.dry_run:
            return {
                "dry_run": True,
                "total_sats": total_out,
                "recipient_count": len(payable),
                "outputs": payable,
                "unpayable_sats": unpayable,
                "skipped_recipients": len(skipped),
            }

        # Confirmed coins only (`minconf=1`).
        confirmed_utxos = self.btc_rpc.call("listunspent", [1, 9_999_999], wallet=self.wallet) or []
        confirmed_sats = sum(
            btc_amount_to_sats(u.get("amount", 0))
            for u in confirmed_utxos
            if u.get("spendable", True)
        )
        if confirmed_sats < total_out + 10_000:
            log.info("BTC wallet %s confirmed balance %d sats insufficient for %d-sat batch; holding",
                     self.wallet, confirmed_sats, total_out)
            return None

        if self._unused_change_addr is not None:
            change_addr = self._verify_change_address(self._unused_change_addr)
        else:
            change_addr = self._verify_change_address(
                self.btc_rpc.call("getrawchangeaddress", ["bech32"], wallet=self.wallet)
            )
            self._unused_change_addr = change_addr
        raw_outputs = {addr: sats_to_btc_str(sats) for addr, sats in payable.items()}
        unsigned = self.btc_rpc.call("createrawtransaction", [[], raw_outputs])
        funded = self.btc_rpc.call(
            "fundrawtransaction",
            [unsigned, {
                "changeAddress": change_addr,
                "replaceable": True,
                "fee_rate": fee_rate_sat_vb,
                "include_unsafe": False,
                "minconf": 1,
            }],
            wallet=self.wallet,
        )
        fee_sats = btc_amount_to_sats(funded.get("fee", 0))
        if fee_sats <= 0 or fee_sats > self.max_batch_fee_sats:
            raise RuntimeError(
                f"BTC batch fee {fee_sats} sats outside safe bounds (1..{self.max_batch_fee_sats})"
            )
        if spend_24h + total_out + fee_sats > self.max_day_sats:
            log.warning(
                "BTC batch total+fee (%d+%d) exceeds remaining daily cap (%d); deferring",
                total_out, fee_sats, rem_day,
            )
            return None

        signed = self.btc_rpc.call("signrawtransactionwithwallet", [funded["hex"]], wallet=self.wallet)
        if not signed or not signed.get("complete"):
            raise RuntimeError(f"BTC batch signing incomplete: {signed}")
        tx_hex = signed["hex"]
        decoded = self.btc_rpc.call("decoderawtransaction", [tx_hex])
        txid = str(decoded["txid"])
        inputs = [{"txid": v["txid"], "vout": int(v["vout"])} for v in (decoded.get("vin") or [])]

        check = self.btc_rpc.call("testmempoolaccept", [[tx_hex]])
        if not check or not check[0].get("allowed"):
            raise RuntimeError(f"BTC mempool rejected batch {txid}: {check}")

        # Lock inputs, persist sending + raw_hex + inputs with fsync BEFORE broadcast!
        # If persisting fails, roll back ALL in-memory state and unlock inputs so the
        # next cycle can never rebroadcast an unsaved transaction.
        self.btc_rpc.call("lockunspent", [False, inputs], wallet=self.wallet)

        prev_pending = btc.get("pending_sats", 0)
        prev_unpayable = btc.get("unpayable_sats", 0)
        prev_rollover = dict(btc.get("recipient_rollover_sats") or {})
        prev_paid = btc.get("all_time_paid_sats", 0)
        prev_fee = btc.get("all_time_fee_sats", 0)
        prev_last_batch_at = btc.get("last_batch_at", 0.0)

        btc["pending_sats"] = new_pending_sats
        btc["unpayable_sats"] = int(btc.get("unpayable_sats") or 0) + unpayable
        btc["recipient_rollover_sats"] = remaining_rollover
        btc["all_time_paid_sats"] = int(btc["all_time_paid_sats"]) + total_out
        btc["all_time_fee_sats"] = int(btc.get("all_time_fee_sats") or 0) + fee_sats
        btc["last_batch_at"] = now
        batch_rec = {
            "txid": txid,
            "status": "sending",
            "raw_hex": tx_hex,
            "inputs": inputs,
            "total_sats": total_out,
            "fee_sats": fee_sats,
            "fee_rate_sat_vb": fee_rate_sat_vb,
            "recipient_count": len(payable),
            "outputs": payable,
            "unpayable_sats": unpayable,
            "skipped_recipients": len(skipped),
            "ts": now,
            "blockheight": None,
            "blockhash": None,
        }
        btc["batches"].append(batch_rec)
        try:
            save_cb()
        except Exception:
            btc["pending_sats"] = prev_pending
            btc["unpayable_sats"] = prev_unpayable
            btc["recipient_rollover_sats"] = prev_rollover
            btc["all_time_paid_sats"] = prev_paid
            btc["all_time_fee_sats"] = prev_fee
            btc["last_batch_at"] = prev_last_batch_at
            if btc["batches"] and btc["batches"][-1] is batch_rec:
                btc["batches"].pop()
            self._unlock_inputs(inputs)
            raise
        self._unused_change_addr = None

        try:
            self.btc_rpc.call("sendrawtransaction", [tx_hex])
            batch_rec["status"] = "sent"
            save_cb()
        except Exception as e:
            code = _rpc_error_code(e)
            log.error("BTC sendrawtransaction error for %s (code=%s): %s", txid, code, e)
            if code in (RPC_VERIFY_ERROR, RPC_VERIFY_REJECTED, RPC_DESERIALIZATION_ERROR):
                self.reconcile_batches(state, save_cb)
            # On timeout / network / ambiguous error: KEEP status="sending" and
            # rebroadcast the identical raw_hex on the next cycle.

        return batch_rec
