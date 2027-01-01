#!/usr/bin/env node
// volume-takers.mjs: traders that trade against the SeqDEX makers, so the testnet carries the
// volume of a busy market: every pair of the faucet assets and every pair against BTC, both ways,
// at sizes from tens to tens of thousands of dollars, the side leaning with the price feed. Every
// trade is a real one, settled by the makers' own code on its rail and recorded by the relays in
// the one trade log the tickers and charts read; nothing is printed that did not trade.
//
// Rails, and what carries a trade on each:
//   tree      an in-tree swap through a headless wallet running the wallets' own composer engine
//             (sequentia-web-wallet tooling/user-mode-wallet.mjs, POST /trade), against the agents'
//             own leaf maker, so a person's trade never queues behind theirs
//   pln       a pure-Lightning swap: `seqob-crosser -take … -take-families pureln`
//   onchain   a covenant fill or an interactive lift: `seqob-crosser -take … -take-families covenant,samechain`
// A pair's trades arrive at random (a Poisson process) at the rate that makes its daily target at
// the ramp's current step; each picks a rail by the configured mix among the rails the pair has,
// waits for a free slot on that rail (a rail at its limit is a capacity signal, counted as
// `busy`), and is sized log-uniformly between the configured bounds.
//
// The ramp: steps (a share of the target each), each held for `step_minutes`, and it goes up only
// when the step's last `clean_minutes` broke no rule. Any rule broken holds the ramp at the step
// below and says which (`HOLD` in the log): the box's CPU pressure over `max_cpu_pressure` (the
// share of the last minute its tasks waited for a CPU; the load average over `max_load_share` of
// its cores where the kernel keeps none), a rail's success rate under `min_success` (over up to its
// last 50 trades in the last hour when at least 10 occurred, else its last 50), the in-tree trade's
// p95 time over `max_tree_p95_ms` (the operator's co-signing is most of it), or the wallet probe
// (a person's trade, through the public wallet-facing maker, every `probe_seconds`) slower by more
// than `max_probe_worse_ms` than at the first step. While the operator's finality is stalled on the
// Bitcoin anchor, follower lag, or a certificate backlog (`chain`), the in-tree rail and the probe
// make no trade and the ramp holds (a pause, never a step back); Lightning and the chain need no
// Arca finality and trade on.
//
//   node makers/volume-takers.mjs --config /etc/volume-takers/volume-takers.json [--dry-run]
//
// Writes `<state>/trades.jsonl` (one line a trade), `<state>/summary.json` and `<state>/ramp.json`
// every minute, and a summary line to stdout; --dry-run makes no trade and draws each one's
// outcome at random, to check the schedule, the sizing and the ramp.
import fs from 'node:fs'
import os from 'node:os'
import path from 'node:path'
import { spawn } from 'node:child_process'
import { pathToFileURL } from 'node:url'

// ---- pure anti-collision & cooldown helpers (exported for unit tests)
const MAKER_PUBKEY_RE = /^(?:[0-9a-fA-F]{64}|[0-9a-fA-F]{66})$/
export function makerOfOffer (offer) {
  if (typeof offer !== 'string') return null
  const idx = offer.indexOf(':')
  if (idx <= 0 || idx === offer.length - 1) return null
  const pub = offer.slice(0, idx)
  const offerId = offer.slice(idx + 1).trim()
  if (!offerId) return null
  return MAKER_PUBKEY_RE.test(pub) ? pub.toLowerCase() : null
}
export function payAssetOf (pair, side) {
  return side === 'buy' ? pair.quote : pair.base
}
export function isPlnOfferBusyError (msg) {
  const s = String(msg ?? '')
  return (
    s.includes('busy: another swap is in flight') ||
    s.includes('offer has a lift in progress') ||
    s.includes('stale_offer:') ||
    s.includes('maker is not connected')
  )
}
export function isPlnSizeRaceError (msg) {
  return String(msg ?? '').includes('take_amount exceeds active_amount')
}
export function isPlnNoOfferError (msg) {
  return /^no (?:ask|bid) offer on the allowed rails/.test(String(msg ?? ''))
}
export function isInsufficientUtxoError (msg) {
  return String(msg ?? '').includes('total utxo amount does not cover target amount')
}
export function isNoLiquidityOfferError (msg) {
  const s = String(msg ?? '')
  return /^no (?:ask|bid) offer on the allowed rails\b/.test(s) && s.includes('(0 candidates')
}
export function paySourceKeyOf (pair, side, families) {
  const fams = Array.isArray(families) ? families : parseFamilies(families)
  return `${payAssetOf(pair, side)}:${fams.join(',')}`
}
export function nextBackoffMs (streak, { baseMs = 60000, maxMs = 600000 } = {}) {
  const n = Math.max(0, Math.floor(Number(streak) || 0))
  return Math.min(maxMs, baseMs * 2 ** Math.min(n, 20))
}
export const ONCHAIN_NO_OFFER_MAX_BACKOFF_MS = 3600000
export function slotKeyOf (rail, pairKey, side) {
  // Tree swaps may flip sides based on per-wallet inventory, so lock tree per pair;
  // pln and onchain have disjoint buy/sell maker processes, so lock per (pair, side).
  return rail === 'tree' ? `${rail}:${pairKey}` : `${rail}:${pairKey}:${side}`
}
export function parseFamilies (raw) {
  const list = String(raw || 'covenant,samechain').split(',').map((s) => s.trim().toLowerCase()).filter(Boolean)
  return list.length ? list : ['covenant', 'samechain']
}
export function isOnchainCollisionError (msg) {
  const s = String(msg ?? '')
  return (
    s.includes('offer has a lift in progress') ||
    (s.includes('covenant coin') && s.includes('is spent')) ||
    s.includes('is not an unspent utxo') ||
    s.includes('txn-mempool-conflict')
  )
}
export function parseNonNegInt (raw, fallback, label, { min = 0, max = Number.MAX_SAFE_INTEGER } = {}) {
  if (raw == null) return fallback
  if (typeof raw !== 'number' || !Number.isFinite(raw) || !Number.isInteger(raw) || raw < min || raw > max) {
    throw new Error(`invalid ${label}: ${JSON.stringify(raw)}`)
  }
  return raw
}
export function mergeAvoid (baseAvoid, extraAvoid) {
  const seen = new Set()
  const out = []
  for (const list of [baseAvoid, extraAvoid]) {
    if (!Array.isArray(list)) continue
    for (const raw of list) {
      const k = String(raw || '').trim()
      if (!k) continue
      const norm = MAKER_PUBKEY_RE.test(k) ? k.toLowerCase() : k
      if (seen.has(norm)) continue
      seen.add(norm)
      out.push(norm)
    }
  }
  return out
}
export function createMakerCooldown (nowFn = () => Date.now()) {
  const buckets = new Map()      // slotKey -> Map<makerPubkey, { exp, pinned }>
  const slotCooldowns = new Map() // slotKey -> exp (whole-slot pin when committed failure lacked offer)
  function prune (slotKey, t = nowFn()) {
    const m = buckets.get(slotKey)
    if (!m) return null
    for (const [pub, entry] of m) {
      if (entry.exp <= t) m.delete(pub)
    }
    if (!m.size) { buckets.delete(slotKey); return null }
    return m
  }
  return {
    mark (slotKey, offerOrPub, ms, { pinned = false } = {}) {
      if (!(ms > 0)) return null
      const pub = MAKER_PUBKEY_RE.test(String(offerOrPub || '')) ? String(offerOrPub).toLowerCase() : makerOfOffer(offerOrPub)
      if (!pub) return null
      const t = nowFn()
      let m = buckets.get(slotKey)
      if (!m) { m = new Map(); buckets.set(slotKey, m) }
      const exp = t + ms
      const prev = m.get(pub)
      const nextExp = prev && prev.exp > exp ? prev.exp : exp
      const nextPinned = Boolean((prev && prev.pinned) || pinned)
      m.set(pub, { exp: nextExp, pinned: nextPinned })
      return pub
    },
    markSlot (slotKey, ms) {
      if (!(ms > 0)) return
      const exp = nowFn() + ms
      const prev = slotCooldowns.get(slotKey) || 0
      if (exp > prev) slotCooldowns.set(slotKey, exp)
    },
    isSlotCooling (slotKey) {
      const exp = slotCooldowns.get(slotKey) || 0
      if (!exp) return false
      if (exp <= nowFn()) { slotCooldowns.delete(slotKey); return false }
      return true
    },
    dropOldest (slotKey) {
      const m = prune(slotKey)
      if (!m || !m.size) return null
      let oldestPub = null, oldestExp = Infinity
      for (const [pub, entry] of m) {
        if (entry.pinned) continue
        if (entry.exp < oldestExp) { oldestExp = entry.exp; oldestPub = pub }
      }
      if (oldestPub != null) m.delete(oldestPub)
      if (!m.size) buckets.delete(slotKey)
      return oldestPub
    },
    active (slotKey) {
      const m = prune(slotKey)
      return m ? [...m.keys()] : []
    },
    count (slotKey) {
      const m = prune(slotKey)
      return m ? m.size : 0
    },
  }
}

