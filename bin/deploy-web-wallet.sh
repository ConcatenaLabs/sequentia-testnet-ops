#!/usr/bin/env bash
# deploy-web-wallet.sh: the one way the web wallet goes live on the box. It moves the page, the
# services that run from the same checkout and the Caddyfile together, so the page never runs ahead
# of what answers it.
#
#   ssh seq 'bash -s' < bin/deploy-web-wallet.sh                       deploy origin/main
#   ssh seq 'COMMIT=<sha> bash -s' < bin/deploy-web-wallet.sh          deploy that commit
#   ssh seq 'DRY=1 bash -s' < bin/deploy-web-wallet.sh                 say what it would do; change nothing
#   ssh seq 'COMMIT=<sha> ALLOW_BACK=1 bash -s' < bin/deploy-web-wallet.sh   roll back to <sha> (step 3)
#
# Run as root on the box (from a laptop's checkout of this repository, as above, or on the box from
# /root/sequentia/sequentia-testnet-ops/bin/).
#
# 1. The ops checkout ($OPS) moves to OPS_COMMIT (origin/main as fetched), and its Caddyfile is
#    applied with bin/apply-caddy.sh only when it differs from the installed one.
# 2. The LSP's unit: the repository's systemd/$UNIT is installed over the file systemd loads it from
#    (and systemd reloaded) only when they differ. Then the unit's node, run with the options of its
#    ExecStart as systemd now reads it, must load node:sqlite (the web wallet's name store,
#    tooling/lsp/lnaddr-store.mjs); if it cannot, a unit file installed here is put back as it was
#    and the deploy stops before the wallet moves, so the LSP is never left unable to start. The
#    box's Node 22.11 loads it only with --experimental-sqlite, which the unit passes; a later Node
#    takes the flag and ignores it, and so does a web wallet from before the name store.
# 3. The web wallet checkout ($WALLET) moves to COMMIT (origin/main as fetched). It refuses modified
#    tracked files, and a commit that does not contain what the checkout runs now (ALLOW_BACK=1 for
#    a deliberate rollback). A move from a commit with the payment names' SQLite store
#    (tooling/lsp/lnaddr-store.mjs) to one without it first stops the LSP and writes the names'
#    JSON file from that store with the unit's node (lnaddr-store.mjs export, run from the checkout
#    as it is), the file it replaces kept in $KEEP: the code without the store reads only that
#    file, and the export keeps every released name refused to every other key there. If the
#    export fails the LSP is started again and the checkout does not move. The store's path is the
#    LSP's own (LNADDR_STORE, else PROV_DIR/lnaddr-names.json, from the unit's environment), or
#    NAMES.
# 4. The LSP ($UNIT) restarts only when it was stopped for an export in step 3, its unit was
#    installed in step 2, the deploy changes a file it loads, or one is newer than its process:
#    tooling/lsp/ (its tests and notes aside), the page's modules it imports (followed import by
#    import), and the leaf library (leaves/pkg/).
#    Every hosted wallet node running before is checked by pid after.
# 5. Through the public address: the page serves this checkout's index.html and every served file
#    the deploy changed, and the LSP answers.
# The commit it replaces is appended to $KEEP/history as the checkout moves, and the command that
# rolls back to it is printed then, so a step that stops later still leaves the way back.
#
# Safe to paste again: checkouts already there stay, an installed Caddyfile or unit equal to the
# repository's is left, and the LSP restarts only for a reason in step 4. DRY=1 reads only: it
# fetches nothing into the checkouts (it asks the remote what origin/main is) and changes nothing on
# the box. The incoming ops commit's Caddyfile and unit, which steps 1 and 2 compare and check, and
# whether the incoming web wallet commit has the names' store (step 3), it reads from those commits
# as fetched into its temporary directory when the checkouts do not have them yet; that directory,
# removed at the end, is its only write. A commit the origin does not give stops it: it does not
# guess what that commit holds.
# Takes under two minutes. Ends "=== done ===" or "STOPPED in step ...".
set -Eeuo pipefail
export LC_ALL=C
trap 'printf "\nSTOPPED in step \"%s\": unexpected failure at line %s: %s\n" "${STEP:-start}" "$LINENO" "$BASH_COMMAND" >&2' ERR
: "${COMMIT:=}"                                     # empty: origin/main as fetched
: "${OPS_COMMIT:=}"                                 # empty: origin/main as fetched
: "${DRY:=0}"
: "${ALLOW_BACK:=0}"
: "${WALLET:=/root/sequentia/sequentia-web-wallet}"
: "${OPS:=/root/sequentia/sequentia-testnet-ops}"
: "${PROV:=/root/sequentia/lsp/prov}"
: "${UNIT:=lsp-b5b1.service}"
: "${UNIT_SRC:=systemd/$UNIT}"                     # in $OPS
: "${UNIT_LIVE:=}"                                  # empty: the file systemd loads the unit from
: "${NAMES:=}"                                      # empty: the LSP's names store, from its unit's environment"
: "${NODE:=/root/sequentia/downloads/node22/bin/node}"
: "${LSP_LOCAL=http://127.0.0.1:9981/health}"       # empty: no local check
: "${SITE=https://sequentiatestnet.com}"            # empty: no public check
: "${GH_API:=https://api.github.com/repos/ConcatenaLabs/sequentia-web-wallet}"
: "${CADDY_LIVE:=/etc/caddy/Caddyfile}"
: "${APPLY_CADDY:=sh bin/apply-caddy.sh}"           # run from $OPS
: "${KEEP:=/root/deploy-web-wallet}"
: "${PROC:=/proc}"
: "${SYSTEMCTL:=systemctl}"
: "${LOCK:=/run/lock/deploy-web-wallet.lock}"
: "${REQUIRE_ROOT:=1}"
step() { STEP="$1"; printf '\n=== %s === %s\n' "$1" "$(date -u +%H:%M:%SZ)"; }
say()  { printf '  %s\n' "$*"; }
would() { printf '  DRY: would %s\n' "$*"; }
die()  { printf '\nSTOPPED in step "%s": %s\n' "${STEP:-start}" "$*" >&2; exit 1; }
g() { local dir=$1; shift; git -c safe.directory="$dir" -c http.version=HTTP/1.1 -C "$dir" "$@"; }
sc() { $SYSTEMCTL "$@"; }
dry() { [ "$DRY" = 1 ]; }
# A dry run's git leaves the checkouts' index as it is (status and diff rewrite it otherwise) and
# fetches no missing object into a partial clone (a git that does not know that variable is refused
# there: stays_partial, below).
if dry; then export GIT_OPTIONAL_LOCKS=0 GIT_NO_LAZY_FETCH=1; fi
WORK=$(mktemp -d "${TMPDIR:-/tmp}/deploy-web-wallet.XXXXXX")
# The LSP stopped for an export is started again however the script ends.
lsp_stopped=0
lsp_export_planned=0
on_exit() {
  if [ "$lsp_stopped" = 1 ]; then sc start "$UNIT" || printf '  could not start %s again: systemctl start %s\n' "$UNIT" "$UNIT" >&2; fi
  rm -rf "$WORK"
}
trap on_exit EXIT

