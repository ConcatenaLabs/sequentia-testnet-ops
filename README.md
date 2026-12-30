# sequentia-testnet-ops

What the Sequentia testnet box serves, and the host configuration that routes
it. The box is `sequentiatestnet.com`; every product on it is its own
repository, pulled and built there. This repository holds the one file that
ties them together, the reverse proxy's configuration, and the scripts that
put it in place and keep copies of it.

## What is here

| Path | What |
|---|---|
| `caddy/Caddyfile` | The reverse proxy's configuration: one site, one path per product, TLS from Let's Encrypt. Installed at `/etc/caddy/Caddyfile`. |
| `caddy/caddy.env.example` | The secrets the Caddyfile reads as `{$NAME}` placeholders. The real file is `/etc/caddy/caddy.env`, mode 600, on the box and in the offline backups, never here. |
| `caddy/caddy.service.d/env.conf` | The systemd drop-in that hands `caddy.service` that file. |
| `bin/apply-caddy.sh` | Validates this checkout's Caddyfile against the secrets, installs it, reloads Caddy and checks every route answers. |
| `bin/deploy-web-wallet.sh` | The one way the web wallet goes live: its page, the LSP that runs from the same checkout with its unit, and this checkout's Caddyfile, together. See "Deploying the web wallet". `bin/deploy-web-wallet.test.sh` rehearses it in a container with the box's Node. |
| `bin/deploy-leaf-makers.sh` | The one way the leaf makers move to a web wallet commit: one maker at a time, each watched on its `/health` and put back by the script when it misses. See "Deploying the leaf makers". `bin/deploy-leaf-makers.test.sh` rehearses it in a container. |
| `bin/fronting-read.sh` | What the Arca operator fronts, why, and what fronting the market needs once fronted capital comes back promptly: in flight per asset and what holds it, refresh demand and return times, the steady state against the plan. Read-only. See "What the operator fronts". |
| `bin/our-capital.py` | What the bots that stand for our own capital hold, at the feed's prices, against the mainnet plan: our makers' holdings and our LSP's channels and float. Read-only. See "The testnet's numbers". |
| `bin/caddy-drift.sh` | Says whether the live Caddyfile differs from this checkout's. |
| `bin/fee-whitelist-cutover.sh` | The public nodes read their price servers' fee whitelists, and no price server writes to a node: the network's price server publishes at `http://sequentiatestnet.com/feewhitelist` (a file Caddy serves), the second operator's on loopback, and every public node and the second operator's node is connected to its price server by its configuration. Run in stages around a node release's cutover. See "The network's fee whitelist". |
| `bin/node-rpc-proxy.py` | The node JSON-RPC for browser wallets behind `/node-rpc`: the calls a wallet makes and no other, rate-limited, with the node's credential added on the box. Installed at `/usr/local/lib/node-rpc-proxy/`. |
| `bin/node-rpc-proxy-hold-test.py` | The node route's hold over HTTP: a hold kept for what it asks up to its bound, the per-source and overall bounds refused at once, anything else on `/hold` refused. |
| `bin/node-rpc-proxy-limits-test.py` | The node route's limits in simulated time: a refused batch costs nothing, a client asking every 2.2 s gets a 64-call batch through steadily, and at the shipped limits a wallet's restore is never refused while a source asking for the largest blocks gets its byte budget and no more. |
| `makers/liquidity-health.sh`, `makers/maker_funds.py`, `makers/liquidity-targets.json` | The makers' and the Arca operator's health, every ten minutes: the depth audit, treasury2026 kept at its floors (minting the faucet assets it runs short of), and every consumer refilled below its floor from `treasury2026` and `maker-bridged` only. See "The makers' health". |
| `makers/volume-takers.mjs` | Traders that trade against the makers on every rail and pair, both ways, at a daily volume target, ramped under load, health and wallet-latency rules. See "Trading volume: the volume takers". |
| `bin/load-record.py`, `systemd/box-load-record.service`, `systemd/box-load-record.timer`, `logrotate/box-load` | The box's load history: every five minutes, one line of the load average, the kernel's pressure, the CPU split and each busy unit's CPU, memory and processes, kept eight weeks. See "The box's load history". |
| `bin/btc-peers.py`, `systemd/btc-peers.service`, `systemd/btc-peers.timer`, `systemd/seq-rpc-proxy.service.d/own-checkout.conf`, `systemd/emissio.service.d/own-bitcoin.conf` | The box Bitcoin node's peer list every minute (addresses, user agents, sync heights, services, connection times), readable by Emissio and nobody else, the shared Bitcoin endpoint run from a checkout of its own, and Emissio's drop-in naming both (`systemd/emissio.service.d/own-bitcoin.conf`). See "The shared Bitcoin endpoint and the Bitcoin node's peers". |
| `bin/dex-health-probe.sh`, `systemd/seq-health-probe.service`, `systemd/seq-health-probe.timer` | The DEX's health on the box every five minutes, to the journal: the ports, the chain, the nodes' wallets, the relay's markets, every DEX unit and the Arca operator's watcher. See "The DEX health probe". |
| `bin/seqdex-depth-audit.py` | How deep every SeqDEX market is on every rail, and whether its best level can be taken now: one table and a verdict per directed market. See "How deep the books are". |
| `bin/arca-pg-restore-drill.sh` | Restores the Arca operator's database from its newest base backup and every WAL segment after it into a scratch cluster, and checks the last commit is there. |
| `postgres/arca.conf` | PostgreSQL's settings for the Arca operator's database: durability on, and every commit waits until the WAL receiver has it. |
| `backup/` | A script, a service and a timer that keep dated copies of the host configuration under `/var/backups/box`, four times a day, sixty deep; the Arca operator's daily PostgreSQL base backup; and the user timers that pull the bridge state and the Arca backups off the box. |
| `journald/90-sequentia-retention.conf` | The journal's size cap, and so how far back every unit's log reaches. See "Log rotation". |
| `logrotate/` | Rotation for the logs services append to. `bridges` covers the bridge services (`compagesd`, `compages-watch`, `compages-reserves`, `sbtc-bridge`): weekly or at 20 MB, twelve kept, compressed. `seqob-makers` covers every maker log under `/root/seqob-test/run`: at 20 MB, two kept, compressed. `seqob-ln` covers the SeqLN asset-node logs written via `log-file=` (`ln-asset`, `ln-asset-b`, and hosted `prov/node-*`): daily, seven kept (weekly, four kept for hosted nodes), all also rotated at the daily check when over 50 MB, compressed immediately. `bitcoin-ark` covers the Bitcoin ark's Bitcoin Core and Lightning logs under `/var/log/bitcoin-ark`: daily or at 50 MB, seven kept. `box-load` covers the load history: weekly, eight kept. |
| `systemd/` | The units of the bridge services on the box (`compagesd`, `compages-watch`, `sbtc-bridge`, and the `compages-reserves` snapshot timer) of the makers below (`seqob-pureln-fleet`, `seqob-conf-maker`, `seqob-samechain-fleet`, the `seqob-liquidity-health` timer, `seqob-mixed-gold-eurx-buyer-side`, `seqob-mixed-gold-eurx-seller-side`, `seqob-xmakers`, the four `seqob-submarine-*`, `seqob-subasset-maker`, `seqob-subasset-sell-maker-usdx`), of the order crosser and the covenant settler (`seqob-crosser`, `seqob-settler`; these two, `lsp-b5b1` and `seqob-volume-takers` each have a `memory.conf` drop-in: see "The takers' memory limits"), of the volume takers and their Lightning nodes (`seqob-volume-takers`, `seqob-ln-asset-b`, `seqob-ln-btc-taker`, as the `takers` user), of the other Bitcoin-side Lightning node (`seqob-ln-btc-maker`), of the Arca operator (`arca-signer`, `arcad`, `arca-pg-wal`, `arca-pg-basebackup`, its second watchtower `arca-watchtower-second`, and its Lightning node `arca-ln`, with `arcad.service.d/bitcoin-ark.conf` where the Bitcoin ark runs), of the node JSON-RPC for browser wallets (`node-rpc-proxy`), of the Bitcoin ark (`bitcoin-ark-bitcoind`, `bitcoin-ark-cln`, `bitcoin-ark-captaind`, `bitcoin-ark-watchmand`), of the oracle-bond watcher (`sequentia-oracle-watcher`, which slashes an oracle's bond on two prices for one pair and time and can see no oracle key), of the status page's checker (`gatus`), and of the web wallet's backend (`lsp-b5b1`, whose hosted Lightning nodes run in `seqln-hosted.slice` and outlive its restarts); none holds a credential, each service reads its own mode-600 config. |
| `bitcoin-ark/` | The Bitcoin ark's configuration templates (Bitcoin Core, the Lightning gateway, Bark's server and watchman), its fee proxy (`fee-proxy.py`) with the test that runs it against a stand-in node (`fee-proxy.test.py`), and the patches its server, its Bark client and its hold plugin carry. |
| `makers/` | The scripts that keep SeqOB makers running on the box: `pureln-fleet.sh` (pure-Lightning makers), `supervise-conf.sh` (confidential makers), `samechain-fleet.sh` (interactive same-chain makers), `mixed-maker.sh` (the two mixed GOLD/EURX makers), `supervise-xmakers.sh` (the cross-chain makers), `subasset-requote.sh` (which reprices a sub-asset or submarine maker from the feed, and starts it again at once when it ends), `covenant_seed_all.mjs` (the on-chain covenant ladder) and `covenant_reclaim.py` (which takes back the coins of its expired orders). Installed in `/root/seqob-test`. `seqob-makers.env.example` names the secrets the shell scripts read; the seeder reads the node's `elements.conf`. |
| `status/gatus.yaml`, `status/site/index.html` | The testnet status page at `sequentiatestnet.com/status/`: the checks [Gatus](https://github.com/TwiN/gatus) runs every minute against the public address (the chain, the explorer, the web wallet, the faucet, Compages, the staking pools, Emissio and the Sequentia Core download), and the page that shows them. See "The status page". |
| `bin/apply-docs.sh` | Pulls [sequentia-docs](https://github.com/ConcatenaLabs/sequentia-docs), the tester guide, builds it with its own `build.sh` and installs it in `/srv/docs`, which the Caddyfile serves at `/docs/`. |
| `bin/apply-status.sh` | Builds Gatus at the pinned version if it is not there, installs its config, its unit (`systemd/gatus.service`) and the page, restarts it and checks every check has run. |
| `regression/` | The regression suite: every capability a person relies on in the web wallet, SeqDEX, Ambra browser and Ambra mobile, checked on the live testnet from a laptop in headless Chromium after each deploy, `node regression/run.mjs`. See `regression/README.md`. |
| `downloads/index.html` | The full download page at `sequentiatestnet.com/download/`, a card for every product the box publishes, installed at `/root/sequentia/downloads/index.html` beside the release files it links; the explorer's server serves that directory. See "The download pages". |
| `downloads/core/index.html` | The public download page at `sequentiatestnet.com/download/core/`, the one the site's front page, sequentia.io and concatenalabs.com link: Sequentia Core (the node and desktop wallet) and Ambra for Android, reaching the same files through `../`. It names no other product. |
| `bin/apply-downloads.sh` | Installs both download pages, has the release publisher point every card at the newest file present, and checks every file the pages link is on the box. |

## Checks

CI (`.github/workflows/checks.yml`) runs on every pull request and on `main`: `shellcheck -S
warning` over every `*.sh`, a compile of every Python file, the proxy tests
(`bin/node-rpc-proxy-limits-test.py`, `bitcoin-ark/fee-proxy.test.py`), the Bitcoin ark refill's
guards against a regtest Bitcoin Core (`makers/bark_refill_test.py`) and the regression suite's
unit tests. The regression suite itself runs against the live testnet and is not part of it. A
capability that ships on a user-facing surface gets its row in `regression/CAPABILITIES.md` and its
check under `regression/checks/` in the same change; one removed intentionally takes its row and
check out with it.

## The routes

Read `caddy/Caddyfile`: each `handle_path` names a path and the port the
product listens on. The wallet, the explorer, the bridge, the faucet, the
registry and the download pages fall through to the explorer's own server on
port 8080, which serves them; everything else is proxied to its own process.
That server also renders the site's two menu pages: the front page at `/`,
which links the explorer, the staking pool board, the faucet, the Compages
bridge, Emissio and the public download page (Sequentia Core and Ambra for Android), and the full menu of every product at
`/secretfullmenu`, which nothing links to.
Two paths sit behind basic auth because they show simulated regulated data;
the SBTC peg path carries a bearer token the browser never sees.

The SeqDEX order-book relays each have a mount. `/seqob` is the on-chain book
(the relay on port 9955), `/seqob-pln` the Lightning book (9965), `/seqob-subas`
and `/seqob-subasbuy` the sub-asset books (9971, 9966): the Caddyfile hands each
to the explorer's server, which forwards every path under a mount to its relay,
the courier's WebSocket included. `/seqob-conf` is the confidential book (9975),
proxied directly. The SeqDEX site at `/dex/` reads a market's book and the fills
of its covenant orders under `/seqob`
(`/seqob/v1/market/{base}/{quote}/orderbook` and `…/fills`), so both come from
the same relay. `apply-caddy.sh` checks that `/seqob`, `/seqob-pln` and
`/seqob-conf` answer, besides the products' pages.

`/leafmaker` is the live leaf maker on port 9979 (the web wallet's
`tooling/lsp/leaf-maker.mjs`, run by `leaf-maker.service` as its own user): the
web wallet's and Ambra's user mode ask it for in-tree swaps at
`/leafmaker/v1/…`. It is not among the routes `apply-caddy.sh` checks, since
the maker runs only once its own owner script has set it up.

`/leafmaker-btc` is the live BTC maker on port 9978: the same program with its
BTC desk, run by `leaf-maker-btc.service` as its own user, its Bitcoin Lightning
node `leaf-maker-btc-ln.service` of its own (channel peer: the service's Bitcoin
node every wallet's hosted Bitcoin node has its channel with). User mode asks it
for BTC trades at `/leafmaker-btc/v1/…`. Like `/leafmaker`, `apply-caddy.sh`
does not check it.

## The status page

`sequentiatestnet.com/status/` says whether the testnet works: the chain's
height, the age of its last block and whether its Bitcoin anchor is current,
then each public service, working or not, with its last hour of checks and its
share of passed checks over a day.

Gatus does the checking. It runs every check in `status/gatus.yaml` once a
minute through the public address, keeps a day of results in
`/var/lib/gatus/data.db` and listens on `127.0.0.1:8097` only. The page,
`status/site/index.html`, is static: it reads two views of Gatus's API that the
Caddyfile publishes under `/status/api/` (the newest results, and one check's
uptime), and the chain's figures from `/chainstatus`, which the explorer's
server computes from its node and the testnet4 indexer. A group on the page is
working when every check in it passed its newest run.

To add or change a check, edit `status/gatus.yaml` (and `SERVICES` in the page
for a new group), merge, then on the box:

```sh
cd /root/sequentia/sequentia-testnet-ops && git pull --ff-only
bin/apply-status.sh
```

A new route under `/status/` also needs `bin/apply-caddy.sh`.

## Deploying the web wallet

The web wallet's page goes live whenever its checkout on the box moves, and
its LSP (`lsp-b5b1`) runs from that same checkout, importing several of the
page's own modules. So the two move together, with the Caddyfile, through one
script, run as root on the box from a laptop's checkout of this repository:

```sh
ssh seq 'DRY=1 bash -s' < bin/deploy-web-wallet.sh      # what it would do; changes nothing
ssh seq 'bash -s' < bin/deploy-web-wallet.sh            # deploy the web wallet's origin/main
ssh seq 'COMMIT=<sha> bash -s' < bin/deploy-web-wallet.sh
```

It moves this checkout to `origin/main` and applies its Caddyfile with
`bin/apply-caddy.sh` only when it differs from the installed one. It installs
the LSP's unit, `systemd/lsp-b5b1.service`, over the file systemd loads it
from when the two differ, and reloads systemd. Then the unit's node, run with
the options of its ExecStart as systemd reads it, must load `node:sqlite`,
which the payment names' store needs: the box's Node 22.11 loads it only with
`--experimental-sqlite`, which the unit passes (a later Node, and a web wallet
from before that store, ignore the flag). If it cannot, a unit file the deploy
installed is put back as it was and the deploy stops before the web wallet
moves, so the LSP is never left unable to start. It then
moves `/root/sequentia/sequentia-web-wallet` to the commit. It refuses
modified tracked files, and a commit that does not contain what runs now,
unless `ALLOW_BACK=1` is set.

The LSP restarts only when the deploy installed its unit, changes a file it
loads, or a file it loads is newer than its process: anything under `tooling/lsp/`, the page's
modules it imports (followed import by import), and the leaf library. Every
hosted wallet node running before is checked by pid after.

Last, it checks through the public address that the page serves the
checkout's `index.html` and every served file the deploy changed, and that
the LSP answers.

The commit it replaces goes into `/root/deploy-web-wallet/history` as the
checkout moves, and the script prints the command that rolls back to it (the
same command, with `COMMIT=<that sha> ALLOW_BACK=1`). Rolling back from a
commit with the payment names' SQLite store (`tooling/lsp/lnaddr-store.mjs`)
to one without it, that command first stops the LSP and exports the names to
the JSON file the older code reads, with the unit's own node, from the
checkout before it moves, keeping the file it replaces in
`/root/deploy-web-wallet`. The export keeps every name, and a released or
moved-away name stays refused to every other key under the older code. If the
export fails, the LSP is started again and nothing moves. The store's path is
the LSP's own, read from its unit's environment (`LNADDR_STORE`, else
`PROV_DIR/lnaddr-names.json`), or `NAMES=<path>`. Deployed forward again, the
store takes back what the older code did meanwhile. A dry run fetches
nothing into the checkouts: it asks the remote what `origin/main` is, and
GitHub what that changes when the box has not fetched it yet. What it has to
read of a commit the box does not have (the Caddyfile and the unit of the ops
commit, whether the web wallet's has the names' store) it reads from that one
commit, fetched into a temporary directory it removes. If the origin does not
give the commit, the dry run stops and says so; name a commit the box has not
fetched by its full id.

Other units that run from the same checkout are named in its first step, and
are not restarted by it. The unit's drop-ins (`systemd/lsp-b5b1.service.d/`)
are installed by hand, as before.

`bin/deploy-web-wallet-dry-run.test.sh` checks what a dry run says of the
names' export, towards commits the box has and has not fetched, in a temporary
directory (it needs git, node and python3, not docker).

`bin/deploy-web-wallet.test.sh` runs it in a container with the box's Node
(the official 22.11.0 build, checked against its published SHA-256), a
stand-in `systemctl` that reads the unit only on `daemon-reload`, and checkouts
cloned from origins of commits made there, each running the web wallet's real
name service of the commit it stands for (the one before the SQLite store, and
the one with it, at the commits the test names): a dry run; a deploy that
installs the unit with the flag and imports the names; the same pasted again; the
rollback line while the names file cannot be written (refused, the LSP running
again); the rollback line, after which a name in use, a released name and a
moved-away name each keep their key under the older code; forward again,
taking back what the older code did; and a unit without the flag, which is
refused before the web wallet moves, with the unit file put back. It needs
docker, curl and git, and runs in CI.

## Deploying the leaf makers

The three leaf makers (`leaf-maker-btc.service` from `/opt/leaf-maker-btc`,
`leaf-maker.service` and `leaf-maker-agents.service` from `/opt/leaf-maker`)
move to a web wallet commit through one script, run as root on the box from a
laptop's checkout of this repository, naming the commit and the arca commit its
`leaves/pkg` was built from:

```sh
ssh seq 'DRY=1 COMMIT=<web wallet commit> LIBRARY=<arca commit> bash -s' < bin/deploy-leaf-makers.sh   # the checks only
ssh seq 'COMMIT=<web wallet commit> LIBRARY=<arca commit> bash -s' < bin/deploy-leaf-makers.sh
```

Before anything moves it checks every checkout: the commit contains what it
runs now (`ALLOW_BACK=1` for a deliberate step back) and web `FLOOR`, its
`leaves/pkg` is built from `LIBRARY`, its maker keeps working coins, sizes
quotes on a pass's room and stops quoting when its sync ends no pass, no
tracked file is modified, and no unit runs from a maker checkout but the makers
and the volume wallets (`seqob-volume-wallet@*`, `OTHER_UNITS`): anything else
would restart on the new commit, so it is refused before anything moves.

Then it takes the makers one at a time, the BTC maker first. It moves the
maker's checkout, has the new library size the maker's store (`leaf-maker.mjs
--size`, from a private copy: the store's size and live coins, the refresh
step's items, and what each slice reads before them, against what an older
library read; a sizing that fails or answers no sizing stops that maker and puts
its checkout back, unless `SIZE=0`), restarts that maker alone, holding the makers' health run's lock
for the restart, and reads its `/health` until the maker has ended a sync pass
(within `SYNC_WAIT`, 300 s) and an upkeep pass (within `UPKEEP_WAIT`, 900 s) and
says `ok`, answers its quotes and has logged its working coins. A maker that
misses any of it is put back on the commit its checkout ran, the units the
script restarted from that checkout are restarted on it (both makers of
`/opt/leaf-maker` when the agents' maker misses), and the script stops before
the next maker, saying why. Once every maker passed it restarts the other
units that run from a maker checkout (the volume wallets), times three firm
offers of the leaf maker, each released at once, and counts each maker's
forfeit errors. Every move and every step back is written to
`/root/deploy-leaf-makers/history`. Before a checkout moves, the script writes
a pending marker under `/root/deploy-leaf-makers/pending/` (plus a marker for
its volume wallets when present) and removes each marker only once its makers
or volume wallets have settled (or after a rollback completes). If a restart
fails (health-lock timeout, nonzero `systemctl restart`, or a unit that does
not come back active), a signal (`SIGHUP`, `SIGINT`, `SIGTERM`) interrupts the
run, or an unexpected `set -e` failure occurs while a checkout is pending, its
`EXIT` trap puts that checkout back on the commit it ran, restarts any units
already restarted from it, and records the step back in
`/root/deploy-leaf-makers/history` (keeping the pending marker on disk if
rollback itself cannot complete). If an earlier run was killed before its
`EXIT` trap could run, pasting again sees the pending marker and still sizes,
restarts and watches that checkout's makers (rolling back to its previous
commit if any misses) without needing `FORCE_RESTART=1`, and refuses malformed
pending markers rather than skipping recovery. Pasted again once every checkout
and its units have no pending markers, it moves nothing, restarts nothing
(`FORCE_RESTART=1` restarts them) and checks every maker's `/health`.

`bin/deploy-leaf-makers.test.sh` runs it in a container as the box does: as
root, with the makers' users owning their checkouts and git run as them, and a
stand-in for `systemctl` and the makers. It moves all three makers on a good
commit, leaves everything on a second paste, puts the BTC maker back by itself
when it ends no sync pass, puts `/opt/leaf-maker` and both its makers back
when the agents' maker ends no upkeep pass, refuses a checkout that another
unit runs from, puts the BTC maker's checkout back, unrestarted, when the
library's sizing of its store fails or answers no sizing, recovers a paste
killed during sizing on a second paste (including parent-only `SIGKILL` lock
release, rolling back a bad commit to its prior commit, shared-checkout
rollback and recovery, and malformed marker refusal), and verifies that the
`EXIT` trap rolls back checkouts and affected units on a crash or nonzero exit
during restart, a health-lock timeout, a `SIGTERM` during sizing, or an
unexpected `set -e` failure. CI runs it on every pull request.

## The network's fee whitelist

A fee whitelist is static when written by hand and dynamic when the node is
connected to a price server and reads the list it publishes; a price server
never writes to a node. Every testnet node is connected by default to the
network's price server, `seq-price-server.service`, at
`http://sequentiatestnet.com/feewhitelist`. That price server writes its list as
a file (`price_server.py --publish-file /srv/feewhitelist/feewhitelist.json`),
and the Caddyfile's `/feewhitelist` route serves that file, over plain http
because the node links no TLS library. The route serves the file and nothing
else: the price server's own web UI is never proxied, since behind a proxy every
request comes from loopback, which that UI treats as its admin when no password
is set. The file holds the rates and when they were made, nothing else.

The public nodes (the committee, the dexnode, the explorer node, the pool-board
node) read the same list, each by a `feepriceserver=` line in its own
`elements.conf`, which outranks a list once written by hand in its data
directory. The second operator's node reads its own operator's price server,
`arca-b-priceserver.service`, which publishes on `127.0.0.1:18690`. Neither price
server holds a node's login.

`bin/fee-whitelist-cutover.sh` puts all of this in place at a node release's
cutover, in three stages around the fleet's stop and start, so no public node
ever runs with an empty or a one-asset list. The network price server's code runs
from a detached checkout of the node repository of its own,
`/root/seq-price-server-src`, moved forward, never back, and both price servers
are restarted whenever it runs. Its first line is the count of public nodes it
found. `TRIAL=1` checks one round of the new code and changes no node, price
server or Caddy file.

`STAGE=before` runs with the fleet up, before anything moves, and records what
the way back needs: the public nodes running then (the fleet the later stages
act on; a directory whose node is not running is left alone), the commit the
network's price server runs, and the release the second operator's bundle link
names. It therefore runs before the second operator's bundle moves to the
release, and refuses once it has. `STAGE=before` and `TRIAL=1` also match every
node the network's price server writes to today (the RPC ports in its
`node_rpcs`), and the node the second operator's writes to, against the running
nodes it connects, and refuse on any that matches none or more than one. A
node's RPC port is read as the node reads it (its chain's section first, the
first value of a key, comments, included files, its command line, its chain's
default) and checked against the ports its process listens on.

`STAGE=before` also records every public node directory on disk, running or
not, with its RPC port. Before `STAGE=stopped` changes anything, and before
`STAGE=started` reports success, each holds the fleet as it is then against
that record: a node directory added or removed since, a node that was stopped
and has run since or runs now, a node on another port, and (at `STAGE=stopped`)
a node the node release's switch under way will start that was not running,
or the other way round, is refused by name, with what to do. A node the
cutover did not connect would keep a list nothing updates. The switch is found
by its state directory, `/root/sequentia/node-cutover-v<version>`, through its
`phase` and `fleet.txt` (`SWITCH_STATE` names one).

`STAGE=stopped` installs the Caddy route when the address does not serve a
valid list itself: a redirect, which is what the site answers a path it has no
route for, is no route. `BACK=1` undoes what it changed, with the fleet
stopped (when `STAGE=stopped` changed nothing, it only clears the records and
the fleet may run): each configuration byte for byte when nothing else in it changed, the
drop-ins, the published file, the second operator's price-server files (put back
in the directory they came from, by its own path), the Caddyfile and its
environment drop-in, and the checkout the route was applied from (these two only
when nothing else changed them since; otherwise it says what it leaves). It
first checks that the code each price server will then run accepts the node
login it puts back: the release moves the node checkout the network's price
server runs from, and the second operator's bundle moves its link. When one
refuses, it changes nothing and prints the command that moves that code back.
`BACK=1` refuses, and creates nothing, on a box where `STAGE=before` recorded
no cutover.

