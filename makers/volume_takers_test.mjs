import fs from 'node:fs'
import os from 'node:os'
import path from 'node:path'
import test from 'node:test'
import assert from 'node:assert/strict'
import {
  makerOfOffer,
  payAssetOf,
  slotKeyOf,
  parseFamilies,
  isPlnOfferBusyError,
  isPlnSizeRaceError,
  isPlnNoOfferError,
  isInsufficientUtxoError,
  isNoLiquidityOfferError,
  paySourceKeyOf,
  nextBackoffMs,
  ONCHAIN_NO_OFFER_MAX_BACKOFF_MS,
  isOnchainCollisionError,
  parseNonNegInt,
  mergeAvoid,
  createMakerCooldown,
  runPlnTakeWithRetry,
  runSubprocessTake,
  openValidatedLockFd,
  acquireWalletLock,
  extractFlagValue,
  hasLiveWalletSpender,
  killActiveSubprocesses,
  drainInFlight,
  chainPauseReason,
  railSuccessSample,
  trimTradesWindow,
  pickTreeWallet,
} from './volume-takers.mjs'

const PUB_A = '02'.padEnd(66, 'a')
const PUB_B = '03'.padEnd(66, 'b')
const PUB_C = '02'.padEnd(66, 'c')
const PUB_64 = 'a'.repeat(64)

test('makerOfOffer extracts 64/66-hex pubkey and rejects 65-hex or empty offer id', () => {
  assert.equal(makerOfOffer(`${PUB_A.toUpperCase()}:deadbeef`), PUB_A)
  assert.equal(makerOfOffer(`${PUB_64}:offer123`), PUB_64)
  assert.equal(makerOfOffer(`${'a'.repeat(65)}:offer123`), null)
  assert.equal(makerOfOffer(`${PUB_A}:`), null)
  assert.equal(makerOfOffer(`${PUB_A}:   `), null)
  assert.equal(makerOfOffer('nothex:123'), null)
  assert.equal(makerOfOffer(PUB_A), null)
  assert.equal(makerOfOffer(null), null)
})

test('payAssetOf, slotKeyOf, and parseFamilies normalize whitespace and lock per rail semantics', () => {
  const pair = { base: 'EURX', quote: 'USDC.e' }
  assert.equal(payAssetOf(pair, 'buy'), 'USDC.e')
  assert.equal(payAssetOf(pair, 'sell'), 'EURX')
  assert.equal(slotKeyOf('tree', 'tSEQ/USDX', 'buy'), 'tree:tSEQ/USDX')
  assert.equal(slotKeyOf('tree', 'tSEQ/USDX', 'sell'), 'tree:tSEQ/USDX')
  assert.equal(slotKeyOf('pln', 'SILVR/BTC', 'buy'), 'pln:SILVR/BTC:buy')
  assert.equal(slotKeyOf('pln', 'SILVR/BTC', 'sell'), 'pln:SILVR/BTC:sell')
  assert.equal(slotKeyOf('onchain', 'EURX/USDC.e', 'buy'), 'onchain:EURX/USDC.e:buy')
  assert.deepEqual(parseFamilies(' samechain , COVENANT '), ['samechain', 'covenant'])
  assert.equal(parseFamilies('samechain, covenant').includes('covenant'), true)
  assert.deepEqual(parseFamilies(''), ['covenant', 'samechain'])
})

test('error classifiers distinguish busy, size-race, no-offer, and onchain collisions', () => {
  assert.equal(isPlnOfferBusyError('pure-LN swap: peer failed the cross-chain lift: busy: another swap is in flight (whole-swap, one at a time)'), true)
  assert.equal(isPlnOfferBusyError('expected lift_accepted, got error:{code:409 message:"offer has a lift in progress; retry when it frees"}'), true)
  assert.equal(isPlnOfferBusyError('pure-LN swap: stale_offer: this maker process serves offer a, not b'), true)
  assert.equal(isPlnOfferBusyError('expected lift_accepted, got error:{code:409 message:"maker is not connected; this offer cannot be lifted right now"}'), true)
  assert.equal(isPlnOfferBusyError('expected lift_accepted, got error:{code:409 message:"take_amount exceeds active_amount"}'), false)
  assert.equal(isPlnSizeRaceError('expected lift_accepted, got error:{code:409 message:"take_amount exceeds active_amount"}'), true)
  assert.equal(isPlnNoOfferError('no ask offer on the allowed rails to take 100 base atoms from (0 candidates; )'), true)
  assert.equal(isPlnNoOfferError('no bid offer on the allowed rails to take 100 base atoms from (2 candidates; pureln: whole-take only)'), true)
  assert.equal(isPlnNoOfferError('pure-LN swap: pay failed'), false)
  assert.equal(isOnchainCollisionError('error:{code:409 message:"offer has a lift in progress; retry when it frees"}'), true)
  assert.equal(isOnchainCollisionError('preflight: its covenant coin 0b468c..b85ef5:1 is spent'), true)
  assert.equal(isOnchainCollisionError('covenant deadbeef:0 is not an unspent utxo (spent, reorged away, or never funded)'), true)
  assert.equal(isOnchainCollisionError('sendrawtransaction RPC error -26: txn-mempool-conflict'), true)
  assert.equal(isOnchainCollisionError('total utxo amount does not cover target amount'), false)
})

test('parseNonNegInt validates numeric config and rejects non-numeric/out-of-range values', () => {
  assert.equal(parseNonNegInt(undefined, 20000, 'x'), 20000)
  assert.equal(parseNonNegInt(0, 1, 'x', { min: 0, max: 3 }), 0)
  assert.throws(() => parseNonNegInt('1', 1, 'x', { min: 0, max: 3 }))
  assert.throws(() => parseNonNegInt(NaN, 1, 'x', { min: 0, max: 3 }))
  assert.throws(() => parseNonNegInt(-1, 1, 'x', { min: 0, max: 3 }))
  assert.throws(() => parseNonNegInt(4, 1, 'x', { min: 0, max: 3 }))
  assert.throws(() => parseNonNegInt(1.5, 1, 'x', { min: 0, max: 3 }))
})

test('mergeAvoid deduplicates case-insensitively and preserves order', () => {
  assert.deepEqual(mergeAvoid([PUB_A.toUpperCase()], [PUB_A, PUB_B, '']), [PUB_A, PUB_B])
  assert.deepEqual(mergeAvoid(undefined, [PUB_C]), [PUB_C])
})

test('createMakerCooldown tracks expiry, monotonic extension, and dropOldest', () => {
  let t = 1000
  const cd = createMakerCooldown(() => t)
  assert.equal(cd.mark('SILVR/BTC:buy', `${PUB_A}:o1`, 20000), PUB_A)
  assert.equal(cd.mark('SILVR/BTC:buy', `${PUB_B}:o2`, 90000), PUB_B)
  cd.mark('SILVR/BTC:buy', PUB_B, 5000)
  assert.deepEqual(cd.active('SILVR/BTC:buy'), [PUB_A, PUB_B])
  assert.equal(cd.dropOldest('SILVR/BTC:buy'), PUB_A)
  assert.deepEqual(cd.active('SILVR/BTC:buy'), [PUB_B])
  t = 91000
  assert.deepEqual(cd.active('SILVR/BTC:buy'), [])
  assert.equal(cd.count('SILVR/BTC:buy'), 0)
})