[ "$REQUIRE_ROOT" != 1 ] || [ "$(id -u)" = 0 ] || die "run it as root"
if ! dry; then exec 9>"$LOCK"; flock -n 9 || { echo "already running"; exit 0; }; fi
command -v "$NODE" >/dev/null 2>&1 || NODE=node
[ -d "$WALLET/.git" ] || die "$WALLET is not a checkout"
[ -d "$OPS/.git" ] || die "$OPS is not a checkout"

# Whether this git leaves a missing object missing under GIT_NO_LAZY_FETCH=1. Tried, not read from
# its version: distributions carry the variable in older versions too. In $WORK, a repository lacks
# a blob its promisor remote has: with the variable git must answer that it is missing (exit 1; any
# other failure, as 128 for a fatal error, says nothing of it), and without it reading must succeed,
# or the first answer shows nothing.
no_lazy_fetch() {
  local from=$WORK/lazy-from to=$WORK/lazy-to blob err rc=0
  git init -q "$from" && git init -q "$to" || return 1
  git -C "$from" config uploadpack.allowFilter true && git -C "$from" config uploadpack.allowAnySHA1InWant true || return 1
  blob=$(echo probe | git -C "$from" hash-object -w --stdin) || return 1
  git -C "$to" config remote.origin.url "$from" && git -C "$to" config remote.origin.promisor true || return 1
  err=$(GIT_NO_LAZY_FETCH=1 git -C "$to" cat-file -e "$blob" 2>&1) || rc=$?
  case "$rc" in
    1) ;;
    0) return 1 ;;
    *) printf '  git cat-file -e exited %s, not 1, on a missing object: %s\n' "$rc" "$err" >&2; return 1 ;;
  esac
  env -u GIT_NO_LAZY_FETCH git -C "$to" cat-file -e "$blob" 2>/dev/null
}
# Stops a dry run when checkout $1 is a partial clone and this git may fetch into it on a read. Git
# is tried once, for the first such checkout: the trial leaves the blob in its repository.
lazy_checked=''
stays_partial() {
  local rc=0
  g "$1" config --get-regexp '^(remote\..*\.(promisor|partialclonefilter)|extensions\.partialclone)$' >/dev/null || rc=$?
  [ "$rc" != 1 ] || return 0                       # 1: no such setting
  [ "$rc" = 0 ] || die "could not read the git configuration of $1"
  [ -z "$lazy_checked" ] || return 0
  no_lazy_fetch || die "$1 is a partial clone, and $(git version) is not seen to honour GIT_NO_LAZY_FETCH: reading a missing object could fetch it into the checkout, so a dry run cannot promise to change nothing"
  lazy_checked=1
}
if dry; then stays_partial "$OPS"; stays_partial "$WALLET"; fi

