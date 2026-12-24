#!/usr/bin/env bash
# deploy-leaf-makers.sh: the one way the leaf makers move to a web wallet commit. One maker at a
# time: it moves that maker's checkout, restarts that maker alone and reads its /health until the
# maker has ended a sync pass and an upkeep pass and says it is ok; a maker that misses either in
# its time is put back, by the script, on the commit it ran and restarted again, and the script
# stops there, before the next maker. Run as root on the box:
#
#   ssh seq 'COMMIT=<web wallet commit> LIBRARY=<arca commit of its leaves/pkg> bash -s' < bin/deploy-leaf-makers.sh
#   ssh seq 'DRY=1 COMMIT=<…> LIBRARY=<…> bash -s' < bin/deploy-leaf-makers.sh      # the checks only
#
# The wallets it touches, by restarting the units that run them (it moves no coin itself): the
# makers' own wallets leaf-maker-btc-usdx (leaf-maker-btc.service), leaf-maker-usdx-eurx
# (leaf-maker.service) and leaf-maker-agents (leaf-maker-agents.service), and the volume wallets whose
# units run from a maker checkout (seqob-volume-wallet@*), restarted once every maker passed.
#
# Before a checkout moves: COMMIT must contain what the checkout runs now (ALLOW_BACK=1 for a
# deliberate rollback) and web FLOOR; its leaves/pkg must be built from LIBRARY; its maker must keep
# working coins, size quotes on a pass's room and stop quoting when its sync ends no pass
# (syncStanding); the tracked files must be unmodified; and no unit may run from a maker checkout
# but the makers named in MAKERS and the volume wallets (OTHER_UNITS). After a checkout moves and
# before its maker restarts, the new library sizes that maker's store (`--size`, from a private
# copy; nothing is written to the store): what a pass in slices will cost there. A sizing that
# fails or answers no sizing stops that maker and puts its checkout back (SIZE=0 skips it).
#
# The order: the BTC maker (its own checkout), then the leaf maker, then the agents' maker (both run
# from /opt/leaf-maker). Each must, from its restart, end its first sync pass within SYNC_WAIT
# seconds (300) and its first upkeep pass within UPKEEP_WAIT (900), with /health ok. When the
# agents' maker misses, the checkout it shares goes back and the leaf maker restarts on it too.
# Every move and every step back is written to /root/deploy-leaf-makers/history. Before a checkout
# moves, a pending marker is written under /root/deploy-leaf-makers/pending/ and cleared only once
# every maker of that checkout passes (or after a rollback succeeds). If a restart fails or the
# script exits unexpectedly while a checkout is pending, the EXIT trap puts that checkout back on
# its previous commit and restarts any units already restarted from it. If an earlier run was killed
# before its EXIT trap could run, pasting again sees the pending marker and still sizes, restarts
# and watches that checkout's makers (rolling back to its previous commit if any misses). Safe to
# paste again: a checkout at COMMIT with no pending marker is left, and its makers are restarted
# only when it moved (FORCE_RESTART=1 restarts them), but checked all the same. 10 to 40 minutes.
set -Eeuo pipefail
STOP_WHY=""
TMPF=""
TMPF_OUT=""
CHILD_PID=""
RESTART_AT=0
MISSED=""
declare -A PREV=() MOVED=() RESTARTED=() USER_OF=() PENDING_THIS_RUN=() WAS_PENDING=() DIR_MAKERS_TOTAL=() DIR_MAKERS_DONE=()
on_err() {
  [ "$BASH_SUBSHELL" = 0 ] || return 0
  STOP_WHY="unexpected failure at line $1: $2"
  printf '\nSTOPPED in step "%s": %s\n' "${STEP:-start}" "$STOP_WHY" >&2
}
trap 'on_err "$LINENO" "$BASH_COMMAND"' ERR
: "${COMMIT:?name the web wallet commit: COMMIT=<40-character id>}"
: "${LIBRARY:?name the arca commit its leaves/pkg was built from: LIBRARY=<40-character id>}"
[[ "$COMMIT" =~ ^[0-9a-f]{40}$ ]] || { echo "COMMIT is not a full commit id: $COMMIT"; exit 1; }
[[ "$LIBRARY" =~ ^[0-9a-f]{40}$ ]] || { echo "LIBRARY is not a full commit id: $LIBRARY"; exit 1; }
: "${FLOOR:=7c91c5971f1d2d2a2ce540a92596d555f103a9f9}"   # web main with BX2's record fixes, which the volume wallets need
: "${SYNC_WAIT:=300}"       # seconds from a maker's restart to the end of its first sync pass
: "${UPKEEP_WAIT:=900}"     # seconds from its restart to the end of its first upkeep pass
: "${POLL:=5}"              # seconds between two readings of /health
: "${HEALTH_LOCK_WAIT:=900}" # seconds to wait for the makers' health run's lock before a restart
: "${RESTART_WAIT:=30}"     # seconds to wait for a unit to become active after its restart
: "${SIZE:=1}"              # 0: the new library does not size the stores first (else a sizing that fails stops that maker)
: "${OTHER_UNITS:=seqob-volume-wallet@*.service}"   # the only other units that may run from a maker checkout
# unit|checkout|its user|its address, in the order they move.
: "${MAKERS:=leaf-maker-btc.service|/opt/leaf-maker-btc/sequentia-web-wallet|leafmakerbtc|127.0.0.1:9978 leaf-maker.service|/opt/leaf-maker/sequentia-web-wallet|leafmaker|127.0.0.1:9979 leaf-maker-agents.service|/opt/leaf-maker/sequentia-web-wallet|leafmaker|127.0.0.1:9977}"
: "${STATE:=/root/deploy-leaf-makers}"
: "${LOCK:=/run/lock/deploy-leaf-makers.lock}"
: "${SYSTEMCTL:=systemctl}"
: "${JOURNALCTL:=journalctl}"
: "${HEALTH_LOCK:=/run/lock/seqob-liquidity-health.lock}"   # the makers' health run's: held while a maker restarts
: "${FIRM_AT:=127.0.0.1:9979}"   # the maker whose firm offers are timed at the end
exec 9>"$LOCK"; flock -n 9 || { echo "already running"; exit 0; }
step() { STEP="$1"; printf '\n=== %s === %s\n' "$1" "$(date -u +%H:%M:%SZ)"; }
say()  { printf '  %s\n' "$*"; }
die()  { STOP_WHY="$*"; printf '\nSTOPPED in step "%s": %s\n' "${STEP:-start}" "$*" >&2; exit 1; }
# git in a checkout, as `user`, told the checkout is safe.
g() { local dir=$1 user=$2; shift 2
  runuser -u "$user" -- git -c safe.directory="$dir" -c http.version=HTTP/1.1 -C "$dir" "$@"; }
