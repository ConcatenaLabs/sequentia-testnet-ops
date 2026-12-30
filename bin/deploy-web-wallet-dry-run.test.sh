#!/usr/bin/env bash
# deploy-web-wallet-dry-run.test.sh: what DRY=1 bin/deploy-web-wallet.sh says of the payment names'
# export, which only a move to a commit without tooling/lsp/lnaddr-store.mjs needs. Checkouts are
# cloned from origins made here in a temporary directory; systemctl, the unit's node and GitHub's
# compare answers (files, through GH_API) are stand-ins. Runs, each changing nothing:
#   a. forward to a commit not fetched here that modifies the store: no export;
#   b. back to a commit without the store: the export, whether the checkout has that commit or not
#      (then even when the list of changed files does not name the store), and when the checkout's
#      origin is a relative path;
#   c. a commit the origin does not have, an origin that does not answer, and a list of changed
#      files that cannot be read or is not one, and a git that cannot read the commit's tree or
#      answers something else: stops, says why, and says nothing of an export;
#   d. a checkout that is a partial clone, or both: stops when git would fetch missing objects into
#      it or fails in a way that does not say, and with the git installed here either stops or
#      finishes, the same for both checkouts as for one.
# "Changing nothing" includes the checkouts' index, and no temporary directory is left behind.
# Needs git, node and python3.  bin/deploy-web-wallet-dry-run.test.sh
set -euo pipefail
here=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
tmp=$(mktemp -d); trap 'rm -rf "$tmp"' EXIT
unset GIT_OPTIONAL_LOCKS GIT_NO_LAZY_FETCH # the script sets its own
export GIT_CONFIG_GLOBAL=$tmp/gitconfig GIT_CONFIG_NOSYSTEM=1
git config --global user.email t@example.org; git config --global user.name t; git config --global init.defaultBranch main
fail() { echo "FAIL: $*"; [ ! -f "$tmp/log" ] || sed 's/^/  | /' "$tmp/log"; exit 1; }
STORE_JS=tooling/lsp/lnaddr-store.mjs
W=$tmp/wallet O=$tmp/ops
mkdir -p "$tmp/src-web/tooling/lsp" "$tmp/src-ops/systemd" "$tmp/src-ops/caddy" "$tmp/proc" "$tmp/api/compare" "$tmp/prov" "$tmp/run" "$tmp/bin"

cd "$tmp/src-ops"; git init -q
echo ':80' > caddy/Caddyfile; echo '[Service]' > systemd/lsp-b5b1.service
git add -A; git commit -qm ops; git clone -q "$tmp/src-ops" "$O"

cd "$tmp/src-web"; git init -q
commit() { git add -A; git commit -qm "$1"; git rev-parse HEAD; }
echo 'export {}' > tooling/lsp/lsp-server.mjs; OLD=$(commit "before the store")
echo 'export const v = 1' > "$STORE_JS"; NOW=$(commit "with the store")
git clone -q "$tmp/src-web" "$W"; git -C "$W" checkout -q --detach "$NOW"
# Made after the box's clone, so its checkout has neither.
echo 'export const v = 2' > "$STORE_JS"; MODIFIES=$(commit "changes the store")
git checkout -q -b without "$OLD"; echo x > other; WITHOUT=$(commit "never had the store"); git checkout -q main

# GitHub's compare answers: a...b lists what b changes since their merge base.
echo "{\"files\":[{\"filename\":\"$STORE_JS\",\"status\":\"modified\"}]}" > "$tmp/api/compare/$NOW...$MODIFIES"
echo '{"files":[{"filename":"other","status":"added"}]}' > "$tmp/api/compare/$NOW...$WITHOUT"

cat > "$tmp/systemctl" <<SC
#!/bin/sh
echo "\$*" >> "$tmp/calls"
ls -d "\$TMPDIR"/deploy-web-wallet.* >> "$tmp/workdirs" 2>/dev/null
[ "\$1" = show ] || exit 0
case "\$3" in
  ExecStart) echo "{ path=$tmp/unit-node ; argv[]=$tmp/unit-node $W/tooling/lsp/lsp-server.mjs ; }" ;;
  ExecMainStartTimestamp) [ -z "\${LSP_STARTED:-}" ] || echo "\$LSP_STARTED" ;;
esac
SC
printf '#!/bin/sh\nexit 0\n' > "$tmp/unit-node"; chmod +x "$tmp/systemctl" "$tmp/unit-node"
: > "$tmp/prov/lnaddr-names.sqlite"
# A git that fails to read one path of a tree, as on a damaged object (or answers $LS_TREE_SAYS),
# and is the real one otherwise.
cat > "$tmp/bin/git" <<SC
#!/bin/sh
case " \$* " in *" ls-tree "*" $STORE_JS "*)
  [ -z "\$LS_TREE_SAYS" ] || { echo "\$LS_TREE_SAYS"; exit 0; }
  echo "fatal: not a tree object" >&2; exit 128 ;; esac