# The node and the options before its script, one a line, of an ExecStart: from systemd's reading
# of the unit (`systemctl show -p ExecStart`, drop-ins included), or with $1 from a unit file.
unit_argv() {
  local line w
  if [ -n "${1:-}" ]; then
    line=$(grep -E '^ExecStart=.' "$1" | tail -n 1 | cut -d= -f2-)
    line=${line#[-@+!:]}
  else
    line=$(sc show -p ExecStart --value "$UNIT" 2>/dev/null || true)
    line=$(sed -n 's/.*argv\[\]=\([^;]*\) ;.*/\1/p' <<<"$line")
    line=${line%%$'\n'*}
  fi
  for w in $line; do
    case "$w" in *.mjs|*.cjs|*.js) break ;; esac
    echo "$w"
  done
}
# The payment names' JSON store the LSP uses, as lsp-server.mjs reads it from its environment
# (LNADDR_STORE, else PROV_DIR/lnaddr-names.json; none when LNADDR=0 or neither is set): from the
# unit's Environment= and then its EnvironmentFile= files, which systemd applies in that order.
# Only those three variables are read; nothing else in the files is printed or kept.
names_store() {
  local env files f vars='' line k v store='' prov='' off=''
  if [ -n "$NAMES" ]; then echo "$NAMES"; return; fi
  env=$(sc show -p Environment --value "$UNIT" 2>/dev/null || true)
  files=$(sc show -p EnvironmentFiles --value "$UNIT" 2>/dev/null || true)
  vars=$(tr ' ' '\n' <<<"$env" | grep -E '^(LNADDR_STORE|PROV_DIR|LNADDR)=' || true)
  while read -r f _; do
    f=${f#-}
    if [ -n "$f" ] && [ -r "$f" ]; then vars+=$'\n'$(grep -E '^(LNADDR_STORE|PROV_DIR|LNADDR)=' "$f" || true); fi
  done <<<"$files"
  while IFS= read -r line; do
    [ -n "$line" ] || continue
    k=${line%%=*}; v=${line#*=}; v=${v#[\"\']}; v=${v%[\"\']}
    case "$k" in LNADDR_STORE) store=$v ;; PROV_DIR) prov=$v ;; LNADDR) off=$v ;; esac
  done <<<"$vars"
  if [ "$off" = 0 ]; then return; fi
  if [ -n "$store" ]; then echo "$store"; elif [ -n "$prov" ]; then echo "${prov%/}/lnaddr-names.json"; fi
}
# Whether node and options ($@) load node:sqlite; what it said is left in $WORK/sqlite-check.
loads_sqlite() {
  [ $# -gt 0 ] && [ -x "$1" ] || { echo "no node to run: '${1:-}'" > "$WORK/sqlite-check"; return 1; }
  "$@" -e "require('node:sqlite')" > "$WORK/sqlite-check" 2>&1
}

# The commit `want` names in checkout $1 (empty: origin/main). A real run fetches first; a dry run
# asks the remote, so it fetches nothing. -> the full sha.
target() {
  local dir=$1 want=$2 sha
  if dry; then
    if [ -z "$want" ]; then
      sha=$(g "$dir" ls-remote origin refs/heads/main | cut -f1)
      [ -n "$sha" ] || die "the remote of $dir names no main"
      echo "$sha"; return
    fi
    g "$dir" rev-parse --verify --quiet "$want^{commit}" || echo "$want"; return
  fi
  g "$dir" fetch --quiet origin || die "fetch failed in $dir"
  g "$dir" rev-parse --verify --quiet "${want:-origin/main}^{commit}" || die "${want:-origin/main} is not in $dir's fetched history"
}
have() { g "$1" cat-file -e "$2^{commit}" 2>/dev/null; }
# For a dry run, whose checkout $1 may not have commit $2: that one commit, fetched from the
# checkout's origin into a repository of its own, $WORK/$3-incoming (at FETCH_HEAD), so the checkout
# stays as it is. $4 is the variable that names the commit. Stops when the origin does not give it.
peek() {
  local dir=$1 to=$2 name=$3 var=$4 url
  local at=$WORK/$name-incoming
  [ ! -d "$at" ] || return 0
  url=$(g "$dir" remote get-url origin)
  # A relative path is relative to the checkout, not to $at. As git reads it, a colon before any
  # slash is a host or a transport (host:path, https://...), not a path.
  case "${url%%/*}" in ''|*:*) ;; *) url=$(cd "$dir" && pwd)/$url ;; esac
  git init -q "$at"
  if ! git -c http.version=HTTP/1.1 -C "$at" fetch --quiet --depth 1 "$url" "$to" 2>/dev/null; then
    git -c http.version=HTTP/1.1 -C "$at" fetch --quiet --depth 1 "$url" refs/heads/main || die "could not fetch $name ${to:0:10} from its origin to read it"
  fi
  [ "$(git -C "$at" rev-parse FETCH_HEAD)" = "$to" ] || die "could not read $name ${to:0:10} from its origin (give $var as a full commit id, or run again if origin/main just moved)"
}
# File $1 of the ops commit the deploy moves to ($o_to): from the ops checkout when it has that
# commit (a real run has fetched it), else (a dry run) from that commit as peek fetches it.
ops_show() {
  if have "$OPS" "$o_to"; then g "$OPS" show "$o_to:$1"; return; fi
  peek "$OPS" "$o_to" ops OPS_COMMIT
  git -C "$WORK/ops-incoming" show "FETCH_HEAD:$1"
}
# Whether the web wallet commit the deploy moves to ($w_to) has file $1: from the checkout, or in
# a dry run that does not have it there, from that commit as peek fetched it. The list of changed
# files does not say: it names a modified file and a removed one alike. -> 0 when it has it, 1 when
# it does not; a git that cannot read the commit, or answers anything but that name or nothing,
# stops the deploy, and is never taken for "no".
web_has() {
  local got
  got=$(if have "$WALLET" "$w_to"; then g "$WALLET" ls-tree --name-only "$w_to" -- "$1"
    else git -C "$WORK/web-incoming" ls-tree --name-only FETCH_HEAD -- "$1"
    fi) || die "could not read whether web ${w_to:0:10} has $1"
  case "$got" in
    "$1") return 0 ;;
    '') return 1 ;;
    *) die "could not read whether web ${w_to:0:10} has $1: git ls-tree answered '$got'" ;;
  esac
}