The script changes only what it wrote. A drop-in at either price server's
`publish.conf` that it did not write (it carries no mark of the script's) is
refused by `TRIAL=1`, `STAGE=before` and `STAGE=stopped`, and never removed by
`BACK=1`. A published list already at `/srv/feewhitelist/feewhitelist.json` is
kept, with its owner and mode, before the new price server writes there, and
`BACK=1` puts it back. `BACK=1` puts each Caddy file back through a temporary
beside it and a rename, so the file holds the old bytes or the new and never a
part, and keeps a pending record from before the first file changes until Caddy
has reloaded: a run stopped in between reloads on the next paste.

Each run first checks that it is on the testnet box (its host name); on any
other host it stops before it opens or creates anything.

Every stage can be pasted twice, and a run cut short is taken up by the next
paste of the same stage or by `BACK=1`. Wherever a run stops, it prints the
state of the box, the paste that goes forward and the paste that goes back.
Temporaries that hold a configuration are created mode 600 before anything is
written to them and removed on every exit; a run killed outright leaves them to
the next paste, which removes them first. A paste while another run holds the
lock waits 20 seconds for it, then exits 75 having done nothing.

```sh
git -C <this checkout> fetch -q origin
git -C <this checkout> show origin/main:bin/fee-whitelist-cutover.sh | ssh seq 'TRIAL=1 bash -s'
git -C <this checkout> show origin/main:bin/fee-whitelist-cutover.sh | ssh seq 'STAGE=before bash -s'   # fleet running
git -C <this checkout> show origin/main:bin/fee-whitelist-cutover.sh | ssh seq 'STAGE=stopped bash -s'  # fleet stopped, new binaries in place
git -C <this checkout> show origin/main:bin/fee-whitelist-cutover.sh | ssh seq 'STAGE=started bash -s'  # fleet started
```

`PP-FEE-WHITELIST` in the regression suite checks the address answers a fresh
published list and nothing of the price server's UI.

## Changing a route

On a laptop, in a branch: edit `caddy/Caddyfile`, open a pull request, merge
it. On the box:

```sh
cd /root/sequentia/sequentia-testnet-ops && git pull --ff-only
bin/apply-caddy.sh
```

`apply-caddy.sh` refuses a Caddyfile that does not validate and installs
nothing then — an invalid Caddyfile would otherwise take every product down at
the next reload. An edit made on the box by hand shows up in
`bin/caddy-drift.sh`; commit it here or apply the checkout, so the file the
repository holds is the file that runs.

## The node JSON-RPC for browser wallets

A browser wallet that follows the chain itself (the leaf wallet of the web
wallet and of the extension) needs a node's JSON-RPC, and a browser can hold
no node credential. `/node-rpc` is that node, same-origin with the wallet's
page: `bin/node-rpc-proxy.py`, run by `node-rpc-proxy.service` on
`127.0.0.1:18940`, forwards one call at a time to the node the Arca operator
uses, which runs with `-txindex` and `-validateanchor`, and adds the node's
credential itself. Nothing links to the path.

- **Methods.** Exactly the calls the wallet makes, each with the arguments it
  sends: `getblockchaininfo`, `getblockhash`, `getblockheader`, `getblock`
  (the raw block only), `getrawtransaction`, `gettxout`, `getrawmempool`
  (txids only), `getmempoolentry`, `getmempoolinfo`, `scantxoutset` (`start`
  with single `raw()` or `addr()` scripts), `decodescript`, `validateaddress`
  (one address, which the wallet reads before it pays it, offboards or claims
  to it), `getsupervisedassets`, `isassetfrozen` (an asset and one script),
  `getanchorstatus`,
  `getfeeexchangerates`, `dumpassetlabels` (the node's rates are keyed by
  label) and `sendrawtransaction`, the one call that writes.
  Every other method, a wallet's path and named arguments are refused with
  403 (or 404, 400) before the node sees them. A batch of up to 64 of these
  calls is taken as one request, except `sendrawtransaction` and
  `scantxoutset`, which go one at a time; a batch carrying any other call is
  refused whole. The leaf wallet asks for what one check reads of all its
  coins in a batch, and makes the calls one by one where a batch is refused.
- **Rate.** Each source (the address Caddy saw; an IPv6 /48) has two
  budgets: 1,000 calls a second in bursts of 30,000, and 16 MB a second of
  the node's answers in bursts of 300 MB; all sources together have 5,000
  calls and 64 MB a second, in bursts of 100,000 and 600 MB. A call costs the
  node a small fixed part and a part that grows with its answer (on a
  regtest node, a `getblockhash` about 8 µs of a core, a `getblock` of a
  66 kB block or a `getrawtransaction` of a 45 kB one about 1.8 ms), so the
  call budget bounds the first and the byte budget the second. A wallet
  restored from its phrase reads its chain two calls a block from its oldest
  coin's block up, mostly small blocks: the trade checks' wallet, weeks of
  history, reads about 24,000 calls and a few hundred megabytes at a few
  hundred calls and a few megabytes a second, inside both budgets, so it is
  never refused; a source asking for the largest blocks again and again gets
  16 MB a second once its burst is spent;
  each call in a batch counts as one, and a batch is admitted whole or refused
  whole, taking nothing when it is refused, so a wallet that asks again gets
  through once the tokens it needs have gathered. A call is admitted while
  the source's byte budget is not overdrawn, and its answer's bytes are taken
  once it is sent (`bin/node-rpc-proxy-limits-test.py` holds all of this, in
  simulated time, at the limits the proxy ships with). `scantxoutset` reads the whole UTXO
  set, and a wallet makes a few after each new block (one per window of its
  on-chain scripts and per output it looks for), none while the chain has not
  moved since its last command: thirty in a row from a
  source, then one a second, and four a second in all, bursts of sixty; they
  run one at a time, each waiting up to a minute for the one before it. A call past a limit is refused with 429.
  Caddy refuses a body over 1 MB.
- **The hold.** `GET /node-rpc/hold?ms=N` answers 204 after `N` milliseconds,
  30 seconds at most, and does nothing else. The leaf wallet's library blocks
  in a browser worker, and a pause between two tries (after a 429, say) could
  only spin a processor core there; the web wallet's worker gives the library
  a wait that is a synchronous request to this path instead, which costs the
  browser nothing. A hold counts as one call; a source holds at most four at
  once and all sources 256, and past either a hold is refused 429 at once (the
  wallet then waits on its clock). `ms` outside 1 to 600,000, any other query
  and any body are refused with 400.
- **The credential.** The unit runs as a dynamic user with nothing of its own
  to read. A drop-in, `/etc/systemd/system/node-rpc-proxy.service.d/node.conf`,
  names the node's address and hands the process the node's `elements.conf`
  as a systemd credential, from which it reads `rpcuser` and `rpcpassword`;
  the password is in no other file.

Installing it, or changing it, from the checkout:

```sh
install -D -m 644 bin/node-rpc-proxy.py /usr/local/lib/node-rpc-proxy/node-rpc-proxy.py
install -m 644 systemd/node-rpc-proxy.service /etc/systemd/system/
mkdir -p /etc/systemd/system/node-rpc-proxy.service.d
printf '[Service]\nEnvironment=NODE_RPC_URL=http://127.0.0.1:18300/\nLoadCredential=node.conf:/root/seq-testnet/dexnode/elements.conf\n' \
  > /etc/systemd/system/node-rpc-proxy.service.d/node.conf
systemctl daemon-reload && systemctl enable --now node-rpc-proxy.service
bin/apply-caddy.sh
```

## What the proxy answers while levod is down

Caddy answers a 502 or 503 on Levo's paths itself when levod is not there,
so a restart is not a blank page. A page path gets "Levo is restarting", a
small HTML page that says nothing about any sale changes while it is down;
an API path (`/levo/api/*`) gets JSON in the shape levod's own refusals have,
`{"code": "unavailable", "error": "levod is not answering; try again in a
minute"}`, so a client reads a code rather than parses a page. Both come from
the `handle_errors` block in `caddy/Caddyfile`, and Levo's `doc/api.md`
names the JSON answer in its status table.

## A new secret

`caddy/Caddyfile` is public and holds no secrets. Add a Caddy secret as a
`{$NAME}` placeholder in the Caddyfile, list the name with a description in
`caddy/caddy.env.example`, and put the value in `/etc/caddy/caddy.env` on the
box in single quotes. `apply-caddy.sh` reads the file the way systemd does, so
a `$` inside a value is safe.

Never put a credential on a process command line or in a systemd unit's
`Environment=` or `ExecStart=`. Every user on the box can read a command line
(`ps`, `/proc/<pid>/cmdline`) and every unit's `Environment=` and `ExecStart=`
(`systemctl show`), regardless of the file's permissions. A unit takes secrets
from a mode-600 `EnvironmentFile=` or `LoadCredential=`, and passes none to its
program as an argument.

## The download pages

Both pages share one stylesheet and one script, copied into each: a card per
product with a button per platform, each file's size read from the server, the
visitor's own platform's button in gold, what the product does and how to
install and update it folded under the buttons, and one "Check your download"
section with the signed checksum list, its signing key and the key's
fingerprint. Change the two copies together.

A product's card links only to that product: its files, its source, its build
instructions, its own site. Where a platform has no build, the card leaves the
platform out rather than sending the visitor to another product.

A release changes nothing here. The release publisher (`seq-release-publisher`
on the box, its code in the node repository under
`contrib/sequentia/release-publisher/`) builds each new version, puts its files
in `/root/sequentia/downloads/`, and rewrites both pages to the newest file
present on every run: each link and file name it matches by its recipe's file
pattern, and each version chip, a `<span class="ver" data-ver="RECIPE">version
X</span>` keyed by the recipe's name. A card keeps that span and those file
names in that form, or the publisher stops updating it.

A change to the pages themselves merges here, then goes live on the box:

```sh
cd /root/sequentia/sequentia-testnet-ops
git fetch origin && git checkout --detach origin/main
bin/apply-downloads.sh
```

which installs both pages, runs the publisher once with no product to build so
every card names the newest file present, and checks every file the pages link
is there. While a release build holds the publisher's lock, that build
repoints the pages as it ends.

## Backups

```sh
install -m 644 backup/box-config-backup.service backup/box-config-backup.timer /etc/systemd/system/
systemctl daemon-reload && systemctl enable --now box-config-backup.timer
backup/box-config-backup.sh                 # the first copy now
```

A copy is a tarball of `/etc/caddy/Caddyfile` and Caddy's own systemd
drop-in, and nothing else under `/etc`: another unit's drop-in may carry a
token, and a copy is meant to hold no secret. Copy `/var/backups/box` off the
box with the rest of the deployment's backups: a lost disk otherwise loses
every route at once.

## Log rotation

```sh
df -h /                                      # check free space before first copytruncate of large logs
install -m 644 logrotate/bridges logrotate/seqob-makers logrotate/seqob-ln /etc/logrotate.d/
logrotate -d /etc/logrotate.d/seqob-makers   # dry run: what it would do
logrotate -d /etc/logrotate.d/seqob-ln       # dry run: SeqLN asset-node logs
```

`compagesd`, `compages-watch`, `compages-reserves` and `sbtc-bridge` append their output to a file
(`StandardOutput=append:`), which keeps it open, so rotation copies the file
and truncates it in place (`copytruncate`) rather than moving it. The maker
supervisors under `/root/seqob-test` append one file per maker to
`/root/seqob-test/run` with a shell `>>` redirect, and the SeqLN asset nodes
configured with `log-file=` (`ln-asset`, `ln-asset-b`, and hosted `prov/node-*`)
keep their files open the same way, so `seqob-ln` rotates them with
`copytruncate` as well (lines written during the brief copy-to-truncate window
may be missed). `maxsize 50M` is evaluated when the daily logrotate timer runs
rather than acting as a hard mid-day cap; before first installing `seqob-ln` on
a host with multi-gigabyte pre-existing logs, check free disk space (`df -h`)
and, if needed, archive any wanted tail and run `truncate -s 0` on oversized
old debug logs so the initial `copytruncate` copy cannot exhaust disk space.
The system's daily logrotate timer applies them; nothing needs restarting.

Every other service logs to the journal, the Arca operator's units among them
(`arcad`, `arca-signer`, `arca-ln`, `arca-pg-wal`, the watchtowers), and needs
no logrotate entry: journald rotates and vacuums its own files, oldest first,
once they reach its cap. The cap sets how far back a unit's log reaches. The
default is 4 GB, about five days of this box's logs (about 0.7 GB a day, a
fifth of it `arcad`'s); `journald/90-sequentia-retention.conf` raises it to
24 GB, about a month:

```sh
[ -d /etc/systemd/journald.conf.d ] || install -d -m 755 /etc/systemd/journald.conf.d
install -m 644 journald/90-sequentia-retention.conf /etc/systemd/journald.conf.d/
systemctl restart systemd-journald           # services keep their log streams
journalctl --disk-usage                      # the space it holds
journalctl -q -o short-iso | head -1         # its oldest entry: how far back it reaches
```

## The testnet's numbers

The testnet runs on mainnet's numbers, with pretend value: 1 tSEQ stands for
1 SEQ (the Sequence token) at its planned launch price, $0.175, and 1 USDX
for $1. The market-data feed serves tSEQ at that price (`SEQ_DAY1` in the
node repository's `contrib/price-server/mock-price-api.py`); every other
asset takes its live market price. So the operator's bond, each
counterparty's instant budget and every inventory a tester meets are worth
what they will be worth on mainnet, and a limit that binds on mainnet binds
here first: a refresh waits when the operator's cap for its asset is full,
and a maker says it takes the rest after its next round when its instant
budget is.

| What | The mainnet plan, mirrored here | Where it is set |
|---|---|---|
| The operator's equivocation bond | 10,000,000 tSEQ, about $1.75M | the operator's `[bond]` (arca `server/README.md`) |
| What each of our instant counterparties (makers, swap services, the LSP) holds out of round per round | a tenth of the bond at its market value, about $175k | each one's `instant_budget` |
| What the market's in-tree makers (`leaf-maker`, `leaf-maker-agents`) hold out of round per round | half the bond at its market value, about $875k | `instant_budget` `"0.5"` in `/etc/leaf-maker/maker.json` and `agents.json` |
| The operator's fronting | 5,000,000 tSEQ, and about $200k across the priced assets | the operator's per-asset in-flight caps |
| Our makers' inventory | about $275k across every pair | the BTC leaf maker (below), `HEALTH_LEAF_MAKERS` |
| Our LSP's Lightning capital | about $100k, channels and the float that opens them | below |
| The Bitcoin ark's limits | those of Second's mainnet Bark server | `bitcoin-ark/captaind.toml` ("The Bitcoin ark") |

### Whose capital each bot stands for

The bots simulate the whole market: other market makers and traders as well
as us. Only what stands for our own capital follows the plan. The rest of
the market keeps its size, so the books stay as deep and the trading as
busy as a full market would make them; the plan is never met by shrinking
it.

| Bot | Stands for | Its capital |
|---|---|---|
| The Arca operator (`arcad`): its pool, bond and caps | us, the operator | the plan's bond and fronting |
| The BTC leaf maker (`leaf-maker-btc`, `/leafmaker-btc`): BTC against each of the six non-supervised assets, and every pair of the six | us, our market maker | about $275k: its BTC desk's BTC, the rest split evenly over the six assets |
| The LSP (`lsp-b5b1`) with its Lightning nodes `ln-asset` and `btc-maker`: their channels to wallets and to the arks' Lightning gateways, and their on-chain float | us, our LSP | about $100k |
| The in-tree leaf maker (`leaf-maker`, `/leafmaker`), with its resting desk | another market maker in the tree | the market's |
| The agents' leaf maker (`leaf-maker-agents`) | the in-tree counterparty of the simulated traders | the market's |
| The covenant seeder, the interactive, confidential, cross-chain, submarine, sub-asset and mixed makers | other market makers | the market's |
| The pure-Lightning fleet, and the channels between our LSP's nodes and `ln-asset-b` and `btc-taker` | other Lightning makers and their nodes | the market's |
| The volume takers and volume wallets, the order crosser, the covenant settler | traders and arbitrageurs | the market's |

The instant budget is each counterparty's own risk appetite: how much it holds
out of round, trusting the operator's bond, before it waits for a round. Ours
keep the plan's tenth. The two in-tree makers that stand for the rest of the
market take half: a market of several makers lends the operator more trust a
round than one maker's share does. A maker over its budget quotes nothing in
any pair until its received coins are refreshed. Refreshes of one asset wait
when the operator's in-flight cap for that asset is full. So the market's
makers would otherwise stop quoting every pair whenever one asset's cap is
reached, or the bond asset's price falls.

Our makers and our LSP are kept at the plan this way:

- **The health pass** refills the BTC leaf maker only to $34,000 of each asset
  (`HEALTH_LEAF_MAKERS`), its share of the $275k beside its BTC.
- **What is above the plan moves to the market**, never out of it. Our
  maker's excess goes to the in-tree leaf maker in the tree (on the receiver,
  `leaf-maker.mjs --receive ASSET ATOMS`, a receive request cut to its
  instant budget's room; on our maker, `--pay FILE`), so it stays on the same
  book. Our LSP's float above what opens its next channels goes on chain to
  the covenant seeder (USDX) and to `seqdex-mm-btc` (BTC). Every such move
  names its source and destination wallet.
- **`bin/our-capital.py`** reads what ours holds against the plan, read-only.
  Its LSP figure counts the channels to wallets and to the arks' gateways at
  their balance on our side; those move only as their holders pay, so a
  figure above the plan made of channel balances comes down as they do.

### What the operator fronts

The Arca operator fronts capital for every refresh: the new coin is paid
from the operator's wallet, and the value comes back once every coin on the
lowest node the given-up coin rested on is released and the watcher reclaims
that node. *In flight* is fronted capital not back yet: refresh demand times
the time it takes to come back. A trade inside the Ark uses none of it, and
neither does the refresh of a board, which the operator's forfeit of the
board pays back at once. Each asset's in-flight cap (`in_flight_cap` in
arcad's configuration) bounds it; a refresh that would pass the cap waits for
a later round.

Refresh demand comes from three places:

- **received coins settled**: a coin paid out of round is refreshed by its
  receiver, roughly the value paid in the Ark;
- **order placements**: a resting order gives up coins in a round, and a
  maker re-rests a level whenever it fills or reprices;
- **merges**: a maker past `max_coins` merges coins of a round. It merges
  boards first and never its own merge coin, so its merges front little
  (`tooling/lsp/README.md` in sequentia-web-wallet).

Capital stays out longer than a few minutes only while a coin rests on a node
beside released ones (the operator names such coins and the wallet library
refreshes them at its next sync), while a payment's coins are not all
refreshed (the payee's and the payer's change), or in batches made before
RECLAIM-D with a coin paid on without a delegation, which come back only at
collection, 28 days after their round. Once a node's holders have released,
it comes back in about the watcher's pace, minutes.

So the plan's fronting carries the market when capital comes back fast:
tSEQ's 5M carries all of its demand; the priced assets' $200k carries the
market outside its busiest days, and on such a day about half the received
flow settles on the chain instead, or is paid on out of round before it is
refreshed. An instant counterparty may hold up to a tenth of the bond's value
out of round; a maker that pays on what it receives before refreshing it
refreshes only the rest, never less than one coin in five (the depth limit of
5), so a budget that holds about an hour of the received flow brings the
busiest day under the plan. If received coins came back in hours rather than
minutes, the same day would need about a hundred times the plan: fast returns
are what make it work.

`bin/fronting-read.sh` measures all of this on the box (SELECTs only, in a
read-only transaction, and GETs of arcad's `/v1/info` and `/v1/chain`): what
is in flight per asset and what holds it; refresh demand per asset and cause
per hour over a window (`SINCE`, default 72 hours); each cause's return time
(value-weighted mean, p50, p90); the busiest day of in-Ark payments
(`TRADES_SINCE`, default 7 days); the steady state, demand times mean return
time; and the verdict against `PRICED_TARGET` (default 200000) and
`TSEQ_TARGET` (default 5000000). Its dollar values use the operator node's
rates, so they follow the price feed.

## The maker fleets

Every SeqDEX book's depth comes from a maker that is there, or from coins
locked in a covenant on the chain; an offer nobody can fill is never posted. The
assets made markets in are native BTC, tSEQ, USDX, EURX, GOLD, SILVR, OILX,
USDC.e and EURC.e. Restricted assets and sale tokens are left out: their issuers
govern every transfer of them. Each rail, what keeps it deep, and whose coins:

| Rail | Book or endpoint | Maker | Pairs | Coins |
|---|---|---|---|---|
| Covenant orders | `/seqob` (9955) | `makers/covenant_seed_all.mjs`, run by the covenant-reseed and seqob-covenant-topup timers, its stale orders parked by seqob-covenant-park.timer | every pair of the eight Sequentia assets, twenty levels a side | node wallet `covenant-seeder` (dexnode) |
| Interactive same-chain | `/seqob` (9955) | `makers/samechain-fleet.sh`, `seqob-samechain-fleet.service` | every pair of the eight, both sides, ten levels | Ocean accounts `lq-sc-<BASE>-<QUOTE>` |
| Orders resting in the Arca tree | `/seqob` (9955) | the leaf maker's resting desk (`leaf-maker.service`) | every directed pair of the six non-supervised assets, eight levels | the leaf maker's own wallet |
| In-tree swaps (the wallets' user mode) | `/leafmaker` (9979) | `leaf-maker.service` (sequentia-web-wallet `tooling/lsp/leaf-maker.mjs`) | every directed pair of the eight, eight levels | the leaf maker's own wallet |
| BTC in one hash-lock, and in-tree swaps | `/leafmaker-btc` (9978) | `leaf-maker-btc.service`, the same maker with its BTC desk and its own testnet4 Lightning node; ours (see "The testnet's numbers") | BTC against each of the six non-supervised assets, both ways, and every directed pair of the six, eight levels | its own wallet and node |
| Lightning | `/seqob-pln` (9965) | `makers/pureln-fleet.sh` | BTC and every pair of the six non-supervised assets, eight levels | the `ln-asset` and `btc-maker` Lightning nodes |
| Cross-chain BTC | `/seqob` (9955) | `supervise-xmakers.sh` on the box | BTC against each of the six, twelve levels | `xmm` (Sequentia), `seqdex-mm-btc` (testnet4) |
| Confidential | `/seqob-conf` (9975) | `makers/supervise-conf.sh` | every directed pair of the six, twenty levels | Ocean accounts `conf2-<BASE>-<QUOTE>` |

USDC.e and EURC.e are supervised: they are never confidential, they do not rest
in the Arca tree, and no Lightning leg carries them, so they trade on the
covenant, interactive and in-tree rails only, and there is no one-step trade
between them and BTC. They are minted by the Compages bridge as deposits arrive,
into the dexnode wallet `maker-bridged`, so their levels are cents and deepen as
supply does. The makers are funded from `treasury2026` (node000) and, for those
two, `maker-bridged`, and from nowhere else; "The makers' health" keeps them
topped up. To see how deep every book is right now, run
`bin/seqdex-depth-audit.py` (see "How deep the books are"), or read
`/root/seqob-test/run/depth-audit.txt` on the box, which the health timer
rewrites every ten minutes.

```sh
install -m 755 makers/pureln-fleet.sh makers/pln_size.py makers/supervise-conf.sh makers/mixed-maker.sh makers/samechain-fleet.sh /root/seqob-test/
install -m 644 makers/covenant_seed_all.mjs /root/seqob-test/
install -m 755 makers/covenant_reclaim.py /root/seqob-test/
install -m 644 systemd/seqob-pureln-fleet.service systemd/seqob-conf-maker.service systemd/seqob-samechain-fleet.service   systemd/seqob-mixed-gold-eurx-buyer-side.service systemd/seqob-mixed-gold-eurx-seller-side.service /etc/systemd/system/
systemctl daemon-reload
systemctl restart seqob-pureln-fleet.service seqob-conf-maker.service seqob-samechain-fleet.service   seqob-mixed-gold-eurx-buyer-side.service seqob-mixed-gold-eurx-seller-side.service
```

Each script launches one maker process per price level and keeps it running:
`pureln-fleet.sh` the pure-Lightning makers (six assets against BTC and every
asset pair, both sides, eight levels), `supervise-conf.sh` the confidential
makers (every directed pair, both sides), `samechain-fleet.sh` the interactive
same-chain makers on the on-chain book (every pair of tSEQ, USDX, EURX, GOLD,
SILVR, OILX, USDC.e and EURC.e, both sides, ten levels a side from one process
each). The maker binaries come from the
`seqdex` checkout on the box; each maker's key is a box-local file created on
first use, and each maker appends to its own log in `/root/seqob-test/run`.

Amounts come from the price feed and the asset registry on the box. Those are
separate services, so a script waits until they answer before it starts
anything, and it starts no maker whose amounts did not come out as whole atoms
(a maker launched with an empty argument prints its usage text on every
relaunch and fills the disk).
Both scripts compute them each time they launch a maker: a maker retires its
offers at expiry (an hour) and is relaunched at the price of that moment. In
`pureln-fleet.sh` each level is priced on its own size, so the ladder moves away
from the market by its offset only (20 bps at the touch against BTC, 40 bps
between assets, +25 bps a level). Its first level is worth $6,200 against BTC and $10,500
between assets (`PLN_BTC_L1_USD`, `PLN_AA_L1_USD`), so the first 1% holds about $50,000 a
side, and each level is 1.5 times the one before, up to five times the first. Every launch caps
that by the room the Lightning channels have (`makers/pln_size.py`: what the node can send of
what the maker gives and receive of what it gets, shared by the six ladders that give the same
asset), so the fleet quotes no level a taker could not fill; with the channels unreadable it
falls back to the small fixed sizes in the script. A maker that exits within a minute is relaunched with
a doubling delay, up to five minutes; one that ran longer is relaunched after
eight seconds. To requote a whole fleet at current prices at once, restart its
service.

`samechain-fleet.sh` gives each pair one Ocean account, `lq-sc-<BASE>-<QUOTE>`:
the sell maker gives the base and the buy maker the quote, so the two never
reach for the same coin, and each pays its fees in what it gives. Level 0 rests
20 bps off the feed and holds $10,000 of the base (about $50,000 a side within 1% of the
price), or less where an asset names a
smaller level 0 in the script's list and a pair takes the smaller of its two
(USDC.e and EURC.e, minted by the bridge a few units at a time, $0.20); each deeper level is 25 bps
further and 1.2 times larger, and the maker trims the deepest levels to what
its account holds. A maker re-posts a level a lift filled, asks the node about
every coin its wallet selects (`-node-rpc`), so it never answers a lift with a
coin one of its own swaps spent, and retires its ladder to be priced again after
ten minutes, or as soon as the feed's price has moved to within 10 bps of its
level 0 (`seqob-maker -guard-feed`). Level 0 is kept clear of the pair's best
bid and ask on the book (see "How the makers price"). A pair whose account holds nothing of what one side gives shows no
offers on that side until it is funded. Every setting is an environment
variable at the top of the script.

`mixed-maker.sh sell` and `mixed-maker.sh buy` are the two mixed GOLD/EURX
makers (GOLD over Lightning, EURX on-chain): the first sells GOLD on the relay
at :9966, the second buys it on :9971. Each launch prices the offer from the
feed, 20 bps off it on the maker's side, and the maker retires it hourly.

`covenant_seed_all.mjs` keeps the on-chain covenant ladder of every pair of
tSEQ, USDX, EURX, GOLD, SILVR, OILX, USDC.e and EURC.e: twenty levels a side, 30
bps from the feed at the touch and 25 bps more a level, each level a fixed sum in
the reference unit, multiplied by `COVSEED_SCALE` (50: $1,500 to $13,000 a level) for the faucet
assets, and cents for USDC.e and EURC.e, which the bridge mints a few
units at a time. Amounts are computed in each asset's atoms (USDC.e and EURC.e
have six decimals), and the seeder checks a level against the book in atoms too:
it leaves out a level that would cross the book or come within 10 bps of its best
price on the other side. A listed order the feed's price has moved through is
parked (see "How the makers price"), by every pass and by the park pass that
`seqob-covenant-park.timer` runs every two minutes (`COVSEED_MODE=park`, under
its own lock, writing only `run/covenant-parked.json`). A fill pays
the seeder at a taproot address of its own wallet (drawn once, kept in its keys
file as `payoutAddress`), so what the ladder earns funds its next levels; the
raw payout key in that file is the REFUND key. A legacy wallet has no taproot
addresses: its fills pay that raw key, which no wallet holds, and the seeder
says so on each pass. An order
is written to the seeder's state before it is listed: one the relay refuses for
a passing reason (its rate limit, a restart) is listed again on the next pass,
never funded twice, and one it refuses outright waits for its reclaim at expiry.
Every path and endpoint can be named in the environment (`COVSEED_*` at the top
of the file). The covenant-reseed and seqob-covenant-topup timers run it. A covenant
keeps the price it was funded at until its locktime (40,000 blocks), so a level
takes the current price only when it is funded again, after a fill or once it
expires. An order 30 blocks from its lock leaves the ladder for the state's
`expired` list, and each pass ends by running `covenant_reclaim.py`: for every
expired order whose lock has passed it spends the covenant through its REFUND
leaf back to the seeder wallet, the fee paid in the same asset, and an order
whose covenant is spent is written to `run/covenant-reclaimed.jsonl`. The
refund is built with the node's Python test framework and seqdex's
`seqob_covenant.py` (the regtest-proven spend), from the checkouts at
`/root/sequentia/Sequentia` and `/root/sequentia/seqdex`.
`covenant_reclaim.py --dry-run` builds and tests each refund without
broadcasting it.

```sh
install -m 644 makers/covenant_seed_all.mjs /root/seqob-test/
install -m 644 systemd/seqob-covenant-park.service systemd/seqob-covenant-park.timer /etc/systemd/system/
systemctl daemon-reload && systemctl enable --now seqob-covenant-park.timer
```

`COVSEED_MODE=probe COVSEED_PROBE=GOLD_USDX:ask:100` funds one deliberately
crossing order, here GOLD sold for USDX 100 bps under the feed's price (the two
assets may be named in either order), of
`COVSEED_PROBE_USD` ($20), and exits; pasted again while it rests, it funds
nothing more, and once it has been taken, a new one. It checks that the book un-crosses by itself: the park passes
leave a probe alone for its first ten minutes, so the order crosser has the
first chance to take it.

### How the makers price

Every maker of the on-chain book follows one rule, so that the book every wallet
shows (covenant, resting, interactive and cross-chain offers, both orientations
of a pair taken together) is never crossed by its makers:

- **One feed.** Prices come from the box's market-data feed (`/prices`, port 8088;
  Caddy serves the same values publicly through the :8080 app). Each ticker carries
  `as_of`, the time of the reading it serves, and a maker takes a price more than ten
  minutes old as no price: its pair is not quoted until the feed reads its source again.
- **Never through the book.** Before it quotes, a maker reads the pair's best bid
  and ask from the relay's ticker (`/v1/market/<base>/<quote>/ticker`, every
  rail, both orientations, liftable offers only). It never asks at or below the
  best bid plus 10 bps, nor bids at or above the best ask less 10 bps; a level
  that would is left out or moved clear of it.