test('runPlnTakeWithRetry cools down busy maker and falls through to next level once', async () => {
  let t = 1000
  const cd = createMakerCooldown(() => t)
  const seenAvoid = []
  const res = await runPlnTakeWithRetry({
    plnKey: 'SILVR/BTC:buy',
    cooldown: cd,
    settleCooldownMs: 20000,
    busyCooldownMs: 90000,
    maxRetries: 1,
    maxAvoid: 7,
    takeFn: async (avoid) => {
      seenAvoid.push([...avoid])
      if (seenAvoid.length === 1) {
        const e = new Error('pure-LN swap: peer failed the cross-chain lift: busy: another swap is in flight (whole-swap, one at a time)')
        e.offer = `${PUB_A}:offer1`
        throw e
      }
      return { settled: true, offer: `${PUB_B}:offer2`, family: 'pureln' }
    },
  })
  assert.equal(res.settled, true)
  assert.deepEqual(seenAvoid, [[], [PUB_A]])
  assert.deepEqual(cd.active('SILVR/BTC:buy'), [PUB_A, PUB_B])
  t = 22000
  assert.deepEqual(cd.active('SILVR/BTC:buy'), [PUB_A])
})

test('runPlnTakeWithRetry does not retry when rejecting offer pubkey is malformed', async () => {
  const cd = createMakerCooldown(() => 1000)
  let calls = 0
  await assert.rejects(
    runPlnTakeWithRetry({
      plnKey: 'SILVR/BTC:buy',
      cooldown: cd,
      settleCooldownMs: 20000,
      busyCooldownMs: 90000,
      maxRetries: 1,
      maxAvoid: 7,
      takeFn: async () => {
        calls++
        const e = new Error('expected lift_accepted, got error:{code:409 message:"offer has a lift in progress; retry when it frees"}')
        e.offer = 'malformed'
        throw e
      },
    }),
    /lift in progress/,
  )
  assert.equal(calls, 1)
})

test('runPlnTakeWithRetry releases oldest cooled maker on no-offer (including non-zero unsizable candidates)', async () => {
  const cd = createMakerCooldown(() => 1000)
  cd.mark('GOLD/BTC:sell', `${PUB_A}:o1`, 20000)
  const seenAvoid = []
  const res = await runPlnTakeWithRetry({
    plnKey: 'GOLD/BTC:sell',
    cooldown: cd,
    settleCooldownMs: 20000,
    busyCooldownMs: 90000,
    maxRetries: 1,
    maxAvoid: 7,
    takeFn: async (avoid) => {
      seenAvoid.push([...avoid])
      if (avoid.includes(PUB_A)) {
        throw new Error('no bid offer on the allowed rails to take 100 base atoms from (2 candidates; pureln: whole-take only)')
      }
      return { settled: true, offer: `${PUB_A}:o2`, family: 'pureln' }
    },
  })
  assert.equal(res.settled, true)
  assert.deepEqual(seenAvoid, [[PUB_A], []])
})