# The checkouts, once each, in the makers' order.
checkouts() { local seen="" m dir; for m in $MAKERS; do IFS='|' read -r _ dir _ _ <<<"$m"; case " $seen " in *" $dir "*) ;; *) seen="$seen $dir"; echo "$dir";; esac; done; }
# The units of a checkout among the makers, and every other unit running from it.
units_of() { local dir=$1 u list wd
  list=$($SYSTEMCTL list-units --type=service --no-legend --plain) || return 1
  for u in $(awk '{print $1}' <<<"$list"); do
    wd=$($SYSTEMCTL show -p WorkingDirectory --value "$u") || return 1
    [ "$wd" = "$dir" ] && echo "$u"
  done
  return 0; }
is_maker_of() { local u=$1 dir=$2 m mu md
  for m in $MAKERS; do IFS='|' read -r mu md _ _ <<<"$m"; [ "$mu" = "$u" ] && [ "$md" = "$dir" ] && return 0; done; return 1; }
other_units_of() { local dir=$1 u list out=""
  list=$(units_of "$dir") || return 1
  for u in $list; do is_maker_of "$u" "$dir" || out="${out:+$out }$u"; done
  printf '%s' "$out"; }
# Durable pending markers under $STATE/pending/, keyed by checkout path.
pending_key() { printf '%s' "$1" | sha256sum | cut -c1-16; }
pending_file() { printf '%s/pending/%s.pending' "$STATE" "$(pending_key "$1")"; }
pending_other_file() { printf '%s/pending/%s.other' "$STATE" "$(pending_key "$1")"; }
# -> 0 valid marker, 1 no marker, 2 marker exists but is unreadable or malformed.
read_pending() { local dir=$1 f k v
  PEND_DIR="" PEND_PREV="" PEND_RESTARTED=""
  f=$(pending_file "$dir"); [ -e "$f" ] || return 1
  [ -f "$f" ] && [ -r "$f" ] || return 2
  while IFS='=' read -r k v; do
    case "$k" in
      dir) PEND_DIR=$v ;;
      prev) PEND_PREV=$v ;;
      restarted) PEND_RESTARTED=$v ;;
    esac
  done < "$f" || return 2
  [ "$PEND_DIR" = "$dir" ] && [[ "$PEND_PREV" =~ ^[0-9a-f]{40}$ ]] || return 2
  return 0; }
