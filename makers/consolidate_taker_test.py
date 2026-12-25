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

USDC_ID = "9121a8204fda7aab6108b8e09b3a07aa5b7858df7b536393a5a8d636801aebfa"
EURC_ID = "d1bb6f4d0d12dde93405c23da8da38c6d00270930d75b7cdcb91ad8f0646efef"
TSEQ_ID = "c8eccacf0953e1931cd31e434d8319101cc36e6c38b0e2104d8687552fae3e40"
USDX_ID = "2a515539da5e6a60caa7766ecd65bac0c10d15717ddd2088844ba58f4d04b9de"
GOLD_ID = "3a0f9192219db59f8d7f87d93ac6311095dfe1255d149727b87baaa7d2cc71a1"
INTERACTIVE_ADDR = "tb1qh8ascmx88q7wq04hm9ky9at8mw5vvqd0uhyyk8"
INTERACTIVE_SPK = "0014b9fb0c6cc7383ce03eb7d96c42f567dba8c601af"
TEST_PRIV_HEX = "11" * 32


def _make_utxos(aid, count, amount=1.0, prefix="u"):
    return [{"txid": f"{prefix}{i:062x}"[:64], "vout": 0, "asset": aid, "amount": amount, "spendable": True, "safe": True}
            for i in range(count)]


def _assert_unique_addr_asset(outputs):
    """Mirror Elements createrawtransaction's rule: forbid duplicate (address, asset) outputs."""
    seen = set()
    for out in outputs:
        if "fee" in out:
            continue
        aid = out.get("asset")
        for k in out:
            if k == "asset":
                continue
            pair = (k, aid)
            if pair in seen:
                raise RuntimeError(f"Invalid parameter, duplicated address and asset: {k} {aid}")
            seen.add(pair)