test('runPlnTakeWithRetry refuses to retry when stdout JSON j.error carries pure-LN commitment evidence', async () => {
  const realHash = 'c3'.repeat(32)
  const cd = createMakerCooldown(() => 1000)
  const takeDir = fs.mkdtempSync(path.join(os.tmpdir(), 'vt-stdout-commit-'))
  let calls = 0
  let caught = null
  try {
    await runPlnTakeWithRetry({
      plnKey: 'tSEQ/USDX:buy',
      cooldown: cd,
      settleCooldownMs: 20000,
      busyCooldownMs: 90000,
      maxRetries: 2,
      maxAvoid: 7,
      takeFn: async () => {
        calls++
        const payload = JSON.stringify({
          settled: false,
          offer: `${PUB_A}:o1`,
          error: `pureln: exit status 1 (tail: paying maker hold on H=${realHash} (funds now committed) | maker is not connected)`,
        })
        return runSubprocessTake({
          bin: '/bin/sh',
          args: ['-c', `printf '%s\\n' '${payload}'; exit 1`],
          takeDir,
          timeoutMs: 2000,
        })
      },
    })
  } catch (e) { caught = e }
  assert.ok(caught && /maker is not connected/.test(caught.message))
  assert.equal(calls, 1, 'must never retry after commitment marker appeared in stdout JSON error')
  assert.equal(caught.committed, true)
  assert.deepEqual(cd.active('tSEQ/USDX:buy'), [PUB_A], 'post-commit failing maker must still be cooled down')
  assert.equal(cd.dropOldest('tSEQ/USDX:buy'), null, 'pinned post-commit maker must not be evicted by no-offer dropOldest')
  assert.deepEqual(cd.active('tSEQ/USDX:buy'), [PUB_A])
  assert.equal(caught.takeDir, takeDir)
  assert.ok(fs.readFileSync(path.join(takeDir, 'unresolved.log'), 'utf8').includes(realHash))
  fs.rmSync(takeDir, { recursive: true, force: true })

  // Uppercase marker names + mixed/uppercase hex + external SIGTERM must all set committed=true
  const upperHash = 'A'.repeat(64)
  for (const msg of [`PAYMENT_HASH=${upperHash}`, `PAYING MAKER HOLD ON h=${upperHash} (FUNDS NOW COMMITTED)`]) {
    const takeDirUp = fs.mkdtempSync(path.join(os.tmpdir(), 'vt-upper-hash-'))
    let caughtUp = null
    try {
      const retryJson = JSON.stringify({ settled: false, offer: `${PUB_A}:o5`, error: 'maker is not connected' })
      await runSubprocessTake({
        bin: process.execPath,
        args: ['-e', `console.error(${JSON.stringify(msg)}); console.log(${JSON.stringify(retryJson)}); process.exit(1)`],
        takeDir: takeDirUp,
        timeoutMs: 2000,
      })
    } catch (e) { caughtUp = e }
    assert.ok(caughtUp && caughtUp.committed === true, `case-insensitive commitment "${msg.slice(0, 24)}" must set committed=true`)
    fs.rmSync(takeDirUp, { recursive: true, force: true })
  }

  // Truncated >32KB stdout WITH valid retryable JSON and NO commitment marker must STILL set committed=true
  const takeDirTrJson = fs.mkdtempSync(path.join(os.tmpdir(), 'vt-trunc-json-'))
  let caughtTrJson = null
  try {
    const retryJson = JSON.stringify({ settled: false, offer: `${PUB_A}:o7`, error: 'maker is not connected' })
    await runSubprocessTake({
      bin: process.execPath,
      args: ['-e', `process.stdout.write('n'.repeat(34000) + '\\n'); console.log(${JSON.stringify(retryJson)}); process.exit(1)`],
      takeDir: takeDirTrJson,
      timeoutMs: 2000,
    })
  } catch (e) { caughtTrJson = e }
  assert.ok(caughtTrJson && caughtTrJson.committed === true, 'truncated stdout must conservatively block retries even with valid JSON')
  fs.rmSync(takeDirTrJson, { recursive: true, force: true })

  const takeDirSig = fs.mkdtempSync(path.join(os.tmpdir(), 'vt-ext-sigterm-'))
  let caughtSig = null
  try {
    const retryJson = JSON.stringify({ settled: false, offer: `${PUB_A}:o6`, error: 'maker is not connected' })
    await runSubprocessTake({
      bin: process.execPath,
      args: ['-e', `console.log(${JSON.stringify(retryJson)}); process.kill(process.pid, 'SIGTERM')`],
      takeDir: takeDirSig,
      timeoutMs: 2000,
    })
  } catch (e) { caughtSig = e }
  assert.ok(caughtSig && caughtSig.committed === true, 'external SIGTERM must set committed=true and prevent retry')
  fs.rmSync(takeDirSig, { recursive: true, force: true })

  // Even if stdout printed settled:true, external SIGTERM, exit code 2, or string "false" must reject conservatively
  for (const [label, script] of [
    ['settled+SIGTERM', `console.log('{"settled":true,"family":"pureln"}'); process.kill(process.pid, 'SIGTERM')`],
    ['settled+exit1+retryable', `console.log(${JSON.stringify(JSON.stringify({ settled: true, offer: `${PUB_A}:o9`, error: 'maker is not connected' }))}); process.exit(1)`],
    ['settled+exit2', `console.log('{"settled":true,"family":"pureln"}'); process.exit(2)`],
    ['settled-string-false', `console.log('{"settled":"false","error":"failed"}'); process.exit(0)`],
    ['retryable+exit2', `console.log(${JSON.stringify(JSON.stringify({ settled: false, offer: `${PUB_A}:o8`, error: 'maker is not connected' }))}); process.exit(2)`],
  ]) {
    const td = fs.mkdtempSync(path.join(os.tmpdir(), 'vt-abn-'))
    let caughtA = null
    try {
      await runSubprocessTake({ bin: process.execPath, args: ['-e', script], takeDir: td, timeoutMs: 2000 })
    } catch (e) { caughtA = e }
    assert.ok(caughtA, `${label} must reject`)
    if (label !== 'settled-string-false') assert.equal(caughtA.committed, true, `${label} must set committed=true`)
    fs.rmSync(td, { recursive: true, force: true })
  }

  // Single line with "paying maker hold <600 chars> H=<64-hex>" must capture the H= hash (not stop at phrase)
  const hSameLine = 'f'.repeat(64)
  const tdSame = fs.mkdtempSync(path.join(os.tmpdir(), 'vt-sameline-h-'))
  let caughtSame = null
  try {
    await runSubprocessTake({
      bin: process.execPath,
      args: ['-e', `console.log('paying maker hold ' + 'd'.repeat(650) + ' H=${hSameLine}'); process.exit(1)`],
      takeDir: tdSame,
      timeoutMs: 2000,
    })
  } catch (e) { caughtSame = e }
  assert.ok(caughtSame && caughtSame.committed === true)
  assert.ok(fs.readFileSync(path.join(tdSame, 'unresolved.log'), 'utf8').includes(hSameLine), 'H= hash after 650 chars on same line as paying maker hold must survive')
  fs.rmSync(tdSame, { recursive: true, force: true })

  // 64 phrase-only "paying maker hold" lines + >9KB pad + real H=<64-hex> + >9KB pad must preserve H= hash,
  // and malformed offer "bad" on a committed failure must fall back to whole-slot pin!
  const hAfterPhrases = '7'.repeat(64)
  const tdPhrase = fs.mkdtempSync(path.join(os.tmpdir(), 'vt-phrases-'))
  const cdBad = createMakerCooldown(() => 1000)
  let callsBad = 0
  try {
    await runPlnTakeWithRetry({
      plnKey: 'tSEQ/USDX:sell',
      cooldown: cdBad,
      settleCooldownMs: 20000,
      busyCooldownMs: 90000,
      maxRetries: 2,
      maxAvoid: 7,
      takeFn: async () => {
        callsBad++
        const badOfferJson = JSON.stringify({ settled: false, offer: 'bad', error: 'maker is not connected' })
        return runSubprocessTake({
          bin: process.execPath,
          args: ['-e', `for (let i=0;i<64;i++) console.error('paying maker hold'); console.error('z'.repeat(9000)); console.error('H=${hAfterPhrases}'); console.error('z'.repeat(9000)); console.log(${JSON.stringify(badOfferJson)}); process.exit(1)`],
          takeDir: tdPhrase,
          timeoutMs: 2000,
        })
      },
    })
  } catch {}
  assert.equal(callsBad, 1)
  assert.equal(cdBad.isSlotCooling('tSEQ/USDX:sell'), true, 'malformed offer on committed failure must fall back to whole-slot pin')
  assert.ok(fs.readFileSync(path.join(tdPhrase, 'unresolved.log'), 'utf8').includes(hAfterPhrases), 'H= hash after 64 phrase-only lines must survive')
  fs.rmSync(tdPhrase, { recursive: true, force: true })

  // Whitespace-free stderr chunk boundary crossing (2020 prefix puts H=<64-hex> across 2048 cutoff in 2 separate writes!)
  const hStderr = 'b'.repeat(64)
  const hStdout = 'd'.repeat(64)
  const takeDirStd = fs.mkdtempSync(path.join(os.tmpdir(), 'vt-chunk-split-'))
  let calls2 = 0
  let caught2 = null
  try {
    await runPlnTakeWithRetry({
      plnKey: 'tSEQ/USDX:sell',
      cooldown: createMakerCooldown(() => 1000),
      settleCooldownMs: 20000,
      busyCooldownMs: 90000,
      maxRetries: 2,
      maxAvoid: 7,
      takeFn: async () => {
        calls2++
        const retryJson = JSON.stringify({ settled: false, offer: `${PUB_A}:o2`, error: 'maker is not connected' })
        // Emit whitespace-free H=<64-hex> straddling char 2048 across two separate stderr writes
        return runSubprocessTake({
          bin: process.execPath,
          args: ['-e', `process.stderr.write('x'.repeat(2020) + ':H=' + 'b'.repeat(30)); setTimeout(() => { process.stderr.write('b'.repeat(34) + '!'.repeat(250)); console.log(${JSON.stringify(retryJson)}); process.exit(1); }, 15)`],
          takeDir: takeDirStd,
          timeoutMs: 2000,
        })
      },
    })
  } catch (e) { caught2 = e }
  assert.equal(calls2, 1, 'whitespace-free stderr H= straddling 2048-byte carry across writes must still block retry')
  assert.equal(caught2.committed, true)
  assert.ok(fs.readFileSync(path.join(takeDirStd, 'unresolved.log'), 'utf8').includes(hStderr))
  fs.rmSync(takeDirStd, { recursive: true, force: true })

  // Stdout commitment line followed by >33KB noise before retryable JSON must STILL set committed=true
  const takeDirOut = fs.mkdtempSync(path.join(os.tmpdir(), 'vt-stdout-trunc-'))
  let caughtOut = null
  try {
    const retryJson = JSON.stringify({ settled: false, offer: `${PUB_A}:o3`, error: 'maker is not connected' })
    await runSubprocessTake({
      bin: process.execPath,
      args: ['-e', `console.log('H=${hStdout}'); process.stdout.write('z'.repeat(33500) + '\\n'); console.log(${JSON.stringify(retryJson)}); process.exit(1)`],
      takeDir: takeDirOut,
      timeoutMs: 2000,
    })
  } catch (e) { caughtOut = e }
  assert.ok(caughtOut && caughtOut.committed === true, 'stdout H= before 33KB noise must survive incremental scan')
  assert.ok(fs.readFileSync(path.join(takeDirOut, 'unresolved.log'), 'utf8').includes(hStdout))
  fs.rmSync(takeDirOut, { recursive: true, force: true })

  // Deterministic write failure (EISDIR works even as root with CAP_DAC_OVERRIDE in CI containers)
  const takeDirRo = fs.mkdtempSync(path.join(os.tmpdir(), 'vt-eisdir-recovery-'))
  fs.mkdirSync(path.join(takeDirRo, 'unresolved.log'))
  let caughtRo = null
  try {
    await runSubprocessTake({
      bin: process.execPath,
      args: ['-e', `console.error('paying maker hold on H=${hStdout} (funds now committed)'); process.exit(1)`],
      takeDir: takeDirRo,
      timeoutMs: 2000,
    })
  } catch (e) { caughtRo = e }
  assert.ok(caughtRo && caughtRo.committed === true)
  assert.ok(caughtRo.message.includes('unresolved.log write failed'))
  assert.equal(fs.existsSync(takeDirRo), true, 'takeDir must be preserved when unresolved.log write fails')
  fs.rmSync(takeDirRo, { recursive: true, force: true })

  // Timeout with NO offer JSON must pin the whole (pair, side) slot cooldown AND block retry
  const takeDirTo = fs.mkdtempSync(path.join(os.tmpdir(), 'vt-timeout-noretry-'))
  const cdTo = createMakerCooldown(() => 1000)
  let callsTo = 0
  let caughtTo = null
  try {
    await runPlnTakeWithRetry({
      plnKey: 'tSEQ/USDX:buy',
      cooldown: cdTo,
      settleCooldownMs: 20000,
      busyCooldownMs: 90000,
      maxRetries: 2,
      maxAvoid: 7,
      takeFn: async () => {
        callsTo++
        return runSubprocessTake({
          bin: process.execPath,
          args: ['-e', `console.error('paying maker hold on H=${'e'.repeat(64)} (funds now committed)'); setTimeout(() => {}, 30000)`],
          takeDir: takeDirTo,
          timeoutMs: 120,
          killGraceMs: 80,
        })
      },
    })
  } catch (e) { caughtTo = e }
  assert.equal(callsTo, 1, 'timed-out take must never retry')
  assert.equal(caughtTo.committed, true)
  assert.equal(caughtTo.offer, null)
  assert.equal(cdTo.isSlotCooling('tSEQ/USDX:buy'), true, 'timeout with no offer must pin the whole pair:side slot')
  fs.rmSync(takeDirTo, { recursive: true, force: true })

  // Truncated >32KB stdout with NO parseable JSON and NO commitment marker must set committed=true
  const takeDirTr = fs.mkdtempSync(path.join(os.tmpdir(), 'vt-trunc-nojson-'))
  let caughtTr = null
  try {
    await runSubprocessTake({
      bin: process.execPath,
      args: ['-e', `process.stdout.write('{"settled":false,"pad":"' + 'q'.repeat(34000) + '"}'); process.exit(1)`],
      takeDir: takeDirTr,
      timeoutMs: 2000,
    })
  } catch (e) { caughtTr = e }
  assert.ok(caughtTr && caughtTr.committed === true, 'truncated stdout without parseable JSON must be conservatively committed=true')
  fs.rmSync(takeDirTr, { recursive: true, force: true })
})