- **Stale is withdrawn.** A quote is stale once the feed's mid has moved to
  within 10 bps of it on the wrong side (an ask at or below mid × 1.001, a bid
  at or above mid × 0.999). The interactive fleet retires and re-quotes; the
  leaf maker's resting desk cancels and rests the order again; the covenant
  seeder, whose coins stay in a covenant until its lock, cancels the listing and
  parks the order. A parked order is listed again, under a new offer id, once
  the price is back on its right side and clear of the book; parked for a day,
  its level is funded again and its coins are reclaimed at the lock.

| Maker | Feed read | Book checked | Stale quote |
|---|---|---|---|
| interactive fleet (`samechain-fleet.sh`) | at each launch, and every 20 s while it quotes | at each launch | retired and re-quoted |
| resting desk (`leaf-maker.service`, `rest.guard_bps`) | every minute | before each level is rested | cancelled and rested again |
| covenant seeder (`covenant_seed_all.mjs`) | at each pass | before each level is funded or listed again | parked, every two minutes |

A cross can still appear: an order from anyone else, or two makers quoting in
the same second. The order crosser, `seqob-crosser.service` (seqdex
`cmd/seqob-crosser`, configured in `/etc/sequentia/seqob-crosser.env`), reads
every relay's book in both orientations of every pair and, when a bid meets an
ask of another maker at a profit over its costs, takes both: covenant legs with
`seqob-cli covfill` from the dexnode wallet `lsp-inventory`, interactive legs
with `seqob-cli lift` from its taker key, cross-chain and Lightning legs on
their own rails. It keeps the spread, and its exposure to a second leg that
fails is capped by `-max-exposure-atoms`.

