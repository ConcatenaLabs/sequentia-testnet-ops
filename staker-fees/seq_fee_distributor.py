#!/usr/bin/env python3
"""Multi-asset staker fee distributor for Sequentia testnet.

Accrues protocol fees in their native whitelisted transacted assets and drips
them on chain as smoothed explicit block-fee transactions from a dedicated,
strictly bounded wallet (`staker-fee-drip`) so elected PoS block producers and
their delegators collect authentic multi-asset rewards in coinbase outputs.

Accrual streams:
  - SeqDEX 0.05% (5 bps): tails seqob-trades.jsonl, accruing in the native
    whitelisted transacted asset (USDX, EURX, GOLD, SILVR, OILX, tSEQ; USDX
    fallback for non-whitelisted assets). BTC-leg trades route exclusively to
    the native Bitcoin L1 payout pool (never dripped as SBTC on Sequentia).
  - Levo 4.0% (400 bps): watches levo-state.json for verified confirmed
    on-chain purchases (`levo_real_400bps`, verified via `getrawtransaction`
    with global txid deduplication) plus an optional opt-in simulated demo
    launchpad raise (`SEQ_FEE_LEVO_SIM_ENABLED=false` by default).
  - Base tx fees: observes organic non-drip coinbase fee payouts across newly
    confirmed blocks, excluding known distributor drip txids.

Writes /var/lib/seq-fee-distributor/status.json and economics.json with
per-asset and per-source 24h/7d/all-time breakdowns, strictly separated real
vs simulated totals and APY figures, staked tSEQ TVL, pending balances, caps,
and recent drips.
"""

from __future__ import annotations

import argparse
import base64
import copy
import fcntl
import hashlib
import json
import logging
import math
import os
import signal
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from contextlib import contextmanager
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation, ROUND_DOWN
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

import btc_payout as BP  # noqa: E402

COIN = 100_000_000
COIN_DEC = Decimal(COIN)
SEQDEX_FEE_BPS = 5
LEVO_FEE_BPS = 400
BPS_DENOM = 10_000

SOURCE_SEQDEX = "seqdex_5bps"
SOURCE_LEVO_REAL = "levo_real_400bps"
SOURCE_LEVO_SIM = "levo_simulated_400bps"
SOURCE_BASE = "base_tx_fees"
ACCRUAL_SOURCES = (SOURCE_SEQDEX, SOURCE_LEVO_REAL, SOURCE_LEVO_SIM)

# Sequentia-native drippable fee assets (SBTC is NEVER dripped on Sequentia;
# BTC-leg revenue routes exclusively to the native Bitcoin L1 payout channel).
DRIPPABLE_SEQUENTIA_ASSETS = ("USDX", "EURX", "GOLD", "SILVR", "OILX", "tSEQ")

DEFAULT_ASSETS: dict[str, dict[str, Any]] = {
    "USDX": {
        "asset_id": "2a515539da5e6a60caa7766ecd65bac0c10d15717ddd2088844ba58f4d04b9de",
        "price_keys": ("USDX", "USDC"),
        "native_tx_cap": Decimal("50"),
        "native_day_cap": Decimal("1000"),
    },
    "EURX": {
        "asset_id": "e39685e718516156679088d9400d11a1eb82bf7cc27c5b9f5a614b8c91246d13",
        "price_keys": ("EURX", "EURC"),
        "native_tx_cap": Decimal("50"),
        "native_day_cap": Decimal("1000"),
    },
    "GOLD": {
        "asset_id": "3a0f9192219db59f8d7f87d93ac6311095dfe1255d149727b87baaa7d2cc71a1",
        "price_keys": ("GOLD",),
        "native_tx_cap": Decimal("0.02"),
        "native_day_cap": Decimal("0.4"),
    },
    "SILVR": {
        "asset_id": "57dfa6b0eff594cc3ef1de5555e0526d1eb5590289e014e7663b292edcd63f48",
        "price_keys": ("SILVR",),
        "native_tx_cap": Decimal("2"),
        "native_day_cap": Decimal("40"),
    },
    "OILX": {
        "asset_id": "4dfe69c334a9cdf4005ddf3889bba1bc397703fa8da669254877f3209caf7c8f",
        "price_keys": ("OILX",),
        "native_tx_cap": Decimal("1"),
        "native_day_cap": Decimal("20"),
    },
    "tSEQ": {
        "asset_id": "c8eccacf0953e1931cd31e434d8319101cc36e6c38b0e2104d8687552fae3e40",
        "price_keys": ("SEQ", "TSEQ", "tSEQ"),
        "native_tx_cap": Decimal("500"),
        "native_day_cap": Decimal("10000"),
    },
    "SBTC": {
        "asset_id": "288677892fa3ce0d3b0f789b6fc8c4a23fe5271f398c30da60d4827639de3e8b",
        "price_keys": ("SBTC", "TBTC", "BTC"),
        "native_tx_cap": Decimal("0.002"),
        "native_day_cap": Decimal("0.04"),
    },
}

EXTRA_PRICED_ASSETS: dict[str, tuple[str, ...]] = {
    "4fbf24f5debf41e09b4103957b4510fb2bacf558b373a0b20b0f8be5b137d536": ("USDC.E", "USDC"),
    "9121a8204fda7aab6108b8e09b3a07aa5b7858df7b536393a5a8d636801aebfa": ("USDC.E", "USDC"),
    "d1bb6f4d0d12dde93405c23da8da38c6d00270930d75b7cdcb91ad8f0646efef": ("EURC.E", "EURC"),
}

EXTRA_ASSET_PRECISIONS: dict[str, int] = {
    "4fbf24f5debf41e09b4103957b4510fb2bacf558b373a0b20b0f8be5b137d536": 6,
    "9121a8204fda7aab6108b8e09b3a07aa5b7858df7b536393a5a8d636801aebfa": 6,
    "d1bb6f4d0d12dde93405c23da8da38c6d00270930d75b7cdcb91ad8f0646efef": 6,
}


def asset_atom_divisor(asset_id: str) -> Decimal:
    prec = EXTRA_ASSET_PRECISIONS.get(asset_id.lower(), 8)
    return Decimal(10 ** prec)

BTC_LEG_ALIASES = {"btc", "tbtc", "sbtc", "288677892fa3ce0d3b0f789b6fc8c4a23fe5271f398c30da60d4827639de3e8b"}

MAX_SEEN_IDS = 50_000
MAX_EVENTS_DAYS = 14
MAX_RECENT_DRIPS = 50
DUST_CHANGE_ATOMS = 1_000
BAD_STATE_EXIT = 78

RPC_INVALID_ADDRESS_OR_KEY = -5
RPC_DESERIALIZATION_ERROR = -22
RPC_VERIFY_ERROR = -25
RPC_VERIFY_REJECTED = -26

log = logging.getLogger("seq-fee-distributor")


class StateCorruptionError(RuntimeError):
    """Raised when an existing state.json cannot be parsed or validated."""


class PriceValidationError(RuntimeError):
    """Raised when price data is missing, stale, or fails sanity bounds."""


class ConfigError(ValueError):
    """Raised when configuration values fail validation."""


class RPCError(RuntimeError):
    """Structured JSON-RPC error carrying the exact integer error code."""

    def __init__(self, method: str, message: str, code: int | None = None):
        self.method = method
        self.code = code
        self.rpc_message = message
        super().__init__(f"RPC {method} ({code}): {message}" if code is not None else f"RPC {method}: {message}")


def _reject_non_finite(token: str) -> Any:
    raise ValueError(f"non-finite JSON constant rejected: {token!r}")


def json_loads_strict(text: str, parse_float=None) -> Any:
    kw: dict[str, Any] = {"parse_constant": _reject_non_finite}
    if parse_float is not None:
        kw["parse_float"] = parse_float
    return json.loads(text, **kw)


def atoms_to_str(atoms: int) -> str:
    d = (Decimal(int(atoms)) / COIN_DEC).quantize(Decimal("0.00000001"), rounding=ROUND_DOWN)
    return format(d, "f")


def decimal_from(val: Any, name: str = "value") -> Decimal:
    if isinstance(val, bool) or val is None:
        raise ValueError(f"{name} must be a finite number")
    try:
        d = val if isinstance(val, Decimal) else Decimal(str(val))
    except (InvalidOperation, ValueError, TypeError) as e:
        raise ValueError(f"{name} is not a valid decimal: {val!r}") from e
    if not d.is_finite():
        raise ValueError(f"{name} must be finite: {val!r}")
    return d


def amount_to_atoms(val: Any) -> int:
    if isinstance(val, int) and not isinstance(val, bool):
        return val * COIN
    d = decimal_from(val, "amount")
    return int((d * COIN_DEC).to_integral_value(rounding=ROUND_DOWN))


def parse_positive_int(raw: Any, name: str, minimum: int = 1) -> int:
    try:
        if isinstance(raw, bool):
            raise ValueError("bool")
        v = int(str(raw).strip())
    except (TypeError, ValueError) as e:
        raise ConfigError(f"{name} must be an integer >= {minimum}, got {raw!r}") from e
    if v < minimum:
        raise ConfigError(f"{name} must be >= {minimum}, got {raw!r}")
    return v


def parse_positive_decimal(raw: Any, name: str) -> Decimal:
    try:
        d = decimal_from(raw, name)
    except ValueError as e:
        raise ConfigError(str(e)) from e
    if d <= 0:
        raise ConfigError(f"{name} must be > 0, got {raw!r}")
    return d


def parse_positive_float(raw: Any, name: str) -> float:
    try:
        v = float(raw)
    except (TypeError, ValueError) as e:
        raise ConfigError(f"{name} must be a finite positive number, got {raw!r}") from e
    if not math.isfinite(v) or v <= 0.0:
        raise ConfigError(f"{name} must be a finite positive number, got {raw!r}")
    return v


def parse_iso_ts(ts: Any) -> float | None:
    if isinstance(ts, (int, float)) and not isinstance(ts, bool):
        v = float(ts)
        return v if math.isfinite(v) and v > 0 else None
    if not isinstance(ts, str) or not ts.strip():
        return None
    s = ts.strip()
    if s.endswith("Z"):
        s = s[:-1] + "+00:00"
    try:
        if "." in s:
            head, rest = s.split(".", 1)
            tz_idx = max(rest.find("+"), rest.find("-"))
            if tz_idx != -1:
                frac, tz = rest[:tz_idx], rest[tz_idx:]
            else:
                frac, tz = rest, ""
            frac = (frac[:6]).ljust(6, "0")
            s = f"{head}.{frac}{tz}"
        dt = datetime.fromisoformat(s)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        val = dt.timestamp()
        return val if math.isfinite(val) and val > 0 else None
    except Exception:
        return None


