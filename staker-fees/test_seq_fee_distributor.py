#!/usr/bin/env python3
"""Unit tests for the multi-asset staker fee distributor and native BTC payout module."""

import json
import sys
import tempfile
import time
import unittest
from decimal import Decimal
from pathlib import Path

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

import btc_payout as BP  # noqa: E402
import seq_fee_distributor as D  # noqa: E402


def make_prices_payload(now: float | None = None, overrides: dict | None = None) -> dict:
    now = time.time() if now is None else now
    base = {
        "USDX": {"price": Decimal("1.0")},
        "EURX": {"price": Decimal("1.068")},
        "GOLD": {"price": Decimal("3623.8")},
        "SILVR": {"price": Decimal("41.89")},
        "OILX": {"price": Decimal("81.17")},
        "SEQ": {"price": Decimal("0.1753")},
        "TSEQ": {"price": Decimal("0.1753")},
        "SBTC": {"price": Decimal("47134.51")},
        "TBTC": {"price": Decimal("47134.51")},
        "USDC": {"price": Decimal("1.0")},
        "USDC.E": {"price": Decimal("1.0")},
        "EURC": {"price": Decimal("1.068")},
        "EURC.E": {"price": Decimal("1.068")},
        "_meta": {"updated": now, "quote_currency": "USD"},
    }
    if overrides:
        for k, v in overrides.items():
            if k == "_meta":
                base["_meta"] = v
            else:
                base[k] = {"price": Decimal(str(v))}
    return base


ALL_WHITELIST = {info["asset_id"] for info in D.DEFAULT_ASSETS.values()}


class StubRPC:
    def __init__(
        self,
        utxos=None,
        accepted_assets=None,
        network_weight=785_523_730_779_724,
        raw_txs=None,
        blocks=None,
        ismine=True,
        iswatchonly=False,
        on_send=None,
        mempool_txids=None,
        wallet_txs=None,
        spent_outpoints=None,
    ):
        self.utxos = list(utxos or [])
        self.accepted = dict(accepted_assets) if isinstance(accepted_assets, dict) else {
            sym: {"rate": 100_000_000}
            for sym in (accepted_assets or ["USDX", "EURX", "GOLD", "SILVR", "OILX", "tSEQ"])
        }
        self.network_weight = network_weight
        self.raw_txs = dict(raw_txs or {})
        self.blocks = dict(blocks or {})
        self.ismine = ismine
        self.iswatchonly = iswatchonly
        self.on_send = on_send
        self.mempool_txids = set(mempool_txids or [])
        self.wallet_txs = dict(wallet_txs or {})
        self.spent_outpoints = set(spent_outpoints or [])
        self.locked_outpoints = set()
        self.sent_txs = []
        self.gettxout_calls = []
        self.getrawtx_calls = []
        self.labels = {sym: info["asset_id"] for sym, info in D.DEFAULT_ASSETS.items()}
        self._tx_counter = 0

    def call(self, method, params=None, wallet=None):
        params = params if params is not None else []
        if method == "dumpassetlabels":
            return dict(self.labels)
        if method == "getfeeacceptancepolicy":
            return dict(self.accepted)
        if method == "listunspent":
            return [
                u for u in self.utxos
                if (u["txid"], int(u["vout"])) not in self.locked_outpoints
            ]
        if method == "lockunspent":
            unlock, outs = params[0], params[1]
            for o in outs:
                key = (o["txid"], int(o["vout"]))
                if unlock:
                    self.locked_outpoints.discard(key)
                else:
                    self.locked_outpoints.add(key)
            return True
        if method == "gettxout":
            self.gettxout_calls.append(tuple(params))
            key = (params[0], int(params[1]))
            if key in self.spent_outpoints:
                return None
            return {"value": Decimal("100.0"), "confirmations": 5}
        if method == "getbalances":
            totals = {}
            for u in self.utxos:
                totals[u["asset"]] = totals.get(u["asset"], Decimal("0")) + Decimal(str(u["amount"]))
            return {"mine": {"trusted": totals, "untrusted_pending": {}}}
        if method == "getaddressesbylabel":
            return {"tb1qstubdripaddress": {"purpose": "receive"}}
        if method == "getnewaddress":
            return "tb1qstubdripaddress"
        if method == "getaddressinfo":
            return {
                "address": params[0],
                "unconfidential": params[0],
                "ismine": self.ismine,
                "iswatchonly": self.iswatchonly,
            }
        if method == "createrawtransaction":
            self._tx_counter += 1
            return json.dumps({
                "txid": f"{self._tx_counter:064x}",
                "inputs": params[0],
                "outputs": params[1],
            })
        if method == "signrawtransactionwithwallet":
            return {"hex": params[0], "complete": True}
        if method == "decoderawtransaction":
            return json.loads(params[0])
        if method == "testmempoolaccept":
            return [{"allowed": True}]
        if method == "sendrawtransaction":
            decoded = json.loads(params[0])
            txid = decoded["txid"]
            if self.on_send:
                self.on_send(txid, decoded, params[1])
            self.sent_txs.append((txid, decoded, params[1]))
            self.mempool_txids.add(txid)
            self.wallet_txs[txid] = {"confirmations": 0}
            return txid
        if method == "getmempoolentry":
            txid = params[0]
            if txid in self.mempool_txids:
                return {"vsize": 191}
            raise D.RPCError("getmempoolentry", "Transaction not in mempool", code=-5)
        if method == "gettransaction":
            txid = params[0]
            if txid in self.wallet_txs:
                return dict(self.wallet_txs[txid])
            raise D.RPCError("gettransaction", "Invalid or non-wallet transaction id", code=-5)
        if method == "getrawtransaction":
            txid = params[0]
            self.getrawtx_calls.append(txid)
            if txid in self.raw_txs:
                return dict(self.raw_txs[txid])
            raise D.RPCError("getrawtransaction", "No such mempool or blockchain transaction", code=-5)
        if method == "listpools":
            return {
                "height": 267000,
                "network_weight": self.network_weight,
                "declared_pools": 2,
                "stakers": 31,
                "pools": [],
            }
        if method == "getblockcount":
            return max(self.blocks.keys()) if self.blocks else 267000
        if method == "getblockhash":
            return f"{int(params[0]):064x}"
        if method == "getblock":
            h = int(params[0], 16)
            if h in self.blocks:
                return self.blocks[h]
            return {"time": time.time(), "tx": [{"vout": []}]}
        raise RuntimeError(f"unexpected RPC {method}")


class StubBtcRPC:
    def __init__(
        self,
        walletname="staker-fee-btc",
        balance_btc="0.5",
        fee_btc="0.00010000",
        est_feerate="0.00040000",
        ismine=True,
        iswatchonly=False,
        on_send=None,
        spent_outpoints=None,
    ):
        self.walletname = walletname
        self.balance_btc = Decimal(str(balance_btc))
        self.fee_btc = Decimal(str(fee_btc))
        self.est_feerate = Decimal(str(est_feerate)) if est_feerate is not None else None
        self.ismine = ismine
        self.iswatchonly = iswatchonly
        self.on_send = on_send
        self.spent_outpoints = set(spent_outpoints or [])
        self.locked_outpoints = set()
        self.last_fund_opts = None
        self.gettxout_calls = []
        self.change_addr_calls = 0
        self.sent_txs = []
        self.mempool = set()
        self.wallet_txs = {}
        self._counter = 0

    def call(self, method, params=None, wallet=None):
        params = params or []
        if method == "getwalletinfo":
            return {"walletname": self.walletname}
        if method == "listunspent":
            minconf = int(params[0]) if params else 1
            if minconf > 1:
                return []
            key = ("c" * 64, 0)
            if key in self.locked_outpoints:
                return []
            return [{"txid": key[0], "vout": key[1], "amount": self.balance_btc, "confirmations": 6, "spendable": True}]
        if method == "lockunspent":
            unlock, outs = params[0], params[1]
            for o in outs:
                key = (o["txid"], int(o["vout"]))
                if unlock:
                    self.locked_outpoints.discard(key)
                else:
                    self.locked_outpoints.add(key)
            return True
        if method == "gettxout":
            self.gettxout_calls.append(tuple(params))
            key = (params[0], int(params[1]))
            if key in self.spent_outpoints:
                return None
            return {"value": self.balance_btc, "confirmations": 6}
        if method == "estimatesmartfee":
            return {"feerate": self.est_feerate} if self.est_feerate is not None else {}
        if method == "getrawchangeaddress":
            self.change_addr_calls += 1
            return f"tb1qbtcchangeaddr{self.change_addr_calls:025d}"
        if method == "getaddressinfo":
            return {"address": params[0], "ismine": self.ismine, "iswatchonly": self.iswatchonly}
        if method == "createrawtransaction":
            self._counter += 1
            return json.dumps({
                "txid": f"b{self._counter:063x}",
                "vin": [{"txid": "c" * 64, "vout": 0}],
                "outputs": params[1],
            })
        if method == "fundrawtransaction":
            self.last_fund_opts = dict(params[1]) if len(params) > 1 else {}
            return {"hex": params[0], "fee": self.fee_btc}
        if method == "signrawtransactionwithwallet":
            return {"hex": params[0], "complete": True}
        if method == "decoderawtransaction":
            return json.loads(params[0])
        if method == "testmempoolaccept":
            return [{"allowed": True}]
        if method == "sendrawtransaction":
            dec = json.loads(params[0])
            txid = dec["txid"]
            if self.on_send:
                self.on_send(txid, dec)
            self.sent_txs.append((txid, dec))
            self.mempool.add(txid)
            self.wallet_txs[txid] = {"confirmations": 0}
            return txid
        if method == "getmempoolentry":
            if params[0] in self.mempool:
                return {"vsize": 250}
            raise D.RPCError("getmempoolentry", "Transaction not in mempool", code=-5)
        if method == "gettransaction":
            if params[0] in self.wallet_txs:
                return dict(self.wallet_txs[params[0]])
            raise D.RPCError("gettransaction", "Invalid or non-wallet transaction id", code=-5)
        raise RuntimeError(f"unexpected BTC RPC {method}")