export async function runPlnTakeWithRetry ({
  plnKey,
  cooldown,
  settleCooldownMs,
  busyCooldownMs,
  maxRetries,
  maxAvoid,
  takeFn,
  isStopping = () => false,
}) {
  let clearedForZero = false
  for (let attempt = 0; attempt <= maxRetries; attempt++) {
    const avoid = cooldown.active(plnKey)
    try {
      const r = await takeFn(avoid)
      if (r?.offer) cooldown.mark(plnKey, r.offer, settleCooldownMs)
      return r
    } catch (e) {
      if (isStopping()) throw e
      if (e?.committed) {
        const pinned = e?.offer ? cooldown.mark(plnKey, e.offer, busyCooldownMs, { pinned: true }) : null
        if (!pinned && typeof cooldown.markSlot === 'function') {
          // Timeout/signal or malformed offer prevented per-maker pinning; pin the whole
          // (pair, side) slot for busyCooldownMs so the next launch cannot re-commit immediately.
          cooldown.markSlot(plnKey, busyCooldownMs)
        }
        throw e
      }
      const busy = isPlnOfferBusyError(e?.message)
      const sizeRace = isPlnSizeRaceError(e?.message)
      if (isPlnNoOfferError(e?.message) && avoid.length > 0 && !clearedForZero && attempt < maxRetries) {
        // Cooldown excluded the only available/sizeable maker(s) for this pair-side: release the
        // oldest non-pinned cooled maker and try once more so a thin book never self-starves
        // (while never evicting a maker pinned by a post-commit failure).
        const dropped = cooldown.dropOldest(plnKey)
        if (dropped != null) {
          clearedForZero = true
          continue
        }
      }
      const marked = e?.offer
        ? cooldown.mark(plnKey, e.offer, busy ? busyCooldownMs : settleCooldownMs)
        : null
      // Pure-LN swaps are atomic and pre-commit rejections (409 / busy / stale offer / size race)
      // happen before any HTLC is sent; once we successfully extracted and cooled down the
      // rejecting maker pubkey, fall through to the next price level up to maxRetries.
      if ((busy || sizeRace) && marked && attempt < maxRetries && cooldown.count(plnKey) < maxAvoid) {
        continue
      }
      throw e
    }
  }
  throw new Error('pln take retry loop terminated without a result')
}

export function chainPauseReason (c, { certRoundsThreshold = 20 } = {}) {
  if (!c || typeof c !== 'object') return null
  if (c.waiting_on === 'anchor' || c.waiting_on === 'anchor_status') {
    return `the Bitcoin anchor (at ${c.anchor_height} for ${Math.round((c.anchor_unchanged_seconds || 0) / 60)} min)`
  }
  if (c.waiting_on === 'follower') return `the operator's chain follower (lag or failing passes)`
  if (c.waiting_on === 'certificates') {
    const roundsWaiting = typeof c.rounds_waiting_count === 'number' && Number.isFinite(c.rounds_waiting_count)
      ? c.rounds_waiting_count : (Array.isArray(c.rounds_waiting) ? c.rounds_waiting.length : 0)
    if (roundsWaiting >= certRoundsThreshold) {
      const age = typeof c.anchor_unchanged_seconds === 'number' && Number.isFinite(c.anchor_unchanged_seconds) ? c.anchor_unchanged_seconds : 0
      return `Arca certificates (${roundsWaiting} rounds waiting, anchor unchanged ${Math.round(age / 60)} min)`
    }
  }
  return null
}

export function railSuccessSample (trades, rail, nowMs, { maxCount = 50, maxAgeMs = 3600e3, minRecent = 10, minFallback = 20 } = {}) {
  const recent = trades.filter((x) => x.rail === rail && x.t > nowMs - maxAgeMs).slice(-maxCount)
  if (recent.length >= minRecent) return recent
  const all = trades.filter((x) => x.rail === rail).slice(-maxCount)
  return all.length >= minFallback ? all : []
}

export function trimTradesWindow (trades, cutoffMs, rails = ['tree', 'pln', 'onchain'], keepPerRail = 50) {
  const keepIdx = new Set()
  for (const rail of rails) {
    let seen = 0
    for (let i = trades.length - 1; i >= 0 && seen < keepPerRail; i--) {
      if (trades[i].rail === rail) { keepIdx.add(i); seen++ }
    }
  }
  let write = 0
  for (let i = 0; i < trades.length; i++) {
    if (trades[i].t >= cutoffMs || keepIdx.has(i)) trades[write++] = trades[i]
  }
  trades.length = write
  return trades
}

const activeChildGroups = new Set()
const activeLockWaiters = new Set()
export function killActiveSubprocesses (sig = 'SIGTERM') {
  for (const proc of [...activeLockWaiters]) {
    try { proc.kill(sig) } catch {}
  }
  for (const pid of [...activeChildGroups]) {
    try { process.kill(-pid, sig) } catch {
      try { process.kill(pid, sig) } catch {}
    }
  }
}

function scanGroupZombies (pid) {
  const zombies = []
  for (const ent of fs.readdirSync('/proc')) {
    if (!/^\d+$/.test(ent)) continue
    let stat
    try { stat = fs.readFileSync(`/proc/${ent}/stat`, 'utf8') } catch { return null }
    const rp = stat.lastIndexOf(')')
    if (rp < 0) return null
    const rest = stat.slice(rp + 2).split(' ')
    const state = rest[0]
    const pgrp = Number(rest[2])
    if (pgrp === pid) {
      if (state !== 'Z' && state !== 'X') return null
      zombies.push(ent)
    }
  }
  return zombies.sort().join(',')
}

function isGroupAlive (pid) {
  if (pid == null) return false
  try { process.kill(-pid, 0) } catch (e) { return e?.code === 'EPERM' }
  // On Linux, a killed grandchild waiting to be reaped by a non-reaping subreaper stays a 'Z'
  // zombie and keeps kill(-pid, 0) succeeding. Require TWO consecutive clean /proc scans with
  // the exact same non-empty zombie PID set and zero live members/errors: because fork() inserts
  // any new child into /proc before the parent can become a zombie, a second pass after observing
  // the parent as 'Z' is guaranteed to see the child if a fork-and-exit race occurred.
  try {
    const z1 = scanGroupZombies(pid)
    if (!z1) return true
    const z2 = scanGroupZombies(pid)
    if (!z2 || z2 !== z1) return true
    return false
  } catch {
    return true
  }
}

function waitGroupGone (pid, maxMs, retrySig = null) {
  return new Promise((resolve) => {
    if (!isGroupAlive(pid)) return resolve(true)
    const deadline = maxMs == null ? Infinity : Date.now() + maxMs
    const iv = setInterval(() => {
      if (!isGroupAlive(pid)) { clearInterval(iv); resolve(true); return }
      if (retrySig) { try { process.kill(-pid, retrySig) } catch {} }
      if (Date.now() >= deadline) { clearInterval(iv); resolve(false) }
    }, 25)
  })
}