The maker scripts read the node RPC URLs, which carry passwords, from
`/etc/sequentia/seqob-makers.env` (mode 600; `makers/seqob-makers.env.example`
names them) and hand them to each maker, with its key, in its environment
(`SEQOB_NODE_RPC`, `SEQOB_XSEQ_RPC`, `SEQOB_BTC_RPC`, `SEQOB_MAKER_PRIV`),
never as a flag: every user on the box can read a command line. The units that
start a maker directly take the same variables from an environment file of
their own (`seqob-xseq.env` for the submarine makers, `subasset-maker.env`,
`subasset-sell-maker.env`, `seqob-crosser.env`, `seqob-settler.env`, all mode
600 under `/etc/sequentia`).

The pure-Lightning makers that trade against BTC, and the submarine makers,
pay and receive bitcoin through one Lightning node on Bitcoin testnet4, in
`/root/sequentia/lsp/btc-maker`. While it is down they have no BTC leg: each
exits on "btc lightning-rpc unreachable" and waits to be relaunched.

The other end of its largest channel is a second testnet4 node, btc-taker,
which the order crosser (`seqob-crosser`) and the volume takers take offers
through. It runs as the volume takers' user (see "Trading volume: the volume
takers"), in `/var/lib/volume-takers/ln/btc-taker`; `/root/sequentia/lsp/btc-taker`
links there for root's services.

```sh
install -m 644 systemd/seqob-ln-btc-maker.service systemd/seqob-ln-btc-taker.service /etc/systemd/system/
systemctl daemon-reload
systemctl enable --now seqob-ln-btc-maker.service seqob-ln-btc-taker.service
```

Each node reads its Bitcoin RPC credentials from the `config` file in its own
directory, on the box only, and the Lightning binaries come from the `seqln`
checkout there.

## Trading volume: the volume takers

`makers/volume-takers.mjs` trades against the makers, so the testnet carries the
volume of a busy market: every pair of the faucet assets and every pair against
BTC, both ways, at sizes from tens to tens of thousands of dollars, the side
leaning with the price feed. Every trade is a real one, settled by the makers'
own code on its rail and recorded by the relays in the one trade log the tickers
and charts read.

| Rail | How a trade is made |
|---|---|
| `tree` | an in-tree swap through a headless wallet running the wallets' own composer engine (sequentia-web-wallet `tooling/user-mode-wallet.mjs`, `POST /trade`, units `seqob-volume-wallet@<port>`), against the agents' leaf maker `leaf-maker-agents.service` (127.0.0.1:9977), so a person's trade never queues behind theirs. That maker signs its trade reports with the public leaf maker's relay key (a copy of its `rest-offer.key`), which the relay already lists, so its trades reach the trade log with no change to the relay; it rests no orders, so the key signs nothing else for it. Each trade pays with what a wallet holds: the side drawn when an idle wallet can pay it, else the other side (which trades the wallet back toward balance), else the largest trade one side can pay, at least $50 |
| `pln` | a pure-Lightning swap: `seqob-crosser -take … -take-families pureln` |
| `onchain` | a covenant fill or an interactive lift: `seqob-crosser -take … -take-families covenant,samechain` |

