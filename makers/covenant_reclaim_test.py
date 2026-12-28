#!/usr/bin/env python3
import hashlib
import os
import sys
import unittest
from types import SimpleNamespace

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import covenant_reclaim as cr  # noqa: E402


def fake_taproot_construct(internal_key, leaves):
    h = hashlib.sha256(internal_key)
    for name, script in leaves:
        h.update(name.encode())
        h.update(bytes(script))
    return SimpleNamespace(scriptPubKey=b'\x51\x20' + h.digest(), leaves=dict(leaves))


class TestCovenantReclaimDualLeaf(unittest.TestCase):
    def test_toggle_issuance_guard_roundtrip(self):
        legacy_fill = b'\xcd\xc8\x51\x88\xaa\xbb'
        guarded_fill = cr.toggle_issuance_guard(legacy_fill)
        self.assertEqual(guarded_fill, cr.ISSUANCE_GUARD_PREFIX + legacy_fill)
        self.assertEqual(cr.toggle_issuance_guard(guarded_fill), legacy_fill)

    def test_match_taptree_guarded_primary_falls_back_to_legacy(self):
        key = b'\x50' * 32
        legacy_fill = b'\xcd\xc8\x51\x88'
        guarded_fill = cr.ISSUANCE_GUARD_PREFIX + legacy_fill
        refund = b'\x03\x01\x02\x03\xb1\x75'

        tap_guarded = fake_taproot_construct(key, [('fill', guarded_fill), ('refund', refund)])
        tap_legacy = fake_taproot_construct(key, [('fill', legacy_fill), ('refund', refund)])

        got_new, got_ref_new = cr.match_taptree(
            tap_guarded.scriptPubKey.hex(), key, tap_guarded, guarded_fill, refund,
            fake_taproot_construct)
        self.assertIs(got_new, tap_guarded)
        self.assertEqual(got_ref_new, refund)

        got_old, got_ref_old = cr.match_taptree(
            tap_legacy.scriptPubKey.hex(), key, tap_guarded, guarded_fill, refund,
            fake_taproot_construct)
        self.assertEqual(got_old.scriptPubKey, tap_legacy.scriptPubKey)
        self.assertEqual(got_old.leaves['fill'], legacy_fill)
        self.assertEqual(got_ref_old, refund)

    def test_match_taptree_legacy_primary_falls_back_to_guarded(self):
        key = b'\x50' * 32
        legacy_fill = b'\xcd\xc8\x51\x88'
        guarded_fill = cr.ISSUANCE_GUARD_PREFIX + legacy_fill
        refund = b'\x03\x01\x02\x03\xb1\x75'

        tap_legacy = fake_taproot_construct(key, [('fill', legacy_fill), ('refund', refund)])
        tap_guarded = fake_taproot_construct(key, [('fill', guarded_fill), ('refund', refund)])

        got_new, _ = cr.match_taptree(
            tap_guarded.scriptPubKey.hex().upper(), key, tap_legacy, legacy_fill, refund,
            fake_taproot_construct)
        self.assertEqual(got_new.scriptPubKey, tap_guarded.scriptPubKey)
        self.assertEqual(got_new.leaves['fill'], guarded_fill)

    def test_match_taptree_rejects_unrelated_spk(self):
        key = b'\x50' * 32
        guarded_fill = cr.ISSUANCE_GUARD_PREFIX + b'\xcd\xc8\x51\x88'
        refund = b'\x03\x01\x02\x03\xb1\x75'
        tap_guarded = fake_taproot_construct(key, [('fill', guarded_fill), ('refund', refund)])

        with self.assertRaisesRegex(RuntimeError, 'not the covenant'):
            cr.match_taptree('5120' + '00' * 32, key, tap_guarded, guarded_fill, refund,
                             fake_taproot_construct)

    def test_match_taptree_rejects_null_or_empty_spk(self):
        key = b'\x50' * 32
        guarded_fill = cr.ISSUANCE_GUARD_PREFIX + b'\xcd\xc8\x51\x88'
        refund = b'\x03\x01\x02\x03\xb1\x75'
        tap_guarded = fake_taproot_construct(key, [('fill', guarded_fill), ('refund', refund)])

        for bad in (None, '', 12345):
            with self.assertRaisesRegex(RuntimeError, 'missing or invalid covenant spkHex'):
                cr.match_taptree(bad, key, tap_guarded, guarded_fill, refund,
                                 fake_taproot_construct)


if __name__ == '__main__':
    unittest.main()
