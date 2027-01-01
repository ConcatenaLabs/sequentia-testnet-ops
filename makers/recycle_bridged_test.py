import argparse
import fcntl
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import maker_funds

USDC_ID = "4fbf24f5debf41e09b4103957b4510fb2bacf558b373a0b20b0f8be5b137d536"
EURC_ID = "d1bb6f4d0d12dde93405c23da8da38c6d00270930d75b7cdcb91ad8f0646efef"
TSEQ_ID = "c8eccacf0953e1931cd31e434d8319101cc36e6c38b0e2104d8687552fae3e40"
USDX_ID = "2a515539da5e6a60caa7766ecd65bac0c10d15717ddd2088844ba58f4d04b9de"
INTERACTIVE_ADDR = "tb1qh8ascmx88q7wq04hm9ky9at8mw5vvqd0uhyyk8"


class RecycleBridgedPlanTest(unittest.TestCase):
    def test_noop_when_above_floor(self):
        self.assertEqual(
            maker_funds.recycle_bridged_plan(
                held_addr_atoms=1_500_000,
                wallet_confirmed_atoms=4_000_000,
                target_atoms=2_800_000,
                floor_atoms=1_400_000,
                reserve_atoms=1_000_000,
            ),
            [],
        )

    def test_splits_surplus_up_to_target_keeping_reserve(self):
        chunks = maker_funds.recycle_bridged_plan(
            held_addr_atoms=60_000,
            wallet_confirmed_atoms=4_600_000,
            target_atoms=2_800_000,
            floor_atoms=1_400_000,
            reserve_atoms=1_000_000,
            splits=4,
            min_split_atoms=350_000,
        )
        self.assertEqual(len(chunks), 4)
        self.assertEqual(sum(chunks), 2_740_000)

    def test_caps_at_wallet_surplus_above_reserve(self):
        chunks = maker_funds.recycle_bridged_plan(
            held_addr_atoms=100_000,
            wallet_confirmed_atoms=1_500_000,
            target_atoms=2_800_000,
            floor_atoms=1_400_000,
            reserve_atoms=1_000_000,
            splits=4,
            min_split_atoms=350_000,
        )
        self.assertEqual(chunks, [500_000])

    def test_skips_dust_move_below_min_split(self):
        self.assertEqual(
            maker_funds.recycle_bridged_plan(
                held_addr_atoms=100_000,
                wallet_confirmed_atoms=1_100_000,
                target_atoms=2_800_000,
                floor_atoms=1_400_000,
                reserve_atoms=1_000_000,
                splits=4,
                min_split_atoms=350_000,
            ),
            [],
        )

    def test_rejects_negative_inputs_and_bad_floor(self):
        with self.assertRaises(ValueError):
            maker_funds.recycle_bridged_plan(0, 100, 100, 50, -1)
        with self.assertRaises(ValueError):
            maker_funds.recycle_bridged_plan(0, 100, 100, 150, 0)
        with self.assertRaises(ValueError):
            maker_funds.recycle_bridged_plan(0, 100, 100, 50, 0, splits=0)

    def test_select_confirmed_reserve_utxos_keeps_reserve_physically_locked(self):
        # Single 4.6-unit coin cannot leave a confirmed 1.0-unit reserve untouched
        utxos = [{"txid": "a", "vout": 0, "amount": 0.046}]
        locked, surplus, avail = maker_funds._select_confirmed_reserve_utxos(utxos, 1_000_000)
        self.assertEqual(avail, 0)
        self.assertEqual(surplus, [])
        self.assertEqual(len(locked), 1)
        # With 3.0 + 0.6 + 0.4 coins and 1.0 reserve, reserve 0.6 + 0.4 so 3.0 stays free
        utxos2 = [
            {"txid": "big", "vout": 0, "amount": 0.03},
            {"txid": "s1", "vout": 0, "amount": 0.006},
            {"txid": "s2", "vout": 0, "amount": 0.004},
        ]
        locked2, surplus2, avail2 = maker_funds._select_confirmed_reserve_utxos(utxos2, 1_000_000)
        self.assertEqual({x["txid"] for x in locked2}, {"s1", "s2"})
        self.assertEqual([x["txid"] for x in surplus2], ["big"])
        self.assertEqual(avail2, 3_000_000)
        # With 0.35 + 0.45 + 0.55 and 1.0 reserve, reserve 0.45+0.55 so 0.35 stays free
        utxos3 = [
            {"txid": "u35", "vout": 0, "amount": 0.0035},
            {"txid": "u45", "vout": 0, "amount": 0.0045},
            {"txid": "u55", "vout": 0, "amount": 0.0055},
        ]
        locked3, surplus3, avail3 = maker_funds._select_confirmed_reserve_utxos(utxos3, 1_000_000)
        self.assertEqual({x["txid"] for x in locked3}, {"u45", "u55"})
        self.assertEqual(avail3, 350_000)
        # With 0.22 + 0.35 + 0.60 and 0.80 reserve, exact optimum reserves 0.22+0.60 (=0.82) leaving 0.35 free
        utxos4 = [
            {"txid": "u22", "vout": 0, "amount": 0.0022},
            {"txid": "u35", "vout": 0, "amount": 0.0035},
            {"txid": "u60", "vout": 0, "amount": 0.0060},
        ]
        locked4, surplus4, avail4 = maker_funds._select_confirmed_reserve_utxos(utxos4, 800_000)
        self.assertEqual({x["txid"] for x in locked4}, {"u22", "u60"})
        self.assertEqual(avail4, 350_000)
        # 1,200 small coins must not hit RecursionError
        utxos_many = [{"txid": f"m{i}", "vout": 0, "amount": 0.0011} for i in range(1200)]
        locked_many, surplus_many, avail_many = maker_funds._select_confirmed_reserve_utxos(utxos_many, 800_000)
        self.assertEqual(len(locked_many), 8)
        self.assertEqual(len(surplus_many), 1192)
        self.assertEqual(avail_many, (1200 - 8) * 110_000)

    def test_partition_disjoint_bundles_multi_input_and_change(self):
        # Multiple small coins pack into disjoint multi-input bundles; final send_amt caps at remaining
        utxos = [
            {"txid": "a", "vout": 0, "amount": 0.0020},
            {"txid": "b", "vout": 0, "amount": 0.0025},
            {"txid": "c", "vout": 0, "amount": 0.0030},
            {"txid": "d", "vout": 0, "amount": 0.0040},
            {"txid": "e", "vout": 0, "amount": 0.0090},
        ]
        bundles = maker_funds._partition_disjoint_bundles(utxos, 1_500_000, splits=2, min_split_atoms=350_000)
        self.assertEqual(len(bundles), 2)
        seen = set()
        for bu, amt in bundles:
            self.assertGreaterEqual(amt, 350_000)
            bu_sum = sum(int(round(u["amount"] * maker_funds.NODE_ATOMS)) for u in bu)
            self.assertGreaterEqual(bu_sum, amt)
            for u in bu:
                k = (u["txid"], u["vout"])
                self.assertNotIn(k, seen)
                seen.add(k)
        self.assertEqual(sum(amt for _, amt in bundles), 1_500_000)
        # First bundle combines a+b+c (750k) -> 750k; second combines d+e (1.3M) -> capped at 750k (550k change)
        self.assertEqual([len(bu) for bu, _ in bundles], [3, 2])