write_pending() { local dir=$1 user=$2 prev=$3 to=$4 restarted=${5:-} f tmp
  install -d -m 700 "$STATE/pending" || return 1
  f=$(pending_file "$dir"); tmp="$f.tmp.$$"
  if ! {
    printf 'dir=%s\n' "$dir"
    printf 'user=%s\n' "$user"
    printf 'prev=%s\n' "$prev"
    printf 'to=%s\n' "$to"
    printf 'at=%s\n' "$(date -u +%FT%TZ)"
    printf 'restarted=%s\n' "$restarted"
  } > "$tmp"; then rm -f "$tmp"; return 1; fi
  mv -f "$tmp" "$f" || { rm -f "$tmp"; return 1; }; }
clear_pending() { rm -f "$(pending_file "$1")"; }
write_pending_other() { local dir=$1 to=$2 units=$3 f tmp
  install -d -m 700 "$STATE/pending" || return 1
  f=$(pending_other_file "$dir"); tmp="$f.tmp.$$"
  if ! printf 'dir=%s\nto=%s\nat=%s\nunits=%s\n' "$dir" "$to" "$(date -u +%FT%TZ)" "$units" > "$tmp"; then
    rm -f "$tmp"; return 1
  fi
  mv -f "$tmp" "$f" || { rm -f "$tmp"; return 1; }; }
# -> 0 valid marker, 1 no marker, 2 marker exists but is unreadable or malformed.
read_pending_other() { local dir=$1 f k v pdir=""
  PEND_OTHER_UNITS=""
  f=$(pending_other_file "$dir"); [ -e "$f" ] || return 1
  [ -f "$f" ] && [ -r "$f" ] || return 2
  while IFS='=' read -r k v; do
    case "$k" in
      dir) pdir=$v ;;
      units) PEND_OTHER_UNITS=$v ;;
    esac
  done < "$f" || return 2
  [ "$pdir" = "$dir" ] && [ -n "$PEND_OTHER_UNITS" ] || return 2
  return 0; }
clear_pending_other() { rm -f "$(pending_other_file "$1")"; }
add_restarted() { local dir=$1 u=$2
  case " ${RESTARTED[$dir]:-} " in *" $u "*) return 0 ;; esac
  RESTARTED[$dir]="${RESTARTED[$dir]:+${RESTARTED[$dir]} }$u"; }
restart_unit() { local u=$1 track_dir=${2:-} rc=0 prev_restarted=""
  RESTART_ERR=""
  # No refill of the makers' health run moves coins while a maker restarts: its lock, for this step.
  exec 8>>"$HEALTH_LOCK"
  if ! flock -w "$HEALTH_LOCK_WAIT" 8; then
    exec 8>&-
    RESTART_ERR="the makers' health run held $HEALTH_LOCK for $HEALTH_LOCK_WAIT s"
    return 1
  fi
  if [ -n "$track_dir" ]; then
    prev_restarted="${RESTARTED[$track_dir]:-}"
    add_restarted "$track_dir" "$u"
    if [ -n "${PENDING_THIS_RUN[$track_dir]:-}" ]; then
      if ! write_pending "$track_dir" "${USER_OF[$track_dir]}" "${PREV[$track_dir]}" "$COMMIT" "${RESTARTED[$track_dir]}"; then
        RESTARTED[$track_dir]="$prev_restarted"
        exec 8>&-
        RESTART_ERR="could not record pending state for $track_dir"
        return 1
      fi
    fi
  fi
  RESTART_AT=$(date +%s)
  $SYSTEMCTL restart "$u" 9>&- || rc=$?
  exec 8>&-
  if [ "$rc" != 0 ]; then
    RESTART_ERR="$u failed to restart (exit $rc)"
    return 1
  fi
  for _ in $(seq "$RESTART_WAIT"); do $SYSTEMCTL is-active --quiet "$u" && return 0; sleep 1 9>&-; done
  RESTART_ERR="$u did not come back after its restart"
  return 1; }
restart() { restart_unit "$1" "${2:-}" || die "$RESTART_ERR"; }
# /health of the maker at `addr` as "ok sync-passes upkeep-passes why", or "none".
health() { local h
  h=$(curl -sf --max-time 10 "http://$1/health" 2>/dev/null) || { echo none; return; }
  python3 -I -c 'import json,sys; h=json.loads(sys.argv[1]); print("%s %s %s %s" % (str(h.get("ok")).lower(), (h.get("sync") or {}).get("passes", 0), (h.get("upkeep") or {}).get("passes", 0), (h.get("why") or "-").replace(" ", "_")))' "$h" 2>/dev/null || echo none; }