Each pair's trades arrive at random at the rate that makes its daily target at
the ramp's step. A trade picks its rail by the configured mix, waits for a free
slot on it (a full rail is counted as `busy`, a capacity signal), and is sized
log-uniformly between the configured bounds. The ramp holds each step (a share
of the target) for a while and goes up only after a clean stretch. A broken rule
holds it, and after ten minutes steps it back, saying which rule (`HOLD`): the
box's CPU pressure over 25% (the share of the last minute its tasks waited for a
CPU, which a build at low priority in a slice of its own barely moves, where the
load average counts it in full; the load average over 75% of the cores where the
kernel keeps no pressure); a rail's success rate under 98%;
the in-tree trade's p95 time over its bound; or the wallet probe (a person's
trade, through the public wallet-facing maker, every five minutes) slower by more
than a second than at the first step. While the operator's finality waits on
the Bitcoin anchor (`chain` names its `/v1/chain`), the in-tree rail makes no
trade (an in-tree trade waits on that finality; the wallet probe is one), the
Lightning and on-chain rails trade on at their own share, which needs none, and
the ramp holds where it is (`HOLD PAUSE (in-tree only)`), never stepping back
for it. The summary counts the in-tree trades the pause held back
(`tree_skipped_paused`). The configuration names the assets, the
pairs and their targets, the mix, each rail's concurrency, the sizes, the ramp,
the takers' wallets and the crosser's command line. The takers' coins come from
their own wallets, which the health pass refills.

They run as `seqob-volume-takers.service` (`systemd/`) under the `takers`
system user, which owns their state and their two Lightning nodes and nothing
else: the script is installed at `/opt/volume-takers/volume-takers.mjs` from
this checkout, beside the SeqLN binaries the nodes run
(`/opt/volume-takers/seqln`, with `asset-bin/` for ln-asset-b), and the state is
`/var/lib/volume-takers` (`trades.jsonl`, `summary.json`, the crosser's state,
and the nodes under `ln/`). The configuration is
`/etc/volume-takers/volume-takers.json` (root, readable by the group `takers`);
the node RPC URL the on-chain rail spends through is `SEQOB_SEQ_RPC` in
`/etc/volume-takers/takers.env` (mode 600, read by systemd), which the crosser
hands its legs in their environment. Their on-chain coins are the dexnode
wallet `volume-taker`, which the health pass keeps at its target; their
Lightning legs go through the taker nodes `ln-asset-b` and `btc-taker`
(`seqob-ln-asset-b.service`, `seqob-ln-btc-taker.service`, as the same user).

```sh
runuser -u takers -- env SEQOB_SEQ_RPC=… node /opt/volume-takers/volume-takers.mjs --config /etc/volume-takers/volume-takers.json --dry-run  # no trade: the schedule, sizes and ramp
```

It writes one line a trade to `<state>/trades.jsonl` and, every minute, a summary
to `<state>/summary.json` and stdout: each pair's settled volume over the last
day and hour, and each rail's trades, success rate, p50 and p95 times and busy
count.

## How deep the books are

`bin/seqdex-depth-audit.py` reads every book and maker a wallet reaches and
prints one row per directed market (the taker gives one asset and gets
another) and one cell per rail: how many price levels the offers make against
the rail's target, their depth in the price server's reference unit, and
whether the best level can be taken right now. It runs anywhere with Python 3
and no packages:

```sh
bin/seqdex-depth-audit.py                     # the public site's books
bin/seqdex-depth-audit.py --quiet --json /tmp/depth.json   # only what falls short, and the full report
bin/seqdex-depth-audit.py --awaiting USDC.e,EURC.e     # report these assets' markets without counting them
bin/seqdex-depth-audit.py --crossed-only      # every pair's best bid and ask, and the crossed ones
```

The assets are native BTC, tSEQ, USDX, EURX, GOLD, SILVR, OILX, USDC.e and
EURC.e: 36 pairs, 72 directed markets. Restricted assets and sale tokens
are left out, because their issuers govern every transfer of them. The rails:

| Rail | Where | Target | The check on the best level |
|---|---|---|---|
| `cov` | covenant orders on the on-chain book (`/seqob`) | 20 | the order's coin is unspent at the tip |
| `rest` | orders resting as leaves in an operator's tree (`/seqob`) | 8 | the operator calls the order active, at the coin the offer names |
| `int` | interactive same-chain offers (`/seqob`) | 8 | a lift the relay must refuse (below) |
| `xbtc` | cross-chain BTC offers (`/seqob`) | 8 | the same |
| `pln` | the Lightning book (`/seqob-pln`) | 8 | the same |
| `conf` | the confidential book (`/seqob-conf`) | 8 | the same |
| `leaf` | the leaf maker's quotes (`/leafmaker`) | 8 | its quote |
| `leafbtc` | the BTC leaf maker's quotes (`/leafmaker-btc`) | 8 | its quote |

The audit also lists the interactive offers older than `--stale-minutes` (30):
the fleet re-quotes every ten minutes, so an older one is an earlier run's offer
no one co-signs, which a taker meets as "maker did not answer". Any such offer
makes the exit status 1.

An offer is counted in whichever orientation its maker listed it, as every
wallet and the SeqDEX site read a pair: an order selling the quote for the base
on the reversed market is a bid. The check on an interactive, cross-chain or
Lightning offer asks the relay's courier to lift one atom more than the offer
has left. The relay answers "maker is not connected" when nobody can fill it
and "take_amount exceeds active_amount" when its maker is there; either way no
session opens, nobody signs, and the maker is not disturbed.

Some rails cannot carry some markets, and the table shows `-` there: BTC lives
on the parent chain, so no covenant, resting, interactive, confidential or
in-tree order holds it; and the supervised assets (USDC.e, EURC.e) are never
confidential and have no Lightning leg at the Arca operator, so they do not
rest in the tree and have no one-step trade against BTC in default mode. A
market passes when every rail a default-mode surface uses for it reaches its
target with a liftable best level: covenant, interactive, resting and in-tree
for a pair of Sequentia assets, the Lightning book and the BTC leaf maker for a
pair against BTC. `--awaiting` names assets whose markets are shown but not
counted: a bridged, fully backed asset (USDC.e, EURC.e) that no maker can
hold until a deposit has minted it. The cross-chain and confidential books are the developer
views' and are reported, marked `~`, without being required.

Last, the audit prints every pair's best bid and ask in the book every wallet
shows (the covenant, resting, interactive and cross-chain offers of `/seqob`,
both orientations together) beside the feed's price, and marks a pair whose
best bid is at or above its best ask `CROSSED`, naming the two offers, their
rails and makers, their distance from the feed and their age.
`--crossed-only` reads only that book and the feed and prints only this. The
exit status is 0 when every market passes and none is crossed, 1 when one
falls short or is crossed, and 2 when a book or the price feed could not be
read.

## The DEX wallet daemon's limits

`seqdex-wallet.service` (Ocean, the wallet daemon the interactive and
confidential makers hold their coins in) runs under the limits in
`systemd/seqdex-wallet.service.d/limits.conf`: killed and restarted at 18 GB,
never in swap, at most two cores at half the default CPU weight. Its accounts
scan the chain each on its own, a few at a time while they catch up. It has no
`MemoryHigh`: past one the kernel throttles a process instead of killing it,
and a throttled wallet daemon accepts connections and answers none, for hours,
where a killed one is back within seconds and the journal says so. The Go
runtime gets `GOMAXPROCS=2`, the quota's cores, and `GOMEMLIMIT=13GiB`, three
quarters of `MemoryMax`, so the collector works harder well before the kill.
The daemon stops within seconds on SIGTERM (it ends its clients' notification
streams and saves where each account's scan has got to); `TimeoutStopSec=90`
is room for that. The health probe says when it accepts but does not answer
(`wallet_answers`), and the health pass when it holds more than half its
file-descriptor limit open (`FILE DESCRIPTORS HIGH`) and when it is resident
past 8 GB (`MEMORY HIGH`): either is a leak, hours before it stops answering
(`HEALTH_LEAK_UNITS` names the units and their sizes, `unit:MB`). A restart
costs Ocean its startup rescan and nothing else.

```sh
install -D -m 644 systemd/seqdex-wallet.service.d/limits.conf /etc/systemd/system/seqdex-wallet.service.d/limits.conf
systemctl daemon-reload && systemctl restart seqdex-wallet.service
```

The wallet daemon unlocks itself at start: `systemd/seqdex-wallet.service.d/unlock.conf`
names `/root/seqdex-data/wallet-unlock.env` (mode 600, kept only on the box), which holds
`OCEAN_PASSWORD`, the same password seqdexd reads from its
`SEQDEX_WALLET_UNLOCK_PASSWORD_FILE`. So the makers that sign from it keep working whether
seqdexd runs or not. seqdexd still unlocks the wallet at its own start (a no-op when it is
already unlocked), so it never reads a transaction from a locked wallet, and a seqdexd stop
leaves the wallet unlocked. The environment file quotes the password, escaping `\` and `"`;
`bx4_1_bringup.sh` (the owner's bring-up script) writes it from seqdexd's password file.

## The takers' memory limits

The units that take offers run their legs as child processes in their own
control groups, on the box that also runs the committee's nodes. Each has a
memory limit, so a runaway leg is killed inside its unit and never by the
kernel's machine-wide out-of-memory killer, which picks its victim from every
process on the box:

| Unit | Drop-in | Limit | Measured peak |
|---|---|---|---|
| `seqob-crosser` (the order crosser and its `seqob-cli` legs) | `systemd/seqob-crosser.service.d/memory.conf` | 2 GB | a lift: 25 MB at 29 coins at the taker's address, 45 MB at 1,000, 465 MB at 10,000; the crosser itself about 16 MB |
| `lsp-b5b1` (the web wallet's backend and its `seqob-cli` swaps) | `systemd/lsp-b5b1.service.d/memory.conf` | 2 GB | 86.8 MB, the largest of 44 runs over eight days |
| `seqob-settler` (the covenant settler) | `systemd/seqob-settler.service.d/memory.conf` | 512 MB | 20 MB |
| `seqob-volume-takers` (the volume takers and their crossers) | `systemd/seqob-volume-takers.service.d/memory.conf` (`OOMPolicy` only; the limit is in the unit) | 2 GB | |

At the limit the kernel kills the largest process of the group. That is
usually a leg. Each of these units sets `OOMPolicy=continue`, so the unit keeps
running and reports that leg as failed. systemd's default, `stop`, would end
the whole unit and every leg in flight with it. When the service itself is
the process killed, it exits and its `Restart=` brings it back. None sets
`MemoryHigh`, for the reason given under the wallet daemon's limits below:
past it the kernel throttles a process instead of killing it.

```sh
for u in seqob-crosser lsp-b5b1 seqob-settler seqob-volume-takers; do
  install -D -m 644 systemd/$u.service.d/memory.conf /etc/systemd/system/$u.service.d/memory.conf
done
systemctl daemon-reload
systemctl show -p MemoryMax -p OOMPolicy seqob-crosser.service lsp-b5b1.service seqob-settler.service seqob-volume-takers.service
```

`daemon-reload` applies a new limit to a running unit's control group
without a restart. A limit set at runtime (`systemctl set-property --runtime`,
kept under `/run/systemd/system.control/`) takes precedence over these files
until it is removed or the box restarts, so `systemctl show -p DropInPaths`
is where to look when the limit shown is not the file's.

## The makers' health

`seqob-liquidity-health.timer` runs `makers/liquidity-health.sh` every ten
minutes, from this checkout on the box:

```sh
install -m 644 systemd/seqob-liquidity-health.service systemd/seqob-liquidity-health.timer /etc/systemd/system/
systemctl daemon-reload && systemctl enable --now seqob-liquidity-health.timer
```

Each run audits every book (`bin/seqdex-depth-audit.py`, kept as
`/root/seqob-test/run/depth-audit.json` and `depth-audit.txt`; every crossed
market goes to the log as a `CROSSED` line), keeps the treasury at its floors,
and then refills every consumer that holds less than its floor of a target, back
to the target. A run holds `/run/lock/seqob-liquidity-health.lock` while it
works, and a run that finds it held logs `a run is in progress` and leaves
everything alone. A script that works on the makers itself (stops one, pays from
one) takes the same lock with `flock -w` for each step that does, so that no
run moves coins under it, and lets it go between steps; it waits up to one run
for the lock, because a run lasts about as long as the timer's interval and the
next one starts as soon as it ends. The targets are in the reference unit (USD on the testnet), sized
for a busy public testnet: several million dollars a day traded in every pair of
the faucet assets.

| Consumer | Target of each asset it gives | Refilled below | Where it is set |
|---|---|---|---|
| treasury2026 itself | $30M of USDX, EURX, GOLD, SILVR and OILX | half, by minting | `treasury_floors` in `makers/liquidity-targets.json` |
| the Arca operator's pool | $20M of every asset it serves, from the moment it serves it ($18M of tSEQ, at most its tSEQ budget) | half | `arca-operator` in the targets file |
| the covenant seeder's wallet | $1.5M ($2.5M of tSEQ, its fundings' fee asset) | half | `covenant-seeder` |
| the order crosser's wallet (`lsp-inventory`) | $200,000 | half | `lsp-inventory` |
| the volume takers' wallet (`volume-taker`) | $300,000 | half | `volume-taker` |
| the faucet's Bitcoin side (its `arca` wallet's Bitcoin ark wallet, which pays the faucet's BTC) | 5,000,000 sats | half | `faucet-btc` |
| each interactive fleet account | one and a half times its ten-level ladder ($390,000 a side) | half | `HEALTH_SC_USD` |
| the in-tree leaf maker | $1M | half | `HEALTH_LEAF_MAKERS` |
| the agents' leaf maker (`leaf-maker-agents`, the volume takers' in-tree counterparty) | $1M | half | `HEALTH_LEAF_MAKERS` |
| the BTC leaf maker (its asset side; ours, at the plan) | $34,000 | half | `HEALTH_LEAF_MAKERS` |

A consumer of the targets file is a node wallet (`kind: wallet`), paid at an
address it draws itself, or an Arca operator (`kind: arca`), paid at the
addresses in its `address_file`, one coin each, so that the first round after
a payment need not spend all of it (the operator splits its change into shares
of its pool as well). An operator is counted as what its wallet holds, final or
not (`holdings` in its `/v1/chain`), or, from an operator that does not report
it, as its info's `fundable` (its final coins, less what it owes) plus what
reached its addresses in the last hour and is not final yet. A payment still in
the mempool counts as held too, and so does what the operator's batches hand
back within the hour: the lowest nodes every leaf of which its holder released,
which the operator unrolls toward and reclaims (`reclaimable` in its `/v1/chain`
`pool`). Its
target covers at least `cover_hours` (6 by default) of what its pool drains an
hour net of what reclaims and sweeps bring back (`net_drawn_last_hour`): an
operator whose rounds draw faster than its batches come back is refilled to
that many hours of it. Each run prints, per asset, what the operator's batches
hold until a reclaim or their expiry, what of it is released and comes back
within the hour, and what the last hour drew and brought back. When coins an hour old or more wait at the
address and `fundable` is less than they hold, the operator's finality has
stalled: the pass pays nothing more and logs `OPERATOR FINALITY STALLED`.

An operator also keeps a float: what its wallet can spend on the chain of each
asset it serves, for holders moving coins out of the Ark (a move out pays the
whole coin given up, so a stake moves a whole faucet coin). Its floor per asset,
in whole units, is `float_floor` in the targets file: five of the faucet's coins
of each faucet asset (250,000 tSEQ, 2,500,000 USDX, 50 EURX, GOLD, SILVR and
OILX), and 10 of USDC.e and EURC.e. Each pass logs, per asset, what the wallet
can spend against its floor and what more is fronted in refreshes, and a line
starting `ARCA FLOAT LOW` for an asset under it: a stake or a withdrawal of it
then waits until reclaims or a refill bring the wallet back above it. By hand:

```sh
python3 -I makers/maker_funds.py arca-float --targets makers/liquidity-targets.json --assets /root/lq1/assets-leaf.txt
```
While the operator's `/v1/chain` says its finality waits on the Bitcoin anchor
(`waiting_on` `anchor`: Bitcoin runs competing chains above the height the
chain anchors to, and nothing new is buried until it settles), the pass pays it
nothing and logs `PAUSED`: a pause, not a fault, which the operator's final
coins carry. A consumer
may carry its own `floor`. The interactive fleet's accounts are listed in
`/root/lq1/sc-accounts.json`, written when they are made. A leaf maker is paid at
its on-chain address, where it boards what arrives; what it quotes is taken as
what it holds, plus what waits at the address.

Each pass logs `MEMORY THROTTLED <unit>` when the kernel has throttled one of
the services the books depend on (Ocean, arcad, the leaf makers, the volume
takers) for memory since the last pass: its cgroup's `memory.events` `high`
count rose, which means it is over its `MemoryHigh` and slowed until its calls
hang.

Each pass first loads every service wallet the targets file lists
(`service_wallets`, node by node) that a node restart dropped, with
`load_on_startup`, and names any other wallet on a node's disk that is not
loaded, leaving it alone (a wallet must never be loaded on two nodes at once). A
consumer whose wallet does not exist yet (made later by its own setup) is
skipped. All the consumers of the targets file are funded in one run: one
transaction per source and asset for all of them together.

Funds come from two wallets only: `treasury2026` on node000, and `maker-bridged`
on the dexnode for USDC.e and EURC.e, which the bridge mints there as deposits
arrive. `makers/maker_funds.py` refuses any other source by name. It sends one
transaction an asset, the fee paid in that asset, or, where a node takes no fee
in it, in an asset the node does take, saying which.

treasury2026 is never short of a faucet asset for long. When it holds less than
half its floor of USDX, EURX, GOLD, SILVR or OILX, or less than a refill needs,
`maker_funds.py` mints more: it reissues the asset with its reissuance token in
wallet `recovered` on node000, which holds the issuance records the node needs
for that, and delivers what it minted to treasury2026, then waits until the
delivery is in a block. That is the one mint route, and it can be run by hand:

```sh
python3 -I makers/maker_funds.py mint --asset EURX --units 1000000 --assets /root/lq1/assets-leaf.txt
```

tSEQ, the Sequence token, has a fixed supply and is never minted; USDC.e and
EURC.e are minted only by their bridge, against deposits, and an asset of theirs
the sources are short of is logged `AWAITING SUPPLY` and skipped.

tSEQ is paid within a budget (`budgets` in the targets file), in whole tokens
rather than dollars: a dollar target grows in tokens as the price falls, and a
pre-mined treasury cannot follow it. The consumers together may hold at most a
quarter of the supply of 400,000,000, including the 10,000,000 treasury2026
keeps for itself (the faucet's refills, delegations to stake, Emissio's
rewards); it pays only what it holds above that. Each consumer's tSEQ target is
at most its allocation: the Arca operator 40,000,000; the interactive fleet's
accounts 15,000,000 together, shared by what each asks for; the tSEQ Lightning
channel `lq3_3_channels.sh` opens 10,000,000 of capacity; the covenant seeder
6,500,000; each leaf maker and service wallet its own line. A consumer with no
allocation is paid no tSEQ, and a budget whose allocations and reserve pass its
share stops every tSEQ payment and is logged `OVER BUDGET`. The table:

```sh
python3 -I makers/maker_funds.py budget --targets makers/liquidity-targets.json
``` Every mint is
a line of `/root/lq1/mints.jsonl`. Node credentials come from each node's
`elements.conf`. Every run's lines go to
`/root/seqob-test/run/liquidity-health.log`, rotated with the makers' logs.

The BTC desk (`leaf-maker-btc.service`) gives BTC from what its own testnet4
Lightning node can send and buys BTC up to 90% of what that node can be paid;
every pair quotes from the same balance. Each pass logs its room against its
ladder (`makers/btc_desk_room.py`), `BTC desk SHORT` when either way falls short;
the room comes from a channel opened by the owner script, funded from the
testnet4 service wallet.

A consumer of `kind: bitcoin-ark` is an `arca` wallet's Bitcoin side (Bark's
wallet for the Bitcoin ark): each pass boards the coins confirmed in its
on-chain wallet into the ark, and when it holds less than half its target, ark
and on-chain together, pays its on-chain address from the testnet4 service
wallet it names, at most `max_sats` a pass and `max_sats_day` (its target
when unset) in any 24 hours (`maker_funds.py bark-refill`). The refill does not
take the wallet's word alone: the coins the service wallet paid to the wallet's
addresses and the wallet has not spent are read from the node's UTXO set and
count as held, and a wallet that reads less on chain than those coins, or whose
Bark logs a sync error, is not following the chain. It is paid nothing, and the
pass logs `CANNOT SYNC` until it follows the chain again; a cap reached is
logged `DAILY CAP`. `makers/bark_refill_test.py` drives these cases against a
regtest Bitcoin Core.
It pays the going rate of the live testnet4 mempool, never less than 30 sat/vB:
the most of the rate that makes the next block of the node's mempool and the
public mempool's going rate (mempool.space: its fastest rate, or the median rate
of its next projected block when higher), capped at 500, the way the Bitcoin
ark's fee proxy reads it (see "Fees from the live mempool" under "The Bitcoin
ark"). testnet4 often mines empty blocks while its public mempool queues at
tens of sat/vB, so a payment at the node's estimate alone can wait for hours. The
payment spends confirmed coins only, so it can always be bumped, and its address
is labelled in the service wallet (`bark-refill <name>`); while a payment to a
labelled address is unconfirmed, a pass pays nothing more and bumps it (RBF) to
the going rate when that rate has risen past it.