class ConsolidatePlanTest(unittest.TestCase):
    def test_noop_below_thresholds(self):
        utxos = {
            USDX_ID: _make_utxos(USDX_ID, 25, 10.0, "a"),
            GOLD_ID: _make_utxos(GOLD_ID, 25, 0.5, "b"),
            TSEQ_ID: _make_utxos(TSEQ_ID, 25, 100.0, "c"),
            USDC_ID: _make_utxos(USDC_ID, 6, 0.005, "d"),
        }
        plan = maker_funds.consolidate_plan(utxos, max_total_utxos=160, max_asset_utxos=30)
        self.assertEqual(plan, {})

    def test_triggers_on_single_asset_over_30_even_when_total_under_160(self):
        utxos = {
            USDX_ID: _make_utxos(USDX_ID, 35, 10.0, "a"),
            GOLD_ID: _make_utxos(GOLD_ID, 12, 0.5, "b"),
        }
        plan = maker_funds.consolidate_plan(
            utxos,
            max_total_utxos=160,
            max_asset_utxos=30,
            default_target_outputs=8,
            keep_confirmed_by_asset={USDX_ID: 2, GOLD_ID: 2},
        )
        self.assertEqual(list(plan.keys()), [USDX_ID])
        self.assertEqual(len(plan[USDX_ID]), 1)
        batch_utxos, out_n = plan[USDX_ID][0]
        # 2 largest kept untouched, 33 consolidated into 6 outputs -> total 8
        self.assertEqual(len(batch_utxos), 33)
        self.assertEqual(out_n, 6)

    def test_triggers_on_total_over_160_and_batches_large_assets_evenly(self):
        utxos = {
            USDX_ID: _make_utxos(USDX_ID, 250, 10.0, "a"),
            GOLD_ID: _make_utxos(GOLD_ID, 20, 0.5, "b"),
            USDC_ID: _make_utxos(USDC_ID, 6, 0.005, "c"),
        }
        plan = maker_funds.consolidate_plan(
            utxos,
            max_total_utxos=160,
            max_asset_utxos=30,
            target_outputs_by_asset={USDC_ID: 4},
            default_target_outputs=8,
            max_inputs_per_tx=100,
            keep_confirmed_by_asset={USDX_ID: 2, GOLD_ID: 2, USDC_ID: 1},
        )
        self.assertEqual(set(plan.keys()), {USDX_ID, GOLD_ID, USDC_ID})
        # USDX: 2 kept, 248 split across 3 balanced batches (83, 83, 82) -> 2+2+2=6 outputs (+2 kept = 8)
        self.assertEqual([len(b) for b, _ in plan[USDX_ID]], [83, 83, 82])
        self.assertEqual([o for _, o in plan[USDX_ID]], [2, 2, 2])
        # GOLD: 2 kept, 18 -> 6 outputs
        self.assertEqual([(len(b), o) for b, o in plan[GOLD_ID]], [(18, 6)])
        # USDC.e: 1 kept, 5 -> 3 outputs (+1 kept = 4)
        self.assertEqual([(len(b), o) for b, o in plan[USDC_ID]], [(5, 3)])

    def test_skips_dust_inputs_and_preserves_bridged_reserve(self):
        # 50 non-dust + 5 dust USDC.e coins; reserve 0.8 units (= 800,000 atoms = 0.008 node units)
        utxos = {
            USDC_ID: (
                [{"txid": "r" * 64, "vout": 0, "asset": USDC_ID, "amount": 0.01}]
                + _make_utxos(USDC_ID, 40, 0.0005, "e")
                + _make_utxos(USDC_ID, 5, 0.000001, "z")  # 100 atoms < 546 dust
            )
        }
        plan = maker_funds.consolidate_plan(
            utxos,
            max_total_utxos=160,
            max_asset_utxos=30,
            target_outputs_by_asset={USDC_ID: 4},
            min_utxo_atoms=546,
            keep_reserve_atoms_by_asset={USDC_ID: 800_000},
        )
        self.assertEqual(list(plan.keys()), [USDC_ID])
        batch_utxos, out_n = plan[USDC_ID][0]
        # Dust (5) skipped, reserve coin ("r"*64) kept untouched, 40 surplus consolidated into 3 outputs
        self.assertEqual(len(batch_utxos), 40)
        self.assertEqual(out_n, 3)
        self.assertNotIn("r" * 64, {u["txid"] for u in batch_utxos})

    def test_fragmented_bridged_reserve_is_never_dropped(self):
        # 35 coins of 0.05 USDC.e (50,000 atoms = 0.0005 node units) with 0.80 reserve (800,000 atoms):
        # requires 16 coins to cover 0.80 reserve; must keep ALL 16 confirmed untouched and
        # consolidate the remaining 19 surplus coins (never dropping confirmed reserve below 0.80).
        utxos = {USDC_ID: _make_utxos(USDC_ID, 35, 0.0005, "m")}
        plan, kept_ops = maker_funds._consolidate_plan_with_kept(
            utxos,
            max_total_utxos=160,
            max_asset_utxos=30,
            target_outputs_by_asset={USDC_ID: 4},
            min_utxo_atoms=546,
            keep_reserve_atoms_by_asset={USDC_ID: 800_000},
        )
        self.assertEqual(list(plan.keys()), [USDC_ID])
        spent_ids = {u["txid"] for b, _ in plan[USDC_ID] for u in b}
        untouched = [u for u in utxos[USDC_ID] if u["txid"] not in spent_ids]
        untouched_atoms = sum(int(round(u["amount"] * maker_funds.NODE_ATOMS)) for u in untouched)
        self.assertGreaterEqual(untouched_atoms, 800_000)
        self.assertEqual(len(kept_ops), 16)
        self.assertEqual(len(spent_ids), 19)
        self.assertEqual(plan[USDC_ID][0][1], 1)


