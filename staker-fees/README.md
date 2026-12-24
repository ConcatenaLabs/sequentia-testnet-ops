# Sequentia Testnet Staker Fee Distributor

Multi-asset protocol fee distributor for the Sequentia testnet (`seq`).

## Overview

`seq_fee_distributor.py` continuously accrues ecosystem fee revenue and drips
smoothed explicit block-fee transactions onto the Sequentia chain so elected PoS
block producers and their delegators earn authentic multi-asset rewards directly
in block coinbase outputs:

- **SeqDEX (`0.05%` / 5 bps):** Tails `/root/seqob-test/seqob-trades.jsonl` with
  inode, header-prefix, byte-offset, timestamp high-water mark, and trade-ID
  deduplication. Accrues natively in Sequentia whitelisted fee assets (`USDX`,
  `EURX`, `GOLD`, `SILVR`, `OILX`, `tSEQ`; `USDX` fallback for non-whitelisted
  assets). Native BTC-leg trades route exclusively to the Bitcoin L1 payout
  channel and are never dripped as `SBTC` on Sequentia.
- **Levo (`4.0%` / 400 bps):** Monitors `/var/lib/levo/levo-state.json` for
  confirmed on-chain purchases (`levo_real_400bps`), verifying each purchase
  transaction on-chain via `getrawtransaction` (`confirmations >= 1`) against
  the sale's treasury script with global `txid` deduplication. Optional
  simulated demo raises (`SEQ_FEE_LEVO_SIM_ENABLED`) are disabled by default
  and reported separately from real fee totals and APY.
- **Base tx fees:** Measures organic non-drip coinbase fee payouts across newly
  confirmed blocks, excluding known distributor drip txids.
- **Optional native Bitcoin `testnet4` batched payouts (`btc_payout.py`):**
  Disabled by default (`BTC_PAYOUT_ENABLED=false`). When enabled with the
  allowlisted isolated wallet (`BTC_FEE_WALLET=staker-fee-btc`), distributes
  accrued BTC-leg commissions pro-rata every 6 hours to stakers and pool
  delegators with standard BIP-141 `P2WPKH` (`0014<20B>` -> `tb1q...`) scripts.
  `P2TR` (`5120...`) outputs are rejected because Sequentia uses
  `TapTweak/elements` rather than Bitcoin's `TapTweak`.

## Safety Controls

- **Single-channel BTC routing:** BTC-leg fees never enqueue in Sequentia
  `pending`, and only enqueue in `btc_payout.pending_sats` when
  `BTC_PAYOUT_ENABLED=true`.
- **Price feed validation:** Rejects price payloads with missing or stale
  `_meta.updated` (> 600s) and rejects sudden >2x / <0.5x price jumps against
  the last known good price.
- **Dual caps:** Enforces both USD caps (`$50/tx`, `$1,000/day` per asset,
  `$5,000/day` global) and hard per-asset native unit caps (per-tx and per-24h).
  Bitcoin batches enforce confirmed-only coins (`minconf=1`), RBF, clamped fee
  rates `[30, 500]` sat/vB, hard fee cap (`250,000` sats), and `payout + fee`
  daily cap accounting.
- **Crash-safe idempotent broadcast:** Locks chosen UTXOs (`lockunspent`),
  decodes the signed `txid`, and atomically persists `raw_hex`, `inputs`, and
  `"sending"` state with `flush()` + `os.fsync()` BEFORE calling
  `sendrawtransaction`. On timeout or ambiguous errors, keeps `"sending"` and
  rebroadcasts the identical `raw_hex` until confirmed or an input is spent by
  another transaction.
- **Fail-closed startup & lock:** Rejects corrupt or non-finite `state.json`
  with exit `78`, verifies `ismine == true` and `iswatchonly != true` on every
  change address, verifies Bitcoin `getwalletinfo()["walletname"]`, holds an
  exclusive `fcntl.flock`, and keeps `--dry-run` strictly read-only.
- **Sanitized public feed:** Full operator diagnostics write to `status.json`
  (`0600`), while `economics.json` (`0644`) is built via a strict allowlist
  (`build_public_economics`) that omits internal wallet names, UTXO outpoints,
  wallet balances, raw price-feed errors, and non-public asset keys.

## Testing

```bash
python3 -I -m unittest discover -s staker-fees -v
```