export function runSubprocessTake ({
  bin,
  args,
  takeDir,
  timeoutMs = 600000,
  killGraceMs = 5000,
  lockFd = null,
  broadcastArchivePath = null,
}) {
  return new Promise((resolve, reject) => {
    let out = '', outTruncated = false, errHead = '', errTail = '', streamErrored = false, finished = false, spawned = false, timedOut = false
    let killHard = null, terminating = false
    const MAX_OUT = 32768
    const MAX_ERR_PART = 8192
    const MAX_CARRY = 2048
    const OVERLAP = 256
    const MAX_ARCHIVE_BYTES = 4 * 1024 * 1024
    const primaryHashLines = []
    const primaryPhraseLines = []
    const secondaryCommitLines = []
    const diagLines = []
    // Separate hash bucket (H=<64-hex>) from phrase-only bucket ("paying maker hold" /
    // "funds now committed") so 64 phrase-only lines can NEVER crowd out an actual payment hash.
    const PRIMARY_HASH_RE = /\bH=[0-9a-f]{64}\b/gi
    const PRIMARY_PHRASE_RE = /(?:\bfunds now committed\b|\bpaying maker hold\b)/gi
    const SECONDARY_COMMIT_RE = /(?:\bpay_?hash=[0-9a-f]{16,}\b|\bpayment_?hash=[0-9a-f]{16,}\b)/gi
    const DIAG_RE = /\b(?:preimage|invoice|htlc|broadcast|txid)\b/i
    const extractWindow = (ln, idx, len) => {
      const start = Math.max(0, idx - 128)
      const end = Math.min(ln.length, Math.max(start + 512, idx + len + 128))
      return ln.slice(start, end)
    }
    const recordRecovery = (ln) => {
      let matchedPrimary = false
      PRIMARY_HASH_RE.lastIndex = 0
      let hm
      while ((hm = PRIMARY_HASH_RE.exec(ln)) !== null) {
        matchedPrimary = true
        if (primaryHashLines.length < 64) primaryHashLines.push(extractWindow(ln, hm.index, hm[0].length))
      }
      if (!matchedPrimary) {
        PRIMARY_PHRASE_RE.lastIndex = 0
        const pm = PRIMARY_PHRASE_RE.exec(ln)
        if (pm) {
          matchedPrimary = true
          if (primaryPhraseLines.length < 64) primaryPhraseLines.push(extractWindow(ln, pm.index, pm[0].length))
        }
      }
      SECONDARY_COMMIT_RE.lastIndex = 0
      let sm
      while ((sm = SECONDARY_COMMIT_RE.exec(ln)) !== null) {
        if (secondaryCommitLines.length < 64) secondaryCommitLines.push(extractWindow(ln, sm.index, sm[0].length))
      }
      if (!matchedPrimary) {
        const dm = DIAG_RE.exec(ln)
        if (dm && diagLines.length < 64) diagLines.push(extractWindow(ln, dm.index, dm[0].length))
      }
    }
    // Incremental overlapping stream scanner used for BOTH stdout and stderr: scans every
    // newline-delimited line AND scans the full carry window before keeping a 256-char overlap,
    // guaranteeing tokens <= 256 chars (such as H=<64-hex>) are never split across chunk cuts
    // even on whitespace-free multi-megabyte streams or truncated stdout.
    const makeStreamScanner = () => {
      let carry = ''
      return {
        push (s) {
          let start = 0
          while (start < s.length) {
            const nl = s.indexOf('\n', start)
            if (nl >= 0) {
              const line = carry + s.slice(start, nl)
              carry = ''
              recordRecovery(line)
              start = nl + 1
            } else {
              carry += s.slice(start)
              while (carry.length > MAX_CARRY) {
                recordRecovery(carry.slice(0, MAX_CARRY))
                carry = carry.slice(MAX_CARRY - OVERLAP)
              }
              break
            }
          }
        },
        flush () {
          if (carry) { recordRecovery(carry); carry = '' }
        },
      }
    }
    const errScanner = makeStreamScanner()
    const outScanner = makeStreamScanner()
    const appendStderr = (chunk) => {
      const s = String(chunk)
      if (errHead.length < MAX_ERR_PART) errHead += s.slice(0, MAX_ERR_PART - errHead.length)
      errTail += s
      if (errTail.length > MAX_ERR_PART) errTail = errTail.slice(-MAX_ERR_PART)
      errScanner.push(s)
    }
    const appendStdout = (chunk) => {
      const s = String(chunk)
      outScanner.push(s)
      out += s
      if (out.length > MAX_OUT) { out = out.slice(-MAX_OUT); outTruncated = true }
    }
    const buildUnresolvedLog = (includeGeneralStderr) => {
      errScanner.flush()
      outScanner.flush()
      const hasCommit = primaryHashLines.length > 0 || primaryPhraseLines.length > 0 || secondaryCommitLines.length > 0
      // Only create unresolved.log when commitment evidence was emitted OR the process was force-killed/timed out
      // (so harmless non-committed failures mentioning "invoice"/"htlc" do not accumulate take-* dirs).
      if (!hasCommit && !includeGeneralStderr) return ''
      const parts = []
      if (primaryHashLines.length) parts.push('=== commitment hashes ===\n' + primaryHashLines.join('\n'))
      if (primaryPhraseLines.length) parts.push('=== commitment lines ===\n' + primaryPhraseLines.join('\n'))
      if (secondaryCommitLines.length) parts.push('=== secondary payment hashes ===\n' + secondaryCommitLines.join('\n'))
      if (diagLines.length) parts.push('=== recovery diagnostics ===\n' + diagLines.join('\n'))
      if (errHead) parts.push('=== stderr head ===\n' + errHead)
      if (errTail && errTail !== errHead) parts.push('=== stderr tail ===\n' + errTail)
      return parts.join('\n\n')
    }
    const archiveSettledBroadcasts = () => {
      if (!broadcastArchivePath) return true
      for (const fname of ['broadcasts.json', 'broadcasts.json.tmp']) {
        let raw = ''
        try { raw = fs.readFileSync(path.join(takeDir, fname), 'utf8').trim() } catch (e) {
          if (e?.code === 'ENOENT') continue
          return false
        }
        if (!raw || raw === '[]' || raw === '{}') continue
        const line = JSON.stringify({ at: new Date().toISOString(), file: fname, broadcasts: raw }) + '\n'
        const lineBytes = Buffer.byteLength(line)
        if (lineBytes > MAX_ARCHIVE_BYTES) return false
        try {
          let curSize = 0
          try {
            curSize = fs.statSync(broadcastArchivePath).size
          } catch (e) {
            if (e?.code !== 'ENOENT') return false
          }
          if (curSize > 0 && curSize + lineBytes > MAX_ARCHIVE_BYTES) {
            // Surface rotation errors (do NOT swallow and append past the size bound).
            fs.renameSync(broadcastArchivePath, broadcastArchivePath + '.prev')
          }
          fs.appendFileSync(broadcastArchivePath, line)
        } catch {
          return false
        }
      }
      return true
    }
    const hasRecoveryBroadcasts = () => {
      for (const fname of ['broadcasts.json', 'broadcasts.json.tmp']) {
        try {
          const raw = fs.readFileSync(path.join(takeDir, fname), 'utf8').trim()
          if (raw.length > 0 && raw !== '[]' && raw !== '{}') return true
        } catch (err) {
          if (err?.code !== 'ENOENT') return true
        }
      }
      return false
    }
    const cleanupDir = (settled, preserveDir = false) => {
      if (preserveDir) return
      try {
        // For settled one-shot takes, archive any nonempty broadcasts.json / broadcasts.json.tmp
        // into the bounded settled-broadcasts.jsonl store before removing takeDir; if archiving
        // fails, preserve takeDir.
        const archived = settled ? archiveSettledBroadcasts() : false
        const keepBroadcasts = (!settled || !archived) && hasRecoveryBroadcasts()
        const ignored = keepBroadcasts
          ? new Set(['journal.json', 'journal.json.tmp'])
          : new Set(['journal.json', 'journal.json.tmp', 'broadcasts.json', 'broadcasts.json.lock', 'broadcasts.json.tmp'])
        const files = fs.readdirSync(takeDir).filter((f) => !ignored.has(f))
        if (!files.length) fs.rmSync(takeDir, { recursive: true, force: true })
      } catch {}
    }
    const clearTimers = () => {
      clearTimeout(kill)
      if (killHard) clearTimeout(killHard)
    }
    const signalGroup = (sig) => {
      if (p.pid != null) {
        try { process.kill(-p.pid, sig); return } catch {}
      }
      try { p.kill(sig) } catch {}
    }
    const parseResult = () => {
      const line = out.trim().split('\n').filter((l) => l.startsWith('{')).pop()
      let j = {}; try { j = JSON.parse(line) } catch {}
      return j
    }
    const ensureGroupDead = async () => {
      if (p.pid == null || !isGroupAlive(p.pid)) return
      if (!timedOut) {
        // Let any cleanly exiting child finish its own deferred cleanup before signalling.
        if (await waitGroupGone(p.pid, Math.min(500, killGraceMs))) return
        signalGroup('SIGTERM')
        if (await waitGroupGone(p.pid, Math.min(500, killGraceMs))) return
      } else {
        if (await waitGroupGone(p.pid, killGraceMs)) return
      }
      signalGroup('SIGKILL')
      await waitGroupGone(p.pid, null, 'SIGKILL')
    }
    let streamsDone = Promise.resolve()
    const finishAfterGroupGone = async (code, sig) => {
      if (terminating || finished) return
      terminating = true
      clearTimers()
      await ensureGroupDead()
      // Allow already-buffered stdout/stderr pipe chunks to drain after group death before building
      // unresolved.log or parsing stdout JSON (bounded so a stuck pipe never hangs).
      await Promise.race([streamsDone, new Promise((r) => setTimeout(r, 250))])
      if (finished) return
      finished = true
      if (p.pid != null) activeChildGroups.delete(p.pid)
      const j = parseResult()
      errScanner.flush()
      outScanner.flush()
      // seqob-crosser embeds seqob-cli stderr tail inside stdout JSON `j.error`; inspect segments
      // too so commitment markers are captured even when JSON-escaped.
      if (typeof j.error === 'string' && j.error) {
        for (const seg of j.error.split(/\n|\s\|\s/)) recordRecovery(seg)
      }
      const hasJson = Object.keys(j).length > 0
      const tail = errTail.trim().split('\n').slice(-4).join(' | ')
      const isForcedKill = timedOut || sig === 'SIGTERM' || sig === 'SIGKILL'
      const unexpectedExitCode = code !== 0 && code !== 1
      const abnormalExit = timedOut || sig != null || streamErrored || outTruncated || unexpectedExitCode
      // Settlement requires strict boolean true, exit code 0, and zero abnormal conditions.
      const settledOk = j.settled === true && code === 0 && !abnormalExit
      // Persist unresolved.log on ANY non-cleanly-settled take that emitted payment/commitment
      // evidence (e.g. pure-LN "paying maker hold on H=...") regardless of exit code, AND on any
      // abnormal termination/timeout/stream-error with stderr, so post-commit failures never lose IDs.
      const unresolvedLog = !settledOk ? buildUnresolvedLog(isForcedKill || abnormalExit) : ''
      let writeErrNote = ''
      let writeFailed = false
      if (unresolvedLog.length > 0) {
        try {
          fs.writeFileSync(path.join(takeDir, 'unresolved.log'), unresolvedLog)
        } catch (we) {
          writeFailed = true
          const commitSummary = [...primaryHashLines.slice(0, 8), ...primaryPhraseLines.slice(0, 4), ...secondaryCommitLines.slice(0, 4)].join(' ; ')
          writeErrNote = ` [unresolved.log write failed (${we.code || we.message}); commit: ${commitSummary}]`
          try { process.stderr.write(`[volume-takers] RECOVERY WRITE FAILED (${takeDir}): ${we.code || we.message} | ${commitSummary}\n`) } catch {}
        }
      }
      cleanupDir(settledOk, writeFailed)
      const preservedDir = fs.existsSync(takeDir) ? takeDir : null
      if (settledOk) return resolve(j)
      const baseMsg = ((j.error || (j.settled === true && (abnormalExit || code !== 0) ? `abnormal exit (code ${code ?? 'null'}, sig ${sig ?? 'none'}) after settled output` : null)) || (timedOut
        ? `timeout after ${Math.round(timeoutMs / 1000)}s${tail ? ': ' + tail : ''}`
        : (tail ? `no result (exit ${code ?? sig}): ${tail}` : `no result (exit ${code ?? sig})`))) + writeErrNote
      const err = new Error(baseMsg)
      err.offer = j.offer || null
      err.stateFile = j.state_file || null
      err.exitCode = code
      err.flockBusy = false
      err.committed = primaryHashLines.length > 0 || primaryPhraseLines.length > 0 || secondaryCommitLines.length > 0 || j.settled === true || abnormalExit
      err.takeDir = preservedDir
      reject(err)
    }
    // detached: true places the crosser and any seqob-cli children in their own process group so
    // timeout escalation terminates the entire subtree before locks are released. When lockFd is
    // supplied, passing it on stdio[3] ensures BOTH Node and the detached crosser share the locked
    // open file description, so the kernel flock stays held even if Node itself crashes or exits.
    let p
    try {
      const stdio = lockFd != null ? ['ignore', 'pipe', 'pipe', lockFd] : ['ignore', 'pipe', 'pipe']
      p = spawn(bin, args, { stdio, detached: true })
    } catch (err) {
      cleanupDir(false)
      return reject(err)
    }
    const waitStream = (s) => !s || s.destroyed || s.readableEnded
      ? Promise.resolve()
      : new Promise((r) => { s.once('end', r); s.once('close', r); s.once('error', r) })
    streamsDone = Promise.all([waitStream(p.stdout), waitStream(p.stderr)])
    const kill = setTimeout(() => {
      timedOut = true
      signalGroup('SIGTERM')
      killHard = setTimeout(() => {
        signalGroup('SIGKILL')
        finishAfterGroupGone(null, 'SIGKILL')
      }, killGraceMs)
    }, timeoutMs)
    // Register error/close handlers BEFORE attaching stream listeners so EMFILE/ENFILE spawns
    // with null stdio streams never throw an uncaught exception or leak takeDir.
    p.on('error', (err) => {
      // Only treat as terminal if the child never spawned; errors emitted during kill() on a
      // live child must wait for 'close' so locks are never released while the process still runs.
      if (spawned || finished || terminating) return
      finished = true
      clearTimers()
      cleanupDir(false)
      reject(new Error(`spawn ${bin}: ${err.message}`))
    })
    p.on('spawn', () => {
      spawned = true
      if (p.pid != null) activeChildGroups.add(p.pid)
    })
    p.on('close', (code, sig) => {
      finishAfterGroupGone(code, sig)
    })
    p.stdout?.on('error', () => { streamErrored = true })
    p.stderr?.on('error', () => { streamErrored = true })
    p.stdout?.on('data', appendStdout)
    p.stderr?.on('data', appendStderr)
  })
}