class CmdConsolidateTakerTest(unittest.TestCase):
    def setUp(self):
        self.td = tempfile.TemporaryDirectory()
        self.assets_path = os.path.join(self.td.name, "assets.txt")
        with open(self.assets_path, "w") as f:
            f.write(f"tSEQ SEQ {TSEQ_ID} 8\n")
            f.write(f"USDX USDX {USDX_ID} 8\n")
            f.write(f"GOLD GOLD {GOLD_ID} 8\n")
            f.write(f"USDC.e USDC {USDC_ID} 6\n")
            f.write(f"EURC.e EURC {EURC_ID} 6\n")
        self.targets_path = os.path.join(self.td.name, "targets.json")
        with open(self.targets_path, "w") as f:
            json.dump({"consumers": {"volume-taker-interactive": {"address": INTERACTIVE_ADDR}}}, f)
        self.lock_path = os.path.join(self.td.name, "wallet.lock")
        self.key_path = os.path.join(self.td.name, "volume-taker.key")
        with open(self.key_path, "w") as f:
            f.write(f"priv {TEST_PRIV_HEX}\nblinding {'22' * 32}\n")
        maker_funds._SCANS.clear()

    def tearDown(self):
        self.td.cleanup()

    def _args(self, **over):
        d = dict(
            node="dexnode",
            wallet="volume-taker",
            address=INTERACTIVE_ADDR,
            assets=self.assets_path,
            targets=self.targets_path,
            key_file=self.key_path,
            lock_file=self.lock_path,
            lock_wait_seconds=0.0,
            max_total_utxos=160,
            max_asset_utxos=30,
            core_outputs=8,
            bridged_outputs=4,
            max_inputs_per_tx=100,
            min_utxo_atoms=546,
            bridged_reserve_units=0.8,
            dry_run=False,
        )
        d.update(over)
        return argparse.Namespace(**d)

    def test_refuses_bad_wallet_address_and_symlink_key(self):
        with self.assertRaises(SystemExit):
            maker_funds.cmd_consolidate_taker(self._args(wallet="treasury2026"))
        with self.assertRaises(SystemExit):
            maker_funds.cmd_consolidate_taker(self._args(wallet="maker-bridged"))
        with self.assertRaises(SystemExit):
            maker_funds.cmd_consolidate_taker(self._args(address="tb1qwrongaddress000000000000000000000000"))
        sym = os.path.join(self.td.name, "sym.key")
        os.symlink(self.key_path, sym)
        with self.assertRaises(SystemExit):
            maker_funds.cmd_consolidate_taker(self._args(key_file=sym))

    def test_lock_contention_skips_cleanly(self):
        with open(self.lock_path, "wb"):
            pass
        proc = subprocess.Popen(["flock", "-x", self.lock_path, "sleep", "5"])
        try:
            deadline = time.monotonic() + 2.0
            while time.monotonic() < deadline:
                with open(self.lock_path, "rb") as probe:
                    try:
                        fcntl.flock(probe.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                        fcntl.flock(probe.fileno(), fcntl.LOCK_UN)
                        time.sleep(0.02)
                    except BlockingIOError:
                        break
            def pre_lock_only(node, method, params=None, wallet=None, timeout=60):
                if method == "dumpassetlabels":
                    return {"tSEQ": TSEQ_ID, "GOLD": GOLD_ID, "USDX": USDX_ID, "USDC.e": USDC_ID, "EURC.e": EURC_ID}
                if method == "getaddressinfo":
                    return {"ismine": False}
                if method == "validateaddress":
                    return {"isvalid": True, "scriptPubKey": INTERACTIVE_SPK}
                if method == "scantxoutset":
                    return {"success": True, "bestblock": "aa" * 32, "height": 100, "unspents": []}
                raise AssertionError(f"must not call {method} while lock is held")
            with mock.patch.object(maker_funds, "rpc", side_effect=pre_lock_only), \
                 mock.patch.object(maker_funds, "ensure_loaded", return_value="loaded"):
                maker_funds.cmd_consolidate_taker(self._args(lock_wait_seconds=0.0))
        finally:
            proc.terminate()
            proc.wait(timeout=5)

    def test_orphan_lift_spender_guard_ignores_pureln_and_matches_samechain(self):
        fake_proc = os.path.join(self.td.name, "proc")
        # 1. pureln crosser carrying shared -taker-key-file MUST NOT block consolidation
        p_pln = os.path.join(fake_proc, "51514")
        os.makedirs(p_pln)
        with open(os.path.join(p_pln, "stat"), "w") as f:
            f.write("51514 (seqob-crosser) S 1 51514 51514 0 -1\n")
        with open(os.path.join(p_pln, "cmdline"), "wb") as f:
            f.write(b"/opt/lq1-seqdex/bin/seqob-crosser\x00-take\x00a/b\x00-take-families\x00pureln\x00-taker-key-file\x00" + self.key_path.encode() + b"\x00")
        self.assertEqual(maker_funds._live_key_spenders(self.key_path, proc_root=fake_proc), [])

        # 2. seqob-cli lift carrying -taker-key-file MUST match
        p_lift = os.path.join(fake_proc, "51515")
        os.makedirs(p_lift)
        with open(os.path.join(p_lift, "stat"), "w") as f:
            f.write("51515 (seqob-cli) S 1 51515 51515 0 -1\n")
        with open(os.path.join(p_lift, "cmdline"), "wb") as f:
            f.write(b"/opt/lq1-seqdex/bin/seqob-cli\x00lift\x00-taker-key-file\x00" + self.key_path.encode() + b"\x00")
        self.assertEqual(maker_funds._live_key_spenders(self.key_path, proc_root=fake_proc), [51515])

        # 3. samechain crosser carrying -taker-key-file MUST match
        p_sc = os.path.join(fake_proc, "51516")
        os.makedirs(p_sc)
        with open(os.path.join(p_sc, "stat"), "w") as f:
            f.write("51516 (seqob-crosser) S 1 51516 51516 0 -1\n")
        with open(os.path.join(p_sc, "cmdline"), "wb") as f:
            f.write(b"/opt/lq1-seqdex/bin/seqob-crosser\x00-take\x00a/b\x00-take-families\x00covenant,samechain\x00-taker-key-file\x00" + self.key_path.encode() + b"\x00")
        self.assertEqual(sorted(maker_funds._live_key_spenders(self.key_path, proc_root=fake_proc)), [51515, 51516])
        self.assertEqual(maker_funds._live_wallet_spenders("volume-taker", proc_root=fake_proc), [])

    def test_empty_key_file_skips_scantxoutset_and_consolidates_wallet(self):
        wallet_unspents = _make_utxos(GOLD_ID, 40, 0.2, "e")
        broadcasts = []
        addr_seq = 0

        def fake_rpc(node, method, params=None, wallet=None, timeout=60):
            nonlocal addr_seq
            if method == "scantxoutset":
                raise AssertionError("must not call scantxoutset when --key-file is empty in live mode")
            if method == "dumpassetlabels":
                return {"tSEQ": TSEQ_ID, "GOLD": GOLD_ID, "USDX": USDX_ID, "USDC.e": USDC_ID, "EURC.e": EURC_ID}
            if method == "getaddressinfo":
                return {"ismine": False}
            if method == "getbestblockhash":
                return "cc" * 32
            if method == "getblockheader":
                return {"confirmations": 2}
            if method == "listlockunspent":
                return []
            if method == "listunspent":
                return wallet_unspents
            if method == "getfeeexchangerates":
                return {"GOLD": 364670000000}
            if method == "getmempoolinfo":
                return {"mempoolminfee": 1e-6}
            if method == "getnetworkinfo":
                return {"relayfee": 1e-6}
            if method == "getnewaddress":
                addr_seq += 1
                return f"tb1qfresh{addr_seq:032d}"
            if method == "createrawtransaction":
                return "raw_w"
            if method == "fundrawtransaction":
                return {"hex": "funded_w"}
            if method == "signrawtransactionwithwallet":
                return {"hex": "signed_w", "complete": True}
            if method == "sendrawtransaction":
                txid = f"{len(broadcasts) + 1:064x}"
                broadcasts.append(txid)
                return txid
            raise AssertionError(f"unexpected RPC {method}")

        with mock.patch.object(maker_funds, "rpc", side_effect=fake_rpc), \
             mock.patch.object(maker_funds, "ensure_loaded", return_value="loaded"), \
             mock.patch.object(maker_funds, "_live_wallet_spenders", return_value=[]):
            maker_funds.cmd_consolidate_taker(self._args(key_file=""))
        self.assertEqual(len(broadcasts), 1)

    def test_wallet_subtract_fee_from_output_zero_avoids_dust(self):
        # 35 small tSEQ coins of 600 atoms each (total after keeping 2 = 33 * 600 = 19,800 atoms).
        # With est_fee around ~10,000 atoms (33 inputs, low rate), splitting into 6 outputs would
        # give splits[0]=3,300 < est_fee! Must cap outputs to 1 so splits[0] - est_fee >= 546.
        wallet_unspents = _make_utxos(TSEQ_ID, 35, 0.000006, "t")
        created_outputs = []

        def fake_rpc(node, method, params=None, wallet=None, timeout=60):
            if method == "dumpassetlabels":
                return {"tSEQ": TSEQ_ID, "GOLD": GOLD_ID, "USDX": USDX_ID, "USDC.e": USDC_ID, "EURC.e": EURC_ID}
            if method == "getaddressinfo":
                return {"ismine": False}
            if method == "getbestblockhash":
                return "dd" * 32
            if method == "getblockheader":
                return {"confirmations": 2}
            if method == "listlockunspent":
                return []
            if method == "listunspent":
                return wallet_unspents
            if method == "getfeeexchangerates":
                return {"tSEQ": 17500000}
            if method == "getmempoolinfo":
                return {"mempoolminfee": 1e-6}
            if method == "getnetworkinfo":
                return {"relayfee": 1e-6}
            if method == "getnewaddress":
                return "tb1qfresh00000000000000000000000000000001"
            if method == "createrawtransaction":
                created_outputs.append(params[1])
                return "raw_t"
            if method == "fundrawtransaction":
                return {"hex": "funded_t"}
            if method == "signrawtransactionwithwallet":
                return {"hex": "signed_t", "complete": True}
            if method == "sendrawtransaction":
                return "ee" * 32
            raise AssertionError(f"unexpected RPC {method}")

        with mock.patch.object(maker_funds, "rpc", side_effect=fake_rpc), \
             mock.patch.object(maker_funds, "ensure_loaded", return_value="loaded"), \
             mock.patch.object(maker_funds, "_live_wallet_spenders", return_value=[]):
            maker_funds.cmd_consolidate_taker(self._args(key_file=""))
        self.assertEqual(len(created_outputs), 1)
        # Must cap to 1 output so output[0] (19,800 atoms) easily covers est_fee (~10,300) + 546 dust
        self.assertEqual(len(created_outputs[0]), 1)

    def test_raw_utxos_over_limit_with_no_batches_logs_warning_not_ok(self):
        # 170 dust UTXOs (< 546 atoms) + 10 confidential UTXOs -> no consolidatable batches,
        # must log WARNING (never suppressed by `grep -vE ' ok$'`).
        raw_unspents = (
            _make_utxos(USDX_ID, 170, 0.000001, "z")
            + [{"assetcommitment": "0a" * 33, "amountcommitment": "08" * 33, "height": 99} for _ in range(10)]
        )
        def fake_rpc(node, method, params=None, wallet=None, timeout=60):
            if method == "dumpassetlabels":
                return {"tSEQ": TSEQ_ID, "GOLD": GOLD_ID, "USDX": USDX_ID, "USDC.e": USDC_ID, "EURC.e": EURC_ID}
            if method == "listwallets":
                return ["volume-taker"]
            if method == "getaddressinfo":
                return {"ismine": False}
            if method == "validateaddress":
                return {"isvalid": True, "scriptPubKey": INTERACTIVE_SPK}
            if method == "scantxoutset":
                return {"success": True, "bestblock": "bb" * 32, "height": 200, "unspents": raw_unspents}
            if method == "getblockheader":
                return {"confirmations": 2}
            if method == "getbestblockhash":
                return "bb" * 32
            if method == "listlockunspent":
                return []
            if method == "listunspent":
                return []
            if method == "getfeeexchangerates":
                return {"tSEQ": 17500000}
            if method == "getmempoolinfo":
                return {"mempoolminfee": 1e-6}
            if method == "getnetworkinfo":
                return {"relayfee": 1e-6}
            raise AssertionError(f"unexpected RPC {method}")

        import io
        from contextlib import redirect_stdout
        buf = io.StringIO()
        with mock.patch.object(maker_funds, "rpc", side_effect=fake_rpc), \
             mock.patch.object(maker_funds, "_live_key_spenders", return_value=[]), \
             mock.patch.object(maker_funds, "_live_wallet_spenders", return_value=[]), \
             redirect_stdout(buf):
            maker_funds.cmd_consolidate_taker(self._args(dry_run=True))
        out = buf.getvalue()
        self.assertIn("WARNING consolidate interactive", out)
        self.assertNotIn(" ok\n", out.splitlines()[0] + "\n")

    def test_external_fee_selection_skips_preserved_kept_coins(self):
        # Interactive address: 35 USDC.e + 40 GOLD (2 biggest GOLD kept: g_big1, g_big2; 38 smaller GOLD).
        # Bridged USDC.e consolidation MUST pick one of the non-kept GOLD coins as fee input,
        # NEVER g_big1 or g_big2!
        gold_big = [
            {"txid": "f1" * 32, "vout": 0, "asset": GOLD_ID, "amount": 50.0, "spendable": True, "safe": True},
            {"txid": "f2" * 32, "vout": 0, "asset": GOLD_ID, "amount": 40.0, "spendable": True, "safe": True},
        ]
        addr_unspents = _make_utxos(USDC_ID, 35, 0.001, "b") + gold_big + _make_utxos(GOLD_ID, 38, 0.05, "a")
        created_txs = []

        def fake_rpc(node, method, params=None, wallet=None, timeout=60):
            if method == "dumpassetlabels":
                return {"tSEQ": TSEQ_ID, "GOLD": GOLD_ID, "USDX": USDX_ID, "USDC.e": USDC_ID, "EURC.e": EURC_ID}
            if method == "getaddressinfo":
                return {"ismine": False}
            if method == "validateaddress":
                return {"isvalid": True, "scriptPubKey": INTERACTIVE_SPK}
            if method == "scantxoutset":
                return {"success": True, "bestblock": "bb" * 32, "height": 200, "unspents": addr_unspents}
            if method == "getblockheader":
                return {"confirmations": 2}
            if method == "getbestblockhash":
                return "bb" * 32
            if method == "listlockunspent":
                return []
            if method == "listunspent":
                return []
            if method == "getfeeexchangerates":
                return {"GOLD": 364670000000}
            if method == "getmempoolinfo":
                return {"mempoolminfee": 1e-6}
            if method == "getnetworkinfo":
                return {"relayfee": 1e-6}
            if method == "gettxout":
                return {"confirmations": 5, "value": 1.0}
            if method == "createrawtransaction":
                _assert_unique_addr_asset(params[1])
                created_txs.append(params[0])
                return f"raw_{len(created_txs)}"
            if method == "signrawtransactionwithkey":
                return {"hex": f"signed_{len(created_txs)}", "complete": True}
            if method == "testmempoolaccept":
                return [{"allowed": True, "vsize": 3000}]
            if method == "sendrawtransaction":
                return f"{len(created_txs):064x}"
            raise AssertionError(f"unexpected RPC {method}")

        with mock.patch.object(maker_funds, "rpc", side_effect=fake_rpc), \
             mock.patch.object(maker_funds, "ensure_loaded", return_value="loaded"), \
             mock.patch.object(maker_funds, "_live_key_spenders", return_value=[]), \
             mock.patch.object(maker_funds, "_live_wallet_spenders", return_value=[]):
            maker_funds.cmd_consolidate_taker(self._args())
        all_spent = {x["txid"] for tx_in in created_txs for x in tx_in}
        self.assertNotIn("f1" * 32, all_spent)
        self.assertNotIn("f2" * 32, all_spent)

    def test_interactive_and_wallet_consolidation_fees_and_zero_minting(self):
        # 1. Interactive consolidation uses max_outputs_per_tx=1 (disjoint 1-output txs so
        # Elements createrawtransaction never sees duplicate (address, asset)):
        # - Interactive USDC.e: 34 surplus -> 3 disjoint 1-output txs
        # - Interactive GOLD: 38 surplus (minus 3 fee coins spent by USDC.e txs = 35 remaining
        #   across 6 planned batches) -> 6 disjoint 1-output txs
        # - Wallet USDC.e: 34 surplus -> 1 tx (3 fresh addresses)
        # - Wallet GOLD: 38 surplus (minus 1 fee coin = 37) -> 1 tx (6 fresh addresses)
        addr_unspents = (
            _make_utxos(GOLD_ID, 40, 0.1, "a")
            + _make_utxos(USDC_ID, 35, 0.001, "b")
            + _make_utxos(TSEQ_ID, 5, 100.0, "c")
        )
        wallet_unspents = (
            [{"txid": "r" * 64, "vout": 0, "asset": USDC_ID, "amount": 0.01, "spendable": True, "safe": True}]
            + _make_utxos(USDC_ID, 34, 0.0005, "d")
            + _make_utxos(GOLD_ID, 40, 0.2, "e")
            + _make_utxos(TSEQ_ID, 5, 50.0, "f")
        )
        created_txs = []
        funded_opts = []
        broadcasts = []
        addr_seq = 0

        def fake_rpc(node, method, params=None, wallet=None, timeout=60):
            nonlocal addr_seq
            if method == "reissueasset":
                raise AssertionError("consolidate-taker must NEVER mint")
            if method == "dumpassetlabels":
                return {"tSEQ": TSEQ_ID, "GOLD": GOLD_ID, "USDX": USDX_ID, "USDC.e": USDC_ID, "EURC.e": EURC_ID}
            if method == "getaddressinfo":
                return {"ismine": False}
            if method == "validateaddress":
                return {"isvalid": True, "scriptPubKey": INTERACTIVE_SPK}
            if method == "scantxoutset":
                return {"success": True, "bestblock": "bb" * 32, "height": 200, "unspents": addr_unspents}
            if method == "getblockheader":
                return {"confirmations": 2}
            if method == "getbestblockhash":
                return "bb" * 32
            if method == "listlockunspent":
                return []
            if method == "listunspent":
                return wallet_unspents
            if method == "getfeeexchangerates":
                return {"tSEQ": 17500000, "GOLD": 364670000000, "USDX": 100000000, "USDC.e": 10000000000}
            if method == "getmempoolinfo":
                return {"mempoolminfee": 1e-6}
            if method == "getnetworkinfo":
                return {"relayfee": 1e-6}
            if method == "gettxout":
                return {"confirmations": 5, "value": 1.0}
            if method == "getnewaddress":
                addr_seq += 1
                return f"tb1qfresh{addr_seq:032d}"
            if method == "createrawtransaction":
                _assert_unique_addr_asset(params[1])
                created_txs.append((params[0], params[1]))
                return f"raw_{len(created_txs)}"
            if method == "signrawtransactionwithkey":
                # Verify WIF was passed (compressed testnet WIF starts with 'c')
                self.assertTrue(params[1][0].startswith("c"))
                return {"hex": f"signed_key_{len(created_txs)}", "complete": True}
            if method == "testmempoolaccept":
                return [{"allowed": True, "vsize": 3000}]
            if method == "fundrawtransaction":
                funded_opts.append(params[1])
                return {"hex": f"funded_{len(created_txs)}"}
            if method == "signrawtransactionwithwallet":
                return {"hex": f"signed_w_{len(created_txs)}", "complete": True}
            if method == "sendrawtransaction":
                txid = f"{len(broadcasts) + 1:064x}"
                broadcasts.append(txid)
                return txid
            raise AssertionError(f"unexpected RPC {method}")

        with mock.patch.object(maker_funds, "rpc", side_effect=fake_rpc), \
             mock.patch.object(maker_funds, "ensure_loaded", return_value="loaded"), \
             mock.patch.object(maker_funds, "_live_key_spenders", return_value=[]), \
             mock.patch.object(maker_funds, "_live_wallet_spenders", return_value=[]):
            maker_funds.cmd_consolidate_taker(self._args())

        # Interactive: 3 USDC.e txs + 6 GOLD txs = 9 txs; Wallet: 1 USDC.e tx + 1 GOLD tx = 2 txs; total = 11
        self.assertEqual(len(broadcasts), 11)
        # Interactive USDC.e txs (indices 0..2): fee MUST NOT be in USDC.e, 100% of 3,400,000 atoms preserved
        i_usdc_total = 0
        i_usdc_inputs = set()
        for tx_in, tx_out in created_txs[:3]:
            fee_out = [o for o in tx_out if "fee" in o][0]
            self.assertNotIn(fee_out["fee_asset"], (USDC_ID, EURC_ID))
            i_usdc_total += sum(int(round(v * maker_funds.NODE_ATOMS)) for o in tx_out if o.get("asset") == USDC_ID for k, v in o.items() if k != "asset")
            for x in tx_in:
                k = (x["txid"], x["vout"])
                self.assertNotIn(k, i_usdc_inputs)
                i_usdc_inputs.add(k)
        self.assertEqual(i_usdc_total, 3_400_000)

        # Interactive GOLD txs (indices 3..8): self-funded fee in GOLD, disjoint from USDC.e fee coins
        i_gold_inputs = set()
        for tx_in, tx_out in created_txs[3:9]:
            fee_out = [o for o in tx_out if "fee" in o][0]
            self.assertEqual(fee_out["fee_asset"], GOLD_ID)
            for x in tx_in:
                k = (x["txid"], x["vout"])
                self.assertNotIn(k, i_usdc_inputs)
                self.assertNotIn(k, i_gold_inputs)
                i_gold_inputs.add(k)

        # Wallet tx 10 (USDC.e): fee paid in non-bridged asset via fundrawtransaction, reserve coin untouched
        w_usdc_in, _ = created_txs[9]
        self.assertNotIn("r" * 64, {x["txid"] for x in w_usdc_in})
        self.assertIn("fee_asset", funded_opts[0])
        self.assertNotIn(funded_opts[0]["fee_asset"], ("USDC.e", "EURC.e", USDC_ID, EURC_ID))
        self.assertNotIn("subtractFeeFromOutputs", funded_opts[0])

        # Wallet tx 11 (GOLD): subtractFeeFromOutputs=[0] WITHOUT fee_asset (Elements rule)
        w_gold_in, _ = created_txs[10]
        self.assertEqual(funded_opts[1].get("subtractFeeFromOutputs"), [0])
        self.assertNotIn("fee_asset", funded_opts[1])
        self.assertTrue(set((x["txid"], x["vout"]) for x in w_usdc_in).isdisjoint((x["txid"], x["vout"]) for x in w_gold_in))

    def test_dry_run_is_strictly_read_only(self):
        addr_unspents = _make_utxos(GOLD_ID, 40, 0.1, "a")
        wallet_unspents = _make_utxos(GOLD_ID, 40, 0.2, "e")

        def fake_rpc(node, method, params=None, wallet=None, timeout=60):
            if method in ("getnewaddress", "createrawtransaction", "fundrawtransaction",
                          "signrawtransactionwithkey", "signrawtransactionwithwallet",
                          "sendrawtransaction", "loadwallet", "reissueasset"):
                raise AssertionError(f"dry-run must not call {method}")
            if method == "dumpassetlabels":
                return {"tSEQ": TSEQ_ID, "GOLD": GOLD_ID, "USDX": USDX_ID, "USDC.e": USDC_ID, "EURC.e": EURC_ID}
            if method == "listwallets":
                return ["volume-taker"]
            if method == "getaddressinfo":
                return {"ismine": False}
            if method == "validateaddress":
                return {"isvalid": True, "scriptPubKey": INTERACTIVE_SPK}
            if method == "scantxoutset":
                return {"success": True, "bestblock": "bb" * 32, "height": 200, "unspents": addr_unspents}
            if method == "getblockheader":
                return {"confirmations": 2}
            if method == "getbestblockhash":
                return "bb" * 32
            if method == "listlockunspent":
                return []
            if method == "listunspent":
                return wallet_unspents
            if method == "getfeeexchangerates":
                return {"tSEQ": 17500000, "GOLD": 364670000000}
            if method == "getmempoolinfo":
                return {"mempoolminfee": 1e-6}
            if method == "getnetworkinfo":
                return {"relayfee": 1e-6}
            raise AssertionError(f"unexpected RPC {method}")

        with mock.patch.object(maker_funds, "rpc", side_effect=fake_rpc), \
             mock.patch.object(maker_funds, "ensure_loaded", side_effect=AssertionError("dry-run must not call ensure_loaded")), \
             mock.patch.object(maker_funds, "_live_wallet_spenders", return_value=[]):
            maker_funds.cmd_consolidate_taker(self._args(dry_run=True))


if __name__ == "__main__":
    unittest.main()