exec "$(command -v git)" "\$@"
SC
# Gits that note the temporary directory, for runs that may stop before systemctl does: the real one
# (bin-log), one that does not know GIT_NO_LAZY_FETCH (bin-lazy), and one whose cat-file -e fails
# under it for another reason than a missing object (bin-fatal).
logging_git() { # $1 its directory, $2 what it does before the real git
  mkdir "$tmp/$1"
  cat > "$tmp/$1/git" <<SC
#!/bin/sh
ls -d "\$TMPDIR"/deploy-web-wallet.* >> "$tmp/workdirs" 2>/dev/null
$2
exec "$(command -v git)" "\$@"
SC
  chmod +x "$tmp/$1/git"
}
logging_git bin-log ''
logging_git bin-lazy 'unset GIT_NO_LAZY_FETCH'
logging_git bin-fatal 'case "$GIT_NO_LAZY_FETCH $*" in "1 "*"cat-file -e "*) echo "fatal: stand-in" >&2; exit 128 ;; esac'
chmod +x "$tmp/bin/git"
# Tracked files whose times differ from the index's: a git status that may write the index does.
touch -d '2001-01-01' "$W/tooling/lsp/lsp-server.mjs" "$O/caddy/Caddyfile"

state() { # everything a dry run must leave as it is
  local d
  for d in "$W" "$O"; do
    git -C "$d" rev-parse HEAD; git -C "$d" for-each-ref; GIT_OPTIONAL_LOCKS=0 git -C "$d" status --porcelain
    [ ! -e "$d/.git/index" ] || { sha256sum "$d/.git/index"; stat -c %y "$d/.git/index"; }
    find "$d/.git/objects" -type f | sort; ls "$d/.git/FETCH_HEAD" 2>/dev/null || true
  done
  ls "$tmp/prov"; ls "$tmp/keep" 2>/dev/null || true
}
dry() { # VAR=value... ; the run's exit status, its output in $tmp/log
  local before rc=0
  before=$(state); : > "$tmp/workdirs"
  env "$@" TMPDIR="$tmp/run" DRY=1 REQUIRE_ROOT=0 WALLET="$W" OPS="$O" PROV="$tmp/prov" PROC="$tmp/proc" KEEP="$tmp/keep" LOCK="$tmp/lock" \
    UNIT_LIVE="$O/systemd/lsp-b5b1.service" CADDY_LIVE="$O/caddy/Caddyfile" NAMES="$tmp/prov/lnaddr-names.json" \
    SYSTEMCTL="$tmp/systemctl" NODE=node SITE= LSP_LOCAL= GH_API="file://$tmp/api" \
    bash "$here/deploy-web-wallet.sh" > "$tmp/log" 2>&1 || rc=$?
  [ "$(state)" = "$before" ] || fail "the dry run changed something"
  [ -s "$tmp/workdirs" ] || fail "the dry run did not work in TMPDIR"
  [ -z "$(find "$tmp/run" -mindepth 1 -maxdepth 1 -name 'deploy-web-wallet.*')" ] || fail "the dry run left its temporary directory"
  ! grep -qE '^(stop|start|restart|daemon-reload)' "$tmp/calls" || fail "the dry run touched the unit"
  return "$rc"
}
EXPORT="DRY: would stop lsp-b5b1.service and write $tmp/prov/lnaddr-names.json from $tmp/prov/lnaddr-names.sqlite"
exports() { grep -qF "$EXPORT" "$tmp/log"; }
ended() { grep -q '=== done === (DRY: nothing changed)' "$tmp/log"; }
absent() { ! git -C "$W" cat-file -e "$1^{commit}" 2>/dev/null || fail "the checkout has ${1:0:10} already"; }
stops() { # $1 what the run is, $2 why it must stop, then VAR=value...
  local what=$1 why=$2; shift 2
  if dry "$@"; then fail "$what: did not stop"; fi
  grep -qF "STOPPED in step \"the web wallet checkout\": $why" "$tmp/log" || fail "$what: does not say why"
  ! grep -q 'would stop' "$tmp/log" && ! ended || fail "$what: went on"
}

echo "--- a. forward, the store modified, not fetched"
absent "$MODIFIES"
for c in "" "$MODIFIES"; do
  dry COMMIT="$c" || fail "a: stopped"
  ended && grep -qF "DRY: would move $W to ${MODIFIES:0:10}" "$tmp/log" || fail "a: did not reach the move"
  ! grep -q 'would stop' "$tmp/log" || fail "a: says it would export the names"
done