def atomic_write_json(path: Path, payload: dict[str, Any], mode: int = 0o644) -> None:
    """Atomically write JSON with flush + fsync on file and parent directory."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + f".tmp.{os.getpid()}")
    raw = json.dumps(payload, indent=2, sort_keys=False, allow_nan=False) + "\n"
    fd = os.open(str(tmp), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, mode)
    try:
        os.fchmod(fd, mode)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            fd = -1
            f.write(raw)
            f.flush()
            os.fsync(f.fileno())
    finally:
        if fd != -1:
            os.close(fd)
    os.replace(tmp, path)
    try:
        dir_fd = os.open(str(path.parent), os.O_RDONLY)
        try:
            os.fsync(dir_fd)
        finally:
            os.close(dir_fd)
    except OSError:
        pass


@contextmanager
def exclusive_lock(lock_path: Path):
    """Acquire an exclusive non-blocking flock so overlapping runs cannot race."""
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(str(lock_path), os.O_CREAT | os.O_RDWR, 0o600)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise RuntimeError(f"another seq-fee-distributor instance holds {lock_path}") from None
        yield
    finally:
        try:
            fcntl.flock(fd, fcntl.LOCK_UN)
        finally:
            os.close(fd)


def read_conf_credentials(
    conf_path: Path,
    default_port: int = 18200,
    active_section: str | None = None,
) -> tuple[str, str, int]:
    """Read rpcuser/rpcpassword/rpcport honoring global and `[active_section]` blocks.

    If `active_section` is omitted, infers it from top-level `chain=...` or
    `testnet4=1` / `testnet=1` / `regtest=1` flags in the file.
    """
    user = ""
    password = ""
    port = default_port
    try:
        if not conf_path.is_file():
            return user, password, port
        lines = conf_path.read_text(encoding="utf-8", errors="ignore").splitlines()
    except OSError:
        return user, password, port
    target_section = active_section
    if target_section is None:
        sec = ""
        for raw in lines:
            line = raw.strip()
            if not line or line.startswith("#"):
                continue
            if line.startswith("[") and line.endswith("]"):
                sec = line[1:-1].strip()
                continue
            if sec != "" or "=" not in line:
                continue
            k, v = [p.strip() for p in line.split("=", 1)]
            if k == "chain" and v:
                target_section = v
            elif k == "testnet4" and v == "1":
                target_section = "testnet4"
            elif k == "testnet" and v == "1":
                target_section = "test"
            elif k == "regtest" and v == "1":
                target_section = "regtest"

    sec = ""
    for raw in lines:
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("[") and line.endswith("]"):
            sec = line[1:-1].strip()
            continue
        if "=" not in line:
            continue
        if sec != "" and sec != target_section:
            continue
        k, v = [p.strip() for p in line.split("=", 1)]
        if k == "rpcuser":
            user = v
        elif k == "rpcpassword":
            password = v
        elif k == "rpcport":
            try:
                port = int(v)
            except ValueError:
                pass
    return user, password, port


class NodeRPC:
    """Minimal JSON-RPC 1.0 client for sequentiad or bitcoind with URL-encoded wallet names."""

    def __init__(self, url: str, user: str = "", password: str = "",
                 cookie_path: str = "", timeout: float = 20.0):
        self.url = url.rstrip("/")
        self.user = user
        self.password = password
        self.cookie_path = cookie_path
        self.timeout = timeout
        self._req_id = 0

    def _auth_header(self) -> str | None:
        if self.cookie_path and os.path.isfile(self.cookie_path):
            secret = Path(self.cookie_path).read_text(encoding="utf-8").strip()
        elif self.user:
            secret = f"{self.user}:{self.password}"
        else:
            return None
        return "Basic " + base64.b64encode(secret.encode("utf-8")).decode("ascii")

    def call(self, method: str, params: Any = None, wallet: str | None = None) -> Any:
        self._req_id += 1
        if wallet is not None:
            encoded_wallet = urllib.parse.quote(wallet, safe="")
            target = f"{self.url}/wallet/{encoded_wallet}"
        else:
            target = self.url
        rpc_params = params if isinstance(params, dict) else list(params or [])
        body = json.dumps({
            "jsonrpc": "1.0",
            "id": self._req_id,
            "method": method,
            "params": rpc_params,
        }).encode("utf-8")
        headers = {"Content-Type": "application/json"}
        auth = self._auth_header()
        if auth:
            headers["Authorization"] = auth
        req = urllib.request.Request(target, data=body, headers=headers)
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                data = json_loads_strict(resp.read().decode("utf-8"), parse_float=Decimal)
        except urllib.error.HTTPError as e:
            raw = e.read().decode("utf-8", errors="replace")
            try:
                data = json_loads_strict(raw, parse_float=Decimal)
            except Exception:
                raise RPCError(method, f"HTTP {e.code}: {raw[:200]}") from None
        if data.get("error"):
            err = data["error"]
            if isinstance(err, dict):
                code = err.get("code")
                msg = str(err.get("message", err))
                raise RPCError(method, msg, code=int(code) if isinstance(code, int) else None)
            raise RPCError(method, str(err))
        return data.get("result")


class Config:
    def __init__(self, env: dict[str, str] | None = None):
        e = os.environ if env is None else env
        self.node_conf = Path(e.get("SEQ_FEE_NODE_CONF", "/root/seq-testnet/node000/elements.conf"))
        conf_user, conf_pass, conf_port = read_conf_credentials(self.node_conf, default_port=18200)
        self.rpc_url = e.get("SEQ_FEE_RPC_URL") or f"http://127.0.0.1:{conf_port}"
        self.rpc_user = e.get("SEQ_FEE_RPC_USER") or conf_user
        self.rpc_password = e.get("SEQ_FEE_RPC_PASSWORD") or conf_pass
        self.rpc_cookie = e.get("SEQ_FEE_RPC_COOKIE", "")

        self.wallet = str(e.get("SEQ_FEE_WALLET", "staker-fee-drip")).strip()
        if not self.wallet:
            raise ConfigError("SEQ_FEE_WALLET must be non-empty")

        self.trades_path = Path(e.get("SEQ_FEE_TRADES_PATH", "/root/seqob-test/seqob-trades.jsonl"))
        self.levo_state_path = Path(e.get("SEQ_FEE_LEVO_STATE", "/var/lib/levo/levo-state.json"))
        self.feewhitelist_path = Path(e.get("SEQ_FEE_WHITELIST_PATH", "/srv/feewhitelist/feewhitelist.json"))
        self.prices_url = e.get("SEQ_FEE_PRICES_URL", "http://127.0.0.1:8080/prices")
        self.pools_url = e.get("SEQ_FEE_POOLS_URL", "http://127.0.0.1:8091/pools.json")

        self.state_dir = Path(e.get("SEQ_FEE_STATE_DIR", "/var/lib/seq-fee-distributor"))
        self.state_path = self.state_dir / "state.json"
        self.lock_path = self.state_dir / "distributor.lock"
        self.status_path = self.state_dir / "status.json"
        self.economics_path = Path(e.get("SEQ_FEE_ECONOMICS_PATH", str(self.state_dir / "economics.json")))

        self.poll_interval = parse_positive_int(e.get("SEQ_FEE_POLL_SECONDS", "30"), "SEQ_FEE_POLL_SECONDS", minimum=5)
        self.drip_interval = parse_positive_int(e.get("SEQ_FEE_DRIP_SECONDS", "300"), "SEQ_FEE_DRIP_SECONDS", minimum=10)
        self.bootstrap_lookback = parse_positive_int(
            e.get("SEQ_FEE_BOOTSTRAP_LOOKBACK_SECONDS", "3600"),
            "SEQ_FEE_BOOTSTRAP_LOOKBACK_SECONDS",
            minimum=0,
        )

        self.price_max_age_seconds = parse_positive_float(
            e.get("SEQ_FEE_PRICE_MAX_AGE_SECONDS", "600"), "SEQ_FEE_PRICE_MAX_AGE_SECONDS"
        )
        self.price_max_jump_ratio = parse_positive_float(
            e.get("SEQ_FEE_PRICE_MAX_JUMP_RATIO", "2.0"), "SEQ_FEE_PRICE_MAX_JUMP_RATIO"
        )
        if self.price_max_jump_ratio <= 1.0:
            raise ConfigError("SEQ_FEE_PRICE_MAX_JUMP_RATIO must be > 1.0")
        self.allow_price_jump = e.get("SEQ_FEE_ALLOW_PRICE_JUMP", "0").strip().lower() in ("1", "true", "yes")

        self.max_drip_per_tx_usd = parse_positive_float(
            e.get("SEQ_FEE_MAX_DRIP_PER_TX_USD", "50.0"), "SEQ_FEE_MAX_DRIP_PER_TX_USD"
        )
        self.max_daily_per_asset_usd = parse_positive_float(
            e.get("SEQ_FEE_MAX_DAILY_PER_ASSET_USD", "1000.0"), "SEQ_FEE_MAX_DAILY_PER_ASSET_USD"
        )
        self.max_daily_global_usd = parse_positive_float(
            e.get("SEQ_FEE_MAX_DAILY_GLOBAL_USD", "5000.0"), "SEQ_FEE_MAX_DAILY_GLOBAL_USD"
        )
        self.min_drip_usd = parse_positive_float(
            e.get("SEQ_FEE_MIN_DRIP_USD", "0.05"), "SEQ_FEE_MIN_DRIP_USD"
        )
        self.min_drip_atoms = parse_positive_int(
            e.get("SEQ_FEE_MIN_DRIP_ATOMS", "5000"), "SEQ_FEE_MIN_DRIP_ATOMS", minimum=1
        )

        self.native_tx_caps: dict[str, int] = {
            sym: amount_to_atoms(info["native_tx_cap"]) for sym, info in DEFAULT_ASSETS.items()
        }
        self.native_day_caps: dict[str, int] = {
            sym: amount_to_atoms(info["native_day_cap"]) for sym, info in DEFAULT_ASSETS.items()
        }
        self._apply_native_cap_overrides(e.get("SEQ_FEE_NATIVE_TX_CAPS"), self.native_tx_caps, "SEQ_FEE_NATIVE_TX_CAPS")
        self._apply_native_cap_overrides(e.get("SEQ_FEE_NATIVE_DAY_CAPS"), self.native_day_caps, "SEQ_FEE_NATIVE_DAY_CAPS")

        # Simulated Levo raises are OFF by default; opt in explicitly if desired.
        self.levo_sim_enabled = e.get("SEQ_FEE_LEVO_SIM_ENABLED", "false").strip().lower() in ("1", "true", "yes")
        self.levo_sim_interval = parse_positive_int(
            e.get("SEQ_FEE_LEVO_SIM_INTERVAL_SECONDS", "3600"),
            "SEQ_FEE_LEVO_SIM_INTERVAL_SECONDS",
            minimum=60,
        )
        self.levo_sim_raise_usd = parse_positive_float(
            e.get("SEQ_FEE_LEVO_SIM_RAISE_USD", "250.0"), "SEQ_FEE_LEVO_SIM_RAISE_USD"
        )
        raw_assets = e.get("SEQ_FEE_LEVO_SIM_ASSETS", "USDX,EURX")
        self.levo_sim_assets = [
            a.strip() for a in raw_assets.split(",") if a.strip() in DRIPPABLE_SEQUENTIA_ASSETS
        ] or ["USDX"]

        # Isolated native Bitcoin testnet4 batched payout configuration (OFF by default).
        self.btc_payout_enabled = e.get("BTC_PAYOUT_ENABLED", "false").strip().lower() in ("1", "true", "yes")
        self.btc_wallet = str(e.get("BTC_FEE_WALLET", BP.DEFAULT_BTC_WALLET)).strip()
        if self.btc_payout_enabled:
            try:
                self.btc_wallet = BP.validate_btc_wallet_name(self.btc_wallet)
            except ValueError as err:
                raise ConfigError(str(err)) from err
        self.btc_conf = Path(e.get("BTC_RPC_CONF", "/root/.bitcoin/bitcoin.conf"))
        b_user, b_pass, b_port = read_conf_credentials(self.btc_conf, default_port=48332)
        self.btc_rpc_url = e.get("BTC_RPC_URL") or f"http://127.0.0.1:{b_port}"
        self.btc_rpc_user = e.get("BTC_RPC_USER") or b_user
        self.btc_rpc_password = e.get("BTC_RPC_PASSWORD") or b_pass
        self.btc_rpc_cookie = e.get("BTC_RPC_COOKIE", "")
        self.btc_hrp = e.get("BTC_HRP", "tb")
        self.max_btc_batch_sats = parse_positive_int(
            e.get("MAX_BTC_BATCH_SATS", str(BP.DEFAULT_MAX_BTC_BATCH_SATS)), "MAX_BTC_BATCH_SATS"
        )
        self.max_btc_day_sats = parse_positive_int(
            e.get("MAX_BTC_DAY_SATS", str(BP.DEFAULT_MAX_BTC_DAY_SATS)), "MAX_BTC_DAY_SATS"
        )
        self.min_btc_payout_sats = parse_positive_int(
            e.get("MIN_BTC_PAYOUT_SATS", str(BP.DEFAULT_MIN_BTC_PAYOUT_SATS)), "MIN_BTC_PAYOUT_SATS"
        )
        self.max_btc_batch_fee_sats = parse_positive_int(
            e.get("MAX_BTC_BATCH_FEE_SATS", str(BP.DEFAULT_MAX_BTC_BATCH_FEE_SATS)), "MAX_BTC_BATCH_FEE_SATS"
        )
        self.btc_batch_interval = parse_positive_int(
            e.get("BTC_BATCH_INTERVAL_SECONDS", str(BP.DEFAULT_BTC_BATCH_INTERVAL)),
            "BTC_BATCH_INTERVAL_SECONDS",
            minimum=60,
        )

        self.dry_run = e.get("SEQ_FEE_DRY_RUN", "0").strip().lower() in ("1", "true", "yes")

    @staticmethod
    def _apply_native_cap_overrides(raw: str | None, target: dict[str, int], name: str) -> None:
        if not raw or not raw.strip():
            return
        try:
            parsed = json_loads_strict(raw, parse_float=Decimal)
        except ValueError as e:
            raise ConfigError(f"{name} must be valid JSON") from e
        if not isinstance(parsed, dict):
            raise ConfigError(f"{name} must be a JSON object")
        for sym, val in parsed.items():
            if sym not in target:
                continue
            d = parse_positive_decimal(val, f"{name}.{sym}")
            target[sym] = int((d * COIN_DEC).to_integral_value(rounding=ROUND_DOWN))


def fetch_prices_raw(prices_url: str) -> dict[str, Any]:
    with urllib.request.urlopen(prices_url, timeout=8) as resp:
        raw = json_loads_strict(resp.read().decode("utf-8"), parse_float=Decimal)
    if not isinstance(raw, dict):
        raise PriceValidationError("price feed payload is not a JSON object")
    return raw


def validate_prices(
    raw: dict[str, Any],
    now: float,
    max_age_seconds: float,
    last_good: dict[str, float] | None = None,
    max_jump_ratio: float = 2.0,
    allow_jump: bool = False,
) -> tuple[dict[str, float], float]:
    """Validate `_meta.updated` freshness and bound price jumps against last good prices."""
    meta = raw.get("_meta")
    if not isinstance(meta, dict) or meta.get("updated") is None:
        raise PriceValidationError("price payload missing _meta.updated timestamp")
    try:
        updated = float(meta["updated"])
    except (TypeError, ValueError) as e:
        raise PriceValidationError("price payload _meta.updated is not numeric") from e
    if not math.isfinite(updated):
        raise PriceValidationError("price payload _meta.updated is not finite")
    age = now - updated
    if age > max_age_seconds or age < -max_age_seconds:
        raise PriceValidationError(
            f"price feed stale or clock-skewed (age={age:.1f}s, max={max_age_seconds:.0f}s)"
        )

    out: dict[str, float] = {}
    prev = last_good or {}
    lo_ratio = 1.0 / max_jump_ratio
    for sym, entry in raw.items():
        if sym.startswith("_") or not isinstance(entry, dict):
            continue
        p_raw = entry.get("price")
        try:
            p = float(decimal_from(p_raw, f"price.{sym}"))
        except ValueError:
            continue
        if not math.isfinite(p) or p <= 0.0:
            continue
        key = sym.upper()
        if not allow_jump and key in prev and prev[key] > 0:
            ratio = p / prev[key]
            if ratio > max_jump_ratio or ratio < lo_ratio:
                log.warning(
                    "rejecting anomalous price jump for %s: old=%.6f new=%.6f ratio=%.3f",
                    key, prev[key], p, ratio,
                )
                continue
        out[key] = p
        out[sym] = p

    if "USDX" not in out:
        raise PriceValidationError("price payload missing valid USDX price")
    return out, updated


def load_feewhitelist(path: Path) -> set[str]:
    if not path.is_file():
        return set()
    try:
        raw = json_loads_strict(path.read_text(encoding="utf-8"), parse_float=Decimal)
        rates = raw.get("rates") or {}
        out: set[str] = set()
        for k, v in rates.items():
            try:
                if decimal_from(v, "rate") > 0:
                    out.add(str(k).lower())
            except ValueError:
                continue
        return out
    except Exception as e:
        log.warning("could not read feewhitelist %s: %s", path, e)
        return set()


def asset_usd_price(symbol: str, prices: dict[str, float]) -> float:
    info = DEFAULT_ASSETS.get(symbol)
    keys = info["price_keys"] if info else (symbol,)
    for k in keys:
        if k in prices and prices[k] > 0:
            return float(prices[k])
        if k.upper() in prices and prices[k.upper()] > 0:
            return float(prices[k.upper()])
    return 0.0


def id_to_symbol_map() -> dict[str, str]:
    return {info["asset_id"].lower(): sym for sym, info in DEFAULT_ASSETS.items()}


def resolve_trade_fee(
    trade: dict[str, Any],
    whitelisted_ids: set[str],
    prices: dict[str, float],
    fee_bps: int = SEQDEX_FEE_BPS,
) -> tuple[str, int, float] | None:
    """Determine (symbol, fee_atoms, fee_usd) for a SeqDEX trade record."""
    pk = str(trade.get("pk") or "").strip()
    if "/" not in pk:
        return None
    base_raw, quote_raw = [p.strip() for p in pk.split("/", 1)]
    base_l, quote_l = base_raw.lower(), quote_raw.lower()
    try:
        size_atoms = int(trade.get("size") or 0)
        quote_atoms = int(trade.get("quote") or 0)
    except (TypeError, ValueError):
        return None
    if size_atoms <= 0 and quote_atoms <= 0:
        return None

    id_to_sym = id_to_symbol_map()
    sbtc_id = DEFAULT_ASSETS["SBTC"]["asset_id"]
    usdx_id = DEFAULT_ASSETS["USDX"]["asset_id"]

    # 1. Native BTC-leg trades route to BTC L1 channel (symbol "SBTC" for metrics).
    if quote_l in BTC_LEG_ALIASES and quote_atoms > 0:
        fee_atoms = (quote_atoms * fee_bps) // BPS_DENOM
        if fee_atoms <= 0:
            return None
        p = asset_usd_price("SBTC", prices)
        if p <= 0:
            return None
        return "SBTC", fee_atoms, (fee_atoms / COIN) * p
    if base_l in BTC_LEG_ALIASES and size_atoms > 0:
        fee_atoms = (size_atoms * fee_bps) // BPS_DENOM
        if fee_atoms <= 0:
            return None
        p = asset_usd_price("SBTC", prices)
        if p <= 0:
            return None
        return "SBTC", fee_atoms, (fee_atoms / COIN) * p

    # 2. Quote asset if canonical Sequentia drippable & whitelisted.
    if quote_l in id_to_sym and quote_l in whitelisted_ids and quote_atoms > 0:
        sym = id_to_sym[quote_l]
        if sym in DRIPPABLE_SEQUENTIA_ASSETS:
            p = asset_usd_price(sym, prices)
            if p <= 0:
                return None
            fee_atoms = (quote_atoms * fee_bps) // BPS_DENOM
            if fee_atoms <= 0:
                return None
            return sym, fee_atoms, (fee_atoms / COIN) * p

    # 3. Base asset if canonical Sequentia drippable & whitelisted.
    if base_l in id_to_sym and base_l in whitelisted_ids and size_atoms > 0:
        sym = id_to_sym[base_l]
        if sym in DRIPPABLE_SEQUENTIA_ASSETS:
            p = asset_usd_price(sym, prices)
            if p <= 0:
                return None
            fee_atoms = (size_atoms * fee_bps) // BPS_DENOM
            if fee_atoms <= 0:
                return None
            return sym, fee_atoms, (fee_atoms / COIN) * p

    # 4. Non-whitelisted fallback -> USDX via live USD price.
    if usdx_id not in whitelisted_ids:
        return None
    notional_usd = Decimal(0)
    for leg_id, leg_atoms in ((quote_l, quote_atoms), (base_l, size_atoms)):
        if leg_atoms <= 0:
            continue
        p = 0.0
        if leg_id in id_to_sym:
            p = asset_usd_price(id_to_sym[leg_id], prices)
        elif leg_id in EXTRA_PRICED_ASSETS:
            for k in EXTRA_PRICED_ASSETS[leg_id]:
                if k in prices and prices[k] > 0:
                    p = float(prices[k])
                    break
        elif leg_id == sbtc_id or leg_id in BTC_LEG_ALIASES:
            p = asset_usd_price("SBTC", prices)
        if p > 0:
            notional_usd = (Decimal(leg_atoms) / asset_atom_divisor(leg_id)) * Decimal(str(p))
            break
    if notional_usd <= 0:
        return None
    usdx_price = asset_usd_price("USDX", prices)
    if usdx_price <= 0:
        return None
    fee_usd = notional_usd * Decimal(fee_bps) / Decimal(BPS_DENOM)
    fee_atoms = int((fee_usd / Decimal(str(usdx_price)) * COIN_DEC).to_integral_value(rounding=ROUND_DOWN))
    if fee_atoms <= 0:
        return None
    return "USDX", fee_atoms, float(fee_usd)


def allocate_debit_by_source(
    pending_sources: dict[str, int],
    debit_atoms: int,
    allowed_sources: tuple[str, ...] = ACCRUAL_SOURCES,
) -> dict[str, int]:
    """Proportionally debit `debit_atoms` across allowed source buckets, preserving exact sum."""
    avail = {
        s: (max(0, int(pending_sources.get(s, 0))) if s in allowed_sources else 0)
        for s in ACCRUAL_SOURCES
    }
    total = sum(avail.values())
    if debit_atoms <= 0 or total <= 0:
        return {s: 0 for s in ACCRUAL_SOURCES}
    debit = min(int(debit_atoms), total)
    out = {s: 0 for s in ACCRUAL_SOURCES}
    if debit == total:
        return dict(avail)
    rem = debit
    for s in allowed_sources:
        share = (avail[s] * debit) // total
        out[s] = share
        rem -= share
    for s in sorted(allowed_sources, key=lambda x: avail[x] - out[x], reverse=True):
        if rem <= 0:
            break
        room = avail[s] - out[s]
        take = min(rem, room)
        out[s] += take
        rem -= take
    return out


def empty_state(now: float) -> dict[str, Any]:
    s: dict[str, Any] = {
        "version": 3,
        "started_at": now,
        "trades_inode": None,
        "trades_head": "",
        "trades_offset": 0,
        "trades_high_water_ts": 0.0,
        "seen_trade_ids": [],
        "seen_levo_ids": [],
        "last_levo_sim_at": 0.0,
        "levo_sim_seq": 0,
        "last_drip_at": 0.0,
        "last_scanned_height": None,
        "last_good_prices": {},
        "pending": {
            sym: {s: 0 for s in ACCRUAL_SOURCES}
            for sym in DRIPPABLE_SEQUENTIA_ASSETS
        },
        "accrual_events": [],
        "all_time_accrued_atoms": {
            sym: {s: 0 for s in ACCRUAL_SOURCES}
            for sym in DEFAULT_ASSETS
        },
        "all_time_distributed_atoms": {
            sym: {s: 0 for s in ACCRUAL_SOURCES}
            for sym in DEFAULT_ASSETS
        },
        "all_time_distributed_usd": {s: 0.0 for s in ACCRUAL_SOURCES},
        "all_time_distributed_usd_by_asset": {
            sym: {s: 0.0 for s in ACCRUAL_SOURCES}
            for sym in DEFAULT_ASSETS
        },
        "all_time_base_fees_atoms": {sym: 0 for sym in DEFAULT_ASSETS},
        "all_time_base_fees_usd": 0.0,
        "all_time_base_fees_usd_by_asset": {sym: 0.0 for sym in DEFAULT_ASSETS},
        "base_fee_events": [],
        "drips": [],
    }
    BP.NativeBtcPayoutManager.ensure_state(s)
    return s


def ensure_state_shape(state: dict[str, Any], now: float) -> dict[str, Any]:
    if not isinstance(state, dict):
        raise StateCorruptionError("state root must be a JSON object")
    for req_dict in (
        "pending",
        "all_time_distributed_atoms",
        "all_time_distributed_usd",
        "all_time_distributed_usd_by_asset",
        "all_time_base_fees_usd_by_asset",
        "all_time_accrued_atoms",
    ):
        if req_dict in state and not isinstance(state[req_dict], dict):
            raise StateCorruptionError(f"state field {req_dict!r} must be an object")
    for req_list in ("drips", "seen_trade_ids", "seen_levo_ids", "accrual_events", "base_fee_events"):
        if req_list in state and not isinstance(state[req_list], list):
            raise StateCorruptionError(f"state field {req_list!r} must be a list")
    for num_field in ("trades_offset", "trades_high_water_ts", "last_drip_at", "all_time_base_fees_usd"):
        if num_field in state:
            v = state[num_field]
            if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(float(v)) or float(v) < 0:
                raise StateCorruptionError(f"state field {num_field!r} must be a non-negative finite number")

    had_dist_usd_by_asset = "all_time_distributed_usd_by_asset" in state
    had_base_usd_by_asset = "all_time_base_fees_usd_by_asset" in state

    base = empty_state(now)
    for k, v in base.items():
        if k not in state:
            state[k] = v

    # Ensure SBTC is never queued in Sequentia pending drips (single-channel invariant).
    state["pending"].pop("SBTC", None)
    for sym in DRIPPABLE_SEQUENTIA_ASSETS:
        pmap = state["pending"].setdefault(sym, {s: 0 for s in ACCRUAL_SOURCES})
        if not isinstance(pmap, dict):
            raise StateCorruptionError(f"state.pending[{sym!r}] must be an object")
        for s in ACCRUAL_SOURCES:
            val = pmap.setdefault(s, 0)
            if isinstance(val, bool) or not isinstance(val, int) or val < 0:
                raise StateCorruptionError(f"state.pending[{sym!r}][{s!r}] must be a non-negative integer")

    for sym in DEFAULT_ASSETS:
        state["all_time_accrued_atoms"].setdefault(sym, {s: 0 for s in ACCRUAL_SOURCES})
        state["all_time_distributed_atoms"].setdefault(sym, {s: 0 for s in ACCRUAL_SOURCES})
        state["all_time_base_fees_atoms"].setdefault(sym, 0)
        dmap = state["all_time_distributed_usd_by_asset"].setdefault(sym, {s: 0.0 for s in ACCRUAL_SOURCES})
        if not isinstance(dmap, dict):
            raise StateCorruptionError(f"state.all_time_distributed_usd_by_asset[{sym!r}] must be an object")
        bval = state["all_time_base_fees_usd_by_asset"].setdefault(sym, 0.0)
        if isinstance(bval, bool) or not isinstance(bval, (int, float)) or not math.isfinite(float(bval)) or float(bval) < 0:
            raise StateCorruptionError(
                f"state.all_time_base_fees_usd_by_asset[{sym!r}] must be a non-negative finite number"
            )
        for s in ACCRUAL_SOURCES:
            state["all_time_accrued_atoms"][sym].setdefault(s, 0)
            state["all_time_distributed_atoms"][sym].setdefault(s, 0)
            uval = dmap.setdefault(s, 0.0)
            if isinstance(uval, bool) or not isinstance(uval, (int, float)) or not math.isfinite(float(uval)) or float(uval) < 0:
                raise StateCorruptionError(
                    f"state.all_time_distributed_usd_by_asset[{sym!r}][{s!r}] must be a non-negative finite number"
                )
    for s in ACCRUAL_SOURCES:
        val = state["all_time_distributed_usd"].setdefault(s, 0.0)
        if isinstance(val, bool) or not isinstance(val, (int, float)) or not math.isfinite(float(val)) or float(val) < 0:
            raise StateCorruptionError(f"state.all_time_distributed_usd[{s!r}] must be a non-negative finite number")
    for d in state.get("drips") or []:
        if not isinstance(d, dict):
            raise StateCorruptionError("drip entry must be an object")
        if "status" not in d:
            d["status"] = "confirmed" if d.get("confirmed") else "sent"
        if not had_dist_usd_by_asset and d.get("status") in ("sending", "sent", "confirmed"):
            dsym = str(d.get("asset") or "")
            if dsym in DRIPPABLE_SEQUENTIA_ASSETS:
                for s, u in (d.get("sources") or {}).items():
                    if s in ACCRUAL_SOURCES:
                        state["all_time_distributed_usd_by_asset"][dsym][s] = (
                            float(state["all_time_distributed_usd_by_asset"][dsym].get(s, 0.0)) + float(u or 0.0)
                        )
    if not had_base_usd_by_asset:
        for ev in state.get("base_fee_events") or []:
            if not isinstance(ev, dict):
                continue
            esym = str(ev.get("asset") or "")
            if esym in DRIPPABLE_SEQUENTIA_ASSETS:
                state["all_time_base_fees_usd_by_asset"][esym] = (
                    float(state["all_time_base_fees_usd_by_asset"].get(esym, 0.0)) + float(ev.get("usd") or 0.0)
                )
    try:
        BP.NativeBtcPayoutManager.validate_state(state)
    except ValueError as e:
        raise StateCorruptionError(str(e)) from e
    BP.NativeBtcPayoutManager.ensure_state(state)
    return state


def _script_pubkey_for_terms_field(prog_hex: str | None, ver: int = 1) -> str | None:
    if not prog_hex:
        return None
    try:
        raw = bytes.fromhex(str(prog_hex).strip().lower())
    except ValueError:
        return None
    if ver == 1 and len(raw) == 32:
        return (bytes([0x51, 0x20]) + raw).hex()
    if ver == 0 and len(raw) in (20, 32):
        return (bytes([0x00, len(raw)]) + raw).hex()
    return None


def _rpc_error_code(exc: Exception) -> int | None:
    code = getattr(exc, "code", None)
    return int(code) if isinstance(code, int) else None


class FeeDistributor:
    def __init__(
        self,
        cfg: Config,
        rpc: NodeRPC | None = None,
        btc_rpc: NodeRPC | None = None,
        price_loader=fetch_prices_raw,
        whitelist_loader=load_feewhitelist,
    ):
        self.cfg = cfg
        self.rpc = rpc or NodeRPC(cfg.rpc_url, cfg.rpc_user, cfg.rpc_password, cfg.rpc_cookie)
        self.btc_rpc = btc_rpc or (
            NodeRPC(cfg.btc_rpc_url, cfg.btc_rpc_user, cfg.btc_rpc_password, cfg.btc_rpc_cookie)
            if cfg.btc_payout_enabled else None
        )
        self.btc_manager = BP.NativeBtcPayoutManager(
            btc_rpc=self.btc_rpc,
            wallet=cfg.btc_wallet,
            hrp=cfg.btc_hrp,
            max_batch_sats=cfg.max_btc_batch_sats,
            max_day_sats=cfg.max_btc_day_sats,
            min_recipient_sats=cfg.min_btc_payout_sats,
            max_batch_fee_sats=cfg.max_btc_batch_fee_sats,
            batch_interval_seconds=cfg.btc_batch_interval,
            enabled=cfg.btc_payout_enabled,
            dry_run=cfg.dry_run,
        )
        self.price_loader = price_loader
        self.whitelist_loader = whitelist_loader
        self.state = self._load_state()
        self._last_saved_digest: str = self._state_digest()
        self._seen_trades: set[str] = set(self.state.get("seen_trade_ids") or [])
        self._seen_levo: set[str] = set(self.state.get("seen_levo_ids") or [])
        self._self_addr: str | None = None
        self._asset_status: dict[str, str] = {}
        self._poll_seq: int = 0
        self._sim_credited_poll: dict[str, int] = {}
        self._last_price_error: str | None = None

    def _state_digest(self) -> str:
        raw = json.dumps(self.state, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("utf-8")
        return hashlib.sha256(raw).hexdigest()

    def _load_state(self) -> dict[str, Any]:
        now = time.time()
        if not self.cfg.state_path.exists():
            return empty_state(now)
        try:
            raw = json_loads_strict(self.cfg.state_path.read_text(encoding="utf-8"))
        except Exception as e:
            raise StateCorruptionError(
                f"refusing to reset corrupt state file {self.cfg.state_path}: {e}"
            ) from e
        return ensure_state_shape(raw, now)

    def save_state(self, force: bool = False) -> None:
        if self.cfg.dry_run:
            return
        now = time.time()
        if len(self.state["seen_trade_ids"]) > MAX_SEEN_IDS:
            self.state["seen_trade_ids"] = self.state["seen_trade_ids"][-MAX_SEEN_IDS:]
            self._seen_trades = set(self.state["seen_trade_ids"])
        if len(self.state["seen_levo_ids"]) > MAX_SEEN_IDS:
            self.state["seen_levo_ids"] = self.state["seen_levo_ids"][-MAX_SEEN_IDS:]
            self._seen_levo = set(self.state["seen_levo_ids"])
        cutoff = now - MAX_EVENTS_DAYS * 86400
        self.state["accrual_events"] = [
            ev for ev in self.state["accrual_events"] if float(ev.get("ts", 0)) >= cutoff
        ]
        self.state["base_fee_events"] = [
            ev for ev in self.state["base_fee_events"] if float(ev.get("ts", 0)) >= cutoff
        ]
        drips = self.state["drips"]
        if len(drips) > MAX_RECENT_DRIPS:
            kept = [
                d for d in drips
                if d.get("status") in ("sending", "sent") or float(d.get("ts", 0)) >= cutoff
            ]
            if len(kept) < MAX_RECENT_DRIPS:
                seen_tx = {d.get("txid") for d in kept}
                for d in reversed(drips):
                    if d.get("txid") not in seen_tx:
                        kept.insert(0, d)
                        seen_tx.add(d.get("txid"))
                    if len(kept) >= MAX_RECENT_DRIPS:
                        break
            self.state["drips"] = kept
        BP.NativeBtcPayoutManager.prune_batches(self.state, now)

        digest = self._state_digest()
        if not force and self.cfg.state_path.exists() and digest == self._last_saved_digest:
            return
        atomic_write_json(self.cfg.state_path, self.state, mode=0o600)
        self._last_saved_digest = digest

    def _credit_accrual(
        self,
        sym: str,
        source: str,
        atoms: int,
        usd: float,
        ts: float,
        enqueue_pending: bool = True,
    ) -> None:
        """Credit fee accrual to exactly ONE payout channel.

        - Sequentia drippable assets (`DRIPPABLE_SEQUENTIA_ASSETS`) enqueue into
          `state["pending"][sym]` for Sequentia block-fee dripping.
        - BTC-leg fees (`sym == "SBTC"`) NEVER enqueue into Sequentia `pending`;
          they enqueue into `btc_payout.pending_sats` ONLY when
          `BTC_PAYOUT_ENABLED=true` (when disabled, metrics are recorded for
          reporting without building an unpaid backlog).
        """
        if atoms <= 0:
            return
        if enqueue_pending:
            if sym == "SBTC":
                if self.cfg.btc_payout_enabled:
                    btc = BP.NativeBtcPayoutManager.ensure_state(self.state)
                    btc["pending_sats"] = int(btc.get("pending_sats") or 0) + atoms
            elif sym in DRIPPABLE_SEQUENTIA_ASSETS:
                self.state["pending"][sym][source] = int(self.state["pending"][sym].get(source, 0)) + atoms
        self.state["all_time_accrued_atoms"][sym][source] = (
            int(self.state["all_time_accrued_atoms"][sym].get(source, 0)) + atoms
        )
        if ts >= time.time() - MAX_EVENTS_DAYS * 86400:
            self.state["accrual_events"].append({
                "ts": ts,
                "asset": sym,
                "source": source,
                "atoms": atoms,
                "usd": round(usd, 8),
            })

    # --- Accrual stream 1: SeqDEX 0.05% (5 bps) ------------------------------

    def ingest_seqdex_trades(
        self,
        whitelisted_ids: set[str],
        prices: dict[str, float],
        now: float | None = None,
    ) -> int:
        now = time.time() if now is None else now
        path = self.cfg.trades_path
        if not path.is_file():
            return 0
        st = path.stat()
        with path.open("rb") as hf:
            head = hf.read(256).hex()

        fresh_bootstrap = self.state.get("trades_inode") is None and self.state.get("trades_offset", 0) == 0
        prev_head = self.state.get("trades_head") or ""
        head_changed = bool(prev_head) and not head.startswith(prev_head) and not prev_head.startswith(head)
        reset_detected = (
            not fresh_bootstrap
            and (
                self.state.get("trades_inode") != st.st_ino
                or st.st_size < int(self.state.get("trades_offset") or 0)
                or head_changed
            )
        )
        if reset_detected:
            self.state["trades_inode"] = st.st_ino
            self.state["trades_offset"] = 0
        self.state["trades_head"] = head

        high_water_before = float(self.state.get("trades_high_water_ts") or 0.0)
        high_water_new = high_water_before
        accrued_count = 0
        offset = int(self.state["trades_offset"])

        with path.open("rb") as f:
            f.seek(offset)
            while True:
                line_start = f.tell()
                raw = f.readline()
                if not raw:
                    break
                if not raw.endswith(b"\n"):
                    f.seek(line_start)
                    break
                offset = f.tell()
                text = raw.decode("utf-8", errors="ignore").strip()
                if not text:
                    continue
                try:
                    trade = json_loads_strict(text)
                except ValueError:
                    continue
                if not isinstance(trade, dict):
                    continue
                ts = parse_iso_ts(trade.get("ts"))
                if ts is None:
                    log.warning("skipping trade with unparseable timestamp: %r", trade.get("ts"))
                    continue

                tid = str(trade.get("id") or "")
                if not tid:
                    tid = f"{trade.get('txid','')}|{trade.get('pk','')}|{trade.get('ts','')}|{trade.get('size','')}|{trade.get('quote','')}"
                if ts > high_water_new:
                    high_water_new = ts

                if tid in self._seen_trades:
                    continue
                if reset_detected and high_water_before > 0.0 and ts <= high_water_before:
                    continue

                self._seen_trades.add(tid)
                self.state["seen_trade_ids"].append(tid)

                res = resolve_trade_fee(trade, whitelisted_ids, prices, fee_bps=SEQDEX_FEE_BPS)
                if res is None:
                    continue
                sym, fee_atoms, fee_usd = res
                enqueue = (not fresh_bootstrap) or (now - ts <= self.cfg.bootstrap_lookback)
                self._credit_accrual(sym, SOURCE_SEQDEX, fee_atoms, fee_usd, ts, enqueue_pending=enqueue)
                if enqueue:
                    accrued_count += 1

        self.state["trades_inode"] = st.st_ino
        self.state["trades_offset"] = offset
        self.state["trades_high_water_ts"] = high_water_new
        return accrued_count

    # --- Accrual stream 2: Levo 4.0% (400 bps) real + optional simulated -----

    def _verify_levo_tx_payment(
        self,
        txid: str,
        pay_asset: str,
        treasury_spk: str | None,
    ) -> int | None:
        """Verify confirmed on-chain Levo purchase treasury payment via getrawtransaction.

        Requires `confirmations >= 1` and sums ONLY explicit outputs paying
        `treasury_spk` in `pay_asset` (never trusting buyer-claimed amounts and
        excluding separate fee outputs from treasury volume).
        """
        if not txid or not pay_asset or not treasury_spk:
            return None
        try:
            raw = self.rpc.call("getrawtransaction", [txid, True])
        except Exception:
            return None
        if not isinstance(raw, dict):
            return None
        if int(raw.get("confirmations") or 0) < 1:
            return None
        target = treasury_spk.lower()
        total_atoms = 0
        for vout in raw.get("vout") or []:
            aid = str(vout.get("asset") or "").lower()
            if aid != pay_asset.lower():
                continue
            spk = ((vout.get("scriptPubKey") or {}).get("hex") or "").lower()
            if spk != target:
                continue
            val = vout.get("value")
            if val is None:
                continue
            try:
                atoms = amount_to_atoms(val)
            except ValueError:
                continue
            if atoms > 0:
                total_atoms += atoms
        return total_atoms if total_atoms > 0 else None

    def ingest_levo_sales(
        self,
        whitelisted_ids: set[str],
        prices: dict[str, float],
        now: float | None = None,
    ) -> int:
        now = time.time() if now is None else now
        accrued_count = 0
        id_to_sym = id_to_symbol_map()
        fresh_levo = len(self._seen_levo) == 0

        if self.cfg.levo_state_path.is_file():
            try:
                data = json_loads_strict(self.cfg.levo_state_path.read_text(encoding="utf-8"))
            except Exception as e:
                log.warning("could not read levo state %s: %s", self.cfg.levo_state_path, e)
                data = {}
            projects = data.get("projects") if isinstance(data, dict) else {}
            for slug, proj in (projects or {}).items():
                if not isinstance(proj, dict):
                    continue
                sale = proj.get("sale")
                if not isinstance(sale, dict):
                    continue
                terms = sale.get("terms")
                if not isinstance(terms, dict):
                    terms = {}
                payment_obj = sale.get("payment")
                pay_asset = str(
                    terms.get("payment_asset")
                    or (payment_obj.get("asset") if isinstance(payment_obj, dict) else "")
                    or ""
                ).lower()
                try:
                    treasury_spk = _script_pubkey_for_terms_field(
                        terms.get("treasury_prog"), int(terms.get("treasury_ver", 1))
                    )
                except (TypeError, ValueError):
                    treasury_spk = None

                purchases = sale.get("purchases") or {}
                for _acct, rows in (purchases if isinstance(purchases, dict) else {}).items():
                    if not isinstance(rows, list):
                        continue
                    for row in rows:
                        try:
                            if not isinstance(row, dict):
                                continue
                            if row.get("voided") or row.get("undone") or row.get("verified") is not True:
                                continue
                            txid = str(row.get("txid") or "").strip().lower()
                            pay_hash = str(row.get("payment_hash") or "").strip().lower()
                            if txid:
                                key = f"levo-tx:{txid}"
                            elif pay_hash:
                                key = f"levo-ln:{pay_hash}"
                            else:
                                continue
                            if key in self._seen_levo:
                                continue

                            ts = parse_iso_ts(row.get("at"))
                            if ts is None:
                                log.warning("skipping levo row in %s with unparseable timestamp: %r", slug, row.get("at"))
                                continue
                            enqueue = (not fresh_levo) or (now - ts <= self.cfg.bootstrap_lookback)
                            sats = int(row.get("sats") or 0)

                            # Prefer confirmed on-chain txid verification whenever a txid is present.
                            if txid:
                                verified_atoms = self._verify_levo_tx_payment(txid, pay_asset, treasury_spk)
                                if verified_atoms is None:
                                    if fresh_levo and (now - ts > self.cfg.bootstrap_lookback):
                                        self._seen_levo.add(key)
                                        self.state["seen_levo_ids"].append(key)
                                    continue
                                if pay_asset in id_to_sym and id_to_sym[pay_asset] == "SBTC":
                                    sym = "SBTC"
                                    fee_atoms = (verified_atoms * LEVO_FEE_BPS) // BPS_DENOM
                                elif pay_asset in id_to_sym and pay_asset in whitelisted_ids and id_to_sym[pay_asset] in DRIPPABLE_SEQUENTIA_ASSETS:
                                    sym = id_to_sym[pay_asset]
                                    fee_atoms = (verified_atoms * LEVO_FEE_BPS) // BPS_DENOM
                                else:
                                    p = 0.0
                                    if pay_asset in EXTRA_PRICED_ASSETS:
                                        for pk in EXTRA_PRICED_ASSETS[pay_asset]:
                                            if pk in prices and prices[pk] > 0:
                                                p = float(prices[pk])
                                                break
                                    usdx_p = asset_usd_price("USDX", prices)
                                    if p <= 0 or usdx_p <= 0:
                                        if pay_asset not in id_to_sym and pay_asset not in EXTRA_PRICED_ASSETS:
                                            self._seen_levo.add(key)
                                            self.state["seen_levo_ids"].append(key)
                                        continue
                                    fee_usd_d = (
                                        (Decimal(verified_atoms) / asset_atom_divisor(pay_asset))
                                        * Decimal(str(p))
                                        * Decimal(LEVO_FEE_BPS)
                                        / Decimal(BPS_DENOM)
                                    )
                                    fee_atoms = int((fee_usd_d / Decimal(str(usdx_p)) * COIN_DEC).to_integral_value(rounding=ROUND_DOWN))
                                    sym = "USDX"
                            elif sats > 0 and pay_hash:
                                fee_atoms = (sats * LEVO_FEE_BPS) // BPS_DENOM
                                sym = "SBTC"
                            else:
                                continue

                            self._seen_levo.add(key)
                            self.state["seen_levo_ids"].append(key)

                            if fee_atoms <= 0:
                                continue
                            p_sym = asset_usd_price(sym, prices)
                            if p_sym <= 0:
                                continue
                            fee_usd = (fee_atoms / COIN) * p_sym
                            self._credit_accrual(sym, SOURCE_LEVO_REAL, fee_atoms, fee_usd, ts, enqueue_pending=enqueue)
                            if enqueue:
                                accrued_count += 1
                        except Exception as e:
                            log.warning("skipping malformed levo purchase row in %s: %s", slug, e)
                            continue

        # Optional opt-in periodic simulated demo launchpad raise (disabled by default).
        if self.cfg.levo_sim_enabled and self.cfg.levo_sim_raise_usd > 0:
            last_sim = float(self.state.get("last_levo_sim_at") or 0.0)
            if last_sim == 0.0 or (now - last_sim) >= self.cfg.levo_sim_interval:
                seq = int(self.state.get("levo_sim_seq") or 0)
                sym = self.cfg.levo_sim_assets[seq % len(self.cfg.levo_sim_assets)]
                if sym not in DRIPPABLE_SEQUENTIA_ASSETS:
                    sym = "USDX"
                p = asset_usd_price(sym, prices)
                if p > 0:
                    fee_usd_d = Decimal(str(self.cfg.levo_sim_raise_usd)) * Decimal(LEVO_FEE_BPS) / Decimal(BPS_DENOM)
                    fee_atoms = int((fee_usd_d / Decimal(str(p)) * COIN_DEC).to_integral_value(rounding=ROUND_DOWN))
                    if fee_atoms > 0:
                        self._credit_accrual(sym, SOURCE_LEVO_SIM, fee_atoms, float(fee_usd_d), now, enqueue_pending=True)
                        self._sim_credited_poll[sym] = self._poll_seq
                        self.state["last_levo_sim_at"] = now
                        self.state["levo_sim_seq"] = seq + 1
                        accrued_count += 1

        return accrued_count

    # --- Wallet, reconciliation, and crash-safe drip execution ---------------

    def _verify_owned_address(self, addr: str) -> str:
        info = self.rpc.call("getaddressinfo", [addr], wallet=self.cfg.wallet) or {}
        if info.get("ismine") is not True or info.get("iswatchonly") is True:
            raise RuntimeError(
                f"refusing change address {addr}: ismine={info.get('ismine')!r} iswatchonly={info.get('iswatchonly')!r}"
            )
        return str(info.get("unconfidential") or addr)

    def _get_self_address(self) -> str:
        if self._self_addr:
            return self._verify_owned_address(self._self_addr)
        try:
            by_label = self.rpc.call("getaddressesbylabel", ["drip-main"], wallet=self.cfg.wallet) or {}
            if by_label:
                first = next(iter(by_label.keys()))
                self._self_addr = self._verify_owned_address(first)
                return self._self_addr
        except Exception:
            pass
        addr = self.rpc.call("getnewaddress", ["drip-main", "bech32"], wallet=self.cfg.wallet)
        self._self_addr = self._verify_owned_address(addr)
        return self._self_addr

    def _node_accepted_asset_ids(self) -> set[str]:
        """Return 64-hex asset IDs accepted as fees with strictly positive rate."""
        accepted: set[str] = set()
        try:
            labels = self.rpc.call("dumpassetlabels") or {}
            policy = self.rpc.call("getfeeacceptancepolicy") or {}
            for k, entry in policy.items():
                rate_raw = entry.get("rate") if isinstance(entry, dict) else entry
                try:
                    if decimal_from(rate_raw, "fee_rate") <= 0:
                        continue
                except ValueError:
                    continue
                if k in labels:
                    accepted.add(str(labels[k]).lower())
                elif len(str(k)) == 64:
                    accepted.add(str(k).lower())
        except Exception as e:
            log.warning("could not query getfeeacceptancepolicy: %s", e)
        return accepted

    def _unlock_inputs(self, inputs: list[dict[str, Any]]) -> None:
        if not inputs:
            return
        try:
            self.rpc.call("lockunspent", [True, inputs], wallet=self.cfg.wallet)
        except Exception as e:
            log.warning("lockunspent(unlock) failed on %s: %s", self.cfg.wallet, e)

    def _inputs_spent_elsewhere(self, inputs: list[dict[str, Any]]) -> bool:
        """True if at least one locked confirmed input is no longer in the confirmed UTXO set."""
        if not inputs:
            return False
        for inp in inputs:
            try:
                utxo = self.rpc.call("gettxout", [inp["txid"], int(inp["vout"]), False])
            except Exception:
                return False
            if utxo is None:
                return True
        return False

    def _refund_drip(self, rec: dict[str, Any], new_status: str) -> None:
        sym = str(rec["asset"])
        price_ratio = Decimal(str(rec.get("usd_value") or 0))
        atoms_total = int(rec.get("atoms") or 0)
        for s, atoms_s in (rec.get("sources_atoms") or {}).items():
            a = int(atoms_s)
            if a <= 0 or s not in ACCRUAL_SOURCES:
                continue
            if sym in DRIPPABLE_SEQUENTIA_ASSETS:
                self.state["pending"][sym][s] = int(self.state["pending"][sym].get(s, 0)) + a
            self.state["all_time_distributed_atoms"][sym][s] = max(
                0, int(self.state["all_time_distributed_atoms"][sym].get(s, 0)) - a
            )
            if atoms_total > 0 and price_ratio > 0:
                usd_part = float(price_ratio * Decimal(a) / Decimal(atoms_total))
                self.state["all_time_distributed_usd"][s] = max(
                    0.0, float(self.state["all_time_distributed_usd"].get(s, 0.0)) - usd_part
                )
                if sym in self.state["all_time_distributed_usd_by_asset"]:
                    self.state["all_time_distributed_usd_by_asset"][sym][s] = max(
                        0.0, float(self.state["all_time_distributed_usd_by_asset"][sym].get(s, 0.0)) - usd_part
                    )
        self._unlock_inputs(list(rec.get("inputs") or []))
        rec["status"] = new_status
        rec["confirmed"] = False
        rec.pop("raw_hex", None)

    def reconcile_drips(self, now: float | None = None) -> None:
        """Reconcile in-flight `sending` drips and refresh `sent` drips safely.

        - `sending`: if not in mempool and not confirmed, rebroadcasts the
          identical `raw_hex` (idempotent!) so broadcast timeouts can never
          cause a double-drip. Refunds ONLY when explicitly rejected by consensus
          or when an input was spent by a different transaction.
        - `sent`: never refunds merely for being out of mempool while wallet
          reports `confirmations == 0` (wallet will rebroadcast); only refunds
          on conflict (`confirmations < 0`), abandonment, or input spent elsewhere.
        """
        now = time.time() if now is None else now
        changed = False
        for rec in self.state.get("drips") or []:
            st = rec.get("status", "sent")
            txid = str(rec.get("txid") or "")
            if not txid or st in ("confirmed", "failed", "dropped"):
                continue

            wallet_confs: int | None = None
            wallet_abandoned = False
            absent_wallet = False
            wallet_info: dict[str, Any] = {}
            try:
                wallet_info = self.rpc.call("gettransaction", [txid], wallet=self.cfg.wallet) or {}
                wallet_confs = int(wallet_info.get("confirmations") or 0)
                wallet_abandoned = bool(wallet_info.get("abandoned"))
            except Exception as e:
                if _rpc_error_code(e) == RPC_INVALID_ADDRESS_OR_KEY:
                    absent_wallet = True
                else:
                    continue

            if wallet_confs is not None and wallet_confs >= 1:
                rec["status"] = "confirmed"
                rec["confirmed"] = True
                rec["blockheight"] = wallet_info.get("blockheight")
                rec["blockhash"] = wallet_info.get("blockhash")
                rec.pop("raw_hex", None)
                changed = True
                continue

            if (wallet_confs is not None and wallet_confs < 0) or wallet_abandoned:
                self._refund_drip(rec, "failed" if st == "sending" else "dropped")
                changed = True
                continue

            in_mempool = False
            absent_mempool = False
            try:
                self.rpc.call("getmempoolentry", [txid])
                in_mempool = True
            except Exception as e:
                if _rpc_error_code(e) == RPC_INVALID_ADDRESS_OR_KEY:
                    absent_mempool = True
                else:
                    continue

            if in_mempool:
                if st == "sending":
                    rec["status"] = "sent"
                    changed = True
                continue

            inputs = list(rec.get("inputs") or [])
            if absent_wallet and absent_mempool and self._inputs_spent_elsewhere(inputs):
                self._refund_drip(rec, "failed" if st == "sending" else "dropped")
                changed = True
                continue

            if st == "sending" and absent_mempool and rec.get("raw_hex"):
                try:
                    self.rpc.call("sendrawtransaction", [rec["raw_hex"], 0])
                    rec["status"] = "sent"
                    changed = True
                except Exception as e:
                    code = _rpc_error_code(e)
                    if code in (RPC_VERIFY_ERROR, RPC_VERIFY_REJECTED, RPC_DESERIALIZATION_ERROR) and absent_wallet:
                        self._refund_drip(rec, "failed")
                        changed = True
                    else:
                        log.warning("rebroadcast for %s still ambiguous: %s", txid, e)

        if changed:
            self.save_state()

    def rolling_24h_drip_totals(self, now: float) -> tuple[float, dict[str, float], dict[str, int]]:
        cutoff = now - 86400
        total_usd = 0.0
        by_asset_usd: dict[str, float] = {sym: 0.0 for sym in DEFAULT_ASSETS}
        by_asset_atoms: dict[str, int] = {sym: 0 for sym in DEFAULT_ASSETS}
        for d in self.state.get("drips") or []:
            if d.get("status") not in ("sending", "sent", "confirmed"):
                continue
            if float(d.get("ts") or 0) >= cutoff:
                val = float(d.get("usd_value") or 0.0)
                total_usd += val
                sym = str(d.get("asset") or "")
                if sym in by_asset_usd:
                    by_asset_usd[sym] += val
                    by_asset_atoms[sym] += int(d.get("atoms") or 0)
        return total_usd, by_asset_usd, by_asset_atoms

    def execute_drips(
        self,
        whitelisted_ids: set[str],
        prices: dict[str, float],
        now: float | None = None,
        force: bool = False,
    ) -> list[dict[str, Any]]:
        now = time.time() if now is None else now
        if not force and (now - float(self.state.get("last_drip_at") or 0.0)) < self.cfg.drip_interval:
            return []

        if any(d.get("status") == "sending" for d in self.state.get("drips") or []):
            log.warning("skipping drips while an earlier sending tx is unresolved")
            return []

        node_accepted = self._node_accepted_asset_ids()
        try:
            utxos = self.rpc.call("listunspent", [0, 9_999_999], wallet=self.cfg.wallet) or []
        except Exception as e:
            log.error("listunspent on wallet %s failed: %s", self.cfg.wallet, e)
            return []

        utxos_by_asset: dict[str, list[dict[str, Any]]] = {}
        for u in utxos:
            if not u.get("spendable", True):
                continue
            if u.get("amountcommitment") or u.get("assetcommitment"):
                continue
            aid = str(u.get("asset") or "").lower()
            try:
                atoms = amount_to_atoms(u.get("amount", 0))
            except ValueError:
                continue
            if atoms <= 0:
                continue
            utxos_by_asset.setdefault(aid, []).append({
                "txid": u["txid"],
                "vout": int(u["vout"]),
                "atoms": atoms,
                "confirmations": int(u.get("confirmations") or 0),
                "ancestorcount": int(u.get("ancestorcount") or 0),
            })
        for aid in utxos_by_asset:
            utxos_by_asset[aid].sort(
                key=lambda x: (0 if x["confirmations"] > 0 else 1, x["ancestorcount"], -x["atoms"])
            )

        global_24h_usd, asset_24h_usd, asset_24h_atoms = self.rolling_24h_drip_totals(now)
        sent: list[dict[str, Any]] = []
        self_addr: str | None = None

        # Only Sequentia-native drippable assets (SBTC is strictly excluded).
        for sym in DRIPPABLE_SEQUENTIA_ASSETS:
            info = DEFAULT_ASSETS[sym]
            aid = info["asset_id"].lower()
            pending_map = self.state["pending"][sym]
            if self._sim_credited_poll.get(sym) == self._poll_seq:
                allowed_sources: tuple[str, ...] = (SOURCE_SEQDEX, SOURCE_LEVO_REAL)
            else:
                allowed_sources = ACCRUAL_SOURCES

            pending_atoms = sum(max(0, int(pending_map.get(s, 0))) for s in allowed_sources)
            price = asset_usd_price(sym, prices)

            avail_utxos = utxos_by_asset.get(aid, [])
            avail_atoms = sum(u["atoms"] for u in avail_utxos)

            if aid not in whitelisted_ids:
                self._asset_status[sym] = "not_whitelisted"
                continue
            if aid not in node_accepted:
                self._asset_status[sym] = "not_accepted_by_node"
                continue
            if avail_atoms <= DUST_CHANGE_ATOMS:
                self._asset_status[sym] = "awaiting_funding"
                continue

            self._asset_status[sym] = "active"
            if pending_atoms <= 0 or price <= 0:
                continue

            price_dec = Decimal(str(price))
            min_usd_atoms = int((Decimal(str(self.cfg.min_drip_usd)) / price_dec * COIN_DEC).to_integral_value(rounding=ROUND_DOWN))
            min_atoms = max(self.cfg.min_drip_atoms, min_usd_atoms)
            if pending_atoms < min_atoms:
                continue

            rem_global_usd = max(0.0, self.cfg.max_daily_global_usd - global_24h_usd)
            rem_asset_usd = max(0.0, self.cfg.max_daily_per_asset_usd - asset_24h_usd.get(sym, 0.0))
            allowed_usd = min(self.cfg.max_drip_per_tx_usd, rem_asset_usd, rem_global_usd)

            rem_native_day = max(0, self.cfg.native_day_caps[sym] - asset_24h_atoms.get(sym, 0))
            native_cap_atoms = min(self.cfg.native_tx_caps[sym], rem_native_day)

            if allowed_usd <= 0 or native_cap_atoms <= 0:
                self._asset_status[sym] = "daily_cap_reached"
                continue

            usd_cap_atoms = int((Decimal(str(allowed_usd)) / price_dec * COIN_DEC).to_integral_value(rounding=ROUND_DOWN))
            drip_atoms = min(pending_atoms, usd_cap_atoms, native_cap_atoms)
            if drip_atoms < min_atoms:
                continue

            chosen: list[dict[str, Any]] = []
            chosen_atoms = 0
            for u in avail_utxos:
                chosen.append(u)
                chosen_atoms += u["atoms"]
                if chosen_atoms >= drip_atoms + DUST_CHANGE_ATOMS:
                    break
                if len(chosen) >= 4:
                    break
            if chosen_atoms < drip_atoms + DUST_CHANGE_ATOMS:
                if avail_atoms < drip_atoms + DUST_CHANGE_ATOMS:
                    self._asset_status[sym] = "insufficient_balance"
                continue

            change_atoms = chosen_atoms - drip_atoms
            drip_usd = float((Decimal(drip_atoms) / COIN_DEC) * price_dec)
            source_debit = allocate_debit_by_source(pending_map, drip_atoms, allowed_sources=allowed_sources)

            if self.cfg.dry_run:
                sent.append({
                    "txid": f"dryrun-{sym.lower()}-{int(now)}-{drip_atoms}",
                    "asset": sym,
                    "asset_id": aid,
                    "atoms": drip_atoms,
                    "amount": float(atoms_to_str(drip_atoms)),
                    "usd_value": round(drip_usd, 6),
                    "sources": {s: round((v / COIN) * price, 6) for s, v in source_debit.items() if v > 0},
                    "dry_run": True,
                })
                continue

            try:
                if self_addr is None:
                    self_addr = self._get_self_address()
                inputs = [{"txid": u["txid"], "vout": u["vout"]} for u in chosen]
                outputs = [
                    {self_addr: atoms_to_str(change_atoms), "asset": aid},
                    {"fee": atoms_to_str(drip_atoms), "fee_asset": aid},
                ]
                raw = self.rpc.call("createrawtransaction", [inputs, outputs])
                signed = self.rpc.call("signrawtransactionwithwallet", [raw], wallet=self.cfg.wallet)
                if not signed or not signed.get("complete"):
                    log.error("signing failed for %s drip: %s", sym, signed)
                    continue
                tx_hex = signed["hex"]
                decoded = self.rpc.call("decoderawtransaction", [tx_hex])
                txid = str(decoded["txid"])
                check = self.rpc.call("testmempoolaccept", [[tx_hex], 0])
                if not check or not check[0].get("allowed"):
                    log.error("mempool rejected %s drip (%s atoms): %s", sym, drip_atoms, check)
                    continue
                # Lock chosen UTXOs before persisting and broadcasting.
                self.rpc.call("lockunspent", [False, inputs], wallet=self.cfg.wallet)
            except Exception as e:
                log.error("failed preparing %s drip (%s atoms): %s", sym, drip_atoms, e)
                continue

            # Persist debit + "sending" record (with raw_hex + inputs) BEFORE broadcast!
            # If persisting fails, roll back ALL in-memory state and unlock inputs so the
            # next cycle can never rebroadcast an unsaved transaction.
            prev_pending = dict(pending_map)
            prev_dist_atoms = dict(self.state["all_time_distributed_atoms"][sym])
            prev_dist_usd = dict(self.state["all_time_distributed_usd"])
            prev_dist_usd_by_asset = dict(self.state["all_time_distributed_usd_by_asset"][sym])
            prev_last_drip_at = self.state.get("last_drip_at", 0.0)

            for s, deb in source_debit.items():
                if deb <= 0:
                    continue
                pending_map[s] = max(0, int(pending_map.get(s, 0)) - deb)
                self.state["all_time_distributed_atoms"][sym][s] = (
                    int(self.state["all_time_distributed_atoms"][sym].get(s, 0)) + deb
                )
                usd_part = float((Decimal(deb) / COIN_DEC) * price_dec)
                self.state["all_time_distributed_usd"][s] = (
                    float(self.state["all_time_distributed_usd"].get(s, 0.0)) + usd_part
                )
                self.state["all_time_distributed_usd_by_asset"][sym][s] = (
                    float(self.state["all_time_distributed_usd_by_asset"][sym].get(s, 0.0)) + usd_part
                )

            rec = {
                "txid": txid,
                "status": "sending",
                "raw_hex": tx_hex,
                "inputs": inputs,
                "asset": sym,
                "asset_id": aid,
                "atoms": drip_atoms,
                "amount": float(atoms_to_str(drip_atoms)),
                "usd_value": round(drip_usd, 6),
                "sources": {s: round((v / COIN) * price, 6) for s, v in source_debit.items() if v > 0},
                "sources_atoms": {s: v for s, v in source_debit.items() if v > 0},
                "ts": now,
                "blockheight": None,
                "blockhash": None,
                "confirmed": False,
            }
            self.state["last_drip_at"] = now
            self.state["drips"].append(rec)
            try:
                self.save_state(force=True)
            except Exception:
                pending_map.clear()
                pending_map.update(prev_pending)
                self.state["all_time_distributed_atoms"][sym] = prev_dist_atoms
                self.state["all_time_distributed_usd"] = prev_dist_usd
                self.state["all_time_distributed_usd_by_asset"][sym] = prev_dist_usd_by_asset
                self.state["last_drip_at"] = prev_last_drip_at
                if self.state["drips"] and self.state["drips"][-1] is rec:
                    self.state["drips"].pop()
                self._unlock_inputs(inputs)
                raise

            try:
                self.rpc.call("sendrawtransaction", [tx_hex, 0])
                rec["status"] = "sent"
                self.save_state(force=True)
                sent.append(rec)
                global_24h_usd += drip_usd
                asset_24h_usd[sym] = asset_24h_usd.get(sym, 0.0) + drip_usd
                asset_24h_atoms[sym] = asset_24h_atoms.get(sym, 0) + drip_atoms
                log.info("dripped %s %s ($%.4f) txid=%s sources=%s",
                         atoms_to_str(drip_atoms), sym, drip_usd, txid, rec["sources"])
            except Exception as e:
                code = _rpc_error_code(e)
                log.error("sendrawtransaction failed for %s txid=%s (code=%s): %s", sym, txid, code, e)
                if code in (RPC_VERIFY_ERROR, RPC_VERIFY_REJECTED, RPC_DESERIALIZATION_ERROR):
                    self.reconcile_drips(now=now)
                # On timeout / network / ambiguous errors, KEEP status="sending"
                # and rebroadcast the identical raw_hex on the next cycle.

        if not self.cfg.dry_run:
            self.state["last_drip_at"] = now
            self.save_state()
        return sent

    # --- Base tx fee scanning (excluding known drip txids) -------------------

    def scan_base_tx_fees(self, prices: dict[str, float], max_blocks: int = 30) -> None:
        """Scan newly confirmed blocks for organic non-drip coinbase fee revenue."""
        try:
            tip = int(self.rpc.call("getblockcount"))
        except Exception:
            return
        last = self.state.get("last_scanned_height")
        if last is None:
            start = max(1, tip - min(max_blocks, 15))
        else:
            start = int(last) + 1
        if start > tip:
            return
        end = min(tip, start + max_blocks - 1)

        id_to_sym = id_to_symbol_map()
        drip_by_txid: dict[str, tuple[str, int]] = {
            str(d["txid"]).lower(): (str(d["asset"]), int(d["atoms"]))
            for d in self.state.get("drips") or []
            if d.get("txid") and d.get("status") in ("sending", "sent", "confirmed")
        }

        for h in range(start, end + 1):
            try:
                bhash = self.rpc.call("getblockhash", [h])
                blk = self.rpc.call("getblock", [bhash, 2])
            except Exception:
                break
            txs = (blk or {}).get("tx") or []
            if not txs:
                continue
            cb = txs[0]
            btime = float(blk.get("time") or time.time())

            drip_in_block: dict[str, int] = {}
            for tx in txs[1:]:
                tid = str(tx.get("txid") or "").lower()
                if tid in drip_by_txid:
                    dsym, datoms = drip_by_txid[tid]
                    drip_in_block[dsym] = drip_in_block.get(dsym, 0) + datoms

            cb_totals: dict[str, int] = {}
            for vout in cb.get("vout") or []:
                aid = str(vout.get("asset") or "").lower()
                if aid not in id_to_sym:
                    continue
                val = vout.get("value")
                if val is None:
                    continue
                try:
                    atoms = amount_to_atoms(val)
                except ValueError:
                    continue
                if atoms <= 0:
                    continue
                sym = id_to_sym[aid]
                cb_totals[sym] = cb_totals.get(sym, 0) + atoms

            for sym, total_atoms in cb_totals.items():
                organic = max(0, total_atoms - int(drip_in_block.get(sym, 0)))
                if organic <= 0:
                    continue
                p = asset_usd_price(sym, prices)
                usd = (organic / COIN) * p
                self.state["all_time_base_fees_atoms"][sym] = (
                    int(self.state["all_time_base_fees_atoms"].get(sym, 0)) + organic
                )
                self.state["all_time_base_fees_usd"] = (
                    float(self.state.get("all_time_base_fees_usd") or 0.0) + usd
                )
                self.state["all_time_base_fees_usd_by_asset"][sym] = (
                    float(self.state["all_time_base_fees_usd_by_asset"].get(sym, 0.0)) + usd
                )
                self.state["base_fee_events"].append({
                    "ts": btime,
                    "height": h,
                    "asset": sym,
                    "atoms": organic,
                    "usd": round(usd, 8),
                })
            self.state["last_scanned_height"] = h

    # --- Status & Economics JSON generation ----------------------------------

    def _fetch_pools_payload(self, include_delegators: bool = False) -> dict[str, Any]:
        # Prefer named JSON-RPC parameters (handles null signer cleanly on all nodes).
        try:
            res = self.rpc.call(
                "listpools",
                {"window": 500, "include_delegators": include_delegators, "include_undeclared": True},
            )
            if isinstance(res, dict) and "pools" in res:
                return res
        except Exception:
            try:
                res = self.rpc.call("listpools", [None, 500, include_delegators, True])
                if isinstance(res, dict) and "pools" in res:
                    return res
            except Exception:
                pass
        if not include_delegators:
            try:
                with urllib.request.urlopen(self.cfg.pools_url, timeout=8) as resp:
                    return json_loads_strict(resp.read().decode("utf-8"))
            except Exception as e:
                log.warning("could not fetch staking pool metrics: %s", e)
        return {}

    def _wallet_balances(self) -> dict[str, float]:
        out = {sym: 0.0 for sym in DEFAULT_ASSETS}
        try:
            bals = self.rpc.call("getbalances", [], wallet=self.cfg.wallet) or {}
            mine = bals.get("mine") or {}
            id_to_sym = id_to_symbol_map()
            for bucket in ("trusted", "untrusted_pending"):
                for k, v in (mine.get(bucket) or {}).items():
                    sym = k if k in DEFAULT_ASSETS else id_to_sym.get(str(k).lower())
                    if sym:
                        out[sym] = float(Decimal(str(out[sym])) + decimal_from(v, "balance"))
        except Exception:
            pass
        return {k: round(v, 8) for k, v in out.items()}

    def build_status(
        self,
        whitelisted_ids: set[str],
        prices: dict[str, float],
        pools_payload: dict[str, Any] | None = None,
        now: float | None = None,
    ) -> dict[str, Any]:
        now = time.time() if now is None else now
        pdata = pools_payload if pools_payload is not None else self._fetch_pools_payload(False)
        weight_atoms = int((pdata or {}).get("network_weight") or 0)
        staking = {
            "height": int((pdata or {}).get("height") or 0),
            "total_staked_tseq": round(weight_atoms / COIN, 8),
            "declared_pools": int((pdata or {}).get("declared_pools") or 0),
            "stakers": int((pdata or {}).get("stakers") or 0),
        }
        tseq_price = asset_usd_price("tSEQ", prices)
        staked_tvl_usd = staking["total_staked_tseq"] * tseq_price
        wallet_bals = self._wallet_balances()
        node_accepted = self._node_accepted_asset_ids()
        btc_state = BP.NativeBtcPayoutManager.ensure_state(self.state)

        def window_stats(seconds: float | None) -> dict[str, Any]:
            cutoff = 0.0 if seconds is None else (now - seconds)
            real_sources = (SOURCE_SEQDEX, SOURCE_LEVO_REAL)
            by_source_usd = {s: 0.0 for s in ACCRUAL_SOURCES}
            by_source_usd[SOURCE_BASE] = 0.0
            by_asset_atoms = {sym: 0 for sym in DEFAULT_ASSETS}
            by_asset_usd = {sym: 0.0 for sym in DEFAULT_ASSETS}
            real_by_asset_atoms = {sym: 0 for sym in DEFAULT_ASSETS}
            real_by_asset_usd = {sym: 0.0 for sym in DEFAULT_ASSETS}
            btc_l1_real_usd = 0.0

            if seconds is None:
                for sym in DRIPPABLE_SEQUENTIA_ASSETS:
                    for s in ACCRUAL_SOURCES:
                        a = int(self.state["all_time_distributed_atoms"][sym].get(s, 0))
                        u = float(self.state["all_time_distributed_usd_by_asset"][sym].get(s, 0.0))
                        by_asset_atoms[sym] += a
                        by_asset_usd[sym] += u
                        by_source_usd[s] += u
                        if s in real_sources:
                            real_by_asset_atoms[sym] += a
                            real_by_asset_usd[sym] += u
                    base_a = int(self.state["all_time_base_fees_atoms"].get(sym, 0))
                    base_u = float(self.state["all_time_base_fees_usd_by_asset"].get(sym, 0.0))
                    by_asset_atoms[sym] += base_a
                    by_asset_usd[sym] += base_u
                    real_by_asset_atoms[sym] += base_a
                    real_by_asset_usd[sym] += base_u
                    by_source_usd[SOURCE_BASE] += base_u
                if self.cfg.btc_payout_enabled:
                    paid_sats = int(btc_state.get("all_time_paid_sats") or 0)
                    if paid_sats > 0:
                        btc_l1_real_usd = (paid_sats / COIN) * asset_usd_price("SBTC", prices)
                        by_source_usd[SOURCE_SEQDEX] += btc_l1_real_usd
            else:
                for d in self.state.get("drips") or []:
                    if d.get("status") not in ("sending", "sent", "confirmed"):
                        continue
                    if float(d.get("ts") or 0) < cutoff:
                        continue
                    sym = d["asset"]
                    if sym not in DRIPPABLE_SEQUENTIA_ASSETS:
                        continue
                    by_asset_atoms[sym] += int(d.get("atoms") or 0)
                    src_usd = d.get("sources") or {}
                    src_atoms = d.get("sources_atoms")
                    for s, u in src_usd.items():
                        if s in by_source_usd:
                            uf = float(u)
                            by_source_usd[s] += uf
                            by_asset_usd[sym] += uf
                    if isinstance(src_atoms, dict) and src_atoms:
                        for s in real_sources:
                            real_by_asset_atoms[sym] += int(src_atoms.get(s) or 0)
                    else:
                        tot_u = sum(float(v or 0.0) for v in src_usd.values())
                        real_u = sum(float(src_usd.get(s) or 0.0) for s in real_sources)
                        if tot_u > 0 and real_u > 0:
                            real_by_asset_atoms[sym] += int(round(int(d.get("atoms") or 0) * (real_u / tot_u)))
                    for s in real_sources:
                        real_by_asset_usd[sym] += float(src_usd.get(s) or 0.0)
                for ev in self.state.get("base_fee_events") or []:
                    if float(ev.get("ts") or 0) < cutoff:
                        continue
                    sym = ev["asset"]
                    if sym not in DRIPPABLE_SEQUENTIA_ASSETS:
                        continue
                    ev_atoms = int(ev.get("atoms") or 0)
                    ev_usd = float(ev.get("usd") or 0.0)
                    by_asset_atoms[sym] += ev_atoms
                    by_asset_usd[sym] += ev_usd
                    real_by_asset_atoms[sym] += ev_atoms
                    real_by_asset_usd[sym] += ev_usd
                    by_source_usd[SOURCE_BASE] += ev_usd
                if self.cfg.btc_payout_enabled:
                    btc_p = asset_usd_price("SBTC", prices)
                    for b in btc_state.get("batches") or []:
                        if b.get("status") not in ("sending", "sent", "confirmed"):
                            continue
                        if float(b.get("ts") or 0) < cutoff:
                            continue
                        b_usd = (
                            float(b["usd_value"])
                            if b.get("usd_value") is not None
                            else (int(b.get("total_sats") or 0) / COIN) * btc_p
                        )
                        btc_l1_real_usd += b_usd
                        by_source_usd[SOURCE_SEQDEX] += b_usd

            by_asset: dict[str, Any] = {}
            real_by_asset: dict[str, Any] = {}
            for sym, info in DEFAULT_ASSETS.items():
                by_asset[sym] = {
                    "asset_id": info["asset_id"],
                    "amount": round(by_asset_atoms[sym] / COIN, 8),
                    "usd": round(by_asset_usd[sym], 6),
                }
                real_by_asset[sym] = {
                    "asset_id": info["asset_id"],
                    "amount": round(real_by_asset_atoms[sym] / COIN, 8),
                    "usd": round(real_by_asset_usd[sym], 6),
                }

            real_usd = (
                by_source_usd[SOURCE_SEQDEX]
                + by_source_usd[SOURCE_LEVO_REAL]
                + by_source_usd[SOURCE_BASE]
            )
            sim_usd = by_source_usd[SOURCE_LEVO_SIM]
            return {
                "real_total_usd": round(real_usd, 6),
                "btc_l1_real_usd": round(btc_l1_real_usd, 6),
                "simulated_only_usd": round(sim_usd, 6),
                "simulated_total_usd": round(real_usd + sim_usd, 6),
                "by_source_usd": {
                    SOURCE_SEQDEX: round(by_source_usd[SOURCE_SEQDEX], 6),
                    SOURCE_LEVO_REAL: round(by_source_usd[SOURCE_LEVO_REAL], 6),
                    SOURCE_LEVO_SIM: round(sim_usd, 6),
                    SOURCE_BASE: round(by_source_usd[SOURCE_BASE], 6),
                },
                "by_asset": by_asset,
                "real_by_asset": real_by_asset,
            }

        def accrued_24h_stats() -> dict[str, Any]:
            cutoff = now - 86400
            real_sources = (SOURCE_SEQDEX, SOURCE_LEVO_REAL)
            by_source = {s: 0.0 for s in ACCRUAL_SOURCES}
            by_source[SOURCE_BASE] = 0.0
            by_asset_atoms = {sym: 0 for sym in DEFAULT_ASSETS}
            by_asset_usd = {sym: 0.0 for sym in DEFAULT_ASSETS}
            real_by_asset_atoms = {sym: 0 for sym in DEFAULT_ASSETS}
            real_by_asset_usd = {sym: 0.0 for sym in DEFAULT_ASSETS}
            btc_l1_real_usd = 0.0
            for ev in self.state.get("accrual_events") or []:
                if float(ev.get("ts") or 0) < cutoff:
                    continue
                s = ev.get("source")
                sym = ev.get("asset")
                ev_atoms = int(ev.get("atoms") or 0)
                ev_usd = float(ev.get("usd") or 0.0)
                if sym == "SBTC":
                    # Only include BTC-leg fees in real totals / APY when BTC L1 payout is enabled.
                    if not self.cfg.btc_payout_enabled:
                        continue
                    if s in by_source:
                        by_source[s] += ev_usd
                    by_asset_atoms[sym] += ev_atoms
                    by_asset_usd[sym] += ev_usd
                    if s in real_sources:
                        real_by_asset_atoms[sym] += ev_atoms
                        real_by_asset_usd[sym] += ev_usd
                        btc_l1_real_usd += ev_usd
                elif sym in DRIPPABLE_SEQUENTIA_ASSETS:
                    if s in by_source:
                        by_source[s] += ev_usd
                    by_asset_atoms[sym] += ev_atoms
                    by_asset_usd[sym] += ev_usd
                    if s in real_sources:
                        real_by_asset_atoms[sym] += ev_atoms
                        real_by_asset_usd[sym] += ev_usd
            for ev in self.state.get("base_fee_events") or []:
                if float(ev.get("ts") or 0) < cutoff:
                    continue
                sym = ev.get("asset")
                if sym not in DRIPPABLE_SEQUENTIA_ASSETS:
                    continue
                ev_atoms = int(ev.get("atoms") or 0)
                ev_usd = float(ev.get("usd") or 0.0)
                by_source[SOURCE_BASE] += ev_usd
                by_asset_atoms[sym] += ev_atoms
                by_asset_usd[sym] += ev_usd
                real_by_asset_atoms[sym] += ev_atoms
                real_by_asset_usd[sym] += ev_usd
            by_asset = {
                sym: {
                    "asset_id": DEFAULT_ASSETS[sym]["asset_id"],
                    "amount": round(by_asset_atoms[sym] / COIN, 8),
                    "usd": round(by_asset_usd[sym], 6),
                }
                for sym in DEFAULT_ASSETS
            }
            real_by_asset = {
                sym: {
                    "asset_id": DEFAULT_ASSETS[sym]["asset_id"],
                    "amount": round(real_by_asset_atoms[sym] / COIN, 8),
                    "usd": round(real_by_asset_usd[sym], 6),
                }
                for sym in DEFAULT_ASSETS
            }
            real_usd = by_source[SOURCE_SEQDEX] + by_source[SOURCE_LEVO_REAL] + by_source[SOURCE_BASE]
            sim_usd = by_source[SOURCE_LEVO_SIM]
            return {
                "real_total_usd": round(real_usd, 6),
                "btc_l1_real_usd": round(btc_l1_real_usd, 6),
                "simulated_only_usd": round(sim_usd, 6),
                "simulated_total_usd": round(real_usd + sim_usd, 6),
                "by_source_usd": {k: round(v, 6) for k, v in by_source.items()},
                "by_asset": by_asset,
                "real_by_asset": real_by_asset,
            }

        w24 = window_stats(86400)
        w7d = window_stats(7 * 86400)
        wall = window_stats(None)
        acc24 = accrued_24h_stats()

        def to_apy(period_usd: float, days: float) -> float:
            if staked_tvl_usd <= 0 or days <= 0:
                return 0.0
            return round((period_usd * (365.0 / days) / staked_tvl_usd) * 100.0, 4)

        pending_by_asset: dict[str, Any] = {}
        pending_total_usd = 0.0
        pending_real_total_usd = 0.0
        real_sources = (SOURCE_SEQDEX, SOURCE_LEVO_REAL)
        for sym in DRIPPABLE_SEQUENTIA_ASSETS:
            info = DEFAULT_ASSETS[sym]
            aid = info["asset_id"].lower()
            pmap = self.state["pending"][sym]
            patoms = sum(max(0, int(pmap.get(s, 0))) for s in ACCRUAL_SOURCES)
            real_patoms = sum(max(0, int(pmap.get(s, 0))) for s in real_sources)
            p = asset_usd_price(sym, prices)
            pusd = (patoms / COIN) * p
            real_pusd = (real_patoms / COIN) * p
            pending_total_usd += pusd
            pending_real_total_usd += real_pusd
            status = self._asset_status.get(sym)
            if not status:
                if aid not in whitelisted_ids:
                    status = "not_whitelisted"
                elif aid not in node_accepted:
                    status = "not_accepted_by_node"
                elif wallet_bals.get(sym, 0.0) <= DUST_CHANGE_ATOMS / COIN:
                    status = "awaiting_funding"
                else:
                    status = "active"
            pending_by_asset[sym] = {
                "asset_id": info["asset_id"],
                "amount": round(patoms / COIN, 8),
                "usd": round(pusd, 6),
                "real_atoms": real_patoms,
                "real_amount": round(real_patoms / COIN, 8),
                "real_usd": round(real_pusd, 6),
                "by_source_atoms": {s: int(pmap.get(s, 0)) for s in ACCRUAL_SOURCES},
                "wallet_balance": wallet_bals.get(sym, 0.0),
                "wallet_balance_usd": round(wallet_bals.get(sym, 0.0) * p, 2),
                "whitelisted": aid in whitelisted_ids,
                "node_fee_accepted": aid in node_accepted,
                "drip_status": status,
            }

        global_24h_usd, asset_24h_usd, asset_24h_atoms = self.rolling_24h_drip_totals(now)
        # Strip raw_hex from status output.
        recent_drips = [
            {k: v for k, v in d.items() if k != "raw_hex"}
            for d in reversed((self.state.get("drips") or [])[-MAX_RECENT_DRIPS:])
        ]
        recent_btc_batches = [
            {k: v for k, v in b.items() if k != "raw_hex"}
            for b in reversed((btc_state.get("batches") or [])[-10:])
        ]

        return {
            "generated_at": int(now),
            "started_at": int(self.state.get("started_at") or now),
            "mode": "multi-asset-block-fee-drip",
            "price_status": "ok" if self._last_price_error is None else f"error: {self._last_price_error}",
            "staking": {
                **staking,
                "tseq_price_usd": round(tseq_price, 6),
                "staked_tvl_usd": round(staked_tvl_usd, 2),
            },
            "real_apy_pct": {
                "distributed_24h": to_apy(w24["real_total_usd"], 1.0),
                "distributed_7d": to_apy(w7d["real_total_usd"], 7.0),
                "accrued_24h_run_rate": to_apy(acc24["real_total_usd"], 1.0),
                "breakdown_24h": {
                    SOURCE_SEQDEX: to_apy(acc24["by_source_usd"][SOURCE_SEQDEX], 1.0),
                    SOURCE_LEVO_REAL: to_apy(acc24["by_source_usd"][SOURCE_LEVO_REAL], 1.0),
                    SOURCE_BASE: to_apy(acc24["by_source_usd"][SOURCE_BASE], 1.0),
                },
            },
            "simulated_total_apy_pct": {
                "distributed_24h": to_apy(w24["simulated_total_usd"], 1.0),
                "distributed_7d": to_apy(w7d["simulated_total_usd"], 7.0),
                "accrued_24h_run_rate": to_apy(acc24["simulated_total_usd"], 1.0),
                "levo_simulated_component_24h": to_apy(acc24["by_source_usd"][SOURCE_LEVO_SIM], 1.0),
            },
            "distributed": {
                "24h": w24,
                "7d": w7d,
                "all_time": wall,
            },
            "accrued_24h": acc24,
            "pending": {
                "total_usd": round(pending_total_usd, 6),
                "real_total_usd": round(pending_real_total_usd, 6),
                "by_asset": pending_by_asset,
            },
            "btc_l1_payout": {
                "enabled": self.cfg.btc_payout_enabled,
                "wallet": self.cfg.btc_wallet,
                "pending_sats": int(btc_state.get("pending_sats") or 0),
                "unpayable_sats": int(btc_state.get("unpayable_sats") or 0),
                "rollover_recipients": len(btc_state.get("recipient_rollover_sats") or {}),
                "rollover_sats": sum(int(v) for v in (btc_state.get("recipient_rollover_sats") or {}).values()),
                "all_time_paid_sats": int(btc_state.get("all_time_paid_sats") or 0),
                "all_time_fee_sats": int(btc_state.get("all_time_fee_sats") or 0),
                "caps": {
                    "max_batch_sats": self.cfg.max_btc_batch_sats,
                    "max_day_sats": self.cfg.max_btc_day_sats,
                    "max_batch_fee_sats": self.cfg.max_btc_batch_fee_sats,
                    "min_recipient_sats": self.cfg.min_btc_payout_sats,
                    "used_24h_sats": self.btc_manager.rolling_24h_spend_sats(self.state, now),
                },
                "recent_batches": recent_btc_batches,
            },
            "caps": {
                "max_drip_per_tx_usd": self.cfg.max_drip_per_tx_usd,
                "max_daily_per_asset_usd": self.cfg.max_daily_per_asset_usd,
                "max_daily_global_usd": self.cfg.max_daily_global_usd,
                "native_tx_caps": {k: float(atoms_to_str(self.cfg.native_tx_caps[k])) for k in DRIPPABLE_SEQUENTIA_ASSETS},
                "native_day_caps": {k: float(atoms_to_str(self.cfg.native_day_caps[k])) for k in DRIPPABLE_SEQUENTIA_ASSETS},
                "used_24h_global_usd": round(global_24h_usd, 6),
                "used_24h_by_asset_usd": {k: round(asset_24h_usd[k], 6) for k in DRIPPABLE_SEQUENTIA_ASSETS},
                "used_24h_by_asset_native": {k: float(atoms_to_str(asset_24h_atoms[k])) for k in DRIPPABLE_SEQUENTIA_ASSETS},
            },
            "recent_drips": recent_drips,
        }

    def run_once(self, force_drip: bool = False, now: float | None = None) -> dict[str, Any]:
        now = time.time() if now is None else now
        saved_state = copy.deepcopy(self.state) if self.cfg.dry_run else None
        saved_seen_t = set(self._seen_trades) if self.cfg.dry_run else None
        saved_seen_l = set(self._seen_levo) if self.cfg.dry_run else None

        try:
            self._poll_seq += 1
            prices_valid = False
            prices: dict[str, float] = dict(self.state.get("last_good_prices") or {})
            try:
                raw_prices = self.price_loader(self.cfg.prices_url)
                prices, _updated = validate_prices(
                    raw_prices,
                    now=now,
                    max_age_seconds=self.cfg.price_max_age_seconds,
                    last_good=self.state.get("last_good_prices") or {},
                    max_jump_ratio=self.cfg.price_max_jump_ratio,
                    allow_jump=self.cfg.allow_price_jump,
                )
                self._last_price_error = None
                prices_valid = True
                if not self.cfg.dry_run:
                    for sym in DEFAULT_ASSETS:
                        p = asset_usd_price(sym, prices)
                        if p > 0:
                            for k in DEFAULT_ASSETS[sym]["price_keys"]:
                                self.state["last_good_prices"][k.upper()] = p
            except Exception as e:
                self._last_price_error = str(e)
                log.error("price validation failed; skipping drips this cycle: %s", e)

            whitelisted_ids = self.whitelist_loader(self.cfg.feewhitelist_path)

            if not self.cfg.dry_run:
                self.reconcile_drips(now=now)
                self.btc_manager.reconcile_batches(self.state, self.save_state)

            if prices_valid:
                self.ingest_seqdex_trades(whitelisted_ids, prices, now=now)
                self.ingest_levo_sales(whitelisted_ids, prices, now=now)
                if not self.cfg.dry_run:
                    self.save_state()
                self.execute_drips(whitelisted_ids, prices, now=now, force=force_drip)
                self.scan_base_tx_fees(prices)
                if not self.cfg.dry_run:
                    self.save_state()

            pools_payload: dict[str, Any] | None = None
            if self.cfg.btc_payout_enabled:
                pools_payload = self._fetch_pools_payload(include_delegators=True)
                if pools_payload:
                    self.btc_manager.execute_batch(
                        self.state,
                        pools_payload,
                        lambda: self.save_state(force=True),
                        now=now,
                        force=force_drip,
                    )

            status = self.build_status(whitelisted_ids, prices, pools_payload=pools_payload, now=now)
            public_economics = build_public_economics(status)
            if not self.cfg.dry_run:
                if self.cfg.status_path != self.cfg.economics_path:
                    atomic_write_json(self.cfg.status_path, status, mode=0o600)
                atomic_write_json(self.cfg.economics_path, public_economics, mode=0o644)
            return status
        finally:
            if self.cfg.dry_run and saved_state is not None:
                self.state = saved_state
                self._seen_trades = saved_seen_t or set()
                self._seen_levo = saved_seen_l or set()


def build_public_economics(status: dict[str, Any]) -> dict[str, Any]:
    """Build a strictly allowlisted public-safe economics payload from internal status.

    Excludes internal wallet names, UTXO outpoints, wallet balances, raw error
    messages, raw transaction hex, and non-public asset keys.
    """
    public_assets = DRIPPABLE_SEQUENTIA_ASSETS
    all_source_keys = (SOURCE_SEQDEX, SOURCE_LEVO_REAL, SOURCE_LEVO_SIM, SOURCE_BASE)

    def _sanitize_asset_map(raw_map: Any) -> dict[str, Any]:
        src = raw_map if isinstance(raw_map, dict) else {}
        out: dict[str, Any] = {}
        for sym in public_assets:
            entry = src.get(sym)
            if not isinstance(entry, dict):
                continue
            out[sym] = {
                "asset_id": str(entry.get("asset_id") or DEFAULT_ASSETS[sym]["asset_id"]),
                "amount": float(entry.get("amount") or 0.0),
                "usd": float(entry.get("usd") or 0.0),
            }
        return out

    def _sanitize_window(raw_win: Any) -> dict[str, Any]:
        w = raw_win if isinstance(raw_win, dict) else {}
        src_usd = w.get("by_source_usd") if isinstance(w.get("by_source_usd"), dict) else {}
        return {
            "real_total_usd": float(w.get("real_total_usd") or 0.0),
            "btc_l1_real_usd": float(w.get("btc_l1_real_usd") or 0.0),
            "simulated_only_usd": float(w.get("simulated_only_usd") or 0.0),
            "simulated_total_usd": float(w.get("simulated_total_usd") or 0.0),
            "by_source_usd": {k: float(src_usd.get(k) or 0.0) for k in all_source_keys},
            "by_asset": _sanitize_asset_map(w.get("by_asset")),
            "real_by_asset": _sanitize_asset_map(w.get("real_by_asset")),
        }

    stk = status.get("staking") if isinstance(status.get("staking"), dict) else {}
    real_apy = status.get("real_apy_pct") if isinstance(status.get("real_apy_pct"), dict) else {}
    brk = real_apy.get("breakdown_24h") if isinstance(real_apy.get("breakdown_24h"), dict) else {}
    sim_apy = status.get("simulated_total_apy_pct") if isinstance(status.get("simulated_total_apy_pct"), dict) else {}
    dist = status.get("distributed") if isinstance(status.get("distributed"), dict) else {}
    pend = status.get("pending") if isinstance(status.get("pending"), dict) else {}
    pend_assets_in = pend.get("by_asset") if isinstance(pend.get("by_asset"), dict) else {}

    pending_by_asset: dict[str, Any] = {}
    for sym in public_assets:
        entry = pend_assets_in.get(sym)
        if not isinstance(entry, dict):
            continue
        pending_by_asset[sym] = {
            "asset_id": str(entry.get("asset_id") or DEFAULT_ASSETS[sym]["asset_id"]),
            "amount": float(entry.get("amount") or 0.0),
            "usd": float(entry.get("usd") or 0.0),
            "real_atoms": int(entry.get("real_atoms") or 0),
            "real_amount": float(entry.get("real_amount") or 0.0),
            "real_usd": float(entry.get("real_usd") or 0.0),
            "whitelisted": bool(entry.get("whitelisted")),
            "node_fee_accepted": bool(entry.get("node_fee_accepted")),
            "drip_status": str(entry.get("drip_status") or "unknown"),
        }

    recent_drips: list[dict[str, Any]] = []
    for d in status.get("recent_drips") or []:
        if not isinstance(d, dict):
            continue
        sym = str(d.get("asset") or "")
        if sym not in public_assets:
            continue
        d_sources = d.get("sources") if isinstance(d.get("sources"), dict) else {}
        safe_sources = {k: float(v) for k, v in d_sources.items() if k in ACCRUAL_SOURCES}
        usd_val = float(d.get("usd_value") or 0.0)
        recent_drips.append({
            "ts": d.get("ts"),
            "txid": d.get("txid"),
            "status": d.get("status"),
            "confirmed": bool(d.get("confirmed") or d.get("status") == "confirmed"),
            "asset": sym,
            "atoms": int(d.get("atoms") or 0),
            "amount": float(d.get("amount") or 0.0),
            "usd_value": usd_val,
            "usd": usd_val,
            "blockheight": d.get("blockheight"),
            "sources": safe_sources,
            "simulated": float(safe_sources.get(SOURCE_LEVO_SIM) or 0.0) > 0.0,
        })

    btc_in = status.get("btc_l1_payout") if isinstance(status.get("btc_l1_payout"), dict) else {}
    btc_caps = btc_in.get("caps") if isinstance(btc_in.get("caps"), dict) else {}
    recent_batches: list[dict[str, Any]] = []
    for b in btc_in.get("recent_batches") or []:
        if not isinstance(b, dict):
            continue
        recent_batches.append({
            "ts": b.get("ts"),
            "txid": b.get("txid"),
            "status": b.get("status"),
            "total_sats": int(b.get("total_sats") or 0),
            "fee_sats": int(b.get("fee_sats") or 0),
            "recipient_count": int(b.get("recipient_count") or 0),
            "blockheight": b.get("blockheight"),
        })

    caps_in = status.get("caps") if isinstance(status.get("caps"), dict) else {}

    def _filter_asset_nums(raw_map: Any) -> dict[str, float]:
        src = raw_map if isinstance(raw_map, dict) else {}
        return {sym: float(src[sym]) for sym in public_assets if sym in src}

    return {
        "generated_at": int(status.get("generated_at") or 0),
        "started_at": int(status.get("started_at") or 0),
        "mode": str(status.get("mode") or "multi-asset-block-fee-drip"),
        "price_status": "ok" if status.get("price_status") == "ok" else "degraded",
        "staking": {
            "height": int(stk.get("height") or 0),
            "total_staked_tseq": float(stk.get("total_staked_tseq") or 0.0),
            "declared_pools": int(stk.get("declared_pools") or 0),
            "stakers": int(stk.get("stakers") or 0),
            "tseq_price_usd": float(stk.get("tseq_price_usd") or 0.0),
            "staked_tvl_usd": float(stk.get("staked_tvl_usd") or 0.0),
        },
        "real_apy_pct": {
            "distributed_24h": float(real_apy.get("distributed_24h") or 0.0),
            "distributed_7d": float(real_apy.get("distributed_7d") or 0.0),
            "accrued_24h_run_rate": float(real_apy.get("accrued_24h_run_rate") or 0.0),
            "breakdown_24h": {
                SOURCE_SEQDEX: float(brk.get(SOURCE_SEQDEX) or 0.0),
                SOURCE_LEVO_REAL: float(brk.get(SOURCE_LEVO_REAL) or 0.0),
                SOURCE_BASE: float(brk.get(SOURCE_BASE) or 0.0),
            },
        },
        "simulated_total_apy_pct": {
            "distributed_24h": float(sim_apy.get("distributed_24h") or 0.0),
            "distributed_7d": float(sim_apy.get("distributed_7d") or 0.0),
            "accrued_24h_run_rate": float(sim_apy.get("accrued_24h_run_rate") or 0.0),
            "levo_simulated_component_24h": float(sim_apy.get("levo_simulated_component_24h") or 0.0),
        },
        "distributed": {
            "24h": _sanitize_window(dist.get("24h")),
            "7d": _sanitize_window(dist.get("7d")),
            "all_time": _sanitize_window(dist.get("all_time")),
        },
        "accrued_24h": _sanitize_window(status.get("accrued_24h")),
        "pending": {
            "total_usd": float(pend.get("total_usd") or 0.0),
            "real_total_usd": float(pend.get("real_total_usd") or 0.0),
            "by_asset": pending_by_asset,
        },
        "btc_l1_payout": {
            "enabled": bool(btc_in.get("enabled")),
            "pending_sats": int(btc_in.get("pending_sats") or 0),
            "unpayable_sats": int(btc_in.get("unpayable_sats") or 0),
            "rollover_recipients": int(btc_in.get("rollover_recipients") or 0),
            "rollover_sats": int(btc_in.get("rollover_sats") or 0),
            "all_time_paid_sats": int(btc_in.get("all_time_paid_sats") or 0),
            "all_time_fee_sats": int(btc_in.get("all_time_fee_sats") or 0),
            "caps": {
                "max_batch_sats": int(btc_caps.get("max_batch_sats") or 0),
                "max_day_sats": int(btc_caps.get("max_day_sats") or 0),
                "max_batch_fee_sats": int(btc_caps.get("max_batch_fee_sats") or 0),
                "min_recipient_sats": int(btc_caps.get("min_recipient_sats") or 0),
                "used_24h_sats": int(btc_caps.get("used_24h_sats") or 0),
            },
            "recent_batches": recent_batches,
        },
        "caps": {
            "max_drip_per_tx_usd": float(caps_in.get("max_drip_per_tx_usd") or 0.0),
            "max_daily_per_asset_usd": float(caps_in.get("max_daily_per_asset_usd") or 0.0),
            "max_daily_global_usd": float(caps_in.get("max_daily_global_usd") or 0.0),
            "native_tx_caps": _filter_asset_nums(caps_in.get("native_tx_caps")),
            "native_day_caps": _filter_asset_nums(caps_in.get("native_day_caps")),
            "used_24h_global_usd": float(caps_in.get("used_24h_global_usd") or 0.0),
            "used_24h_by_asset_usd": _filter_asset_nums(caps_in.get("used_24h_by_asset_usd")),
            "used_24h_by_asset_native": _filter_asset_nums(caps_in.get("used_24h_by_asset_native")),
        },
        "recent_drips": recent_drips,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Sequentia multi-asset staker fee distributor")
    parser.add_argument("--once", action="store_true", help="Run a single poll/drip cycle and exit")
    parser.add_argument(
        "--force-drip",
        action="store_true",
        help="Ignore Sequentia drip and BTC batch interval timers on this run (for manual --once runs)",
    )
    parser.add_argument("--dry-run", action="store_true", help="Read-only dry run (no broadcasts or disk writes)")
    args = parser.parse_args(argv)

    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    try:
        cfg = Config()
    except ConfigError as e:
        log.error("invalid configuration: %s", e)
        return BAD_STATE_EXIT
    if args.dry_run:
        cfg.dry_run = True

    def _run() -> int:
        try:
            dist = FeeDistributor(cfg)
        except StateCorruptionError as e:
            log.error("%s", e)
            return BAD_STATE_EXIT

        stopping = False

        def _stop(_signum, _frame):
            nonlocal stopping
            stopping = True

        signal.signal(signal.SIGTERM, _stop)
        signal.signal(signal.SIGINT, _stop)

        if args.once or cfg.dry_run:
            status = dist.run_once(force_drip=args.force_drip)
            if cfg.dry_run:
                print(json.dumps(status, indent=2))
            return 0

        log.info("starting seq-fee-distributor (wallet=%s, drip_interval=%ds, poll=%ds, levo_sim=%s, btc_l1=%s)",
                 cfg.wallet, cfg.drip_interval, cfg.poll_interval, cfg.levo_sim_enabled, cfg.btc_payout_enabled)
        # Always honor persisted last_drip_at / last_batch_at across restarts
        # so crash-loops cannot bypass drip or payout intervals.
        while not stopping:
            try:
                dist.run_once(force_drip=False)
            except Exception as e:
                log.exception("cycle failed: %s", e)
            for _ in range(cfg.poll_interval):
                if stopping:
                    break
                time.sleep(1)
        log.info("seq-fee-distributor stopped cleanly")
        return 0

    if cfg.dry_run:
        return _run()
    try:
        with exclusive_lock(cfg.lock_path):
            return _run()
    except RuntimeError as e:
        log.error("%s", e)
        return 1


if __name__ == "__main__":
    sys.exit(main())