# Waits for the maker of `unit` at `addr` to end a sync pass within SYNC_WAIT and an upkeep pass
# within UPKEEP_WAIT of `since`, and to say ok. Sets MISSED to empty or the reason it missed.
watch() { local unit=$1 addr=$2 since=$3 now ok sp up why synced="" code j l
  MISSED=""
  while :; do
    now=$(date +%s)
    $SYSTEMCTL is-active --quiet "$unit" || { MISSED="$unit stopped running"; return 0; }
    read -r ok sp up why <<<"$(health "$addr")"
    if [ "$ok" != none ] && [ "${sp:-0}" -ge 1 ] && [ -z "$synced" ]; then synced=$((now - since)); say "$unit: first sync pass ended within ${synced} s" >&2; fi
    if [ -n "$synced" ] && [ "${up:-0}" -ge 1 ]; then
      if [ "$ok" = true ]; then
        say "$unit: first upkeep pass ended within $((now - since)) s; /health ok" >&2
        # What the makers' deploy always checked: quotes answered, a working-coin size logged, and
        # a library that cuts a refresh into pieces.
        code=$(curl -s -o /dev/null -w '%{http_code}' --max-time 10 "http://$addr/v1/quotes" || true)
        [ "$code" = 200 ] || { MISSED="$unit does not answer its quotes (HTTP ${code:-none})"; return 0; }
        j=$($JOURNALCTL -u "$unit" --since "@$since" --no-pager -o cat 2>/dev/null || true)
        grep -q 'does not cut a refresh into pieces' <<<"$j" && { MISSED="$unit's library does not cut a refresh into pieces"; return 0; }
        l=$(grep -E 'working coins of at most' <<<"$j" | tail -n 1 | cut -c1-200 || true)
        [ -n "$l" ] || { MISSED="$unit logged no working-coin size since its restart"; return 0; }
        say "$unit: answers quotes; ${l#* }" >&2
        return 0
      fi
      MISSED="$unit's /health is not ok: ${why//_/ }"; return 0
    fi
    [ -z "$synced" ] && [ $((now - since)) -gt "$SYNC_WAIT" ] && { MISSED="$unit ended no sync pass within $SYNC_WAIT s (/health: ${ok:-none}, ${why//_/ })"; return 0; }
    [ $((now - since)) -gt "$UPKEEP_WAIT" ] && { MISSED="$unit ended no upkeep pass within $UPKEEP_WAIT s (/health: ${ok:-none})"; return 0; }
    sleep "$POLL" 9>&- &
    CHILD_PID=$!
    wait "$CHILD_PID" 2>/dev/null || true
    CHILD_PID=""
  done; }
# Puts `dir` back on `prev` and restarts `units` (the ones restarted from it).
# Returns 0 when the checkout, history, markers and every restarted unit settled back on `prev`,
# or 1 if any step failed (keeping the pending marker on disk when rollback did not settle).
roll_back_dir() { local dir=$1 user=$2 prev=$3 why=$4 u rb_ok=1; shift 4
  step "roll back $dir"
  say "$why"
  if ! g "$dir" "$user" checkout --quiet --detach "$prev"; then
    say "could not put $dir back on ${prev:0:9}" >&2
    unset 'PENDING_THIS_RUN[$dir]'
    return 1
  fi
  if ! printf '%s %s back to %s: %s\n' "$(date -u +%FT%TZ)" "$dir" "$prev" "$why" >> "$STATE/history"; then
    say "could not record rollback in $STATE/history" >&2
    rb_ok=0
  fi
  for u in "$@"; do
    if restart_unit "$u"; then
      say "$u restarted on $(g "$dir" "$user" log -1 --format='%h %s')"
    else
      say "could not restart $u on ${prev:0:9}: $RESTART_ERR" >&2
      rb_ok=0
    fi
  done
  unset 'PENDING_THIS_RUN[$dir]'
  if [ "$rb_ok" = 1 ]; then
    if ! clear_pending "$dir" || ! clear_pending_other "$dir"; then
      say "could not clear pending marker for $dir" >&2
      return 1
    fi
    return 0
  fi
  return 1; }
# Puts `dir` back on `prev` and restarts `units` (the ones this script restarted from it), then stops.
roll_back() { local dir=$1 user=$2 prev=$3 why=$4; shift 4
  if [ "${WAS_PENDING[$dir]:-0}" = 1 ] && [ "$prev" = "$COMMIT" ]; then
    unset 'PENDING_THIS_RUN[$dir]'
    die "cannot roll back $dir after: $why (already on prior commit ${prev:0:9}; keeping pending marker)"
  fi
  if roll_back_dir "$dir" "$user" "$prev" "$why" "$@"; then
    die "rolled back: $why. $dir runs ${prev:0:9} again; nothing after it moved"
  fi
  die "rollback incomplete after: $why. Check $dir and its units before running again"; }