echo "--- b. back to a commit without the store"
dry COMMIT="$OLD" ALLOW_BACK=1 || fail "b: stopped"
exports && ended || fail "b: does not say it would export the names (commit in the checkout)"
absent "$WITHOUT"
dry COMMIT="$WITHOUT" ALLOW_BACK=1 || fail "b: stopped"
exports && ended || fail "b: does not say it would export the names (commit not fetched)"
git -C "$W" remote set-url origin ../src-web
dry COMMIT="$WITHOUT" ALLOW_BACK=1 || fail "b: stopped (relative origin)"
exports && ended || fail "b: does not say it would export the names (relative origin)"
git -C "$W" remote set-url origin "$tmp/src-web"
dry LSP_STARTED='2099-01-01 00:00:00 UTC' COMMIT="$WITHOUT" ALLOW_BACK=1 || fail "b: stopped (freshly started LSP)"
exports && grep -qF "DRY: would restart lsp-b5b1.service: it would be stopped to export its names" "$tmp/log" && ended || fail "b: does not say it would restart the LSP after exporting names"

echo "--- c. a commit that cannot be read"
NONE=1111111111111111111111111111111111111111
stops "c: no such commit" "could not read web ${NONE:0:10} from its origin" COMMIT="$NONE"
mv "$tmp/api/compare" "$tmp/api/away"
stops "c: no list of changes" "could not read what ${MODIFIES:0:10} changes" COMMIT="$MODIFIES"
mv "$tmp/api/away" "$tmp/api/compare"
list=$tmp/api/compare/$NOW...$MODIFIES; cp "$list" "$tmp/list"
for answer in '{}' '[]' '{"files":null}' '{"files":[{"status":"modified"}]}' \
  '{"files":[{"filename":42}]}' '{"files":[{"filename":null}]}' '{"files":[null]}'; do
  echo "$answer" > "$list"
  stops "c: compare answers $answer" "could not read what ${MODIFIES:0:10} changes" COMMIT="$MODIFIES"
done
cp "$tmp/list" "$list"
for c in "$OLD" "$MODIFIES"; do # in the checkout, and not fetched
  stops "c: git cannot read the tree" "could not read whether web ${c:0:10} has $STORE_JS" COMMIT="$c" ALLOW_BACK=1 PATH="$tmp/bin:$PATH"
done
stops "c: git answers another name" "could not read whether web ${OLD:0:10} has $STORE_JS" COMMIT="$OLD" ALLOW_BACK=1 LS_TREE_SAYS=other PATH="$tmp/bin:$PATH"
mv "$tmp/src-web" "$tmp/src-away"
stops "c: no origin" "could not fetch web ${MODIFIES:0:10} from its origin" COMMIT="$MODIFIES"
mv "$tmp/src-away" "$tmp/src-web"

echo "--- d. a partial clone"
# The checkout lacks $MODIFIES and its origin has it, so a git that fetches on a read changes the
# checkout, which dry() catches.
absent "$MODIFIES"
refuses() { grep -qF "STOPPED in step \"start\": $1 is a partial clone" "$tmp/log"; }
git -C "$W" config remote.origin.promisor true
if dry COMMIT="$MODIFIES" PATH="$tmp/bin-lazy:$PATH"; then fail "d: did not stop (wallet)"; fi
refuses "$W" || fail "d: does not say why (wallet)"
# Not told by git's version: distributions carry GIT_NO_LAZY_FETCH in older ones too.
if dry COMMIT="$MODIFIES" PATH="$tmp/bin-log:$PATH"; then
  ended || fail "d: did not finish"; honours=1; echo "    $(git version): reads without fetching"
else refuses "$W" || fail "d: stopped for another reason"; honours=0; echo "    $(git version): refused"
fi
if dry COMMIT="$MODIFIES" PATH="$tmp/bin-fatal:$PATH"; then fail "d: did not stop (cat-file exits 128)"; fi
refuses "$W" && grep -qF 'git cat-file -e exited 128' "$tmp/log" || fail "d: does not say why (cat-file exits 128)"
git -C "$W" config --unset remote.origin.promisor
git -C "$O" config extensions.partialClone origin
if dry COMMIT="$MODIFIES" PATH="$tmp/bin-lazy:$PATH"; then fail "d: did not stop (ops)"; fi
refuses "$O" || fail "d: does not say why (ops)"
git -C "$W" config remote.origin.promisor true # both now
if dry COMMIT="$MODIFIES" PATH="$tmp/bin-log:$PATH"; then
  [ "$honours" = 1 ] && ended || fail "d: did not finish, or finished for both but not for one"
else [ "$honours" = 0 ] && refuses "$O" || fail "d: stopped for both but not for one"
fi
echo "PASS: deploy-web-wallet.sh, 24 dry runs"
