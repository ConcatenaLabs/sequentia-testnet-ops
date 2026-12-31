#!/usr/bin/env python3
# maker_funds.py: the SeqDEX makers' funding helper. The scripts that set the makers up carry a copy, and
# makers/liquidity-health.sh runs this one. Node credentials come from each node's own elements.conf;
# nothing here prints a key or a password. Funding comes from treasury2026 and maker-bridged only.
import base64, json, os, re, subprocess, sys, time, urllib.request

TESTNET_DIR = os.environ.get("TESTNET_DIR", "/root/seq-testnet")
# The wallets the makers are funded from: the live treasury, and the dexnode wallet the bridges
# mint USDC.e and EURC.e into for the makers. Every other wallet is refused by name.
ALLOWED_SOURCES = {"treasury2026", "maker-bridged"}
REFUSED = re.compile(r"(reserve|sbtc|compages|faucet|founder|pool|escrow|bond|beacon|drip|oracle)", re.I)
# A node reports every asset in units of 1e-8 whatever its display precision (0.2 is 20 USDC.e of
# precision 6): node amounts and atoms convert by 1e8, display units by 10**precision.
NODE_ATOMS = 10 ** 8


def die(msg):
    print("STOPPED: " + msg)
    sys.exit(1)


def conf(node):
    txt = open(os.path.join(TESTNET_DIR, node, "elements.conf")).read()
    def get(k):
        m = re.findall(r"^\s*%s\s*=\s*(.*)$" % k, txt, re.M)
        return m[-1].strip() if m else None
    port = get("rpcport")
    if not port:
        die("no rpcport in %s's elements.conf" % node)
    return port, get("rpcuser") or "", get("rpcpassword") or ""


def rpc(node, method, params=None, wallet=None, timeout=120):
    port, user, pw = conf(node)
    url = "http://127.0.0.1:%s/%s" % (port, ("wallet/" + wallet) if wallet else "")
    req = urllib.request.Request(url, data=json.dumps({"jsonrpc": "1.0", "id": "lq1", "method": method, "params": params or []}).encode(),
                                 headers={"Content-Type": "application/json",
                                          "Authorization": "Basic " + base64.b64encode(("%s:%s" % (user, pw)).encode()).decode()})
    try:
        r = json.loads(urllib.request.urlopen(req, timeout=timeout).read())
    except urllib.error.HTTPError as e:
        r = json.loads(e.read() or b"{}")
    if r.get("error"):
        raise RuntimeError("%s: %s" % (method, r["error"].get("message")))
    return r["result"]


def http_json(url, timeout=20):
    return json.loads(urllib.request.urlopen(url, timeout=timeout).read())


def assets_of(path):
    """TICKER FEED_KEY ASSET_ID PRECISION lines."""
    out = []
    for line in open(path):
        p = line.split()
        if len(p) >= 4 and not line.startswith("#"):
            out.append({"t": p[0], "feed": p[1], "id": p[2], "prec": int(p[3])})
    return out


def price(feed, key):
    v = feed.get(key)
    # A price the feed dates (as_of) more than ten minutes ago is its source's last answer: no price.
    if isinstance(v, dict) and not v.get("static") and v.get("as_of") and time.time() - float(v["as_of"]) > 600:
        return None
    v = v.get("price") if isinstance(v, dict) else v
    try:
        v = float(v)
    except (TypeError, ValueError):
        return None
    return v if v > 0 else None


# ---- bech32 / blech32: an Ocean confidential address's explicit form, when the node cannot say
CS = "qpzry9x8gf2tvdw0s3jn54khce6mua7l"


def _polymod(values, gen):
    chk = 1
    for v in values:
        top = chk >> 25
        chk = ((chk & 0x1ffffff) << 5) ^ v
        for i in range(5):
            if (top >> i) & 1:
                chk ^= gen[i]
    return chk


def _hrpx(h):
    return [ord(c) >> 5 for c in h] + [0] + [ord(c) & 31 for c in h]


def _conv(data, f, t, pad):
    acc = bits = 0
    out = []
    for v in data:
        acc = (acc << f) | v
        bits += f
        while bits >= t:
            bits -= t
            out.append((acc >> bits) & ((1 << t) - 1))
    if pad and bits:
        out.append((acc << (t - bits)) & ((1 << t) - 1))
    return out


def explicit_of(addr, hrp):
    a = addr.lower()
    words = [CS.index(c) for c in a[a.rindex("1") + 1:]]
    if len(words) < 80:  # plain bech32: re-prefix
        prog = _conv(words[1:-6], 5, 8, False)
    else:                # blech32: drop the 33-byte blinding key
        prog = _conv(words[1:-12], 5, 8, False)[33:]
    ver = words[0]
    data = [ver] + _conv(prog, 8, 5, True)
    G = [0x3b6a57b2, 0x26508e6d, 0x1ea119fa, 0x3d4233dd, 0x2a1462b3]
    const = 1 if ver == 0 else 0x2bc830a3
    chk = _polymod(_hrpx(hrp) + data + [0] * 6, G) ^ const
    return hrp + "1" + "".join(CS[d] for d in data + [(chk >> (5 * (5 - i))) & 31 for i in range(6)])


def explicit_address(node, addr, hrp):
    try:
        v = rpc(node, "validateaddress", [addr])
        if v.get("isvalid"):
            return v.get("unconfidential") or addr
    except RuntimeError:
        pass
    e = explicit_of(addr, hrp)
    v = rpc(node, "validateaddress", [e])
    if not v.get("isvalid"):
        die("the node takes neither %s nor its explicit form %s" % (addr, e))
    return e


# ---- Ocean, through seqob-octl
def octl(octl_bin, ocean, *args):
    r = subprocess.run([octl_bin, "-ocean", ocean] + list(args), capture_output=True, text=True, timeout=60)
    return r.returncode, (r.stdout or "") + (r.stderr or "")


def ocean_balance(octl_bin, ocean, acct):
    rc, out = octl(octl_bin, ocean, "-account", acct, "-action", "balance")
    b = {}
    for m in re.finditer(r"balance\[\S+\] ([0-9a-f]{64}) confirmed=(\d+) unconfirmed=(\d+) locked=(\d+) total=(\d+)", out):
        b[m.group(1)] = {"confirmed": int(m.group(2)), "unconfirmed": int(m.group(3)), "locked": int(m.group(4)), "total": int(m.group(5))}
    return b


def ocean_has(octl_bin, ocean, acct):
    """Whether Ocean holds account `acct` now (a read of its balance answers)."""
    rc, _ = octl(octl_bin, ocean, "-account", acct, "-action", "balance")
    return rc == 0


def cmd_accounts(a):
    """Create (once) each pair's account and derive its funding addresses: `coins` for the base
    and `coins` for the quote, so each side is funded in one coin a ladder level. Each account is
    read back from Ocean: one kept here that Ocean no longer holds is made again, with new
    addresses, and none is written here before Ocean is seen to hold it."""
    assets = assets_of(a.assets)
    out = json.load(open(a.out)) if os.path.exists(a.out) else {}
    for i in range(len(assets)):
        for j in range(i + 1, len(assets)):
            acct = "%s-%s-%s" % (a.prefix, assets[i]["t"], assets[j]["t"])
            have = out.get(acct, {})
            if len(have.get("base_addresses", [])) >= a.coins and len(have.get("quote_addresses", [])) >= a.coins:
                if ocean_has(a.octl, a.ocean, acct):
                    print("  %s: kept (%d addresses)" % (acct, a.coins * 2)); continue
                print("  %s: kept here, but Ocean no longer holds it: made again" % acct)
                out.pop(acct, None)
            addrs = []
            for attempt in range(3):
                ok = False
                for _ in range(30):
                    rc, txt = octl(a.octl, a.ocean, "-account", acct, "-action", "create")
                    if rc == 0 or "already exist" in txt:
                        ok = True; break
                    time.sleep(2)
                if not ok:
                    die("Ocean at %s made no account %s: %s" % (a.ocean, acct, txt.strip()[-200:]))
                rc, txt = octl(a.octl, a.ocean, "-account", acct, "-action", "address", "-n", str(2 * a.coins))
                addrs = re.findall(r"address\[\S+\] (\S+)", txt)
                if len(addrs) >= 2 * a.coins and ocean_has(a.octl, a.ocean, acct):
                    break
                print("  %s: Ocean did not keep it (%s); again" % (acct, txt.strip()[-120:]))
                addrs = []
                time.sleep(3)
            if len(addrs) < 2 * a.coins:
                die("Ocean derived %d addresses for %s, not %d, or did not keep the account: %s" % (len(addrs), acct, 2 * a.coins, txt.strip()[-200:]))
            ex = [explicit_address(a.node, x, a.hrp) for x in addrs]
            out[acct] = {"base": assets[i]["t"], "quote": assets[j]["t"],
                         "base_addresses": ex[:a.coins], "quote_addresses": ex[a.coins:2 * a.coins]}
            print("  %s: %d funding addresses derived (%s …)" % (acct, 2 * a.coins, ex[0]))
            json.dump(out, open(a.out + ".tmp", "w"), indent=1)
            os.replace(a.out + ".tmp", a.out)
    gone = [x for x in out if not ocean_has(a.octl, a.ocean, x)]
    if gone:
        die("Ocean does not hold %s after they were made: paste again" % ", ".join(gone))
    print("  every account read back from Ocean (%d)" % len(out))
    json.dump(out, open(a.out + ".tmp", "w"), indent=1)
    os.replace(a.out + ".tmp", a.out)


def sources_of(spec):
    """"wallet@node,…" -> [(wallet, node)], each wallet an allowed source, loaded on its node."""
    out = []
    for part in spec.split(","):
        wallet, _, node = part.partition("@")
        if wallet not in ALLOWED_SOURCES or REFUSED.search(wallet):
            die("%s is not a source this script sends from: only %s fund the makers" % (wallet, " and ".join(sorted(ALLOWED_SOURCES))))
        if wallet not in rpc(node, "listwallets"):
            die("%s is not loaded on %s" % (wallet, node))
        out.append((wallet, node))
    return out


# ---- minting into the treasury
# The faucet assets whose supply the testnet's treasury may grow. tSEQ (the Sequence token) has a
# fixed supply, and USDC.e and EURC.e are minted only by their bridge against deposits: neither is
# ever minted here, whatever a caller asks.
MINTABLE = {"USDX", "EURX", "GOLD", "SILVR", "OILX"}
NEVER_MINTED = re.compile(r"^(t?SEQ|USDC.*|EURC.*)$", re.I)
# The issuance records (the entropy `reissueasset` needs) and the reissuance tokens live in wallet
# `recovered` on node000; what it mints is delivered to `treasury2026` on the same node, which
# every maker is funded from. Nothing else mints and nothing else receives.
MINT_WALLET, TREASURY = "recovered", "treasury2026"
MINT_NODE = os.environ.get("MINT_NODE", "node000")
MINT_LOG = os.environ.get("MINT_LOG", "/root/lq1/mints.jsonl")


def mintable(ticker):
    return ticker in MINTABLE and not NEVER_MINTED.match(ticker)


def trusted(node, wallet, aid, key=None):
    b = rpc(node, "getbalances", [], wallet)["mine"]["trusted"]
    return float(b.get(key or aid, b.get(aid, 0)))


def minted_before(once):
    """The record of the mint made under `once`, if one was: a mint asked again under the same key
    is not made again."""
    try:
        for line in open(MINT_LOG):
            r = json.loads(line)
            if once and r.get("once") == once:
                return r
    except (OSError, ValueError):
        pass
    return None


def taken_or_forgotten(txid, what, wallet=None):
    """A transaction `wallet` (the mint wallet unless named) just sent is in a block or the node's
    mempool; else the node refused it (the wallet keeps a refused transaction, and the coins it
    spends then read spent to that wallet for good: how recovered lost its EURX and SILVR
    reissuance tokens). Such a transaction is abandoned at once, so its coins are the wallet's
    again, and the run stops with the node's reason."""
    wallet = wallet or MINT_WALLET
    try:
        rpc(MINT_NODE, "getmempoolentry", [txid])
        return
    except RuntimeError:
        pass
    tx = rpc(MINT_NODE, "gettransaction", [txid], wallet)
    if tx.get("confirmations", 0) >= 1:
        return
    why = "not in the mempool"
    try:
        r = rpc(MINT_NODE, "testmempoolaccept", [[tx["hex"]]])[0]
        why = r.get("reject-reason") or why
    except (RuntimeError, KeyError, IndexError):
        pass
    try:
        rpc(MINT_NODE, "abandontransaction", [txid], wallet)
        forgot = "abandoned, so its coins are %s's again" % wallet
    except RuntimeError as e:
        forgot = "NOT abandoned (%s): abandontransaction %s in %s by hand" % (e, txid, wallet)
    die("the node did not take the %s %s (%s): %s" % (what, txid, why, forgot))


def mint_into_treasury(ticker, aid, units, wait_minutes=20, once=None):
    """Mint `units` (the node's whole units) of `ticker` with its reissuance token in `recovered`
    and deliver them to treasury2026; wait until the delivery is in a block, so the treasury can
    spend it. Returns the two txids. Refuses tSEQ and the bridged assets."""
    if not mintable(ticker):
        die("%s is never minted here (only %s are)" % (ticker, ", ".join(sorted(MINTABLE))))
    if not isinstance(aid, str) or not re.fullmatch(r"[0-9a-f]{64}", aid.lower()):
        die("refusing to mint non-hex asset identifier %r (passed as %s)" % (aid, ticker))
    bridged_hex = {spec["id"] for spec in BRIDGED_ASSETS.values()}
    if aid.lower() in bridged_hex:
        die("refusing to mint canonical bridged asset ID %s (passed as %s)" % (aid, ticker))
    units = float("%.8f" % units)
    if units <= 0:
        die("a mint of %s %s" % (units, ticker))
    wallets = rpc(MINT_NODE, "listwallets")
    for w in (MINT_WALLET, TREASURY):
        if w not in wallets:
            die("%s is not loaded on %s: nothing can be minted" % (w, MINT_NODE))
    recs = [i for i in rpc(MINT_NODE, "listissuances", [aid], MINT_WALLET) if not i.get("isreissuance")]
    if not recs:
        die("%s holds no issuance record of %s" % (MINT_WALLET, ticker))
    resolved = recs[0].get("asset")
    if not isinstance(resolved, str) or not re.fullmatch(r"[0-9a-f]{64}", resolved.lower()) or resolved.lower() != aid.lower() or resolved.lower() in bridged_hex:
        die("refusing to mint issuance with unexpected resolved asset %r (expected %s)" % (resolved, aid))
    token = recs[0]["token"]
    if trusted(MINT_NODE, MINT_WALLET, token) <= 0:
        die("%s holds no confirmed reissuance token of %s (%s...): move it there once (treasury_mint.sh)" % (MINT_WALLET, ticker, token[:12]))
    # The issuance's fee in the asset itself once the mint wallet holds some of it (each mint
    # keeps a little back for that); an issuance creates no output its own fee could come out
    # of, so a first mint pays it in tSEQ and says so.
    lab = labels(MINT_NODE)
    tseq = lab.get("bitcoin") or lab.get("tSEQ")
    keep = min(0.05, units / 100)
    held = trusted(MINT_NODE, MINT_WALLET, aid)
    if held >= units:
        # a mint whose delivery did not go out (a run stopped between the two): deliver it now
        reissue, fee_name = None, None
        print("  %s already holds %s %s: delivering it, nothing minted" % (MINT_WALLET, held, ticker))
    else:
        fee = aid if held > 0.01 else tseq
        if not fee:
            die("%s holds no %s to pay the issuance's fee in, and the node names no tSEQ" % (MINT_WALLET, ticker))
        reissue = rpc(MINT_NODE, "reissueasset", [aid, units, fee], MINT_WALLET)["txid"]
        taken_or_forgotten(reissue, "reissuance of %s %s" % (units, ticker))
        fee_name = ticker if fee == aid else "tSEQ"
    to = rpc(MINT_NODE, "getnewaddress", ["", "bech32"], TREASURY)
    # The delivery's fee comes out of what is delivered, in the asset itself.
    st = rpc(MINT_NODE, "sendtoaddress", {"address": to, "amount": float("%.8f" % (units - keep)), "assetlabel": aid,
                                          "subtractfeefromamount": True}, MINT_WALLET)
    taken_or_forgotten(st, "delivery of %s %s to %s" % (units - keep, ticker, TREASURY))
    rec = {"t": int(time.time()), "asset": ticker, "units": units, "delivered": round(units - keep, 8), "reissue": reissue,
           "delivery": st, "fee_asset": fee_name}
    if once:
        rec["once"] = once
    try:
        with open(MINT_LOG, "a") as f:
            f.write(json.dumps(rec) + "\n")
    except OSError:
        pass
    if reissue:
        print("  minted %s %s in %s (%s, its fee in %s)" % (units, ticker, MINT_WALLET, reissue, fee_name))
    print("  delivered %s %s to %s: %s" % (rec["delivered"], ticker, TREASURY, st))
    # The delivery is waited for in the wallet that sent it: the receiving wallet may not have
    # registered it yet, and answers "Invalid or non-wallet transaction id" until it does.
    t0 = time.time()
    while rpc(MINT_NODE, "gettransaction", [st], MINT_WALLET).get("confirmations", 0) < 1:
        taken_or_forgotten(st, "delivery of %s %s to %s" % (units - keep, ticker, TREASURY))   # dropped from the mempool since
        if time.time() - t0 > wait_minutes * 60:
            die("the delivery of %s %s is not in a block after %d minutes: %s" % (units, ticker, wait_minutes, st))
        time.sleep(5)
    print("  the delivery of %s is in a block" % ticker)
    return reissue, st


def cmd_mint(a):
    """Mint X of asset A into treasury2026: the one mint route every script uses."""
    x = {y["t"]: y for y in assets_of(a.assets)}.get(a.asset)
    if not mintable(a.asset):
        die("%s is never minted here (only %s are)" % (a.asset, ", ".join(sorted(MINTABLE))))
    if not x:
        die("%s is not in %s" % (a.asset, a.assets))
    done = minted_before(a.once)
    if done:
        print("  minted before under %s: %s %s, delivered in %s" % (a.once, done["units"], done["asset"], done["delivery"]))
        return
    mint_into_treasury(a.asset, x["id"], a.units, a.minutes, once=a.once)


def cmd_floors(a):
    """Keep treasury2026 at its floor of each mintable asset: once it holds less than `below` of
    the floor, mint it back up to the floor and `over` more. Floors are in the reference unit (USD
    on the testnet), `TICKER USD` a line."""
    assets = {x["t"]: x for x in assets_of(a.assets)}
    feed = http_json(a.prices)
    id2label = {v: k for k, v in labels(MINT_NODE).items()}
    for line in open(a.floors):
        p = line.split()
        if len(p) < 2 or line.startswith("#"):
            continue
        t, usd = p[0], float(p[1])
        x = assets.get(t)
        if not x or not mintable(t):
            print("  %s: never minted here, no floor kept" % t); continue
        px = price(feed, x["feed"])
        if not px:
            print("  %s: no price in the feed, its floor not checked" % t); continue
        floor_units = usd / px
        have = trusted(MINT_NODE, TREASURY, x["id"], id2label.get(x["id"]))
        if have >= floor_units * a.below:
            print("  %s: the treasury holds %.8f, floor %.8f, enough" % (t, have, floor_units)); continue
        units = floor_units * (1 + a.over) - have
        print("  %s: the treasury holds %.8f, under %d%% of its floor %.8f: minting %.8f" % (t, have, round(a.below * 100), floor_units, units))
        if not a.dry_run:
            mint_into_treasury(t, x["id"], units, a.minutes)


def labels(node):
    try:
        return rpc(node, "dumpassetlabels")
    except RuntimeError:
        return {}


def load_budgets(path):
    """The budgets of the assets no one can mint (the targets file's `budgets`): per asset, the
    supply, the share of it the treasury's consumers may hold together, what treasury2026 keeps
    for itself, and each consumer's allocation, in whole units. {} without the file."""
    if not path:
        return {}
    return {t: b for t, b in json.load(open(path)).get("budgets", {}).items() if isinstance(b, dict) and "allocations" in b}


def budget_check(t, b):
    """The budget of `t` against its supply, in words, and whether it holds: the allocations and
    the treasury's reserve together are at most `share` of the supply."""
    total = sum(b["allocations"].values()) + b.get("treasury_reserve", 0)
    cap = b["supply"] * b["share"]
    return total <= cap, "%s: %s allocated and %s kept by %s, %s of the %s the consumers may hold (%g%% of the supply of %s)" % (
        t, "{:,.0f}".format(sum(b["allocations"].values())), "{:,.0f}".format(b.get("treasury_reserve", 0)), TREASURY,
        "{:,.0f}".format(total), "{:,.0f}".format(cap), 100 * b["share"], "{:,.0f}".format(b["supply"]))


