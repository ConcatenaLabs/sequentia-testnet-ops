// Payment-name rate-limit classification and fresh-wallet cleanup in the web-wallet regression
// check (regression/checks/web-wallet.mjs).
//
//   node --test regression/checks/web-wallet.test.mjs
import test from 'node:test'
import assert from 'node:assert/strict'
import http from 'node:http'
import { extractBareName, createLnaddrTracker, classifyNameCheck, releasePaymentName, cleanupFreshName } from './web-wallet.mjs'

async function withMockLsp (handler, fn) {
  const srv = http.createServer(async (req, res) => {
    let raw = ''
    for await (const chunk of req) raw += chunk
    let body = null
    try { body = raw ? JSON.parse(raw) : null } catch {}
    const url = new URL(req.url, 'http://127.0.0.1')
    const reply = (status, obj) => {
      const text = typeof obj === 'string' ? obj : JSON.stringify(obj)
      res.writeHead(status, { 'content-type': 'application/json' })
      res.end(text)
    }
    await handler({ method: req.method, url, body, reply, res })
  })
  await new Promise((ok) => srv.listen(0, '127.0.0.1', ok))
  const { port } = srv.address()
  try { return await fn(`http://127.0.0.1:${port}`) }
  finally { await new Promise((ok) => srv.close(ok)) }
}

test('extractBareName normalizes valid names and rejects non-names', () => {
  assert.equal(extractBareName('amberfalcon@sequentiatestnet.com'), 'amberfalcon')
  assert.equal(extractBareName('  AmberFalcon@SequentiaTestnet.com  '), 'amberfalcon')
  assert.equal(extractBareName('good_name-9@sequentiatestnet.com'), 'good_name-9')
  assert.equal(extractBareName('amberfalcon@other.example'), null)
  assert.equal(extractBareName('ab@sequentiatestnet.com'), null)
  assert.equal(extractBareName('bitcoin:tb1qabc?ark=1&sequentia=SQR1ABC'), null)
  assert.equal(extractBareName('amberfalcon'), null)
  assert.equal(extractBareName('AmberFalcon', 'sequentiatestnet.com', { allowBare: true }), 'amberfalcon')
  assert.equal(extractBareName('amberfalcon@other.example', 'sequentiatestnet.com', { allowBare: true }), null)
})

test('classifyNameCheck passes on a valid lowercase payment name in the QR code', () => {
  assert.deepEqual(
    classifyNameCheck({ qr: 'amberfalcon@sequentiatestnet.com', registerStatus: 200 }),
    { ok: true, detail: { qr: 'amberfalcon@sequentiatestnet.com', chars: 32 } },
  )
  // Uppercase or full receive code in QR is not a valid RCV-NAME result.
  assert.equal(classifyNameCheck({ qr: 'AmberFalcon@sequentiatestnet.com' }).ok, false)
  assert.equal(classifyNameCheck({ qr: 'bitcoin:tb1qxyz', registerStatus: 200 }).ok, false)
})