class FeeDistributorTests(unittest.TestCase):
    def _base_cfg(self, root: Path, extra: dict | None = None) -> D.Config:
        env = {
            "SEQ_FEE_NODE_CONF": str(root / "none.conf"),
            "BTC_RPC_CONF": str(root / "btc-none.conf"),
            "SEQ_FEE_WALLET": "staker-fee-drip",
            "SEQ_FEE_TRADES_PATH": str(root / "trades.jsonl"),
            "SEQ_FEE_LEVO_STATE": str(root / "levo.json"),
            "SEQ_FEE_STATE_DIR": str(root / "state"),
            "SEQ_FEE_DRIP_SECONDS": "10",
            "BTC_PAYOUT_ENABLED": "false",
        }
        if extra:
            env.update(extra)
        return D.Config(env)

    # --- Crypto & address reference vectors (RIPEMD-160 + BIP-173 P2WPKH) ---

    def test_ripemd160_and_bip173_known_answer_vectors(self):
        # Standard RIPEMD-160 reference test vectors.
        self.assertEqual(BP.ripemd160(b"").hex(), "9c1185a5c5e9fc54612808977ee8f548b2258d31")
        self.assertEqual(BP.ripemd160(b"abc").hex(), "8eb208f7e05d987a9b044a8e98c6b087f15a0bfc")
        self.assertEqual(
            BP.ripemd160(b"abcdefghijklmnopqrstuvwxyz").hex(),
            "f71c27109c692c1b56bbdceb5b9d2865b3708dbc",
        )
        # BIP-173 P2WPKH reference vectors (mainnet & testnet).
        prog = bytes.fromhex("751e76e8199196d454941c45d1b3a323f1433bd6")
        self.assertEqual(
            BP.encode_p2wpkh_address("bc", prog),
            "bc1qw508d6qejxtdg4y5r3zarvary0c5xw7kv8f3t4",
        )
        self.assertEqual(
            BP.script_pubkey_to_btc_address("0014" + prog.hex(), hrp="tb"),
            "tb1qw508d6qejxtdg4y5r3zarvary0c5xw7kxpjzsx",
        )
        # Generator point G compressed pubkey hashes to the BIP-173 test witness program!
        gen_pub = "0279be667ef9dcbbac55a06295ce870b07029bfcdb2dce28d959f2815b16f81798"
        self.assertEqual(
            BP.compressed_pubkey_to_btc_address(gen_pub, hrp="tb"),
            "tb1qw508d6qejxtdg4y5r3zarvary0c5xw7kxpjzsx",
        )

    def test_p2tr_and_non_p2wpkh_scripts_rejected_for_btc_l1(self):
        # Sequentia uses TapTweak/elements; P2TR outputs MUST be rejected for Bitcoin L1.
        self.assertIsNone(BP.script_pubkey_to_btc_address("5120" + "22" * 32, hrp="tb"))
        self.assertIsNone(BP.script_pubkey_to_btc_address("0020" + "11" * 32, hrp="tb"))
        self.assertIsNone(BP.script_pubkey_to_btc_address("6a04deadbeef", hrp="tb"))
        self.assertIsNotNone(BP.script_pubkey_to_btc_address("0014" + "11" * 20, hrp="tb"))

    # --- Single-channel BTC-leg routing (no SBTC double-accrual) ---

    def test_btc_leg_trades_never_double_accrue_as_sbtc_and_respect_btc_flag(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            now = time.time()
            ts_iso = time.strftime("%Y-%m-%dT%H:%M:%S+00:00", time.gmtime(now - 5))
            usdx = D.DEFAULT_ASSETS["USDX"]["asset_id"]
            (root / "trades.jsonl").write_text(json.dumps({
                "id": "btc1", "pk": f"{usdx}/BTC", "ts": ts_iso,
                "size": 4713 * D.COIN, "quote": 10_000_000, "rail": "btc-gateway",
            }) + "\n", encoding="utf-8")

            # When BTC_PAYOUT_ENABLED=false: metrics record SBTC accrual, ZERO Sequentia
            # pending SBTC, and ZERO unpaid backlog in btc_payout.pending_sats.
            cfg_off = self._base_cfg(root, {"BTC_PAYOUT_ENABLED": "false"})
            dist_off = D.FeeDistributor(
                cfg_off, rpc=StubRPC(),
                price_loader=lambda _u: make_prices_payload(now),
                whitelist_loader=lambda _p: set(ALL_WHITELIST),
            )
            dist_off.run_once(force_drip=True, now=now)
            self.assertNotIn("SBTC", dist_off.state["pending"])
            self.assertEqual(dist_off.state["btc_payout"]["pending_sats"], 0)
            self.assertEqual(dist_off.state["all_time_accrued_atoms"]["SBTC"][D.SOURCE_SEQDEX], 5_000)

            # When BTC_PAYOUT_ENABLED=true: credits btc_payout.pending_sats ONLY, still never Sequentia pending.
            cfg_on = self._base_cfg(root, {
                "SEQ_FEE_STATE_DIR": str(root / "state-on"),
                "BTC_PAYOUT_ENABLED": "true",
                "BTC_FEE_WALLET": "staker-fee-btc",
            })
            dist_on = D.FeeDistributor(
                cfg_on, rpc=StubRPC(), btc_rpc=StubBtcRPC(),
                price_loader=lambda _u: make_prices_payload(now),
                whitelist_loader=lambda _p: set(ALL_WHITELIST),
            )
            dist_on.run_once(force_drip=False, now=now)
            self.assertNotIn("SBTC", dist_on.state["pending"])
            self.assertEqual(dist_on.state["btc_payout"]["pending_sats"], 5_000)

    # --- Price freshness, jump bounds, native unit caps, simulated Levo default ---

    def test_price_freshness_jump_bounds_and_native_caps(self):
        now = 1_800_000_000.0
        with self.assertRaises(D.PriceValidationError):
            D.validate_prices(make_prices_payload(now - 601), now=now, max_age_seconds=600)
        no_meta = make_prices_payload(now)
        del no_meta["_meta"]
        with self.assertRaises(D.PriceValidationError):
            D.validate_prices(no_meta, now=now, max_age_seconds=600)

        good, _ = D.validate_prices(make_prices_payload(now), now=now, max_age_seconds=600)
        jumped = make_prices_payload(now, overrides={"GOLD": "100.0", "OILX": "500.0"})
        filtered, _ = D.validate_prices(jumped, now=now, max_age_seconds=600, last_good=good, max_jump_ratio=2.0)
        self.assertNotIn("GOLD", filtered)
        self.assertNotIn("OILX", filtered)

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            # Simulated Levo is OFF by default.
            self.assertFalse(self._base_cfg(root).levo_sim_enabled)

            ts_iso = time.strftime("%Y-%m-%dT%H:%M:%S+00:00", time.gmtime(now - 5))
            usdx = D.DEFAULT_ASSETS["USDX"]["asset_id"]
            gold = D.DEFAULT_ASSETS["GOLD"]["asset_id"]
            (root / "trades.jsonl").write_text(json.dumps({
                "id": "g1", "pk": f"{usdx}/{gold}", "ts": ts_iso,
                "size": 360_000 * D.COIN, "quote": 100 * D.COIN,
            }) + "\n", encoding="utf-8")
            rpc = StubRPC(
                utxos=[
                    {"txid": "a1" * 32, "vout": 0, "asset": gold, "amount": Decimal("5.0"), "confirmations": 5},
                    {"txid": "a2" * 32, "vout": 0, "asset": gold, "amount": Decimal("5.0"), "confirmations": 5},
                ],
                accepted_assets=["GOLD"],
            )
            cfg = self._base_cfg(root, {
                "SEQ_FEE_MAX_DRIP_PER_TX_USD": "5000.0",
                "SEQ_FEE_MAX_DAILY_PER_ASSET_USD": "5000.0",
                "SEQ_FEE_MAX_DAILY_GLOBAL_USD": "5000.0",
                "SEQ_FEE_NATIVE_TX_CAPS": json.dumps({"GOLD": "0.02"}),
                "SEQ_FEE_NATIVE_DAY_CAPS": json.dumps({"GOLD": "0.03"}),
            })
            dist = D.FeeDistributor(
                cfg, rpc=rpc,
                price_loader=lambda _u: make_prices_payload(now),
                whitelist_loader=lambda _p: set(ALL_WHITELIST),
            )
            dist.run_once(force_drip=True, now=now)
            dist.run_once(force_drip=True, now=now + 1)
            dist.run_once(force_drip=True, now=now + 2)
            self.assertEqual([d["atoms"] for d in dist.state["drips"]],
                             [int(Decimal("0.02") * D.COIN), int(Decimal("0.01") * D.COIN)])

    def test_simulated_levo_not_dripped_on_same_price_poll(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            now = time.time()
            usdx = D.DEFAULT_ASSETS["USDX"]["asset_id"]
            rpc = StubRPC(
                utxos=[{"txid": "a1" * 32, "vout": 0, "asset": usdx, "amount": Decimal("500.0"), "confirmations": 5}],
                accepted_assets=["USDX"],
            )
            cfg = self._base_cfg(root, {
                "SEQ_FEE_LEVO_SIM_ENABLED": "true",
                "SEQ_FEE_LEVO_SIM_RAISE_USD": "250.0",
                "SEQ_FEE_LEVO_SIM_ASSETS": "USDX",
            })
            dist = D.FeeDistributor(
                cfg, rpc=rpc,
                price_loader=lambda _u: make_prices_payload(now),
                whitelist_loader=lambda _p: set(ALL_WHITELIST),
            )
            dist.run_once(force_drip=True, now=now)
            self.assertEqual(len(rpc.sent_txs), 0)
            dist.run_once(force_drip=True, now=now + 5)
            self.assertEqual(len(rpc.sent_txs), 1)
            self.assertEqual(dist.state["drips"][0]["atoms"], 10 * D.COIN)

    # --- Timeout keeps sending, locks UTXOs, rebroadcasts identical raw_hex ---

    def test_timeout_keeps_sending_locks_inputs_and_rebroadcasts_same_hex(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            now = time.time()
            ts_iso = time.strftime("%Y-%m-%dT%H:%M:%S+00:00", time.gmtime(now - 5))
            usdx = D.DEFAULT_ASSETS["USDX"]["asset_id"]
            (root / "trades.jsonl").write_text(json.dumps({
                "id": "s1", "pk": f"{usdx}/{usdx}", "ts": ts_iso,
                "size": 20_000 * D.COIN, "quote": 20_000 * D.COIN,
            }) + "\n", encoding="utf-8")

            attempts = {"n": 0}
            seen_txids = []

            def on_send_flaky(txid, _dec, _maxfr):
                attempts["n"] += 1
                seen_txids.append(txid)
                if attempts["n"] == 1:
                    disk = json.loads((root / "state" / "state.json").read_text())
                    self.assertEqual(disk["drips"][-1]["status"], "sending")
                    self.assertIn("raw_hex", disk["drips"][-1])
                    raise TimeoutError("RPC read timeout")

            rpc = StubRPC(
                utxos=[{"txid": "a1" * 32, "vout": 0, "asset": usdx, "amount": Decimal("500.0"), "confirmations": 5}],
                accepted_assets=["USDX"],
                on_send=on_send_flaky,
            )
            cfg = self._base_cfg(root)
            dist = D.FeeDistributor(
                cfg, rpc=rpc,
                price_loader=lambda _u: make_prices_payload(now),
                whitelist_loader=lambda _p: set(ALL_WHITELIST),
            )
            # First run: timeout leaves status="sending", UTXO locked, pending NOT refunded.
            dist.run_once(force_drip=True, now=now)
            self.assertEqual(dist.state["drips"][0]["status"], "sending")
            self.assertEqual(dist.state["pending"]["USDX"][D.SOURCE_SEQDEX], 0)
            self.assertIn(("a1" * 32, 0), rpc.locked_outpoints)

            # Second run: rebroadcasts the EXACT SAME raw_hex / txid (no double-drip!).
            dist.run_once(force_drip=True, now=now + 20)
            self.assertEqual(len(seen_txids), 2)
            self.assertEqual(seen_txids[0], seen_txids[1])
            self.assertEqual(dist.state["drips"][0]["status"], "sent")
            self.assertEqual(len(dist.state["drips"]), 1)

            # A sent tx with confirmations==0 out of mempool after >1h is NOT prematurely refunded!
            rpc.mempool_txids.clear()
            dist.reconcile_drips(now=now + 7200)
            self.assertEqual(dist.state["drips"][0]["status"], "sent")

            # Only when conflicted (confirmations < 0) is it marked dropped & refunded.
            rpc.wallet_txs[seen_txids[0]] = {"confirmations": -1}
            dist.reconcile_drips(now=now + 7260)
            self.assertEqual(dist.state["drips"][0]["status"], "dropped")
            self.assertEqual(dist.state["pending"]["USDX"][D.SOURCE_SEQDEX], 10 * D.COIN)

    def test_explicit_consensus_rejection_refunds_and_unlocks(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            now = time.time()
            ts_iso = time.strftime("%Y-%m-%dT%H:%M:%S+00:00", time.gmtime(now - 5))
            usdx = D.DEFAULT_ASSETS["USDX"]["asset_id"]
            (root / "trades.jsonl").write_text(json.dumps({
                "id": "r1", "pk": f"{usdx}/{usdx}", "ts": ts_iso,
                "size": 20_000 * D.COIN, "quote": 20_000 * D.COIN,
            }) + "\n", encoding="utf-8")

            def on_send_reject(_txid, _dec, _maxfr):
                raise D.RPCError("sendrawtransaction", "script failed", code=-26)

            rpc = StubRPC(
                utxos=[{"txid": "a1" * 32, "vout": 0, "asset": usdx, "amount": Decimal("500.0"), "confirmations": 5}],
                accepted_assets=["USDX"],
                on_send=on_send_reject,
            )
            dist = D.FeeDistributor(
                self._base_cfg(root), rpc=rpc,
                price_loader=lambda _u: make_prices_payload(now),
                whitelist_loader=lambda _p: set(ALL_WHITELIST),
            )
            dist.run_once(force_drip=True, now=now)
            self.assertEqual(dist.state["drips"][0]["status"], "failed")
            self.assertEqual(dist.state["pending"]["USDX"][D.SOURCE_SEQDEX], 10 * D.COIN)
            self.assertEqual(len(rpc.locked_outpoints), 0)

    # --- State corruption, NaN rejection, replay protection, conf sections ---

    def test_corrupt_or_non_finite_state_fails_closed(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "state").mkdir(parents=True)
            (root / "state" / "state.json").write_text("{corrupt", encoding="utf-8")
            with self.assertRaises(D.StateCorruptionError):
                D.FeeDistributor(self._base_cfg(root), rpc=StubRPC())

            (root / "state" / "state.json").write_text('{"last_drip_at": NaN}', encoding="utf-8")
            with self.assertRaises(D.StateCorruptionError):
                D.FeeDistributor(self._base_cfg(root), rpc=StubRPC())

            # Invalid btc_payout schema fails closed as well.
            (root / "state" / "state.json").write_text(
                json.dumps({"btc_payout": {"pending_sats": "not-an-int"}}), encoding="utf-8"
            )
            with self.assertRaises(D.StateCorruptionError):
                D.FeeDistributor(self._base_cfg(root), rpc=StubRPC())

            (root / "state" / "state.json").write_text(
                json.dumps({"btc_payout": {"batches": {"bad": True}}}), encoding="utf-8"
            )
            with self.assertRaises(D.StateCorruptionError):
                D.FeeDistributor(self._base_cfg(root), rpc=StubRPC())

    def test_high_water_timestamp_and_unparseable_trade_timestamp_skipped(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            now = time.time()
            t_old = time.strftime("%Y-%m-%dT%H:%M:%S+00:00", time.gmtime(now - 100))
            t_new = time.strftime("%Y-%m-%dT%H:%M:%S+00:00", time.gmtime(now - 5))
            usdx = D.DEFAULT_ASSETS["USDX"]["asset_id"]
            trades = root / "trades.jsonl"
            trades.write_text("\n".join([
                json.dumps({"id": "bad-ts", "pk": f"{usdx}/{usdx}", "ts": "not-a-timestamp",
                            "size": 20_000 * D.COIN, "quote": 20_000 * D.COIN}),
                json.dumps({"id": "old-1", "pk": f"{usdx}/{usdx}", "ts": t_old,
                            "size": 20_000 * D.COIN, "quote": 20_000 * D.COIN}),
            ]) + "\n", encoding="utf-8")

            dist = D.FeeDistributor(self._base_cfg(root), rpc=StubRPC())
            prices, _ = D.validate_prices(make_prices_payload(now), now=now, max_age_seconds=600)
            dist.ingest_seqdex_trades(ALL_WHITELIST, prices, now=now)
            # bad-ts was skipped; only old-1 (10 USDX) accrued.
            self.assertEqual(dist.state["pending"]["USDX"][D.SOURCE_SEQDEX], 10 * D.COIN)

            dist._seen_trades.clear()
            dist.state["seen_trade_ids"] = []
            trades.unlink()
            trades.write_text("\n".join([
                json.dumps({"id": "old-1", "pk": f"{usdx}/{usdx}", "ts": t_old,
                            "size": 20_000 * D.COIN, "quote": 20_000 * D.COIN}),
                json.dumps({"id": "new-2", "pk": f"{usdx}/{usdx}", "ts": t_new,
                            "size": 4_000 * D.COIN, "quote": 4_000 * D.COIN}),
            ]) + "\n", encoding="utf-8")
            dist.ingest_seqdex_trades(ALL_WHITELIST, prices, now=now)
            self.assertEqual(dist.state["pending"]["USDX"][D.SOURCE_SEQDEX], 12 * D.COIN)

    def test_conf_parser_respects_network_sections(self):
        with tempfile.TemporaryDirectory() as td:
            conf = Path(td) / "bitcoin.conf"
            conf.write_text(
                "testnet4=1\nrpcuser=global_u\n[main]\nrpcport=8332\nrpcpassword=wrong\n"
                "[testnet4]\nrpcport=48332\nrpcpassword=right_pass\n",
                encoding="utf-8",
            )
            u, p, port = D.read_conf_credentials(conf, default_port=8332)
            self.assertEqual((u, p, port), ("global_u", "right_pass", 48332))

    # --- Levo on-chain confirmed verification, per-row resilience, fee exclusion ---

    def test_levo_confirmed_onchain_verification_excludes_fee_and_handles_bad_rows(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            now = time.time()
            usdx = D.DEFAULT_ASSETS["USDX"]["asset_id"]
            treasury_prog = "11" * 32
            fee_prog = "22" * 32
            tx_conf = "aa" * 32
            tx_unconf = "bb" * 32

            (root / "levo.json").write_text(json.dumps({
                "projects": {
                    "proj1": {
                        "sale": {
                            "terms": {
                                "payment_asset": usdx,
                                "treasury_prog": treasury_prog,
                                "treasury_ver": 1,
                                "fee_bps": 400,
                                "fee_prog": fee_prog,
                                "fee_ver": 1,
                            },
                            "purchases": {
                                "acct1": [
                                    {"txid": tx_conf, "sats": 9999999, "payment_atoms": 999_999 * D.COIN,
                                     "at": int(now - 10), "verified": True},
                                    {"txid": tx_unconf, "payment_atoms": 500 * D.COIN,
                                     "at": int(now - 10), "verified": True},
                                    {"txid": "bad", "sats": "not-an-int", "at": int(now - 5), "verified": True},
                                ],
                                "acct2": [
                                    # Duplicate txid under second account must be deduped globally.
                                    {"txid": tx_conf, "payment_atoms": 500 * D.COIN,
                                     "at": int(now - 10), "verified": True},
                                ],
                            },
                        }
                    }
                }
            }), encoding="utf-8")

            rpc = StubRPC(raw_txs={
                tx_conf: {
                    "txid": tx_conf,
                    "confirmations": 2,
                    "vout": [
                        {"asset": usdx, "value": Decimal("500.00000000"),
                         "scriptPubKey": {"hex": "5120" + treasury_prog}},
                        {"asset": usdx, "value": Decimal("20.00000000"),
                         "scriptPubKey": {"hex": "5120" + fee_prog}},
                    ],
                },
                tx_unconf: {
                    "txid": tx_unconf,
                    "confirmations": 0,
                    "vout": [
                        {"asset": usdx, "value": Decimal("500.00000000"),
                         "scriptPubKey": {"hex": "5120" + treasury_prog}},
                    ],
                },
            })
            dist = D.FeeDistributor(self._base_cfg(root), rpc=rpc)
            prices, _ = D.validate_prices(make_prices_payload(now), now=now, max_age_seconds=600)
            dist.ingest_levo_sales(ALL_WHITELIST, prices, now=now)
            # Only confirmed tx_conf treasury output (500 USDX -> 4% = 20 USDX) counted;
            # fee_prog output excluded, unconfirmed tx_unconf skipped, malformed row skipped,
            # txid preferred over unverified sats, duplicate txid deduped!
            self.assertEqual(dist.state["pending"]["USDX"][D.SOURCE_LEVO_REAL], 20 * D.COIN)

    # --- Wallet safety, flock, read-only dry-run, real vs simulated APY ---

    def test_wallet_safety_flock_dry_run_and_separated_apy(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            with self.assertRaises(D.ConfigError):
                self._base_cfg(root, {"SEQ_FEE_WALLET": " "})
            with self.assertRaises(D.ConfigError):
                self._base_cfg(root, {"BTC_PAYOUT_ENABLED": "true", "BTC_FEE_WALLET": "seqdex%2Dmm%2Dbtc"})
            with self.assertRaises(D.ConfigError):
                self._base_cfg(root, {"BTC_PAYOUT_ENABLED": "true", "BTC_FEE_WALLET": "seqdex-mm-btc"})

            dist_watch = D.FeeDistributor(self._base_cfg(root), rpc=StubRPC(ismine=True, iswatchonly=True))
            with self.assertRaises(RuntimeError):
                dist_watch._get_self_address()

            lock_path = root / "state" / "distributor.lock"
            with D.exclusive_lock(lock_path):
                with self.assertRaises(RuntimeError):
                    with D.exclusive_lock(lock_path):
                        pass

            now = time.time()
            usdx = D.DEFAULT_ASSETS["USDX"]["asset_id"]
            drip_txid = "dd" * 32
            rpc = StubRPC(
                accepted_assets={"USDX": {"rate": 100_000_000}, "EURX": {"rate": 0}},
                blocks={
                    267001: {
                        "time": now - 10,
                        "tx": [
                            {"txid": "cb" * 32, "vout": [{"asset": usdx, "value": Decimal("10.50000000")}]},
                            {"txid": drip_txid, "vout": []},
                        ],
                    }
                },
            )
            dist = D.FeeDistributor(self._base_cfg(root), rpc=rpc)
            self.assertNotIn(D.DEFAULT_ASSETS["EURX"]["asset_id"], dist._node_accepted_asset_ids())

            dist.state["last_scanned_height"] = 267000
            dist.state["drips"].append({
                "txid": drip_txid, "status": "sent", "asset": "USDX", "asset_id": usdx,
                "atoms": 10 * D.COIN, "amount": 10.0, "usd_value": 10.0,
                "sources": {D.SOURCE_LEVO_SIM: 10.0},
                "sources_atoms": {D.SOURCE_LEVO_SIM: 10 * D.COIN},
                "ts": now - 20, "blockheight": None, "confirmed": False,
            })
            prices, _ = D.validate_prices(make_prices_payload(now), now=now, max_age_seconds=600)
            dist.scan_base_tx_fees(prices)
            status = dist.build_status(ALL_WHITELIST, prices, now=now)
            self.assertNotIn("total_usd", status["distributed"]["24h"])
            self.assertNotIn("levo_400bps", status["distributed"]["24h"]["by_source_usd"])
            self.assertAlmostEqual(status["distributed"]["24h"]["real_total_usd"], 0.5, places=4)
            self.assertAlmostEqual(status["distributed"]["24h"]["simulated_only_usd"], 10.0, places=4)
            self.assertGreater(status["simulated_total_apy_pct"]["distributed_24h"],
                               status["real_apy_pct"]["distributed_24h"])

            # Dry-run writes nothing to disk.
            dist_dry = D.FeeDistributor(
                self._base_cfg(root, {"SEQ_FEE_STATE_DIR": str(root / "dry"), "SEQ_FEE_DRY_RUN": "1"}),
                rpc=rpc,
                price_loader=lambda _u: make_prices_payload(now),
                whitelist_loader=lambda _p: set(ALL_WHITELIST),
            )
            dist_dry.run_once(force_drip=True, now=now)
            self.assertFalse((root / "dry" / "state.json").exists())

    # --- Native BTC L1 batched payout: fee cap, RBF, daily cap, wallet identity, rollover ---

    def test_btc_batch_fee_cap_rbf_daily_cap_rollover_and_timeout_rebroadcast(self):
        op_pub = "02" + "11" * 32
        del1_pub = "03" + "22" * 32
        solo_pub = "03" + "44" * 32
        op_addr = BP.compressed_pubkey_to_btc_address(op_pub, "tb")
        del1_addr = BP.compressed_pubkey_to_btc_address(del1_pub, "tb")
        solo_addr = BP.compressed_pubkey_to_btc_address(solo_pub, "tb")

        # Pool 1: split 5% commission, delegators present.
        # Pool 2: undeclared solo staker.
        # Pool 3: direct pool with P2TR script -> rejected & tracked in unpayable_sats!
        # Pool 4: split pool with delegated_weight > 0 but missing delegator_list -> delegators tracked in unpayable_sats!
        pools = {
            "pools": [
                {
                    "signer": op_pub, "declared": True, "weight": 500, "own_weight": 100,
                    "policy_in_force": {"mode": "split", "commission_bp": 500},
                    "delegator_list": [{"controller": del1_pub, "weight": 400}],
                },
                {"signer": solo_pub, "declared": False, "weight": 200, "own_weight": 200},
                {
                    "signer": "02" + "55" * 32, "declared": True, "weight": 100, "own_weight": 100,
                    "policy_in_force": {"mode": "direct", "payout_script": "5120" + "99" * 32},
                },
                {
                    "signer": "03" + "66" * 32, "declared": True, "weight": 200, "own_weight": 50,
                    "delegated_weight": 150, "delegators": 3,
                    "policy_in_force": {"mode": "split", "commission_bp": 1000},
                },
            ]
        }

        shares, unpayable, rounding_rem, skipped = BP.compute_pro_rata_btc_shares(pools, 100_000, hrp="tb")
        # Pool 3 P2TR (10,000) + Pool 4 missing delegator net share (15,000 * 90% = 13,500) = 23,500 unpayable!
        self.assertEqual(unpayable, 23_500)
        self.assertEqual(sum(shares.values()) + unpayable + rounding_rem, 100_000)
        self.assertEqual(len(skipped), 2)

        # Wallet identity mismatch via getwalletinfo MUST raise.
        wrong_rpc = StubBtcRPC(walletname="seqdex-mm-btc")
        wrong_mgr = BP.NativeBtcPayoutManager(btc_rpc=wrong_rpc, wallet="staker-fee-btc", enabled=True)
        with self.assertRaises(RuntimeError):
            wrong_mgr.execute_batch(D.empty_state(time.time()), pools, lambda: None, force=True)

        # Excessive fee above MAX_BTC_BATCH_FEE_SATS MUST be refused.
        high_fee_rpc = StubBtcRPC(fee_btc="0.00500000")  # 500,000 sats > 250,000 cap
        high_fee_mgr = BP.NativeBtcPayoutManager(
            btc_rpc=high_fee_rpc, wallet="staker-fee-btc",
            max_batch_fee_sats=250_000, enabled=True,
        )
        st_hf = D.empty_state(time.time())
        st_hf["btc_payout"]["pending_sats"] = 100_000
        with self.assertRaises(RuntimeError):
            high_fee_mgr.execute_batch(st_hf, pools, lambda: None, force=True)
        self.assertEqual(len(high_fee_rpc.sent_txs), 0)

        # Large rolled-over recipient (> max_batch_sats) gets capped to max_batch_sats instead of starving,
        # RBF + clamped fee rate [30, 500] applied, timeout keeps sending & rebroadcasts identical hex,
        # and fee_sats is counted in rolling_24h_spend_sats!
        send_calls = []

        def flaky_btc_send(txid, _dec):
            send_calls.append(txid)
            if len(send_calls) == 1:
                raise TimeoutError("BTC RPC timeout")

        btc_rpc = StubBtcRPC(
            balance_btc="1.0",
            fee_btc="0.00010000",          # 10,000 sats fee
            est_feerate="0.00005000",      # 5 sat/vB -> clamped up to 30 sat/vB floor!
            on_send=flaky_btc_send,
        )
        mgr = BP.NativeBtcPayoutManager(
            btc_rpc=btc_rpc,
            wallet="staker-fee-btc",
            max_batch_sats=150_000,
            max_day_sats=200_000,
            min_recipient_sats=5_000,
            max_batch_fee_sats=250_000,
            enabled=True,
        )
        st = D.empty_state(time.time())
        st["btc_payout"]["recipient_rollover_sats"][solo_addr] = 250_000
        now = time.time()
        batch = mgr.execute_batch(st, pools, lambda: None, now=now, force=True)
        self.assertIsNotNone(batch)
        # RBF enabled, fee rate clamped to 30 sat/vB floor, confirmed coins only (minconf=1)!
        self.assertTrue(btc_rpc.last_fund_opts["replaceable"])
        self.assertEqual(btc_rpc.last_fund_opts["fee_rate"], 30)
        self.assertFalse(btc_rpc.last_fund_opts["include_unsafe"])
        self.assertEqual(btc_rpc.last_fund_opts["minconf"], 1)
        # Recipient capped at 150,000 with 100,000 rolled over cleanly.
        self.assertEqual(batch["outputs"][solo_addr], 150_000)
        self.assertEqual(st["btc_payout"]["recipient_rollover_sats"][solo_addr], 100_000)
        # Timeout left status="sending" and locked UTXOs; daily spend includes payout + fee (160,000).
        self.assertEqual(batch["status"], "sending")
        self.assertEqual(mgr.rolling_24h_spend_sats(st, now), 160_000)
        self.assertEqual(len(btc_rpc.locked_outpoints), 1)

        # Next cycle reconciles by rebroadcasting the EXACT SAME raw_hex / txid!
        mgr.reconcile_batches(st, lambda: None)
        self.assertEqual(len(send_calls), 2)
        self.assertEqual(send_calls[0], send_calls[1])
        self.assertEqual(batch["status"], "sent")

        # Once confirmed on Bitcoin, status advances to confirmed and raw_hex is pruned.
        btc_rpc.wallet_txs[send_calls[0]] = {"confirmations": 2, "blockheight": 123456, "blockhash": "00" * 32}
        mgr.reconcile_batches(st, lambda: None)
        self.assertEqual(batch["status"], "confirmed")
        self.assertEqual(batch["blockheight"], 123456)
        self.assertNotIn("raw_hex", batch)

    # --- Pre-broadcast save failure rollback on both chains ---

    def test_pre_broadcast_save_failure_rolls_back_and_unlocks_both_chains(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            now = time.time()
            ts_iso = time.strftime("%Y-%m-%dT%H:%M:%S+00:00", time.gmtime(now - 5))
            usdx = D.DEFAULT_ASSETS["USDX"]["asset_id"]
            (root / "trades.jsonl").write_text(json.dumps({
                "id": "rb1", "pk": f"{usdx}/{usdx}", "ts": ts_iso,
                "size": 20_000 * D.COIN, "quote": 20_000 * D.COIN,
            }) + "\n", encoding="utf-8")

            rpc = StubRPC(
                utxos=[{"txid": "a1" * 32, "vout": 0, "asset": usdx, "amount": Decimal("500.0"), "confirmations": 5}],
                accepted_assets=["USDX"],
            )
            dist = D.FeeDistributor(
                self._base_cfg(root), rpc=rpc,
                price_loader=lambda _u: make_prices_payload(now),
                whitelist_loader=lambda _p: set(ALL_WHITELIST),
            )
            prices, _ = D.validate_prices(make_prices_payload(now), now=now, max_age_seconds=600)
            dist.ingest_seqdex_trades(ALL_WHITELIST, prices, now=now)
            dist.save_state(force=True)

            # Simulate disk-full on the pre-broadcast save in execute_drips.
            orig_atomic = D.atomic_write_json

            def fail_write(*_args, **_kwargs):
                raise OSError("No space left on device")

            D.atomic_write_json = fail_write
            try:
                with self.assertRaises(OSError):
                    dist.execute_drips(ALL_WHITELIST, prices, now=now, force=True)
            finally:
                D.atomic_write_json = orig_atomic

            # In-memory state completely rolled back, inputs unlocked, zero broadcasts!
            self.assertEqual(len(dist.state["drips"]), 0)
            self.assertEqual(dist.state["pending"]["USDX"][D.SOURCE_SEQDEX], 10 * D.COIN)
            self.assertEqual(dist.state["all_time_distributed_atoms"]["USDX"][D.SOURCE_SEQDEX], 0)
            self.assertEqual(dist.state["last_drip_at"], 0.0)
            self.assertEqual(len(rpc.locked_outpoints), 0)
            self.assertEqual(len(rpc.sent_txs), 0)

            # Subsequent reconcile cycle broadcasts NOTHING (no unsaved tx in state).
            dist.reconcile_drips(now=now + 30)
            self.assertEqual(len(rpc.sent_txs), 0)

        # BTC chain: pre-broadcast save_cb failure rolls back and unlocks inputs.
        solo_pub = "03" + "44" * 32
        solo_addr = BP.compressed_pubkey_to_btc_address(solo_pub, "tb")
        pools = {"pools": [{"signer": solo_pub, "declared": False, "weight": 200, "own_weight": 200}]}
        btc_rpc = StubBtcRPC(balance_btc="1.0", fee_btc="0.00010000")
        mgr = BP.NativeBtcPayoutManager(
            btc_rpc=btc_rpc, wallet="staker-fee-btc",
            max_batch_sats=150_000, max_day_sats=500_000,
            min_recipient_sats=5_000, max_batch_fee_sats=250_000, enabled=True,
        )
        st = D.empty_state(time.time())
        st["btc_payout"]["pending_sats"] = 50_000
        st["btc_payout"]["recipient_rollover_sats"][solo_addr] = 10_000

        def fail_save():
            raise OSError("disk full")

        with self.assertRaises(OSError):
            mgr.execute_batch(st, pools, fail_save, now=time.time(), force=True)

        self.assertEqual(len(st["btc_payout"]["batches"]), 0)
        self.assertEqual(st["btc_payout"]["pending_sats"], 50_000)
        self.assertEqual(st["btc_payout"]["recipient_rollover_sats"][solo_addr], 10_000)
        self.assertEqual(st["btc_payout"]["all_time_paid_sats"], 0)
        self.assertEqual(st["btc_payout"]["all_time_fee_sats"], 0)
        self.assertEqual(st["btc_payout"]["last_batch_at"], 0.0)
        self.assertEqual(len(btc_rpc.locked_outpoints), 0)
        self.assertEqual(len(btc_rpc.sent_txs), 0)

        # Subsequent reconcile cycle broadcasts NOTHING.
        mgr.reconcile_batches(st, lambda: None)
        self.assertEqual(len(btc_rpc.sent_txs), 0)

    # --- BTC dry-run guard, include_mempool=False, change-addr reuse, Levo SBTC & malformed sale ---

    def test_btc_dry_run_include_mempool_false_change_reuse_and_levo_edge_cases(self):
        solo_pub = "03" + "44" * 32
        solo_addr = BP.compressed_pubkey_to_btc_address(solo_pub, "tb")
        pools = {"pools": [{"signer": solo_pub, "declared": False, "weight": 200, "own_weight": 200}]}

        # 1. BTC dry_run=True MUST NOT broadcast or lock/unlock even with an active sending batch.
        btc_rpc_dry = StubBtcRPC(balance_btc="1.0", fee_btc="0.00010000")
        mgr_dry = BP.NativeBtcPayoutManager(
            btc_rpc=btc_rpc_dry, wallet="staker-fee-btc", enabled=True, dry_run=True,
        )
        st_dry = D.empty_state(time.time())
        st_dry["btc_payout"]["batches"].append({
            "txid": "b" * 64, "status": "sending", "raw_hex": '{"txid":"' + "b" * 64 + '"}',
            "inputs": [{"txid": "c" * 64, "vout": 0}], "total_sats": 50_000, "fee_sats": 10_000,
            "outputs": {solo_addr: 50_000}, "ts": time.time(),
        })
        mgr_dry.reconcile_batches(st_dry, lambda: None)
        self.assertEqual(len(btc_rpc_dry.sent_txs), 0)
        self.assertEqual(len(btc_rpc_dry.locked_outpoints), 0)
        self.assertEqual(btc_rpc_dry.change_addr_calls, 0)

        # 2. _inputs_spent_elsewhere passes include_mempool=False on BOTH chains.
        btc_rpc_chk = StubBtcRPC(spent_outpoints={("c" * 64, 0)})
        mgr_chk = BP.NativeBtcPayoutManager(btc_rpc=btc_rpc_chk, wallet="staker-fee-btc", enabled=True)
        self.assertTrue(mgr_chk._inputs_spent_elsewhere([{"txid": "c" * 64, "vout": 0}]))
        self.assertEqual(btc_rpc_chk.gettxout_calls[-1], ("c" * 64, 0, False))

        # 3. Tight remaining daily BTC cap never burns fresh change addresses across polls.
        btc_rpc_cap = StubBtcRPC(balance_btc="1.0", fee_btc="0.00020000", est_feerate="0.00030000")
        mgr_cap = BP.NativeBtcPayoutManager(
            btc_rpc=btc_rpc_cap, wallet="staker-fee-btc",
            max_batch_sats=100_000, max_day_sats=100_000,
            min_recipient_sats=5_000, max_batch_fee_sats=250_000, enabled=True,
        )
        st_cap = D.empty_state(time.time())
        now = time.time()
        # 92,000 spent -> rem_day=8,000, fee_headroom=9,000 -> defers BEFORE getrawchangeaddress!
        st_cap["btc_payout"]["batches"].append({
            "txid": "e" * 64, "status": "confirmed", "total_sats": 82_000, "fee_sats": 10_000, "ts": now - 60,
        })
        st_cap["btc_payout"]["pending_sats"] = 50_000
        for _ in range(3):
            self.assertIsNone(mgr_cap.execute_batch(st_cap, pools, lambda: None, now=now, force=True))
        self.assertEqual(btc_rpc_cap.change_addr_calls, 0)

        # Even if fundrawtransaction actual fee causes deferral, cached change addr is reused (max 1 call).
        st_cap["btc_payout"]["batches"][0]["total_sats"] = 70_000  # spent=80,000, rem_day=20,000, fee=20,000 -> defers
        for _ in range(3):
            self.assertIsNone(mgr_cap.execute_batch(st_cap, pools, lambda: None, now=now, force=True))
        self.assertEqual(btc_rpc_cap.change_addr_calls, 1)

        # 4. Sequentia _inputs_spent_elsewhere uses include_mempool=False, and Levo handles
        #    non-dict sale/terms + marks confirmed SBTC on-chain txid seen without re-querying.
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            sbtc = D.DEFAULT_ASSETS["SBTC"]["asset_id"]
            treasury_prog = "33" * 32
            tx_sbtc = "ff" * 32
            (root / "levo.json").write_text(json.dumps({
                "projects": {
                    "broken_sale": {"sale": "not-a-dict"},
                    "broken_terms": {"sale": {"terms": "not-a-dict", "purchases": {}}},
                    "sbtc_proj": {
                        "sale": {
                            "terms": {
                                "payment_asset": sbtc,
                                "treasury_prog": treasury_prog,
                                "treasury_ver": 1,
                            },
                            "purchases": {
                                "acct1": [
                                    {"txid": tx_sbtc, "at": int(now - 10), "verified": True},
                                ],
                            },
                        }
                    },
                }
            }), encoding="utf-8")
            rpc = StubRPC(
                spent_outpoints={("d" * 64, 1)},
                raw_txs={
                    tx_sbtc: {
                        "txid": tx_sbtc,
                        "confirmations": 3,
                        "vout": [
                            {"asset": sbtc, "value": Decimal("0.10000000"),
                             "scriptPubKey": {"hex": "5120" + treasury_prog}},
                        ],
                    }
                },
            )
            dist = D.FeeDistributor(self._base_cfg(root), rpc=rpc)
            self.assertTrue(dist._inputs_spent_elsewhere([{"txid": "d" * 64, "vout": 1}]))
            self.assertEqual(rpc.gettxout_calls[-1], ("d" * 64, 1, False))

            prices, _ = D.validate_prices(make_prices_payload(now), now=now, max_age_seconds=600)
            dist.ingest_levo_sales(ALL_WHITELIST, prices, now=now)
            # 4% of 0.1 SBTC = 400,000 sats accrued in metrics, NOT in Sequentia pending, and marked seen!
            self.assertEqual(dist.state["all_time_accrued_atoms"]["SBTC"][D.SOURCE_LEVO_REAL], 400_000)
            self.assertNotIn("SBTC", dist.state["pending"])
            self.assertEqual(rpc.getrawtx_calls.count(tx_sbtc), 1)
            # Second poll MUST NOT re-query getrawtransaction for the already-processed SBTC txid.
            dist.ingest_levo_sales(ALL_WHITELIST, prices, now=now + 30)
            self.assertEqual(rpc.getrawtx_calls.count(tx_sbtc), 1)

    # --- Public economics.json sanitization & real_by_asset consistency ---

    def test_public_economics_sanitization_and_real_by_asset_totals(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            now = time.time()
            usdx = D.DEFAULT_ASSETS["USDX"]["asset_id"]
            gold = D.DEFAULT_ASSETS["GOLD"]["asset_id"]
            sbtc = D.DEFAULT_ASSETS["SBTC"]["asset_id"]
            ts_iso = time.strftime("%Y-%m-%dT%H:%M:%S+00:00", time.gmtime(now - 20))

            # Include a real USDX trade, a real GOLD trade, and a BTC-leg trade.
            (root / "trades.jsonl").write_text("\n".join([
                json.dumps({"id": "pub-u", "pk": f"{usdx}/{usdx}", "ts": ts_iso,
                            "size": 20_000 * D.COIN, "quote": 20_000 * D.COIN}),
                json.dumps({"id": "pub-g", "pk": f"{usdx}/{gold}", "ts": ts_iso,
                            "size": 36_238 * D.COIN, "quote": 10 * D.COIN}),
                json.dumps({"id": "pub-b", "pk": f"{usdx}/BTC", "ts": ts_iso,
                            "size": 4_713 * D.COIN, "quote": 10_000_000, "rail": "btc-gateway"}),
            ]) + "\n", encoding="utf-8")

            rpc = StubRPC(
                utxos=[
                    {"txid": "a1" * 32, "vout": 0, "asset": usdx, "amount": Decimal("500.0"), "confirmations": 5},
                    {"txid": "a2" * 32, "vout": 0, "asset": gold, "amount": Decimal("5.0"), "confirmations": 5},
                ],
                accepted_assets=["USDX", "GOLD"],
            )
            cfg = self._base_cfg(root, {"SEQ_FEE_WALLET": "staker-fee-drip"})
            dist = D.FeeDistributor(
                cfg, rpc=rpc,
                price_loader=lambda _u: make_prices_payload(now),
                whitelist_loader=lambda _p: set(ALL_WHITELIST),
            )
            # Add a confirmed real+simulated mixed drip, a purely simulated drip,
            # a real base fee event, a pending simulated balance, and a BTC batch with inputs/raw_hex.
            dist.state["drips"].extend([
                {
                    "txid": "11" * 32,
                    "status": "confirmed",
                    "confirmed": True,
                    "raw_hex": "deadbeef",
                    "inputs": [{"txid": "aa" * 32, "vout": 0}],
                    "asset": "USDX",
                    "asset_id": usdx,
                    "atoms": 18 * D.COIN,
                    "amount": 18.0,
                    "usd_value": 18.0,
                    "sources": {D.SOURCE_SEQDEX: 10.0, D.SOURCE_LEVO_SIM: 8.0},
                    "sources_atoms": {D.SOURCE_SEQDEX: 10 * D.COIN, D.SOURCE_LEVO_SIM: 8 * D.COIN},
                    "ts": now - 60,
                    "blockheight": 267010,
                },
                {
                    "txid": "22" * 32,
                    "status": "confirmed",
                    "confirmed": True,
                    "inputs": [{"txid": "bb" * 32, "vout": 1}],
                    "asset": "GOLD",
                    "asset_id": gold,
                    "atoms": int(Decimal("0.005") * D.COIN),
                    "amount": 0.005,
                    "usd_value": 18.119,
                    "sources": {D.SOURCE_SEQDEX: 18.119},
                    "sources_atoms": {D.SOURCE_SEQDEX: int(Decimal("0.005") * D.COIN)},
                    "ts": now - 45,
                    "blockheight": 267011,
                },
                {
                    "txid": "33" * 32,
                    "status": "confirmed",
                    "confirmed": True,
                    "inputs": [{"txid": "cc" * 32, "vout": 2}],
                    "asset": "USDX",
                    "asset_id": usdx,
                    "atoms": 12 * D.COIN,
                    "amount": 12.0,
                    "usd_value": 12.0,
                    "sources": {D.SOURCE_LEVO_SIM: 12.0},
                    "sources_atoms": {D.SOURCE_LEVO_SIM: 12 * D.COIN},
                    "ts": now - 30,
                    "blockheight": 267012,
                },
                {
                    # Even if a legacy state contained an SBTC drip, public feed must filter it out.
                    "txid": "44" * 32,
                    "status": "confirmed",
                    "confirmed": True,
                    "asset": "SBTC",
                    "asset_id": sbtc,
                    "atoms": 1000,
                    "amount": 0.00001,
                    "usd_value": 0.47,
                    "sources": {D.SOURCE_SEQDEX: 0.47},
                    "ts": now - 25,
                    "blockheight": 267013,
                },
            ])
            dist.state["base_fee_events"].append({
                "ts": now - 40, "height": 267011, "asset": "USDX", "atoms": int(Decimal("0.5") * D.COIN), "usd": 0.5,
            })
            # Populate historical all_time per-asset USD matching the drips + base fee above
            # so all_time reconciliation can be verified even after a GOLD spot price move!
            dist.state["all_time_distributed_atoms"]["USDX"][D.SOURCE_SEQDEX] = 10 * D.COIN
            dist.state["all_time_distributed_atoms"]["USDX"][D.SOURCE_LEVO_SIM] = 20 * D.COIN
            dist.state["all_time_distributed_atoms"]["GOLD"][D.SOURCE_SEQDEX] = int(Decimal("0.005") * D.COIN)
            dist.state["all_time_distributed_usd"][D.SOURCE_SEQDEX] = 28.119
            dist.state["all_time_distributed_usd"][D.SOURCE_LEVO_SIM] = 20.0
            dist.state["all_time_distributed_usd_by_asset"]["USDX"][D.SOURCE_SEQDEX] = 10.0
            dist.state["all_time_distributed_usd_by_asset"]["USDX"][D.SOURCE_LEVO_SIM] = 20.0
            dist.state["all_time_distributed_usd_by_asset"]["GOLD"][D.SOURCE_SEQDEX] = 18.119
            dist.state["all_time_base_fees_atoms"]["USDX"] = int(Decimal("0.5") * D.COIN)
            dist.state["all_time_base_fees_usd"] = 0.5
            dist.state["all_time_base_fees_usd_by_asset"]["USDX"] = 0.5
            dist.state["pending"]["USDX"][D.SOURCE_SEQDEX] = 4 * D.COIN
            dist.state["pending"]["USDX"][D.SOURCE_LEVO_SIM] = 9 * D.COIN
            dist.state["last_drip_at"] = now
            dist.state["btc_payout"]["all_time_paid_sats"] = 50_000
            dist.state["btc_payout"]["batches"].append({
                "txid": "55" * 32,
                "status": "confirmed",
                "raw_hex": "cafebabe",
                "inputs": [{"txid": "dd" * 32, "vout": 0}],
                "outputs": {"tb1qsecretrecipient00000000000000000000000": 50_000},
                "total_sats": 50_000,
                "fee_sats": 4_000,
                "recipient_count": 1,
                "ts": now - 100,
                "blockheight": 88888,
            })

            dist.run_once(force_drip=False, now=now)

            # Internal status.json is 0600; public economics.json is 0644.
            status_mode = (root / "state" / "status.json").stat().st_mode & 0o777
            econ_mode = (root / "state" / "economics.json").stat().st_mode & 0o777
            self.assertEqual(status_mode, 0o600)
            self.assertEqual(econ_mode, 0o644)

            # Re-run with a shifted GOLD price ($3623.80 -> $4200.00, within 2x jump bound)
            # to prove all_time real_by_asset uses historical USD and never drifts!
            dist.price_loader = lambda _u: make_prices_payload(now + 5, overrides={"GOLD": "4200.0"})
            dist.run_once(force_drip=False, now=now + 5)

            econ_raw = (root / "state" / "economics.json").read_text(encoding="utf-8")
            econ = json.loads(econ_raw)

            # ZERO forbidden internal fields/strings anywhere in public economics.json!
            for forbidden in (
                "SBTC",
                "staker-fee-btc",
                "staker-fee-drip",
                '"inputs"',
                '"wallet_balance"',
                '"wallet_balance_usd"',
                '"wallet"',
                '"raw_hex"',
                '"outputs"',
                "tb1qsecretrecipient",
                "error:",
            ):
                self.assertNotIn(forbidden, econ_raw, f"forbidden token {forbidden} leaked into economics.json")

            # Reconcile sum(real_by_asset) + btc_l1_real_usd == real_total_usd across ALL FOUR windows!
            for label, win in (
                ("distributed.24h", econ["distributed"]["24h"]),
                ("distributed.7d", econ["distributed"]["7d"]),
                ("distributed.all_time", econ["distributed"]["all_time"]),
                ("accrued_24h", econ["accrued_24h"]),
            ):
                self.assertEqual(win["btc_l1_real_usd"], 0.0, f"{label}: BTC payout disabled so btc_l1_real_usd must be 0")
                reconciled = sum(v["usd"] for v in win["real_by_asset"].values()) + win["btc_l1_real_usd"]
                self.assertAlmostEqual(reconciled, win["real_total_usd"], places=5, msg=f"{label} reconciliation mismatch")

            dist24 = econ["distributed"]["24h"]
            # USDX real_by_asset = $10 (seqdex drip) + $0.5 (base fee) = $10.5 (simulated $8+$12 excluded!)
            self.assertAlmostEqual(dist24["real_by_asset"]["USDX"]["usd"], 10.5, places=6)
            self.assertAlmostEqual(dist24["real_by_asset"]["GOLD"]["usd"], 18.119, places=6)
            self.assertAlmostEqual(dist24["simulated_only_usd"], 20.0, places=6)
            # all_time GOLD stayed at historical $18.119 even though GOLD spot moved to $4200!
            self.assertAlmostEqual(econ["distributed"]["all_time"]["real_by_asset"]["GOLD"]["usd"], 18.119, places=6)
            # With BTC_PAYOUT_ENABLED=false, unpaid BTC-leg trade pub-b is NOT counted in accrued_24h.real_total_usd!
            self.assertAlmostEqual(econ["accrued_24h"]["real_total_usd"], 10.0 + 18.119 + 0.5, places=5)

            # Now verify BTC_PAYOUT_ENABLED=true: btc_l1_real_usd > 0 across windows,
            # sum(real_by_asset) + btc_l1_real_usd == real_total_usd across ALL FOUR windows,
            # AND STILL zero "SBTC" string anywhere in economics.json!
            cfg_btc_on = self._base_cfg(root, {
                "SEQ_FEE_WALLET": "staker-fee-drip",
                "SEQ_FEE_STATE_DIR": str(root / "state-btc-on"),
                "BTC_PAYOUT_ENABLED": "true",
                "BTC_FEE_WALLET": "staker-fee-btc",
            })
            dist_btc = D.FeeDistributor(
                cfg_btc_on, rpc=rpc, btc_rpc=StubBtcRPC(),
                price_loader=lambda _u: make_prices_payload(now),
                whitelist_loader=lambda _p: set(ALL_WHITELIST),
            )
            dist_btc.state["drips"] = list(dist.state["drips"])
            dist_btc.state["base_fee_events"] = list(dist.state["base_fee_events"])
            dist_btc.state["all_time_distributed_atoms"] = json.loads(json.dumps(dist.state["all_time_distributed_atoms"]))
            dist_btc.state["all_time_distributed_usd"] = dict(dist.state["all_time_distributed_usd"])
            dist_btc.state["all_time_distributed_usd_by_asset"] = json.loads(json.dumps(dist.state["all_time_distributed_usd_by_asset"]))
            dist_btc.state["all_time_base_fees_atoms"] = dict(dist.state["all_time_base_fees_atoms"])
            dist_btc.state["all_time_base_fees_usd"] = dist.state["all_time_base_fees_usd"]
            dist_btc.state["all_time_base_fees_usd_by_asset"] = dict(dist.state["all_time_base_fees_usd_by_asset"])
            dist_btc.state["last_drip_at"] = now
            dist_btc.state["btc_payout"]["last_batch_at"] = now
            dist_btc.state["btc_payout"]["all_time_paid_sats"] = 50_000
            dist_btc.state["btc_payout"]["batches"] = list(dist.state["btc_payout"]["batches"])
            dist_btc.run_once(force_drip=False, now=now)

            econ_btc_raw = (root / "state-btc-on" / "economics.json").read_text(encoding="utf-8")
            econ_btc = json.loads(econ_btc_raw)
            self.assertNotIn("SBTC", econ_btc_raw)
            self.assertNotIn("staker-fee-btc", econ_btc_raw)
            for label, win in (
                ("btc_on.distributed.24h", econ_btc["distributed"]["24h"]),
                ("btc_on.distributed.7d", econ_btc["distributed"]["7d"]),
                ("btc_on.distributed.all_time", econ_btc["distributed"]["all_time"]),
                ("btc_on.accrued_24h", econ_btc["accrued_24h"]),
            ):
                self.assertGreater(win["btc_l1_real_usd"], 0.0, f"{label}: expected positive btc_l1_real_usd")
                reconciled = sum(v["usd"] for v in win["real_by_asset"].values()) + win["btc_l1_real_usd"]
                self.assertAlmostEqual(reconciled, win["real_total_usd"], places=5, msg=f"{label} reconciliation mismatch")
            # Accrued 24h real_total_usd with BTC enabled is strictly higher than with BTC disabled.
            self.assertGreater(econ_btc["accrued_24h"]["real_total_usd"], econ["accrued_24h"]["real_total_usd"])
            self.assertGreater(
                econ_btc["real_apy_pct"]["accrued_24h_run_rate"],
                econ["real_apy_pct"]["accrued_24h_run_rate"],
            )

            # Pending exposes real_atoms / real_usd / real_total_usd excluding simulated Levo.
            usdx_pend = econ["pending"]["by_asset"]["USDX"]
            self.assertEqual(usdx_pend["real_atoms"], 14 * D.COIN)  # 4 initial + 10 from trade pub-u
            self.assertAlmostEqual(usdx_pend["real_usd"], 14.0, places=6)
            self.assertAlmostEqual(usdx_pend["usd"], 23.0, places=6)  # includes 9 simulated
            self.assertAlmostEqual(
                sum(v["real_usd"] for v in econ["pending"]["by_asset"].values()),
                econ["pending"]["real_total_usd"],
                places=6,
            )

            # recent_drips exposes public-safe fields including simulated bool, no SBTC or inputs.
            self.assertEqual([d["txid"] for d in econ["recent_drips"]], ["33" * 32, "22" * 32, "11" * 32])
            self.assertTrue(econ["recent_drips"][0]["simulated"])
            self.assertFalse(econ["recent_drips"][1]["simulated"])
            self.assertTrue(econ["recent_drips"][2]["simulated"])
            self.assertEqual(econ["btc_l1_payout"]["recent_batches"][0]["txid"], "55" * 32)
            self.assertEqual(econ["btc_l1_payout"]["recent_batches"][0]["fee_sats"], 4_000)

            # Raw price-feed error strings (host/port/exception) MUST reduce strictly to "degraded".
            def failing_prices(_u):
                raise RuntimeError("http://127.0.0.1:8080/prices connection refused")

            dist_err = D.FeeDistributor(
                cfg, rpc=rpc,
                price_loader=failing_prices,
                whitelist_loader=lambda _p: set(ALL_WHITELIST),
            )
            internal_err = dist_err.run_once(force_drip=False, now=now + 5)
            self.assertIn("127.0.0.1:8080", internal_err["price_status"])
            econ_err_raw = (root / "state" / "economics.json").read_text(encoding="utf-8")
            econ_err = json.loads(econ_err_raw)
            self.assertEqual(econ_err["price_status"], "degraded")
            self.assertNotIn("127.0.0.1", econ_err_raw)
            self.assertNotIn("error:", econ_err_raw)
            self.assertNotIn("refused", econ_err_raw)


if __name__ == "__main__":
    unittest.main()