test('runSubprocessTake SIGKILLs TERM-ignoring descendant with closed pipes before resolving', async () => {
  const takeDir = fs.mkdtempSync(path.join(os.tmpdir(), 'vt-subproc-'))
  const marker = path.join(takeDir, 'grandchild.pid')
  // Wait briefly after grandchild writes its PID before timeout fires so marker is guaranteed.
  const childScript = `sh -c 'trap "" TERM; echo $$ > "${marker}"; sleep 30' >/dev/null 2>&1 & sleep 30`
  await assert.rejects(
    runSubprocessTake({
      bin: '/bin/sh',
      args: ['-c', childScript],
      takeDir,
      timeoutMs: 250,
      killGraceMs: 120,
    }),
    /timeout/,
  )
  assert.equal(fs.existsSync(marker), true, 'grandchild must have written its pid marker before timeout')
  const gpid = Number(fs.readFileSync(marker, 'utf8').trim())
  assert.ok(gpid > 1)
  // Immediate check: descendant must already be dead (ESRCH or unreaped zombie 'Z'/'X') when
  // runSubprocessTake rejects (before locks release).
  let stillRunning = false
  try {
    process.kill(gpid, 0)
    const stat = fs.readFileSync(`/proc/${gpid}/stat`, 'utf8')
    const state = stat.slice(stat.lastIndexOf(')') + 2).split(' ')[0]
    stillRunning = state !== 'Z' && state !== 'X'
  } catch (e) {
    assert.ok(e.code === 'ESRCH' || e.code === 'ENOENT', `expected ESRCH or ENOENT, got ${e.code}`)
  }
  assert.equal(stillRunning, false, `grandchild ${gpid} must not be running after rejection`)
  fs.rmSync(takeDir, { recursive: true, force: true })
})

test('runSubprocessTake archives broadcasts.json and broadcasts.json.tmp on settled takes, preserves on rotation error, and preserves unsettled', async () => {
  const archiveDir = fs.mkdtempSync(path.join(os.tmpdir(), 'vt-bcast-arch-'))
  const archivePath = path.join(archiveDir, 'settled-broadcasts.jsonl')
  const settledDir = fs.mkdtempSync(path.join(os.tmpdir(), 'vt-bcast-settled-'))
  const res1 = await runSubprocessTake({
    bin: '/bin/sh',
    args: ['-c', `printf '[{"txid":"deadbeef","hex":"0200"}]' > "${settledDir}/broadcasts.json"; touch "${settledDir}/journal.json" "${settledDir}/broadcasts.json.lock"; echo '{"settled":true,"family":"samechain"}'`],
    takeDir: settledDir,
    timeoutMs: 2000,
    broadcastArchivePath: archivePath,
  })
  assert.equal(res1.settled, true)
  assert.equal(fs.existsSync(settledDir), false, 'settled takeDir must be removed after archiving broadcasts.json')
  assert.ok(fs.readFileSync(archivePath, 'utf8').includes('deadbeef'), 'settled broadcasts.json must be archived before dir cleanup')

  // broadcasts.json.tmp-only settled take must also be archived (not silently deleted)
  const settledTmpDir = fs.mkdtempSync(path.join(os.tmpdir(), 'vt-bcast-tmp-'))
  const resTmp = await runSubprocessTake({
    bin: '/bin/sh',
    args: ['-c', `printf '[{"txid":"cafebabe","hex":"0200"}]' > "${settledTmpDir}/broadcasts.json.tmp"; echo '{"settled":true,"family":"samechain"}'`],
    takeDir: settledTmpDir,
    timeoutMs: 2000,
    broadcastArchivePath: archivePath,
  })
  assert.equal(resTmp.settled, true)
  assert.equal(fs.existsSync(settledTmpDir), false)
  assert.ok(fs.readFileSync(archivePath, 'utf8').includes('cafebabe'))

  // Rotation failure (.prev is a directory) must NOT swallow error and MUST preserve takeDir
  const badRotDir = fs.mkdtempSync(path.join(os.tmpdir(), 'vt-bcast-rot-'))
  const rotArchive = path.join(badRotDir, 'arch.jsonl')
  fs.writeFileSync(rotArchive, 'a'.repeat(4 * 1024 * 1024 + 16))
  fs.mkdirSync(rotArchive + '.prev')
  const settledKeepDir = fs.mkdtempSync(path.join(os.tmpdir(), 'vt-bcast-keep-rot-'))
  await runSubprocessTake({
    bin: '/bin/sh',
    args: ['-c', `printf '[{"txid":"feedface","hex":"0200"}]' > "${settledKeepDir}/broadcasts.json"; echo '{"settled":true,"family":"samechain"}'`],
    takeDir: settledKeepDir,
    timeoutMs: 2000,
    broadcastArchivePath: rotArchive,
  })
  assert.equal(fs.existsSync(path.join(settledKeepDir, 'broadcasts.json')), true, 'failed archive rotation must preserve broadcasts.json')
  fs.rmSync(settledKeepDir, { recursive: true, force: true })
  fs.rmSync(badRotDir, { recursive: true, force: true })

  // Oversized single >4MiB broadcasts.json record must NOT bypass size limit and MUST preserve takeDir
  const bigRecDir = fs.mkdtempSync(path.join(os.tmpdir(), 'vt-bcast-oversize-'))
  fs.writeFileSync(path.join(bigRecDir, 'broadcasts.json'), '[{"hex":"' + 'a'.repeat(4 * 1024 * 1024 + 64) + '"}]')
  await runSubprocessTake({
    bin: '/bin/sh',
    args: ['-c', 'echo \'{"settled":true,"family":"samechain"}\''],
    takeDir: bigRecDir,
    timeoutMs: 2000,
    broadcastArchivePath: archivePath,
  })
  assert.equal(fs.existsSync(path.join(bigRecDir, 'broadcasts.json')), true, 'oversized >4MiB record must preserve broadcasts.json')
  fs.rmSync(bigRecDir, { recursive: true, force: true })
  fs.rmSync(archiveDir, { recursive: true, force: true })

  const unsettledDir = fs.mkdtempSync(path.join(os.tmpdir(), 'vt-bcast-unsettled-'))
  let unsettledErr = null
  try {
    await runSubprocessTake({
      bin: '/bin/sh',
      args: ['-c', `printf '[{"txid":"deadbeef","hex":"0200"}]' > "${unsettledDir}/broadcasts.json"; touch "${unsettledDir}/broadcasts.json.lock"; echo '{"settled":false,"error":"lift failed"}'; exit 1`],
      takeDir: unsettledDir,
      timeoutMs: 2000,
    })
  } catch (e) { unsettledErr = e }
  assert.ok(unsettledErr && /lift failed/.test(unsettledErr.message))
  assert.equal(unsettledErr.takeDir, unsettledDir, 'err.takeDir must report preserved broadcasts.json dir even without unresolved.log')
  assert.equal(fs.existsSync(path.join(unsettledDir, 'broadcasts.json')), true, 'unsettled nonempty broadcasts.json must be preserved')
  fs.rmSync(unsettledDir, { recursive: true, force: true })
})