def cmd_budget(a):
    """Prints each budget and refuses (exit 1) one whose allocations and reserve pass its share of
    the supply."""
    ok = True
    for t, b in load_budgets(a.targets).items():
        good, words = budget_check(t, b)
        ok &= good
        print("  %s%s" % ("" if good else "OVER BUDGET: ", words))
        for k, v in sorted(b["allocations"].items(), key=lambda kv: -kv[1]):
            print("    %-22s %s" % (k, "{:,.0f}".format(v)))
    if not ok:
        sys.exit(1)


def cmd_arca_float(a):
    """Each Arca operator's float, per asset it serves: what its wallet can spend on the chain now
    (its info's `fundable`) against its `float_floor` in the targets file (whole units: what holders
    moving coins out of the Ark take, a stake moving a whole faucet coin), in words, and a line
    starting ARCA FLOAT LOW for each asset below it. A served asset with no floor is named."""
    cfg = json.load(open(a.targets))
    ids = {x["id"]: x for x in assets_of(a.assets)}
    low = 0
    for name, dest in cfg.get("consumers", {}).items():
        if dest.get("kind") != "arca" or "float_floor" not in dest:
            continue
        floors = {k: v for k, v in dest["float_floor"].items() if k != "comment"}
        try:
            info = http_json(dest["info"])
        except Exception as e:  # noqa: BLE001
            print("ARCA FLOAT UNKNOWN %s: its info does not answer (%s)" % (name, e)); low += 1; continue
        pool = arca_pool(dest["info"])
        for s in info.get("assets", []):
            x = ids.get(s.get("asset"), {"t": s.get("asset", "?")[:12], "prec": 8})
            t, unit = x["t"], 10 ** x["prec"]
            can = int(s.get("fundable") or 0)
            fronted = int((pool.get(s.get("asset")) or {}).get("in_flight", 0) or 0)
            if t not in floors:
                print("  %s %s: it can spend %s on the chain; no float floor is set for it" % (name, t, fmt_units(can, unit)))
                continue
            floor = int(floors[t] * unit)
            words = "%s %s float: it can spend %s on the chain now, %s its floor of %s (what holders moving coins out of the Ark take%s)" % (
                name, t, fmt_units(can, unit), "above" if can >= floor else "UNDER", fmt_units(floor, unit),
                "; a stake moves a whole faucet coin" if t == "tSEQ" else "")
            if fronted:
                words += "; %s more is fronted in refreshes, back as their batches are reclaimed or expire" % fmt_units(fronted, unit)
            if can >= floor:
                print("  " + words)
            else:
                low += 1
                print("ARCA FLOAT LOW: " + words + ". A move out of the Ark of it waits until reclaims or a refill bring the float back")
    if a.strict and low:
        sys.exit(1)


def fmt_units(atoms, unit):
    v = atoms / unit
    return "{:,.2f}".format(v) if abs(v) >= 100 or atoms == 0 else "{:,.8f}".format(v).rstrip("0").rstrip(".")


