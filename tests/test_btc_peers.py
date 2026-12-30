"""Check that bad connection history cannot block a new peer list."""

import importlib.util
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

script = Path(__file__).resolve().parents[1] / "bin" / "btc-peers.py"
spec = importlib.util.spec_from_file_location("btc_peers", script)
btc_peers = importlib.util.module_from_spec(spec)
spec.loader.exec_module(btc_peers)


class PeerHistoryTest(unittest.TestCase):
    history = dict(id=1, conntime=1, first_height=80, best_headers=98, best_blocks=97, listed=4)

    def refresh(self, previous):
        with tempfile.TemporaryDirectory() as directory:
            out = Path(directory) / "peers.json"
            out.write_text(json.dumps(previous))
            peers = [dict(id=i, conntime=1, synced_headers=95, synced_blocks=94) for i in (1, 2)]
            argv = [str(script), "--conf", "/dev/null", "--out", str(out)]
            with patch.object(sys, "argv", argv), patch.object(btc_peers.time, "time", return_value=500), \
                    patch.object(btc_peers, "rpc", side_effect=[peers, 100]), patch("builtins.print"):
                btc_peers.main()
            result = json.loads(out.read_text())
            self.assertEqual(result["updated"], 500)
            self.assertEqual(result["height"], 100)
            return result["peers"]

    def assert_fresh(self, peer):
        self.assertEqual(peer["listed"], 1)
        self.assertEqual(peer["first_height"], 100)
        self.assertEqual(peer["best_headers"], 95)
        self.assertEqual(peer["best_blocks"], 94)

    def test_bad_history_resets_only_that_connection(self):
        for field in self.history:
            for value in ("bad", None, True, False):
                with self.subTest(field=field, value=value):
                    bad = {**self.history, field: value}
                    good = dict(self.history, id=2)
                    first, second = self.refresh(dict(updated=490, peers=[bad, good]))
                    self.assert_fresh(first)
                    self.assertEqual(second["listed"], 5)
                    self.assertEqual(second["first_height"], 80)
                    self.assertEqual(second["best_headers"], 98)
                    self.assertEqual(second["best_blocks"], 97)

    def test_non_object_entries(self):
        first, second = self.refresh(dict(updated=490, peers=[None, "listed", [], self.history]))
        self.assertEqual(first["listed"], 5)
        self.assert_fresh(second)

    def test_invalid_list(self):
        for old in (None, [], "bad", dict(updated=490, peers={}), dict(updated=490, peers=[{}])):
            with self.subTest(old=old):
                first, second = self.refresh(old)
                self.assert_fresh(first)
                self.assert_fresh(second)


if __name__ == "__main__":
    unittest.main()