on_sig() {
  [ -n "${CHILD_PID:-}" ] && kill "$CHILD_PID" 2>/dev/null || true
  STOP_WHY="interrupted ($1)"
  exit "$2"; }
on_exit() { local rc=$?
  set +e
  trap - ERR INT TERM HUP EXIT
  [ -n "${CHILD_PID:-}" ] && kill "$CHILD_PID" 2>/dev/null || true
  [ -n "${TMPF:-}" ] && rm -f "$TMPF"
  [ -n "${TMPF_OUT:-}" ] && rm -f "$TMPF_OUT"
  if [ "$rc" != 0 ] && [ "${#PENDING_THIS_RUN[@]}" -gt 0 ]; then
    local why="${STOP_WHY:-unexpected exit (status $rc)}"
    local dir prev user u_list
    for dir in $(checkouts); do
      [ -n "${PENDING_THIS_RUN[$dir]:-}" ] || continue
      prev="${PREV[$dir]:-}"
      user="${USER_OF[$dir]:-}"
      u_list="${RESTARTED[$dir]:-}"
      [ -n "$prev" ] && [ -n "$user" ] || continue
      if [ "${WAS_PENDING[$dir]:-0}" = 1 ] && [ "$prev" = "$COMMIT" ]; then
        printf '\nSTOPPED in step "%s": cannot roll back %s after %s (already on prior commit %s; keeping pending marker)\n' "${STEP:-start}" "$dir" "$why" "${prev:0:9}" >&2
        unset 'PENDING_THIS_RUN[$dir]'
        continue
      fi
      # If git checkout failed before moving HEAD or touching any unit in this run, clear the marker.
      if [ "${WAS_PENDING[$dir]:-0}" != 1 ] && [ "$(g "$dir" "$user" rev-parse HEAD 2>/dev/null || true)" = "$prev" ] && [ -z "${u_list// /}" ] && [ -z "$(g "$dir" "$user" status --porcelain --untracked-files=no 2>/dev/null || true)" ]; then
        clear_pending "$dir"
        clear_pending_other "$dir"
        unset 'PENDING_THIS_RUN[$dir]'
        continue
      fi
      # shellcheck disable=SC2086
      if roll_back_dir "$dir" "$user" "$prev" "$why" $u_list; then
        printf '\nSTOPPED in step "%s": rolled back: %s. %s runs %s again; nothing after it moved\n' "${STEP:-start}" "$why" "$dir" "${prev:0:9}" >&2
      else
        printf '\nSTOPPED in step "%s": rollback incomplete after: %s. Check %s and its units before running again\n' "${STEP:-start}" "$why" "$dir" >&2
      fi
    done
  fi
  exit "$rc"; }
trap 'on_sig SIGHUP 129' HUP
trap 'on_sig SIGINT 130' INT
trap 'on_sig SIGTERM 143' TERM
trap on_exit EXIT