test('classifyNameCheck distinguishes /24 rate limits (HTTP 429 / busy) from real failures', () => {
  const tip = 'Too many names were made from your network just now. Try again in a few minutes.'

  // Both DOM and network confirm the /24 new-name limit.
  const both = classifyNameCheck({ qr: 'bitcoin:tb1qxyz', refused: 'busy', tip, registerStatus: 429 })
  assert.match(both.skip, /limiting new names from this network \(HTTP 429\)/)
  assert.match(both.skip, /Too many names were made/)

  // Page reports busy before/without network status.
  const domOnly = classifyNameCheck({ qr: 'bitcoin:tb1qxyz', refused: 'busy', tip })
  assert.match(domOnly.skip, /limiting new names from this network: Too many names/)

  // Network observed HTTP 429 on /register even if DOM has not updated yet.
  const netOnly = classifyNameCheck({ qr: 'bitcoin:tb1qxyz', registerStatus: 429 })
  assert.match(netOnly.skip, /HTTP 429/)

  // HTTP 429 on /lnaddr/-/mine (lookUp() does not set dataset.refused).
  const mine429 = classifyNameCheck({ qr: 'bitcoin:tb1qxyz', mineStatus: 429 })
  assert.match(mine429.skip, /HTTP 429 on \/lnaddr\/-\/mine/)

  // Once /register has answered with a non-429 status, an earlier /mine 429 must not mask a failure.
  for (const status of [200, 500, 503]) {
    const r = classifyNameCheck({ qr: 'bitcoin:tb1qxyz', mineStatus: 429, registerStatus: status })
    assert.equal(r.ok, false, `mine 429 + register ${status} must fail`)
    assert.equal(r.skip, undefined)
  }

  // Candidate 1 collision (409) during a retry while busy stays classified as rate-limited.
  const busyWith409 = classifyNameCheck({ qr: 'bitcoin:tb1qxyz', refused: 'busy', tip, registerStatus: 409 })
  assert.match(busyWith409.skip, /limiting new names/)

  // A subsequent real server/client error overrides a stale `busy` flag — must FAIL, never skip.
  for (const status of [400, 403, 404, 500, 502, 503]) {
    const r = classifyNameCheck({ qr: 'bitcoin:tb1qxyz', refused: 'busy', tip, registerStatus: status })
    assert.equal(r.ok, false, `register HTTP ${status} must fail even with stale busy flag`)
    assert.equal(r.skip, undefined)
    assert.equal(r.detail.registerStatus, status)
  }

  // Real failures without busy: service full (503), signature error (403), all candidates taken (409), or unreachable.
  for (const status of [400, 403, 409, 500, 503, null]) {
    const r = classifyNameCheck({ qr: 'bitcoin:tb1qxyz', registerStatus: status })
    assert.equal(r.ok, false, `register HTTP ${status} must fail`)
    assert.equal(r.skip, undefined)
  }
})

test('createLnaddrTracker records statuses per session and waits for in-flight /register', async () => {
  const tr = createLnaddrTracker()
  // Ignore unrelated sessions and endpoints.
  tr.onEvent({ sessionId: 'other', method: 'Network.responseReceived', params: { response: { url: 'https://sequentiatestnet.com/lsp/lnaddr/-/register', status: 500 } } }, 's1')
  tr.onEvent({ sessionId: 's1', method: 'Network.responseReceived', params: { response: { url: 'https://sequentiatestnet.com/lsp/health', status: 500 } } }, 's1')
  assert.deepEqual(tr.snapshot(), { registerStatus: null, mineStatus: null, register429Count: 0, mine429Count: 0, inFlightRegisters: 0 })
  assert.equal(await tr.waitForRegisterIdle(50), true)

  tr.onEvent({ sessionId: 's1', method: 'Network.requestWillBeSent', params: { requestId: 'r1', request: { url: 'https://sequentiatestnet.com/lsp/lnaddr/-/register' } } }, 's1')
  assert.equal(tr.snapshot().inFlightRegisters, 1)

  let settled = false
  const waiting = tr.waitForRegisterIdle(5_000).then((ok) => { settled = true; return ok })
  await new Promise((r) => setTimeout(r, 20))
  assert.equal(settled, false)

  tr.onEvent({ sessionId: 's1', method: 'Network.responseReceived', params: { requestId: 'r1', response: { url: 'https://sequentiatestnet.com/lsp/lnaddr/-/register', status: 429 } } }, 's1')
  tr.onEvent({ sessionId: 's1', method: 'Network.loadingFinished', params: { requestId: 'r1' } }, 's1')
  assert.equal(await waiting, true)
  assert.deepEqual(tr.snapshot(), { registerStatus: 429, mineStatus: null, register429Count: 1, mine429Count: 0, inFlightRegisters: 0 })

  // Track /mine with query parameters too.
  tr.onEvent({ sessionId: 's1', method: 'Network.responseReceived', params: { response: { url: 'https://sequentiatestnet.com/lsp/lnaddr/-/mine?pubkey=aa&ts=1&sig=bb', status: 429 } } }, 's1')
  assert.equal(tr.snapshot().mineStatus, 429)
  assert.equal(tr.snapshot().mine429Count, 1)

  // Stopped tracker resolves pending waiters with false and ignores later events (e.g. funded wallet section).
  tr.onEvent({ sessionId: 's1', method: 'Network.requestWillBeSent', params: { requestId: 'r2', request: { url: 'https://sequentiatestnet.com/lsp/lnaddr/-/register' } } }, 's1')
  const abortedWait = tr.waitForRegisterIdle(5_000)
  tr.stop()
  assert.equal(await abortedWait, false)
  tr.onEvent({ sessionId: 's1', method: 'Network.responseReceived', params: { response: { url: 'https://sequentiatestnet.com/lsp/lnaddr/-/register', status: 500 } } }, 's1')
  assert.equal(tr.snapshot().registerStatus, 429)
})