export function openValidatedLockFd (lockPath) {
  if (!lockPath) throw new Error('wallet_lock path must be configured')
  fs.mkdirSync(path.dirname(lockPath), { recursive: true })
  const openFlags = fs.constants.O_RDONLY | (fs.constants.O_NOFOLLOW || 0) | (fs.constants.O_NONBLOCK || 0)
  let fd
  try {
    fd = fs.openSync(lockPath, openFlags)
  } catch (e) {
    if (e?.code !== 'ENOENT') throw e
    try {
      fd = fs.openSync(lockPath, openFlags | fs.constants.O_CREAT | fs.constants.O_EXCL, 0o644)
      try { fs.fchmodSync(fd, 0o644) } catch {}
    } catch (e2) {
      if (e2?.code !== 'EEXIST') throw e2
      fd = fs.openSync(lockPath, openFlags)
    }
  }
  try {
    if (!fs.fstatSync(fd).isFile()) throw new Error(`wallet_lock ${lockPath} is not a regular file`)
    return fd
  } catch (e) {
    try { fs.closeSync(fd) } catch {}
    throw e
  }
}

export function extractFlagValue (args, flag) {
  if (!Array.isArray(args)) return null
  const eqPrefix = `${flag}=`
  let val = null
  for (let i = 0; i < args.length; i++) {
    const a = String(args[i])
    if (a === flag && i + 1 < args.length) { val = String(args[i + 1]); i++ }
    else if (a.startsWith(eqPrefix)) val = a.slice(eqPrefix.length)
  }
  return val && val.trim() ? val.trim() : null
}

export function hasLiveWalletSpender (wallet, procRoot = '/proc', keyFile = null) {
  if (!wallet) return true
  let entries
  // Fail closed if /proc cannot be enumerated or any existing process cannot be inspected.
  try { entries = fs.readdirSync(procRoot) } catch { return true }
  const me = String(process.pid)
  const keyTargets = new Set()
  if (keyFile) {
    keyTargets.add(keyFile)
    try { keyTargets.add(fs.realpathSync(keyFile)) } catch {}
  }
  for (const ent of entries) {
    if (!/^\d+$/.test(ent) || ent === me) continue
    const pidDir = path.join(procRoot, ent)
    let stat, raw
    try {
      stat = fs.readFileSync(path.join(pidDir, 'stat'), 'utf8')
      const rp = stat.lastIndexOf(')')
      if (rp < 0) return true
      const state = stat.slice(rp + 2).split(' ', 1)[0]
      if (state === 'Z' || state === 'X') continue
      raw = fs.readFileSync(path.join(pidDir, 'cmdline'))
    } catch (e) {
      if (e?.code === 'ENOENT' || e?.code === 'ESRCH') continue
      // Any permission/IO error (EACCES, EMFILE, etc.) fails closed identically to Python.
      return true
    }
    const argv = raw.toString('utf8').split('\0').filter(Boolean)
    if (!argv.length) continue
    const prog = path.basename(argv[0])
    if (prog === 'seqob-cli' && argv.includes('covfill') && extractFlagValue(argv, '-seq-wallet') === wallet) return true
    if (keyTargets.size && prog === 'seqob-cli' && argv.includes('lift')) {
      const kf = extractFlagValue(argv, '-taker-key-file')
      if (kf && (keyTargets.has(kf) || (() => { try { return keyTargets.has(fs.realpathSync(kf)) } catch { return false } })())) return true
    }
  }
  return false
}

export function acquireWalletLock (lockPath, waitSeconds = 15) {
  // Open and validate the inode ONCE (O_NOFOLLOW | O_NONBLOCK + fstat isFile), then acquire
  // LOCK_EX directly on that open file description via `flock -x 3` (never reopening lockPath).
  // Node keeps `fd` open until the caller invokes release() AFTER ensureGroupDead() confirms
  // every descendant has exited, guaranteeing the kernel lock outlives the whole process tree
  // and cleanly separating lock-acquisition exit 75 from child command exit codes.
  const fd = openValidatedLockFd(lockPath)
  return new Promise((resolve, reject) => {
    let done = false
    const release = () => { try { fs.closeSync(fd) } catch {} }
    let proc
    try {
      proc = spawn('flock', ['-x', '-w', String(waitSeconds), '-E', '75', '3'], {
        stdio: ['ignore', 'ignore', 'ignore', fd],
      })
    } catch (e) {
      release()
      return reject(e)
    }
    activeLockWaiters.add(proc)
    proc.on('error', (e) => {
      activeLockWaiters.delete(proc)
      if (done) return
      done = true
      release()
      reject(new Error(`flock acquire: ${e.message}`))
    })
    proc.on('close', (code, sig) => {
      activeLockWaiters.delete(proc)
      if (done) return
      done = true
      if (code === 0) return resolve({ fd, release })
      release()
      const err = new Error(code === 75 ? `wallet lock busy (${lockPath})` : `flock acquire failed (exit ${code ?? sig})`)
      err.exitCode = code
      err.flockBusy = code === 75
      reject(err)
    })
  })
}

export async function drainInFlight ({ getCount, drainMs = 20000, pollMs = 50, onForceTerm, onForceKill, killWaitMs = 2000, postKillWaitMs = 2000 }) {
  const deadline = Date.now() + Math.max(0, drainMs)
  while (getCount() > 0 && Date.now() < deadline) {
    await new Promise((r) => setTimeout(r, pollMs))
  }
  if (getCount() <= 0) return { drained: true, forced: false }
  if (onForceTerm) onForceTerm()
  const killDeadline = Date.now() + Math.max(0, killWaitMs)
  while (getCount() > 0 && Date.now() < killDeadline) {
    await new Promise((r) => setTimeout(r, pollMs))
  }
  if (getCount() > 0 && onForceKill) {
    onForceKill()
    // Wait for child close/group-gone bookkeeping & takeDir cleanup after SIGKILL.
    const postDeadline = Date.now() + Math.max(0, postKillWaitMs)
    while (getCount() > 0 && Date.now() < postDeadline) {
      await new Promise((r) => setTimeout(r, pollMs))
    }
  }
  return { drained: getCount() <= 0, forced: true }
}

export const TREE_BALANCE_FAST_MS = 4000
export const TREE_BALANCE_SLOW_MS = 25000

function isBalanceTimeoutError (err) {
  if (!err || err instanceof SyntaxError) return false
  if (err.name === 'TimeoutError' || err.name === 'AbortError') return true
  const code = err.code || err.cause?.code
  if (code === 'ETIMEDOUT' || code === 'ABORT_ERR' || code === 'UND_ERR_HEADERS_TIMEOUT' || code === 'UND_ERR_BODY_TIMEOUT') return true
  return false
}

function isPlainObject (v) {
  if (!v || typeof v !== 'object' || Array.isArray(v)) return false
  const proto = Object.getPrototypeOf(v)
  return proto === Object.prototype || proto === null
}

function parseLiveAtoms (live, assetId) {
  if (!Object.prototype.hasOwnProperty.call(live, assetId)) return 0n
  const raw = live[assetId]
  if (raw === undefined) return 0n
  if (typeof raw === 'bigint') return raw >= 0n ? raw : null
  if (typeof raw === 'number') return Number.isSafeInteger(raw) && raw >= 0 ? BigInt(raw) : null
  if (typeof raw === 'string' && /^\d+$/.test(raw)) return BigInt(raw)
  return null
}