BTC is the one asset no script can mint. The BTC sides of the books are what
the BTC desk's and the pure-Lightning fleet's Lightning channels hold, and what
the order crosser and the cross-chain makers hold on testnet4; they are sized
from the testnet4 coins the service wallets hold.

## The DEX health probe

`bin/dex-health-probe.sh` checks, every five minutes (`seq-health-probe.timer`),
that the DEX's ports listen, that node000 answers, that the DEX wallet daemon
(Ocean, on :19500) answers a status read within ten seconds (a daemon that
accepts connections but answers none passes a port check), that node000 and the dexnode
hold their wallets (node000 the `sbtc-bridge` one among them), that the relay on
:9955 lists at least 20 markets, and that every unit that runs the DEX is active:
`seqobd`, `leaf-maker`, `leaf-maker-btc`, `leaf-maker-agents`, `seqob-xmakers`,
`seqob-conf-maker`, `seqob-samechain-fleet`, `seqob-pureln-fleet`, `lsp-b5b1`,
`seqob-ln-asset` and `seqob-ln-asset-b`. It also reads arcad's metrics on
`127.0.0.1:3536` and fails when the Arca watcher's last pass ended more than 15
minutes ago (`arca_watcher_last_pass_age_seconds`, `ARCA_WATCHER_MAX`): the
watcher answers a coin's checkpoint published early, within the coin's exit
delay, and a stuck one leaves a trade that can be undone. An arcad that does not
publish that age passes the check, saying so. It reads each node through its
data directory, so it holds no credential. Each check is one line in the journal; the
last line is the verdict, and a failure names every check that failed and what it
read:

    systemctl status seq-health-probe        # the verdict of the last run
    journalctl -u seq-health-probe -n 20     # its board

It exits 1 when a check fails, so the unit shows as failed until the cause is
fixed. Install or update it from this checkout:

    install -m 644 systemd/seq-health-probe.service systemd/seq-health-probe.timer /etc/systemd/system/
    systemctl daemon-reload && systemctl enable --now seq-health-probe.timer

## The shared Bitcoin endpoint and the Bitcoin node's peers

A fresh testnet node checks its anchors against the shared Bitcoin testnet4
endpoint, `seq-rpc-proxy.service` on port 48400: the Sequentia repository's
`contrib/sequentia/testnet-rpc-cache-proxy.py`, in front of the box's Bitcoin
node. The drop-in `systemd/seq-rpc-proxy.service.d/own-checkout.conf` runs it
from a checkout of its own, `/root/sequentia/rpc-proxy` (a sparse checkout of
`contrib/sequentia` only), so a change to the proxy goes live without moving
the nodes' run checkout. The proxy keeps, in memory and for a day, the time
each address last called it, up to a fixed number of addresses, and answers
`GET /last-seen?addr=<address>` to the box itself only, with the time its
record began and the last time it was full and left a new caller out.

The box's Bitcoin node (testnet4) takes peers on 48333/tcp, open in ufw.
`btc-peers.timer` writes its peer list every minute to `/var/lib/btc-peers/peers.json`
(`bin/btc-peers.py`): the node's height and, for each peer, its connection
id, address, user agent, direction, sync heights, services and connection
time, with the connections of the list before it. The service runs as the `btc-peers` user, reads the
node's configuration as a systemd credential, and speaks JSON-RPC itself; the
file is mode 0640 in a directory of mode 0750, group `btc-peers`, of which the
`emissio` user is a member. So Emissio reads the peer list without any Bitcoin
node credential, and no other user reads it.

Emissio's task for validating anchors with your own Bitcoin node reads both:
the tester's Bitcoin node among the peers, announcing the account code, synced
and on one connection for ten minutes, and no recent call to the shared
endpoint from the same address. It is told where both are by
`systemd/emissio.service.d/own-bitcoin.conf`.

Install or update both from this checkout and the proxy's (the paste command
for the owner does all of it, and checks it):

    git clone --filter=blob:none --sparse https://github.com/ConcatenaLabs/Sequentia /root/sequentia/rpc-proxy
    git -C /root/sequentia/rpc-proxy sparse-checkout set contrib/sequentia
    getent group btc-peers || groupadd --system btc-peers
    getent passwd btc-peers || useradd --system --gid btc-peers --no-create-home --home-dir /nonexistent --shell /usr/sbin/nologin btc-peers
    usermod -aG btc-peers emissio
    install -D -m 755 bin/btc-peers.py /usr/local/lib/btc-peers/btc-peers.py
    install -m 644 systemd/btc-peers.service systemd/btc-peers.timer /etc/systemd/system/
    install -D -m 644 systemd/seq-rpc-proxy.service.d/own-checkout.conf /etc/systemd/system/seq-rpc-proxy.service.d/own-checkout.conf
    install -m 644 systemd/emissio.service.d/own-bitcoin.conf /etc/systemd/system/emissio.service.d/own-bitcoin.conf
    systemctl daemon-reload && systemctl enable --now btc-peers.timer && systemctl restart seq-rpc-proxy emissio
    ufw allow 48333/tcp

## The box's load history

`bin/load-record.py` writes one line every five minutes (`box-load-record.timer`)
to `/var/log/box-load/load.jsonl`: the load average, the kernel's CPU, I/O and
memory pressure, how the CPU time since the previous line divided (user, system,
I/O wait, steal, idle), the processes started a second, the memory available and
the swap used, and every systemd unit that used at least half a percent of one
core since the previous line, with its CPU, memory and process count. A unit's
CPU is read from its own cgroup, so the CPU of the short-lived programs it starts
(a `curl`, a `python3`, a node CLI call) counts as that unit's. Processes started
outside any unit, such as the committee nodes started by a script from a login,
count under their session's `session-<n>.scope`. The record grows about half a
megabyte a day; `logrotate/box-load` keeps eight weeks.

    python3 -I /usr/local/lib/box-load/load-record.py --report 24             # the last day, an hour a line
    python3 -I /usr/local/lib/box-load/load-record.py --report 6 --units 10   # with each hour's ten busiest units