# Checks that checkout $1 may move to $2; -> 0 when it would move, 1 when it is there already.
may_move() {
  local dir=$1 to=$2 now
  [ -z "$(g "$dir" status --porcelain --untracked-files=no)" ] || die "$dir has modified tracked files"
  now=$(g "$dir" rev-parse HEAD)
  [ "$now" != "$to" ] || return 1
  if have "$dir" "$to"; then
    if ! g "$dir" merge-base --is-ancestor "$now" "$to"; then
      [ "$ALLOW_BACK" = 1 ] || die "${to:0:10} does not contain ${now:0:10}, which $dir runs now (ALLOW_BACK=1 to go back on purpose)"
      say "going back on purpose (ALLOW_BACK=1): ${to:0:10} does not contain ${now:0:10}"
    fi
  elif ! dry; then die "${to:0:10} is not in $dir's history"
  fi
  return 0
}

# The files the LSP loads at revision $1 of the wallet checkout: tooling/lsp/ and every relative
# import followed from there, one path a line. A revision not in the checkout reads HEAD.
lsp_files() {
  local rev=$1
  have "$WALLET" "$rev" || rev=HEAD
  "$NODE" - "$WALLET" "$rev" <<'JS'
const { execFileSync } = require('node:child_process')
const path = require('node:path')
const [dir, rev] = process.argv.slice(2)
const git = (...a) => execFileSync('git', ['-c', 'safe.directory=' + dir, '-C', dir, ...a], { encoding: 'utf8', maxBuffer: 64 << 20 })
const all = new Set(git('ls-tree', '-r', '--name-only', rev).split('\n').filter(Boolean))
// Tests and notes are not run by the LSP: a test reads the page itself, which the LSP never loads.
const runs = (f) => !/\.test\.m?js$|\.md$/.test(f)
const seen = new Set(), todo = [...all].filter((f) => f.startsWith('tooling/lsp/') && runs(f))
for (const f of todo) seen.add(f)
while (todo.length) {
  const f = todo.pop()
  if (!/\.(m?js)$/.test(f)) continue
  let src = ''; try { src = git('show', rev + ':' + f) } catch { continue }
  const re = /(?:from\s*|import\s*\(\s*|new URL\(\s*)['"](\.{1,2}\/[^'"]+)['"]/g
  for (let m; (m = re.exec(src));) {
    const to = path.posix.normalize(path.posix.join(path.posix.dirname(f), m[1]))
    if (all.has(to) && runs(to) && !seen.has(to)) { seen.add(to); todo.push(to) }
  }
}
for (const f of all) if (f.startsWith('leaves/pkg/')) seen.add(f)
console.log([...seen].sort().join('\n'))
JS
}

# The files that differ between $1 and $2 in the wallet checkout, one a line; through GitHub when
# a dry run does not have $2 here.
changed() {
  if have "$WALLET" "$2"; then g "$WALLET" diff --name-only "$1" "$2"; return; fi
  python3 - "$GH_API/compare/$1...$2" <<'PY'
import json, sys, urllib.request
r = urllib.request.Request(sys.argv[1], headers={"Accept": "application/vnd.github+json", "User-Agent": "deploy-web-wallet"})
data = json.load(urllib.request.urlopen(r, timeout=30))
if not (isinstance(data, dict) and isinstance(data.get("files"), list)):
    sys.exit("the compare answer has no list of files")
if not all(isinstance(f, dict) and isinstance(f.get("filename"), str) for f in data["files"]):
    sys.exit("the compare answer lists a file without a name")
for f in data["files"]: print(f["filename"])
PY
}

# The hosted wallet nodes running now, by pid (lightningd under the provisioning directory).
hosted() {
  local p c
  for p in "$PROC"/[0-9]*; do
    p=${p##*/}
    [ "$(cat "$PROC/$p/comm" 2>/dev/null || true)" = lightningd ] || continue
    c=$({ tr '\0' ' ' < "$PROC/$p/cmdline"; } 2>/dev/null || true)
    case "$c" in *"--lightning-dir=$PROV/"*) echo "$p";; esac
  done | sort -n
}
# When the LSP's process started, in seconds since the epoch (0 when it runs none).
lsp_started() {
  local t; t=$(sc show -p ExecMainStartTimestamp --value "$UNIT" 2>/dev/null || true)
  [ -n "$t" ] && [ "$t" != n/a ] && date -u -d "$t" +%s 2>/dev/null || echo 0
}
# The newest of the files in $1 (one path a line, relative to the wallet checkout), on disk, and
# its name: "<epoch> <path>".
newest() {
  local f best=0 name=none t
  while IFS= read -r f; do
    [ -n "$f" ] && [ -e "$WALLET/$f" ] || continue
    t=$(stat -c %Y "$WALLET/$f"); [ "$t" -gt "$best" ] && { best=$t; name=$f; }
  done < "$1"
  echo "$best $name"
}

step "now"
w_now=$(g "$WALLET" rev-parse HEAD); o_now=$(g "$OPS" rev-parse HEAD)
say "web wallet: ${w_now:0:10} $(g "$WALLET" log -1 --format=%s)"
say "ops:        ${o_now:0:10} $(g "$OPS" log -1 --format=%s)"
sc cat "$UNIT" >/dev/null 2>&1 || die "no unit $UNIT"
started=$(lsp_started)
say "$UNIT: pid $(sc show -p MainPID --value "$UNIT"), started $(date -u -d "@$started" +%FT%TZ)"
before=$(hosted); say "hosted wallet nodes running: $(wc -w <<<"$before")"
others=$(sc list-units --type=service --all --no-legend --plain 2>/dev/null | cut -d' ' -f1 | while read -r u; do
  [ "$u" = "$UNIT" ] && continue
  sc show -p ExecStart -p WorkingDirectory --value "$u" 2>/dev/null | grep -q "$WALLET" && echo "$u"; done | tr '\n' ' ' || true)
[ -z "${others// /}" ] || say "other units running from $WALLET (not restarted here): $others"

STEP="the Caddyfile"; step "$STEP"
o_to=$(target "$OPS" "$OPS_COMMIT")
if may_move "$OPS" "$o_to"; then
  if dry; then would "move $OPS to ${o_to:0:10}"
  else g "$OPS" checkout --quiet --detach "$o_to"; say "ops moved to $(g "$OPS" log -1 --format='%h %s')"
  fi
else say "ops at ${o_to:0:10} already"
fi
ops_show caddy/Caddyfile > "$WORK/Caddyfile" || die "ops ${o_to:0:10} has no caddy/Caddyfile"
if cmp -s "$WORK/Caddyfile" "$CADDY_LIVE"; then say "the installed Caddyfile is the repository's"
elif dry; then would "apply the Caddyfile with bin/apply-caddy.sh ($(diff "$CADDY_LIVE" "$WORK/Caddyfile" | grep -c '^[<>]' || true) line(s) differ)"
else (cd "$OPS" && $APPLY_CADDY) || die "apply-caddy.sh refused or failed; it says what it left in place"
fi

STEP="the LSP unit"; step "$STEP"
unit_live=$UNIT_LIVE
[ -n "$unit_live" ] || unit_live=$(sc show -p FragmentPath --value "$UNIT" 2>/dev/null || true)
[ -n "$unit_live" ] || unit_live=/etc/systemd/system/$UNIT
ops_show "$UNIT_SRC" > "$WORK/unit" || die "ops ${o_to:0:10} has no $UNIT_SRC"
unit_installed=0 check_from=
if cmp -s "$WORK/unit" "$unit_live"; then say "the installed unit ($unit_live) is the repository's"
elif dry; then
  would "install $UNIT_SRC over $unit_live and reload systemd; what changes:"
  diff "$unit_live" "$WORK/unit" | grep '^[<>]' | sed 's/^/    /' || true
  check_from=$WORK/unit
else
  if [ -e "$unit_live" ]; then cp -p "$unit_live" "$WORK/unit.before"; fi
  install -m 644 "$WORK/unit" "$unit_live"
  sc daemon-reload
  unit_installed=1
  say "installed $UNIT_SRC over $unit_live and reloaded systemd"
fi
mapfile -t argv < <(unit_argv "$check_from")
if loads_sqlite "${argv[@]}"; then
  say "the unit's node loads node:sqlite with its own options: ${argv[*]}"
else
  said=$(grep -m 1 -E 'Error|bad option|no node' "$WORK/sqlite-check" || head -n 1 "$WORK/sqlite-check")
  if [ "$unit_installed" = 1 ]; then
    if [ -e "$WORK/unit.before" ]; then cp -p "$WORK/unit.before" "$unit_live"; else rm -f "$unit_live"; fi
    sc daemon-reload
    say "put $unit_live back as it was and reloaded systemd"
  fi
  die "the unit's node cannot load node:sqlite with its own options (${argv[*]:-none}): ${said:-it said nothing}. The web wallet's name store needs it: Node 22.13 or later, or 22.5 to 22.12 with --experimental-sqlite in the unit's ExecStart. The web wallet has not moved."
fi

STEP="the web wallet checkout"; step "$STEP"
w_to=$(target "$WALLET" "$COMMIT")
if may_move "$WALLET" "$w_to"; then
  # First, so a commit the origin does not give stops a dry run here, saying so.
  have "$WALLET" "$w_to" || peek "$WALLET" "$w_to" web COMMIT
  changed "$w_now" "$w_to" > "$WORK/changed" || die "could not read what ${w_to:0:10} changes from ${w_now:0:10}"
  say "${w_to:0:10} changes $(wc -l < "$WORK/changed") file(s)"
  # Away from the names' SQLite store: its names go to the JSON file the code without it reads.
  STORE_JS=tooling/lsp/lnaddr-store.mjs
  if [ -e "$WALLET/$STORE_JS" ] && ! web_has "$STORE_JS"; then
    names=$(names_store)
    if [ -z "$names" ]; then say "${w_to:0:10} has no names store, and the LSP keeps none on disk: nothing to export"
    elif [ ! -e "${names%.json}.sqlite" ]; then
      [ -z "$NAMES" ] || die "NAMES=$NAMES, and there is no SQLite store at ${names%.json}.sqlite"
      say "no SQLite names store at ${names%.json}.sqlite: nothing to export"
    elif dry; then lsp_export_planned=1; would "stop $UNIT and write $names from ${names%.json}.sqlite with ${argv[*]} $STORE_JS export, keeping the file it replaces in $KEEP"
    else
      [ -d "$KEEP" ] || install -d -m 700 "$KEEP"
      if [ -f "$names" ]; then cp -p "$names" "$KEEP/lnaddr-names.$(date -u +%Y%m%dT%H%M%SZ).json"; say "kept the names file it replaces in $KEEP"; fi
      lsp_stopped=1; sc stop "$UNIT"
      if (cd "$WALLET" && "${argv[@]}" "$STORE_JS" export "$names") > "$WORK/export" 2>&1; then
        say "exported the names with the LSP stopped: $(grep -m 1 '^wrote ' "$WORK/export" || tail -n 1 "$WORK/export")"
      else
        said=$(grep -m 1 -E 'Error|error' "$WORK/export" || head -n 1 "$WORK/export")
        sc start "$UNIT"; lsp_stopped=0
        die "the names could not be exported from ${names%.json}.sqlite: ${said:-it said nothing}. The LSP runs again on ${w_now:0:10}; the web wallet has not moved."
      fi
    fi
  fi
  if dry; then would "move $WALLET to ${w_to:0:10}, recording ${w_now:0:10} in $KEEP/history"
  else
    g "$WALLET" checkout --quiet --detach "$w_to"; say "moved to $(g "$WALLET" log -1 --format='%h %s')"
    # Recorded at once, so a step that stops later still leaves the way back.
    [ -d "$KEEP" ] || install -d -m 700 "$KEEP"
    printf '%s %s -> %s\n' "$(date -u +%FT%TZ)" "$w_now" "$w_to" >> "$KEEP/history"
    say "replaced ${w_now:0:10}, recorded in $KEEP/history; to roll back (it exports the names itself when it has to):"
    say "  ssh seq 'COMMIT=$w_now ALLOW_BACK=1 bash -s' < bin/deploy-web-wallet.sh"
  fi
else : > "$WORK/changed"; say "at ${w_to:0:10} already"
fi

STEP="the LSP"; step "$STEP"
lsp_files "$w_to" > "$WORK/lsp"
grep -Fxf "$WORK/lsp" "$WORK/changed" > "$WORK/lsp-changed" || true
read -r latest latest_name <<<"$(newest "$WORK/lsp")"
why=""
[ "$lsp_stopped" = 1 ] && why="it was stopped to export its names"
[ -z "$why" ] && [ "$lsp_export_planned" = 1 ] && why="it would be stopped to export its names"
[ -z "$why" ] && [ "$unit_installed" = 1 ] && why="its unit was installed in this deploy"
[ -z "$why" ] && [ -s "$WORK/lsp-changed" ] && why="the deploy changes $(wc -l < "$WORK/lsp-changed") file(s) it loads: $(head -5 "$WORK/lsp-changed" | tr '\n' ' ')"
[ -z "$why" ] && [ "$latest" -gt "$started" ] && why="it started before $latest_name was written"
if [ -z "$why" ]; then say "left running: it loads none of what changed, and started after every file it loads"
elif dry; then would "restart $UNIT: $why"
else
  say "restarting: $why"
  sc restart "$UNIT"; lsp_stopped=0
  for _ in $(seq 1 60); do sc is-active --quiet "$UNIT" && break; sleep 1; done
  sc is-active --quiet "$UNIT" || die "$UNIT did not come back (journalctl -u $UNIT)"
  if [ -n "$LSP_LOCAL" ]; then
    for _ in $(seq 1 60); do [ "$(curl -s -o /dev/null -w '%{http_code}' --max-time 5 "$LSP_LOCAL" || true)" = 200 ] && break; sleep 1; done
  fi
  sleep 5
  say "restarted"
fi
after=$(hosted)
missing=$(comm -23 <(printf '%s\n' $before) <(printf '%s\n' $after) | tr '\n' ' ')
[ -z "${missing// /}" ] || die "hosted wallet nodes running before are gone: pids $missing"
say "every hosted wallet node running before still runs ($(wc -w <<<"$after") now)"
if [ -n "$LSP_LOCAL" ]; then
  code=$(curl -s -o /dev/null -w '%{http_code}' --max-time 20 "$LSP_LOCAL" || true)
  [ "$code" = 200 ] || die "the LSP does not answer on $LSP_LOCAL (HTTP ${code:-none})"
  say "the LSP answers on $LSP_LOCAL"
fi

if [ -n "$SITE" ]; then
  STEP="check through $SITE"; step "$STEP"
  # What the public page must serve: index.html and each served file the deploy changed. A dry run
  # checks the checkout as it runs now.
  { echo index.html; dry || grep -vE '^(tooling/|docs/|\.github/|[^/]*\.md$|.*\.test\.mjs$|LICENSE$)' "$WORK/changed" || true; } | sort -u > "$WORK/served"
  n=0
  while IFS= read -r f; do
    [ -f "$WALLET/$f" ] || continue
    want=$(sha256sum "$WALLET/$f" | cut -c1-64)
    got=$(curl -sf --max-time 60 -H 'Cache-Control: no-cache' "$SITE/wallet/$f" | sha256sum | cut -c1-64) || die "$SITE/wallet/$f could not be read"
    [ "$got" = "$want" ] || die "the public $f is not the checkout's (served ${got:0:12}, checkout ${want:0:12})"
    n=$((n + 1))
  done < "$WORK/served"
  say "the page serves the checkout's files ($n checked, index.html among them)"
  code=$(curl -s -o /dev/null -w '%{http_code}' --max-time 20 "$SITE/lsp/health" || true)
  [ "$code" = 200 ] || die "the LSP does not answer through $SITE/lsp/health (HTTP ${code:-none})"
  say "the LSP answers through $SITE/lsp/health"
fi

if dry; then printf '\n=== done === (DRY: nothing changed)\n'
else printf '\n=== done ===\n  The web wallet runs %s; the Caddyfile is ops %s.\n' "$(g "$WALLET" log -1 --format='%h %s')" "$(g "$OPS" rev-parse --short=10 HEAD)"
fi