// Probes idle tree wallets' `/balance` in parallel so a wallet occupied with background upkeep
// never stalls selection behind sequential 30s timeouts, atomically claims `pick.w.busy = true`
// before returning, and distinguishes timeouts/errors/contention from genuine insufficient funds.
export async function pickTreeWallet ({
  wallets,
  pair,
  side,
  usd,
  legs,
  minUsd = 50,
  fetchBalance,
  fastTimeoutMs = TREE_BALANCE_FAST_MS,
  slowTimeoutMs = TREE_BALANCE_SLOW_MS,
  isStopping = () => false,
}) {
  if (isStopping()) throw new Error('aborted on shutdown')
  const idle = wallets.filter((x) => !x.busy)
  if (!idle.length) throw new Error('no idle wallet')

  const selectFrom = (entries) => {
    let pick = null
    let evaluatedIdle = 0
    let hadInvalid = false
    for (const { w, live } of entries) {
      if (pick && pick.w.busy) pick = null
      if (w.busy) continue
      if (!isPlainObject(live)) {
        hadInvalid = true
        continue
      }
      let validWallet = true
      let walletPick = null
      for (const s of [side, side === 'buy' ? 'sell' : 'buy']) {
        const [payT, payPx] = legs[s]
        const atoms = parseLiveAtoms(live, payT.id)
        if (atoms === null) { validWallet = false; break }
        const can = (Number(atoms) / 10 ** payT.precision) * payPx * 0.98
        if (can >= usd) { walletPick = { w, s, usd }; break }
        if (!walletPick && can >= minUsd) walletPick = { w, s, usd: can }
      }
      if (!validWallet) {
        hadInvalid = true
        continue
      }
      evaluatedIdle++
      if (walletPick && walletPick.usd === usd) { pick = walletPick; break }
      if (!pick && walletPick) pick = walletPick
    }
    if (pick && pick.w.busy) pick = null
    return { pick, evaluatedIdle, hadInvalid }
  }

  const probeAll = async (candidates, timeoutMs) => {
    const active = candidates.filter((w) => !w.busy)
    if (!active.length) return { entries: [], timedOut: [], hadTimeout: false, hadError: false }
    const results = await Promise.allSettled(
      active.map(async (w) => {
        const res = await fetchBalance(w, timeoutMs)
        if (!isPlainObject(res)) throw new Error('invalid balance response')
        const live = res.live
        if (!isPlainObject(live)) {
          throw new Error('missing or invalid live balance map')
        }
        return { w, live }
      }),
    )
    const entries = []
    const timedOut = []
    let hadTimeout = false
    let hadError = false
    for (let i = 0; i < results.length; i++) {
      const r = results[i]
      if (r.status === 'fulfilled') {
        entries.push(r.value)
      } else if (isBalanceTimeoutError(r.reason)) {
        hadTimeout = true
        timedOut.push(active[i])
      } else {
        hadError = true
      }
    }
    return { entries, timedOut, hadTimeout, hadError }
  }

  const fast = await probeAll(idle, fastTimeoutMs)
  if (isStopping()) throw new Error('aborted on shutdown')
  let { pick, evaluatedIdle, hadInvalid } = selectFrom(fast.entries)
  let hadTimeout = fast.hadTimeout
  let hadError = fast.hadError || hadInvalid
  if (!pick && fast.timedOut.length > 0 && slowTimeoutMs > fastTimeoutMs) {
    const slow = await probeAll(fast.timedOut, slowTimeoutMs)
    if (isStopping()) throw new Error('aborted on shutdown')
    const slowSel = selectFrom(slow.entries)
    evaluatedIdle += slowSel.evaluatedIdle
    pick = slowSel.pick
    hadTimeout = slow.hadTimeout
    hadError = hadError || slow.hadError || slowSel.hadInvalid
  }
  if (!pick) {
    if (hadTimeout) {
      throw new Error('wallet-balance-timeout: idle wallet(s) timed out on /balance for ' + pair.base + '/' + pair.quote)
    }
    if (hadError) {
      throw new Error('wallet-balance-error: idle wallet(s) failed /balance for ' + pair.base + '/' + pair.quote)
    }
    if (evaluatedIdle === 0) {
      throw new Error('no idle wallet')
    }
    throw new Error('no-funds: no idle wallet holds $' + minUsd + ' of ' + pair.base + ' or ' + pair.quote)
  }
  // Claim synchronously before returning so concurrent trade() calls cannot double-select pick.w.
  pick.w.busy = true
  return pick
}

const isMain = (() => {
  if (!process.argv[1]) return false
  try { return import.meta.url === pathToFileURL(fs.realpathSync(process.argv[1])).href } catch {
    return import.meta.url === pathToFileURL(path.resolve(process.argv[1])).href
  }
})()

