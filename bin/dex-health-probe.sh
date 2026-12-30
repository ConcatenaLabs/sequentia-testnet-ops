#!/usr/bin/env bash
# The DEX's health on the box, and the Arca operator's watcher, every five minutes (seq-health-probe.timer): one line a check, to
# the journal, then the verdict. Exits 0 when every check passes; otherwise exits 1, and its last
# line names each check that failed and what it read, so `systemctl status seq-health-probe`
# and `journalctl -u seq-health-probe` say why.
#
# It reads the nodes through their own data directories (the CLI takes each node's credentials
# from its configuration), so it holds none.
set -uo pipefail
export LC_ALL=C
CLI=${CLI:-/root/Sequentia/src/sequentia-cli}
NODES=${NODES:-/root/seq-testnet}
RELAY=${RELAY:-http://127.0.0.1:9955}
# What runs the DEX: the relays and order book, the asset makers, the BTC desk and agent makers,
# the cross-chain and confidential makers, the same-chain and pure-Lightning fleets, the LSP and
# the two asset Lightning nodes.
UNITS=${UNITS:-seqobd leaf-maker leaf-maker-btc leaf-maker-agents seqob-xmakers seqob-conf-maker seqob-samechain-fleet seqob-pureln-fleet lsp-b5b1 seqob-ln-asset seqob-ln-asset-b}
PORTS=${PORTS:-9955 9965 9966 9971 9975 9977 9978 9979 9981 9987 18200 18300 9740 9741}
MIN_MARKETS=${MIN_MARKETS:-20}
# The DEX wallet daemon (Ocean), read with its own command line from a configuration of the
# probe's (it holds no credential: the daemon listens on localhost without TLS).
OCEAN=${OCEAN:-/root/seqdex-bin/ocean}
WALLET_RPC=${WALLET_RPC:-localhost:19500}
PROBE_STATE=${PROBE_STATE:-/var/lib/seq-health-probe}
# The Arca operator's metrics (arcad's metrics_listen). Its watcher answers a coin's checkpoint
# published early within the coin's exit delay (36 hours at least), on every block and every 30 s
# without one: a watcher that has not passed for ARCA_WATCHER_MAX seconds is stuck long before that.
ARCA_METRICS=${ARCA_METRICS:-http://127.0.0.1:3536/metrics}
ARCA_WATCHER_MAX=${ARCA_WATCHER_MAX:-900}

failed=()
line() { printf '%-24s %s\n' "$1" "$2"; }
check() {   # check NAME READING PASSED(0|1)
  if [ "$3" = 0 ]; then line "$1" "$2 ok"; else line "$1" "$2 FAIL"; failed+=("$1 ($2)"); fi
}

listening=$(ss -tln | awk 'NR > 1 {sub(/.*:/, "", $4); print $4}' | sort -u)
missing=()
for p in $PORTS; do grep -qx "$p" <<<"$listening" || missing+=("$p"); done
check ports "$(( $(wc -w <<<"$PORTS") - ${#missing[@]} ))/$(wc -w <<<"$PORTS") listening${missing:+, not :${missing[*]}}" "$([ ${#missing[@]} = 0 ] && echo 0 || echo 1)"

h=$("$CLI" -datadir="$NODES/node000" getblockcount </dev/null 2>/dev/null)
check chain_height "${h:-no answer from node000}" "$([ -n "$h" ] && echo 0 || echo 1)"

# A wallet daemon can accept connections and answer none (stalled at its memory limit), which
# the port check passes: a status read with a ten-second deadline does not.
wallet_answers() {
  local d=$PROBE_STATE/ocean-cli t0 s ms
  [ -x "$OCEAN" ] || { echo "no $OCEAN"; return; }
  if [ ! -s "$d/state.json" ]; then
    mkdir -p "$d" && OCEAN_CLI_DATADIR=$d "$OCEAN" config init --rpcserver "$WALLET_RPC" --no-tls </dev/null >/dev/null 2>&1
  fi
  t0=$(date +%s%N)
  s=$(OCEAN_CLI_DATADIR=$d timeout 10 "$OCEAN" wallet status </dev/null 2>/dev/null)
  ms=$(( ($(date +%s%N) - t0) / 1000000 ))
  python3 -I -c 'import json, sys
try: d = json.loads(sys.argv[1])
except ValueError: print("no answer within 10 s"); sys.exit()
print("answered in %s ms, %s" % (sys.argv[2], "unlocked" if d.get("unlocked") else "locked"))' "$s" "$ms"
}
w=$(wallet_answers)
check wallet_answers "$w" "$(case "$w" in *unlocked) echo 0;; *) echo 1;; esac)"

wallets() { "$CLI" -datadir="$NODES/$1" listwallets </dev/null 2>/dev/null; }
w=$(wallets node000)
n=$(python3 -I -c 'import json, sys; print(len(json.load(sys.stdin)))' <<<"$w" 2>/dev/null || echo 0)
check wallets_node000 "$n loaded" "$([ "$n" -ge 4 ] && echo 0 || echo 1)"
python3 -I -c 'import json, sys; sys.exit(0 if "sbtc-bridge" in json.load(sys.stdin) else 1)' <<<"$w" 2>/dev/null; sb=$?
check sbtc_bridge_wallet "$([ $sb = 0 ] && echo loaded || echo 'not loaded on node000')" "$sb"
n=$(wallets dexnode | python3 -I -c 'import json, sys; print(len(json.load(sys.stdin)))' 2>/dev/null || echo 0)
check wallets_dexnode "$n loaded" "$([ "$n" -ge 3 ] && echo 0 || echo 1)"

m=$(curl -s --max-time 10 "$RELAY/v1/markets" | python3 -I -c 'import json, sys
try:
    m = json.load(sys.stdin)["markets"]; print(len(m), sum(1 for x in m if x.get("last_price")))
except Exception: print("0 0")')
check relay_markets "${m% *} markets, ${m#* } with a last price" "$([ "${m% *}" -ge "$MIN_MARKETS" ] && echo 0 || echo 1)"

if ! metrics=$(curl -fsS --max-time 10 "$ARCA_METRICS" 2>/dev/null) || [ -z "$metrics" ]; then
  check arca_watcher "no answer from $ARCA_METRICS" 1
else
  # Require exactly one non-negative finite number; reject malformed values and compare without truncation.
  age_status=$(awk -v max="$ARCA_WATCHER_MAX" '
    $1 == "arca_watcher_last_pass_age_seconds" {
      n++
      val = $2
    }
    END {
      if (n == 0) { print "missing"; exit }
      if (n > 1 || val !~ /^[0-9]+(\.[0-9]+)?([eE][+-]?[0-9]+)?$/) { print "invalid " val; exit }
      if (val + 0 <= max + 0) printf "ok %s\n", val; else printf "stale %s\n", val
    }
  ' <<<"$metrics")
  case "$age_status" in
    missing) check arca_watcher "not published by this arcad" 0 ;;
    ok\ *) check arca_watcher "last pass ${age_status#ok }s ago" 0 ;;
    stale\ *) check arca_watcher "last pass ${age_status#stale }s ago" 1 ;;
    *) check arca_watcher "invalid metric (${age_status#invalid })" 1 ;;
  esac
fi

for u in $UNITS; do
  s=$(systemctl is-active "$u" 2>/dev/null); s=${s:-unknown}
  check "$u" "$s" "$([ "$s" = active ] && echo 0 || echo 1)"
done

if [ ${#failed[@]} = 0 ]; then echo "GREEN: every check passed"; exit 0; fi
printf 'RED: %d failed: %s\n' "${#failed[@]}" "$(IFS=';'; echo "${failed[*]}" | sed 's/;/; /g')"
exit 1