class CmdRecycleBridgedTest(unittest.TestCase):
    def setUp(self):
        self.td = tempfile.TemporaryDirectory()
        self.assets_path = os.path.join(self.td.name, "assets.txt")
        with open(self.assets_path, "w") as f:
            f.write(f"tSEQ SEQ {TSEQ_ID} 8\n")
            f.write(f"USDX USDX {USDX_ID} 8\n")
            f.write(f"USDC.e USDC {USDC_ID} 6\n")
            f.write(f"EURC.e EURC {EURC_ID} 6\n")
        self.targets_path = os.path.join(self.td.name, "targets.json")
        with open(self.targets_path, "w") as f:
            json.dump({"consumers": {"volume-taker-interactive": {"address": INTERACTIVE_ADDR}}}, f)
        self.lock_path = os.path.join(self.td.name, "recycle.lock")
        # Default valid scan snapshot for tests that mock onchain_at directly
        maker_funds._SCANS.clear()
        maker_funds._SCANS[("dexnode", INTERACTIVE_ADDR)] = {"success": True, "bestblock": "00" * 32, "height": 100, "unspents": []}

    def tearDown(self):
        self.td.cleanup()

    def _args(self, **over):
        d = dict(
            node="dexnode",
            wallet="volume-taker",
            address=INTERACTIVE_ADDR,
            assets=self.assets_path,
            targets=self.targets_path,
            tickers="USDC.e,EURC.e",
            target_units=2.8,
            floor_units=1.4,
            reserve_units=1.0,
            splits=2,
            min_split_units=0.35,
            lock_file=self.lock_path,
            lock_wait_seconds=0.0,
            dry_run=False,
        )
        d.update(over)
        return argparse.Namespace(**d)

    def test_refuses_bad_wallet_ticker_targets_mismatch_and_nonfinite(self):
        with self.assertRaises(SystemExit):
            maker_funds.cmd_recycle_bridged(self._args(wallet="treasury2026"))
        with self.assertRaises(SystemExit):
            maker_funds.cmd_recycle_bridged(self._args(wallet="maker-bridged"))
        with self.assertRaises(SystemExit):
            maker_funds.cmd_recycle_bridged(self._args(address="tb1qwrongaddress000000000000000000000000"))
        with self.assertRaises(SystemExit):
            maker_funds.cmd_recycle_bridged(self._args(target_units=float("nan")))
        with self.assertRaises(SystemExit):
            maker_funds.cmd_recycle_bridged(self._args(reserve_units=-1.0))

        # Non-bridged ticker (even mixed with valid USDC.e) MUST be refused BEFORE any RPC
        with mock.patch.object(maker_funds, "rpc", side_effect=AssertionError("must validate tickers before RPC")):
            with self.assertRaises(SystemExit):
                maker_funds.cmd_recycle_bridged(self._args(tickers="tSEQ"))
            with self.assertRaises(SystemExit):
                maker_funds.cmd_recycle_bridged(self._args(tickers="USDC.e,tSEQ"))
            with self.assertRaises(SystemExit):
                maker_funds.cmd_recycle_bridged(self._args(tickers="USDX"))

    def test_refuses_spoofed_asset_id_bad_precision_or_aliased_asset(self):
        # Spoofed USDC.e ID (actually USDX)
        bad_id = os.path.join(self.td.name, "bad_id.txt")
        with open(bad_id, "w") as f:
            f.write(f"USDC.e USDC {USDX_ID} 6\nEURC.e EURC {EURC_ID} 6\n")
        with mock.patch.object(maker_funds, "rpc", side_effect=AssertionError("must reject spoofed ID before RPC")):
            with self.assertRaises(SystemExit):
                maker_funds.cmd_recycle_bridged(self._args(assets=bad_id))
        # Wrong precision (8 instead of 6)
        bad_prec = os.path.join(self.td.name, "bad_prec.txt")
        with open(bad_prec, "w") as f:
            f.write(f"USDC.e USDC {USDC_ID} 8\nEURC.e EURC {EURC_ID} 6\n")
        with mock.patch.object(maker_funds, "rpc", side_effect=AssertionError("must reject bad prec before RPC")):
            with self.assertRaises(SystemExit):
                maker_funds.cmd_recycle_bridged(self._args(assets=bad_prec))
        # Non-bridged row aliasing USDC.e ID
        bad_alias = os.path.join(self.td.name, "bad_alias.txt")
        with open(bad_alias, "w") as f:
            f.write(f"USDX USDX {USDC_ID} 8\nUSDC.e USDC {USDC_ID} 6\nEURC.e EURC {EURC_ID} 6\n")
        with mock.patch.object(maker_funds, "rpc", side_effect=AssertionError("must reject alias before RPC")):
            with self.assertRaises(SystemExit):
                maker_funds.cmd_recycle_bridged(self._args(assets=bad_alias))
        # Duplicate bridged ticker definition (even if second is canonical)
        dup_bridged = os.path.join(self.td.name, "dup.txt")
        with open(dup_bridged, "w") as f:
            f.write(f"USDC.e USDC {USDX_ID} 6\nUSDC.e USDC {USDC_ID} 6\nEURC.e EURC {EURC_ID} 6\n")
        with mock.patch.object(maker_funds, "rpc", side_effect=AssertionError("must reject duplicate ticker before RPC")):
            with self.assertRaises(SystemExit):
                maker_funds.cmd_recycle_bridged(self._args(assets=dup_bridged))

    def test_uppercase_asset_file_normalizes_to_canonical_lowercase(self):
        upper_assets = os.path.join(self.td.name, "upper.txt")
        with open(upper_assets, "w") as f:
            f.write(f"tSEQ SEQ {TSEQ_ID.upper()} 8\nUSDC.e USDC {USDC_ID.upper()} 6\nEURC.e EURC {EURC_ID.upper()} 6\n")
        def fake_rpc(node, method, params=None, wallet=None, timeout=60):
            if method == "listwallets":
                return ["volume-taker"]
            if method == "dumpassetlabels":
                return {"tSEQ": TSEQ_ID, "USDC.e": USDC_ID, "EURC.e": EURC_ID}
            if method == "listwallets":
                return ["volume-taker"]
            if method == "getaddressinfo":
                return {"ismine": False}
            if method == "getblockheader":
                return {"confirmations": 1}
            if method == "getbestblockhash":
                return "00" * 32
            if method == "listsinceblock":
                return {"transactions": []}
            if method == "listunspent":
                return [{"txid": "u1", "vout": 0, "asset": USDC_ID, "amount": 0.03, "spendable": True}]
            raise AssertionError(method)

        with mock.patch.object(maker_funds, "rpc", side_effect=fake_rpc), \
             mock.patch.object(maker_funds, "onchain_at", return_value=2_000_000):
            maker_funds.cmd_recycle_bridged(self._args(assets=upper_assets, tickers="USDC.e", dry_run=True))

    def test_dry_run_read_only_and_evicted_send_fails_closed_within_scope(self):
        def fake_rpc(node, method, params=None, wallet=None, timeout=60):
            if method == "listwallets":
                return ["volume-taker"]
            if method == "dumpassetlabels":
                return {"tSEQ": TSEQ_ID}
            if method == "listwallets":
                return ["volume-taker"]
            if method == "getaddressinfo":
                return {"ismine": False}
            if method == "getblockheader":
                return {"confirmations": 1}
            if method == "getbestblockhash":
                return "00" * 32
            if method == "listsinceblock":
                return {"transactions": [
                    {"category": "send", "address": INTERACTIVE_ADDR, "confirmations": 0, "abandoned": False, "txid": "ee" * 32, "asset": EURC_ID, "amount": -0.02},
                ]}
            if method == "getmempoolentry":
                raise RuntimeError("Transaction not in mempool")
            if method == "gettransaction":
                return {"confirmations": 0}
            if method == "listunspent":
                return []
            if method in ("loadwallet", "abandontransaction", "sendmany"):
                raise AssertionError(f"forbidden mutation RPC {method}")
            raise AssertionError(method)

        with mock.patch.object(maker_funds, "rpc", side_effect=fake_rpc), \
             mock.patch.object(maker_funds, "ensure_loaded", side_effect=AssertionError("dry-run must not call ensure_loaded")), \
             mock.patch.object(maker_funds, "onchain_at", return_value=100_000):
            # USDC.e-only dry-run ignores out-of-scope EURC.e evicted send and never calls loadwallet/abandontransaction
            maker_funds.cmd_recycle_bridged(self._args(tickers="USDC.e", dry_run=True))
            # EURC.e run sees in-scope evicted 0-conf send and fails closed WITHOUT calling abandontransaction
            with self.assertRaises(RuntimeError):
                maker_funds.cmd_recycle_bridged(self._args(tickers="EURC.e", dry_run=True))

    def test_reconciliation_rpc_error_fails_closed(self):
        def fake_rpc(node, method, params=None, wallet=None, timeout=60):
            if method == "listwallets":
                return ["volume-taker"]
            if method == "dumpassetlabels":
                return {"tSEQ": TSEQ_ID}
            if method == "getaddressinfo":
                return {"ismine": False}
            if method == "getblockheader":
                return {"confirmations": 1}
            if method == "getbestblockhash":
                return "00" * 32
            if method == "listsinceblock":
                return {"transactions": [
                    {"category": "send", "address": INTERACTIVE_ADDR, "confirmations": 0, "abandoned": False, "txid": "aa" * 32, "asset": USDC_ID, "amount": -0.02},
                ]}
            if method == "getmempoolentry":
                raise RuntimeError("RPC connection timed out")
            raise AssertionError(method)

        with mock.patch.object(maker_funds, "rpc", side_effect=fake_rpc), \
             mock.patch.object(maker_funds, "ensure_loaded", return_value="loaded"), \
             mock.patch.object(maker_funds, "onchain_at", return_value=100_000):
            with self.assertRaises(RuntimeError):
                maker_funds.cmd_recycle_bridged(self._args(tickers="USDC.e"))

    def test_fee_candidates_ranks_by_confirmed_value_and_excludes_bridged_by_label(self):
        def fake_rpc(node, method, params=None, wallet=None, timeout=60):
            if method == "getfeeexchangerates":
                # Low-rate dust USDX vs high-rate real tSEQ, plus a bridged EURC label
                return {USDX_ID: 0.01, TSEQ_ID: 100.0, EURC_ID: 999999.0}
            if method == "dumpassetlabels":
                return {"tSEQ": TSEQ_ID, "USDX": USDX_ID, "EURC.e": EURC_ID}
            raise AssertionError(method)

        utxos = [
            {"txid": "u1", "vout": 0, "asset": USDX_ID, "amount": 0.00001, "spendable": True},
            {"txid": "t1", "vout": 0, "asset": TSEQ_ID, "amount": 10.0, "spendable": True},
            {"txid": "e1", "vout": 0, "asset": EURC_ID, "amount": 50.0, "spendable": True},
        ]
        with mock.patch.object(maker_funds, "rpc", side_effect=fake_rpc):
            # Even if EURC_ID isn't in exclude_ids, its EURC.e label excludes it; tSEQ wins by confirmed*rate
            cands = maker_funds._fee_candidates_from_utxos("dexnode", utxos, set(), {USDC_ID})
            self.assertEqual([(c[0], c[1], c[2]) for c in cands], [("tSEQ", "tSEQ", TSEQ_ID), ("USDX", "USDX", USDX_ID)])

    def test_lock_contention_skips_cleanly(self):
        # Real cross-process lock coordination via flock -x (same primitive volume-takers uses for covenant takes)
        with open(self.lock_path, "wb"):
            pass
        proc = subprocess.Popen(["flock", "-x", self.lock_path, "sleep", "5"])
        try:
            # Wait briefly until flock child holds the lock
            deadline = time.monotonic() + 2.0
            while time.monotonic() < deadline:
                with open(self.lock_path, "rb") as probe:
                    try:
                        fcntl.flock(probe.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                        fcntl.flock(probe.fileno(), fcntl.LOCK_UN)
                        time.sleep(0.02)
                    except BlockingIOError:
                        break
            # scantxoutset runs outside lock, then wallet.lock contention skips before listunspent/send
            def pre_lock_only(node, method, params=None, wallet=None, timeout=60):
                if method == "dumpassetlabels":
                    return {"tSEQ": TSEQ_ID, "USDC.e": USDC_ID, "EURC.e": EURC_ID}
                if method == "getaddressinfo":
                    return {"ismine": False}
                raise AssertionError(f"must not call {method} while lock is held")
            with mock.patch.object(maker_funds, "rpc", side_effect=pre_lock_only), \
                 mock.patch.object(maker_funds, "ensure_loaded", return_value="loaded"), \
                 mock.patch.object(maker_funds, "onchain_at", return_value=100_000):
                maker_funds.cmd_recycle_bridged(self._args(lock_wait_seconds=0.0))
        finally:
            proc.terminate()
            proc.wait(timeout=5)

    def test_fee_fallback_from_unconfirmed_tseq_to_confirmed_usdx_and_prefers_small_coin(self):
        created_inputs = []
        fee_keys = []
        def fake_rpc(node, method, params=None, wallet=None, timeout=60):
            if method == "listwallets":
                return ["volume-taker"]
            if method == "dumpassetlabels":
                return {"tSEQ": TSEQ_ID, "USDX": USDX_ID, "USDC.e": USDC_ID, "EURC.e": EURC_ID}
            if method == "getaddressinfo":
                return {"ismine": False}
            if method == "getblockheader":
                return {"confirmations": 1}
            if method == "getbestblockhash":
                return "00" * 32
            if method == "listsinceblock":
                return {"transactions": []}
            if method == "listunspent":
                # ZERO confirmed tSEQ UTXOs; two confirmed USDX coins (0.05 small vs 500.0 huge)
                return [
                    {"txid": "r1", "vout": 0, "asset": USDC_ID, "amount": 0.01, "spendable": True},
                    {"txid": "s1", "vout": 0, "asset": USDC_ID, "amount": 0.02, "spendable": True},
                    {"txid": "usdx_huge", "vout": 0, "asset": USDX_ID, "amount": 500.0, "spendable": True},
                    {"txid": "usdx_small", "vout": 0, "asset": USDX_ID, "amount": 0.05, "spendable": True},
                ]
            if method == "getfeeexchangerates":
                return {TSEQ_ID: 100.0, USDX_ID: 1.0}
            if method == "createrawtransaction":
                created_inputs.append([x["txid"] for x in params[0]])
                return "raw_1"
            if method == "fundrawtransaction":
                fee_keys.append(params[1]["fee_asset"])
                return {"hex": "funded_1"}
            if method == "signrawtransactionwithwallet":
                return {"hex": "signed_1", "complete": True}
            if method == "sendrawtransaction":
                return "22" * 32
            raise AssertionError(method)

        with mock.patch.object(maker_funds, "rpc", side_effect=fake_rpc), \
             mock.patch.object(maker_funds, "ensure_loaded", return_value="loaded"), \
             mock.patch.object(maker_funds, "onchain_at", return_value=100_000):
            maker_funds.cmd_recycle_bridged(self._args(tickers="USDC.e", splits=1))
        # Must fall back to USDX (confirmed) and pick usdx_small (>= 10000 atoms) over usdx_huge
        self.assertEqual(fee_keys, ["USDX"])
        self.assertEqual(created_inputs, [["s1", "usdx_small"]])

    def test_ambiguous_broadcast_failure_stops_subsequent_tickers_without_reusing_fee_coin(self):
        created_assets = []
        created_inputs = []
        def fake_rpc(node, method, params=None, wallet=None, timeout=60):
            if method == "listwallets":
                return ["volume-taker"]
            if method == "dumpassetlabels":
                return {"tSEQ": TSEQ_ID, "USDC.e": USDC_ID, "EURC.e": EURC_ID}
            if method == "getaddressinfo":
                return {"ismine": False}
            if method == "getblockheader":
                return {"confirmations": 1}
            if method == "getbestblockhash":
                return "00" * 32
            if method == "listsinceblock":
                return {"transactions": []}
            if method == "listunspent":
                return [
                    {"txid": "r1", "vout": 0, "asset": USDC_ID, "amount": 0.01, "spendable": True},
                    {"txid": "s1", "vout": 0, "asset": USDC_ID, "amount": 0.02, "spendable": True},
                    {"txid": "er1", "vout": 0, "asset": EURC_ID, "amount": 0.01, "spendable": True},
                    {"txid": "es1", "vout": 0, "asset": EURC_ID, "amount": 0.02, "spendable": True},
                    # Two independent fee coins so EURC.e WOULD build a tx if global abort were missing!
                    {"txid": "f_one", "vout": 0, "asset": TSEQ_ID, "amount": 10.0, "spendable": True},
                    {"txid": "f_two", "vout": 0, "asset": TSEQ_ID, "amount": 20.0, "spendable": True},
                ]
            if method == "getfeeexchangerates":
                return {TSEQ_ID: 1.0}
            if method == "createrawtransaction":
                created_assets.append(params[1][0]["asset"])
                created_inputs.append([x["txid"] for x in params[0]])
                return "raw_1"
            if method == "fundrawtransaction":
                return {"hex": "funded_1"}
            if method == "signrawtransactionwithwallet":
                return {"hex": "signed_1", "complete": True}
            if method == "sendrawtransaction":
                raise RuntimeError("RPC socket timeout")
            raise AssertionError(method)

        with mock.patch.object(maker_funds, "rpc", side_effect=fake_rpc), \
             mock.patch.object(maker_funds, "ensure_loaded", return_value="loaded"), \
             mock.patch.object(maker_funds, "onchain_at", return_value=100_000):
            with self.assertRaises(SystemExit) as cm:
                maker_funds.cmd_recycle_bridged(self._args(tickers="USDC.e,EURC.e", splits=1))
            self.assertEqual(cm.exception.code, 1)
        # Ambiguous sendrawtransaction timeout on USDC.e MUST halt before EURC.e constructs any tx (even with f_two free!)
        self.assertEqual(created_assets, [USDC_ID])
        self.assertEqual(created_inputs, [["s1", "f_one"]])

    def test_malformed_sendrawtransaction_and_malformed_listsinceblock_fail_closed(self):
        # 1. sendrawtransaction returning None (no error) must fail closed and abort bundle 2
        created = []
        def fake_rpc_null_txid(node, method, params=None, wallet=None, timeout=60):
            if method == "listwallets":
                return ["volume-taker"]
            if method == "dumpassetlabels":
                return {"tSEQ": TSEQ_ID, "USDC.e": USDC_ID, "EURC.e": EURC_ID}
            if method == "getaddressinfo":
                return {"ismine": False}
            if method == "getblockheader":
                return {"confirmations": 1}
            if method == "getbestblockhash":
                return "00" * 32
            if method == "listsinceblock":
                return {"transactions": []}
            if method == "listunspent":
                return [
                    {"txid": "r1", "vout": 0, "asset": USDC_ID, "amount": 0.01, "spendable": True},
                    {"txid": "s1", "vout": 0, "asset": USDC_ID, "amount": 0.015, "spendable": True},
                    {"txid": "s2", "vout": 0, "asset": USDC_ID, "amount": 0.015, "spendable": True},
                    {"txid": "f1", "vout": 0, "asset": TSEQ_ID, "amount": 10.0, "spendable": True},
                    {"txid": "f2", "vout": 0, "asset": TSEQ_ID, "amount": 20.0, "spendable": True},
                ]
            if method == "getfeeexchangerates":
                return {TSEQ_ID: 1.0}
            if method == "createrawtransaction":
                created.append(params[0])
                return "raw_1"
            if method == "fundrawtransaction":
                return {"hex": "funded_1"}
            if method == "signrawtransactionwithwallet":
                return {"hex": "signed_1", "complete": True}
            if method == "sendrawtransaction":
                return None
            raise AssertionError(method)
        with mock.patch.object(maker_funds, "rpc", side_effect=fake_rpc_null_txid), \
             mock.patch.object(maker_funds, "ensure_loaded", return_value="loaded"), \
             mock.patch.object(maker_funds, "onchain_at", return_value=100_000):
            with self.assertRaises(SystemExit) as cm:
                maker_funds.cmd_recycle_bridged(self._args(tickers="USDC.e", splits=2))
            self.assertEqual(cm.exception.code, 1)
        self.assertEqual(len(created), 1)

        # 2. listsinceblock missing `transactions`, malformed category/address/abandoned/asset/txid/amount must raise RuntimeError
        for bad_res in (
            {},
            {"transactions": [{"category": "SEND", "address": INTERACTIVE_ADDR, "confirmations": 0, "asset": USDC_ID, "txid": "aa" * 32, "amount": -0.02}]},
            {"transactions": [{"category": "send", "address": " ", "confirmations": 0, "asset": USDC_ID, "txid": "aa" * 32, "amount": -0.02}]},
            {"transactions": [{"category": "send", "address": INTERACTIVE_ADDR + " ", "confirmations": 0, "asset": USDC_ID, "txid": "aa" * 32, "amount": -0.02}]},
            {"transactions": [{"category": "send", "address": INTERACTIVE_ADDR, "confirmations": 0, "abandoned": "false", "asset": USDC_ID, "txid": "aa" * 32, "amount": -0.02}]},
            {"transactions": [{"category": "send", "address": INTERACTIVE_ADDR, "confirmations": 0, "amount": -0.02}]},
            {"transactions": [{"category": "send", "address": INTERACTIVE_ADDR, "confirmations": 0, "asset": USDC_ID, "amount": -0.02}]},
            {"transactions": [{"category": "send", "address": INTERACTIVE_ADDR, "confirmations": 0, "asset": USDC_ID, "txid": "not-64-hex", "amount": -0.02}]},
            {"transactions": [{"category": "send", "address": INTERACTIVE_ADDR, "confirmations": 0, "asset": USDC_ID, "txid": "aa" * 32, "amount": 0}]},
            {"transactions": [{"category": "send", "address": INTERACTIVE_ADDR, "confirmations": 0, "asset": USDC_ID, "txid": "aa" * 32, "amount": 0.02}]},
        ):
            with mock.patch.object(maker_funds, "rpc", return_value=bad_res):
                with self.assertRaises(RuntimeError):
                    maker_funds._pending_mempool_sends_to("dexnode", "volume-taker", INTERACTIVE_ADDR, {USDC_ID}, since_block="00" * 32)

    def test_onchain_at_abort_and_bestblock_handoff(self):
        maker_funds._SCANS.clear()
        with mock.patch.object(maker_funds, "rpc", return_value={"success": False}):
            with self.assertRaises(RuntimeError):
                maker_funds.onchain_at("dexnode", INTERACTIVE_ADDR, USDC_ID)
        # Missing bestblock must fail closed instead of substituting getbestblockhash
        maker_funds._SCANS.clear()
        def missing_bestblock_rpc(node, method, params=None, wallet=None, timeout=60):
            if method == "dumpassetlabels":
                return {"tSEQ": TSEQ_ID, "USDC.e": USDC_ID, "EURC.e": EURC_ID}
            if method == "listwallets":
                return ["volume-taker"]
            if method == "getaddressinfo":
                return {"ismine": False}
            if method == "scantxoutset":
                return {"success": True, "height": 100, "unspents": []}
            raise AssertionError(method)
        with mock.patch.object(maker_funds, "rpc", side_effect=missing_bestblock_rpc):
            with self.assertRaises(SystemExit):
                maker_funds.cmd_recycle_bridged(self._args(tickers="USDC.e", dry_run=True))

        seen_since = []
        def fake_rpc(node, method, params=None, wallet=None, timeout=60):
            if method == "listwallets":
                return ["volume-taker"]
            if method == "dumpassetlabels":
                return {"tSEQ": TSEQ_ID, "USDC.e": USDC_ID, "EURC.e": EURC_ID}
            if method == "listwallets":
                return ["volume-taker"]
            if method == "getaddressinfo":
                return {"ismine": False}
            if method == "scantxoutset":
                return {"success": True, "bestblock": "ab" * 32, "height": 100, "unspents": [
                    {"asset": USDC_ID, "amount": 0.02, "height": 99}
                ]}
            if method == "getblockheader":
                return {"confirmations": 1}
            if method == "getbestblockhash":
                return "ab" * 32
            if method == "listsinceblock":
                seen_since.append(params[0])
                return {"transactions": []}
            if method == "listunspent":
                return []
            raise AssertionError(method)

        maker_funds._SCANS.clear()
        with mock.patch.object(maker_funds, "rpc", side_effect=fake_rpc):
            maker_funds.cmd_recycle_bridged(self._args(tickers="USDC.e", dry_run=True))
        self.assertEqual(seen_since, ["ab" * 32])

    def test_reorg_orphaned_scan_bestblock_triggers_rescan_outside_lock(self):
        scans = [
            {"success": True, "bestblock": "11" * 32, "height": 100, "unspents": []},
            {"success": True, "bestblock": "22" * 32, "height": 100, "unspents": [
                {"asset": USDC_ID, "amount": 0.02, "height": 99}
            ]},
        ]
        seen_since = []
        def fake_rpc(node, method, params=None, wallet=None, timeout=60):
            if method == "listwallets":
                return ["volume-taker"]
            if method == "dumpassetlabels":
                return {"tSEQ": TSEQ_ID, "USDC.e": USDC_ID, "EURC.e": EURC_ID}
            if method == "listwallets":
                return ["volume-taker"]
            if method == "getaddressinfo":
                return {"ismine": False}
            if method == "scantxoutset":
                return scans.pop(0)
            if method == "getblockheader":
                # First snapshot block was orphaned (confirmations=-1); second is on active chain
                return {"confirmations": -1 if params[0] == "11" * 32 else 1}
            if method == "getbestblockhash":
                return "22" * 32
            if method == "listsinceblock":
                seen_since.append(params[0])
                return {"transactions": []}
            if method == "listunspent":
                return []
            raise AssertionError(method)

        maker_funds._SCANS.clear()
        with mock.patch.object(maker_funds, "rpc", side_effect=fake_rpc):
            maker_funds.cmd_recycle_bridged(self._args(tickers="USDC.e", dry_run=True))
        self.assertEqual(seen_since, ["22" * 32])

    def test_mid_run_reorg_between_bundles_aborts_second_broadcast(self):
        hdr_calls = 0
        sent_txs = []
        def fake_rpc(node, method, params=None, wallet=None, timeout=60):
            nonlocal hdr_calls
            if method == "listwallets":
                return ["volume-taker"]
            if method == "dumpassetlabels":
                return {"tSEQ": TSEQ_ID, "USDC.e": USDC_ID, "EURC.e": EURC_ID}
            if method == "getaddressinfo":
                return {"ismine": False}
            if method == "getbestblockhash":
                # Wallet UTXOs include a coin confirmed in newer block B ("bb"*32) after scan block A ("00"*32)
                return "bb" * 32
            if method == "getblockheader":
                hdr_calls += 1
                # Block A ("00"*32) stays confirmed; block B ("bb"*32) is orphaned on bundle 2 check!
                if params[0] == "bb" * 32 and hdr_calls >= 4:
                    return {"confirmations": -1}
                return {"confirmations": 1}
            if method == "listsinceblock":
                return {"transactions": []}
            if method == "listunspent":
                return [
                    {"txid": "r1", "vout": 0, "asset": USDC_ID, "amount": 0.01, "spendable": True},
                    {"txid": "s1", "vout": 0, "asset": USDC_ID, "amount": 0.015, "spendable": True},
                    {"txid": "s2", "vout": 0, "asset": USDC_ID, "amount": 0.015, "spendable": True},
                    {"txid": "f1", "vout": 0, "asset": TSEQ_ID, "amount": 10.0, "spendable": True},
                    {"txid": "f2", "vout": 0, "asset": TSEQ_ID, "amount": 20.0, "spendable": True},
                ]
            if method == "getfeeexchangerates":
                return {TSEQ_ID: 1.0}
            if method == "createrawtransaction":
                return "raw_x"
            if method == "fundrawtransaction":
                return {"hex": "funded_x"}
            if method == "signrawtransactionwithwallet":
                return {"hex": "signed_x", "complete": True}
            if method == "sendrawtransaction":
                sent_txs.append(params[0])
                return ("%02x" % len(sent_txs)) * 32
            raise AssertionError(method)

        with mock.patch.object(maker_funds, "rpc", side_effect=fake_rpc), \
             mock.patch.object(maker_funds, "ensure_loaded", return_value="loaded"), \
             mock.patch.object(maker_funds, "onchain_at", return_value=100_000):
            with self.assertRaises(SystemExit) as cm:
                maker_funds.cmd_recycle_bridged(self._args(tickers="USDC.e", splits=2))
            self.assertEqual(cm.exception.code, 1)
        self.assertEqual(len(sent_txs), 1)

    def test_mined_0conf_send_counts_as_inflight_and_unstable_wallet_tip_fails_closed(self):
        # 1. 0-conf send mined between listsinceblock and getmempoolentry (gettransaction.confirmations=1)
        def fake_rpc_mined(node, method, params=None, wallet=None, timeout=60):
            if method == "listsinceblock":
                return {"transactions": [
                    {"category": "send", "address": INTERACTIVE_ADDR, "confirmations": 0, "abandoned": False, "txid": "dd" * 32, "asset": USDC_ID, "amount": -0.02},
                ]}
            if method == "getmempoolentry":
                raise RuntimeError("Transaction not in mempool")
            if method == "gettransaction":
                return {"confirmations": 1}
            raise AssertionError(method)
        with mock.patch.object(maker_funds, "rpc", side_effect=fake_rpc_mined):
            in_fl = maker_funds._pending_mempool_sends_to("dexnode", "volume-taker", INTERACTIVE_ADDR, {USDC_ID}, since_block="00" * 32)
        self.assertEqual(in_fl, {USDC_ID: 2_000_000})

        # 2. Tip changing between pre/post listunspent retries and fails closed if persistently unstable
        tip_seq = ["a1" * 32, "b1" * 32, "a2" * 32, "b2" * 32, "a3" * 32, "b3" * 32]
        def fake_rpc_unstable(node, method, params=None, wallet=None, timeout=60):
            if method == "dumpassetlabels":
                return {"tSEQ": TSEQ_ID, "USDC.e": USDC_ID, "EURC.e": EURC_ID}
            if method == "listwallets":
                return ["volume-taker"]
            if method == "getaddressinfo":
                return {"ismine": False}
            if method == "getblockheader":
                return {"confirmations": 1}
            if method == "listsinceblock":
                return {"transactions": []}
            if method == "getbestblockhash":
                return tip_seq.pop(0)
            if method == "listunspent":
                return []
            raise AssertionError(method)
        with mock.patch.object(maker_funds, "rpc", side_effect=fake_rpc_unstable), \
             mock.patch.object(maker_funds, "onchain_at", return_value=100_000):
            with self.assertRaises(SystemExit):
                maker_funds.cmd_recycle_bridged(self._args(tickers="USDC.e", dry_run=True))

    def test_mint_into_treasury_refuses_canonical_bridged_id_and_live_spender_guard(self):
        # Even if a corrupted assets file passes canonical USDC.e ID OR label "USDC.e" under mintable ticker USDX, mint refuses
        with mock.patch.object(maker_funds, "rpc", side_effect=AssertionError("must refuse bridged ID/label before RPC")):
            with self.assertRaises(SystemExit):
                maker_funds.mint_into_treasury("USDX", USDC_ID, 1.0)
            with self.assertRaises(SystemExit):
                maker_funds.mint_into_treasury("USDX", "USDC.e", 1.0)
        # Issuance record resolving to missing/mismatched asset must refuse before reissueasset
        def bad_issuance_rpc(node, method, params=None, wallet=None, timeout=60):
            if method == "listwallets":
                return [maker_funds.MINT_WALLET, maker_funds.TREASURY]
            if method == "listissuances":
                return [{"token": "aa" * 32, "isreissuance": False}]  # missing "asset"
            raise AssertionError(f"must not reach {method}")
        with mock.patch.object(maker_funds, "rpc", side_effect=bad_issuance_rpc):
            with self.assertRaises(SystemExit):
                maker_funds.mint_into_treasury("USDX", USDX_ID, 1.0)

        # Synthetic /proc tree with live orphaned seqob-cli covfill AND live covenant seqob-crosser targeting volume-taker
        fake_proc = os.path.join(self.td.name, "proc")
        p_live = os.path.join(fake_proc, "42424")
        p_crosser = os.path.join(fake_proc, "42426")
        p_zomb = os.path.join(fake_proc, "42425")
        os.makedirs(p_live)
        os.makedirs(p_crosser)
        os.makedirs(p_zomb)
        with open(os.path.join(p_live, "stat"), "w") as f:
            f.write("42424 (seqob-cli) S 1 42424 42424 0 -1\n")
        with open(os.path.join(p_live, "cmdline"), "wb") as f:
            f.write(b"/opt/lq1-seqdex/bin/seqob-cli\x00covfill\x00-seq-wallet\x00volume-taker\x00")
        with open(os.path.join(p_crosser, "stat"), "w") as f:
            f.write("42426 (seqob-crosser) S 1 42426 42426 0 -1\n")
        with open(os.path.join(p_crosser, "cmdline"), "wb") as f:
            f.write(b"/opt/lq1-seqdex/bin/seqob-crosser\x00-take\x00a/b\x00-take-families\x00covenant,samechain\x00-seq-wallet\x00volume-taker\x00")
        with open(os.path.join(p_zomb, "stat"), "w") as f:
            f.write("42425 (seqob-cli) Z 1 42425 42425 0 -1\n")
        with open(os.path.join(p_zomb, "cmdline"), "wb") as f:
            f.write(b"/opt/lq1-seqdex/bin/seqob-cli\x00covfill\x00-seq-wallet\x00volume-taker\x00")
        self.assertEqual(sorted(maker_funds._live_wallet_spenders("volume-taker", proc_root=fake_proc)), [42424, 42426])
        self.assertEqual(maker_funds._live_wallet_spenders("other-wallet", proc_root=fake_proc), [])
        # Missing proc_root OR malformed stat must fail closed (raise RuntimeError)
        with self.assertRaises(RuntimeError):
            maker_funds._live_wallet_spenders("volume-taker", proc_root=os.path.join(self.td.name, "no-proc"))
        p_bad = os.path.join(fake_proc, "42427")
        os.makedirs(p_bad)
        with open(os.path.join(p_bad, "stat"), "w") as f:
            f.write("truncated-no-paren")
        with open(os.path.join(p_bad, "cmdline"), "wb") as f:
            f.write(b"/opt/bin/seqob-cli\x00covfill\x00-seq-wallet\x00other-wallet\x00")
        with self.assertRaises(RuntimeError):
            maker_funds._live_wallet_spenders("other-wallet", proc_root=fake_proc)
        # Confidential outputs (assetcommitment/amountcommitment) are skipped safely; malformed unspents still fail closed
        maker_funds._SCANS.clear()
        with mock.patch.object(maker_funds, "rpc", return_value={"success": True, "bestblock": "00" * 32, "height": 100, "unspents": [
            {"assetcommitment": "0a" * 33, "amountcommitment": "08" * 33, "height": 99},
            {"asset": USDC_ID, "amount": 0.02, "height": 99},
        ]}):
            self.assertEqual(maker_funds.onchain_at("dexnode", INTERACTIVE_ADDR, USDC_ID), 2_000_000)
        maker_funds._SCANS.clear()
        with mock.patch.object(maker_funds, "rpc", return_value={"success": True, "bestblock": "00" * 32, "unspents": [{"amount": 0.03}]}):
            with self.assertRaises(RuntimeError):
                maker_funds.onchain_at("dexnode", INTERACTIVE_ADDR, USDC_ID)
        maker_funds._SCANS[("dexnode", INTERACTIVE_ADDR)] = {"success": True, "bestblock": "00" * 32, "height": 100, "unspents": []}

        # When _live_wallet_spenders reports a live covfill inside wallet.lock, cmd_recycle_bridged skips cleanly
        def pre_lock_only(node, method, params=None, wallet=None, timeout=60):
            if method == "dumpassetlabels":
                return {"tSEQ": TSEQ_ID, "USDC.e": USDC_ID, "EURC.e": EURC_ID}
            if method == "getaddressinfo":
                return {"ismine": False}
            if method == "getblockheader":
                return {"confirmations": 1}
            raise AssertionError(f"must skip before {method} when orphaned covfill is live")
        with mock.patch.object(maker_funds, "rpc", side_effect=pre_lock_only), \
             mock.patch.object(maker_funds, "ensure_loaded", return_value="loaded"), \
             mock.patch.object(maker_funds, "onchain_at", return_value=100_000), \
             mock.patch.object(maker_funds, "_live_wallet_spenders", return_value=[42424]):
            maker_funds.cmd_recycle_bridged(self._args(tickers="USDC.e"))

    def test_small_fee_coin_retries_larger_coin_of_same_asset_before_fallback(self):
        created_inputs = []
        def fake_rpc(node, method, params=None, wallet=None, timeout=60):
            if method == "listwallets":
                return ["volume-taker"]
            if method == "dumpassetlabels":
                return {"tSEQ": TSEQ_ID, "USDC.e": USDC_ID, "EURC.e": EURC_ID}
            if method == "getaddressinfo":
                return {"ismine": False}
            if method == "getblockheader":
                return {"confirmations": 1}
            if method == "getbestblockhash":
                return "00" * 32
            if method == "listsinceblock":
                return {"transactions": []}
            if method == "listunspent":
                return [
                    {"txid": "r1", "vout": 0, "asset": USDC_ID, "amount": 0.01, "spendable": True},
                    {"txid": "s1", "vout": 0, "asset": USDC_ID, "amount": 0.02, "spendable": True},
                    {"txid": "tseq_small", "vout": 0, "asset": TSEQ_ID, "amount": 0.0001, "spendable": True},
                    {"txid": "tseq_big", "vout": 0, "asset": TSEQ_ID, "amount": 100.0, "spendable": True},
                ]
            if method == "getfeeexchangerates":
                return {TSEQ_ID: 1.0}
            if method == "createrawtransaction":
                ids = [x["txid"] for x in params[0]]
                created_inputs.append(ids)
                return "raw_" + ids[-1]
            if method == "fundrawtransaction":
                if params[0] == "raw_tseq_small":
                    raise RuntimeError("Insufficient funds")
                return {"hex": "funded_" + params[0]}
            if method == "signrawtransactionwithwallet":
                return {"hex": "signed_" + params[0], "complete": True}
            if method == "sendrawtransaction":
                return "33" * 32
            raise AssertionError(method)

        with mock.patch.object(maker_funds, "rpc", side_effect=fake_rpc), \
             mock.patch.object(maker_funds, "ensure_loaded", return_value="loaded"), \
             mock.patch.object(maker_funds, "onchain_at", return_value=100_000):
            maker_funds.cmd_recycle_bridged(self._args(tickers="USDC.e", splits=1))
        self.assertEqual(created_inputs, [["s1", "tseq_small"], ["s1", "tseq_big"]])

    def test_acquire_wallet_lock_sets_0644_under_restrictive_umask_and_rejects_fifo(self):
        lock_new = os.path.join(self.td.name, "umask077.lock")
        old_umask = os.umask(0o077)
        try:
            fh = maker_funds._acquire_wallet_lock(lock_new, wait_seconds=0.0)
            self.assertIsNotNone(fh)
            fh.close()
        finally:
            os.umask(old_umask)
        self.assertEqual(os.stat(lock_new).st_mode & 0o777, 0o644)

        fifo_path = os.path.join(self.td.name, "evil.fifo")
        os.mkfifo(fifo_path)
        with self.assertRaises(RuntimeError):
            maker_funds._acquire_wallet_lock(fifo_path, wait_seconds=0.0)

    def test_caps_splits_to_available_confirmed_fee_utxos(self):
        created_inputs = []
        def fake_rpc(node, method, params=None, wallet=None, timeout=60):
            if method == "listwallets":
                return ["volume-taker"]
            if method == "dumpassetlabels":
                return {"tSEQ": TSEQ_ID, "USDC.e": USDC_ID, "EURC.e": EURC_ID}
            if method == "getaddressinfo":
                return {"ismine": False}
            if method == "getblockheader":
                return {"confirmations": 1}
            if method == "getbestblockhash":
                return "00" * 32
            if method == "listsinceblock":
                return {"transactions": []}
            if method == "listunspent":
                return [
                    {"txid": "r1", "vout": 0, "asset": USDC_ID, "amount": 0.01, "spendable": True},
                    {"txid": "s1", "vout": 0, "asset": USDC_ID, "amount": 0.015, "spendable": True},
                    {"txid": "s2", "vout": 0, "asset": USDC_ID, "amount": 0.015, "spendable": True},
                    # Only ONE confirmed tSEQ fee coin -> must cap to 1 tx instead of chaining fee change!
                    {"txid": "fee1", "vout": 0, "asset": TSEQ_ID, "amount": 10.0, "spendable": True},
                ]
            if method == "getfeeexchangerates":
                return {TSEQ_ID: 1.0}
            if method == "getbalances":
                return {"mine": {"trusted": {"tSEQ": 10.0}}}
            if method == "createrawtransaction":
                created_inputs.append([x["txid"] for x in params[0]])
                return "raw_1"
            if method == "fundrawtransaction":
                self.assertEqual(params[1]["add_inputs"], False)
                self.assertEqual(params[1]["lockUnspents"], False)
                return {"hex": "funded_1"}
            if method == "signrawtransactionwithwallet":
                return {"hex": "signed_1", "complete": True}
            if method == "sendrawtransaction":
                return "44" * 32
            raise AssertionError(method)

        with mock.patch.object(maker_funds, "rpc", side_effect=fake_rpc), \
             mock.patch.object(maker_funds, "ensure_loaded", return_value="loaded"), \
             mock.patch.object(maker_funds, "onchain_at", return_value=100_000):
            maker_funds.cmd_recycle_bridged(self._args(tickers="USDC.e", splits=4))
        # Single consolidated tx using s1+s2 and the lone confirmed fee1 coin
        self.assertEqual(created_inputs, [["s1", "s2", "fee1"]])

    def test_disjoint_raw_txs_preserve_reserve_count_live_mempool_and_fail_on_broadcast_reject(self):
        created_inputs = []
        fee_assets = []
        mempool = {"cc" * 32: True}

        def fake_rpc(node, method, params=None, wallet=None, timeout=60):
            if method == "listwallets":
                return ["volume-taker"]
            if method == "dumpassetlabels":
                return {"tSEQ": TSEQ_ID}
            if method == "getaddressinfo":
                return {"ismine": False}
            if method == "getblockheader":
                return {"confirmations": 1}
            if method == "getbestblockhash":
                return "00" * 32
            if method == "listsinceblock":
                return {"transactions": [
                    {"category": "send", "address": INTERACTIVE_ADDR, "confirmations": 0, "abandoned": True, "txid": "ab" * 32, "asset": USDC_ID, "amount": -0.02},
                    {"category": "send", "address": INTERACTIVE_ADDR, "confirmations": 0, "abandoned": False, "txid": "cc" * 32, "asset": EURC_ID, "amount": -0.015},
                ]}
            if method == "getmempoolentry":
                txid = params[0]
                if txid in mempool:
                    return {"fees": {}}
                raise RuntimeError("Transaction not in mempool")
            if method == "listunspent":
                return [
                    {"txid": "r1", "vout": 0, "asset": USDC_ID, "amount": 0.01, "spendable": True},
                    {"txid": "s1", "vout": 0, "asset": USDC_ID, "amount": 0.015, "spendable": True},
                    {"txid": "s2", "vout": 0, "asset": USDC_ID, "amount": 0.015, "spendable": True},
                    # Give EURC.e TWO confirmed coins so it WOULD send if in-flight accounting failed!
                    {"txid": "e1", "vout": 0, "asset": EURC_ID, "amount": 0.01, "spendable": True},
                    {"txid": "e2", "vout": 0, "asset": EURC_ID, "amount": 0.02, "spendable": True},
                    # Two confirmed tSEQ fee coins -> each disjoint tx gets its own confirmed fee input
                    {"txid": "f1", "vout": 0, "asset": TSEQ_ID, "amount": 60.0, "spendable": True},
                    {"txid": "f2", "vout": 0, "asset": TSEQ_ID, "amount": 40.0, "spendable": True},
                ]
            if method == "getfeeexchangerates":
                return {EURC_ID: 1.0, TSEQ_ID: 1.0}
            if method == "getbalances":
                return {"mine": {"trusted": {"tSEQ": 100.0, EURC_ID: 999.0}}}
            if method == "createrawtransaction":
                self.assertEqual(params[1][0]["asset"], USDC_ID)
                created_inputs.append([x["txid"] for x in params[0]])
                return "raw_%d" % len(created_inputs)
            if method == "fundrawtransaction":
                fee_assets.append(params[1]["fee_asset"])
                self.assertEqual(params[1]["lockUnspents"], False)
                self.assertEqual(params[1]["add_inputs"], False)
                return {"hex": "funded_" + params[0]}
            if method == "signrawtransactionwithwallet":
                return {"hex": "signed_" + params[0], "complete": True}
            if method == "sendrawtransaction":
                if len(created_inputs) == 1:
                    return "11" * 32
                raise RuntimeError("min relay fee not met")
            if method in ("lockunspent", "sendmany", "abandontransaction"):
                raise AssertionError(f"should not use {method}")
            raise AssertionError(f"unexpected RPC {method}")

        with mock.patch.object(maker_funds, "rpc", side_effect=fake_rpc), \
             mock.patch.object(maker_funds, "ensure_loaded", return_value="loaded"), \
             mock.patch.object(maker_funds, "onchain_at", return_value=100_000):
            with self.assertRaises(SystemExit) as cm:
                maker_funds.cmd_recycle_bridged(self._args(tickers="USDC.e,USDC.e,EURC.e"))
            self.assertEqual(cm.exception.code, 1)

        # Deduplicated USDC.e built 2 disjoint confirmed-input txs (smallest-first fee coins f2 then f1), NEVER touching reserve r1
        self.assertEqual(created_inputs, [["s1", "f2"], ["s2", "f1"]])
        self.assertEqual(fee_assets, ["tSEQ", "tSEQ"])

    def test_thresholds_scale_from_consumer_need_and_keep_eurc_defaults(self):
        need = {"USDC.e": 2000}
        # USDC.e scales from need=2000; EURC.e keeps legacy defaults
        self.assertEqual(maker_funds.recycle_bridged_thresholds("USDC.e", need), (2000.0, 1000.0, 15.0))
        self.assertEqual(maker_funds.recycle_bridged_thresholds("EURC.e", need), (3.0, 1.8, 0.35))
        # Explicit overrides win, and partial --target-units override scales default floor to 0.5*target
        self.assertEqual(maker_funds.recycle_bridged_thresholds("USDC.e", need, 10.0, 5.0, 1.0), (10.0, 5.0, 1.0))
        self.assertEqual(maker_funds.recycle_bridged_thresholds("USDC.e", need, target_override=500.0), (500.0, 250.0, 15.0))
        for bad in (0, -1, True, float("inf"), float("nan"), "2000", 10 ** 400, 1e303):
            with self.assertRaises(ValueError):
                maker_funds.recycle_bridged_thresholds("USDC.e", {"USDC.e": bad})

        # End-to-end dry-run: held=4.45 USDC.e (>= legacy 1.8, < scaled 1000.0) MUST recycle when wallet holds surplus
        with open(self.targets_path, "w") as f:
            json.dump({"consumers": {"volume-taker-interactive": {"address": INTERACTIVE_ADDR, "need": {"USDC.e": 2000}}}}, f)

        def fake_rpc(node, method, params=None, wallet=None):
            if method == "dumpassetlabels":
                return {"USDC.e": USDC_ID, "EURC.e": EURC_ID, "tSEQ": TSEQ_ID, "USDX": USDX_ID}
            if method == "getblockheader":
                return {"confirmations": 1}
            if method == "getaddressinfo":
                return {"ismine": False}
            if method == "listwallets":
                return ["volume-taker"]
            if method == "getbestblockhash":
                return "00" * 32
            if method == "listsinceblock":
                return {"transactions": []}
            if method == "listunspent":
                return [
                    {"txid": "r1", "vout": 0, "asset": USDC_ID, "amount": 0.01, "spendable": True},
                    {"txid": "s1", "vout": 0, "asset": USDC_ID, "amount": 0.20, "spendable": True},
                    {"txid": "s2", "vout": 0, "asset": USDC_ID, "amount": 0.20, "spendable": True},
                ]
            raise AssertionError(f"unexpected RPC {method}")

        import io, contextlib
        buf = io.StringIO()
        with mock.patch.object(maker_funds, "rpc", side_effect=fake_rpc), \
             mock.patch.object(maker_funds, "onchain_at", return_value=4_450_000), \
             contextlib.redirect_stdout(buf):
            maker_funds.cmd_recycle_bridged(self._args(
                tickers="USDC.e",
                target_units=None,
                floor_units=None,
                min_split_units=None,
                reserve_units=0.8,
                dry_run=True,
            ))
        out = buf.getvalue()
        self.assertIn("would move 40000000 atoms", out)
        self.assertNotIn("enough", out)

        # In-flight send from maker-bridged is counted so fund + recycle-bridged do not double-fund
        def fake_rpc_mb(node, method, params=None, wallet=None):
            if method == "listwallets":
                return ["volume-taker", "maker-bridged"]
            if method == "listsinceblock" and wallet == "maker-bridged":
                return {"transactions": [{"category": "send", "address": INTERACTIVE_ADDR, "asset": USDC_ID, "amount": -19.9555, "fee": 0, "confirmations": 0, "txid": "aa" * 32}]}
            if method == "getmempoolentry":
                return {"height": 100}
            return fake_rpc(node, method, params, wallet)

        buf2 = io.StringIO()
        with mock.patch.object(maker_funds, "rpc", side_effect=fake_rpc_mb), \
             mock.patch.object(maker_funds, "onchain_at", return_value=4_450_000), \
             contextlib.redirect_stdout(buf2):
            maker_funds.cmd_recycle_bridged(self._args(
                tickers="USDC.e",
                target_units=None,
                floor_units=None,
                min_split_units=None,
                reserve_units=0.8,
                dry_run=True,
            ))
        self.assertIn("enough", buf2.getvalue())


if __name__ == "__main__":
    unittest.main()