test('drainInFlight preserves real pure-LN H=<64-hex> commitment line despite 70 prior payment_hash lines and 600-char prefix', async () => {
  const realHash = 'a1'.repeat(32)
  const noiseHash = 'b2'.repeat(32)
  const longPrefix = 'p'.repeat(600)
  const commitLine = `${longPrefix} pureln taker: paying maker hold on H=${realHash} (funds now committed)`
  const pad = 'x'.repeat(9500)
  const spamInvoices = Array.from({ length: 70 }, (_, i) => `diag invoice #${i} payment_hash=${noiseHash}`).join('\\n')

  // Case 1: forced SIGKILL after 70 invoice lines + >9KB + 600-char-prefixed H= line + >9KB
  const takeDir1 = fs.mkdtempSync(path.join(os.tmpdir(), 'vt-drain-real-'))
  const readyFile = path.join(takeDir1, '.ready')
  let active = 1
  let caughtErr1 = null
  const sub = runSubprocessTake({
    bin: '/bin/sh',
    args: ['-c', `trap "" TERM; printf "${spamInvoices}\\n%s\\n%s\\n%s\\n" "${pad}" "${commitLine}" "${pad}" >&2; touch "${readyFile}"; sleep 30`],
    takeDir: takeDir1,
    timeoutMs: 10000,
    killGraceMs: 100,
  }).catch((e) => { caughtErr1 = e }).finally(() => { active-- })

  const readyDeadline = Date.now() + 2000
  while (Date.now() < readyDeadline && !fs.existsSync(readyFile)) await new Promise((r) => setTimeout(r, 15))
  assert.equal(fs.existsSync(readyFile), true, 'child must finish installing TERM trap and writing stderr before drain')
  const events = []
  const res = await drainInFlight({
    getCount: () => active,
    drainMs: 60,
    pollMs: 20,
    killWaitMs: 80,
    postKillWaitMs: 2000,
    onForceTerm: () => { events.push('TERM'); killActiveSubprocesses('SIGTERM') },
    onForceKill: () => { events.push('KILL'); killActiveSubprocesses('SIGKILL') },
  })
  await sub
  assert.deepEqual(events, ['TERM', 'KILL'])
  assert.equal(res.forced, true)
  assert.equal(res.drained, true)
  assert.equal(active, 0)
  assert.equal(caughtErr1.takeDir, takeDir1)
  const saved1 = fs.readFileSync(path.join(takeDir1, 'unresolved.log'), 'utf8')
  assert.ok(saved1.includes(realHash), 'real H=<64-hex> commitment line after 70 invoice lines + 600-char prefix must survive')
  fs.rmSync(takeDir1, { recursive: true, force: true })

  // Case 2: ordinary exit-1 post-commit failure (no signal/timeout) must STILL preserve commitment evidence
  const takeDir2 = fs.mkdtempSync(path.join(os.tmpdir(), 'vt-postcommit-err-'))
  let caughtErr2 = null
  try {
    await runSubprocessTake({
      bin: '/bin/sh',
      args: ['-c', `printf "${spamInvoices}\\n%s\\n%s\\n%s\\n" "${pad}" "${commitLine}" "${pad}" >&2; echo '{"settled":false,"error":"pay hold transport error"}'; exit 1`],
      takeDir: takeDir2,
      timeoutMs: 2000,
    })
  } catch (e) { caughtErr2 = e }
  assert.ok(caughtErr2)
  assert.equal(caughtErr2.committed, true)
  assert.equal(caughtErr2.takeDir, takeDir2)
  assert.ok(fs.readFileSync(path.join(takeDir2, 'unresolved.log'), 'utf8').includes(realHash))
  fs.rmSync(takeDir2, { recursive: true, force: true })
})