The report's `busy` column is the cores in use, `cpu psi` the share of the time some
task waited for a CPU (what the volume takers' ramp reads), and `load1` the load
average the trade checks gate on (75% of the cores). The box's sysstat keeps the
system-wide figures beside it, every ten minutes for a week (`sar -q` the load and
run queue, `sar -u` the CPU, `sar -r` and `sar -S` memory and swap), with its
collection switched on (`ENABLED="true"` in `/etc/default/sysstat`). Install or
update the record from this checkout:

    install -D -m 755 bin/load-record.py /usr/local/lib/box-load/load-record.py
    install -m 644 systemd/box-load-record.service systemd/box-load-record.timer /etc/systemd/system/
    install -m 644 logrotate/box-load /etc/logrotate.d/box-load
    systemctl daemon-reload && systemctl enable --now box-load-record.timer

## The SeqLN nodes' channel options

Each SeqLN node offers the channel types its peers can use with it. The options
are lines in the node's own config file, never on a unit's command line, and
`lightningd` refuses an option its binary does not know, so they are written
only once the node runs a SeqLN build that has them, and removed before it goes
back to one that does not.

| Node | Options | Why |
|---|---|---|
| The node the LSP's `SUBAS_LP_RPC` names | `taproot-covenant-channels`, `point-locks`, `credit-channels`, `plugin=/root/sequentia/seqln/contrib/credit-seq/credit.py` | It opens the inbound channels toward hosted users, so it provides their credit: its `creditinvoice` makes an invoice whose payment it owes the user, while the user's device is away. |
| Every other node on Sequentia that holds its own key, `arca-ln` among them | `taproot-covenant-channels`, `point-locks` | It hosts no user: the covenant channel type and point locks with every peer that offers them, and no credit. |
| The hosted nodes on Sequentia (the LSP's `PROV_DIR`) | `taproot-covenant-channels`, `credit-channels` | Each is keyless: its user's device signs. `lightningd` withdraws each option the device cannot sign, so a user's node offers the covenant type once the device can sign it and holds credit once the device can hold notes. |
| `btc-maker`, `btc-taker`, the hosted nodes on Bitcoin | none | On Bitcoin the options offer nothing: its scripts have no introspection opcodes. |

The options change only channels opened after them; every channel keeps the
type it was opened with. A point-locked HTLC rides only on a covenant channel:
SeqLN's `pay` locks a payment to a point only over its own covenant channels
and pays by the payment hash wherever a channel cannot carry one, so a node
takes `point-locks` beside channels of an older type. A SeqLN build whose
`plugins/libplugin-pay.c` has no `payment_point_lock_channels` does not: its
`pay` sends a point-locked HTLC over an older channel between two nodes that
both take point locks, the first hop refuses it
(`WIRE_REQUIRED_CHANNEL_FEATURE_MISSING`) and the payment fails, so with such
a build `point-locks` goes only on a node whose channels are all covenant
channels. Hosted nodes take no point locks: no device signer takes them. The
LSP writes a new hosted node's config
without these options, so a node it provisions offers them only once they are
added to that config.

## Bridge state off the box

```sh
mkdir -p ~/.config/systemd/user
cp backup/pull-bridge-state.service backup/pull-bridge-state.timer ~/.config/systemd/user/
systemctl --user daemon-reload && systemctl --user enable --now pull-bridge-state.timer
backup/pull-bridge-state.sh                  # the first copy now
```

Run on an operator's machine that can `ssh` to the box (`BRIDGE_STATE_HOST`,
default `seq`). Twice a day it copies the Compages daemon's and watcher's state
and the SBTC peg service's state into `~/.local/share/sequentia/bridge-state`,
dated and mode 600, sixty deep. The state records every deposit, redemption and
peg; the keys are backed up separately.

## The faucet's claims ledger off the box

```sh
mkdir -p ~/.config/systemd/user
cp backup/pull-faucet-ledger.service backup/pull-faucet-ledger.timer ~/.config/systemd/user/
systemctl --user daemon-reload && systemctl --user enable --now pull-faucet-ledger.timer
backup/pull-faucet-ledger.sh                 # the first copy now
```

The faucet pays each asset once per wallet by its claims ledger,
`/root/sequentia/faucet-state/claims.jsonl` (sequentia-faucet, "Once per
wallet"). Run on an operator's machine that can `ssh` to the box
(`FAUCET_LEDGER_HOST`, default `seq`), every six hours this copies it into
`~/.local/share/sequentia/faucet-ledger`, dated and mode 600, sixty deep. To
restore it, stop the faucet, put the newest copy back at that path, and start
the faucet again. The tooling token beside it (`exempt.token`) is never copied:
it is a secret, and a lost one is replaced by making a new one on the box and
copying it to the operators' machines again.

## The bridge units

```sh
install -m 644 systemd/compagesd.service systemd/compages-watch.service systemd/sbtc-bridge.service /etc/systemd/system/
systemctl daemon-reload
```

`compages-reserves.timer` runs the Compages reserve snapshot tool every ten
minutes. A run does nothing until the next snapshot height is due and deep
enough, then writes one signed snapshot into the directory the daemon serves
as `/api/por/history`. The attestation key sits beside the tool's config
(mode 600), with its backup off the box.

```sh
install -m 644 systemd/compages-reserves.service systemd/compages-reserves.timer /etc/systemd/system/
systemctl daemon-reload && systemctl enable --now compages-reserves.timer
```

## The Arca operator

An Arca operator runs on the box, reached at `https://sequentiatestnet.com/arca/`
(every call under `/v1/`; no page links to it). Arca's own documentation is in
its repository, `ConcatenaLabs/arca`: `server/README.md` for the server,
`bark-cli/README.md` for the command-line wallet.

| What | Where |
|---|---|
| The checkout and its build | `/opt/arca`, at the commit the binaries in `/opt/arca/target/release` are built from (`BUILT_FROM` beside them); a new revision is built in a clone of its own, `/opt/arca-head`, and its three binaries installed there |
| `arca-signer.service` | Holds the operator key (`/etc/arca/operator.key`) and signs on `/run/arca/signer.sock`; its append-only record is `/var/lib/arca/signer.record`. It reads the freezes of supervised assets (USDC.e, EURC.e) from a node of its own, the explorer node (`seq-explorer-node`, RPC 18401), not the server's, so that a fault in either node alone cannot let a frozen VTXO move; its login to that node, as `user:password`, is `/etc/arca/signer-node.auth` |
| `arcad.service` | The server, its rounds and its watcher, on `127.0.0.1:3535`; metrics on `127.0.0.1:3536`; configuration `/etc/arca/arcad.toml` |
| `arca-watchtower.service` | The operator's watchtower (`arca watchtower serve`), on `127.0.0.1:3537`, reached at `https://sequentiatestnet.com/watchtower/` and listed in `arcad.toml`'s `[watcher] watchtowers`, so wallets that name none deposit their coins with it; its wallet (and the fee coins it may pay with) in `/var/lib/arca-watchtower`. It runs the `arca` binary of `/opt/arca/target/release`, so a move to a new revision restarts it too |
| `arca-watchtower-peer.service` | The watchtower this box runs for the users of the operator at `arca.albertodeluigi.com`, on `127.0.0.1:3538`, reached at `https://sequentiatestnet.com/watchtower-peer/`; its wallet in `/var/lib/arca-watchtower-peer`, made against that operator, whose `info` names it to its users |
| `arca-watchtower-for-b.service` | The same for operator B's users (the box's stand-in second operator), on `127.0.0.1:3539`, reached at `https://sequentiatestnet.com/watchtower-for-b/`, named in B's `info`; its wallet in `/var/lib/arca-watchtower-for-b` |
| `arca-btc-watchtower.service` | The watchtower for Bitcoin ark coins (`arca btc-watchtower serve`), on `127.0.0.1:3541`, reached at `https://sequentiatestnet.com/btc-watchtower/`; it takes deposits for any Bitcoin ark's coins and reads testnet4 through `bitcoin-ark-feeproxy` as `arktower`, a login of its own that the node limits to the calls a tower makes (`rpcwhitelist` in `bitcoin-ark/bitcoin.conf`), the password in `/etc/arca/btc-watchtower.env` (mode 640, group `arca`); its phrase and the BTC it pays fees with in `/var/lib/arca-btc-watchtower/btc-watchtower`. It runs the `arca` binary of `/opt/arca/target/release` |
| `arca-watchtower-second.service` | The second watchtower for this operator's users (`systemd/arca-watchtower-second.service`), on `127.0.0.1:3540`, reached at `https://sequentiatestnet.com/watchtower-b/`, which every wallet names by default beside `/watchtower`, and listed in `arcad.toml`'s `[watcher] watchtowers` beside the box's own and `https://arca.albertodeluigi.com/watchtower`. Its wallet, its deposits and its login to the dexnode (`node_password`, mode 600) are in `/var/lib/arca-watchtower-second`. It depends on nothing of operator B's. The route falls back to `127.0.0.1:23537`, where operator B's bundle can run the same watchtower (`arca-b-watchtower.service`). Only one of the two runs at a time, on one copy of the wallet: the one whose copy is not the live one is held stopped by a drop-in in its `.service.d` directory, which refuses every start of it; the scripts that move the wallet between them write it before a unit stops and take it away only once that unit's copy is the live one |
| Its node | The dexnode (`seq-dexnode`, RPC 18300), which runs with `-txindex` and `-validateanchor`, and with `flushwallet=0` in `/root/seq-testnet/dexnode/elements.conf`: its wallets are Berkeley DB files, the submarine makers' `xmm` over 700 MB, and the node's periodic wallet flush rewrites a whole file after every change to it, which saturates the disk the operator's database shares. Each write is still checkpointed when it is made; the files are made whole once, at shutdown |
| Its database | PostgreSQL 16, cluster `16/main`, database `arca`, reached over the Unix socket as the `arca` role |
| Its secrets | `/etc/arca/operator.key`, `/etc/arca/wallet.mnemonic`, `/etc/arca/arcad.toml` (which holds the node's RPC password) and `/etc/arca/signer-node.auth` (the signer's login to its own node), each mode 600, owned by the `arca` user |

Every `arca` command line on the box is that one build,
`/opt/arca/target/release/arca`, so a move to a new revision carries all of
them: the watchtowers, Emissio's wallet, the faucet's
wallet (both its sides, `FAUCET_LEAF_ARCA` and `FAUCET_BTC_ARCA`), the Bitcoin
ark refills of the health pass (`arca` in the targets file), and Compages' leaf
wallet (`leafWallet.arca`). A path that used to hold a build of its own
(`/root/sequentia/arca-cli`, `arca-cli-payouts`, `compages-leaf-deploy`) is a
link to it, the old binary kept beside it as `arca.<revision>`. The ones that
call it afresh each time follow a move at once; the servers among them (the
watchtowers) are restarted by the move. An operator switch that refuses older
clients lists every `arca` binary and running `arca` process on the box first.

Both services run as the `arca` system user, read-only outside
`/var/lib/arca` and `/run/arca`. `arcad` is stopped with SIGINT, which is what
lets it stop its tasks. The two log to the journal (`journalctl -u arcad`),
which bounds its own size, so neither can fill the disk. `systemctl reload
arcad` sends it SIGHUP, on which it reads the assets it serves from its
configuration again (an asset added, a rate source changed) without a restart.

A move to a new revision follows Arca's `server/README.md` ("Moving to a new
revision"): the new revision built beside the running one, then `arcad`
stopped, then the signer, the database dumped and the signer's record and the
files beside it copied, the binaries and the configuration installed, the
signer started on its record and `arcad` after it, which moves the database
to the new schema at its start. The schema only moves forward: going back
means the dump, and the server then forgets whatever it did after the dump,
while the signer's record, which is never rolled back, keeps it.

The signer co-signs a move of a supervised asset's VTXO (a `landing-1`
leaf) only after asking its own node whether that VTXO's holder is frozen.
Started without a node it signs none of them, and every transfer, swap or
refresh of USDC.e and EURC.e in the tree fails with `frozen: this signer
reads freezes from no node`. Its login to the node is a file, so that no
password reaches its command line; write it before the first start, from the
explorer node's `rpcuser` and `rpcpassword`:

```sh
install -m 600 -o arca -g arca /dev/null /etc/arca/signer-node.auth
sed -n 's/^rpcuser=//p; s/^rpcpassword=//p' /root/sequentia/explorer-node/elements.conf | paste -sd: | tr -d '\n' > /etc/arca/signer-node.auth
```

The signer starts only on its record, which it never makes by itself: a
record that is lost is never silently replaced by an empty one. A new
operator key gets one record, once, before the signer's first start:

```sh
. /etc/arca/signer.env && runuser -u arca -- /opt/arca/target/release/arca-signer --key-file /etc/arca/operator.key \
    --genesis "$ARCA_GENESIS" --record /var/lib/arca/signer.record --create-record
install -m 644 systemd/arca-signer.service systemd/arcad.service /etc/systemd/system/
systemctl daemon-reload && systemctl enable --now arca-signer.service arcad.service
```

The route is `handle_path /arca/*` in `caddy/Caddyfile`. It carries plain
requests only: `arcad` serves no WebSocket, because an Arca wallet polls its
mailbox and every status it waits on (the server interface in Arca's
specification), so there is no long-lived connection to keep alive. Caddy
closes a pooled connection to `arcad` after 30 idle seconds, so it never sends
a request down a connection `arcad` has dropped. Caddy is the one proxy
`arcad` trusts (`[limits] trusted_proxies`, loopback), so each request counts
against the address that reached Caddy, and the `[limits]` rates in
`/etc/arca/arcad.toml` (one operator nonce and one witness of the signer's
record a second for each address, bursts of ten) are shared by every wallet
behind one address, a wallet run on the box itself included.

### Its Lightning legs

Payments between a leaf and Lightning go through the operator's own SeqLN
node, `arca-ln.service`, which holds one channel in each asset the operator
serves over Lightning, to the box's `ln-asset` node, half of each channel's
coins on each side so payments go both ways. It is the operator's alone:
the makers' nodes run as root under `/root`, which `arcad`'s unit cannot
reach and which would be full control of the makers' coins, and their
channels move with the makers' trades, while `arcad` reads what it can send
and receive, and its cap on received payments, from its node's channels.
One node serves every asset: SeqLN's channels and holds are each in one
asset, and `arcad` names the asset on every hold and payment.