test('releasePaymentName queries signed /mine and releases a live name via signed /release', async () => {
  const seen = []
  const pub = 'a'.repeat(64)
  const sign = (action, domain, name, ...fields) => `sig:${action}:${domain}:${name}:${fields.join(',')}`
  await withMockLsp(async ({ method, url, body, reply }) => {
    seen.push({ method, path: url.pathname, query: Object.fromEntries(url.searchParams), body })
    if (method === 'GET' && url.pathname === '/lnaddr/-/mine') {
      return reply(200, { ok: true, name: 'amberfalcon', declined: false })
    }
    if (method === 'POST' && url.pathname === '/lnaddr/-/release') {
      return reply(200, { ok: true })
    }
    reply(404, { ok: false })
  }, async (lsp) => {
    const res = await releasePaymentName({ lsp, domain: 'sequentiatestnet.com', pub, sign, now: () => 1_700_000_000_000 })
    assert.deepEqual(res, { status: 'released', name: 'amberfalcon', domain: 'sequentiatestnet.com' })
    assert.equal(seen.length, 2)
    assert.equal(seen[0].method, 'GET')
    assert.equal(seen[0].path, '/lnaddr/-/mine')
    assert.equal(seen[0].query.pubkey, pub)
    assert.equal(seen[0].query.ts, '1700000000')
    assert.equal(seen[0].query.sig, `sig:mine:sequentiatestnet.com:-:${pub},1700000000`)
    assert.equal(seen[1].method, 'POST')
    assert.equal(seen[1].path, '/lnaddr/-/release')
    assert.deepEqual(seen[1].body, {
      name: 'amberfalcon',
      ts: 1700000000,
      sig: 'sig:release:sequentiatestnet.com:amberfalcon:1700000000',
    })
  })
})

test('releasePaymentName is a no-op when /mine reports no name (never calls /release or /decline)', async () => {
  const calls = []
  const pub = 'b'.repeat(64)
  const sign = (...a) => a.join(':')
  await withMockLsp(async ({ method, url, reply }) => {
    calls.push(`${method} ${url.pathname}`)
    if (url.pathname === '/lnaddr/-/mine') return reply(200, { ok: true, name: null, declined: false })
    reply(500, { ok: false })
  }, async (lsp) => {
    const res = await releasePaymentName({ lsp, pub, sign, fallbackName: 'amberfalcon@sequentiatestnet.com' })
    assert.deepEqual(res, { status: 'already-clean', declined: false, domain: 'sequentiatestnet.com' })
    assert.deepEqual(calls, ['GET /lnaddr/-/mine'])
  })
})

test('releasePaymentName retries once on 429, handles 404 as already-clean, and falls back to lowercased fallbackName when /mine fails', async () => {
  let mineCalls = 0
  let releaseCalls = 0
  const releaseBodies = []
  const pub = 'c'.repeat(64)
  const sign = (...a) => a.join(':')
  await withMockLsp(async ({ method, url, body, reply }) => {
    if (method === 'GET' && url.pathname === '/lnaddr/-/mine') {
      mineCalls++
      return reply(429, { ok: false, error: 'busy', code: 'busy' })
    }
    if (method === 'POST' && url.pathname === '/lnaddr/-/release') {
      releaseCalls++
      releaseBodies.push(body)
      if (releaseCalls === 1) return reply(429, { ok: false, error: 'busy', code: 'busy' })
      return reply(200, { ok: true })
    }
    reply(404, { ok: false })
  }, async (lsp) => {
    const res = await releasePaymentName({
      lsp,
      pub,
      sign,
      fallbackName: 'AmberFalcon@sequentiatestnet.com',
      retryDelayMs: 5,
      timeoutMs: 5_000,
    })
    assert.deepEqual(res, { status: 'released', name: 'amberfalcon', domain: 'sequentiatestnet.com' })
    assert.equal(mineCalls, 2)
    assert.equal(releaseCalls, 2)
    assert.equal(releaseBodies[0].name, 'amberfalcon')
  })

  // 404 on /release means the name was already released.
  await withMockLsp(async ({ url, reply }) => {
    if (url.pathname === '/lnaddr/-/mine') return reply(200, { ok: true, name: 'amberfalcon', declined: false })
    if (url.pathname === '/lnaddr/-/release') return reply(404, { ok: false, error: 'No wallet goes by that name.' })
  }, async (lsp) => {
    const res = await releasePaymentName({ lsp, pub, sign, retryDelayMs: 5 })
    assert.deepEqual(res, { status: 'already-clean', name: 'amberfalcon', domain: 'sequentiatestnet.com' })
  })
})

