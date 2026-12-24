#!/usr/bin/env bash
# deploy-leaf-makers.test.sh: bin/deploy-leaf-makers.sh rehearsed in a container, as the box runs it:
# as root, with the makers' users (leafmaker, leafmakerbtc) owning their checkouts, cloned from an
# origin of commits made here, and git run as those users. A stand-in `systemctl` (SYSTEMCTL) runs
# each unit's stand-in maker with runuser as its user; the stand-in answers /health as the maker does,
# its sync and upkeep ending passes or not as the commit it runs says. Runs:
#   1. a commit every maker keeps itself on: all three move, one at a time, and pass;
#   2. pasted again: nothing moves or restarts, every maker is checked;
#   3. a commit on which the BTC maker ends no sync pass: it is put back by itself, restarted on the
#      commit it ran, and nothing after it moves;
#   4. a commit on which only the agents' maker ends no upkeep pass: the checkout it shares goes back,
#      and both makers that run from it restart on it; the BTC maker stays on the new commit;
#   5. a unit that is neither a maker nor a volume wallet runs from a maker checkout: refused before
#      anything moves;
#   6, 7. the new library's sizing of the BTC maker's store fails, or answers no sizing: its checkout
#      goes back, it is not restarted, and nothing after it moves;
#   8. a paste killed (parent PID only) during the BTC maker's sizing (before restart), then DRY=1
#      and pasted again with the same COMMIT: the sizing child does not hold the deploy lock, DRY=1
#      leaves marker and history untouched, the second paste sees the pending marker and restarts
#      every maker instead of skipping, and a third paste restarts nothing;
#   9. a paste killed during sizing on a bad commit, then pasted again: the second paste rolls back
#      to the commit the checkout ran before the first paste;
#  10. a paste killed during the agents' maker's sizing (after the BTC and main makers passed):
#      both rollback before restarting the main maker (proving PEND_RESTARTED restores it to OLD)
#      and clean recovery (leaving BTC alone while finishing the shared checkout and volume wallet);
#  11. a maker exits at once or systemctl restart returns nonzero (BTC and shared-checkout agents'
#      cases): the EXIT trap puts the checkout back, restarts affected units on OLD, and records history;
#  12. the makers' health lock is held past timeout during restart: the EXIT trap puts the checkout
#      back without restarting the untouched maker and records history;
#  13. an unexpected set -e failure after the checkout moves: the EXIT trap puts the checkout back
#      and records history;
#  14. SIGTERM to the deploy PID during sizing: interrupts promptly and rolls back via EXIT trap;
#  15. malformed pending marker: refused loudly instead of silently skipping recovery;
#  16. deploying OLD (ALLOW_BACK=1) after an interrupted OLD -> GOOD move that fails: does not
#      reverse rollback onto unfinished GOOD and keeps the pending marker.
# Needs docker; uses the node:22-bookworm image.  bin/deploy-leaf-makers.test.sh
set -euo pipefail
here=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
exec docker run --rm -i --name "deploy-leaf-makers-test-$$" -v "$here/deploy-leaf-makers.sh:/deploy.sh:ro" node:22-bookworm bash -s <<'IN'
set -euo pipefail
fail() { echo "FAIL: $*"; tail -n 5 /run/fake/*.log 2>/dev/null; ps -eo pid,user,args | grep -v ' ps ' | tail -n 12; exit 1; }
useradd -m leafmaker; useradd -m leafmakerbtc
mkdir -p /run/lock /run/fake /etc/fake-units /etc/leaf-maker /etc/leaf-maker-btc
git config --global user.email t@example.org; git config --global user.name t; git config --global init.defaultBranch main
# The origin: OLD (what runs), GOOD, BAD_BTC (the BTC maker's sync never ends a pass), BAD_AGENTS
# (the agents' maker's upkeep never ends one), each with the maker's markers and its leaves/pkg.
LIB=1111111111111111111111111111111111111111
mkdir /src && cd /src && git init -q
commit() { # $1 name, $2 behaviour json
  mkdir -p tooling/lsp leaves/pkg
  echo "$LIB" > leaves/pkg/BUILT_FROM
  printf '%s\n' "$2" > tooling/lsp/stand-in.json
  cat > tooling/lsp/leaf-maker.mjs <<'MAKER'
// stand-in maker: export function workingSizes export function roomNow export function syncStanding
import { createServer } from 'node:http'
import { existsSync, readFileSync, writeFileSync } from 'node:fs'
const cfg = JSON.parse(readFileSync(process.argv[process.argv.indexOf('--config') + 1], 'utf8'))
const how = JSON.parse(readFileSync(new URL('./stand-in.json', import.meta.url), 'utf8'))
if (process.argv.includes('--size')) {
  if (existsSync('/tmp/hold-size')) {
    const target = readFileSync('/tmp/hold-size', 'utf8').trim()
    if (!target || target === cfg.listen) {
      writeFileSync('/tmp/sizing-started', cfg.listen)
      const deadline = Date.now() + 30000
      while (existsSync('/tmp/hold-size') && Date.now() < deadline) {
        Atomics.wait(new Int32Array(new SharedArrayBuffer(4)), 0, 0, 100)
      }
    }
  }
  if (how.size === 'fail') { console.error('sizing failed: cannot read the store'); process.exit(1) }
  if (how.size === 'garbage') { console.log('not a sizing'); process.exit(0) }
  console.log(JSON.stringify({ store: { bytes: 362000000, live_coins: 640 }, took_ms: 900, steps: { refresh: { items: 640,
    refused_participations: { refused: 2089, void: 6264, expired: 43, coins_named: 127089 },
    before_items_ms: { refused_each_slice: 1, refused_each_slice_by_an_older_library: 2400, refused_read_once: 150 } } } }))
  process.exit(0)
}
if ((how.crash || []).includes(cfg.listen)) { console.error('maker exited at once'); process.exit(1) }
const t0 = Date.now(), at = (s) => s != null && !(how.never || []).includes(cfg.listen) && Date.now() - t0 >= s * 1000
const upkeepNever = (how.upkeep_never || []).includes(cfg.listen)
console.log(new Date().toISOString() + ' working coins of at most: X 1000, Y 1000')
createServer((req, res) => {
  if (req.url === '/v1/quotes') return res.end(JSON.stringify({ quotes: [{ give_asset: 'aa', want_asset: 'bb', min_give: '10000' }] }))
  if (req.url === '/v1/firm') return res.end(JSON.stringify({ swap: 'ss' }))
  if (req.url === '/v1/release') return res.end('{}')
  const sync = at(how.sync_after) ? 1 : 0, upkeep = sync && !upkeepNever && at(how.upkeep_after) ? 1 : 0
  res.end(JSON.stringify({ ok: true, version: how.name, sync: { passes: sync }, upkeep: { passes: upkeep } }))
}).listen(Number(cfg.listen.split(':')[1]), '127.0.0.1')
MAKER
  git add -A; git commit -qm "$1"; git rev-parse HEAD
}
OLD=$(commit old '{"name":"old","sync_after":1,"upkeep_after":2}')
GOOD=$(commit good '{"name":"good","sync_after":2,"upkeep_after":4}')
git checkout -q "$OLD"; git checkout -q -b bad1
BAD_BTC=$(commit bad-btc '{"name":"bad-btc","sync_after":2,"upkeep_after":4,"never":["127.0.0.1:9978"]}')
git checkout -q main; git checkout -q -b bad2
BAD_AGENTS=$(commit bad-agents '{"name":"bad-agents","sync_after":2,"upkeep_after":4,"upkeep_never":["127.0.0.1:9977"]}')
git checkout -q "$OLD"; git checkout -q -b bad3
SIZE_FAIL=$(commit size-fail '{"name":"size-fail","sync_after":2,"upkeep_after":4,"size":"fail"}')
git checkout -q "$OLD"; git checkout -q -b bad4
SIZE_GARBAGE=$(commit size-garbage '{"name":"size-garbage","sync_after":2,"upkeep_after":4,"size":"garbage"}')
git checkout -q "$OLD"; git checkout -q -b bad5
CRASH_BTC=$(commit crash-btc '{"name":"crash-btc","sync_after":2,"upkeep_after":4,"crash":["127.0.0.1:9978"]}')
git checkout -q "$OLD"; git checkout -q -b bad6
CRASH_AGENTS=$(commit crash-agents '{"name":"crash-agents","sync_after":2,"upkeep_after":4,"crash":["127.0.0.1:9977"]}')
git clone -q --bare /src /srv/origin.git; chmod -R a+rX /srv/origin.git
# On the box the origin is GitHub; here it is a directory of root's, which the makers' users may read.
git config --system --add safe.directory /srv/origin.git
for spec in /opt/leaf-maker-btc:leafmakerbtc /opt/leaf-maker:leafmaker; do
  d=${spec%%:*}; u=${spec##*:}; mkdir -p "$d"; chown "$u" "$d"
  runuser -u "$u" -- git clone -q /srv/origin.git "$d/sequentia-web-wallet"
  runuser -u "$u" -- git -C "$d/sequentia-web-wallet" checkout -q --detach "$OLD"
done
# The units: unit|checkout|user|listen|config.
cat > /etc/fake-units/list <<UNITS
leaf-maker-btc.service|/opt/leaf-maker-btc/sequentia-web-wallet|leafmakerbtc|127.0.0.1:9978|/etc/leaf-maker-btc/maker.json
leaf-maker.service|/opt/leaf-maker/sequentia-web-wallet|leafmaker|127.0.0.1:9979|/etc/leaf-maker/maker.json
leaf-maker-agents.service|/opt/leaf-maker/sequentia-web-wallet|leafmaker|127.0.0.1:9977|/etc/leaf-maker/agents.json
seqob-volume-wallet@9601.service|/opt/leaf-maker/sequentia-web-wallet|leafmaker|127.0.0.1:9601|/etc/leaf-maker/volume.json
UNITS
while IFS='|' read -r u d user listen cfg; do echo "{\"listen\":\"$listen\"}" > "$cfg"; chmod a+r "$cfg"; done < /etc/fake-units/list
cat > /usr/local/bin/fake-systemctl <<'SC'
#!/bin/bash
# A stand-in for systemctl: each unit of /etc/fake-units/list runs node on its checkout's maker, as its user.
row() { grep "^$1|" /etc/fake-units/list; }
pidf() { echo "/run/fake/$1.pid"; }
active() { local p; [ -f "$(pidf "$1")" ] || return 1; p=$(cat "$(pidf "$1")"); kill -0 "$p" 2>/dev/null || return 1; [ "$(awk '{print $3}' "/proc/$p/stat" 2>/dev/null || true)" != Z ]; }
case "$1" in
  list-units) cut -d'|' -f1 /etc/fake-units/list | sed 's/$/ loaded active running stand-in/' ;;
  show) u=${!#}; [ -f /tmp/fail-execstart ] && [ "$3" = ExecStart ] && exit 1
    IFS='|' read -r _ d _ _ cfg <<<"$(row "$u")"
    case "$3" in WorkingDirectory) echo "$d" ;; ExecStart) echo "{ path=$(command -v node) ; argv[]=$(command -v node) tooling/lsp/leaf-maker.mjs --config $cfg ; }" ;; esac ;;
  is-active) active "${!#}" ;;
  restart) u=$2; IFS='|' read -r _ d user _ cfg <<<"$(row "$u")"
    # The unit's processes are one session (setsid): stopped together, as systemd stops a unit's cgroup.
    if active "$u"; then p=$(cat "$(pidf "$u")"); kill -- -"$p"; for _ in $(seq 50); do kill -0 "$p" 2>/dev/null || break; sleep 0.1; done; fi
    if [ -f /tmp/fail-restart ] && [ "$(cat /tmp/fail-restart)" = "$u" ]; then rm -f /tmp/fail-restart; exit 1; fi
    cd "$d"; setsid runuser -u "$user" -- node tooling/lsp/leaf-maker.mjs --config "$cfg" >>"/run/fake/$u.log" 2>&1 8>&- 9>&- &
    echo $! > "$(pidf "$u")"
    sleep 0.5 ;;
  *) echo "fake-systemctl: $*" >&2; exit 1 ;;
esac
SC
chmod +x /usr/local/bin/fake-systemctl
# A stand-in for journalctl -u UNIT: what the unit's stand-in printed.
printf '#!/bin/bash\ncat "/run/fake/$2.log" 2>/dev/null\n' > /usr/local/bin/fake-journalctl; chmod +x /usr/local/bin/fake-journalctl
while IFS='|' read -r u _; do fake-systemctl restart "$u"; done < /etc/fake-units/list
sleep 2
head_of() { runuser -u "$2" -- git -C "$1" rev-parse HEAD; }
version() { curl -sf "http://$1/health" | python3 -c 'import json,sys; print(json.load(sys.stdin)["version"])'; }
run() { env SYSTEMCTL=fake-systemctl JOURNALCTL=fake-journalctl FLOOR="$OLD" LIBRARY="$LIB" SYNC_WAIT=8 UPKEEP_WAIT=12 POLL=1 COMMIT="$1" bash /deploy.sh > "/tmp/run-$2.log" 2>&1; }
BTC=/opt/leaf-maker-btc/sequentia-web-wallet MAIN=/opt/leaf-maker/sequentia-web-wallet

echo "--- 1. a good commit"
run "$GOOD" 1 || { cat /tmp/run-1.log; fail "run 1 stopped"; }
grep -q '=== done ===' /tmp/run-1.log || fail "run 1 did not end"
[ "$(head_of $BTC leafmakerbtc)" = "$GOOD" ] && [ "$(head_of $MAIN leafmaker)" = "$GOOD" ] || fail "run 1: checkouts not on GOOD"
for a in 9978 9979 9977 9601; do [ "$(version 127.0.0.1:$a)" = good ] || fail "run 1: :$a does not run GOOD"; done
grep -q 'refresh: 640 items, 8396 refused/void/expired participations' /tmp/run-1.log || fail "run 1: no sizing"
[ "$(grep -c 'answers quotes; working coins of at most' /tmp/run-1.log)" = 3 ] || { grep -E "upkeep pass|quotes|working|STOPPED" /tmp/run-1.log; fail "run 1: quotes and working coins checked"; }
[ "$(grep -c 'firm offer [123]: HTTP 200' /tmp/run-1.log)" = 3 ] || fail "run 1: firm offers timed"
[ "$(grep -c 'first upkeep pass ended' /tmp/run-1.log)" = 3 ] || fail "run 1: three makers watched"
# One at a time: each maker's restart comes after the one before it passed.
awk '/restarted on/ {print $1 " " $2}' /tmp/run-1.log
python3 - /tmp/run-1.log <<'PY' || fail "run 1: not one at a time"
import sys
l = open(sys.argv[1]).read().split('\n')
order = [x for x in l if 'restarted on' in x or 'first upkeep pass ended' in x]
seq = ['restarted' if 'restarted on' in x else 'passed' for x in order]
assert seq == ['restarted', 'passed'] * 3, seq
PY
echo "ok 1"

echo "--- 2. pasted again"
run "$GOOD" 2 || { cat /tmp/run-2.log; fail "run 2 stopped"; }
grep -q 'restarted on' /tmp/run-2.log && fail "run 2 restarted a maker"
[ "$(grep -c "not restarted" /tmp/run-2.log)" = 3 ] || { cat /tmp/run-2.log; fail "run 2: three makers left as they were"; }
echo "ok 2"

echo "--- 3. the BTC maker ends no sync pass"
# From GOOD back to BAD_BTC's base is a step back: start again from OLD for this run.
for spec in $BTC:leafmakerbtc $MAIN:leafmaker; do runuser -u "${spec##*:}" -- git -C "${spec%%:*}" checkout -q --detach "$OLD"; done
while IFS='|' read -r u _; do fake-systemctl restart "$u"; done < /etc/fake-units/list; sleep 2
if run "$BAD_BTC" 3; then cat /tmp/run-3.log; fail "run 3 should stop"; fi
cat /tmp/run-3.log | sed -n '/roll back/,$p'
grep -q 'leaf-maker-btc.service ended no sync pass within 8 s' /tmp/run-3.log || fail "run 3: the miss is not named"
grep -q 'rolled back' /tmp/run-3.log || fail "run 3: not rolled back"
[ "$(head_of $BTC leafmakerbtc)" = "$OLD" ] || fail "run 3: the BTC checkout is not back on OLD"
[ "$(version 127.0.0.1:9978)" = old ] || fail "run 3: the BTC maker does not run OLD again"
[ "$(head_of $MAIN leafmaker)" = "$OLD" ] && [ "$(version 127.0.0.1:9979)" = old ] || fail "run 3: the next maker moved"
grep -q "back to $OLD" /root/deploy-leaf-makers/history || fail "run 3: no history line"
echo "ok 3"

echo "--- 4. only the agents' maker ends no upkeep pass"
if run "$BAD_AGENTS" 4; then cat /tmp/run-4.log; fail "run 4 should stop"; fi
cat /tmp/run-4.log | sed -n '/roll back/,$p'
grep -q 'leaf-maker-agents.service ended no upkeep pass within 12 s' /tmp/run-4.log || fail "run 4: the miss is not named"
[ "$(head_of $BTC leafmakerbtc)" = "$BAD_AGENTS" ] && [ "$(version 127.0.0.1:9978)" = bad-agents ] || fail "run 4: the BTC maker should stay on the new commit"
[ "$(head_of $MAIN leafmaker)" = "$OLD" ] || fail "run 4: the shared checkout is not back on OLD"
for a in 9979 9977; do [ "$(version 127.0.0.1:$a)" = old ] || fail "run 4: :$a does not run OLD again"; done
[ "$(version 127.0.0.1:9601)" = old ] || fail "run 4: the volume wallet moved"
echo "ok 4"

back_to_old() { for spec in $BTC:leafmakerbtc $MAIN:leafmaker; do runuser -u "${spec##*:}" -- git -C "${spec%%:*}" checkout -q --detach "$OLD"; done
  while IFS='|' read -r u _; do fake-systemctl restart "$u"; done < /etc/fake-units/list; sleep 2; }
echo "--- 5. a unit that is neither a maker nor a volume wallet runs from a maker checkout"
echo "unrelated.service|$MAIN|leafmaker|127.0.0.1:9655|/etc/leaf-maker/unrelated.json" >> /etc/fake-units/list
echo '{"listen":"127.0.0.1:9655"}' > /etc/leaf-maker/unrelated.json; chmod a+r /etc/leaf-maker/unrelated.json
back_to_old
if run "$GOOD" 5; then cat /tmp/run-5.log; fail "run 5 should stop"; fi
grep -q 'unrelated.service runs from /opt/leaf-maker/sequentia-web-wallet and is neither a maker' /tmp/run-5.log || { cat /tmp/run-5.log; fail "run 5: not refused"; }
[ "$(head_of $BTC leafmakerbtc)" = "$OLD" ] && [ "$(head_of $MAIN leafmaker)" = "$OLD" ] || fail "run 5: a checkout moved"
[ "$(version 127.0.0.1:9655)" = old ] || fail "run 5: the unrelated unit restarted"
kill -- -"$(cat /run/fake/unrelated.service.pid)"; sed -i '/^unrelated.service|/d' /etc/fake-units/list
echo "ok 5"

for c in "6 $SIZE_FAIL its store's sizing failed: sizing failed: cannot read the store" "7 $SIZE_GARBAGE its store's sizing answered no sizing: not a sizing"; do
  read -r k commit why <<<"$c"
  echo "--- $k. the new library's sizing: $why"
  back_to_old
  if run "$commit" "$k"; then cat "/tmp/run-$k.log"; fail "run $k should stop"; fi
  grep -qF "leaf-maker-btc.service: $why" "/tmp/run-$k.log" || { cat "/tmp/run-$k.log"; fail "run $k: the reason is not named"; }
  grep -q 'rolled back' "/tmp/run-$k.log" || fail "run $k: not rolled back"
  grep -q 'restarted on' "/tmp/run-$k.log" && fail "run $k: a maker restarted"
  [ "$(head_of $BTC leafmakerbtc)" = "$OLD" ] && [ "$(head_of $MAIN leafmaker)" = "$OLD" ] || fail "run $k: a checkout is not on OLD"
  [ "$(version 127.0.0.1:9978)" = old ] || fail "run $k: the BTC maker does not run OLD"
  echo "ok $k"
done

no_pending() { [ -z "$(ls -A /root/deploy-leaf-makers/pending 2>/dev/null || true)" ]; }
wait_for_file() { local f=$1 n=${2:-150}; for _ in $(seq "$n"); do [ -f "$f" ] && return 0; sleep 0.1; done; return 1; }
kill_bg() { local p=$1; kill -9 -- -"$p" 2>/dev/null || kill -9 "$p" 2>/dev/null || true; wait "$p" 2>/dev/null || true; }

echo "--- 8. parent-only SIGKILL during BTC sizing, DRY=1 invariants, and second paste"
back_to_old
rm -f /tmp/hold-size /tmp/sizing-started
echo "127.0.0.1:9978" > /tmp/hold-size
setsid env SYSTEMCTL=fake-systemctl JOURNALCTL=fake-journalctl FLOOR="$OLD" LIBRARY="$LIB" SYNC_WAIT=8 UPKEEP_WAIT=12 POLL=1 COMMIT="$GOOD" bash /deploy.sh > /tmp/run-8a.log 2>&1 &
pid=$!
wait_for_file /tmp/sizing-started 150 || { kill_bg "$pid"; cat /tmp/run-8a.log; fail "run 8a: BTC sizing did not start"; }
# Kill ONLY the deploy parent PID (not the process group) while the sizing child is still alive,
# proving the child does not hold the deploy lock (FD 9).
kill -9 "$pid" 2>/dev/null || true
wait "$pid" 2>/dev/null || true
[ "$(head_of $BTC leafmakerbtc)" = "$GOOD" ] || fail "run 8a: BTC checkout did not move before kill"
[ "$(version 127.0.0.1:9978)" = old ] || fail "run 8a: BTC maker already restarted before kill"
no_pending && fail "run 8a: pending marker missing after SIGKILL"
pending_snap=$(sha256sum /root/deploy-leaf-makers/pending/*)
hist_before=$(wc -l < /root/deploy-leaf-makers/history)
env DRY=1 SYSTEMCTL=fake-systemctl JOURNALCTL=fake-journalctl FLOOR="$OLD" LIBRARY="$LIB" SYNC_WAIT=8 UPKEEP_WAIT=12 POLL=1 COMMIT="$GOOD" bash /deploy.sh > /tmp/run-8dry.log 2>&1 || { cat /tmp/run-8dry.log; fail "run 8 dry stopped"; }
grep -q 'already running' /tmp/run-8dry.log && { cat /tmp/run-8dry.log; fail "run 8 dry: sizing child leaked deploy lock"; }
grep -q 'pending from an earlier unfinished run' /tmp/run-8dry.log || { cat /tmp/run-8dry.log; fail "run 8 dry: did not report pending marker"; }
[ "$(sha256sum /root/deploy-leaf-makers/pending/*)" = "$pending_snap" ] || fail "run 8 dry: modified pending marker"
[ "$(wc -l < /root/deploy-leaf-makers/history)" = "$hist_before" ] || fail "run 8 dry: wrote to history"
[ "$(head_of $BTC leafmakerbtc)" = "$GOOD" ] && [ "$(head_of $MAIN leafmaker)" = "$OLD" ] || fail "run 8 dry: moved a checkout"
[ "$(version 127.0.0.1:9978)" = old ] || fail "run 8 dry: restarted BTC maker"
rm -f /tmp/hold-size /tmp/sizing-started
run "$GOOD" 8b || { cat /tmp/run-8b.log; fail "run 8b stopped"; }
grep -q '=== done ===' /tmp/run-8b.log || fail "run 8b did not end"
grep -q 'leaf-maker-btc.service restarted on' /tmp/run-8b.log || { cat /tmp/run-8b.log; fail "run 8b: skipped BTC restart"; }
for a in 9978 9979 9977 9601; do [ "$(version 127.0.0.1:$a)" = good ] || fail "run 8b: :$a does not run GOOD"; done
no_pending || fail "run 8b: pending marker left behind"
run "$GOOD" 8c || { cat /tmp/run-8c.log; fail "run 8c stopped"; }
grep -q 'restarted on' /tmp/run-8c.log && { cat /tmp/run-8c.log; fail "run 8c restarted a maker"; }
[ "$(grep -c 'not restarted' /tmp/run-8c.log)" = 3 ] || { cat /tmp/run-8c.log; fail "run 8c: three makers left as they were"; }
echo "ok 8"

echo "--- 9. paste killed during sizing on BAD_BTC, then pasted again rolls back to OLD"
back_to_old
rm -f /tmp/hold-size /tmp/sizing-started
echo "127.0.0.1:9978" > /tmp/hold-size
setsid env SYSTEMCTL=fake-systemctl JOURNALCTL=fake-journalctl FLOOR="$OLD" LIBRARY="$LIB" SYNC_WAIT=8 UPKEEP_WAIT=12 POLL=1 COMMIT="$BAD_BTC" bash /deploy.sh > /tmp/run-9a.log 2>&1 &
pid=$!
wait_for_file /tmp/sizing-started 150 || { kill_bg "$pid"; cat /tmp/run-9a.log; fail "run 9a: BTC sizing did not start"; }
kill_bg "$pid"
rm -f /tmp/hold-size /tmp/sizing-started
[ "$(head_of $BTC leafmakerbtc)" = "$BAD_BTC" ] || fail "run 9a: BTC checkout did not move"
[ "$(version 127.0.0.1:9978)" = old ] || fail "run 9a: BTC maker already restarted"
hist_before=$(wc -l < /root/deploy-leaf-makers/history)
if run "$BAD_BTC" 9b; then cat /tmp/run-9b.log; fail "run 9b should stop"; fi
grep -q 'rolled back' /tmp/run-9b.log || { cat /tmp/run-9b.log; fail "run 9b: not rolled back"; }
[ "$(head_of $BTC leafmakerbtc)" = "$OLD" ] || fail "run 9b: BTC checkout not back on OLD"
[ "$(version 127.0.0.1:9978)" = old ] || fail "run 9b: BTC maker does not run OLD"
tail -n +"$((hist_before + 1))" /root/deploy-leaf-makers/history | grep -q "back to $OLD" || fail "run 9b: no history rollback line"
no_pending || fail "run 9b: pending marker left behind"
echo "ok 9"

echo "--- 10a. shared checkout killed during agents' sizing, then fails before restarting leaf-maker -> rolls back leaf-maker too"
back_to_old
rm -f /tmp/hold-size /tmp/sizing-started
echo "127.0.0.1:9977" > /tmp/hold-size
setsid env SYSTEMCTL=fake-systemctl JOURNALCTL=fake-journalctl FLOOR="$OLD" LIBRARY="$LIB" SYNC_WAIT=8 UPKEEP_WAIT=12 POLL=1 COMMIT="$GOOD" bash /deploy.sh > /tmp/run-10a.log 2>&1 &
pid=$!
wait_for_file /tmp/sizing-started 400 || { kill_bg "$pid"; cat /tmp/run-10a.log; fail "run 10a: agents sizing did not start"; }
kill_bg "$pid"
rm -f /tmp/hold-size /tmp/sizing-started
[ "$(head_of $BTC leafmakerbtc)" = "$GOOD" ] && [ "$(version 127.0.0.1:9978)" = good ] || fail "run 10a: BTC did not finish before kill"
[ "$(head_of $MAIN leafmaker)" = "$GOOD" ] && [ "$(version 127.0.0.1:9979)" = good ] || fail "run 10a: leaf-maker did not finish before kill"
[ "$(version 127.0.0.1:9977)" = old ] && [ "$(version 127.0.0.1:9601)" = old ] || fail "run 10a: agents or volume wallet already moved"
touch /tmp/fail-execstart
if run "$GOOD" 10rb; then rm -f /tmp/fail-execstart; cat /tmp/run-10rb.log; fail "run 10rb should stop"; fi
rm -f /tmp/fail-execstart
grep -q 'rolled back' /tmp/run-10rb.log || { cat /tmp/run-10rb.log; fail "run 10rb: not rolled back"; }
[ "$(head_of $BTC leafmakerbtc)" = "$GOOD" ] && [ "$(version 127.0.0.1:9978)" = good ] || fail "run 10rb: BTC should stay on GOOD"
[ "$(head_of $MAIN leafmaker)" = "$OLD" ] || fail "run 10rb: MAIN not back on OLD"
[ "$(version 127.0.0.1:9979)" = old ] || fail "run 10rb: previously restarted leaf-maker not rolled back to OLD"
[ "$(version 127.0.0.1:9977)" = old ] && [ "$(version 127.0.0.1:9601)" = old ] || fail "run 10rb: agents or volume wallet moved"
no_pending || fail "run 10rb: pending marker left behind"
echo "ok 10a"

echo "--- 10b. shared checkout killed during agents' sizing, then pasted again finishes cleanly"
back_to_old
rm -f /tmp/hold-size /tmp/sizing-started
echo "127.0.0.1:9977" > /tmp/hold-size
setsid env SYSTEMCTL=fake-systemctl JOURNALCTL=fake-journalctl FLOOR="$OLD" LIBRARY="$LIB" SYNC_WAIT=8 UPKEEP_WAIT=12 POLL=1 COMMIT="$GOOD" bash /deploy.sh > /tmp/run-10c.log 2>&1 &
pid=$!
wait_for_file /tmp/sizing-started 400 || { kill_bg "$pid"; cat /tmp/run-10c.log; fail "run 10c: agents sizing did not start"; }
kill_bg "$pid"
rm -f /tmp/hold-size /tmp/sizing-started
run "$GOOD" 10b || { cat /tmp/run-10b.log; fail "run 10b stopped"; }
grep -q '=== done ===' /tmp/run-10b.log || fail "run 10b did not end"
grep -q 'leaf-maker-btc.service: its checkout did not move, not restarted' /tmp/run-10b.log || { cat /tmp/run-10b.log; fail "run 10b: BTC maker should not have restarted"; }
for a in 9978 9979 9977 9601; do [ "$(version 127.0.0.1:$a)" = good ] || fail "run 10b: :$a does not run GOOD"; done
no_pending || fail "run 10b: pending marker left behind"
echo "ok 10b"

echo "--- 11a. BTC maker exits at once on restart: EXIT trap puts checkout back and restarts it"
back_to_old
hist_before=$(wc -l < /root/deploy-leaf-makers/history)
if env SYSTEMCTL=fake-systemctl JOURNALCTL=fake-journalctl FLOOR="$OLD" LIBRARY="$LIB" SYNC_WAIT=8 UPKEEP_WAIT=12 POLL=1 RESTART_WAIT=2 COMMIT="$CRASH_BTC" bash /deploy.sh > /tmp/run-11a.log 2>&1; then
  cat /tmp/run-11a.log; fail "run 11a should stop"
fi
grep -q 'leaf-maker-btc.service did not come back after its restart' /tmp/run-11a.log || { cat /tmp/run-11a.log; fail "run 11a: restart failure not named"; }
grep -q 'rolled back' /tmp/run-11a.log || { cat /tmp/run-11a.log; fail "run 11a: not rolled back"; }
[ "$(head_of $BTC leafmakerbtc)" = "$OLD" ] || fail "run 11a: BTC checkout not back on OLD"
fake-systemctl is-active --quiet leaf-maker-btc.service || fail "run 11a: BTC maker left stopped"
[ "$(version 127.0.0.1:9978)" = old ] || fail "run 11a: BTC maker does not run OLD"
[ "$(head_of $MAIN leafmaker)" = "$OLD" ] && [ "$(version 127.0.0.1:9979)" = old ] || fail "run 11a: MAIN moved"
tail -n +"$((hist_before + 1))" /root/deploy-leaf-makers/history | grep -q "back to $OLD" || fail "run 11a: no history rollback line"
no_pending || fail "run 11a: pending marker left behind"
echo "ok 11a"

echo "--- 11b. agents' maker exits at once on restart: shared checkout and both makers go back"
back_to_old
hist_before=$(wc -l < /root/deploy-leaf-makers/history)
if env SYSTEMCTL=fake-systemctl JOURNALCTL=fake-journalctl FLOOR="$OLD" LIBRARY="$LIB" SYNC_WAIT=8 UPKEEP_WAIT=12 POLL=1 RESTART_WAIT=2 COMMIT="$CRASH_AGENTS" bash /deploy.sh > /tmp/run-11b.log 2>&1; then
  cat /tmp/run-11b.log; fail "run 11b should stop"
fi
grep -q 'leaf-maker-agents.service did not come back after its restart' /tmp/run-11b.log || { cat /tmp/run-11b.log; fail "run 11b: restart failure not named"; }
grep -q 'rolled back' /tmp/run-11b.log || { cat /tmp/run-11b.log; fail "run 11b: not rolled back"; }
[ "$(head_of $BTC leafmakerbtc)" = "$CRASH_AGENTS" ] && [ "$(version 127.0.0.1:9978)" = crash-agents ] || fail "run 11b: BTC maker should stay on new commit"
[ "$(head_of $MAIN leafmaker)" = "$OLD" ] || fail "run 11b: shared checkout not back on OLD"
for u in leaf-maker.service leaf-maker-agents.service; do fake-systemctl is-active --quiet "$u" || fail "run 11b: $u left stopped"; done
for a in 9979 9977 9601; do [ "$(version 127.0.0.1:$a)" = old ] || fail "run 11b: :$a does not run OLD"; done
tail -n +"$((hist_before + 1))" /root/deploy-leaf-makers/history | grep -q "$MAIN back to $OLD" || fail "run 11b: no history rollback line"
no_pending || fail "run 11b: pending marker left behind"
echo "ok 11b"

echo "--- 11c. nonzero systemctl restart exit: EXIT trap puts checkout back and restarts unit"
back_to_old
hist_before=$(wc -l < /root/deploy-leaf-makers/history)
echo "leaf-maker-btc.service" > /tmp/fail-restart
if run "$GOOD" 11c; then
  rm -f /tmp/fail-restart; cat /tmp/run-11c.log; fail "run 11c should stop"
fi
rm -f /tmp/fail-restart
grep -q 'leaf-maker-btc.service failed to restart' /tmp/run-11c.log || { cat /tmp/run-11c.log; fail "run 11c: restart exit failure not named"; }
grep -q 'rolled back' /tmp/run-11c.log || { cat /tmp/run-11c.log; fail "run 11c: not rolled back"; }
[ "$(head_of $BTC leafmakerbtc)" = "$OLD" ] || fail "run 11c: BTC checkout not back on OLD"
fake-systemctl is-active --quiet leaf-maker-btc.service || fail "run 11c: BTC maker left stopped"
[ "$(version 127.0.0.1:9978)" = old ] || fail "run 11c: BTC maker does not run OLD"
tail -n +"$((hist_before + 1))" /root/deploy-leaf-makers/history | grep -q "back to $OLD" || fail "run 11c: no history rollback line"
no_pending || fail "run 11c: pending marker left behind"
echo "ok 11c"

echo "--- 12. health lock timeout during restart: EXIT trap puts checkout back without restarting"
back_to_old
hist_before=$(wc -l < /root/deploy-leaf-makers/history)
rm -f /tmp/lock-held; touch /tmp/lock-hold
( exec 7>>/run/lock/seqob-liquidity-health.lock; flock 7; touch /tmp/lock-held; while [ -f /tmp/lock-hold ]; do sleep 0.1; done ) &
lock_pid=$!
wait_for_file /tmp/lock-held 50 || fail "run 12: could not acquire health lock"
if env SYSTEMCTL=fake-systemctl JOURNALCTL=fake-journalctl FLOOR="$OLD" LIBRARY="$LIB" SYNC_WAIT=8 UPKEEP_WAIT=12 POLL=1 HEALTH_LOCK_WAIT=1 COMMIT="$GOOD" bash /deploy.sh > /tmp/run-12.log 2>&1; then
  rm -f /tmp/lock-hold /tmp/lock-held; wait "$lock_pid" 2>/dev/null || true
  cat /tmp/run-12.log; fail "run 12 should stop"
fi
rm -f /tmp/lock-hold /tmp/lock-held; wait "$lock_pid" 2>/dev/null || true
grep -q 'held /run/lock/seqob-liquidity-health.lock' /tmp/run-12.log || { cat /tmp/run-12.log; fail "run 12: lock timeout not named"; }
grep -q 'rolled back' /tmp/run-12.log || { cat /tmp/run-12.log; fail "run 12: not rolled back"; }
grep -q 'restarted on' /tmp/run-12.log && { cat /tmp/run-12.log; fail "run 12: BTC maker should not have restarted"; }
[ "$(head_of $BTC leafmakerbtc)" = "$OLD" ] && [ "$(version 127.0.0.1:9978)" = old ] || fail "run 12: BTC not back on OLD"
[ "$(head_of $MAIN leafmaker)" = "$OLD" ] || fail "run 12: MAIN moved"
tail -n +"$((hist_before + 1))" /root/deploy-leaf-makers/history | grep -q "back to $OLD" || fail "run 12: no history rollback line"
no_pending || fail "run 12: pending marker left behind"
echo "ok 12"

echo "--- 13. unexpected set -e failure after checkout moves: EXIT trap puts checkout back"
back_to_old
hist_before=$(wc -l < /root/deploy-leaf-makers/history)
touch /tmp/fail-execstart
if run "$GOOD" 13; then
  rm -f /tmp/fail-execstart; cat /tmp/run-13.log; fail "run 13 should stop"
fi
rm -f /tmp/fail-execstart
grep -q 'unexpected failure' /tmp/run-13.log || { cat /tmp/run-13.log; fail "run 13: unexpected failure not logged"; }
grep -q 'rolled back' /tmp/run-13.log || { cat /tmp/run-13.log; fail "run 13: not rolled back"; }
[ "$(head_of $BTC leafmakerbtc)" = "$OLD" ] && [ "$(version 127.0.0.1:9978)" = old ] || fail "run 13: BTC not back on OLD"
[ "$(head_of $MAIN leafmaker)" = "$OLD" ] || fail "run 13: MAIN moved"
tail -n +"$((hist_before + 1))" /root/deploy-leaf-makers/history | grep -q "back to $OLD" || fail "run 13: no history rollback line"
no_pending || fail "run 13: pending marker left behind"
echo "ok 13"

echo "--- 14. SIGTERM to deploy PID during sizing: interrupts promptly and rolls back via EXIT trap"
back_to_old
hist_before=$(wc -l < /root/deploy-leaf-makers/history)
rm -f /tmp/hold-size /tmp/sizing-started
echo "127.0.0.1:9978" > /tmp/hold-size
setsid env SYSTEMCTL=fake-systemctl JOURNALCTL=fake-journalctl FLOOR="$OLD" LIBRARY="$LIB" SYNC_WAIT=8 UPKEEP_WAIT=12 POLL=1 COMMIT="$GOOD" bash /deploy.sh > /tmp/run-14.log 2>&1 &
pid=$!
wait_for_file /tmp/sizing-started 150 || { kill_bg "$pid"; cat /tmp/run-14.log; fail "run 14: BTC sizing did not start"; }
t0=$(date +%s)
kill -TERM "$pid" 2>/dev/null || true
wait "$pid" 2>/dev/null || true
elapsed=$(( $(date +%s) - t0 ))
rm -f /tmp/hold-size /tmp/sizing-started
[ "$elapsed" -lt 10 ] || { cat /tmp/run-14.log; fail "run 14: SIGTERM took ${elapsed}s instead of interrupting sizing promptly"; }
grep -q 'interrupted (SIGTERM)' /tmp/run-14.log || { cat /tmp/run-14.log; fail "run 14: SIGTERM not named"; }
grep -q 'rolled back' /tmp/run-14.log || { cat /tmp/run-14.log; fail "run 14: not rolled back"; }
[ "$(head_of $BTC leafmakerbtc)" = "$OLD" ] && [ "$(version 127.0.0.1:9978)" = old ] || fail "run 14: BTC not back on OLD"
tail -n +"$((hist_before + 1))" /root/deploy-leaf-makers/history | grep -q "back to $OLD" || fail "run 14: no history rollback line"
no_pending || fail "run 14: pending marker left behind"
echo "ok 14"

echo "--- 15. malformed pending marker: refused loudly instead of silently skipping recovery"
back_to_old
runuser -u leafmakerbtc -- git -C "$BTC" checkout -q --detach "$GOOD"
btc_key=$(printf '%s' "$BTC" | sha256sum | cut -c1-16)
mkdir -p /root/deploy-leaf-makers/pending
: > "/root/deploy-leaf-makers/pending/$btc_key.pending"
if run "$GOOD" 15; then
  rm -f "/root/deploy-leaf-makers/pending/$btc_key.pending"
  cat /tmp/run-15.log; fail "run 15 should refuse malformed pending marker"
fi
rm -f "/root/deploy-leaf-makers/pending/$btc_key.pending"
grep -q 'unreadable or malformed' /tmp/run-15.log || { cat /tmp/run-15.log; fail "run 15: malformed marker not named"; }
echo "ok 15"

echo "--- 16. deploying OLD (ALLOW_BACK=1) after interrupted OLD -> GOOD failure does not revert to GOOD"
back_to_old
rm -f /tmp/hold-size /tmp/sizing-started
echo "127.0.0.1:9978" > /tmp/hold-size
setsid env SYSTEMCTL=fake-systemctl JOURNALCTL=fake-journalctl FLOOR="$OLD" LIBRARY="$LIB" SYNC_WAIT=8 UPKEEP_WAIT=12 POLL=1 COMMIT="$GOOD" bash /deploy.sh > /tmp/run-16a.log 2>&1 &
pid=$!
wait_for_file /tmp/sizing-started 150 || { kill_bg "$pid"; cat /tmp/run-16a.log; fail "run 16a: BTC sizing did not start"; }
kill_bg "$pid"
rm -f /tmp/hold-size /tmp/sizing-started
touch /tmp/fail-execstart
if env ALLOW_BACK=1 SYSTEMCTL=fake-systemctl JOURNALCTL=fake-journalctl FLOOR="$OLD" LIBRARY="$LIB" SYNC_WAIT=8 UPKEEP_WAIT=12 POLL=1 COMMIT="$OLD" bash /deploy.sh > /tmp/run-16b.log 2>&1; then
  rm -f /tmp/fail-execstart; cat /tmp/run-16b.log; fail "run 16b should stop"
fi
rm -f /tmp/fail-execstart
[ "$(head_of $BTC leafmakerbtc)" = "$OLD" ] || { cat /tmp/run-16b.log; fail "run 16b: reversed rollback onto unfinished GOOD"; }
no_pending && fail "run 16b: cleared pending marker despite failure"
env ALLOW_BACK=1 SYSTEMCTL=fake-systemctl JOURNALCTL=fake-journalctl FLOOR="$OLD" LIBRARY="$LIB" SYNC_WAIT=8 UPKEEP_WAIT=12 POLL=1 COMMIT="$OLD" bash /deploy.sh > /tmp/run-16c.log 2>&1 || { cat /tmp/run-16c.log; fail "run 16c stopped"; }
[ "$(head_of $BTC leafmakerbtc)" = "$OLD" ] && [ "$(version 127.0.0.1:9978)" = old ] || fail "run 16c: BTC not settled on OLD"
no_pending || fail "run 16c: pending marker left behind"
echo "ok 16"
echo "PASS"
IN