test('acquireWalletLock rejects FIFO/symlink, holds LOCK_EX until descendant dies, and separates lock busy from child exit 75', async () => {
  const tmpDir = fs.mkdtempSync(path.join(os.tmpdir(), 'vt-flock-'))
  const lockFile = path.join(tmpDir, 'wallet.lock')
  const fifoFile = path.join(tmpDir, 'evil.fifo')
  const linkFile = path.join(tmpDir, 'evil.link')
  const { spawn, spawnSync, execFileSync } = await import('node:child_process')
  execFileSync('mkfifo', [fifoFile])
  fs.symlinkSync(lockFile, linkFile)
  assert.throws(() => openValidatedLockFd(fifoFile), /not a regular file/)
  assert.throws(() => openValidatedLockFd(linkFile))

  // 1. Contended lock -> acquireWalletLock rejects with flockBusy=true
  fs.writeFileSync(lockFile, '')
  const holder = spawn('flock', ['-x', lockFile, 'sleep', '5'], { stdio: 'ignore', detached: true })
  try {
    await new Promise((r) => setTimeout(r, 120))
    let caught = null
    try { await acquireWalletLock(lockFile, 0) } catch (e) { caught = e }
    assert.ok(caught)
    assert.equal(caught.flockBusy, true)
    assert.equal(caught.exitCode, 75)
  } finally {
    try { process.kill(-holder.pid, 'SIGKILL') } catch {}
    await new Promise((r) => holder.once('close', r))
  }

  // 2. Acquired lock stays held by Node OFD through forced TERM-ignoring grandchild kill until release()
  const takeDir1 = path.join(tmpDir, 'take-1')
  fs.mkdirSync(takeDir1)
  const lock = await acquireWalletLock(lockFile, 2)
  let lockContendedMidKill = false
  try {
    const p = runSubprocessTake({
      bin: '/bin/sh',
      args: ['-c', 'sh -c \'trap "" TERM; sleep 30\' >/dev/null 2>&1 & sleep 30'],
      takeDir: takeDir1,
      timeoutMs: 150,
      killGraceMs: 120,
    })
    await new Promise((r) => setTimeout(r, 180))
    // While parent/grandchild is being killed, external flock on lockFile MUST still see LOCK_EX held (exit 75)!
    lockContendedMidKill = spawnSync('flock', ['-x', '-w', '0', '-E', '75', lockFile, 'true']).status === 75
    await assert.rejects(p, /timeout/)
    assert.equal(spawnSync('flock', ['-x', '-w', '0', '-E', '75', lockFile, 'true']).status, 75)
  } finally {
    lock.release()
  }
  assert.equal(lockContendedMidKill, true)
  assert.equal(spawnSync('flock', ['-x', '-w', '0', '-E', '75', lockFile, 'true']).status, 0)

  // 3. Passing lockFd to detached child keeps LOCK_EX held EVEN IF the scheduler Node process is SIGKILLed!
  const takeDir3 = path.join(tmpDir, 'take-3')
  const childPidFile = path.join(tmpDir, 'detached.pid')
  fs.mkdirSync(takeDir3)
  const schedScript = `
    import { acquireWalletLock, runSubprocessTake } from './makers/volume-takers.mjs';
    const lock = await acquireWalletLock(${JSON.stringify(lockFile)}, 2);
    runSubprocessTake({
      bin: '/bin/sh',
      args: ['-c', 'echo $$ > ${childPidFile}; sleep 30'],
      takeDir: ${JSON.stringify(takeDir3)},
      timeoutMs: 30000,
      lockFd: lock.fd,
    }).catch(() => {});
  `
  const sched = spawn(process.execPath, ['--input-type=module', '-e', schedScript], { cwd: process.cwd(), stdio: 'ignore' })
  let detachedPid = null
  try {
    const waitDeadline = Date.now() + 2000
    while (Date.now() < waitDeadline && !fs.existsSync(childPidFile)) await new Promise((r) => setTimeout(r, 25))
    detachedPid = Number(fs.readFileSync(childPidFile, 'utf8').trim())
    assert.ok(detachedPid > 1)
    // Kill the Node scheduler itself with SIGKILL while detached crosser still lives!
    sched.kill('SIGKILL')
    await new Promise((r) => sched.once('close', r))
    // Detached child's inherited fd 3 MUST STILL hold LOCK_EX (external flock fails with 75)!
    assert.equal(spawnSync('flock', ['-x', '-w', '0', '-E', '75', lockFile, 'true']).status, 75)
  } finally {
    if (detachedPid) { try { process.kill(-detachedPid, 'SIGKILL') } catch {}; try { process.kill(detachedPid, 'SIGKILL') } catch {} }
    try { sched.kill('SIGKILL') } catch {}
  }
  await new Promise((r) => setTimeout(r, 80))
  assert.equal(spawnSync('flock', ['-x', '-w', '0', '-E', '75', lockFile, 'true']).status, 0)

  // 4. Silent child exit 75 under an acquired lock must NOT be classified as flockBusy
  const takeDir2 = path.join(tmpDir, 'take-2')
  fs.mkdirSync(takeDir2)
  const lock2 = await acquireWalletLock(lockFile, 2)
  let caught2 = null
  try {
    await runSubprocessTake({
      bin: '/bin/sh',
      args: ['-c', 'exit 75'],
      takeDir: takeDir2,
      timeoutMs: 2000,
      lockFd: lock2.fd,
    })
  } catch (e) { caught2 = e } finally { lock2.release() }
  assert.ok(caught2)
  assert.equal(caught2.exitCode, 75)
  assert.equal(caught2.flockBusy, false)

  // 5. hasLiveWalletSpender detects live orphaned covfill and ignores zombies / other wallets
  const fakeProc = path.join(tmpDir, 'proc')
  fs.mkdirSync(path.join(fakeProc, '51515'), { recursive: true })
  fs.mkdirSync(path.join(fakeProc, '51516'), { recursive: true })
  fs.writeFileSync(path.join(fakeProc, '51515', 'stat'), '51515 (seqob-cli) S 1 51515 51515 0 -1\n')
  fs.writeFileSync(path.join(fakeProc, '51515', 'cmdline'), '/opt/bin/seqob-cli\0covfill\0-seq-wallet\0volume-taker\0')
  fs.writeFileSync(path.join(fakeProc, '51516', 'stat'), '51516 (seqob-cli) Z 1 51516 51516 0 -1\n')
  fs.writeFileSync(path.join(fakeProc, '51516', 'cmdline'), '/opt/bin/seqob-cli\0covfill\0-seq-wallet\0other-wallet\0')
  assert.equal(hasLiveWalletSpender('volume-taker', fakeProc), true)
  assert.equal(hasLiveWalletSpender('other-wallet', fakeProc), false)
  // Malformed/truncated /proc/<pid>/stat must fail closed (true)
  fs.mkdirSync(path.join(fakeProc, '51517'), { recursive: true })
  fs.writeFileSync(path.join(fakeProc, '51517', 'stat'), 'truncated-no-paren')
  fs.writeFileSync(path.join(fakeProc, '51517', 'cmdline'), '/opt/bin/seqob-cli\0covfill\0-seq-wallet=other-wallet\0')
  assert.equal(hasLiveWalletSpender('other-wallet', fakeProc), true)
  // Missing /proc must fail closed (true); extractFlagValue handles both flag forms
  assert.equal(hasLiveWalletSpender('volume-taker', path.join(tmpDir, 'no-such-proc')), true)
  assert.equal(extractFlagValue(['-seq-wallet', 'volume-taker'], '-seq-wallet'), 'volume-taker')
  assert.equal(extractFlagValue(['-seq-wallet=volume-taker'], '-seq-wallet'), 'volume-taker')
  assert.equal(extractFlagValue(['-other', '1'], '-seq-wallet'), null)
  fs.rmSync(tmpDir, { recursive: true, force: true })
})

test('runSubprocessTake handles spawn ENOENT cleanly and removes empty dir', async () => {
  const takeDir = fs.mkdtempSync(path.join(os.tmpdir(), 'vt-enoent-'))
  await assert.rejects(
    runSubprocessTake({
      bin: '/nonexistent-crosser-bin-xyz',
      args: [],
      takeDir,
      timeoutMs: 500,
    }),
    /spawn/,
  )
  assert.equal(fs.existsSync(takeDir), false)
})

test('chainPauseReason pauses for the anchor, anchor status, and follower', () => {
  for (const waiting_on of ['anchor', 'anchor_status']) {
    assert.equal(chainPauseReason({ waiting_on, anchor_height: 123, anchor_unchanged_seconds: 95 }), 'the Bitcoin anchor (at 123 for 2 min)')
  }
  assert.equal(chainPauseReason({ waiting_on: 'follower' }), `the operator's chain follower (lag or failing passes)`)
  assert.equal(chainPauseReason({ waiting_on: 'nothing' }), null)
  assert.equal(chainPauseReason(null), null)
  assert.equal(chainPauseReason('anchor'), null)
})