STEP="check before changing anything"; step "$STEP"
for dir in $(checkouts); do
  user=$(for m in $MAKERS; do IFS='|' read -r _ d u _ <<<"$m"; [ "$d" = "$dir" ] && { echo "$u"; break; }; done)
  [ -d "$dir/.git" ] || die "$dir is not a checkout"
  id "$user" >/dev/null 2>&1 || die "no user $user"
  g "$dir" "$user" fetch --quiet origin || die "fetch failed in $dir"
  g "$dir" "$user" cat-file -e "$COMMIT^{commit}" 2>/dev/null || die "$COMMIT is not in $dir's fetched history"
  [ -z "$(g "$dir" "$user" status --porcelain --untracked-files=no)" ] || die "$dir has modified tracked files"
  if [ "${ALLOW_BACK:-0}" != 1 ] && ! g "$dir" "$user" merge-base --is-ancestor HEAD "$COMMIT"; then
    die "$COMMIT does not contain what $dir runs now ($(g "$dir" "$user" log -1 --format='%h %s')): deploy a commit that does, or ALLOW_BACK=1"
  fi
  built=$(g "$dir" "$user" show "$COMMIT:leaves/pkg/BUILT_FROM" 2>/dev/null | tr -d '[:space:]' || true)
  [ "$built" = "$LIBRARY" ] || die "$COMMIT's leaves/pkg is built from ${built:-nothing}, not $LIBRARY"
  g "$dir" "$user" cat-file -e "$FLOOR^{commit}" 2>/dev/null || die "$FLOOR is not in $dir's fetched history"
  g "$dir" "$user" merge-base --is-ancestor "$FLOOR" "$COMMIT" || die "$COMMIT does not contain web $FLOOR: deploy a commit that does"
  maker=$(g "$dir" "$user" show "$COMMIT:tooling/lsp/leaf-maker.mjs")
  grep -q 'export function workingSizes' <<<"$maker" || die "$COMMIT's maker keeps no working coins (web wallet #643)"
  grep -q 'export function roomNow' <<<"$maker" || die "$COMMIT's maker sizes quotes on its coins, not a pass's room"
  grep -q 'export function syncStanding' <<<"$maker" || die "$COMMIT's maker quotes on whatever its sync does: it does not stop when no pass ends"
  # Every unit that runs from the checkout restarts on the new commit: only the makers named and the
  # volume wallets may, anything else is refused before anything moves.
  for u in $(units_of "$dir"); do
    named=0; for m in $MAKERS; do IFS='|' read -r mu _ _ _ <<<"$m"; [ "$mu" = "$u" ] && named=1; done
    # shellcheck disable=SC2053
    [ "$named" = 1 ] || [[ "$u" == $OTHER_UNITS ]] || die "$u runs from $dir and is neither a maker named in MAKERS nor a unit of $OTHER_UNITS: it would restart on the new commit; stop it, move it, or name it"
  done
  p_rc=0; read_pending "$dir" || p_rc=$?
  [ "$p_rc" != 2 ] || die "pending marker $(pending_file "$dir") for $dir is unreadable or malformed; inspect $dir and fix or remove it before running again"
  po_rc=0; read_pending_other "$dir" || po_rc=$?
  [ "$po_rc" != 2 ] || die "pending other-units marker $(pending_other_file "$dir") for $dir is unreadable or malformed; inspect $dir and fix or remove it before running again"
  if [ "$p_rc" = 0 ]; then
    say "$dir: at $(g "$dir" "$user" log -1 --format='%h' HEAD), pending from an earlier unfinished run (previous ${PEND_PREV:0:9}); will move/restart to ${COMMIT:0:9} (leaf library arca ${LIBRARY:0:9})"
  else
    say "$dir: at $(g "$dir" "$user" log -1 --format='%h' HEAD), can move to ${COMMIT:0:9} (leaf library arca ${LIBRARY:0:9})"
  fi
done
for m in $MAKERS; do IFS='|' read -r unit dir _ addr <<<"$m"
  if $SYSTEMCTL is-active --quiet "$unit"; then
    say "$unit: active, /health $(health "$addr" | awk '{print "ok=" $1}')"
  else
    p_rc=0; read_pending "$dir" || p_rc=$?
    [ "$p_rc" != 2 ] || die "pending marker $(pending_file "$dir") for $dir is unreadable or malformed; inspect $dir and fix or remove it before running again"
    if [ "$p_rc" = 0 ]; then
      say "$unit: not active (pending from an earlier unfinished run; will restart)"
    else
      die "$unit is not running: start it, or name the makers in MAKERS"
    fi
  fi
done
if [ "${DRY:-0}" = 1 ]; then printf '\n=== dry run: nothing changed ===\n'; exit 0; fi
[ -d "$STATE" ] || install -d -m 700 "$STATE"

for m in $MAKERS; do
  IFS='|' read -r _ d _ _ <<<"$m"
  DIR_MAKERS_TOTAL[$d]=$(( ${DIR_MAKERS_TOTAL[$d]:-0} + 1 ))