test('releasePaymentName aborts hung requests cleanly and serializes with zero free variables', async () => {
  const pub = 'd'.repeat(64)
  const sign = (...a) => a.join(':')
  // Verify the serialized function has no module-scope dependencies (it is eval'd in the browser).
  const standalone = new Function(`return (${releasePaymentName.toString()})`)()
  const okRes = await standalone({
    lsp: 'https://example.test/lsp',
    domain: 'sequentiatestnet.com',
    pub,
    sign,
    fetchFn: async () => ({ ok: true, status: 200, json: async () => ({ ok: true, name: null, declined: true }) }),
  })
  assert.deepEqual(okRes, { status: 'already-clean', declined: true, domain: 'sequentiatestnet.com' })

  // Hung fetch aborts within timeoutMs rather than hanging CI.
  const t0 = Date.now()
  const res = await standalone({
    lsp: 'https://example.test/lsp',
    domain: 'sequentiatestnet.com',
    pub,
    sign,
    timeoutMs: 80,
    retryDelayMs: 10,
    fetchFn: (_url, { signal }) => new Promise((_resolve, reject) => {
      signal.addEventListener('abort', () => reject(new Error('aborted')), { once: true })
    }),
  })
  assert.equal(res.status, 'error')
  assert.ok(Date.now() - t0 < 1_000, 'must abort promptly when hung')
})

test('cleanupFreshName runs in finally after a throw, waits for in-flight register, and never masks original errors', async () => {
  const notes = []
  const tr = createLnaddrTracker()
  tr.onEvent({ sessionId: 's1', method: 'Network.requestWillBeSent', params: { requestId: 'r1', request: { url: 'https://sequentiatestnet.com/lsp/lnaddr/-/register' } } }, 's1')
  let evalCalledAt = 0
  let registerDoneAt = 0
  setTimeout(() => {
    registerDoneAt = Date.now()
    tr.onEvent({ sessionId: 's1', method: 'Network.loadingFinished', params: { requestId: 'r1' } }, 's1')
  }, 30)

  const h = {
    eval: async (script) => {
      evalCalledAt = Date.now()
      assert.match(script, /\/lnaddr\/-\/release/)
      return { status: 'released', name: 'amberfalcon', domain: 'sequentiatestnet.com' }
    },
  }

  let caught = null
  try {
    throw new Error('simulated check failure')
  } catch (e) {
    caught = e
  } finally {
    const res = await cleanupFreshName({ h, tracker: tr, fallbackName: 'amberfalcon', note: (s) => notes.push(s), settleMs: 1_000, timeoutMs: 2_000 })
    assert.equal(res.status, 'released')
  }
  assert.equal(caught.message, 'simulated check failure')
  assert.ok(evalCalledAt >= registerDoneAt, 'cleanup waited for in-flight /register to finish')
  assert.deepEqual(notes, ['(cleanup: released fresh wallet payment name amberfalcon@sequentiatestnet.com)'])

  // Even when eval rejects or times out, cleanupFreshName never throws.
  const errNotes = []
  const errRes = await cleanupFreshName({
    h: { eval: async () => { throw new Error('target closed') } },
    note: (s) => errNotes.push(s),
    timeoutMs: 2_000,
  })
  assert.equal(errRes.status, 'error')
  assert.match(errNotes[0], /target closed/)

  const timeoutNotes = []
  const timeoutRes = await cleanupFreshName({
    h: { eval: () => new Promise(() => {}) },
    note: (s) => timeoutNotes.push(s),
    timeoutMs: 60,
  })
  assert.equal(timeoutRes.status, 'error')
  assert.match(timeoutNotes[0], /timed out/)

  // The generated browser script isolates nameKey() errors and never echoes raw exception messages
  // that could contain a mnemonic phrase.
  let capturedScript = ''
  await cleanupFreshName({
    h: { eval: async (script) => { capturedScript = script; return { status: 'no-wallet' } } },
    timeoutMs: 2_000,
  })
  assert.match(capturedScript, /nameKey failed/)
  assert.match(capturedScript, /cleanup script failed/)
})