def cmd_fund(a):
    """Top each destination up to its target in each asset it needs, from the first allowed
    source wallet that holds enough, the fee paid in the asset sent. A destination names its
    addresses per asset (one coin each) or one address. All the top-ups of one asset from one
    source go out in one sendmany, so a few hundred coins need a few transactions, not a chain
    of unconfirmed sends. Writes the txids."""
    sources = sources_of(a.sources)
    assets = {x["t"]: x for x in assets_of(a.assets)}
    feed = http_json(a.prices)
    lab = {}
    for _, node in sources:
        lab.update(labels(node))
    id2label = {v: k for k, v in lab.items()}
    def held_by(wallet, node, aid):
        b = rpc(node, "getbalances", [], wallet)["mine"]
        key = id2label.get(aid, aid)
        return int(round(float(b["trusted"].get(key, b["trusted"].get(aid, 0))) * NODE_ATOMS))
    budgets = load_budgets(a.budget)
    for t, b in budgets.items():
        good, words = budget_check(t, b)
        if not good:
            die("OVER BUDGET: " + words + ": nothing of it is paid until the targets file's budget is mended")
    reserve_of = {assets[t]["id"]: int(b.get("treasury_reserve", 0) * 10 ** assets[t]["prec"]) for t, b in budgets.items() if t in assets}
    avail = {}
    def available(src, aid):
        k = (src, aid)
        if k not in avail:
            # treasury2026 keeps its reserve of a budgeted asset: only what is above it is paid out
            avail[k] = held_by(src[0], src[1], aid) - (reserve_of.get(aid, 0) if src[0] == TREASURY else 0)
        return avail[k]
    plan = json.load(open(a.plan))
    # What the sources sent that is not in a block yet, by address and asset: a consumer paid at an
    # address counts it as held, so a pass run before the last one's payment confirms pays nothing
    # twice (a scan of the chain's unspent outputs does not see the mempool).
    # Every transaction the wallet has not seen in a block (listsinceblock from the tip), however
    # many it made since: a window of its latest can miss one, which was then paid again.
    in_flight = {}
    for w0, n0 in sources:
        try:
            tip = rpc(n0, "getbestblockhash", [])
            for tx in rpc(n0, "listsinceblock", [tip], w0).get("transactions", []):
                if tx.get("category") == "send" and tx.get("confirmations", 1) == 0 and tx.get("address"):
                    k = (tx["address"], tx.get("asset"))
                    in_flight[k] = in_flight.get(k, 0) + int(round(abs(float(tx["amount"])) * NODE_ATOMS))
        except RuntimeError:
            pass
    def flying(address, aid):
        return in_flight.get((address, aid), 0)
    live = []
    for dest in plan:
        if dest["kind"] == "wallet":
            state = ensure_loaded(dest["node"], dest["name"])
            if state == "absent":
                print("  %s: no such wallet on %s yet (made by its own setup): skipped" % (dest["name"], dest["node"]))
                continue
            if state == "loaded now":
                print("  %s: on %s's disk but not loaded: loaded now, and on every start" % (dest["name"], dest["node"]))
        live.append(dest)
    plan = live
    for dest in plan:
        if dest["kind"] == "arca" and "*" in dest["need"]:
            # every asset the operator serves, from the moment it serves it: the target "*"
            # stands for each one this file knows and the plan names no target of its own
            served = {x.get("asset") for x in http_json(dest["info"]).get("assets", [])}
            every = dest["need"].pop("*")
            for t, x in assets.items():
                if x["id"] in served:
                    dest["need"].setdefault(t, every)
    batches = {}   # (wallet, node, ticker) -> {address: atoms}
    short = []
    # A budgeted asset: each destination's target is at most its allocation, named for it, or a
    # share of the group's (`--budget-group`) by the reference value it asks for; a destination
    # with neither is paid none of it.
    group_usd = {}
    for dest in plan:
        for t, usd in dest["need"].items():
            if t in budgets and dest["name"] not in budgets[t]["allocations"]:
                group_usd[t] = group_usd.get(t, 0) + usd
    def budget_cap(dest, t, usd):
        b = budgets.get(t)
        if not b:
            return None
        al = b["allocations"]
        if dest["name"] in al:
            return al[dest["name"]]
        if a.budget_group and a.budget_group in al and group_usd.get(t):
            return al[a.budget_group] * usd / group_usd[t]
        return 0
    for dest in plan:
        for t, usd in dest["need"].items():
            x = assets.get(t)
            if not x:
                continue
            px = price(feed, x["feed"])
            if not px:
                print("  %s %s: no price in the feed, not funded" % (dest["name"], t)); continue
            target = int(usd / px * 10 ** x["prec"])
            cap = budget_cap(dest, t, usd)
            if cap is not None and target > int(cap * 10 ** x["prec"]):
                if not cap:
                    print("  %s %s: no allocation in the %s budget: none paid" % (dest["name"], t, t)); continue
                target = int(cap * 10 ** x["prec"])
            if dest["kind"] == "arca":
                # an Arca operator's pool: what a round can pay now (its info's `fundable`, what
                # its wallet can spend less what it owes), and what waits at its address
                # (coins at its address count until the operator's wallet takes them as final;
                # an older coin there is in `fundable` already)
                waits = arca_waits(dest["info"])
                if waits:
                    # finality waits on the Bitcoin anchor: a pause, not a fault; what is paid
                    # now would only wait with the rest, and the final coins carry the rounds
                    print("  %s %s: PAUSED, the operator's finality waits on %s; not paid" % (dest["name"], t, waits))
                    continue
                fundable = arca_fundable(dest["info"], x["id"])
                addrs_all = dest.get("address_list") or [dest["address"]]
                young = sum(onchain_at(dest["node"], ad, x["id"], newer_than=dest.get("pending_blocks", 60)) for ad in addrs_all)
                old = sum(onchain_at(dest["node"], ad, x["id"]) for ad in addrs_all) - young
                holds = arca_holdings(dest["info"]).get(x["id"])
                on_way = sum(flying(ad, x["id"]) for ad in addrs_all)
                if holds is not None:
                    # what its wallet holds, final or not: a round's change is out of `fundable`
                    # until final, which is no reason to pay again
                    held = max(fundable + young, holds) + on_way
                else:
                    if fundable < old:
                        # coins paid an hour ago and more are still not the operator's to spend:
                        # its finality has stalled, and paying again would only add to what waits
                        print("  %s %s: OPERATOR FINALITY STALLED: %s atoms at its address are an hour old or more, and it can fund %s; not paid" % (
                            dest["name"], t, old, fundable))
                        short.append([dest["name"], t]); continue
                    held = fundable + young + on_way
            elif dest["kind"] == "ocean":
                held = ocean_balance(a.octl, a.ocean, dest["name"]).get(x["id"], {}).get("total", 0)
            elif dest["kind"] == "leaf":
                # what the maker holds in leaves (read by the script), and what waits on the chain
                # at its address to be boarded
                held = int(dest.get("held", {}).get(t, 0)) + onchain_at(dest["node"], dest["address"], x["id"]) + flying(dest["address"], x["id"])
            elif dest["kind"] == "address":
                # a standalone on-chain address (e.g., interactive volume-taker key)
                held = onchain_at(dest["node"], dest["address"], x["id"]) + flying(dest["address"], x["id"])
            else:
                b = rpc(dest["node"], "getbalances", [], dest["name"])["mine"]
                key = id2label.get(x["id"], x["id"])
                held = int(round((float(b["trusted"].get(key, 0)) + float(b["untrusted_pending"].get(key, 0))) * NODE_ATOMS))
            if dest["kind"] == "arca":
                # the operator's pool flow (its /v1/chain `pool`): what its batches will hand back
                # by reclaim within the hour counts as held, and the target covers what the pool
                # loses an hour, net of what comes back, for `cover_hours`
                flow = arca_pool(dest["info"]).get(x["id"])
                if flow:
                    back = int(flow.get("reclaimable", 0))
                    net = int(flow.get("net_drawn_last_hour", 0))
                    cover = dest.get("cover_hours", COVER_HOURS)
                    print("  %s %s: %s; %s" % (dest["name"], t, arca_flow_words(flow), "it drains %s atoms an hour net, "
                          "%d hours of which the target covers" % (net, cover) if net > 0 else "it holds its level"))
                    held += back
                    if net * cover > target:
                        raised = net * cover
                        if cap is not None:
                            raised = min(raised, int(cap * 10 ** x["prec"]))
                        if raised > target:
                            print("  %s %s: the target is raised from %s to %s atoms, %d hours of what it drains%s" % (
                                dest["name"], t, target, raised, cover, " (its budget's allocation)" if raised < net * cover else ""))
                            target = raised
            if held >= target * dest.get("floor", a.floor):
                print("  %s %s: holds %s of %s atoms, enough" % (dest["name"], t, held, target)); continue
            want = target - held
            src = next((s0 for s0 in sources if available(s0, x["id"]) >= want), None)
            tre = next((s0 for s0 in sources if s0[0] == TREASURY), None)
            if not src and tre and a.mint and mintable(t):
                # The treasury is short of an asset it can mint: mint what this destination
                # needs and `mint_over` of the reference unit more, so the next ones need none.
                have = available(tre, x["id"])
                units = (want - have) / NODE_ATOMS + a.mint_over_usd / px * 10 ** x["prec"] / NODE_ATOMS
                print("  %s %s: %s holds %s atoms of the %s needed: minting" % (dest["name"], t, TREASURY, have, want))
                mint_into_treasury(t, x["id"], units, a.mint_minutes)
                avail[tre, x["id"]] = held_by(tre[0], tre[1], x["id"]) - sum(v for (w0, n0, t0), o in batches.items() if (w0, n0, t0) == (tre[0], tre[1], t) for v in o.values())
                src = tre if available(tre, x["id"]) >= want else None
            if not src:
                best = max(sources, key=lambda s0: available(s0, x["id"]))
                # what a short source can send is what it holds less what it keeps for the send's
                # own fee, paid in the asset sent (a bridged wallet holds nothing else to pay with)
                held_src = available(best, x["id"])
                have = held_src - max(a.keep_atoms, held_src // 50, 10 ** max(0, x["prec"] - 2))
                if t in a.partial and have > 0:
                    src, want = best, min(want, have)
                else:
                    rsv = reserve_of.get(x["id"], 0)
                    print("  %s %s: AWAITING SUPPLY, %s atoms needed, the sources hold %s%s" % (dest["name"], t, want, max(0, available(best, x["id"])),
                          " above %s's reserve of %s" % (TREASURY, rsv) if rsv else ""))
                    short.append([dest["name"], t]); continue
            avail[src, x["id"]] -= want
            if dest["kind"] == "wallet" and not dest.get("address"):
                # a node wallet is paid at an address of its own, drawn once a run
                dest["address"] = rpc(dest["node"], "getnewaddress", ["", "bech32"], dest["name"])
            addrs = (dest.get("addresses") or {}).get(t) or dest.get("address_list") or [dest["address"]]
            per = want // len(addrs)
            if per <= 0:
                addrs, per = addrs[:1], want
            batch = batches.setdefault((src[0], src[1], t), {})
            for k, ad in enumerate(addrs):
                batch[ad] = batch.get(ad, 0) + (per if k < len(addrs) - 1 else want - per * (len(addrs) - 1))
            print("  %s %s: holds %s, %s atoms to come from %s in %d coins" % (dest["name"], t, held, want, src[0], len(addrs)))
    sent = []
    for (wallet, node, t), outs in sorted(batches.items()):
        x = assets[t]
        label = id2label.get(x["id"], x["id"])
        total = sum(outs.values())
        if a.dry_run:
            print("  would send %s atoms of %s from %s in one transaction of %d outputs" % (total, t, wallet, len(outs))); continue
        args = {"dummy": "", "amounts": {ad: float("%.8f" % (v / NODE_ATOMS)) for ad, v in outs.items()},
                "output_assets": {ad: label for ad in outs}, "fee_asset": label}
        fee_t = t
        txid = None
        for attempt in range(6):
            try:
                txid = rpc(node, "sendmany", args, wallet)
                break
            except RuntimeError as e:
                if re.search(r"insufficient funds", str(e), re.I) and t in a.partial and attempt < 3:
                    # a bridged source sends what it has: shrink every output by a quarter and try again
                    outs = {ad: v * 3 // 4 for ad, v in outs.items() if v * 3 // 4 > 0}
                    total = sum(outs.values())
                    args["amounts"] = {ad: float("%.8f" % (v / NODE_ATOMS)) for ad, v in outs.items()}
                    args["output_assets"] = {ad: label for ad in outs}
                    print("  %s from %s: insufficient funds; trying %s atoms" % (t, wallet, total)); continue
                if "not accepted" in str(e) and fee_t == t:
                    # The node takes no fee in the asset sent: pay the fee in an asset it does take
                    # that the source holds, and say which.
                    other = fee_asset_for(node, wallet, exclude=x["id"])
                    if not other:
                        die("sendmany of %s %s from %s: the node takes no fee in %s, and %s holds no asset it does take" % (total, t, wallet, t, wallet))
                    args["fee_asset"], fee_t = other[0], other[1]
                    print("  the node takes no fee in %s: this send pays its fee in %s" % (t, fee_t)); continue
                if attempt == 5 or not re.search(r"chain|mempool|missingorspent|unconf", str(e), re.I):
                    # one asset's send failing stops nothing else: it is reported and skipped
                    print("  NOT SENT: %s atoms of %s from %s: %s%s" % (total, t, wallet, str(e)[:160],
                          " (awaiting backed supply)" if t in a.partial else ""))
                    short.append([wallet, t]); txid = None; break
                print("  send retry (%s)" % str(e)[:80]); time.sleep(30)
        if not txid:
            continue
        sent.append({"asset": t, "atoms": total, "outputs": len(outs), "txid": txid, "source": wallet, "node": node, "fee_asset": fee_t})
        print("  sent %s atoms of %s from %s in %d coins, fee in %s: %s" % (total, t, wallet, len(outs), fee_t, txid))
    json.dump({"sent": sent, "short": short}, open(a.out, "w"), indent=1)
    print("  %d transactions; %d account sides awaiting supply" % (len(sent), len(short)))


def fee_asset_for(node, wallet, exclude=None):
    """(label or id, name) of an asset the node takes fees in that the wallet holds most of, by
    value at the node's own rate; None when there is none."""
    rates = rpc(node, "getfeeexchangerates")
    lab = labels(node)
    id2label = {v: k for k, v in lab.items()}
    held = rpc(node, "getbalances", [], wallet)["mine"]["trusted"]
    best = None
    for aid, rate in rates.items():
        if aid == exclude or not rate:
            continue
        key = id2label.get(aid, aid)
        v = float(held.get(key, held.get(aid, 0))) * float(rate)
        if v > 0 and (best is None or v > best[0]):
            best = (v, key)
    return (best[1], best[1]) if best else None


def ensure_loaded(node, wallet):
    """"loaded", "loaded now" (it was on the node's disk; it is loaded on every start from now
    on), or "absent"."""
    if wallet in rpc(node, "listwallets"):
        return "loaded"
    if wallet not in [w["name"] for w in rpc(node, "listwalletdir").get("wallets", [])]:
        return "absent"
    rpc(node, "loadwallet", {"filename": wallet, "load_on_startup": True}, timeout=300)
    return "loaded now"


def cmd_wallets(a):
    """Every service wallet the targets file lists (`service_wallets`, node -> names) loaded on its
    node, and on every start; a wallet on a node's disk that is not loaded and not listed is named,
    and left alone (a wallet loaded on two nodes at once is the one thing never to do)."""
    cfg = json.load(open(a.targets))
    listed = cfg.get("service_wallets", {})
    for node, names in listed.items():
        try:
            for w in names:
                st = ensure_loaded(node, w)
                if st != "loaded":
                    print("  %s on %s: %s" % (w, node, "loaded now, and on every start" if st == "loaded now" else "not on its disk"))
            loaded = set(rpc(node, "listwallets"))
            idle = [w["name"] for w in rpc(node, "listwalletdir").get("wallets", []) if w["name"] not in loaded and w["name"] not in names]
            if idle:
                print("  %s: on disk, not loaded, not listed (left alone): %s" % (node, ", ".join(sorted(idle))))
        except RuntimeError as e:
            print("  %s: %s" % (node, e))


_CHAIN = {}


def arca_chain(info_url):
    """The operator's /v1/chain, read once a run; {} when it has none."""
    if info_url not in _CHAIN:
        try:
            _CHAIN[info_url] = http_json(info_url.rsplit("/info", 1)[0] + "/chain")
        except Exception:  # noqa: BLE001
            _CHAIN[info_url] = {}
    return _CHAIN[info_url]


def arca_holdings(info_url):
    """asset id -> atoms the operator's wallet holds, final or not ({} from an operator that
    does not report them)."""
    return {k: int(v) for k, v in (arca_chain(info_url).get("holdings") or {}).items()}


# How many hours of an Arca operator's net drain its target covers at least.
COVER_HOURS = 6


def arca_pool(info_url):
    """asset id -> the operator's pool flow (its /v1/chain `pool`: atoms as strings) ({} from an
    operator that does not report it)."""
    return arca_chain(info_url).get("pool") or {}


def arca_flow_words(f):
    """An operator's pool flow for one asset, in words."""
    n = lambda k: int(f.get(k, 0))
    words = "%s atoms in batches until a reclaim or their expiry" % n("locked")
    if n("released"):
        words += " (%s released by their holders, %s of it in lowest nodes whole released, which come back within the hour)" % (
            n("released"), n("reclaimable"))
    if n("transferred"):
        words += ", %s in leaves paid on out of round, back only at their batches' expiry" % n("transferred")
    words += "; the last hour drew %s and brought back %s by reclaims and %s by sweeps" % (
        n("drawn_last_hour"), n("reclaimed_last_hour"), n("swept_last_hour"))
    return words


# MAKERS_FEE_API="" leaves the public mempool out (the tests, on regtest).
TESTNET4_FEE_API = os.environ.get("MAKERS_FEE_API", "https://mempool.space/testnet4/api/v1/fees")


def btc_going_rate(cli, floor=30.0, cap=500.0, api=TESTNET4_FEE_API):
    """The sat/vB a testnet4 payment pays now, and why: the most of a floor, the rate that makes
    the next block of the node's mempool, and the public mempool's going rate (its fastest rate,
    or the median rate of its next projected block when higher); capped. A mempool counts only
    when it holds more than a block: otherwise everything in it makes the next block at any rate,
    and a handful of tiny transactions paying a fortune (testnet4 sees them) would set the rate.
    The node's own estimate is not used, for the same reason: read from mined blocks, those
    transactions make it hundreds of thousands of sat/vB. testnet4 often mines empty blocks while
    its public mempool queues at tens of sat/vB, so the floor is well above the relay minimum
    (the same rule as bitcoin-ark/fee-proxy.py)."""
    def run(*args):
        r = subprocess.run(cli.split() + list(args), capture_output=True, text=True, timeout=120)
        return json.loads(r.stdout) if r.returncode == 0 and r.stdout.strip() else {}
    nb, cum = 0.0, 0
    txs = []
    for e in run("getrawmempool", "true").values():
        f = e.get("fees") or {}
        own = f.get("base", 0) * 1e8 / max(1, e.get("vsize", 1))
        anc = f.get("ancestor", 0) * 1e8 / max(1, e.get("ancestorsize", 1)) if e.get("ancestorsize") else own
        txs.append((min(own, anc), e.get("vsize", 0)))
    for rate, size in sorted(txs, reverse=True):
        cum += size
        if cum >= 950000:
            nb = rate + 1; break
    pub = 0.0
    if api:
        try:
            g = lambda p: json.loads(urllib.request.urlopen(api + p, timeout=10).read())
            blocks = g("/mempool-blocks")   # the median rate of the next projected block: what the queue in front pays
            if blocks and float(blocks[0].get("blockVSize") or 0) >= 950000:
                fr = blocks[0].get("feeRange") or [0]
                pub = max(float(g("/recommended").get("fastestFee") or 0), float(blocks[0].get("medianFee") or 0), float(fr[len(fr) // 2]))
        except Exception:
            pass
    r = max(floor, nb, pub)
    return round(min(r, cap), 1), "the floor %g, the node's mempool next block %.1f, the public mempool %g%s" % (
        floor, nb, pub, "; capped at %g" % cap if r > cap else "")


def btc_inflight(cli, wallet, label, min_conf=3):
    """The live payments from `wallet` to addresses labelled `label` (a bump keeps the address)
    with fewer than `min_conf` confirmations: a replaced one is skipped, its replacement counted;
    a just-confirmed one counts until its receiver has surely read the block. Read by the label:
    the newest transactions of a busy wallet (the cross makers' HTLC locks) push a payment out of
    any window of the wallet's latest, and a payment not seen was paid again. So every transaction
    since the block min_conf - 1 below the tip is read (listsinceblock: those blocks and the
    mempool, however many); listtransactions' own label filter returns only incoming ones.
    [(txid, sats, sat/vB or 0 when not in the mempool, confirmations)]"""
    def call(*args):
        return subprocess.run(cli.split() + list(args), capture_output=True, text=True, timeout=120, check=True).stdout.strip()
    since = call("getblockhash", str(max(0, int(call("getblockcount")) - min_conf + 1)))
    r = json.loads(call("-rpcwallet=" + wallet, "listsinceblock", since))
    out = {}
    for t in r.get("transactions", []):
        if (t.get("category") != "send" or t.get("label") != label or not 0 <= t.get("confirmations", 0) < min_conf
                or t.get("abandoned") or t.get("replaced_by_txid")):
            continue
        sats, conf = out.get(t["txid"], (0, 0))
        out[t["txid"]] = (sats + round(-t["amount"] * 1e8), t.get("confirmations", 0))
    res = []
    for txid, (sats, conf) in out.items():
        rate = 0.0
        if conf == 0:
            m = subprocess.run(cli.split() + ["getmempoolentry", txid], capture_output=True, text=True, timeout=60)
            if m.returncode == 0:
                e = json.loads(m.stdout); rate = e["fees"]["base"] * 1e8 / e["vsize"]
        res.append((txid, sats, round(rate, 1), conf))
    return res


SYNC_ERROR = re.compile(r"sync error|cannot connect|failed to sync|sync failed|chain cannot connect", re.I)


def btc_call(cli, *args, timeout=120):
    r = subprocess.run(cli.split() + list(args), capture_output=True, text=True, timeout=timeout)
    if r.returncode != 0:
        raise RuntimeError((r.stderr or r.stdout).strip()[-300:])
    out = r.stdout.strip()
    try:
        return json.loads(out)
    except ValueError:
        return out


def btc_sent_unspent(cli, wallet, label):
    """What the payments to `label` left unspent: (sats, coins, addresses), read from the node's
    UTXO set at every address the service wallet labelled `label` (each payment labels the address
    it pays). Confirmed coins only (scantxoutset reads the chainstate). A coin the target boarded is
    spent, and counts in its ark balance instead. (None, 0, n) when the scan cannot run now."""
    try:
        addrs = sorted(btc_call(cli, "-rpcwallet=" + wallet, "getaddressesbylabel", label) or {})
    except RuntimeError:
        return 0, 0, []                      # no payment was ever labelled: nothing sent
    if not addrs:
        return 0, 0, []
    for _ in range(3):
        try:
            r = btc_call(cli, "scantxoutset", "start", json.dumps(["addr(%s)" % x for x in addrs]), timeout=300)
            return round(float(r.get("total_amount", 0)) * 1e8), len(r.get("unspents") or []), addrs
        except RuntimeError as e:
            if "already in progress" not in str(e).lower():
                print("  (the UTXO scan of its addresses failed: %s)" % e)
                return None, 0, addrs
            time.sleep(5)
    return None, 0, addrs


def btc_height_at(cli, when):
    """The lowest height whose block time is at or after `when` (unix seconds), by bisection
    over the headers: testnet4's pace is too uneven to count back a fixed number of blocks."""
    lo, hi = 0, int(btc_call(cli, "getblockcount"))
    while lo < hi:
        mid = (lo + hi) // 2
        t = btc_call(cli, "getblockheader", btc_call(cli, "getblockhash", str(mid)))["time"]
        if t < when:
            lo = mid + 1
        else:
            hi = mid
    return lo


def btc_paid_since(cli, wallet, label, since_unix):
    """Sats the service wallet paid to addresses labelled `label` since `since_unix`, in the
    mempool or in blocks: what counts against a target's daily cap. A replaced payment counts
    once, by its replacement; an abandoned one not at all."""
    h = btc_height_at(cli, since_unix - 7200)       # block times may run two hours early
    since = btc_call(cli, "getblockhash", str(max(0, h - 1)))
    r = btc_call(cli, "-rpcwallet=" + wallet, "listsinceblock", since)
    total = 0
    for t in r.get("transactions", []):
        if (t.get("category") == "send" and t.get("label") == label and not t.get("abandoned")
                and not t.get("replaced_by_txid") and int(t.get("time", 0)) >= since_unix
                and t.get("confirmations", 0) >= 0):
            total += round(-t["amount"] * 1e8)
    return total


def cmd_bark_refill(a):
    """A wallet's Bitcoin ark side (an `arca` wallet's `bitcoin`, run by Bark) kept at its target:
    coins confirmed in its on-chain wallet are boarded into the ark; below `floor` of its target
    (ark and on-chain together) it is paid on-chain from the testnet4 service wallet, at most
    `max_sats` a pass and `max_sats_day` in any 24 hours. BTC cannot be minted: this moves only
    what the service wallet holds.

    What the target's own wallet says is not trusted alone: a Bark wallet that has stopped
    following testnet4 reads 0 while its coins sit on the chain (arca#440), and a refill that
    believed it paid 5,000,000 sats on every pass (sequentia-testnet-ops#212). So:
      - the coins the service wallet already sent to the target's addresses and the target has
        not spent are read from the node's UTXO set, and count as held;
      - a target that reads less on chain than those coins, or whose Bark reports a sync error,
        is not following the chain: nothing is paid, and the pass says so (`CANNOT SYNC`);
      - what was paid to it in the last 24 hours counts against `max_sats_day`."""
    if re.search(r"reserve|sbtc|bridge|treasury", a.btc_wallet, re.I):
        die("%s backs something else: name a service liquidity wallet" % a.btc_wallet)
    env = dict(os.environ, ARCA_BARK_EXEC=a.bark)
    def arca(*args, logs=None):
        r = subprocess.run([a.arca, "--datadir", a.datadir, "bitcoin"] + list(args), capture_output=True, text=True, timeout=600, env=env)
        if logs is not None:
            logs.append(r.stderr or "")
        if r.returncode != 0:
            raise RuntimeError((r.stderr or r.stdout).strip()[-300:])
        out = r.stdout.strip()
        try:
            return json.loads(out)
        except ValueError:
            return out
    # `arca bitcoin …` is Bark as given: `balance` prints the ark side flat ({"spendable_sat",
    # "pending_board_sat", …}) and `onchain balance` the on-chain side ({"total_sat",
    # "confirmed_sat", …}). (`arca balance` nests both under "bitcoin" as {"wallet", "ark",
    # "onchain"}; that shape is read too.) No Bitcoin side yet: Bark finds no wallet and fails.
    # Read without --quiet: Bark logs a failed sync (`Onchain sync error: …`) and still prints a
    # balance, the stale one.
    logs = []
    try:
        b = arca("balance", logs=logs)
    except RuntimeError as e:
        if SYNC_ERROR.search(str(e)):
            print("  %s: CANNOT SYNC: its wallet does not follow the chain (%s); nothing paid" % (a.name, str(e)[-200:])); return
        print("  %s: no Bitcoin ark wallet yet (made by its owner script): %s" % (a.name, e)); return
    if not isinstance(b, dict):
        print("  %s: Bark's balance is not JSON: %s" % (a.name, str(b)[:120])); return
    if "ark" in b or "onchain" in b:
        ark_b, oc = b.get("ark") or {}, b.get("onchain") or {}
    else:
        ark_b = b
        try:
            oc = arca("onchain", "balance", logs=logs)
        except RuntimeError as e:
            print("  %s: Bark's on-chain balance does not read: %s" % (a.name, e)); return
        oc = oc if isinstance(oc, dict) else {}
    said = [ln.strip() for ln in "\n".join(logs).splitlines() if SYNC_ERROR.search(ln)]
    if said:
        print("  %s: CANNOT SYNC: its wallet says %s; nothing paid" % (a.name, said[-1][-200:])); return
    ark = sum(v for k, v in ark_b.items() if k.endswith("_sat") and isinstance(v, int))
    onchain = int(oc.get("total_sat") or 0)
    tag = "bark-refill " + a.name
    sent, coins, addrs = btc_sent_unspent(a.btc_cli, a.btc_wallet, tag)
    if sent is None:
        print("  %s: the coins already sent to its %d address(es) cannot be read now; nothing paid" % (a.name, len(addrs))); return
    if sent > onchain:
        print("  %s: CANNOT SYNC: %d sats in %d coin(s) paid from %s sit unspent at its addresses, and its wallet reads %d on chain: it is not following the chain; nothing paid until it does" % (
            a.name, sent, coins, a.btc_wallet, onchain)); return
    total = ark + onchain
    confirmed = int(oc.get("confirmed_sat", oc.get("trusted_spendable_sat", 0)) or 0)
    if confirmed >= a.min_board_sats:
        n = confirmed - a.fee_reserve_sats
        try:
            arca("board", "%d sats" % n)
            print("  %s: boarded %d sats into the Bitcoin ark" % (a.name, n))
        except RuntimeError as e:
            print("  %s: board of %d sats refused: %s" % (a.name, n, e))
        return
    w = btc_inflight(a.btc_cli, a.btc_wallet, tag)
    if w:
        going, why = btc_going_rate(a.btc_cli, floor=a.fee_floor)
        for txid, sats, rate, conf in w:
            if conf:
                print("  %s: %d sats from %s confirmed %d block(s) ago (%s…): nothing more paid until its wallet has read them" % (a.name, sats, a.btc_wallet, conf, txid[:16]))
            elif 0 < rate < going - 0.5:
                r = subprocess.run(a.btc_cli.split() + ["-rpcwallet=" + a.btc_wallet, "-named", "bumpfee", "txid=" + txid,
                                   "fee_rate=%s" % going], capture_output=True, text=True, timeout=120)
                if r.returncode == 0:
                    print("  %s: its payment %s… bumped from %s to %s sat/vB (%s): now %s" % (a.name, txid[:16], rate, going, why, json.loads(r.stdout)["txid"]))
                else:
                    print("  %s: its payment %s… at %s sat/vB could not be bumped: %s" % (a.name, txid[:16], rate, (r.stderr or r.stdout).strip()[-200:]))
            else:
                print("  %s: %d sats on their way from %s (%s…, %s sat/vB; the going rate %s): nothing more paid" % (a.name, sats, a.btc_wallet, txid[:16], rate, going))
        return
    if total >= a.target_sats * a.floor:
        print("  %s: holds %d of %d sats, enough" % (a.name, total, a.target_sats)); return
    day = a.max_sats_day if a.max_sats_day is not None else a.target_sats
    try:
        paid = btc_paid_since(a.btc_cli, a.btc_wallet, tag, int(time.time()) - 86400)
    except RuntimeError as e:
        print("  %s: what it was paid in the last day cannot be read (%s); nothing paid" % (a.name, e)); return
    want = min(a.target_sats - total, a.max_sats, day - paid)
    if want <= 0:
        print("  %s: DAILY CAP: holds %d of %d sats, and was paid %d sats in the last 24 hours, its cap of %d; nothing more until that window moves" % (
            a.name, total, a.target_sats, paid, day)); return
    addr = arca("onchain", "address")
    addr = addr.get("address") if isinstance(addr, dict) else str(addr).strip().strip('"')
    going, why = btc_going_rate(a.btc_cli, floor=a.fee_floor)
    # labelled, so a later pass knows it (a bump keeps the address); confirmed coins only, so it
    # never spends another payment's unconfirmed change and can always be bumped
    subprocess.run(a.btc_cli.split() + ["-rpcwallet=" + a.btc_wallet, "setlabel", addr, tag], capture_output=True, text=True, timeout=60)
    r = subprocess.run(a.btc_cli.split() + ["-rpcwallet=" + a.btc_wallet, "-named", "send", "outputs=" + json.dumps({addr: float("%.8f" % (want / 1e8))}),
                       "options=" + json.dumps({"fee_rate": going, "replaceable": True, "minconf": 1})],
                       capture_output=True, text=True, timeout=120)
    if r.returncode == 0:
        r.stdout = json.loads(r.stdout)["txid"]
    if r.returncode != 0:
        print("  %s: %s could not pay %d sats: %s" % (a.name, a.btc_wallet, want, (r.stderr or r.stdout).strip()[-200:])); return
    print("  %s: holds %d of %d sats (%d in the ark, %d on chain): %d sats from %s to its on-chain address %s at %s sat/vB (%s; boarded once confirmed; %d of its %d a day paid before): %s" % (
        a.name, total, a.target_sats, ark, onchain, want, a.btc_wallet, addr, going, why, paid, day, r.stdout))


def arca_waits(info_url):
    """What the operator's finality waits on when it is the Bitcoin anchor (its /v1/chain), in
    words; None when it waits on nothing of the kind, or the operator does not say."""
    c = arca_chain(info_url)
    if c.get("waiting_on") in ("anchor", "anchor_status"):
        return "the Bitcoin anchor (at Bitcoin height %s for %d min, %s rounds waiting)" % (
            c.get("anchor_height"), int(c.get("anchor_unchanged_seconds", 0)) // 60, c.get("rounds_waiting_count"))
    return None


def arca_fundable(info_url, aid):
    for x in http_json(info_url).get("assets", []):
        if x.get("asset") == aid:
            return int(x.get("fundable") or 0)
    die("the operator at %s does not serve %s" % (info_url, aid))


def cmd_plan_targets(a):
    """Funding plans from the targets file (makers/liquidity-targets.json): one plan a consumer,
    each asset its target in the reference unit; `floor` (a share of the target) is when it is
    refilled, and a refill brings it back to the target."""
    cfg = json.load(open(a.targets))
    only = set(x for x in a.only.split(",") if x)
    for f in os.listdir(a.out_dir):
        if f.startswith("target-") and f.endswith(".json"):
            os.remove(os.path.join(a.out_dir, f))
    for name, c in cfg.get("consumers", {}).items():
        if only and name not in only:
            continue
        dest = {k: v for k, v in c.items() if k not in ("comment", "need")}
        dest.setdefault("floor", cfg.get("floor", 0.5))
        dest["name"] = c.get("wallet", name) if c["kind"] == "wallet" else name
        dest["need"] = c["need"]
        addr_file = c.get("address_file")
        if addr_file:
            try:
                lines = [l.strip() for l in open(addr_file) if l.strip()]
                # several addresses: a payment goes out in that many coins, so the first round
                # after it need not spend it all (the operator splits its change into shares of
                # the pool as well)
                dest["address"], dest["address_list"] = lines[0], lines
            except (OSError, IndexError):
                print("  %s: no address at %s yet, not planned" % (name, addr_file)); continue
        out = os.path.join(a.out_dir, "target-%s.json" % name)
        json.dump([dest], open(out, "w"), indent=1)
        print("  %s: %s, floor %s" % (name, " ".join("%s $%s" % kv for kv in c["need"].items()), c.get("floor", cfg.get("floor", 0.5))))


_SCANS = {}


def onchain_at(node, address, aid, newer_than=None):
    # one scan of the chain's unspent outputs per address a run: a scan reads the whole set
    if (node, address) not in _SCANS:
        for attempt in range(12):
            try:
                res = rpc(node, "scantxoutset", ["start", ["addr(%s)" % address]], timeout=300)
                if not isinstance(res, dict) or res.get("success") is not True or not isinstance(res.get("unspents"), list):
                    raise RuntimeError("scantxoutset incomplete or aborted for %s" % address)
                import math
                for u in res["unspents"]:
                    if not isinstance(u, dict):
                        raise RuntimeError("scantxoutset returned non-object unspent entry for %s" % address)
                    # Opt-in confidential outputs expose assetcommitment/amountcommitment instead of
                    # explicit asset/amount; skip them rather than letting confidential dust DoS scans.
                    if "assetcommitment" in u or "amountcommitment" in u:
                        continue
                    u_asset = u.get("asset")
                    u_amt = u.get("amount")
                    if not isinstance(u_asset, str) or not re.fullmatch(r"[0-9a-f]{64}", u_asset.lower()):
                        raise RuntimeError("scantxoutset returned unspent with malformed asset %r for %s" % (u_asset, address))
                    if isinstance(u_amt, bool) or not isinstance(u_amt, (int, float)) or not math.isfinite(u_amt) or u_amt < 0:
                        raise RuntimeError("scantxoutset returned unspent with malformed amount %r for %s" % (u_amt, address))
                _SCANS[(node, address)] = res
                break
            except RuntimeError as e:
                if "Scan already in progress" in str(e) and attempt < 11:
                    time.sleep(5)
                    continue
                raise
    r = _SCANS[(node, address)]
    tip = r.get("height", 0)
    return sum(int(round(float(u["amount"]) * NODE_ATOMS)) for u in r.get("unspents", [])
               if "asset" in u and "amount" in u
               and str(u.get("asset", "")).lower() == str(aid).lower()
               and (newer_than is None or tip - u.get("height", 0) < newer_than))


def cmd_leafcfg(a):
    """A leaf maker's configuration: the existing one (its wallet, phrase, store, operator,
    listen) with every pair of the assets, priced from the feed, quoted on a ladder whose first
    level is `first_usd` of the asset given (`first_usd_small` for the small-supply assets), and
    per-asset coin sizes. --btc puts the pairs against BTC on the maker's BTC desk instead."""
    cfg = json.load(open(a.config))
    feed = http_json(a.prices)
    assets = assets_of(a.assets)
    small = set(x for x in a.small.split(",") if x)
    sup = set(x for x in getattr(a, "supervised", "USDC.e,EURC.e").split(",") if x) | small
    first_ov = {k.strip(): float(v) for item in getattr(a, "first_usd_per_asset", "").split(",") if "=" in item for k, v in [item.split("=", 1)]}
    coin_ov = {k.strip(): float(v) for item in getattr(a, "coin_usd_per_asset", "").split(",") if "=" in item for k, v in [item.split("=", 1)]}
    pa = {x["id"]: {"ticker": x["feed"], "precision": x["prec"]} for x in assets}
    def atoms(x, usd):
        px = price(feed, x["feed"])
        return str(max(1, int(usd / px * 10 ** x["prec"]))) if px else None
    def first_of(x):
        return atoms(x, first_ov.get(x["t"], a.first_usd_small if x["t"] in small else a.first_usd))
    ladder = {"levels": a.levels, "step_bps": a.step_bps, "growth": a.growth}
    pairs = []
    if a.btc:
        pa["BTC"] = {"ticker": "tBTC", "precision": 8}
        btcp = price(feed, "tBTC")
        for x in assets:
            if x["t"] in sup or not first_of(x):
                continue
            pairs.append({"give": "BTC", "want": x["id"], "price": True, "min_give": "10000",
                          "ladder": dict(ladder, first=str(int(a.btc_first_sats)))})
            pairs.append({"give": x["id"], "want": "BTC", "price": True, "min_give": atoms(x, 2) or "1",
                          "ladder": dict(ladder, first=atoms(x, a.btc_asset_first_usd))})
        cfg["pairs"] = []
        cfg.setdefault("btc", {})["pairs"] = pairs
    else:
        for x in assets:
            for y in assets:
                if x is y or not first_of(x) or not price(feed, y["feed"]):
                    continue
                pairs.append({"give": x["id"], "want": y["id"], "price": True,
                              "min_give": atoms(x, 0.05 if x["t"] in small else 1),
                              "ladder": dict(ladder, first=first_of(x))})
        cfg["pairs"] = pairs
        if a.rest_relay:
            # orders resting in the tree, a ladder a directed pair (not the supervised assets,
            # which do not rest), listed on the on-chain book's relay
            cfg["rest"] = {"relay": a.rest_relay, "days": 7, "reprice_bps": 300, "refill_pct": 25, "interval_seconds": 60,
                           "max_new_per_pass": 6,
                           "pairs": [{"give": x["id"], "want": y["id"], "price": True,
                                      "ladder": {"levels": a.levels, "step_bps": a.step_bps, "growth": a.rest_growth, "first": atoms(x, a.rest_first_usd)}}
                                     for x in assets for y in assets
                                     if x is not y and x["t"] not in sup and y["t"] not in sup and first_of(x) and price(feed, y["feed"])]}
    cfg["prices"] = {"url": a.feed_url, "spread_bps": a.spread_bps, "assets": pa}
    cfg["coin_size"] = {x["id"]: atoms(x, coin_ov.get(x["t"], a.coin_usd_small if x["t"] in small else a.coin_usd)) for x in assets if price(feed, x["feed"])}
    cfg["board_keep"] = {x["id"]: atoms(x, 0.05 if x["t"] in small else 2) for x in assets if price(feed, x["feed"])}
    cfg["fee_margin"] = {x["id"]: atoms(x, 0.02 if x["t"] in small else 0.2) for x in assets if price(feed, x["feed"])}
    json.dump(cfg, open(a.out, "w"), indent=2)
    print("  %d pairs%s, ladder of %d levels from $%s (small-supply assets $%s), %s bps a level%s" % (
        len(pairs), " on the BTC desk" if a.btc else "", a.levels, a.first_usd, a.first_usd_small, a.step_bps,
        ("; %d pairs resting %d orders each in the tree, from $%s" % (len(cfg["rest"]["pairs"]), a.levels, a.rest_first_usd)) if cfg.get("rest") else ""))


def cmd_plan_leaf(a):
    """A leaf maker's funding plan: `usd` of each asset it gives (`usd_small` for the
    small-supply ones, or explicit `usd_per_asset` overrides), counting what it holds in leaves
    and what waits at its address."""
    held = json.load(open(a.held)) if a.held else {}
    small = set(x for x in a.small.split(",") if x)
    overrides = {}
    for item in getattr(a, "usd_per_asset", "").split(","):
        if "=" in item:
            k, v = item.split("=", 1)
            overrides[k.strip()] = float(v)
    plan = [{"name": a.name, "kind": "leaf", "node": a.node, "address": a.address, "held": held,
             "need": {x["t"]: overrides.get(x["t"], a.usd_small if x["t"] in small else a.usd)
                      for x in assets_of(a.assets) if x["t"] not in a.skip.split(",")}}]
    json.dump(plan, open(a.out, "w"), indent=1)


def cmd_quotes(a):
    """Wait until a leaf maker quotes every pair it is configured for at `min` levels; print one
    line a pair."""
    cfg = json.load(open(a.config))
    want = [(p["give"], p["want"]) for p in (cfg.get("pairs") or []) + ((cfg.get("btc") or {}).get("pairs") or [])]
    names = {x["id"]: x["t"] for x in assets_of(a.assets)}; names["BTC"] = "BTC"
    t0 = time.time()
    while True:
        try:
            q = http_json(a.url + "/v1/quotes", timeout=60).get("quotes") or []
        except Exception:  # noqa: BLE001
            q = []
        n = {}
        for x in q:
            n[(x["give_asset"], x["want_asset"])] = n.get((x["give_asset"], x["want_asset"]), 0) + 1
        full = sum(1 for k in want if n.get(k, 0) >= a.min)
        if full == len(want) or time.time() - t0 > a.minutes * 60:
            break
        time.sleep(30)
    by = {}
    for g, w in want:
        by.setdefault(names.get(g, g[:8]), []).append("%s:%d" % (names.get(w, w[:8]), n.get((g, w), 0)))
    for g, v in sorted(by.items()):
        print("  gives %s: %s" % (g, " ".join(v)))
    print("  %d of %d pairs quoted at %d levels or more" % (full, len(want), a.min))


def cmd_plan_covseed(a):
    """The covenant seeder's funding plan, read from the seeder itself: each asset it sells
    needs its ladder (the sum of its LEVELS, in the reference unit) once for every other asset
    it is paired with, times `margin`, and the Sequence token for the fundings' fees besides."""
    src = open(a.seeder).read()
    # the levels before COVSEED_SCALE (BASE_LEVELS), times the scale the seeder runs at
    named = "const BASE_LEVELS" if "const BASE_LEVELS" in src else "const LEVELS"
    body = src[src.index(named):]
    body = body[:body.index("};")]
    m = re.search(r"COVSEED_SCALE \|\| (\d+(?:\.\d+)?)", src)
    scale = float(os.environ.get("COVSEED_SCALE") or (m.group(1) if m else 1)) if named == "const BASE_LEVELS" else 1.0
    small = re.search(r"const SMALL = Array.from\(\{ length: (\d+) \}, \(_, k\) => \+\(([\d.]+) \* Math.pow\(([\d.]+), k\)\)", src)
    sums = {}
    for m in re.finditer(r'"?([A-Za-z.]+)"?\s*:\s*\[([\d.,\s]+)\]', body):
        sums[m.group(1)] = sum(float(x) for x in m.group(2).split(",") if x.strip()) * scale
    if small:
        n, v0, g = int(small.group(1)), float(small.group(2)), float(small.group(3))
        base_small = sum(v0 * g ** i for i in range(n))
        um = re.search(r"COVSEED_USDCE_SCALE \|\| (\d+(?:\.\d+)?)", src)
        usdce_scale = float(os.environ.get("COVSEED_USDCE_SCALE") or (um.group(1) if um else 1.0))
        for k in re.findall(r'"([A-Za-z.]+)"\s*:\s*SMALL', src):
            sums[k] = base_small * (usdce_scale if k == "USDC.e" and "USDCE_SCALE" in src else 1.0)
    tick = {"SEQ": "tSEQ"}
    assets = [x["t"] for x in assets_of(a.assets)]
    need = {}
    for sym, total in sums.items():
        t = tick.get(sym, sym)
        if t in assets:
            need[t] = round(total * (len(assets) - 1) * a.margin, 2)
    need["tSEQ"] = need.get("tSEQ", 0) + a.fee_usd
    plan = [{"name": a.wallet, "kind": "wallet", "node": a.node, "address": a.address, "need": need}]
    json.dump(plan, open(a.out, "w"), indent=1)
    print("  %s needs, in the reference unit: %s" % (a.wallet, ", ".join("%s %s" % (k, v) for k, v in sorted(need.items()))))


def cmd_plan_sc(a):
    """The interactive fleet's funding plan: each pair's account, 1.5 times its ladder of each side.
    A pair's level 0 is the smaller of its two assets' level-0 sizes (the fleet's fifth column,
    else `usd` / 26, the sum of ten levels growing 1.2)."""
    accts = json.load(open(a.accounts))
    lvl0 = {}
    for line in open(a.assets):
        p = line.split()
        if len(p) >= 4 and not line.startswith("#"):
            lvl0[p[0]] = float(p[4]) if len(p) >= 5 else a.usd / 26 / 1.5
    ladder = sum(1.2 ** k for k in range(10))
    plan = []
    for k, v in sorted(accts.items()):
        usd = 1.5 * ladder * min(lvl0.get(v["base"], 100), lvl0.get(v["quote"], 100))
        plan.append({"name": k, "kind": "ocean", "need": {v["base"]: usd, v["quote"]: usd},
                     "addresses": {v["base"]: v["base_addresses"], v["quote"]: v["quote_addresses"]}})
    json.dump(plan, open(a.out, "w"), indent=1)
    print("  %d accounts, %s of each side" % (len(plan), a.usd))


def cmd_waitconf(a):
    sent = json.load(open(a.sent))["sent"]
    txids = sorted({s["txid"] for s in sent})
    t0 = time.time()
    while True:
        left = []
        for t in txids:
            s0 = next(x for x in sent if x["txid"] == t)
            try:
                c = rpc(s0["node"], "gettransaction", [t], s0["source"]).get("confirmations", 0)
            except RuntimeError:
                c = 0
            if c < 1:
                left.append(t)
        if not left:
            print("  every send (%d) has a confirmation" % len(txids)); return
        if time.time() - t0 > a.minutes * 60:
            die("%d sends still unconfirmed after %d min: %s" % (len(left), a.minutes, " ".join(x[:12] for x in left[:5])))
        time.sleep(20)


def cmd_oceancheck(a):
    """Every account's Ocean view: what it holds, confirmed, of each asset the plan funded."""
    plan = json.load(open(a.plan))
    assets = {x["t"]: x for x in assets_of(a.assets)}
    bad = 0
    t0 = time.time()
    while True:
        bad, lines = 0, []
        for dest in plan:
            if dest["kind"] != "ocean":
                continue
            b = ocean_balance(a.octl, a.ocean, dest["name"])
            parts = []
            for t in dest["need"]:
                x = assets.get(t)
                if not x:
                    continue
                v = b.get(x["id"], {})
                parts.append("%s %s/%s" % (t, v.get("confirmed", 0), v.get("total", 0)))
                if v.get("confirmed", 0) <= 0 and t not in a.awaiting:
                    bad += 1
            lines.append("  %s: %s (confirmed/total atoms)" % (dest["name"], ", ".join(parts)))
        if not bad or time.time() - t0 > a.minutes * 60:
            break
        time.sleep(20)
    print("\n".join(lines))
    if bad:
        die("%d account sides show nothing confirmed in Ocean" % bad)


def cmd_books(a):
    """Wait until every pair's book on the relay shows at least `min` offers each way."""
    assets = assets_of(a.assets)
    t0 = time.time()
    while True:
        rows, short = [], 0
        for i in range(len(assets)):
            for j in range(i + 1, len(assets)):
                b, q = assets[i], assets[j]
                if b["t"] in a.awaiting or q["t"] in a.awaiting:
                    continue
                try:
                    book = http_json("%s/v1/market/%s/%s/orderbook" % (a.relay, b["id"], q["id"]))
                except Exception as e:  # noqa: BLE001
                    book = {"offers": []}
                o = [x for x in book.get("offers") or [] if not any(k.endswith("covenant") or k == "resting_leaf" for k in x)]
                s = sum(1 for x in o if x.get("trade_dir") == "TRADE_DIR_SELL")
                bu = sum(1 for x in o if x.get("trade_dir") == "TRADE_DIR_BUY")
                rows.append("  %s/%s: %d asks, %d bids (interactive)" % (b["t"], q["t"], s, bu))
                if s < a.min or bu < a.min:
                    short += 1
        if not short or time.time() - t0 > a.minutes * 60:
            break
        time.sleep(20)
    print("\n".join(rows))
    print("  %d of %d pairs short of %d offers a side" % (short, len(rows), a.min))
    if short and a.strict:
        die("%d pairs short" % short)


def recycle_bridged_thresholds(ticker, consumer_need, target_override=None, floor_override=None, min_split_override=None):
    """Resolve per-ticker (target_units, floor_units, min_split_units) for recycle-bridged.
    When CLI overrides are omitted and volume-taker-interactive.need[ticker] is present in
    liquidity-targets.json, scale target/floor/min_split from it so scaled assets (e.g. USDC.e)
    are recycled promptly instead of falling back to the legacy 3.0 / 1.8 / 0.35 defaults."""
    import math

    need_val = consumer_need.get(ticker) if isinstance(consumer_need, dict) else None
    if need_val is not None:
        if isinstance(need_val, bool) or not isinstance(need_val, (int, float)):
            raise ValueError("invalid volume-taker-interactive.need[%s]: %r" % (ticker, need_val))
        try:
            need_f = float(need_val)
        except OverflowError:
            raise ValueError("invalid volume-taker-interactive.need[%s]: %r" % (ticker, need_val))
        if not math.isfinite(need_f) or need_f <= 0:
            raise ValueError("invalid volume-taker-interactive.need[%s]: %r" % (ticker, need_val))
        default_target = need_f
        default_floor = default_target * 0.5
        default_min_split = max(0.35, min(15.0, default_target * 0.01))
    else:
        default_target = 3.0
        default_floor = 1.8
        default_min_split = 0.35

    target = float(default_target if target_override is None else target_override)
    if floor_override is None and target_override is not None:
        floor = target * 0.5
    else:
        floor = float(default_floor if floor_override is None else floor_override)
    min_split = float(default_min_split if min_split_override is None else min_split_override)
    if not math.isfinite(target) or target < 1e-6:
        raise ValueError("invalid target_units for %s: %r" % (ticker, target))
    if not math.isfinite(floor) or floor < 0.0:
        raise ValueError("invalid floor_units for %s: %r" % (ticker, floor))
    if not math.isfinite(min_split) or min_split < 1e-6:
        raise ValueError("invalid min_split_units for %s: %r" % (ticker, min_split))
    if floor > target:
        raise ValueError("floor_units (%s) exceeds target_units (%s) for %s" % (floor, target, ticker))
    for label, val in (("target_units", target), ("floor_units", floor), ("min_split_units", min_split)):
        if not math.isfinite(val * 1_000_000):
            raise ValueError("scaled %s overflows for %s: %r" % (label, ticker, val))
    return target, floor, min_split


def recycle_bridged_plan(held_addr_atoms, wallet_confirmed_atoms, target_atoms, floor_atoms, reserve_atoms, splits=4, min_split_atoms=200000):
    """Compute how many atoms to recycle from the taker RPC wallet to its interactive address,
    and split them into independent outputs so consecutive lifts do not exhaust mempool chains.
    Returns a list of per-output atom amounts (empty when no recycle is needed, surplus is below
    the dust floor min_split_atoms, or reserve would be breached)."""
    for name, val in (
        ("held_addr_atoms", held_addr_atoms),
        ("wallet_confirmed_atoms", wallet_confirmed_atoms),
        ("target_atoms", target_atoms),
        ("floor_atoms", floor_atoms),
        ("reserve_atoms", reserve_atoms),
    ):
        if not isinstance(val, int) or val < 0:
            raise ValueError("%s must be a non-negative integer, got %r" % (name, val))
    if not isinstance(splits, int) or splits < 1:
        raise ValueError("splits must be an integer >= 1, got %r" % (splits,))
    if not isinstance(min_split_atoms, int) or min_split_atoms < 1:
        raise ValueError("min_split_atoms must be an integer >= 1, got %r" % (min_split_atoms,))
    if floor_atoms > target_atoms:
        raise ValueError("floor_atoms (%d) exceeds target_atoms (%d)" % (floor_atoms, target_atoms))
    if held_addr_atoms >= floor_atoms:
        return []
    need = target_atoms - held_addr_atoms
    surplus = wallet_confirmed_atoms - reserve_atoms
    move = min(need, surplus)
    if move < min_split_atoms:
        return []
    n = max(1, min(splits, move // min_split_atoms))
    if n <= 1:
        return [move]
    per = move // n
    rem = move - per * n
    return [per + (1 if i < rem else 0) for i in range(n)]


def _is_not_in_mempool_err(err):
    s = str(err).lower()
    return "transaction not in mempool" in s or "not in mempool" in s


def _partition_disjoint_bundles(surplus_utxos, move_atoms, splits, min_split_atoms):
    """Partition confirmed `surplus_utxos` into up to `splits` disjoint confirmed input bundles
    totaling at most `move_atoms`, each bundle covering at least `min_split_atoms` of its own
    confirmed inputs (so every broadcast tx is 100% independent with zero ancestor chaining and
    never spends unconfirmed change). Returns [(utxo_list, send_atoms), ...]."""
    if move_atoms < min_split_atoms or not surplus_utxos:
        return []
    # Sort smallest first so small covenant receipts pack neatly into independent bundles.
    pool = sorted(
        [(int(round(float(u["amount"]) * NODE_ATOMS)), u) for u in surplus_utxos],
        key=lambda x: x[0],
    )
    n_target = max(1, min(int(splits), move_atoms // max(1, int(min_split_atoms))))
    per_goal = max(min_split_atoms, move_atoms // n_target)
    bundles = []
    remaining = move_atoms
    idx = 0
    while idx < len(pool) and remaining >= min_split_atoms and len(bundles) < n_target:
        goal = remaining if len(bundles) == n_target - 1 else min(per_goal, remaining)
        cur_utxos = []
        cur_sum = 0
        while idx < len(pool) and cur_sum < goal:
            amt, u = pool[idx]
            cur_utxos.append(u)
            cur_sum += amt
            idx += 1
        if cur_sum < min_split_atoms:
            # Remaining coins cannot reach min_split_atoms on their own; fold into last bundle if helpful.
            break
        send_amt = min(remaining, cur_sum)
        bundles.append((cur_utxos, send_amt))
        remaining -= send_amt
    return bundles


def _select_confirmed_reserve_utxos(utxos, reserve_atoms):
    """Select a subset of confirmed spendable UTXOs covering `reserve_atoms` with minimal excess
    so they are excluded from surplus bundles, preserving a true confirmed reserve for covfill
    while leaving maximum confirmed surplus free.
    Returns (reserve_utxos, surplus_utxos, remaining_confirmed_atoms)."""
    entries = [(int(round(float(u["amount"]) * NODE_ATOMS)), u) for u in utxos]
    total_atoms = sum(amt for amt, _ in entries)
    if reserve_atoms <= 0:
        return [], list(utxos), total_atoms
    if total_atoms < reserve_atoms:
        return [], [], 0
    # Candidate A: smallest single coin >= reserve_atoms (locks 1 coin, minimal overshoot).
    singles = [(amt, [u]) for amt, u in entries if amt >= reserve_atoms]
    best = min(singles, key=lambda x: x[0]) if singles else None

    # Candidate B: iterative minimum-excess subset search over coins < reserve_atoms (zero
    # recursion so even thousands of small UTXOs never hit RecursionError, with bounded nodes).
    smalls = sorted([(amt, u) for amt, u in entries if amt < reserve_atoms], key=lambda x: x[0], reverse=True)
    if sum(amt for amt, _ in smalls) >= reserve_atoms:
        # Also seed best with a fast greedy-smallest trimmed subset so even large N has a tight bound.
        g_atoms, g_pairs = 0, []
        for amt, u in reversed(smalls):
            g_atoms += amt
            g_pairs.append((amt, u))
            if g_atoms >= reserve_atoms:
                break
        if g_atoms >= reserve_atoms:
            g_trimmed = []
            for amt, u in g_pairs:
                if g_atoms - amt >= reserve_atoms:
                    g_atoms -= amt
                else:
                    g_trimmed.append(u)
            if best is None or g_atoms < best[0] or (g_atoms == best[0] and len(g_trimmed) < len(best[1])):
                best = (g_atoms, g_trimmed)
        n = len(smalls)
        suffix = [0] * (n + 1)
        for i in range(n - 1, -1, -1):
            suffix[i] = suffix[i + 1] + smalls[i][0]
        best_amt = best[0] if best else total_atoms + 1
        best_pick = best[1] if best else None
        stack = [(0, 0, ())]
        steps = 0
        while stack and steps < 50000:
            idx, acc, picked = stack.pop()
            steps += 1
            if acc >= reserve_atoms:
                if acc < best_amt or (acc == best_amt and (best_pick is None or len(picked) < len(best_pick))):
                    best_amt = acc
                    best_pick = [smalls[k][1] for k in picked]
                    if best_amt == reserve_atoms:
                        break
                continue
            if idx >= n or acc + suffix[idx] < reserve_atoms or acc >= best_amt:
                continue
            stack.append((idx + 1, acc, picked))
            amt = smalls[idx][0]
            stack.append((idx + 1, acc + amt, picked + (idx,)))
        if best_pick is not None:
            best = (best_amt, best_pick)

    if not best:
        return [], [], 0
    locked_atoms, locked_list = best
    reserved_keys = {(u["txid"], u["vout"]) for u in locked_list}
    surplus_list = [u for u in utxos if (u["txid"], u["vout"]) not in reserved_keys]
    locked = [{"txid": u["txid"], "vout": u["vout"]} for u in locked_list]
    return locked, surplus_list, total_atoms - locked_atoms


def _pending_mempool_sends_to(node, wallet, address, allowed_aids, since_block=None):
    """Unconfirmed (and post-`since_block` confirmed) sends from `wallet` to `address` strictly
    scoped to `allowed_aids`. Passing `since_block` equal to `scantxoutset`'s `bestblock`
    guarantees zero gap and zero double-counting across block boundaries: any send confirmed
    after `since_block` appears here with confirmations >= 1 (and was absent from scantxoutset),
    while any send confirmed at or before `since_block` is absent from listsinceblock.
    Fails closed (raises) on any RPC error OR if any non-abandoned 0-conf send of a requested
    asset is absent from mempool."""
    base_block = since_block or rpc(node, "getbestblockhash", [])
    res = rpc(node, "listsinceblock", [base_block], wallet)
    if not isinstance(res, dict) or not isinstance(res.get("transactions"), list):
        raise RuntimeError("listsinceblock returned malformed response for %s" % wallet)
    txs = res["transactions"]
    mempool_cache = {}
    in_flight = {}
    import math
    valid_categories = {"send", "receive", "generate", "immature", "orphan"}
    for tx in txs:
        if not isinstance(tx, dict):
            raise RuntimeError("listsinceblock returned non-object transaction entry for %s" % wallet)
        cat = tx.get("category")
        if not isinstance(cat, str) or cat not in valid_categories:
            raise RuntimeError("listsinceblock returned unrecognized category %r in %s" % (cat, wallet))
        if cat != "send":
            continue
        confs = tx.get("confirmations", 0)
        if isinstance(confs, bool) or not isinstance(confs, int):
            raise RuntimeError("listsinceblock returned malformed confirmations %r in %s" % (confs, wallet))
        ab = tx.get("abandoned", False)
        if not isinstance(ab, bool):
            raise RuntimeError("listsinceblock returned non-boolean abandoned flag %r in %s" % (ab, wallet))
        if confs < 0 or ab:
            continue
        tx_addr = tx.get("address")
        if not isinstance(tx_addr, str) or not tx_addr.strip() or tx_addr != tx_addr.strip():
            raise RuntimeError("listsinceblock returned active send with malformed address %r in %s" % (tx_addr, wallet))
        if tx_addr != address:
            continue
        raw_asset = tx.get("asset")
        if not isinstance(raw_asset, str) or not re.fullmatch(r"[0-9a-f]{64}", raw_asset.lower()):
            raise RuntimeError("listsinceblock returned active send to %s with malformed asset %r" % (address, raw_asset))
        aid = raw_asset.lower()
        if aid not in allowed_aids:
            continue
        txid = tx.get("txid")
        if not isinstance(txid, str) or not re.fullmatch(r"[0-9a-f]{64}", txid.lower()):
            raise RuntimeError("listsinceblock returned pending send of %s with malformed txid %r in %s" % (aid[:12], txid, wallet))
        raw_amt = tx.get("amount")
        if isinstance(raw_amt, bool) or not isinstance(raw_amt, (int, float)) or not math.isfinite(raw_amt) or raw_amt >= 0:
            raise RuntimeError("listsinceblock returned pending send %s with non-negative or malformed amount %r" % (txid[:12], raw_amt))
        if confs == 0:
            if txid not in mempool_cache:
                try:
                    rpc(node, "getmempoolentry", [txid])
                    mempool_cache[txid] = True
                except RuntimeError as e:
                    if not _is_not_in_mempool_err(e):
                        raise
                    # Re-check gettransaction before treating as evicted: a block may have mined
                    # txid between listsinceblock and getmempoolentry.
                    tx_info = rpc(node, "gettransaction", [txid], wallet)
                    if int(tx_info.get("confirmations", 0)) >= 1:
                        mempool_cache[txid] = True
                    else:
                        raise RuntimeError(
                            "evicted/unmempooled 0-conf send %s (%s) still active in %s; inspect and abandon manually before recycling"
                            % (txid, aid[:12], wallet)
                        )
        in_flight[aid] = in_flight.get(aid, 0) + int(round(abs(float(tx["amount"])) * NODE_ATOMS))
    return in_flight


# Canonical testnet bridged stablecoin asset IDs and display precisions.
BRIDGED_ASSETS = {
    "USDC.e": {"id": "4fbf24f5debf41e09b4103957b4510fb2bacf558b373a0b20b0f8be5b137d536", "prec": 6},
    "EURC.e": {"id": "d1bb6f4d0d12dde93405c23da8da38c6d00270930d75b7cdcb91ad8f0646efef", "prec": 6},
}


def _acquire_wallet_lock(path, wait_seconds=15.0):
    """Acquire an exclusive kernel flock on `path` without truncating or changing ownership.
    Uses O_NOFOLLOW | O_NONBLOCK and verifies S_ISREG so a symlink or FIFO cannot hijack or hang
    root, and explicitly fchmod(0o644) on creation so restrictive root umasks (077) still allow
    the `takers` user to open and flock the file. Polls up to `wait_seconds` for LOCK_EX."""
    import fcntl
    import stat

    flags_open = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    try:
        fd = os.open(path, flags_open)
    except FileNotFoundError:
        try:
            fd = os.open(path, flags_open | os.O_CREAT | os.O_EXCL, 0o644)
            os.fchmod(fd, 0o644)
        except FileExistsError:
            fd = os.open(path, flags_open)
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            raise RuntimeError("wallet lock %s is not a regular file" % path)
    except Exception:
        os.close(fd)
        raise
    fh = os.fdopen(fd, "rb")
    deadline = time.monotonic() + max(0.0, float(wait_seconds))
    while True:
        try:
            fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            return fh
        except BlockingIOError:
            if time.monotonic() >= deadline:
                fh.close()
                return None
            time.sleep(0.1)


def _live_wallet_spenders(wallet, proc_root="/proc"):
    """Return PIDs of any live (non-zombie) seqob-cli covfill or covenant seqob-crosser process
    targeting `wallet`. Called inside wallet.lock as a defense-in-depth guard so even if BOTH
    volume-takers AND seqob-crosser die unexpectedly while an orphaned seqob-cli covfill still
    runs (without inheriting fd 3), maintenance skips cleanly instead of racing the wallet.
    Fails closed (raises RuntimeError) if proc_root is unavailable or inspection hits a
    permission/IO error other than a vanished process (ENOENT/ESRCH)."""
    me = os.getpid()
    found = []
    if not os.path.isdir(proc_root):
        raise RuntimeError("process directory %s is unavailable; refusing to skip orphan spender check" % proc_root)
    for ent in os.listdir(proc_root):
        if not ent.isdigit():
            continue
        pid = int(ent)
        if pid == me:
            continue
        try:
            with open(os.path.join(proc_root, ent, "stat"), "r") as sf:
                st = sf.read()
            rp = st.rfind(")")
            if rp < 0:
                raise RuntimeError("malformed %s/%s/stat while checking active wallet spenders" % (proc_root, ent))
            state = st[rp + 2:].split(" ", 1)[0]
            if state in ("Z", "X"):
                continue
            with open(os.path.join(proc_root, ent, "cmdline"), "rb") as cf:
                raw = cf.read()
        except (FileNotFoundError, ProcessLookupError):
            continue
        except OSError as e:
            raise RuntimeError("unable to inspect %s/%s for active wallet spenders: %s" % (proc_root, ent, e)) from e
        argv = [x.decode("utf-8", "replace") for x in raw.split(b"\x00") if x]
        if not argv:
            continue
        prog = os.path.basename(argv[0])
        has_wallet = False
        for i, arg in enumerate(argv):
            if arg == "-seq-wallet" and i + 1 < len(argv) and argv[i + 1] == wallet:
                has_wallet = True
                break
            if arg == ("-seq-wallet=" + wallet):
                has_wallet = True
                break
        if not has_wallet:
            continue
        if prog == "seqob-cli" and "covfill" in argv:
            found.append(pid)
        elif prog == "seqob-crosser" and "-take" in argv:
            for i, arg in enumerate(argv):
                if arg == "-take-families" and i + 1 < len(argv) and "covenant" in argv[i + 1].lower():
                    found.append(pid)
                    break
                if arg.startswith("-take-families=") and "covenant" in arg.lower():
                    found.append(pid)
                    break
    return found


def _live_key_spenders(key_file, proc_root="/proc"):
    """Return PIDs of any live (non-zombie) seqob-cli lift or samechain seqob-crosser process
    targeting `-taker-key-file <key_file>`. Explicitly ignores non-samechain crossers (such as
    `pureln` takes that inherit `-taker-key-file` from shared crosser.args), while treating a
    missing `-take-families` flag fail-closed as a match. Fails closed on proc errors."""
    if not key_file:
        return []
    me = os.getpid()
    found = []
    if not os.path.isdir(proc_root):
        raise RuntimeError("process directory %s is unavailable; refusing to skip key spender check" % proc_root)
    key_targets = {key_file}
    try:
        key_targets.add(os.path.realpath(key_file))
    except OSError:
        pass
    for ent in os.listdir(proc_root):
        if not ent.isdigit():
            continue
        pid = int(ent)
        if pid == me:
            continue
        try:
            with open(os.path.join(proc_root, ent, "stat"), "r") as sf:
                st = sf.read()
            rp = st.rfind(")")
            if rp < 0:
                raise RuntimeError("malformed %s/%s/stat while checking active key spenders" % (proc_root, ent))
            state = st[rp + 2:].split(" ", 1)[0]
            if state in ("Z", "X"):
                continue
            with open(os.path.join(proc_root, ent, "cmdline"), "rb") as cf:
                raw = cf.read()
        except (FileNotFoundError, ProcessLookupError):
            continue
        except OSError as e:
            raise RuntimeError("unable to inspect %s/%s for active key spenders: %s" % (proc_root, ent, e)) from e
        argv = [x.decode("utf-8", "replace") for x in raw.split(b"\x00") if x]
        if not argv:
            continue
        prog = os.path.basename(argv[0])
        has_key = False
        families_val = None
        for i, arg in enumerate(argv):
            cand_key = None
            if arg == "-taker-key-file" and i + 1 < len(argv):
                cand_key = argv[i + 1]
            elif arg.startswith("-taker-key-file="):
                cand_key = arg.split("=", 1)[1]
            if cand_key:
                if cand_key in key_targets:
                    has_key = True
                else:
                    try:
                        if os.path.realpath(cand_key) in key_targets:
                            has_key = True
                    except OSError:
                        pass
            if arg == "-take-families" and i + 1 < len(argv):
                families_val = argv[i + 1]
            elif arg.startswith("-take-families="):
                families_val = arg.split("=", 1)[1]
        if not has_key:
            continue
        if prog == "seqob-cli" and "lift" in argv:
            found.append(pid)
        elif prog == "seqob-crosser" and "-take" in argv:
            # Shared crosser.args passes -taker-key-file to pureln takes too; match only when
            # -take-families includes samechain (or when -take-families is absent, fail-closed).
            if families_val is None:
                found.append(pid)
            else:
                fams = {f.strip().lower() for f in families_val.split(",") if f.strip()}
                if "samechain" in fams:
                    found.append(pid)
    return found


def _fee_candidates_from_utxos(node, confirmed_utxos, used_fee_keys, exclude_ids):
    """Rank accepted non-bridged fee assets strictly by remaining confirmed, spendable, unused
    wallet UTXOs (never by unconfirmed trusted balances). Returns a list of
    (rpc_fee_key, display_name, asset_id, ordered_utxos) ordered best-value-first, where each
    asset's UTXOs are ordered smallest-sufficient-first (>= 10000 atoms before smaller dust)
    so recycling does not consume huge coins needed by concurrent covenant takes."""
    rates = rpc(node, "getfeeexchangerates")
    lab = labels(node)
    id2label = {v.lower(): k for k, v in lab.items()}
    lab_lower = {k: v.lower() for k, v in lab.items()}
    excl = {str(x).lower() for x in exclude_ids}
    bridged_re = re.compile(r"^(USDC|EURC)", re.I)

    by_aid = {}
    for u in confirmed_utxos:
        if not u.get("spendable", True):
            continue
        if (u["txid"], u["vout"]) in used_fee_keys:
            continue
        uaid = str(u.get("asset", "")).lower()
        if not uaid:
            continue
        by_aid.setdefault(uaid, []).append(u)

    ranked = []
    for rate_key, rate in rates.items():
        if not rate:
            continue
        aid = lab_lower.get(rate_key, str(rate_key).lower())
        if aid in excl or str(rate_key).lower() in excl:
            continue
        key = id2label.get(aid, rate_key)
        if bridged_re.match(key) or bridged_re.match(rate_key):
            continue
        coins = by_aid.get(aid)
        if not coins:
            continue
        total_units = sum(float(u["amount"]) for u in coins)
        val = total_units * float(rate)
        if val <= 0:
            continue
        # Prefer smallest coins >= 10,000 atoms (0.0001 node units) so large coins stay confirmed
        # for covenant takes, falling back to largest-first among sub-threshold dust.
        big = sorted([u for u in coins if int(round(float(u["amount"]) * NODE_ATOMS)) >= 10000],
                     key=lambda u: float(u["amount"]))
        dust = sorted([u for u in coins if int(round(float(u["amount"]) * NODE_ATOMS)) < 10000],
                      key=lambda u: float(u["amount"]), reverse=True)
        ranked.append((val, key, key if key != aid else aid[:8], aid, big + dust))
    ranked.sort(key=lambda item: item[0], reverse=True)
    return [(k, disp, aid, coins) for _, k, disp, aid, coins in ranked]


def _load_and_validate_assets(assets_path, cmd_name):
    """Load an assets file and validate canonical bridged asset definitions strictly: reject
    duplicate ticker definitions, wrong canonical bridged IDs or precisions, or non-bridged rows
    aliasing a bridged asset ID. Returns (assets_by_ticker, bridged_ids)."""
    allowed_bridged = set(BRIDGED_ASSETS)
    asset_rows = assets_of(assets_path)
    assets = {}
    for row in asset_rows:
        if row["t"] in assets:
            die("%s: duplicate ticker %s in %s" % (cmd_name, row["t"], assets_path))
        assets[row["t"]] = {"t": row["t"], "feed": row["feed"], "id": str(row["id"]).lower(), "prec": int(row["prec"])}
    missing_bridged = [k for k in sorted(allowed_bridged) if k not in assets]
    if missing_bridged:
        die("%s: assets file %s is missing bridged asset definitions: %s" % (cmd_name, assets_path, ", ".join(missing_bridged)))
    for k, spec in sorted(BRIDGED_ASSETS.items()):
        row = assets[k]
        if row["id"] != spec["id"] or row["prec"] != spec["prec"]:
            die("%s: %s in %s does not match canonical bridged asset (%s prec %d)" % (
                cmd_name, k, assets_path, spec["id"], spec["prec"]))
    bridged_ids = {spec["id"] for spec in BRIDGED_ASSETS.values()}
    for row in assets.values():
        if row["t"] not in allowed_bridged and row["id"] in bridged_ids:
            die("%s: non-bridged asset %s in %s aliases a bridged asset ID" % (cmd_name, row["t"], assets_path))
    return assets, bridged_ids


_B58_ALPHABET = "123456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz"
_SECP256K1_N = 0xFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFEBAAEDCE6AF48A03BBFD25E8CD0364141


def _b58check(payload):
    """Base58Check encode `payload` bytes (used for WIF encoding without external deps)."""
    import hashlib
    chk = hashlib.sha256(hashlib.sha256(payload).digest()).digest()[:4]
    data = payload + chk
    n = int.from_bytes(data, "big")
    out = []
    while n > 0:
        n, rem = divmod(n, 58)
        out.append(_B58_ALPHABET[rem])
    for b in data:
        if b == 0:
            out.append("1")
        else:
            break
    return "".join(reversed(out))


def _load_taker_key_wif(key_file, testnet=True):
    """Read a seqob-cli taker-key file (`priv <64-hex>`) safely using O_NOFOLLOW | O_NONBLOCK and
    S_ISREG, and return its compressed WIF string without ever printing or logging key material."""
    import stat

    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    try:
        fd = os.open(key_file, flags)
    except OSError as e:
        die("consolidate-taker: cannot open key file %s: %s" % (key_file, e))
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            die("consolidate-taker: key file %s is not a regular file" % key_file)
        with os.fdopen(fd, "r", encoding="utf-8") as fh:
            raw = fh.read(4096)
    except SystemExit:
        raise
    except Exception as e:
        try:
            os.close(fd)
        except OSError:
            pass
        die("consolidate-taker: failed reading key file %s: %s" % (key_file, e))
    priv_hex = None
    for line in raw.splitlines():
        parts = line.strip().split()
        if len(parts) == 2 and parts[0] == "priv":
            priv_hex = parts[1]
            break
    if not priv_hex or not re.fullmatch(r"[0-9a-fA-F]{64}", priv_hex):
        die("consolidate-taker: key file %s does not contain a valid 32-byte hex `priv` entry" % key_file)
    scalar = int(priv_hex, 16)
    if scalar <= 0 or scalar >= _SECP256K1_N:
        die("consolidate-taker: key file %s contains out-of-range secp256k1 scalar" % key_file)
    prefix = b"\xef" if testnet else b"\x80"
    return _b58check(prefix + bytes.fromhex(priv_hex) + b"\x01")


def _split_atoms_even(total_atoms, count, min_output_atoms=546):
    """Split `total_atoms` into up to `count` even outputs, each >= `min_output_atoms`.
    Returns [] when `total_atoms < min_output_atoms`."""
    if not isinstance(total_atoms, int) or not isinstance(count, int) or not isinstance(min_output_atoms, int):
        raise ValueError("total_atoms, count, and min_output_atoms must be integers")
    if count < 1 or min_output_atoms < 1:
        raise ValueError("count and min_output_atoms must be >= 1")
    if total_atoms < min_output_atoms:
        return []
    n = max(1, min(count, total_atoms // min_output_atoms))
    per, rem = divmod(total_atoms, n)
    return [per + (1 if i < rem else 0) for i in range(n)]


def _estimate_explicit_fee_atoms(n_inputs, n_outputs, fee_rate_value, min_relay_fee_units=1e-6, multiplier=3.0):
    """Estimate a safe explicit fee (in asset atoms) for a P2WPKH Elements transaction with
    `n_inputs` inputs and `n_outputs` value outputs (plus 1 explicit fee output), given the node's
    `getfeeexchangerates` value for the fee asset and reference min relay fee (in ref units/kvB)."""
    import math
    if n_inputs < 1 or n_outputs < 1:
        raise ValueError("n_inputs and n_outputs must be >= 1")
    if float(fee_rate_value) <= 0:
        raise ValueError("fee_rate_value must be positive")
    est_vbytes = 100 + 75 * int(n_inputs) + 75 * (int(n_outputs) + 1)
    ref_rate_per_kvb = max(float(min_relay_fee_units), 2e-6) * float(multiplier)
    ref_fee_atoms = math.ceil(ref_rate_per_kvb * NODE_ATOMS * est_vbytes / 1000.0)
    return max(1, math.ceil(ref_fee_atoms * NODE_ATOMS / float(fee_rate_value)))


def _resolve_non_bridged_fee_rate(aid, rates, id2label, label2id, bridged_ids):
    """If `aid` is an accepted non-bridged fee asset in `rates`, return
    (rpc_fee_key, display_name, rate_float); otherwise return None."""
    aid_l = str(aid).lower()
    if aid_l in bridged_ids:
        return None
    bridged_re = re.compile(r"^(USDC|EURC)", re.I)
    for rate_key, rate in (rates or {}).items():
        if not rate or float(rate) <= 0:
            continue
        r_aid = label2id.get(rate_key, str(rate_key).lower())
        if r_aid != aid_l:
            continue
        key = id2label.get(aid_l, rate_key)
        if bridged_re.match(key) or bridged_re.match(rate_key):
            return None
        return (key, key if key != aid_l else aid_l[:8], float(rate))
    return None


def _consolidate_plan_with_kept(
    utxos_by_asset,
    max_total_utxos=160,
    max_asset_utxos=30,
    target_outputs_by_asset=None,
    default_target_outputs=8,
    max_inputs_per_tx=100,
    min_utxo_atoms=546,
    keep_confirmed_by_asset=None,
    keep_reserve_atoms_by_asset=None,
    max_outputs_per_tx=None,
):
    """Internal planner returning (plan_dict, kept_outpoints_set) so callers can avoid spending
    deliberately preserved confirmed coins as external fee inputs. When `max_outputs_per_tx=1`
    (required for single-address consolidations because Elements `createrawtransaction` forbids
    duplicate `(address, asset)` outputs), splits inputs into up to `batch_target_total` disjoint
    1-output transactions."""
    import math

    if max_total_utxos < 1 or max_asset_utxos < 1 or default_target_outputs < 1 or max_inputs_per_tx < 2 or min_utxo_atoms < 1:
        raise ValueError("invalid consolidate_plan threshold")
    if max_outputs_per_tx is not None and max_outputs_per_tx < 1:
        raise ValueError("invalid max_outputs_per_tx: %r" % (max_outputs_per_tx,))
    elig_by_asset = {
        aid: [u for u in coins if int(round(float(u["amount"]) * NODE_ATOMS)) >= min_utxo_atoms]
        for aid, coins in utxos_by_asset.items()
    }
    # Base total trigger on consolidatable (non-dust) UTXOs so unsweepable third-party dust
    # cannot force repeated fee-burning re-consolidations of healthy assets; raw total bloat is
    # warned separately in cmd_consolidate_taker.
    total_elig = sum(len(v) for v in elig_by_asset.values())
    over_total = total_elig > max_total_utxos
    plan = {}
    kept_ops = set()
    target_map = target_outputs_by_asset or {}
    keep_map = keep_confirmed_by_asset or {}
    reserve_map = keep_reserve_atoms_by_asset or {}

    for aid, all_coins in utxos_by_asset.items():
        target_out = int(target_map.get(aid, default_target_outputs))
        if target_out < 1:
            raise ValueError("invalid target_outputs for %s: %r" % (aid, target_out))
        elig = elig_by_asset[aid]
        if not elig:
            continue

        # Compute preserved confirmed coins for EVERY asset unconditionally (even assets below
        # consolidation thresholds) so external fee selection does not consume a non-consolidating
        # asset's last confirmed coins while unprotected fee coins exist.
        reserve_atoms = int(reserve_map.get(aid, 0))
        keep_n = int(keep_map.get(aid, 0))
        kept_list = []
        spendable_pool = list(elig)
        if reserve_atoms > 0:
            # For consolidation, prefer the FEWEST coins covering `reserve_atoms` (smallest single
            # coin >= reserve_atoms, else largest coins first) so small fragments get swept cleanly
            # while the confirmed reserve never drops below `reserve_atoms`.
            elig_entries = [(int(round(float(u["amount"]) * NODE_ATOMS)), u) for u in elig]
            if sum(amt for amt, _ in elig_entries) < reserve_atoms:
                # Total confirmed balance is below reserve_atoms: leave every coin untouched.
                for u in elig:
                    kept_ops.add((u["txid"], int(u["vout"])))
                continue
            singles = [(amt, u) for amt, u in elig_entries if amt >= reserve_atoms]
            if singles:
                kept_list = [min(singles, key=lambda x: (x[0], x[1].get("txid", ""), int(x[1].get("vout", 0))))[1]]
            else:
                acc = 0
                kept_list = []
                for amt, u in sorted(elig_entries, key=lambda x: (x[0], x[1].get("txid", ""), int(x[1].get("vout", 0))), reverse=True):
                    kept_list.append(u)
                    acc += amt
                    if acc >= reserve_atoms:
                        break
            kept_keys = {(u["txid"], int(u["vout"])) for u in kept_list}
            spendable_pool = [u for u in elig if (u["txid"], int(u["vout"])) not in kept_keys]
        elif keep_n > 0:
            desc = sorted(elig, key=lambda u: float(u["amount"]), reverse=True)
            if len(desc) > target_out + keep_n:
                kept_list = desc[:keep_n]
                spendable_pool = desc[keep_n:]
            else:
                kept_list = desc[:min(keep_n, len(desc))]
                spendable_pool = desc[len(kept_list):]

        for u in kept_list:
            kept_ops.add((u["txid"], int(u["vout"])))

        if not (len(elig) > max_asset_utxos or (over_total and len(elig) > target_out)):
            continue
        if len(elig) <= target_out or len(elig) < 2:
            continue

        # If reserve/keep consumed too many coins on a marginally over-target core asset, relax
        # keep_n down to 1 coin (never relaxing bridged reserve_atoms).
        if reserve_atoms <= 0 and keep_n > 1 and len(spendable_pool) <= max(1, target_out - len(kept_list)) and target_out > 1:
            desc = sorted(elig, key=lambda u: float(u["amount"]), reverse=True)
            for u in kept_list[1:]:
                kept_ops.discard((u["txid"], int(u["vout"])))
            kept_list = desc[:1]
            spendable_pool = desc[1:]

        kept_count = len(kept_list)
        batch_target_total = max(1, target_out - kept_count)
        if len(spendable_pool) <= batch_target_total or len(spendable_pool) < 2:
            continue

        # Sort smallest-first so small fragments are swept cleanly together.
        spendable_pool.sort(key=lambda u: (float(u["amount"]), u.get("txid", ""), int(u.get("vout", 0))))
        min_batches_in = max(1, math.ceil(len(spendable_pool) / max_inputs_per_tx))
        if max_outputs_per_tx is not None:
            # Spread desired outputs across disjoint transactions respecting max_outputs_per_tx
            # while ensuring every batch still has at least 2 inputs to strictly reduce UTXOs.
            min_batches_out = max(1, math.ceil(batch_target_total / max_outputs_per_tx))
            max_reducing_batches = max(1, len(spendable_pool) // 2)
            n_batches = max(min_batches_in, min(min_batches_out, max_reducing_batches))
        else:
            n_batches = min_batches_in
        q, rem = divmod(len(spendable_pool), n_batches)
        batches = []
        idx = 0
        if n_batches >= batch_target_total:
            out_counts = [1] * n_batches
        else:
            bo, ro = divmod(batch_target_total, n_batches)
            out_counts = [bo + (1 if i < ro else 0) for i in range(n_batches)]
            if max_outputs_per_tx is not None:
                out_counts = [min(o, max_outputs_per_tx) for o in out_counts]
        for i in range(n_batches):
            sz = q + (1 if i < rem else 0)
            chunk = spendable_pool[idx:idx + sz]
            idx += sz
            out_n = out_counts[i]
            if len(chunk) >= 2 and len(chunk) > out_n:
                batches.append((chunk, out_n))
        if batches:
            plan[aid] = batches
    return plan, kept_ops


def consolidate_plan(
    utxos_by_asset,
    max_total_utxos=160,
    max_asset_utxos=30,
    target_outputs_by_asset=None,
    default_target_outputs=8,
    max_inputs_per_tx=100,
    min_utxo_atoms=546,
    keep_confirmed_by_asset=None,
    keep_reserve_atoms_by_asset=None,
    max_outputs_per_tx=None,
):
    """Compute per-asset consolidation batches for confirmed, unlocked UTXOs.
    Triggered whenever total confirmed eligible UTXOs > `max_total_utxos` OR any single asset has >
    `max_asset_utxos` confirmed eligible UTXOs. Consolidates non-dust (`>= min_utxo_atoms`) UTXOs
    per fragmented asset into disjoint batches of at most `max_inputs_per_tx` inputs each, targeting
    `target_outputs_by_asset[aid]` outputs total while strictly preserving confirmed reserve / live
    coins (`keep_confirmed_by_asset` or `keep_reserve_atoms_by_asset`). Every returned batch
    strictly reduces UTXO count (len(inputs) > out_n).
    Returns {aid: [(batch_utxos, batch_out_count), ...]}."""
    plan, _ = _consolidate_plan_with_kept(
        utxos_by_asset,
        max_total_utxos=max_total_utxos,
        max_asset_utxos=max_asset_utxos,
        target_outputs_by_asset=target_outputs_by_asset,
        default_target_outputs=default_target_outputs,
        max_inputs_per_tx=max_inputs_per_tx,
        min_utxo_atoms=min_utxo_atoms,
        keep_confirmed_by_asset=keep_confirmed_by_asset,
        keep_reserve_atoms_by_asset=keep_reserve_atoms_by_asset,
        max_outputs_per_tx=max_outputs_per_tx,
    )
    return plan


def cmd_consolidate_taker(a):
    """Consolidate fragmented confirmed, unlocked, non-dust UTXOs on BOTH the interactive taker
    address (tb1qh8ascmx..., keeping it far below Esplora's 500 UTXO limit) and the volume-taker
    RPC wallet on dexnode. Acquires wallet.lock and checks separately for live samechain key
    spenders vs covfill wallet spenders. Never mints, never pays fees in USDC.e or EURC.e, and
    never sends funds outside volume-taker / its configured interactive address."""
    import math

    allowed_wallets = {"volume-taker"}
    if a.wallet not in allowed_wallets or a.wallet in ALLOWED_SOURCES or REFUSED.search(a.wallet):
        die("consolidate-taker may only touch %s, refused wallet %s" % (", ".join(sorted(allowed_wallets)), a.wallet))
    for name, val, lo, hi in (
        ("max_total_utxos", a.max_total_utxos, 16, 10000),
        ("max_asset_utxos", a.max_asset_utxos, 4, 5000),
        ("core_outputs", a.core_outputs, 1, 32),
        ("bridged_outputs", a.bridged_outputs, 1, 16),
        ("max_inputs_per_tx", a.max_inputs_per_tx, 2, 200),
        ("min_utxo_atoms", a.min_utxo_atoms, 1, 100000000),
    ):
        if isinstance(val, bool) or not isinstance(val, int) or val < lo or val > hi:
            die("invalid --%s: %r" % (name.replace("_", "-"), val))
    if not math.isfinite(a.lock_wait_seconds) or a.lock_wait_seconds < 0.0:
        die("invalid --lock-wait-seconds: %r" % (a.lock_wait_seconds,))
    if not math.isfinite(a.bridged_reserve_units) or a.bridged_reserve_units < 0.0:
        die("invalid --bridged-reserve-units: %r" % (a.bridged_reserve_units,))
    if not a.lock_file:
        die("consolidate-taker: --lock-file must be non-empty")

    with open(a.targets) as tfh:
        tcfg = json.load(tfh)
    expected = (tcfg.get("consumers", {}).get("volume-taker-interactive") or {}).get("address", "")
    if not expected or a.address != expected:
        die("consolidate-taker address %s does not match volume-taker-interactive in %s" % (a.address, a.targets))

    assets, bridged_ids = _load_and_validate_assets(a.assets, "consolidate-taker")
    id2ticker = {row["id"]: t for t, row in assets.items()}

    # Validate key file format upfront when provided (without logging key material).
    taker_wif = _load_taker_key_wif(a.key_file) if a.key_file else None
    run_interactive = bool(taker_wif) or a.dry_run

    node_labels = labels(a.node)
    for k, spec in sorted(BRIDGED_ASSETS.items()):
        if k in node_labels and str(node_labels[k]).lower() != spec["id"]:
            die("consolidate-taker: node label %s (%s) does not match canonical bridged asset %s" % (
                k, node_labels[k], spec["id"]))
    id2label = {v.lower(): k for k, v in node_labels.items()}
    label2id = {k: v.lower() for k, v in node_labels.items()}

    if a.dry_run:
        if a.wallet not in rpc(a.node, "listwallets"):
            die("consolidate-taker: wallet %s is not loaded on %s (dry-run will not load it)" % (a.wallet, a.node))
    else:
        state = ensure_loaded(a.node, a.wallet)
        if state == "absent":
            die("consolidate-taker: wallet %s does not exist on %s" % (a.wallet, a.node))

    addr_info = rpc(a.node, "getaddressinfo", [a.address], a.wallet)
    if addr_info.get("ismine"):
        die("consolidate-taker: interactive address %s belongs to wallet %s" % (a.address, a.wallet))
    interactive_spk = None
    if run_interactive:
        val_addr = rpc(a.node, "validateaddress", [a.address])
        if not val_addr.get("isvalid") or not val_addr.get("scriptPubKey"):
            die("consolidate-taker: invalid interactive address %s" % a.address)
        interactive_spk = val_addr["scriptPubKey"]

    # Step 1: When interactive consolidation is enabled (or dry-run), scan interactive address
    # OUTSIDE wallet.lock so slow scans never block takes. If --key-file "" was passed in live
    # mode, skip interactive scanning completely so wallet consolidation remains independent.
    lock_fh = None
    scan_res = None
    scan_bestblock = None
    if run_interactive:
        for scan_attempt in range(2):
            _SCANS.pop((a.node, a.address), None)
            onchain_at(a.node, a.address, next(iter(bridged_ids)))
            scan_res = _SCANS.get((a.node, a.address)) or {}
            scan_bestblock = scan_res.get("bestblock")
            if not isinstance(scan_bestblock, str) or not re.fullmatch(r"[0-9a-f]{64}", scan_bestblock.lower()):
                die("consolidate-taker: scantxoutset returned no valid bestblock for %s" % a.address)
            scan_bestblock = scan_bestblock.lower()
            lock_fh = _acquire_wallet_lock(a.lock_file, a.lock_wait_seconds)
            if lock_fh is None:
                print("  consolidate-taker: %s busy; skipped" % a.lock_file)
                return
            try:
                hdr = rpc(a.node, "getblockheader", [scan_bestblock])
                if int(hdr.get("confirmations", -1)) >= 1:
                    break
            except Exception:
                pass
            lock_fh.close()
            lock_fh = None
            if scan_attempt == 1:
                die("consolidate-taker: scantxoutset bestblock %s orphaned by reorg after rescan" % scan_bestblock)
    else:
        print("  consolidate interactive %s: skipped (no --key-file)" % a.address)
        lock_fh = _acquire_wallet_lock(a.lock_file, a.lock_wait_seconds)
        if lock_fh is None:
            print("  consolidate-taker: %s busy; skipped" % a.lock_file)
            return

    try:
        # Gate interactive and wallet phases independently so a live samechain lift does not
        # block wallet consolidation and a live covfill does not block interactive consolidation.
        key_spenders = _live_key_spenders(a.key_file) if (run_interactive and a.key_file) else []
        wallet_spenders = _live_wallet_spenders(a.wallet)
        if key_spenders:
            print("  consolidate interactive %s: active samechain spender pid(s) %s; skipped" % (
                a.address, ",".join(str(p) for p in key_spenders)))
        if wallet_spenders:
            print("  consolidate wallet %s: active wallet spender pid(s) %s; skipped" % (
                a.wallet, ",".join(str(p) for p in wallet_spenders)))

        rates = rpc(a.node, "getfeeexchangerates")
        mi = rpc(a.node, "getmempoolinfo")
        ni = rpc(a.node, "getnetworkinfo")
        min_relay_fee = max(float(mi.get("mempoolminfee") or 1e-6), float(ni.get("relayfee") or 1e-6))

        target_outputs = {aid: a.bridged_outputs for aid in bridged_ids}
        min_output_atoms = max(546, a.min_utxo_atoms)
        failed = False

        # ---- Phase 1: Interactive address (tb1qh8ascmx...) consolidation
        if run_interactive and not key_spenders:
            raw_unspents = scan_res.get("unspents", [])
            conf_count = sum(1 for u in raw_unspents if "assetcommitment" in u or "amountcommitment" in u)
            addr_utxos = [
                u for u in raw_unspents
                if "asset" in u and "amount" in u and "assetcommitment" not in u and "amountcommitment" not in u
            ]
            dust_count = sum(1 for u in addr_utxos if int(round(float(u["amount"]) * NODE_ATOMS)) < a.min_utxo_atoms)
            addr_by_asset = {}
            for u in addr_utxos:
                aid = str(u["asset"]).lower()
                addr_by_asset.setdefault(aid, []).append(u)
            addr_keep = {aid: (1 if aid in bridged_ids else 2) for aid in addr_by_asset}
            # Elements createrawtransaction forbids duplicate (address, asset) outputs, so single-
            # address interactive consolidations use max_outputs_per_tx=1 (splitting into disjoint
            # 1-output txs to form the target fan; bridged batches emit 1 bridged output + 1
            # different-asset fee-change output to a.address, which Elements explicitly allows).
            addr_plan, addr_kept_ops = _consolidate_plan_with_kept(
                addr_by_asset,
                max_total_utxos=a.max_total_utxos,
                max_asset_utxos=a.max_asset_utxos,
                target_outputs_by_asset=target_outputs,
                default_target_outputs=a.core_outputs,
                max_inputs_per_tx=a.max_inputs_per_tx,
                min_utxo_atoms=a.min_utxo_atoms,
                keep_confirmed_by_asset=addr_keep,
                max_outputs_per_tx=1,
            )
            addr_max = max((len(v) for v in addr_by_asset.values()), default=0)
            if not addr_plan:
                if len(raw_unspents) > a.max_total_utxos:
                    print("  WARNING consolidate interactive %s: %d raw UTXOs (> max_total=%d, explicit=%d, dust=%d, confidential=%d, assets=%d) with no consolidatable batches" % (
                        a.address, len(raw_unspents), a.max_total_utxos, len(addr_utxos), dust_count, conf_count, len(addr_by_asset)))
                else:
                    print("  consolidate interactive %s: %d confirmed UTXOs (max_asset=%d) ok" % (a.address, len(raw_unspents), addr_max))
            elif a.dry_run:
                summary_parts = [
                    "%s:%d->%d(%dtx)" % (
                        id2ticker.get(aid, id2label.get(aid, aid[:8])),
                        sum(len(b) for b, _ in bs),
                        sum(o for _, o in bs),
                        len(bs),
                    )
                    for aid, bs in sorted(addr_plan.items())
                ]
                print("  consolidate interactive %s: would consolidate (%d confirmed, max_asset=%d): %s" % (
                    a.address, len(raw_unspents), addr_max, ", ".join(summary_parts)))
            else:
                # Verify each UTXO on the interactive address is still unspent in mempool via gettxout.
                live_addr_by_asset = {}
                dropped_mempool = 0
                for aid, coins in addr_by_asset.items():
                    live_coins = []
                    for u in coins:
                        gto = rpc(a.node, "gettxout", [u["txid"], int(u["vout"]), True])
                        if gto is None:
                            dropped_mempool += 1
                            continue
                        live_coins.append(u)
                    if live_coins:
                        live_addr_by_asset[aid] = live_coins
                if dropped_mempool:
                    addr_plan, addr_kept_ops = _consolidate_plan_with_kept(
                        live_addr_by_asset,
                        max_total_utxos=a.max_total_utxos,
                        max_asset_utxos=a.max_asset_utxos,
                        target_outputs_by_asset=target_outputs,
                        default_target_outputs=a.core_outputs,
                        max_inputs_per_tx=a.max_inputs_per_tx,
                        min_utxo_atoms=a.min_utxo_atoms,
                        keep_confirmed_by_asset={aid: (1 if aid in bridged_ids else 2) for aid in live_addr_by_asset},
                        max_outputs_per_tx=1,
                    )
                # Process bridged assets FIRST so any non-bridged fee UTXO they consume is marked
                # used before core assets consolidate.
                ordered_aids = sorted(addr_plan.keys(), key=lambda x: (0 if x in bridged_ids else 1, id2ticker.get(x, x)))
                used_addr_ops = set()
                abort_addr = False
                for aid in ordered_aids:
                    if abort_addr:
                        break
                    disp = id2ticker.get(aid, id2label.get(aid, aid[:8]))
                    self_fee = _resolve_non_bridged_fee_rate(aid, rates, id2label, label2id, bridged_ids)
                    txids = []
                    in_count = 0
                    out_count = 0
                    fee_used_name = self_fee[1] if self_fee else "external"
                    for batch_utxos, out_n in addr_plan[aid]:
                        if abort_addr:
                            break
                        coins = [u for u in batch_utxos if (u["txid"], int(u["vout"])) not in used_addr_ops]
                        if len(coins) < 2 or len(coins) <= out_n:
                            continue
                        total_atoms = sum(int(round(float(u["amount"]) * NODE_ATOMS)) for u in coins)
                        signed_hex = None
                        chosen_fee_coin = None
                        batch_out_n = out_n
                        last_err = None
                        for mult in (3.0, 9.0):
                            if self_fee is not None:
                                _, fee_disp, rate_val = self_fee
                                fee_used_name = fee_disp
                                fee_atoms = _estimate_explicit_fee_atoms(len(coins), out_n, rate_val, min_relay_fee, multiplier=mult)
                                # Strictly proportional fee cap (<= 5% of batch value) so corrupted
                                # exchange rates or uneconomic dust batches never burn large shares.
                                max_safe_fee = max(1, total_atoms // 20)
                                if fee_atoms > max_safe_fee:
                                    last_err = "fee %d exceeds 5%% safety cap %d for %s batch (%d atoms)" % (fee_atoms, max_safe_fee, disp, total_atoms)
                                    break
                                splits = _split_atoms_even(total_atoms - fee_atoms, out_n, min_output_atoms)
                                if not splits or len(coins) <= len(splits):
                                    last_err = "insufficient atoms (%d) after fee (%d)" % (total_atoms, fee_atoms)
                                    break
                                inputs = [{"txid": u["txid"], "vout": int(u["vout"])} for u in coins]
                                outputs = [{a.address: float("%.8f" % (amt / NODE_ATOMS)), "asset": aid} for amt in splits]
                                outputs.append({"fee": float("%.8f" % (fee_atoms / NODE_ATOMS)), "fee_asset": aid})
                                prevtxs = [
                                    {"txid": u["txid"], "vout": int(u["vout"]), "scriptPubKey": interactive_spk,
                                     "amount": float("%.8f" % float(u["amount"]))}
                                    for u in coins
                                ]
                                batch_out_n = len(splits)
                            else:
                                # Bridged or non-fee asset: NEVER pay fee in USDC.e/EURC.e! Prefer
                                # non-preserved confirmed non-bridged fee coins on a.address first,
                                # falling back to non-bridged preserved coins only if needed.
                                splits = _split_atoms_even(total_atoms, out_n, min_output_atoms)
                                if not splits or len(coins) <= len(splits):
                                    last_err = "insufficient bridged atoms (%d) for consolidation" % total_atoms
                                    break
                                live_flat = [u for c_list in live_addr_by_asset.values() for u in c_list]
                                picked = None
                                for excl_ops in (used_addr_ops | addr_kept_ops, used_addr_ops):
                                    fee_cands = _fee_candidates_from_utxos(a.node, live_flat, excl_ops, bridged_ids | {aid})
                                    for _, f_disp, f_aid, f_coins in fee_cands:
                                        f_info = _resolve_non_bridged_fee_rate(f_aid, rates, id2label, label2id, bridged_ids)
                                        if not f_info:
                                            continue
                                        fee_atoms = _estimate_explicit_fee_atoms(len(coins) + 1, len(splits) + 1, f_info[2], min_relay_fee, multiplier=mult)
                                        for fc in f_coins:
                                            fc_atoms = int(round(float(fc["amount"]) * NODE_ATOMS))
                                            max_fee_coin = max(1, fc_atoms // 20)
                                            if fee_atoms <= max_fee_coin and fc_atoms >= fee_atoms + min_output_atoms:
                                                picked = (f_disp, f_aid, fc, fc_atoms, fee_atoms)
                                                break
                                        if picked:
                                            break
                                    if picked:
                                        break
                                if not picked:
                                    last_err = "no unused confirmed non-bridged fee UTXO on %s" % a.address
                                    break
                                fee_used_name, f_aid, fc, fc_atoms, fee_atoms = picked
                                chosen_fee_coin = fc
                                all_in = coins + [fc]
                                inputs = [{"txid": u["txid"], "vout": int(u["vout"])} for u in all_in]
                                outputs = [{a.address: float("%.8f" % (amt / NODE_ATOMS)), "asset": aid} for amt in splits]
                                outputs.append({a.address: float("%.8f" % ((fc_atoms - fee_atoms) / NODE_ATOMS)), "asset": f_aid})
                                outputs.append({"fee": float("%.8f" % (fee_atoms / NODE_ATOMS)), "fee_asset": f_aid})
                                prevtxs = [
                                    {"txid": u["txid"], "vout": int(u["vout"]), "scriptPubKey": interactive_spk,
                                     "amount": float("%.8f" % float(u["amount"]))}
                                    for u in all_in
                                ]
                                batch_out_n = len(splits)
                            try:
                                raw = rpc(a.node, "createrawtransaction", [inputs, outputs])
                                s_tx = rpc(a.node, "signrawtransactionwithkey", [raw, [taker_wif], prevtxs])
                                if not s_tx.get("complete"):
                                    raise RuntimeError("signrawtransactionwithkey incomplete: %s" % s_tx.get("errors"))
                                acc = rpc(a.node, "testmempoolaccept", [[s_tx["hex"]]])[0]
                                if acc.get("allowed"):
                                    signed_hex = s_tx["hex"]
                                    break
                                rej = str(acc.get("reject-reason") or "rejected")
                                last_err = rej
                                if "fee" not in rej.lower():
                                    break
                            except Exception as e:  # noqa: BLE001
                                last_err = str(e)
                                break
                        if not signed_hex:
                            print("  consolidate interactive %s (%s): build failed: %s" % (disp, a.address, str(last_err)[:160]))
                            failed = True
                            continue
                        # Re-verify no samechain lift started and scan_bestblock is still active.
                        live_now = _live_key_spenders(a.key_file)
                        if live_now:
                            print("  consolidate interactive %s: samechain spender pid(s) %s appeared; stopping interactive phase" % (
                                disp, ",".join(str(p) for p in live_now)))
                            abort_addr = True
                            break
                        try:
                            hdr_now = rpc(a.node, "getblockheader", [scan_bestblock])
                            if int(hdr_now.get("confirmations", -1)) < 1:
                                raise RuntimeError("block %s orphaned mid-run" % scan_bestblock[:12])
                        except Exception as e:  # noqa: BLE001
                            print("  consolidate interactive %s: chain recheck failed; stopping: %s" % (disp, str(e)[:160]))
                            failed = True
                            abort_addr = True
                            break
                        for u in coins:
                            used_addr_ops.add((u["txid"], int(u["vout"])))
                        if chosen_fee_coin is not None:
                            used_addr_ops.add((chosen_fee_coin["txid"], int(chosen_fee_coin["vout"])))
                        try:
                            txid = rpc(a.node, "sendrawtransaction", [signed_hex])
                            if not isinstance(txid, str) or not re.fullmatch(r"[0-9a-f]{64}", txid.lower()):
                                raise RuntimeError("invalid txid returned by sendrawtransaction: %r" % (txid,))
                        except Exception as e:  # noqa: BLE001
                            print("  consolidate interactive %s: broadcast failed; stopping further interactive txs: %s" % (disp, str(e)[:160]))
                            failed = True
                            abort_addr = True
                            break
                        txids.append(txid)
                        in_count += len(coins)
                        out_count += batch_out_n
                    if txids:
                        print("  consolidate interactive %s: %d->%d UTXOs in %d tx(s) (fee in %s): %s" % (
                            disp, in_count, out_count, len(txids), fee_used_name, ",".join(txids)))

        # ---- Phase 2: volume-taker RPC wallet consolidation
        if not wallet_spenders:
            wallet_tip = None
            wallet_utxos = None
            for _ in range(3):
                tip_before = str(rpc(a.node, "getbestblockhash", [])).lower()
                locked_ops = {(x["txid"], int(x["vout"])) for x in (rpc(a.node, "listlockunspent", [], a.wallet) or [])}
                snap_utxos = [
                    u for u in rpc(a.node, "listunspent", [1, 9999999], a.wallet)
                    if u.get("spendable", True) and u.get("safe", True)
                    and (u["txid"], int(u["vout"])) not in locked_ops
                    and isinstance(u.get("asset"), str) and re.fullmatch(r"[0-9a-f]{64}", u["asset"].lower())
                ]
                tip_after = str(rpc(a.node, "getbestblockhash", [])).lower()
                if tip_before == tip_after:
                    wallet_tip = tip_before
                    wallet_utxos = snap_utxos
                    break
            if wallet_tip is None:
                die("consolidate-taker: chain tip changed repeatedly during wallet snapshot; refusing inconsistent state")

            wallet_by_asset = {}
            for u in wallet_utxos:
                aid = str(u["asset"]).lower()
                wallet_by_asset.setdefault(aid, []).append(u)
            wallet_reserve = {
                spec["id"]: int(round(a.bridged_reserve_units * (10 ** spec["prec"])))
                for spec in BRIDGED_ASSETS.values()
            }
            wallet_keep = {aid: 2 for aid in wallet_by_asset if aid not in bridged_ids}
            wallet_plan, wallet_kept_ops = _consolidate_plan_with_kept(
                wallet_by_asset,
                max_total_utxos=a.max_total_utxos,
                max_asset_utxos=a.max_asset_utxos,
                target_outputs_by_asset=target_outputs,
                default_target_outputs=a.core_outputs,
                max_inputs_per_tx=a.max_inputs_per_tx,
                min_utxo_atoms=a.min_utxo_atoms,
                keep_confirmed_by_asset=wallet_keep,
                keep_reserve_atoms_by_asset=wallet_reserve,
            )
            wallet_max = max((len(v) for v in wallet_by_asset.values()), default=0)
            if not wallet_plan:
                if len(wallet_utxos) > a.max_total_utxos:
                    w_dust = sum(1 for u in wallet_utxos if int(round(float(u["amount"]) * NODE_ATOMS)) < a.min_utxo_atoms)
                    print("  WARNING consolidate wallet %s: %d confirmed UTXOs (> max_total=%d, dust=%d, assets=%d) with no consolidatable batches" % (
                        a.wallet, len(wallet_utxos), a.max_total_utxos, w_dust, len(wallet_by_asset)))
                else:
                    print("  consolidate wallet %s: %d confirmed UTXOs (max_asset=%d) ok" % (a.wallet, len(wallet_utxos), wallet_max))
            elif a.dry_run:
                summary_parts = [
                    "%s:%d->%d(%dtx)" % (
                        id2ticker.get(aid, id2label.get(aid, aid[:8])),
                        sum(len(b) for b, _ in bs),
                        sum(o for _, o in bs),
                        len(bs),
                    )
                    for aid, bs in sorted(wallet_plan.items())
                ]
                print("  consolidate wallet %s: would consolidate (%d confirmed, max_asset=%d): %s" % (
                    a.wallet, len(wallet_utxos), wallet_max, ", ".join(summary_parts)))
            else:
                ordered_w_aids = sorted(wallet_plan.keys(), key=lambda x: (0 if x in bridged_ids else 1, id2ticker.get(x, x)))
                used_wallet_ops = set()
                abort_wallet = False
                for aid in ordered_w_aids:
                    if abort_wallet:
                        break
                    disp = id2ticker.get(aid, id2label.get(aid, aid[:8]))
                    self_fee = _resolve_non_bridged_fee_rate(aid, rates, id2label, label2id, bridged_ids)
                    txids = []
                    in_count = 0
                    out_count = 0
                    fee_used_name = self_fee[1] if self_fee else "external"
                    for batch_utxos, out_n in wallet_plan[aid]:
                        if abort_wallet:
                            break
                        coins = [u for u in batch_utxos if (u["txid"], int(u["vout"])) not in used_wallet_ops]
                        if len(coins) < 2 or len(coins) <= out_n:
                            continue
                        total_atoms = sum(int(round(float(u["amount"]) * NODE_ATOMS)) for u in coins)
                        signed_hex = None
                        chosen_fee_coin = None
                        batch_out_n = out_n
                        last_err = None
                        if self_fee is not None:
                            _, fee_disp, rate_val = self_fee
                            fee_used_name = fee_disp
                            est_fee = _estimate_explicit_fee_atoms(len(coins), out_n, rate_val, min_relay_fee, multiplier=3.0)
                            if total_atoms < est_fee + min_output_atoms:
                                print("  consolidate wallet %s (%s): skipped small batch (%d atoms)" % (a.wallet, disp, total_atoms))
                                continue
                            # subtractFeeFromOutputs=[0] deducts the entire fee from splits[0]
                            # (~total_atoms // n), so cap n so splits[0] - est_fee >= min_output_atoms.
                            max_out = max(1, min(out_n, total_atoms // (est_fee + min_output_atoms)))
                            splits = _split_atoms_even(total_atoms, max_out, min_output_atoms)
                            if not splits or len(coins) <= len(splits):
                                continue
                            batch_out_n = len(splits)
                            try:
                                dest_addrs = [rpc(a.node, "getnewaddress", ["", "bech32"], a.wallet) for _ in splits]
                                inputs = [{"txid": u["txid"], "vout": int(u["vout"])} for u in coins]
                                outputs = [{addr: float("%.8f" % (amt / NODE_ATOMS)), "asset": aid} for addr, amt in zip(dest_addrs, splits)]
                                raw = rpc(a.node, "createrawtransaction", [inputs, outputs])
                                # When subtractFeeFromOutputs is set, Elements determines the fee
                                # asset from that output and forbids passing options.fee_asset.
                                funded = rpc(a.node, "fundrawtransaction", [raw, {"lockUnspents": False, "add_inputs": False, "subtractFeeFromOutputs": [0]}], a.wallet)
                                s_tx = rpc(a.node, "signrawtransactionwithwallet", [funded["hex"]], a.wallet)
                                if not s_tx.get("complete"):
                                    raise RuntimeError("signrawtransactionwithwallet incomplete: %s" % s_tx.get("errors"))
                                signed_hex = s_tx["hex"]
                            except Exception as e:  # noqa: BLE001
                                last_err = str(e)
                        else:
                            # Bridged or non-fee asset: NEVER pay fee in USDC.e/EURC.e! Prefer
                            # non-preserved confirmed non-bridged fee coins first, falling back to
                            # preserved non-bridged coins if unprotected candidates fail funding.
                            splits = _split_atoms_even(total_atoms, out_n, min_output_atoms)
                            if not splits or len(coins) <= len(splits):
                                continue
                            batch_out_n = len(splits)
                            dest_addrs = None
                            try:
                                dest_addrs = [rpc(a.node, "getnewaddress", ["", "bech32"], a.wallet) for _ in splits]
                            except Exception as e:  # noqa: BLE001
                                last_err = str(e)
                            if dest_addrs:
                                outputs = [{addr: float("%.8f" % (amt / NODE_ATOMS)), "asset": aid} for addr, amt in zip(dest_addrs, splits)]
                                attempted_fc = set()
                                found_any_cand = False
                                for excl_ops in (used_wallet_ops | wallet_kept_ops, used_wallet_ops):
                                    fee_cands = _fee_candidates_from_utxos(a.node, wallet_utxos, excl_ops, bridged_ids | {aid})
                                    if fee_cands:
                                        found_any_cand = True
                                    for f_key, f_disp, _, f_coins in fee_cands:
                                        tried = [0]
                                        if len(f_coins) > 1:
                                            lg = max(range(len(f_coins)), key=lambda i: float(f_coins[i]["amount"]))
                                            if lg != 0:
                                                tried.append(lg)
                                        for pick_i in tried:
                                            fc = f_coins[pick_i]
                                            fc_key = (fc["txid"], int(fc["vout"]))
                                            if fc_key in attempted_fc:
                                                continue
                                            attempted_fc.add(fc_key)
                                            inputs = [{"txid": u["txid"], "vout": int(u["vout"])} for u in coins] + [
                                                {"txid": fc["txid"], "vout": int(fc["vout"])}
                                            ]
                                            try:
                                                raw = rpc(a.node, "createrawtransaction", [inputs, outputs])
                                                funded = rpc(a.node, "fundrawtransaction", [raw, {"fee_asset": f_key, "lockUnspents": False, "add_inputs": False}], a.wallet)
                                                s_tx = rpc(a.node, "signrawtransactionwithwallet", [funded["hex"]], a.wallet)
                                                if not s_tx.get("complete"):
                                                    raise RuntimeError("signrawtransactionwithwallet incomplete: %s" % s_tx.get("errors"))
                                                signed_hex = s_tx["hex"]
                                                chosen_fee_coin = fc
                                                fee_used_name = f_disp
                                                break
                                            except Exception as e:  # noqa: BLE001
                                                last_err = str(e)
                                        if signed_hex:
                                            break
                                    if signed_hex:
                                        break
                                if not signed_hex and not found_any_cand:
                                    last_err = "no unused confirmed non-bridged fee UTXO in %s" % a.wallet
                        if not signed_hex:
                            print("  consolidate wallet %s (%s): build failed: %s" % (a.wallet, disp, str(last_err)[:160]))
                            failed = True
                            continue
                        try:
                            hdr_now = rpc(a.node, "getblockheader", [wallet_tip])
                            if int(hdr_now.get("confirmations", -1)) < 1:
                                raise RuntimeError("block %s orphaned mid-run" % wallet_tip[:12])
                        except Exception as e:  # noqa: BLE001
                            print("  consolidate wallet %s (%s): chain recheck failed; stopping: %s" % (a.wallet, disp, str(e)[:160]))
                            failed = True
                            abort_wallet = True
                            break
                        for u in coins:
                            used_wallet_ops.add((u["txid"], int(u["vout"])))
                        if chosen_fee_coin is not None:
                            used_wallet_ops.add((chosen_fee_coin["txid"], int(chosen_fee_coin["vout"])))
                        try:
                            txid = rpc(a.node, "sendrawtransaction", [signed_hex])
                            if not isinstance(txid, str) or not re.fullmatch(r"[0-9a-f]{64}", txid.lower()):
                                raise RuntimeError("invalid txid returned by sendrawtransaction: %r" % (txid,))
                        except Exception as e:  # noqa: BLE001
                            print("  consolidate wallet %s (%s): broadcast failed; stopping further wallet txs: %s" % (a.wallet, disp, str(e)[:160]))
                            failed = True
                            abort_wallet = True
                            break
                        txids.append(txid)
                        in_count += len(coins)
                        out_count += batch_out_n
                    if txids:
                        print("  consolidate wallet %s %s: %d->%d UTXOs in %d tx(s) (fee in %s): %s" % (
                            a.wallet, disp, in_count, out_count, len(txids), fee_used_name, ",".join(txids)))

        if failed:
            sys.exit(1)
    finally:
        if lock_fh is not None:
            lock_fh.close()


def cmd_recycle_bridged(a):
    """Closed-loop recycle of existing backed bridged assets (USDC.e, EURC.e) from the
    volume-taker RPC wallet (which receives them on covenant sells) back to the interactive
    same-chain taker address (which spends them on same-chain buys). Never mints and never
    spends from treasury2026 or maker-bridged."""
    import math

    allowed_wallets = {"volume-taker"}
    if a.wallet not in allowed_wallets or a.wallet in ALLOWED_SOURCES or REFUSED.search(a.wallet):
        die("recycle-bridged may only spend from %s, refused wallet %s" % (", ".join(sorted(allowed_wallets)), a.wallet))
    for name, val, lo in (
        ("reserve_units", a.reserve_units, 0.0),
        ("lock_wait_seconds", getattr(a, "lock_wait_seconds", 15.0), 0.0),
    ):
        if not math.isfinite(val) or val < lo:
            die("invalid --%s: %r" % (name.replace("_", "-"), val))
    for name, val, lo in (
        ("target_units", a.target_units, 1e-6),
        ("floor_units", a.floor_units, 0.0),
        ("min_split_units", a.min_split_units, 1e-6),
    ):
        if val is not None and (not math.isfinite(val) or val < lo):
            die("invalid --%s: %r" % (name.replace("_", "-"), val))
    if a.target_units is not None and a.floor_units is not None and a.floor_units > a.target_units:
        die("--floor-units (%s) exceeds --target-units (%s)" % (a.floor_units, a.target_units))
    if a.splits < 1:
        die("invalid --splits: %r" % (a.splits,))

    allowed_bridged = set(BRIDGED_ASSETS)
    tickers = list(dict.fromkeys(t.strip() for t in a.tickers.split(",") if t.strip()))
    if not tickers:
        die("recycle-bridged: empty --tickers")
    for t in tickers:
        if t not in allowed_bridged:
            die("recycle-bridged is restricted to bridged assets (%s), refused %s" % (", ".join(sorted(allowed_bridged)), t))

    with open(a.targets) as tfh:
        tcfg = json.load(tfh)
    consumer = tcfg.get("consumers", {}).get("volume-taker-interactive") or {}
    expected = consumer.get("address", "")
    if not expected or a.address != expected:
        die("recycle-bridged address %s does not match volume-taker-interactive in %s" % (a.address, a.targets))
    consumer_need = consumer.get("need") or {}
    ticker_thresholds = {}
    for t in tickers:
        try:
            ticker_thresholds[t] = recycle_bridged_thresholds(
                t, consumer_need,
                target_override=a.target_units,
                floor_override=a.floor_units,
                min_split_override=a.min_split_units,
            )
        except ValueError as e:
            die("recycle-bridged: %s" % e)

    # Validate assets file strictly BEFORE any RPC or locking: reject duplicate ticker definitions,
    # bad precision, wrong canonical asset IDs, or non-bridged aliases.
    assets, bridged_ids = _load_and_validate_assets(a.assets, "recycle-bridged")

    if not a.lock_file:
        die("recycle-bridged: --lock-file must be non-empty")

    # Quick non-blocking pre-check / read-only scantxoutset happens OUTSIDE the exclusive wallet
    # lock so a slow UTXO scan never blocks concurrent covenant takes waiting on wallet.lock.
    # Acquire LOCK_EX right before wallet inspection/reconciliation/broadcast (~150ms critical section).
    node_labels = labels(a.node)
    for k, spec in sorted(BRIDGED_ASSETS.items()):
        if k in node_labels and str(node_labels[k]).lower() != spec["id"]:
            die("recycle-bridged: node label %s (%s) does not match canonical bridged asset %s" % (
                k, node_labels[k], spec["id"]))

    if a.dry_run:
        if a.wallet not in rpc(a.node, "listwallets"):
            die("recycle-bridged: wallet %s is not loaded on %s (dry-run will not load it)" % (a.wallet, a.node))
    else:
        state = ensure_loaded(a.node, a.wallet)
        if state == "absent":
            die("recycle-bridged: wallet %s does not exist on %s" % (a.wallet, a.node))
    addr_info = rpc(a.node, "getaddressinfo", [a.address], a.wallet)
    if addr_info.get("ismine"):
        die("recycle-bridged: destination %s belongs to sending wallet %s" % (a.address, a.wallet))

    requested_aids = {BRIDGED_ASSETS[t]["id"] for t in tickers}
    # Scan confirmed holdings at a.address OUTSIDE wallet.lock so slow UTXO scans never block
    # covenant takes. Once holding wallet.lock, verify scantxoutset's `bestblock` is still on the
    # active chain (confirmations >= 1) before calling listsinceblock; if a reorg disconnected it,
    # release the lock and rescan once outside the lock.
    lock_fh = None
    confirmed_at_addr = None
    scan_bestblock = None
    for scan_attempt in range(2):
        confirmed_at_addr = {BRIDGED_ASSETS[t]["id"]: onchain_at(a.node, a.address, BRIDGED_ASSETS[t]["id"]) for t in tickers}
        scan_bestblock = (_SCANS.get((a.node, a.address)) or {}).get("bestblock")
        if not isinstance(scan_bestblock, str) or not re.fullmatch(r"[0-9a-f]{64}", scan_bestblock.lower()):
            die("recycle-bridged: scantxoutset returned no valid bestblock for %s; refusing to recycle without reconciliation boundary" % a.address)
        scan_bestblock = scan_bestblock.lower()
        lock_fh = _acquire_wallet_lock(a.lock_file, getattr(a, "lock_wait_seconds", 15.0))
        if lock_fh is None:
            print("  recycle-bridged: %s busy; skipped" % a.lock_file)
            return
        try:
            hdr = rpc(a.node, "getblockheader", [scan_bestblock])
            if int(hdr.get("confirmations", -1)) >= 1:
                break
        except Exception:
            pass
        # Snapshot block was orphaned by a chain reorg: drop lock and rescan outside the lock.
        lock_fh.close()
        lock_fh = None
        _SCANS.pop((a.node, a.address), None)
        if scan_attempt == 1:
            die("recycle-bridged: scantxoutset bestblock %s orphaned by reorg after rescan" % scan_bestblock)

    try:
        orphans = _live_wallet_spenders(a.wallet)
        if orphans:
            print("  recycle-bridged: active wallet spender pid(s) %s targeting %s; skipped" % (
                ",".join(str(p) for p in orphans), a.wallet))
            return
        # Capture a consistent snapshot of pending sends (from BOTH volume-taker and, when loaded,
        # read-only maker-bridged so fund + recycle-bridged never double-fund the same shortfall)
        # AND confirmed UTXOs (listunspent) where getbestblockhash is identical before and after.
        loaded_wallets = rpc(a.node, "listwallets")
        include_maker_bridged = isinstance(loaded_wallets, list) and "maker-bridged" in loaded_wallets and a.wallet != "maker-bridged"
        wallet_tip = None
        in_flight = None
        all_confirmed_utxos = None
        for _ in range(3):
            tip_before = str(rpc(a.node, "getbestblockhash", [])).lower()
            snap_in_flight = dict(_pending_mempool_sends_to(a.node, a.wallet, a.address, requested_aids, since_block=scan_bestblock))
            if include_maker_bridged:
                mb_in_flight = _pending_mempool_sends_to(a.node, "maker-bridged", a.address, requested_aids, since_block=scan_bestblock)
                for aid_k, amt_k in mb_in_flight.items():
                    snap_in_flight[aid_k] = snap_in_flight.get(aid_k, 0) + amt_k
            snap_utxos = [u for u in rpc(a.node, "listunspent", [1, 9999999], a.wallet)
                          if u.get("spendable", True)]
            tip_after = str(rpc(a.node, "getbestblockhash", [])).lower()
            if tip_before == tip_after:
                wallet_tip = tip_before
                in_flight = snap_in_flight
                all_confirmed_utxos = snap_utxos
                break
        if wallet_tip is None:
            die("recycle-bridged: chain tip changed repeatedly during wallet snapshot; refusing inconsistent state")
        used_fee_keys = set()
        failed = False
        abort_all = False
        for t in tickers:
            if abort_all:
                break
            spec = BRIDGED_ASSETS[t]
            scale = 10 ** spec["prec"]
            aid = spec["id"]
            held_addr = confirmed_at_addr[aid] + in_flight.get(aid, 0)
            target_units, floor_units, min_split_units = ticker_thresholds[t]
            target_atoms = int(round(target_units * scale))
            floor_atoms = int(round(floor_units * scale))
            reserve_atoms = int(round(a.reserve_units * scale))
            min_split_atoms = max(1, int(round(min_split_units * scale)))

            utxos = [u for u in all_confirmed_utxos if str(u.get("asset", "")).lower() == aid]
            reserve_utxos, surplus_utxos, avail_confirmed = _select_confirmed_reserve_utxos(utxos, reserve_atoms)
            chunks = recycle_bridged_plan(held_addr, avail_confirmed, target_atoms, floor_atoms, 0, a.splits, min_split_atoms)
            if not chunks:
                if held_addr >= floor_atoms:
                    print("  recycle %s: addr=%d avail_above_reserve=%d (floor=%d target=%d reserve=%d) enough" % (
                        t, held_addr, avail_confirmed, floor_atoms, target_atoms, reserve_atoms))
                else:
                    print("  recycle %s: waiting (addr=%d below floor=%d, avail_above_reserve=%d < min_split=%d)" % (
                        t, held_addr, floor_atoms, avail_confirmed, min_split_atoms))
                continue
            if a.dry_run:
                bundles = _partition_disjoint_bundles(surplus_utxos, sum(chunks), a.splits, min_split_atoms)
                if not bundles:
                    print("  recycle %s: waiting (addr=%d below floor=%d, avail_above_reserve=%d < min_split=%d)" % (
                        t, held_addr, floor_atoms, avail_confirmed, min_split_atoms))
                    continue
                print("  recycle %s: would move %d atoms (%d disjoint txs: %s, keeping %d reserve UTXOs untouched) from %s to %s" % (
                    t, sum(amt for _, amt in bundles), len(bundles), [amt for _, amt in bundles], len(reserve_utxos), a.wallet, a.address))
                continue

            fee_cands = _fee_candidates_from_utxos(a.node, all_confirmed_utxos, used_fee_keys, bridged_ids | {aid})
            if not fee_cands:
                print("  recycle %s: %s has no unused confirmed non-bridged fee UTXO" % (t, a.wallet))
                failed = True
                continue
            # Try ranked confirmed fee assets in order; if a small fee coin cannot cover the fee
            # during pre-broadcast construction, retry with the largest remaining unused coin of
            # the SAME asset before falling back to the next fee asset. Any ambiguous
            # sendrawtransaction error halts the entire run immediately.
            txids = []
            moved_atoms = 0
            chosen_fee_name = fee_cands[0][1]
            planned_bundles = 0
            for fee_key, fee_name, fee_aid, avail_fee_utxos in fee_cands:
                effective_splits = min(a.splits, len(avail_fee_utxos))
                bundles = _partition_disjoint_bundles(surplus_utxos, sum(chunks), effective_splits, min_split_atoms)
                if not bundles:
                    continue
                chosen_fee_name = fee_name
                planned_bundles = len(bundles)
                cand_failed_pre_broadcast = False
                fee_pool = list(avail_fee_utxos)
                for bundle_utxos, send_atoms in bundles:
                    outputs = [{a.address: float("%.8f" % (send_atoms / NODE_ATOMS)), "asset": aid}]
                    signed = None
                    chosen_fee_utxo = None
                    last_build_err = None
                    # Try preferred smallest-sufficient coin first; if fundrawtransaction rejects it
                    # (e.g. coin too small for fee), retry with the largest remaining coin in fee_pool.
                    tried_indices = []
                    if fee_pool:
                        tried_indices.append(0)
                        if len(fee_pool) > 1:
                            largest_idx = max(range(len(fee_pool)), key=lambda i: float(fee_pool[i]["amount"]))
                            if largest_idx != 0:
                                tried_indices.append(largest_idx)
                    for pick_i in tried_indices:
                        fee_utxo = fee_pool[pick_i]
                        inputs = [{"txid": u["txid"], "vout": u["vout"]} for u in bundle_utxos] + [
                            {"txid": fee_utxo["txid"], "vout": fee_utxo["vout"]}
                        ]
                        try:
                            raw = rpc(a.node, "createrawtransaction", [inputs, outputs])
                            funded = rpc(a.node, "fundrawtransaction", [raw, {"fee_asset": fee_key, "lockUnspents": False, "add_inputs": False}], a.wallet)
                            s_tx = rpc(a.node, "signrawtransactionwithwallet", [funded["hex"]], a.wallet)
                            if not s_tx.get("complete"):
                                raise RuntimeError("signrawtransactionwithwallet incomplete: %s" % s_tx.get("errors"))
                            signed = s_tx
                            chosen_fee_utxo = fee_utxo
                            fee_pool.pop(pick_i)
                            break
                        except Exception as e:  # noqa: BLE001
                            last_build_err = e
                    if signed is None:
                        print("  recycle %s: build tx (%d atoms, fee %s) failed: %s" % (t, send_atoms, fee_name, str(last_build_err)[:160]))
                        if not txids:
                            cand_failed_pre_broadcast = True
                        else:
                            failed = True
                        break
                    # Re-verify BOTH scan_bestblock and wallet_tip remain on the active chain right
                    # before broadcast so a mid-run reorg disconnecting newer blocks (e.g. a newly
                    # confirmed reserve or fee coin) cannot invalidate confirmed reserve invariants.
                    try:
                        for chk_hash in dict.fromkeys((scan_bestblock, wallet_tip)):
                            hdr_now = rpc(a.node, "getblockheader", [chk_hash])
                            if int(hdr_now.get("confirmations", -1)) < 1:
                                raise RuntimeError("block %s orphaned mid-run" % chk_hash[:12])
                    except Exception as e:  # noqa: BLE001
                        print("  recycle %s: chain recheck before broadcast failed; stopping further recycle txs: %s" % (
                            t, str(e)[:160]))
                        failed = True
                        abort_all = True
                        break
                    # Reserve fee outpoint BEFORE broadcast so an ambiguous RPC error never reuses it.
                    used_fee_keys.add((chosen_fee_utxo["txid"], chosen_fee_utxo["vout"]))
                    try:
                        txid = rpc(a.node, "sendrawtransaction", [signed["hex"]])
                        if not isinstance(txid, str) or not re.fullmatch(r"[0-9a-f]{64}", txid.lower()):
                            raise RuntimeError("invalid txid returned by sendrawtransaction: %r" % (txid,))
                    except Exception as e:  # noqa: BLE001
                        print("  recycle %s: broadcast (%d atoms, fee %s) failed; stopping further recycle txs: %s" % (
                            t, send_atoms, fee_name, str(e)[:160]))
                        failed = True
                        abort_all = True
                        break
                    txids.append(txid)
                    moved_atoms += send_atoms
                if txids or abort_all or not cand_failed_pre_broadcast:
                    break
            if not txids and not abort_all and not failed:
                failed = True
            if txids or planned_bundles:
                print("  recycle %s: moved %d/%d disjoint txs (%d atoms) from %s to %s (fee in %s): %s" % (
                    t, len(txids), planned_bundles, moved_atoms, a.wallet, a.address, chosen_fee_name, ",".join(txids)))
        if failed:
            sys.exit(1)
    finally:
        if lock_fh is not None:
            lock_fh.close()


def main():
    import argparse
    ap = argparse.ArgumentParser()
    sp = ap.add_subparsers(dest="cmd", required=True)
    c = sp.add_parser("accounts"); c.add_argument("--octl"); c.add_argument("--ocean"); c.add_argument("--assets"); c.add_argument("--prefix"); c.add_argument("--coins", type=int, default=10)
    c.add_argument("--node"); c.add_argument("--hrp", default="tb"); c.add_argument("--out")
    c = sp.add_parser("fund"); c.add_argument("--sources"); c.add_argument("--assets"); c.add_argument("--prices")
    c.add_argument("--partial", default="USDC.e,EURC.e"); c.add_argument("--keep-atoms", type=int, default=0)
    c.add_argument("--plan"); c.add_argument("--octl"); c.add_argument("--ocean"); c.add_argument("--floor", type=float, default=0.5); c.add_argument("--coins", type=int, default=4)
    c.add_argument("--out"); c.add_argument("--dry-run", action="store_true")
    c.add_argument("--mint", action="store_true", help="mint into treasury2026 what it is short of a mintable asset")
    c.add_argument("--mint-over-usd", type=float, default=1000000); c.add_argument("--mint-minutes", type=int, default=20)
    c.add_argument("--budget", default="", help="the targets file whose `budgets` cap what is paid of an asset no one can mint")
    c.add_argument("--budget-group", default="", help="the allocation shared by the destinations that have none of their own")
    c = sp.add_parser("budget"); c.add_argument("--targets", required=True)
    c = sp.add_parser("arca-float"); c.add_argument("--targets", required=True); c.add_argument("--assets", required=True)
    c.add_argument("--strict", action="store_true", help="exit 1 when any asset is under its floor")
    c = sp.add_parser("mint"); c.add_argument("--asset", required=True); c.add_argument("--units", type=float, required=True)
    c.add_argument("--assets", required=True); c.add_argument("--minutes", type=int, default=20)
    c.add_argument("--once", default="", help="a key: a mint already made under it is not made again")
    c = sp.add_parser("floors"); c.add_argument("--floors", required=True); c.add_argument("--assets", required=True); c.add_argument("--prices", required=True)
    c.add_argument("--below", type=float, default=0.5); c.add_argument("--over", type=float, default=0.5); c.add_argument("--minutes", type=int, default=20)
    c.add_argument("--dry-run", action="store_true")
    c = sp.add_parser("plan-targets"); c.add_argument("--targets", required=True); c.add_argument("--out-dir", required=True); c.add_argument("--only", default="")
    c = sp.add_parser("wallets"); c.add_argument("--targets", required=True)
    c = sp.add_parser("bark-refill"); c.add_argument("--name", default="bitcoin side"); c.add_argument("--arca", required=True); c.add_argument("--datadir", required=True)
    c.add_argument("--bark", required=True); c.add_argument("--target-sats", type=int, required=True); c.add_argument("--floor", type=float, default=0.5)
    c.add_argument("--max-sats", type=int, default=10000000); c.add_argument("--min-board-sats", type=int, default=100000); c.add_argument("--fee-reserve-sats", type=int, default=3000)
    c.add_argument("--btc-wallet", required=True); c.add_argument("--btc-cli", required=True); c.add_argument("--fee-floor", type=float, default=30)
    c.add_argument("--max-sats-day", type=int, default=None, help="at most this many sats to the target in any 24 hours (default: its target)")
    c = sp.add_parser("plan-sc"); c.add_argument("--accounts"); c.add_argument("--assets"); c.add_argument("--usd", type=float, default=390000); c.add_argument("--coins", type=int, default=4); c.add_argument("--out")
    c = sp.add_parser("leafcfg"); c.add_argument("--config"); c.add_argument("--assets"); c.add_argument("--prices"); c.add_argument("--feed-url")
    c.add_argument("--out"); c.add_argument("--btc", action="store_true"); c.add_argument("--small", default="EURC.e"); c.add_argument("--supervised", default="USDC.e,EURC.e")
    c.add_argument("--levels", type=int, default=8); c.add_argument("--step-bps", type=int, default=25); c.add_argument("--growth", type=float, default=1.4)
    c.add_argument("--first-usd", type=float, default=12000); c.add_argument("--first-usd-small", type=float, default=0.25)
    c.add_argument("--first-usd-per-asset", default="USDC.e=50"); c.add_argument("--coin-usd-per-asset", default="USDC.e=500")
    c.add_argument("--coin-usd", type=float, default=25000); c.add_argument("--coin-usd-small", type=float, default=2)
    c.add_argument("--spread-bps", type=int, default=30); c.add_argument("--btc-first-sats", type=int, default=15000000)
    c.add_argument("--btc-asset-first-usd", type=float, default=12000)
    c.add_argument("--rest-relay", default=""); c.add_argument("--rest-first-usd", type=float, default=5000); c.add_argument("--rest-growth", type=float, default=1.3)
    c = sp.add_parser("plan-leaf"); c.add_argument("--name"); c.add_argument("--node"); c.add_argument("--address"); c.add_argument("--assets")
    c.add_argument("--held"); c.add_argument("--usd", type=float, default=1000000); c.add_argument("--usd-small", type=float, default=10)
    c.add_argument("--small", default="EURC.e"); c.add_argument("--usd-per-asset", default=os.environ.get("HEALTH_LEAF_USD_PER_ASSET", "USDC.e=6000"))
    c.add_argument("--skip", default=""); c.add_argument("--out")
    c = sp.add_parser("quotes"); c.add_argument("--url"); c.add_argument("--config"); c.add_argument("--assets"); c.add_argument("--min", type=int, default=8); c.add_argument("--minutes", type=int, default=20)
    c = sp.add_parser("plan-covseed"); c.add_argument("--seeder"); c.add_argument("--assets"); c.add_argument("--wallet"); c.add_argument("--node")
    c.add_argument("--address"); c.add_argument("--margin", type=float, default=1.25); c.add_argument("--fee-usd", type=float, default=2000); c.add_argument("--out")
    c = sp.add_parser("waitconf"); c.add_argument("--sent"); c.add_argument("--minutes", type=int, default=20)
    c = sp.add_parser("oceancheck"); c.add_argument("--octl"); c.add_argument("--ocean"); c.add_argument("--plan"); c.add_argument("--assets"); c.add_argument("--minutes", type=int, default=5)
    c.add_argument("--awaiting", default="")
    c = sp.add_parser("books"); c.add_argument("--relay"); c.add_argument("--assets"); c.add_argument("--min", type=int, default=8); c.add_argument("--minutes", type=int, default=10)
    c.add_argument("--awaiting", default=""); c.add_argument("--strict", action="store_true")
    c = sp.add_parser("recycle-bridged"); c.add_argument("--node", default="dexnode"); c.add_argument("--wallet", default="volume-taker")
    c.add_argument("--address", required=True); c.add_argument("--assets", required=True); c.add_argument("--targets", required=True)
    c.add_argument("--tickers", default="USDC.e,EURC.e")
    c.add_argument("--target-units", type=float, default=None, help="override per-ticker target (defaults to volume-taker-interactive.need[ticker] or 3.0)")
    c.add_argument("--floor-units", type=float, default=None, help="override per-ticker floor (defaults to 0.5*target when scaled from need, else 1.8)")
    c.add_argument("--reserve-units", type=float, default=0.8); c.add_argument("--splits", type=int, default=4)
    c.add_argument("--min-split-units", type=float, default=None, help="override per-ticker min split (defaults to clamp(0.01*target, 0.35, 15.0) when scaled from need, else 0.35)")
    c.add_argument("--lock-file", default="/var/lib/volume-takers/state/wallet.lock")
    c.add_argument("--lock-wait-seconds", type=float, default=15.0)
    c.add_argument("--dry-run", action="store_true")
    c = sp.add_parser("consolidate-taker"); c.add_argument("--node", default="dexnode"); c.add_argument("--wallet", default="volume-taker")
    c.add_argument("--address", required=True); c.add_argument("--assets", required=True); c.add_argument("--targets", required=True)
    c.add_argument("--key-file", default="/etc/volume-takers/volume-taker.key")
    c.add_argument("--lock-file", default="/var/lib/volume-takers/state/wallet.lock")
    c.add_argument("--lock-wait-seconds", type=float, default=15.0)
    c.add_argument("--max-total-utxos", type=int, default=160); c.add_argument("--max-asset-utxos", type=int, default=30)
    c.add_argument("--core-outputs", type=int, default=8); c.add_argument("--bridged-outputs", type=int, default=4)
    c.add_argument("--max-inputs-per-tx", type=int, default=100); c.add_argument("--min-utxo-atoms", type=int, default=546)
    c.add_argument("--bridged-reserve-units", type=float, default=0.8)
    c.add_argument("--dry-run", action="store_true")
    a = ap.parse_args()
    for k in ("awaiting", "partial"):
        if hasattr(a, k):
            setattr(a, k, set(x for x in getattr(a, k).split(",") if x))
    {"budget": cmd_budget, "arca-float": cmd_arca_float, "bark-refill": cmd_bark_refill, "wallets": cmd_wallets, "mint": cmd_mint, "floors": cmd_floors, "plan-targets": cmd_plan_targets, "accounts": cmd_accounts, "plan-sc": cmd_plan_sc, "plan-covseed": cmd_plan_covseed,
     "leafcfg": cmd_leafcfg, "plan-leaf": cmd_plan_leaf, "quotes": cmd_quotes, "fund": cmd_fund, "waitconf": cmd_waitconf, "oceancheck": cmd_oceancheck,
     "books": cmd_books, "recycle-bridged": cmd_recycle_bridged, "consolidate-taker": cmd_consolidate_taker}[a.cmd](a)


if __name__ == "__main__":
    main()