async function runCli () {
const arg = (n) => { const i = process.argv.indexOf(n); return i > 0 ? process.argv[i + 1] : null }
const cfg = JSON.parse(fs.readFileSync(arg('--config'), 'utf8'))
const DRY = process.argv.includes('--dry-run')
const STATE = cfg.state_dir; fs.mkdirSync(STATE, { recursive: true })
const log = (...a) => console.log(new Date().toISOString(), ...a)
const now = () => Date.now()
const sleep = (ms) => new Promise((r) => setTimeout(r, ms))

const RAILS = ['tree', 'pln', 'onchain']
const ASSETS = Object.fromEntries(cfg.assets.map((a) => [a.ticker, a]))   // {ticker, id, precision, feed}
const PAIRS = cfg.pairs.map((p) => ({ ...p, key: `${p.base}/${p.quote}`, rails: p.rails || (p.base === 'BTC' || p.quote === 'BTC' ? ['tree', 'pln'] : ['tree', 'pln', 'onchain']) }))
const MIX = cfg.rail_mix || { tree: 0.5, pln: 0.4, onchain: 0.1 }
const LIMIT = cfg.rail_concurrency || { tree: 4, pln: 8, onchain: 2 }
const SIZE = cfg.size_usd || { min: 50, max: 25000 }
const RAMP = { steps: [0.1, 0.5, 1], step_minutes: 120, clean_minutes: 30, max_cpu_pressure: 25, max_load_share: 0.75, min_success: 0.98, max_tree_p95_ms: 30000,
  max_probe_worse_ms: 1000, probe_seconds: 300, ...(cfg.ramp || {}) }
const normBounds = (s) => {
  const min = Number(s?.min), max = Number(s?.max)
  return Number.isFinite(min) && Number.isFinite(max) && min > 0 && max >= min ? { min, max } : null
}
const meanSizeOf = (s) => { const b = normBounds(s); return !b ? NaN : b.max === b.min ? b.min : (b.max - b.min) / Math.log(b.max / b.min) }   // log-uniform mean
const meanSize = meanSizeOf(SIZE)
const railSizeOf = (pair, rail) => pair.size_usd || cfg.rail_size_usd?.[rail] || SIZE
const railMultOf = (rail) => {
  const raw = cfg.rail_rate_mult?.[rail]
  if (raw == null) return 1
  const m = Number(raw)
  if (!Number.isFinite(m) || m < 0) throw new Error(`invalid rail_rate_mult.${rail}: ${JSON.stringify(raw)}`)
  return m
}
for (const [r, v] of Object.entries(cfg.rail_rate_mult || {})) {
  if (v == null) continue
  const m = Number(v)
  if (!Number.isFinite(m) || m < 0) throw new Error(`invalid rail_rate_mult.${r}: ${JSON.stringify(v)}`)
}
for (const [label, b] of [['size_usd', SIZE], ...Object.entries(cfg.rail_size_usd || {}).map(([r, v]) => [`rail_size_usd.${r}`, v]), ...PAIRS.filter((p) => p.size_usd).map((p) => [`pair ${p.key} size_usd`, p.size_usd])]) {
  if (!normBounds(b)) throw new Error(`invalid ${label}: ${JSON.stringify(b)}`)
}
const activeRails = () => RAILS.filter((r) => (MIX[r] || 0) > 0 && railMultOf(r) > 0 && (r !== 'tree' || wallets.length || DRY) && PAIRS.some((p) => p.rails.includes(r)))

// ---- the price feed
let feed = {}, prevMid = {}, currMid = {}
const px = (t) => { const a = ASSETS[t]; const v = feed[a.feed] ?? feed[t]; const n = Number(v && typeof v === 'object' ? v.price : v); return n > 0 ? n : null }
async function readFeed () {
  try {
    feed = await (await fetch(cfg.feed, { signal: AbortSignal.timeout(10000) })).json()
    for (const pair of PAIRS) {
      const pb = px(pair.base), pq = px(pair.quote)
      if (pb && pq) {
        if (currMid[pair.key] != null) prevMid[pair.key] = currMid[pair.key]
        currMid[pair.key] = pb / pq
      }
    }
  } catch (e) { log('feed:', e.message) }
}

// ---- what happened
const trades = []   // {t, pair, rail, side, usd, ok, ms, err}
const tradesFile = path.join(STATE, 'trades.jsonl')
const record = (r) => { trades.push(r); try { fs.appendFileSync(tradesFile, JSON.stringify(r) + '\n') } catch (e) { log('record:', e.message) } }
let busySkipped = { tree: 0, pln: 0, onchain: 0 }
let pausedSkipped = 0   // in-tree trades not made while the operator's finality waited on the anchor
const inFlight = { tree: 0, pln: 0, onchain: 0 }
let covenantWalletBusy = false
let probeInFlight = 0
const inFlightSlot = new Set()      // `${rail}:${pair.key}:${side}` — allows buy & sell in parallel without same-side collision
const inFlightPayAsset = new Set()  // on-chain pay-asset lock — prevents concurrent UTXO double-selection (txn-mempool-conflict)
const plnCooldown = createMakerCooldown(now)
const onchainSlotCooldown = new Map() // `${pair.key}:${side}` -> expiresAt
const onchainPayAssetCooldown = new Map() // `${payAsset}:${families}` -> expiresAt (separates interactive samechain vs wallet covenant spends)
const onchainPayAssetStreak = new Map() // `${payAsset}:${families}` -> consecutive insufficient-UTXO failure count
const onchainSlotNoOfferStreak = new Map() // `${pair.key}:${side}` -> consecutive 0-candidate no-offer count
const PLN_SETTLE_COOLDOWN_MS = parseNonNegInt(cfg.crosser?.pln_settle_cooldown_ms, 20000, 'crosser.pln_settle_cooldown_ms', { min: 0, max: 600000 })
const PLN_BUSY_COOLDOWN_MS = parseNonNegInt(cfg.crosser?.pln_busy_cooldown_ms, 90000, 'crosser.pln_busy_cooldown_ms', { min: 0, max: 600000 })
const PLN_BUSY_RETRIES = parseNonNegInt(cfg.crosser?.pln_busy_retries, 1, 'crosser.pln_busy_retries', { min: 0, max: 3 })
const PLN_MAX_AVOID = parseNonNegInt(cfg.crosser?.pln_max_avoid, 7, 'crosser.pln_max_avoid', { min: 1, max: 32 })
const ONCHAIN_SETTLE_COOLDOWN_MS = parseNonNegInt(cfg.crosser?.onchain_settle_cooldown_ms, 3000, 'crosser.onchain_settle_cooldown_ms', { min: 0, max: 600000 })
const ONCHAIN_BUSY_COOLDOWN_MS = parseNonNegInt(cfg.crosser?.onchain_busy_cooldown_ms, 18000, 'crosser.onchain_busy_cooldown_ms', { min: 0, max: 600000 })
// Keep drain ceiling comfortably below systemd TimeoutStopSec=45 (leaving headroom for kill waits + summary).
const SHUTDOWN_DRAIN_MS = parseNonNegInt(cfg.shutdown_drain_ms, 20000, 'shutdown_drain_ms', { min: 0, max: 35000 })
const pct = (xs, p) => { if (!xs.length) return null; const s = [...xs].sort((a, b) => a - b); return s[Math.min(s.length - 1, Math.floor(p * s.length))] }

// ---- executors
const wallets = (cfg.tree?.wallets || []).map((url) => ({ url, busy: false }))
async function walletTrade (url, pay, receive, amount) {
  const r = await fetch(url + '/trade', { method: 'POST', headers: { 'content-type': 'application/json' }, body: JSON.stringify({ pay, receive, amount: String(amount) }),
    signal: AbortSignal.timeout((cfg.tree?.timeout_seconds || 300) * 1000) })
  const j = await r.json().catch(() => ({}))
  if (!j.ok) throw new Error(j.why ? `${j.why}${j.error ? ': ' + j.error : ''}` : (j.error || 'HTTP ' + r.status))
  return j
}
const WALLET_LOCK_PATH = cfg.crosser?.wallet_lock || path.join(STATE, 'wallet.lock')
const BROADCAST_ARCHIVE_PATH = path.join(STATE, 'settled-broadcasts.jsonl')
async function crosserTake (pair, side, baseAtoms, families, extraAvoid = [], useWalletLock = false) {
  const c = cfg.crosser
  const base = ASSETS[pair.base].id, quote = ASSETS[pair.quote].id
  // Each concurrent -take gets a unique collision-resistant state subdir via mkdtempSync so
  // parallel runs never race on journal.json.tmp and PID recycling can never reuse a retained dir.
  fs.mkdirSync(c.state_dir, { recursive: true })
  const takeDir = fs.mkdtempSync(path.join(c.state_dir, 'take-'))
  let lock = null
  let spawnedRun = false
  try {
    if (stopping) throw new Error('aborted on shutdown')
    const args = ['-take', `${base}/${quote}`, '-take-side', side, '-take-amount', String(baseAtoms), '-take-families', families,
      '-relays', c.relays.join(','), '-state-dir', takeDir, ...(c.args || [])]
    const avoid = mergeAvoid(c.avoid, extraAvoid)
    if (avoid.length) args.push('-take-avoid', avoid.join(','))
    const sf = pair.spend_fee && typeof pair.spend_fee === 'object' ? pair.spend_fee[side] : pair.spend_fee
    if (sf != null) { const i = args.indexOf('-spend-fee'); if (i >= 0 && i + 1 < args.length) args[i + 1] = String(sf); else args.push('-spend-fee', String(sf)) }
    // On-chain takes (covenant and samechain) spend from the shared volume-taker wallet or
    // interactive taker key; hold an exclusive kernel flock on WALLET_LOCK_PATH shared between
    // Node's own OFD and the detached crosser's inherited fd 3, and verify no orphaned covfill
    // or lift from a prior crash is still active before spawning.
    if (useWalletLock) {
      const seqWallet = extractFlagValue(args, '-seq-wallet')
      const keyFile = extractFlagValue(args, '-taker-key-file')
      if (!seqWallet) throw new Error('onchain take requires -seq-wallet for orphan spender guard')
      lock = await acquireWalletLock(WALLET_LOCK_PATH, 15)
      if (hasLiveWalletSpender(seqWallet, '/proc', keyFile)) {
        const err = new Error(`orphaned onchain spender still active for wallet ${seqWallet}`)
        err.flockBusy = true
        throw err
      }
    }
    if (stopping) throw new Error('aborted on shutdown')
    spawnedRun = true
    return await runSubprocessTake({
      bin: c.bin,
      args,
      takeDir,
      timeoutMs: (c.timeout_seconds || 600) * 1000,
      lockFd: lock ? lock.fd : null,
      broadcastArchivePath: BROADCAST_ARCHIVE_PATH,
    })
  } catch (e) {
    // Only remove takeDir on pre-spawn setup errors; once runSubprocessTake starts, it owns cleanup
    // and preserves broadcasts.json, leg state files, and unresolved.log.
    if (!spawnedRun) { try { fs.rmSync(takeDir, { recursive: true, force: true }) } catch {} }
    throw e
  } finally {
    if (lock) lock.release()
  }
}

// A failed take's error as it is kept: the crosser reports a failed command as
// "<command>: exit status N (tail: line | line | ...)" with up to 20 of its lines, and the cause
// is the last of them, so the tail is cut to its last three lines; anything still over 600
// characters keeps its start and its end.
function errText (msg) {
  let m = String(msg ?? '?')
  const at = m.indexOf(' (tail: ')
  if (at >= 0) {
    const lines = m.slice(at + 8).replace(/\)\s*$/, '').split(' | ').map((l) => l.trim()).filter(Boolean)
    m = m.slice(0, at) + ' ... ' + lines.slice(-3).join(' | ')
  }
  return m.length > 600 ? m.slice(0, 200) + ' ... ' + m.slice(-395) : m
}

// The smallest in-tree trade a wallet is asked for when it cannot pay the size drawn.
const MIN_TREE_USD = 50