done
for m in $MAKERS; do
  IFS='|' read -r unit dir user addr <<<"$m"
  STEP="$unit"; step "$STEP"
  if [ -z "${PREV[$dir]:-}" ]; then
    USER_OF[$dir]=$user
    head=$(g "$dir" "$user" rev-parse HEAD)
    was_pending=0
    p_rc=0; read_pending "$dir" || p_rc=$?
    [ "$p_rc" != 2 ] || die "pending marker $(pending_file "$dir") for $dir is unreadable or malformed; inspect $dir and fix or remove it before running again"
    if [ "$p_rc" = 0 ]; then
      was_pending=1
      for pu in $PEND_RESTARTED; do
        is_maker_of "$pu" "$dir" && add_restarted "$dir" "$pu"
      done
    fi
    WAS_PENDING[$dir]=$was_pending
    if [ "$was_pending" = 1 ]; then
      if g "$dir" "$user" cat-file -e "$PEND_PREV^{commit}" 2>/dev/null; then
        PREV[$dir]=$PEND_PREV
      else
        die "pending marker $(pending_file "$dir") for $dir names unknown commit $PEND_PREV; inspect $dir and fix or remove it before running again"
      fi
    else
      PREV[$dir]=$head
    fi
    if [ "$head" = "$COMMIT" ] && [ "$was_pending" = 0 ]; then
      MOVED[$dir]=0
      say "$dir is already at ${COMMIT:0:9}"
    else
      PENDING_THIS_RUN[$dir]=1
      write_pending "$dir" "$user" "${PREV[$dir]}" "$COMMIT" "${RESTARTED[$dir]:-}" || die "could not write pending marker for $dir"
      others=$(other_units_of "$dir")
      if [ -n "$others" ]; then
        write_pending_other "$dir" "$COMMIT" "$others" || die "could not write pending other-units marker for $dir"
      fi
      if [ "$head" = "$COMMIT" ]; then
        MOVED[$dir]=1
        say "$dir is already at ${COMMIT:0:9}, pending from an earlier unfinished run (previous ${PREV[$dir]:0:9}); restarting and watching its makers"
      else
        g "$dir" "$user" checkout --quiet --detach "$COMMIT"; MOVED[$dir]=1
        printf '%s %s from %s to %s\n' "$(date -u +%FT%TZ)" "$dir" "$head" "$COMMIT" >> "$STATE/history"
        say "$dir moved from ${head:0:9} to $(g "$dir" "$user" log -1 --format='%h %s')"
      fi
    fi
    [ "$(tr -d '[:space:]' < "$dir/leaves/pkg/BUILT_FROM")" = "$LIBRARY" ] || die "$dir/leaves/pkg is not built from $LIBRARY"
  fi
  if [ "${MOVED[$dir]}" != 1 ] && [ "${FORCE_RESTART:-0}" != 1 ]; then
    say "$unit: its checkout did not move, not restarted"
    read -r ok _ _ why <<<"$(health "$addr")"
    [ "$ok" = true ] || die "$unit's /health is not ok: ${why//_/ }"
    say "$unit: /health ok"
    DIR_MAKERS_DONE[$dir]=$(( ${DIR_MAKERS_DONE[$dir]:-0} + 1 ))
    continue
  fi
  # The store as the new library sees it, from a private copy (the maker's own config and node). A
  # sizing that fails, or answers no sizing, stops this maker: its checkout goes back (SIZE=0 skips it).
  if [ "$SIZE" = 1 ]; then
    exe=$($SYSTEMCTL show -p ExecStart --value "$unit" | sed -n 's/.*path=\([^ ;]*\).*/\1/p')
    cfg=$($SYSTEMCTL show -p ExecStart --value "$unit" | sed -n 's/.*--config \([^ ;]*\).*/\1/p')
    serr="" sized="" summary=""
    TMPF=$(mktemp); errf=$TMPF
    TMPF_OUT=$(mktemp); outf=$TMPF_OUT
    if [ -z "$exe" ] || [ -z "$cfg" ]; then serr="no node or no --config in its ExecStart, so its store cannot be sized"
    else
      ( exec 9>&-; cd "$dir" && exec timeout 900 runuser -u "$user" -- "$exe" tooling/lsp/leaf-maker.mjs --config "$cfg" --size >"$outf" 2>"$errf" ) &
      CHILD_PID=$!
      s_rc=0; wait "$CHILD_PID" || s_rc=$?
      CHILD_PID=""
      if [ "$s_rc" != 0 ]; then
        serr="its store's sizing failed: $(tail -c 300 "$errf" | tr '\n' ' ')"
      else
        sized=$(cat "$outf")
        if ! summary=$(python3 -I -c '
import json, sys
v = json.loads(sys.argv[1])
r = v["steps"]["refresh"]; b = r["before_items_ms"]; p = r["refused_participations"]
print("  store %d MB, %d live coins; refresh: %d items, %d refused/void/expired participations naming %d coins" % (v["store"]["bytes"] // 1000000, v["store"]["live_coins"], r["items"], p["refused"] + p["void"] + p["expired"], p["coins_named"]))
print("  before refresh'"'"'s items, each slice: %d ms (an older library: %d ms); once a change: %d ms; sized in %d ms" % (b["refused_each_slice"], b["refused_each_slice_by_an_older_library"], b["refused_read_once"], v["took_ms"]))
' "$sized" 2>/dev/null); then serr="its store's sizing answered no sizing: $(printf '%s' "$sized" | tail -c 200 | tr '\n' ' ')"
        fi
      fi
    fi
    rm -f "$errf" "$outf"; TMPF=""; TMPF_OUT=""
    if [ -n "$serr" ]; then
      # shellcheck disable=SC2086
      roll_back "$dir" "$user" "${PREV[$dir]}" "$unit: $serr" ${RESTARTED[$dir]:-}
    fi
    printf '%s\n' "$summary"
  fi
  restart "$unit" "$dir"
  since=$RESTART_AT
  say "$unit restarted on ${COMMIT:0:9}; watching its /health (sync pass within $SYNC_WAIT s, upkeep pass within $UPKEEP_WAIT s)"
  watch "$unit" "$addr" "$since"
  if [ -n "$MISSED" ]; then
    # shellcheck disable=SC2086
    roll_back "$dir" "$user" "${PREV[$dir]}" "$MISSED" ${RESTARTED[$dir]:-}
  fi
  DIR_MAKERS_DONE[$dir]=$(( ${DIR_MAKERS_DONE[$dir]:-0} + 1 ))
  if [ "${DIR_MAKERS_DONE[$dir]}" -ge "${DIR_MAKERS_TOTAL[$dir]}" ]; then
    unset 'PENDING_THIS_RUN[$dir]'
    clear_pending "$dir"
  fi
done

STEP="the other units that run from a maker checkout"; step "$STEP"
for dir in $(checkouts); do
  po_rc=0; read_pending_other "$dir" || po_rc=$?
  [ "$po_rc" != 2 ] || die "pending other-units marker $(pending_other_file "$dir") for $dir is unreadable or malformed; inspect $dir and fix or remove it before running again"
  [ "${MOVED[$dir]:-0}" = 1 ] || [ "${FORCE_RESTART:-0}" = 1 ] || [ "$po_rc" = 0 ] || continue
  cur_others=$(other_units_of "$dir")
  todo=""
  for u in $PEND_OTHER_UNITS $cur_others; do
    case " $todo " in *" $u "*) continue;; esac
    todo="${todo:+$todo }$u"
  done
  for u in $todo; do
    case " ${RESTARTED[$dir]:-} " in *" $u "*) continue;; esac
    is_maker_of "$u" "$dir" && continue
    # shellcheck disable=SC2053
    [[ "$u" == $OTHER_UNITS ]] || die "$u runs from $dir and is not a unit of $OTHER_UNITS: not restarted"
    restart "$u"; say "$u restarted"
  done
  clear_pending_other "$dir"
done

STEP="time the leaf maker's firm offers"; step "$STEP"
# Three firm offers of the smallest size the leaf maker quotes, each released at once: nothing is
# traded. The time is what a taker waits for a price.
q=$(curl -sf --max-time 10 "http://$FIRM_AT/v1/quotes" || true)
pair=$(python3 -I -c 'import json,sys; q=[x for x in json.loads(sys.argv[1])["quotes"] if x["give_asset"]!="BTC" and x["want_asset"]!="BTC"][0]; print(json.dumps({"give_asset":q["give_asset"],"want_asset":q["want_asset"],"give":q["min_give"]}))' "$q" 2>/dev/null) || pair=""
if [ -z "$pair" ]; then say "the leaf maker on $FIRM_AT quotes no in-tree pair now: not timed"; else
  TMPF=$(mktemp); f=$TMPF
  for k in 1 2 3; do
    out=$(curl -s -o "$f" -w '%{http_code} %{time_total}' --max-time 30 -H 'content-type: application/json' -d "$pair" "http://$FIRM_AT/v1/firm" || true)
    swap=$(python3 -I -c 'import json,sys; print(json.load(open(sys.argv[1])).get("swap",""))' "$f" 2>/dev/null || true)
    [ -n "$swap" ] && curl -s -o /dev/null --max-time 10 -H 'content-type: application/json' -d "{\"swap\":\"$swap\"}" "http://$FIRM_AT/v1/release" || true
    say "firm offer $k: HTTP ${out%% *} in ${out#* } s"
    sleep 3
  done
  rm -f "$f"; TMPF=""
fi
STEP="the makers' forfeit pass"; step "$STEP"
# The pass runs every 30 s ahead of each maker's queue; a refusal or an error is logged "forfeits:".
for m in $MAKERS; do IFS='|' read -r unit _ _ _ <<<"$m"
  errs=$($JOURNALCTL -u "$unit" --since "-2 min" --no-pager -o cat 2>/dev/null | grep -c ' forfeits: ' || true)
  say "$unit: ${errs:-0} forfeit refusal(s) or error(s) in the last 2 minutes"
done

printf '\n=== done ===\n  Every leaf maker runs %s (leaf library arca %s), each with a sync pass and an upkeep pass ended and /health ok.\n' "${COMMIT:0:9}" "${LIBRARY:0:9}"