test('chainPauseReason tolerates brief certificate waits even with an old anchor and pauses on backlog', () => {
  const brief = { waiting_on: 'certificates', rounds_waiting_count: 5, anchor_unchanged_seconds: 60 }
  assert.equal(chainPauseReason(brief), null)
  assert.equal(chainPauseReason({ ...brief, rounds_waiting_count: 8, anchor_unchanged_seconds: 2060 }), null)
  assert.equal(chainPauseReason({ ...brief, rounds_waiting_count: 25 }), 'Arca certificates (25 rounds waiting, anchor unchanged 1 min)')
  assert.equal(chainPauseReason({ waiting_on: 'certificates', rounds_waiting: Array(20) }), 'Arca certificates (20 rounds waiting, anchor unchanged 0 min)')
})

test('railSuccessSample measures recovery and poor success over the last hour', () => {
  const now = 7200e3
  const stale = Array.from({ length: 32 }, (_, i) => ({ rail: 'tree', t: i, ok: false }))
  const fresh = Array.from({ length: 14 }, (_, i) => ({ rail: 'tree', t: now - (14 - i) * 60e3, ok: i < 12 }))
  const recovered = railSuccessSample([...stale, ...fresh], 'tree', now)
  assert.deepEqual(recovered, fresh)
  assert.equal(recovered.filter((x) => x.ok).length / recovered.length, 12 / 14)

  const poor = fresh.map((x, i) => ({ ...x, ok: i < 3 }))
  const sample = railSuccessSample(poor, 'tree', now)
  assert.deepEqual(sample, poor)
  assert.equal(sample.filter((x) => x.ok).length / sample.length, 3 / 14)
})

test('railSuccessSample falls back below 10 recent trades only with at least 20 total on the rail', () => {
  const now = 7200e3
  const stale = Array.from({ length: 32 }, (_, i) => ({ rail: 'tree', t: i, ok: false }))
  const fresh = Array.from({ length: 5 }, (_, i) => ({ rail: 'tree', t: now - 5 + i, ok: true }))
  const trades = [...stale, ...fresh]
  assert.deepEqual(railSuccessSample(trades, 'tree', now), trades)
  assert.deepEqual(railSuccessSample([...trades.slice(-19), { rail: 'pln', t: now, ok: true }], 'tree', now), [])
})

test('railSuccessSample caps recent trades at the last 50', () => {
  const now = 7200e3
  const trades = Array.from({ length: 60 }, (_, i) => ({ rail: 'tree', t: now - (60 - i) * 60e3 + 1, ok: true }))
  assert.deepEqual(railSuccessSample(trades, 'tree', now), trades.slice(-50))
})

test('trimTradesWindow drops >24h rows while preserving last 50 per rail', () => {
  const arr = []
  for (let i = 0; i < 60; i++) arr.push({ t: 100 + i, rail: 'tree', ok: true })
  for (let i = 0; i < 10; i++) arr.push({ t: 100 + i, rail: 'pln', ok: true })
  arr.push({ t: 5000, rail: 'pln', ok: true })
  trimTradesWindow(arr, 4000, ['tree', 'pln', 'onchain'], 50)
  assert.equal(arr.filter((x) => x.rail === 'tree').length, 50)
  assert.equal(arr.filter((x) => x.rail === 'pln').length, 11)
  assert.equal(arr[0].t, 110)
})