// One trade: `side` buy = the taker gets the base; usd its size.
async function trade (pair, rail, side, usd) {
  const b = ASSETS[pair.base], q = ASSETS[pair.quote]
  const pb = px(pair.base), pq = px(pair.quote)
  if (!pb || !pq) throw new Error('no price in the feed')
  if (DRY) { await sleep(rail === 'pln' ? 200 : rail === 'tree' ? 3000 : 1500); if (Math.random() < (cfg.dry_fail || 0.005)) throw new Error('dry-run failure'); return {} }
  if (rail === 'tree') {
    // Each wallet pays with what it holds: random sides drain a wallet of the asset they keep
    // paying (it then answered "no-funds" a third of the time), so the side drawn is taken when a
    // wallet can pay it, else the other side, which trades the wallet back toward balance; with
    // neither, the largest trade one side can pay, at least MIN_TREE_USD.
    const legs = { buy: [q, pq, b], sell: [b, pb, q] }
    const atomsOf = (t, p, v) => Math.max(1, Math.round(v / p * 10 ** t.precision))
    const pick = await pickTreeWallet({
      wallets,
      pair,
      side,
      usd,
      legs,
      minUsd: MIN_TREE_USD,
      isStopping: () => stopping,
      fetchBalance: async (w, timeoutMs) => {
        const r = await fetch(w.url + '/balance', { method: 'POST', body: '{}', signal: AbortSignal.timeout(timeoutMs) })
        if (!r.ok) throw new Error('HTTP ' + r.status)
        return r.json()
      },
    })
    try {
      const [payT, payPx, recvT] = legs[pick.s]
      const r = await walletTrade(pick.w.url, payT.id, recvT.id, atomsOf(payT, payPx, pick.usd))
      return { ...r, side: pick.s, usd: pick.usd }
    } finally { pick.w.busy = false }
  }
  const atoms = Math.max(1, Math.round(usd / pb * 10 ** b.precision))
  if (rail === 'pln') {
    return runPlnTakeWithRetry({
      plnKey: `${pair.key}:${side}`,
      cooldown: plnCooldown,
      settleCooldownMs: PLN_SETTLE_COOLDOWN_MS,
      busyCooldownMs: PLN_BUSY_COOLDOWN_MS,
      maxRetries: PLN_BUSY_RETRIES,
      maxAvoid: PLN_MAX_AVOID,
      takeFn: (avoid) => crosserTake(pair, side, atoms, 'pureln', avoid),
      isStopping: () => stopping,
    })
  }
  const onchainKey = `${pair.key}:${side}`
  const famList = onchainFamiliesOf(pair, side)
  const paySourceKey = paySourceKeyOf(pair, side, famList)
  const usesWallet = famList.includes('covenant') || famList.includes('samechain')
  try {
    const r = await crosserTake(pair, side, atoms, famList.join(','), [], usesWallet)
    onchainPayAssetStreak.delete(paySourceKey)
    onchainSlotNoOfferStreak.delete(onchainKey)
    if (ONCHAIN_SETTLE_COOLDOWN_MS > 0) onchainSlotCooldown.set(onchainKey, now() + ONCHAIN_SETTLE_COOLDOWN_MS)
    return r
  } catch (e) {
    const errMsg = String(e.message || '')
    if (isInsufficientUtxoError(errMsg)) {
      const streak = onchainPayAssetStreak.get(paySourceKey) || 0
      onchainPayAssetStreak.set(paySourceKey, streak + 1)
      onchainPayAssetCooldown.set(paySourceKey, now() + nextBackoffMs(streak))
    }
    if (isNoLiquidityOfferError(errMsg)) {
      const streak = onchainSlotNoOfferStreak.get(onchainKey) || 0
      onchainSlotNoOfferStreak.set(onchainKey, streak + 1)
      onchainSlotCooldown.set(onchainKey, now() + nextBackoffMs(streak, { baseMs: 60000, maxMs: ONCHAIN_NO_OFFER_MAX_BACKOFF_MS }))
    } else {
      if (isOnchainCollisionError(errMsg) || /\([1-9]\d* candidates?\b/.test(errMsg)) {
        onchainSlotNoOfferStreak.delete(onchainKey)
      }
      if (isOnchainCollisionError(errMsg) && ONCHAIN_BUSY_COOLDOWN_MS > 0) {
        onchainSlotCooldown.set(onchainKey, now() + ONCHAIN_BUSY_COOLDOWN_MS)
      } else if (ONCHAIN_SETTLE_COOLDOWN_MS > 0) {
        onchainSlotCooldown.set(onchainKey, now() + ONCHAIN_SETTLE_COOLDOWN_MS)
      }
    }
    throw e
  }
}

let stopping = false
// ---- the schedule
function pickSide (pair) {
  // lean with the feed: after a move up, more buyers (0.65), after a move down, more sellers
  const m = currMid[pair.key], was = prevMid[pair.key]
  const lean = m && was ? Math.sign(m - was) * 0.15 : 0
  return Math.random() < 0.5 + lean ? 'buy' : 'sell'
}
const pickUsd = (s) => { const b = normBounds(s); return !b ? NaN : b.max === b.min ? b.min : Math.exp(Math.log(b.min) + Math.random() * Math.log(b.max / b.min)) }

// Each rail ramps independently so an issue on one rail (e.g. in-tree watchtower/finality
// latency) never throttles healthy rails (e.g. pure-LN or on-chain); host-level CPU pressure
// still gates every rail together.
const railState = Object.fromEntries(RAILS.map((r) => [r, { step: 0, stepStarted: now(), cleanSince: now(), holdReason: null }]))
let probeBase = null
const probes = []
function onchainFamiliesOf (pair, side) {
  const raw = (pair.onchain_families && typeof pair.onchain_families === 'object' ? pair.onchain_families[side] : pair.onchain_families) || 'covenant,samechain'
  return parseFamilies(raw)
}
function launch (pair, rail, sizeBounds) {
  // an in-tree trade waits for the operator's finality; Lightning and the chain do not, so they
  // go on at their own share while the anchor holds it (the share of the tree is not moved onto
  // them: each rail keeps the pace the mix gives it)
  if (stopping) return
  if (rail === 'tree' && chainWait) { pausedSkipped++; return }
  if (inFlight[rail] >= (LIMIT[rail] || 1)) { busySkipped[rail]++; return }
  const side = pickSide(pair)
  const slotKey = slotKeyOf(rail, pair.key, side)
  const pairSideKey = `${pair.key}:${side}`
  const payAsset = rail === 'onchain' ? payAssetOf(pair, side) : null
  const onchainFams = rail === 'onchain' ? onchainFamiliesOf(pair, side) : []
  const paySourceKey = rail === 'onchain' ? paySourceKeyOf(pair, side, onchainFams) : null
  const usesCovenantWallet = rail === 'onchain' && onchainFams.some((f) => f === 'covenant' || f === 'samechain')
  if (inFlightSlot.has(slotKey)) { busySkipped[rail]++; return }
  if (rail === 'pln' && (plnCooldown.isSlotCooling(pairSideKey) || plnCooldown.count(pairSideKey) >= PLN_MAX_AVOID)) { busySkipped.pln++; return }
  if (rail === 'onchain') {
    if (usesCovenantWallet && covenantWalletBusy) { busySkipped.onchain++; return }
    if (inFlightPayAsset.has(payAsset)) { busySkipped.onchain++; return }
    const payUntil = onchainPayAssetCooldown.get(paySourceKey) || 0
    if (payUntil > now()) { busySkipped.onchain++; return }
    if (payUntil) onchainPayAssetCooldown.delete(paySourceKey)
    const until = onchainSlotCooldown.get(pairSideKey) || 0
    if (until > now()) { busySkipped.onchain++; return }
    if (until) onchainSlotCooldown.delete(pairSideKey)
  }
  const usd = pickUsd(sizeBounds)
  if (!(usd > 0)) return
  inFlight[rail]++
  inFlightSlot.add(slotKey)
  if (payAsset) inFlightPayAsset.add(payAsset)
  if (usesCovenantWallet) covenantWalletBusy = true
  const t0 = now()
  trade(pair, rail, side, usd).then(
    (r) => record({ t: t0, pair: pair.key, rail, side: r.side || side, usd: Math.round((r.usd || usd) * 100) / 100, ok: true, ms: now() - t0, family: r.family }),
    (e) => {
      // Do not poison rolling success rates or falsely trigger HOLD when a clean service stop
      // aborts an in-flight trade or when wallet.lock contention times out (flock -E 75).
      if (stopping) { log(`shutdown-abort ${rail} ${pair.key} ${side}: ${errText(e.message)}${e?.takeDir ? ' (saved ' + e.takeDir + ')' : ''}`); return }
      if (e?.flockBusy) { busySkipped[rail]++; log(`wallet-lock-busy ${rail} ${pair.key} ${side}`); return }
      if (e?.takeDir) log(`unresolved-take ${rail} ${pair.key} ${side}: saved ${e.takeDir}`)
      record({ t: t0, pair: pair.key, rail, side, usd: Math.round(usd * 100) / 100, ok: false, ms: now() - t0, err: errText(e.message) })
    },
  ).finally(() => {
    inFlight[rail]--
    inFlightSlot.delete(slotKey)
    if (payAsset) inFlightPayAsset.delete(payAsset)
    if (usesCovenantWallet) covenantWalletBusy = false
  })
}

// ---- the operator's finality (cfg.chain: its /v1/chain): while finality is stalled
// the in-tree rail makes no trade, and the ramp holds where it is, a pause and not a fault, never
// stepping back for it; the Lightning and on-chain rails, which need no Arca finality, trade on
let chainWait = null
async function readChain () {
  if (!cfg.chain) return
  try {
    const c = await (await fetch(cfg.chain, { signal: AbortSignal.timeout(10000) })).json()
    chainWait = chainPauseReason(c)
  } catch { chainWait = null }
}

// the kernel's CPU pressure: the share (%) of the last minute some task waited for a CPU, or null
function cpuPressure () {
  try {
    const m = /some avg10=[\d.]+ avg60=([\d.]+)/.exec(fs.readFileSync('/proc/pressure/cpu', 'utf8'))
    return m ? Number(m[1]) : null
  } catch { return null }
}

// ---- the ramp's rules, over what happened lately
function globalRules () {
  const broken = []
  // The box is too busy when its tasks wait for a CPU: the kernel's CPU pressure, the share of the
  // last minute some task was ready and waiting. The load average counts every runnable task, a
  // build at nice 19 in a slice of two cores as much as a maker, so it holds the ramp for work
  // that yields to everything else; it is the rule only where the kernel keeps no pressure.
  const psi = cpuPressure()
  if (psi != null) {
    if (psi > RAMP.max_cpu_pressure) broken.push(`CPU pressure ${psi.toFixed(1)}% over ${RAMP.max_cpu_pressure}% (tasks waiting for a CPU, over the last minute)`)
  } else {
    const load = os.loadavg()[0], cores = os.cpus().length
    if (load > RAMP.max_load_share * cores) broken.push(`load ${load.toFixed(1)} over ${Math.round(RAMP.max_load_share * 100)}% of ${cores} cores`)
  }
  return broken
}
function railRules (rail) {
  const broken = []
  const sample = railSuccessSample(trades, rail, now())
  if (sample.length) {
    const s = sample.filter((x) => x.ok).length / sample.length
    if (s < RAMP.min_success) broken.push(`${rail} success ${(s * 100).toFixed(1)}%`)
  }
  if (rail === 'tree') {
    const tree = trades.filter((x) => x.rail === 'tree' && x.ok && x.t > now() - 15 * 60e3).map((x) => x.ms)
    const p95 = pct(tree, 0.95)
    if (tree.length >= 20 && p95 > RAMP.max_tree_p95_ms) broken.push(`in-tree p95 ${p95} ms`)
    if (chainWait) broken.push(`PAUSE (in-tree only): the operator's finality waits on ${chainWait}`)
    const lastProbes = probes.slice(-3).filter((x) => x.ok).map((x) => x.ms)
    if (probeBase != null && lastProbes.length && Math.min(...lastProbes) > probeBase + RAMP.max_probe_worse_ms) {
      broken.push(`a wallet's trade ${Math.min(...lastProbes)} ms, ${probeBase} ms at the first step`)
    }
  }
  return broken
}
function rampTick () {
  const gBroken = globalRules()
  for (const rail of activeRails()) {
    const st = railState[rail]
    const broken = [...gBroken, ...railRules(rail)]
    if (broken.length) {
      if (!st.holdReason) log(`HOLD ${rail} at step`, st.step, `(${RAMP.steps[st.step]}):`, broken.join('; '))
      st.holdReason = broken.join('; '); st.cleanSince = now()
      const onlyPause = broken.every((b) => b.startsWith('PAUSE'))
      if (!onlyPause && st.step > 0 && now() - st.stepStarted > 10 * 60e3) {
        st.step--; st.stepStarted = now(); log(`HOLD ${rail}: back to step`, st.step, `(${RAMP.steps[st.step]})`)
      }
      continue
    }
    if (st.holdReason) { log(`clear ${rail}:`, st.holdReason); st.holdReason = null }
    if (st.step < RAMP.steps.length - 1 && now() - st.stepStarted > RAMP.step_minutes * 60e3 && now() - st.cleanSince > RAMP.clean_minutes * 60e3) {
      st.step++; st.stepStarted = now(); st.cleanSince = now(); log(`RAMP ${rail} to step`, st.step, `(${RAMP.steps[st.step]})`)
    }
  }
}
async function probe () {
  const p = cfg.probe; if (!p || stopping) return
  if (chainWait) return   // the probe is an in-tree trade
  probeInFlight++
  const t0 = now()
  try {
    const usd = p.usd || 20, side = probes.length % 2 ? 'sell' : 'buy'
    const b = ASSETS[p.base], q = ASSETS[p.quote]
    const [pay, receive, payT, payPx] = side === 'buy' ? [q.id, b.id, q, px(p.quote)] : [b.id, q.id, b, px(p.base)]
    if (!DRY) await walletTrade(p.wallet, pay, receive, Math.max(1, Math.round(usd / payPx * 10 ** payT.precision))); else await sleep(2500)
    probes.push({ t: t0, ok: true, ms: now() - t0 })
    if (railState.tree.step === 0 && probeBase == null) probeBase = now() - t0
  } catch (e) { probes.push({ t: t0, ok: false, ms: now() - t0, err: e.message }) }
  finally { probeInFlight-- }
}

function summary () {
  const day = now() - 86400e3, hour = now() - 3600e3
  trimTradesWindow(trades, day, RAILS, 50)
  const per = {}
  for (const x of trades) {
    if (x.t < day) continue
    const s = per[x.pair] ||= { usd24h: 0, trades24h: 0, failed24h: 0, usd1h: 0 }
    if (x.ok) { s.usd24h += x.usd; s.trades24h++; if (x.t > hour) s.usd1h += x.usd } else s.failed24h++
  }
  for (const s of Object.values(per)) { s.usd24h = Math.round(s.usd24h); s.usd1h = Math.round(s.usd1h); s.pace_per_day = s.usd1h * 24 }
  const rails = {}
  const railSteps = {}
  for (const rail of RAILS) {
    const st = railState[rail]
    const r = trades.filter((x) => x.rail === rail && x.t > hour)
    const ok = r.filter((x) => x.ok)
    rails[rail] = { step: st.step, share: RAMP.steps[st.step], hold: st.holdReason, trades1h: r.length, success: r.length ? +(ok.length / r.length).toFixed(4) : null, p50_ms: pct(ok.map((x) => x.ms), 0.5), p95_ms: pct(ok.map((x) => x.ms), 0.95),
      busy_skipped: busySkipped[rail], in_flight: inFlight[rail], top_errors: topErrors(r) }
    railSteps[rail] = st.step
  }
  const active = activeRails()
  const safeStep = active.length ? Math.min(...active.map((r) => railState[r].step)) : 0
  const holdSummary = active.filter((r) => railState[r].holdReason).map((r) => `${r}: ${railState[r].holdReason}`).join(' | ') || null
  const s = { at: new Date().toISOString(), step: safeStep, share: RAMP.steps[safeStep], hold: holdSummary, rail_steps: railSteps, cpu_pressure: cpuPressure(), load: os.loadavg().map((x) => +x.toFixed(2)), cores: os.cpus().length,
    probe_ms: probes.slice(-3).map((x) => (x.ok ? x.ms : 'failed')), probe_base_ms: probeBase, pairs: per, rails,
    paused: chainWait, tree_skipped_paused: pausedSkipped, dry_run: DRY }
  fs.writeFileSync(path.join(STATE, 'summary.json'), JSON.stringify(s, null, 1))
  fs.writeFileSync(path.join(STATE, 'ramp.json'), JSON.stringify({ step: safeStep, rail_steps: railSteps, probeBase }))
  const tot = Object.values(per).reduce((a, x) => a + x.usd1h, 0)
  const stepStr = RAILS.map((r) => `${r}:${railState[r].step}(${RAMP.steps[railState[r].step]})${railState[r].holdReason ? '[HOLD]' : ''}`).join(' ')
  log(`steps ${stepStr}${holdSummary ? ' | ' + holdSummary : ''} | last hour $${tot.toLocaleString('en-US')} (pace $${(tot * 24).toLocaleString('en-US')}/day) | ` +
    Object.entries(rails).map(([k, v]) => `${k} ${v.trades1h} ok ${v.success ?? '-'} p95 ${v.p95_ms ?? '-'} busy ${v.busy_skipped}`).join(' | ') + ` | load ${s.load[0]}`)
}
// The commonest errors: alike ones counted together (long hex ids, which differ trade to trade,
// folded to <id>), each with its count and one message whole, as the trade recorded it.
function topErrors (r) {
  const c = {}
  for (const x of r) {
    if (x.ok) continue
    const raw = x.err || '?', k = raw.replace(/[0-9a-f]{16,}/gi, '<id>').slice(0, 300)
    c[k] = c[k] ? [c[k][0] + 1, c[k][1]] : [1, raw.slice(0, 300)]
  }
  return Object.entries(c).sort((a, b) => b[1][0] - a[1][0]).slice(0, 3).map(([k, [n, ex]]) => ({ error: k, count: n, example: ex }))
}

// ---- resume: what the last run reached, and the trades of the last day
try {
  const r = JSON.parse(fs.readFileSync(path.join(STATE, 'ramp.json'), 'utf8'))
  const maxStep = RAMP.steps.length - 1
  for (const rail of RAILS) {
    const saved = r.rail_steps && typeof r.rail_steps[rail] === 'number' ? r.rail_steps[rail] : r.step
    if (typeof saved === 'number' && Number.isFinite(saved)) railState[rail].step = Math.max(0, Math.min(Math.floor(saved), maxStep))
  }
  probeBase = r.probeBase ?? null
} catch {}
try { for (const l of fs.readFileSync(tradesFile, 'utf8').split('\n')) { if (!l) continue; const x = JSON.parse(l); if (x.t > now() - 86400e3) trades.push(x) } } catch {}
for (const rail of RAILS) { railState[rail].stepStarted = now(); railState[rail].cleanSince = now() }
log(`volume takers: ${PAIRS.length} pairs, $${cfg.usd_per_day_per_pair.toLocaleString('en-US')} a day each at full step, mean trade $${Math.round(meanSize)}, ` +
  `mix ${JSON.stringify(MIX)}, ${wallets.length} in-tree wallets, steps ${RAILS.map((r) => `${r}:${railState[r].step}(${RAMP.steps[railState[r].step]})`).join(' ')}${DRY ? ', DRY RUN' : ''}`)

await readFeed()
await readChain()
const timers = [
  setInterval(readFeed, 20000),
  setInterval(readChain, 60000),
  setInterval(summary, 60000),
  setInterval(rampTick, 30000),
]
if (cfg.probe) { probe(); timers.push(setInterval(probe, RAMP.probe_seconds * 1000)) }
if (wallets.length && !DRY) timers.push(setInterval(() => { if (!stopping) for (const w of wallets) fetch(w.url + '/advance', { method: 'POST', body: '{}' }).catch(() => {}) }, 60000))
let shutdownStarted = false
for (const s of ['SIGINT', 'SIGTERM']) process.on(s, () => {
  if (shutdownStarted) return
  shutdownStarted = true
  stopping = true
  for (const t of timers) clearInterval(t)
  const totalInFlight = () => RAILS.reduce((acc, r) => acc + inFlight[r], 0) + probeInFlight
  log(`stopping (${s}): draining ${totalInFlight()} in-flight trade(s) up to ${Math.round(SHUTDOWN_DRAIN_MS / 1000)}s`)
  drainInFlight({
    getCount: () => Math.max(totalInFlight(), activeChildGroups.size),
    drainMs: SHUTDOWN_DRAIN_MS,
    onForceTerm: () => {
      log(`stopping: drain timeout exceeded with ${totalInFlight()} in-flight; terminating remaining crosser groups`)
      killActiveSubprocesses('SIGTERM')
    },
    onForceKill: () => {
      log('stopping: SIGKILLing stubborn crosser groups')
      killActiveSubprocesses('SIGKILL')
    },
  }).then((res) => {
    try { summary() } catch (e) { log('summary on shutdown:', e.message) }
    if (!res?.drained && activeChildGroups.size > 0) {
      log(`stopping: exiting non-zero with ${activeChildGroups.size} crosser group(s) still active`)
      process.exit(1)
    }
    process.exit(0)
  })
})
const TICK = 250
while (!stopping) {
  for (const pair of PAIRS) {
    const pairRails = pair.rails.filter((r) => (MIX[r] || 0) > 0 && (r !== 'tree' || wallets.length || DRY))
    const mixSum = pairRails.reduce((s, r) => s + MIX[r], 0)
    if (mixSum <= 0) continue
    for (const rail of pairRails) {
      const mult = railMultOf(rail)
      if (mult <= 0) continue
      const share = RAMP.steps[railState[rail].step]
      const bounds = railSizeOf(pair, rail)
      const mean = meanSizeOf(bounds)
      if (!(mean > 0)) continue
      const target = (pair.usd_per_day ?? cfg.usd_per_day_per_pair) * (MIX[rail] / mixSum) * share * mult
      const lambda = target / mean / 86400   // trades a second
      if (Math.random() < lambda * TICK / 1000) launch(pair, rail, bounds)
    }
  }
  await sleep(TICK)
}
}

if (isMain) await runCli()