| What | Where |
|---|---|
| The node | `arca-ln.service`, as the `arca` user; `/var/lib/arca-ln`, its JSON-RPC socket `/var/lib/arca-ln/sequentia-testnet/lightning-rpc`, peers on `0.0.0.0:19850`, reached at `sequentiatestnet.com:19850`: other operators' SeqLN gateways open their channels to it |
| Its binaries | `/opt/arca-ln/<commit>`, copied from the box's SeqLN checkout with SeqLN's hold-invoice plugin (`contrib/holdinvoice-seq`), which receiving needs; `/opt/arca-ln/current` names the one in use |
| Its configuration | `/var/lib/arca-ln/config`, mode 600: it holds the dexnode's RPC password, as `/etc/arca/arcad.toml` does, and its channel option (see "The SeqLN nodes' channel options") |
| `arcad`'s side | each `[[assets]]` entry's `[assets.lightning] rpc` names the socket; `[lightning]` sets the send timeout (nine days: another operator's invoice into its tree locks a payment about 5,790 blocks; a swap of BTC for an asset needs four) and the receive cap |

The Bitcoin side is the Bitcoin ark's own gateway (`bitcoin-ark-cln`, below):
`[lightning.bitcoin]` names its socket and the ark, and `arcad` only reads
the node's state. The gateway's socket is open to its group
(`rpc-file-mode=0660` in `bitcoin-ark/cln.config`, and its unit opens the
network directory that holds the socket, which Core Lightning makes mode 0700,
to the group as well), and
`systemd/arcad.service.d/bitcoin-ark.conf` puts `arcad` in that group; it is
installed only where the ark runs, since the group exists only there.

```sh
install -m 644 systemd/arca-ln.service /etc/systemd/system/
install -d /etc/systemd/system/arcad.service.d
install -m 644 systemd/arcad.service.d/bitcoin-ark.conf /etc/systemd/system/arcad.service.d/
systemctl daemon-reload && systemctl enable --now arca-ln.service
journalctl -u arca-ln                        # its log
```

An asset added to `[[assets]]` takes `systemctl reload arcad`; a change to
`[lightning]` or `[lightning.bitcoin]` takes a restart.

### When the signer stops

Every head of the signer's record that `arcad` hands out, an entry and its
running hash, is signed with the operator key, and every wallet command that
reaches the server hands the heads the wallet holds back to the signer. A
head the signer signed that its record does not hold proves the record was
rolled back or replaced. The signer then writes that proof beside its record,
in `/var/lib/arca/signer.record.stopped`, logs `arca-signer: STOPPED: …`
(`journalctl -u arca-signer`), and from then on, across restarts, co-signs no
transfer and no forfeit, so no round completes, and signs no head; it still
signs the operator's own claims and sweeps. `arcad` keeps running, serves
`/v1/info` without `signer_record`, and tells every wallet that witnesses the record that the signer is stopped. Each
wallet then takes on the chain every coin that a transfer recorded after the
last entry it agrees with made, and asks this operator nothing more.

The stop ends this operator. Leave both services running until the
watcher's own transactions are final (`SELECT count(*) FROM nursery_tx WHERE
state = 'pending'` in the `arca` database reads 0), then stop them, and keep
the record and the proof where they are. Nothing on the box clears the proof
to carry on: `arca-signer --clear-stopped` removes it, printing it first, and
an operator carries on only under a new key with a new record, which every
wallet treats as a new operator.

### Keeping its database

The database holds what the chain does not, and must never lose a commit
(Arca's `server/README.md`, "Keeping the database"). On the box:

- `postgres/arca.conf`, installed as `/etc/postgresql/16/main/conf.d/arca.conf`,
  keeps `fsync`, `full_page_writes` and `synchronous_commit` on and names the
  WAL receiver as the synchronous standby: a commit returns only once the
  receiver has flushed it.
- `arca-pg-wal.service` is that receiver: `pg_receivewal --synchronous` on a
  replication slot, into `/var/backups/arca-pg/wal`. While it is down, commits
  wait for it rather than go unrecorded, and `arcad` waits with them.
- `arca-pg-basebackup.timer` takes a base backup every day into
  `/var/backups/arca-pg/base/<UTC time>`, keeps seven, and deletes the WAL
  older than the oldest kept.
- `backup/pull-arca-pg.timer`, a user timer on an operator's machine, copies
  `/var/backups/arca-pg` off the box every hour into
  `~/.local/share/sequentia/arca-pg`. The box's own copy holds every commit;
  the off-box copy is as recent as its last run, and is the operator's
  history (its rounds and their preimages, its transfers, its watcher's
  log) when the box is lost, not a way to start it again (below).

```sh
install -m 644 postgres/arca.conf /etc/postgresql/16/main/conf.d/arca.conf
install -d -o postgres -g postgres -m 700 /var/backups/arca-pg /var/backups/arca-pg/wal /var/backups/arca-pg/base
install -m 644 systemd/arca-pg-wal.service systemd/arca-pg-basebackup.service systemd/arca-pg-basebackup.timer /etc/systemd/system/
systemctl daemon-reload && systemctl restart postgresql
systemctl enable --now arca-pg-wal.service arca-pg-basebackup.timer
backup/arca-pg-basebackup.sh                 # the first base backup now
bin/arca-pg-restore-drill.sh                 # and prove it restores
```

`bin/arca-pg-restore-drill.sh` commits a random token into a database of its
own (`arca_drill`), restores the newest base backup and every WAL segment
after it into a scratch cluster on port 5499, waits for recovery to reach the
end of the WAL, and checks the token is there and that the restored copy
knows the same latest entry of the signer's record as the live database; it
prints the row count of every table of `arca` in the restored copy, then
deletes the scratch cluster. Its one write to the live server is that token,
committed through SQL into `arca_drill`; it only reads `arca` and the
backups, and makes and changes no file or directory outside its scratch
directory under `/var/tmp`. Each run against the live backups is kept, its
output in `/var/log/arca-pg-drill/<UTC time>.log`.

A restore is for one case: the database's own data directory lost or
damaged on this box, while `/var/backups/arca-pg` and the signer's record
`/var/lib/arca/signer.record` are intact. It is the drill's restore into the
cluster's own data directory: stop `arcad`, stop PostgreSQL, move
`/var/lib/postgresql/16/main` aside, extract the newest base backup into it
as `postgres`, add `recovery.signal` and a `restore_command` reading
`/var/backups/arca-pg/wal` (taking a segment's `.partial` copy when the whole
one is not there), and start PostgreSQL: it replays to the last commit and
opens, the state the record agrees with. Never stop the replay at an earlier
point, and never restore the signer's record: it is not backed up, and it
only grows.

A restore is not a way back to an earlier state, and not a way to bring the
operator back on another disk:

- A database older than its last commit beside the record as it is: `arcad`
  refuses to start on it once it lacks an entry of the record, or a round or
  board spend the chain shows, and names each one.
- A snapshot of the box's disk, the database and the record rolled back
  together: they agree with each other. `arcad` still refuses to start when
  the chain holds a round the snapshot lacks, naming it. Otherwise it starts,
  and the first wallet that was shown a later head stops the signer at its
  next command (above): the operator co-signs nothing again.
- The box's disk lost: the record is lost with it, and a new record for the
  same key is refused against a database that knows an entry of the old one,
  so no copy of the database, the off-box one included, starts this operator
  again. Every holder still takes its coins on the chain alone, from its own
  wallet's records.

## The Bitcoin ark

A Bitcoin ark runs on the box beside the Arca operator: Bark's server
(`captaind`, from Second's Bark), on testnet4, the Bitcoin network the
testnet anchors to. A wallet joins it with Bark's client:

```sh
bark create --testnet4 --ark https://sequentiatestnet.com \
    --bitcoind <a testnet4 Bitcoin Core 29 or later> --bitcoind-cookie <its cookie>
```

Its coins are testnet4 BTC, the same BTC the testnet's other wallets hold, so
a payment can cross from this ark's Lightning gateway to the SeqLN nodes and
back. No page links to it.

### What runs

| Unit | What | Where |
|---|---|---|
| `bitcoin-ark-bitcoind` | Bitcoin Core 31.1 on testnet4, with a transaction index, no wallet, outbound peers only (the box's own testnet4 node first) | `/opt/bitcoin-ark/core`, data `/var/lib/bitcoin-ark/bitcoind`, RPC `127.0.0.1:18342` by cookie, as `ark` for captaind and watchmand, and as `arktower` (limited to a tower's calls) for the Bitcoin ark watchtower |
| `bitcoin-ark-cln` | The Lightning gateway: Core Lightning 26.06.6 with Boltz's hold-invoice plugin v0.3.3 and its own gRPC interface | `/opt/bitcoin-ark/cln`, data `/var/lib/bitcoin-ark/cln`, peers on `0.0.0.0:19746`, reached at `sequentiatestnet.com:19746` by other operators' Bitcoin gateways, gRPC `19747` and hold gRPC `19748` on loopback |
| `bitcoin-ark-captaind` | Bark's server: rounds, in-ark payments, Lightning through the gateway | `/opt/bitcoin-ark/bin/captaind`, data `/var/lib/bitcoin-ark/captaind`, public gRPC `127.0.0.1:3545`, admin `3546`, integrations `3547` (loopback only) |
| `bitcoin-ark-watchmand` | Bark's watchman: answers exits, sweeps expired rounds back to the server's wallet | `/opt/bitcoin-ark/bin/watchmand`, data `/var/lib/bitcoin-ark/watchmand` |
| `bitcoin-ark-feeproxy` | The node's RPC with fee estimates from the live mempool, for `captaind`, `watchmand`, the Lightning gateway and Bark wallets (`bitcoin-ark/fee-proxy.py`) | `/opt/bitcoin-ark/bin/fee-proxy.py`, `127.0.0.1:18352` |

All five run as the `bark` system user. The configuration files are the ones
in `bitcoin-ark/`, with the box's paths and ports filled in:
`/etc/bitcoin-ark/bitcoin.conf`, `/var/lib/bitcoin-ark/cln/config`,
`/etc/bitcoin-ark/captaind.toml`, `/etc/bitcoin-ark/watchmand.toml`. The
Lightning node (through the fee proxy) and the fee proxy reach Bitcoin Core by
its cookie; captaind and
watchmand log in as `ark`, whose password is drawn on the box into
`/etc/bitcoin-ark/rpc.password` (mode 600) and written into their two
configurations (mode 640, the `bark` group), since they read their credentials
once and the cookie changes whenever the node starts. The Bitcoin ark
watchtower (`arca-btc-watchtower`) logs in as `arktower` instead, whose
password is `/etc/bitcoin-ark/tower-rpc.password` (mode 600) and whose salted
hash, in `/etc/bitcoin-ark/tower-rpcauth`, fills the template's
`@TOWER_RPCAUTH@`. The node lets that login make only the calls a tower makes
(`rpcwhitelist`), so a process running as `arca` cannot stop or blind the
node captaind and the watchman rely on; `rpcwhitelistdefault=0` keeps every
call for `ark` and the cookie. Without a tower login the block is left out. PostgreSQL is reached over
its Unix socket as `bark`. The server's key is the mnemonic in
`/var/lib/bitcoin-ark/captaind/mnemonic` (mode 600; the watchman holds a
copy); keep a copy of it off the box.

The database is `bark_captaind` in the box's PostgreSQL 16, owned by the role
`bark`. That role commits with `synchronous_commit = local`: the cluster's
synchronous standby is the Arca operator's WAL receiver, and the ark does not
wait on it.

`captaind` and `watchmand` log to the journal at `info` (`CAPTAIND_LOG` and
`WATCHMAND_LOG` in their units; unset, they log every trace event).
Bitcoin Core and the gateway write `/var/log/bitcoin-ark/bitcoind.log` and
`cln.log`, which `logrotate/bitcoin-ark` rotates daily or at 50 MB, seven
kept.

The route is the `@bitcoinark` block in `caddy/Caddyfile`. Bark speaks gRPC,
whose paths are the services' names, so the block matches Bark's two public
services (`/bark_server.ArkService/*` and `/mailbox_server.MailboxService/*`)
on the site's own address and proxies them over cleartext HTTP/2. The admin
and integration interfaces are never routed.

### Why these

- **Bark at a pinned upstream release.** `captaind`, `watchmand` and the
  client are Bark 0.7.1 (`server-0.7.1`, commit `8f5d8c4f`), built from that
  commit, so the Bitcoin side stays a Bark ark that any Bark wallet can join.
  `captaind` carries one patch, `bitcoin-ark/captaind-description-hash.patch`
  (arca's `contrib/operator-bundle/patches/`, drafted for upstream): a
  Lightning receive may ask for an invoice that commits to a description hash
  (BOLT11 `h`) instead of a memo, which a payment name's invoice needs:
  payers that check an LNURL-pay invoice's description hash (LUD-06 as first
  written) compare it with the SHA-256 of the metadata they were served. It only adds a request field; a request without it is served as
  before, and a wallet facing a server without it refuses the plain invoice it
  gets back. It is built in `/opt/bitcoin-ark/bark-server-dh` into
  `/opt/bitcoin-ark/target-server-dh`, and the binary built from the commit
  alone is kept as `/opt/bitcoin-ark/bin/captaind.release`, with its SHA-256
  beside it, to switch back to. The client carries one patch,
  `bitcoin-ark/bark-testnet4.patch`, offered upstream: Bark's library and
  server run on any Bitcoin network, but its client lists only mainnet,
  signet, Mutinynet and regtest, and it compares a BOLT11 invoice's network
  with the wallet's, which refuses every testnet4 invoice (the `tb` currency
  is shared with testnet3 and reads as testnet3). The patch adds `--testnet4`
  and compares currencies instead.
- **Emissio's client also repairs its chain after a reorg.** Bark's on-chain
  sync from a Bitcoin Core node stops for good when a testnet4 reorg orphans
  the wallet's newest checkpoints: every sync then fails with "introduced
  chain cannot connect with the original chain, try include height N", the
  on-chain balance reads 0 and a board is refused (ConcatenaLabs/arca#440).
  `bitcoin-ark/bark-reorg-repair.patch` is the repair arca carries in
  `bark/src/onchain/bdk.rs` (arca#442 and #453): it finds where the wallet's
  chain and the node's agree, rescans from there, and applies the result at
  once. Emissio's wallet runs the client with both patches, built at
  `/opt/bitcoin-ark-reorgfix/bin/bark` and named by `ARCA_BARK_EXEC` in its
  unit; the ark's other clients keep the one above.
- **Boltz's hold plugin with one line.** The gateway's hold-invoice plugin is
  hold v0.3.3, the release Bark tests with, plus `bitcoin-ark/hold-testnet4.patch`:
  hold maps Core Lightning's network name to an invoice currency and knows no
  `testnet4`, so it disables itself there without a word in the journal; the patch
  maps `testnet4` to the testnet currency, which is what its `lntb` invoices are.
- **Bitcoin Core 31.** Bark's server refuses an older node: it reads the
  chunk fee rates `getmempoolentry` gained in 31, and it needs a transaction
  index. A leaf's exit transactions pay no fee themselves and carry a
  zero-value anchor that a child spends to pay for both, relayed as a
  package; Bitcoin Core relays and mines such anchors from version 29, and
  refuses them before (`dust`). The box's own testnet4 node is older and
  serves the SeqLN nodes, so the ark has a node of its own, with outbound
  peers of its own, and a wallet's chain source must be Bitcoin Core 29 or
  later too (Bark's client checks).
- **Upstream Core Lightning for the gateway.** Bark's server drives its
  gateway through Core Lightning's gRPC plugin and Boltz's hold-invoice
  plugin, the pair Bark's own tests run with (Core Lightning 26.06.6, hold
  v0.3.3). Bark's Lightning tests pass against SeqLN as well, built with its
  gRPC plugin; but the box's SeqLN nodes are built without it and carry the
  makers' channels, and a gateway of its own keeps the ark out of every SeqLN
  cutover.
- **Fees from the live mempool.** testnet4 often mines empty blocks while its
  public mempool queues at tens of sat/vB. Bitcoin Core's `estimatesmartfee`,
  read from those blocks, then says a sat or two, or nothing, and Bark prices
  every round, offboard, board and exit child from it as given, taking its
  configured fallback only when there is no estimate at all: a round paid
  that way waits for hours. So `captaind`, `watchmand`, the Lightning gateway
  and Bark wallets reach the node through `bitcoin-ark-feeproxy`, which passes every call through
  unchanged, each with its caller's cookie, except that every
  `estimatesmartfee` answer, whatever its target, is the going rate: the most
  of 30 sat/vB, the rate that makes the next block of the node's mempool, and
  the public mempool's rate (mempool.space: its fastest, or the median of its
  next projected block), capped at 500 (Bark caps at its own `max_fee_rate`,
  100). A mempool counts only when it holds more than a block; below that,
  everything in it makes the next block at any rate. It reads the going rate
  every 30 seconds and logs each change to the journal. Bark's fallbacks are
  30 sat/vB too.
- **One rate for every target.** captaind reads three estimates (1, 3 and 6
  blocks), quotes an offboard at the 3-block rate and refuses one below the
  6-block rate. A 6-block rate above the 3-block one would refuse every
  offboard at the rate the server just quoted, so the proxy never gives two
  targets different rates. And it never passes on Core's own estimate:
  testnet4 sees handfuls of tiny transactions paying hundreds of thousands of
  sat/vB, and Core, which reads the rate from mined blocks, then estimates
  that for one target and nothing for the next. `bitcoin-ark/fee-proxy.test.py`
  runs the proxy against such a node and such a public mempool, and checks
  that captaind would accept an offboard at its own quote.
- **Fee rates for the gateway.** The ark's own node can go hours or days with
  no fee estimate. Core Lightning then refuses to open or close a channel
  ("Cannot estimate fees (yet)"), and refuses every channel a peer opens to it
  ("Cannot accept channel: feerates unknown"). So it reads the node through
  the fee proxy, which always answers. `bitcoin-ark/cln.config` also sets
  `force-feerates`, an option that exists on test networks only and is read
  at start: 30 sat/vB for the gateway's own on-chain transactions (opens,
  mutual closes, sweeps), and 2 sat/vB for the commitment transaction, whose
  rate the channel's peer signs too and whose anchor lifts it when needed.
  And it sets `ignore-fee-limits`: Core Lightning's floor for a peer's
  commitment rate is half its slowest estimate, which the proxy makes the
  going rate, and would refuse the usual 1 to 2 sat/vB.
- **A Lightning receive needs its wallet online.** Bark's server holds an
  incoming payment for three minutes (`receive_htlc_forward_timeout`) while
  the wallet claims it (`bark lightning claim`); unclaimed, the payment fails
  back to the payer.
- **The settings** (`bitcoin-ark/captaind.toml`): the limits a wallet meets
  are those of Second's public Bark server on Bitcoin mainnet
  (`ark.second.tech`), as its info call publishes them: leaves live 4,032
  blocks, the largest coin is 0.1 tBTC, and a board carries 50,000 sat at
  least and 0.1 tBTC at most. A wallet reads them from this server's info
  call too, so it meets here what a mainnet Bark server asks of it. Payments
  and moves on chain, which Second's info call does not cap, take up to
  1 tBTC, so a coin larger than the largest coin still moves on chain whole;
  Lightning amounts up to 0.01 tBTC. A round every 30 seconds (a round nobody
  joins makes no transaction); boards need two confirmations; Bark's own fee
  schedule, in satoshis. An exit waits 72 blocks at each step (Second's
  server waits 144), the watchman checking every minute: a Lightning receive
  into a Bark ark asks a final lock of twice that delay plus
  `htlc_expiry_delta`, and the send delta of 258 blocks, which other arks'
  payments and arcad's Lightning send timeout are sized for, routes that lock
  only at 72.

### A coin past its expiry

A leaf lives 4,032 blocks. The wallets renew each one before then: while they
are open, and through a renewal they hand the server ahead of time, which it
runs by itself shortly before the expiry. A leaf that expires anyway is swept
by the watchman back to the server's wallet with the rest of its round's
tree; on Bitcoin that sweep is how the server gets its capital back, so it
stays.

**This ark's policy: an expired leaf is taken back in a round when its holder
returns.** The holder's wallet asks for the leaf's refresh, and the server
puts it in a round as a new leaf, less the refresh fee, however long the
holder was away. It is a promise, not a rule in script: it holds for as long
as the server keeps its database and its operator keeps it. A holder who
wants to depend on no promise takes the leaf to the chain before it expires;
the wallets do that by themselves when the server stops renewing a leaf worth
its exit.

### Installing it

Four owner scripts do it, each safe to paste again: prepare (download, check
and build), install (users, database, configuration, units, the first sync,
funding from the box's testnet4 wallet, the gateway's channel to
`btc-taker`, the route), verify (two throwaway wallets: a board, an in-ark
payment, a refresh, a Lightning payment each way and a unilateral exit, then
everything sent back), and remove (every coin back to the box wallet, then
the units, the database and the data moved under `/var/backups`).