test('pickTreeWallet probes idle wallets in parallel, retries timed-out wallets, and separates timeout from no-funds', async () => {
  const pair = { base: 'tSEQ', quote: 'USDX' }
  const b = { id: 'asset-base', precision: 8 }
  const q = { id: 'asset-quote', precision: 8 }
  const legs = { buy: [q, 1, b], sell: [b, 1, q] }
  const makeTimeoutErr = () => new DOMException('The operation was aborted due to timeout', 'TimeoutError')

  // 1. Slow/failing first wallet does not block fast funded second wallet
  const w1 = { url: 'http://w1', busy: false }
  const w2 = { url: 'http://w2', busy: false }
  const calls = []
  const pick1 = await pickTreeWallet({
    wallets: [w1, w2],
    pair,
    side: 'buy',
    usd: 100,
    legs,
    minUsd: 50,
    fastTimeoutMs: 50,
    slowTimeoutMs: 200,
    fetchBalance: async (w, ms) => {
      calls.push([w.url, ms])
      if (w === w1) throw makeTimeoutErr()
      return { live: { 'asset-quote': String(200_00000000) } }
    },
  })
  assert.equal(pick1.w, w2)
  assert.equal(pick1.s, 'buy')
  assert.equal(pick1.usd, 100)
  assert.equal(calls.length, 2)

  // 2. Empty fast wallet + timed-out funded wallet retries ONLY the timed-out wallet in slow pass
  const wEmpty = { url: 'http://empty', busy: false }
  const wSlow = { url: 'http://slow', busy: false }
  const calls2 = []
  const pick2 = await pickTreeWallet({
    wallets: [wEmpty, wSlow],
    pair,
    side: 'buy',
    usd: 100,
    legs,
    minUsd: 50,
    fastTimeoutMs: 50,
    slowTimeoutMs: 200,
    fetchBalance: async (w, ms) => {
      calls2.push([w.url, ms])
      if (w === wEmpty) return { live: {} }
      if (ms === 50) throw makeTimeoutErr()
      return { live: { 'asset-base': String(150_00000000) } }
    },
  })
  assert.equal(pick2.w, wSlow)
  assert.equal(pick2.s, 'sell')
  assert.equal(pick2.usd, 100)
  assert.deepEqual(calls2, [['http://empty', 50], ['http://slow', 50], ['http://slow', 200]])

  // 3. All wallets timing out reports wallet-balance-timeout (not misleading no-funds)
  await assert.rejects(
    pickTreeWallet({
      wallets: [{ url: 'http://down', busy: false }],
      pair,
      side: 'buy',
      usd: 100,
      legs,
      minUsd: 50,
      fastTimeoutMs: 20,
      slowTimeoutMs: 40,
      fetchBalance: async () => { throw makeTimeoutErr() },
    }),
    /wallet-balance-timeout/,
  )

  // 4. Responsive wallets with insufficient funds still report no-funds
  await assert.rejects(
    pickTreeWallet({
      wallets: [{ url: 'http://broke', busy: false }],
      pair,
      side: 'buy',
      usd: 100,
      legs,
      minUsd: 50,
      fastTimeoutMs: 20,
      slowTimeoutMs: 40,
      fetchBalance: async () => ({ live: { 'asset-quote': String(10_00000000) } }),
    }),
    /no-funds: no idle wallet holds \$50/,
  )

  // 5. Wallet turning busy mid-probe throws exact 'no idle wallet' (not misleading no-funds)
  const wRace = { url: 'http://race', busy: false }
  await assert.rejects(
    pickTreeWallet({
      wallets: [wRace],
      pair,
      side: 'buy',
      usd: 100,
      legs,
      minUsd: 50,
      fastTimeoutMs: 20,
      slowTimeoutMs: 40,
      fetchBalance: async () => {
        wRace.busy = true
        return { live: { 'asset-quote': String(500_00000000) } }
      },
    }),
    { message: 'no idle wallet' },
  )

  // 6. Concurrent pickTreeWallet calls atomically claim distinct wallets without double-assignment
  const cw1 = { url: 'http://cw1', busy: false }
  const cw2 = { url: 'http://cw2', busy: false }
  const [cp1, cp2] = await Promise.all([
    pickTreeWallet({
      wallets: [cw1, cw2],
      pair,
      side: 'buy',
      usd: 100,
      legs,
      minUsd: 50,
      fastTimeoutMs: 50,
      slowTimeoutMs: 100,
      fetchBalance: async () => ({ live: { 'asset-quote': String(500_00000000) } }),
    }),
    pickTreeWallet({
      wallets: [cw1, cw2],
      pair,
      side: 'buy',
      usd: 100,
      legs,
      minUsd: 50,
      fastTimeoutMs: 50,
      slowTimeoutMs: 100,
      fetchBalance: async () => ({ live: { 'asset-quote': String(500_00000000) } }),
    }),
  ])
  assert.notEqual(cp1.w, cp2.w)
  assert.equal(cw1.busy, true)
  assert.equal(cw2.busy, true)

  // Single wallet under concurrent picks: exactly one wins, second gets exact 'no idle wallet'
  const sw1 = { url: 'http://sw1', busy: false }
  const singleRes = await Promise.allSettled([
    pickTreeWallet({
      wallets: [sw1],
      pair,
      side: 'buy',
      usd: 100,
      legs,
      minUsd: 50,
      fastTimeoutMs: 50,
      slowTimeoutMs: 100,
      fetchBalance: async () => ({ live: { 'asset-quote': String(500_00000000) } }),
    }),
    pickTreeWallet({
      wallets: [sw1],
      pair,
      side: 'buy',
      usd: 100,
      legs,
      minUsd: 50,
      fastTimeoutMs: 50,
      slowTimeoutMs: 100,
      fetchBalance: async () => ({ live: { 'asset-quote': String(500_00000000) } }),
    }),
  ])
  assert.equal(singleRes.filter((r) => r.status === 'fulfilled').length, 1)
  assert.equal(singleRes.filter((r) => r.status === 'rejected').length, 1)
  assert.equal(singleRes.find((r) => r.status === 'rejected').reason.message, 'no idle wallet')

  // 7. Malformed balance on w1 is isolated when w2 is funded, and surfaces wallet-balance-error when no wallet succeeds
  const wm1 = { url: 'http://bad-bal', busy: false }
  const wm2 = { url: 'http://good-bal', busy: false }
  const pickGood = await pickTreeWallet({
    wallets: [wm1, wm2],
    pair,
    side: 'buy',
    usd: 100,
    legs,
    minUsd: 50,
    fastTimeoutMs: 50,
    slowTimeoutMs: 100,
    fetchBalance: async (w) => (w === wm1
      ? { live: { 'asset-quote': 'not-a-number' } }
      : { live: { 'asset-quote': String(200_00000000) } }),
  })
  assert.equal(pickGood.w, wm2)
  assert.equal(wm2.busy, true)

  await assert.rejects(
    pickTreeWallet({
      wallets: [{ url: 'http://bad-only', busy: false }],
      pair,
      side: 'buy',
      usd: 100,
      legs,
      minUsd: 50,
      fastTimeoutMs: 20,
      slowTimeoutMs: 40,
      fetchBalance: async () => ({ live: { 'asset-quote': 'not-a-number' } }),
    }),
    /wallet-balance-error/,
  )

  await assert.rejects(
    pickTreeWallet({
      wallets: [{ url: 'http://null-atom', busy: false }],
      pair,
      side: 'buy',
      usd: 100,
      legs,
      minUsd: 50,
      fastTimeoutMs: 20,
      slowTimeoutMs: 40,
      fetchBalance: async () => ({ live: { 'asset-quote': null } }),
    }),
    /wallet-balance-error/,
  )

  await assert.rejects(
    pickTreeWallet({
      wallets: [{ url: 'http://non-plain-live', busy: false }],
      pair,
      side: 'buy',
      usd: 100,
      legs,
      minUsd: 50,
      fastTimeoutMs: 20,
      slowTimeoutMs: 40,
      fetchBalance: async () => ({ live: new Map() }),
    }),
    /wallet-balance-error/,
  )

  let errCalls = 0
  await assert.rejects(
    pickTreeWallet({
      wallets: [{ url: 'http://empty-ok', busy: false }, { url: 'http://http500', busy: false }],
      pair,
      side: 'buy',
      usd: 100,
      legs,
      minUsd: 50,
      fastTimeoutMs: 20,
      slowTimeoutMs: 100,
      fetchBalance: async (w) => {
        if (w.url === 'http://empty-ok') return { live: {} }
        errCalls++
        throw new SyntaxError('Unexpected token "timeout"')
      },
    }),
    /wallet-balance-error/,
  )
  assert.equal(errCalls, 1)

  // 8. Empty fast wallet + timed-out wallet in both passes surfaces timeout (not no-funds)
  await assert.rejects(
    pickTreeWallet({
      wallets: [{ url: 'http://e', busy: false }, { url: 'http://t', busy: false }],
      pair,
      side: 'buy',
      usd: 100,
      legs,
      minUsd: 50,
      fastTimeoutMs: 20,
      slowTimeoutMs: 40,
      fetchBalance: async (w) => {
        if (w.url === 'http://e') return { live: {} }
        throw makeTimeoutErr()
      },
    }),
    /wallet-balance-timeout/,
  )

  // 9. isStopping() aborts cleanly without claiming any wallet
  let stopFlag = false
  const wStop = { url: 'http://stop', busy: false }
  await assert.rejects(
    pickTreeWallet({
      wallets: [wStop],
      pair,
      side: 'buy',
      usd: 100,
      legs,
      minUsd: 50,
      fastTimeoutMs: 20,
      slowTimeoutMs: 40,
      isStopping: () => stopFlag,
      fetchBalance: async () => {
        stopFlag = true
        return { live: { 'asset-quote': String(500_00000000) } }
      },
    }),
    /aborted on shutdown/,
  )
  assert.equal(wStop.busy, false)
})

test('onchain bridged/liquidity error matching and exponential backoff', () => {
  assert.equal(isInsufficientUtxoError('error: build request: error on target amount: total utxo amount does not cover target amount'), true)
  assert.equal(isInsufficientUtxoError('other error'), false)

  assert.equal(isNoLiquidityOfferError('no bid offer on the allowed rails to take 103535 base atoms from (0 candidates; )'), true)
  assert.equal(isNoLiquidityOfferError('no ask offer on the allowed rails to take 500 base atoms from (0 candidates; )'), true)
  assert.equal(isNoLiquidityOfferError('no bid offer on the allowed rails to take 500 base atoms from (2 candidates; skipped)'), false)
  assert.equal(isNoLiquidityOfferError('error: no maker co-sign received: i/o timeout'), false)

  assert.equal(nextBackoffMs(0), 60000)
  assert.equal(nextBackoffMs(1), 120000)
  assert.equal(nextBackoffMs(2), 240000)
  assert.equal(nextBackoffMs(3), 480000)
  assert.equal(nextBackoffMs(4), 600000)
  assert.equal(nextBackoffMs(99), 600000)
  assert.equal(nextBackoffMs(-3), 60000)
  assert.equal(nextBackoffMs(1, { baseMs: 1000, maxMs: 5000 }), 2000)
  assert.equal(ONCHAIN_NO_OFFER_MAX_BACKOFF_MS, 3600000)
  assert.equal(nextBackoffMs(6, { baseMs: 60000, maxMs: ONCHAIN_NO_OFFER_MAX_BACKOFF_MS }), 3600000)
  assert.equal(nextBackoffMs(5, { baseMs: 60000, maxMs: ONCHAIN_NO_OFFER_MAX_BACKOFF_MS }), 1920000)

  assert.notEqual(
    paySourceKeyOf({ base: 'tSEQ', quote: 'USDC.e' }, 'buy', ['samechain']),
    paySourceKeyOf({ base: 'USDC.e', quote: 'EURC.e' }, 'sell', ['covenant']),
  )
})
