# What each surface lets a person do

Every capability a person relies on, one line each, with the check that proves it on the live
testnet. The id is the line's id in the suite's output (`run.mjs`); a capability whose check is
not written yet says so, and why. "Contract" is the section of the default-mode contract,
[`sequentia-web-wallet/docs/DEFAULT_MODE.md`](https://github.com/ConcatenaLabs/sequentia-web-wallet/blob/main/docs/DEFAULT_MODE.md),
that the line holds a wallet to. A capability that a change removes on purpose leaves this page
in the same pull request as the change; one that disappears without that is a regression, and
the suite fails it.

How each surface is read:

- **Web wallet**: `sequentiatestnet.com/wallet/` in headless Chromium, desktop (1440 px) and
  phone (390 px), with a fresh wallet and with the funded test wallet.
- **SeqDEX**: `sequentiatestnet.com/dex/`, desktop and phone, with Ambra browser installed, first
  not connected, then connected.
- **Ambra browser**: the extension from a fresh clone of its default branch, its popup opened as
  a page, a fresh wallet and the funded test wallet imported.
- **Ambra mobile**: its source, from a fresh clone (no phone or emulator here). A source line says
  the capability is built, not that it runs; running it is a device check, by hand.

## Web wallet, default mode

| Id | A person can | Contract |
|---|---|---|
| WW-NODE-READS | pay an address from leaves, offboard or claim to it, and hold a supervised asset as one: the page's node route answers `validateaddress`, `getsupervisedassets` and `isassetfrozen` | Send |
| WW-BAL-FRESH | see a fresh wallet as one row, BTC at 0 | Names |
| WW-BAL-TOTAL | read one total in the reference currency | Balance |
| WW-BAL-REF | change the reference currency (Show values in) | Balance |
| WW-BAL-BTC-FIRST | see BTC first and every other asset as one row among equals, no "native" label | Names |
| WW-BAL-HIDE | hide an asset: it moves to "Hidden assets (n)", the total is unchanged | Balance |
| WW-BAL-FAUCET | ask the testnet faucet for an asset | Receive |
| WW-FAUCET-AT-ONCE | see a faucet payment under its asset as arriving the moment the faucet says it was sent, and as "Received" in History (SKIP when every asset button is one the wallet has received, or, without the faucet token, when the faucet has paid the suite's network that asset for ten wallets in the last day) | Receive, History |
| WW-RCV-ARRIVE | keep Receive open while a payment comes in and read "Payment arriving…", then "Received <amount> <TICKER>." on the same screen (SKIP as WW-FAUCET-AT-ONCE) | Receive |
| WW-BAL-RELOAD | reload and see the last figures at once: the total never 0, "Up to date." only once everything is read | Balance |
| WW-RCV-SIMPLE | open Receive and meet one card: the QR code, "Scan or share to get paid in BTC or any asset." and Copy, with More options; no code text, label, New code or switch in view | Receive |
| WW-RCV-NAME | have a payment name with nothing asked: the QR code holds `name@sequentiatestnet.com` alone, under 100 characters (SKIP when the name service returns HTTP 429 or the page says it is limiting new names from the suite's network: ten at once, then one every ten minutes) | Receive |
| WW-RCV-ARRIVE-QUIET | read nothing about a payment before one comes in | Receive |
| WW-RCV-MORE | open More options: the name and where to change it, "Request a specific amount", New code, Show full code, Confidential (SKIP as WW-RCV-NAME) | Receive |
| WW-RCV-CODE | show the full code, `bitcoin:<address>?ark=…&sequentia=…`, in text and in the QR code, and go back with Show name (SKIP as WW-RCV-NAME) | Receive |
| WW-RCV-SHORT | get a full code that scans: upper case, the request short (`SQR1…`) and under 300 characters, the whole code under 600 | Receive |
| WW-RCV-AMOUNT | request an amount of BTC: the QR code is the code naming it and carrying an invoice | Receive |
| WW-RCV-CONF | turn Confidential on: the QR code is the confidential address and the line says so; off, the name again (SKIP as WW-RCV-NAME) | Receive |
| WW-RCV-NO-HEX | meet no restricted-asset card, account id or other hex identifier on Receive unless asked for | Receive |
| WW-SET-NAME | find the payment name in Settings, with Copy, Change name and Remove name (SKIP as WW-RCV-NAME) | Receive |
| WW-BTC-EXIT-QUIET | meet no line about BTC leaving the ark while the ark answers; the page carries the rule that moves it to the address when the ark stops renewing it | BTC |
| WW-RCV-NO-INVOICE | not meet a BTC invoice card, or an empty framed box, while holding no BTC on the ark | BTC |
| WW-RCV-WORDS | read Receive without a word default mode never says | Never in default mode |
| WW-SND-RECIPIENT | paste a receive code, an address or an invoice into "Recipient" | Send |
| WW-SND-BALANCE | see the asset's one figure, "balance <amount>", beside it | Send |
| WW-SND-NO-INVOICE | not meet "Pay an invoice" while holding no BTC on the ark | BTC |
| WW-SND-PICKER-HELD | choose any held asset in Send's picker: BTC, then every asset held, with its balance | Asset pickers |
| WW-SND-FEE-LINE | pay a receive code without a network fee line that still waits for the amount typed | Send |
| WW-AMT-GROUPED | read amounts grouped as Balance groups them, in Send, the pickers and Trade | Names |
| WW-SND-WORDS | read Send without a forbidden word or a fee-rate field | Never in default mode |
| WW-TRD-FORM | trade with You pay and You receive, their amounts, and Review | Trade |
| WW-TRD-PAY-SEARCH | search the You pay picker | Asset pickers |
| WW-TRD-GET-SEARCH | search the You receive picker and find an asset by ticker | Asset pickers |
| WW-TRD-PASTE-ID | paste an asset id into a picker and find it | Asset pickers |
| WW-TRD-HELD-FIRST | see BTC, then what the wallet holds, before the rest | Asset pickers |
| WW-TRD-HIDDEN | not see a hidden asset in a picker's first rows, and find it by search | Asset pickers |
| WW-TRD-AMOUNTS | type what they pay or what they get, and see the other | Trade |
| WW-TRD-HELD-TRADABLE | pay from every asset the balance shows (never "You have no <T> to trade.") | Trade |
| WW-TRD-REFUSE | read a refusal in plain words | Trade |
| WW-TRD-FLIP | exchange You pay and You receive with ⇅, the amount typed going with its asset | Trade |
| WW-TRD-NO-FALSE-UPTO | type an amount the book can fill without being told "The book can fill up to …" | Trade |
| WW-TRD-KEEP-RELOAD | reload and find the open tab and the Trade pair and amount as they were | Trade |
| WW-TRD-WORDS | read Trade without a forbidden word | Never in default mode |
| WW-MKT-HEAD | read the pair, its last price and 24h change | Market |
| WW-MKT-CHART | read a chart with 1D, 1W, 1M and the chart library's notice | Market |
| WW-MKT-BOOK | read the best bid and ask and the depth bar, or that nobody trades | Market |
| WW-MKT-TRADES | read recent trades, or "No trades yet" | Market |
| WW-MKT-BTC-QUOTE | read BTC priced in a fiat stablecoin ("BTC / USDX") | Market |
| WW-HIS-OPEN | open History | History |
| WW-HIS-NO-RESCUE | not meet Bump fee, Replace or Speed up in History: a payment that waits two blocks is sped up by itself | History |
| WW-SEND-NOT-MADE-SAID | be told once, on Balance with OK, of a payment to an address that was never made ("nothing left your wallet"), and read it as "Not sent" in History (the wallet's record of it is placed in the page; nothing is sent) | Send, History |
| WW-SPEED-REFRESH-BUILT | have what waits on the chain sped up by the page itself, in words default mode may say, and received coins refreshed by itself with a library that takes a waiting refresh back (arca#492) | History |
| WW-APP-WORDS | use every tab without meeting a forbidden word | Never in default mode |
| WW-MORE-WORDS | use Mix, Issuance, Stake, Sign, Help and Settings without a forbidden word, a hidden product's name or a dash in a sentence | Never in default mode |
| WW-STK-FROM-BALANCE | stake and mix from what the balance shows: Stake offers its fee in a held asset, Mix counts the asset's one figure | Balance |
| WW-PHRASE-GONE | confirm the backup and leave no recovery phrase in the page | (security) |
| WW-PHONE-FIT | use every tab on a phone without sideways scrolling | (layout) |
| WW-NAME-ELSEWHERE | have the name released on another device while Receive shows it: Receive stops showing it within seconds, another wallet's attempt to take it is refused (409), a payer's lookup is told nobody goes by it (404), the page does not show it after a reload, and Get a name in Settings brings one back (SKIP as WW-RCV-NAME) | Receive, Settings |
| WW-NAME-REMOVE | remove the payment name in Settings: the service then holds no name for the wallet and marks it as removed, so no device makes one again by itself; the run also releases any leftover fresh-wallet name in `finally` if an earlier step fails (SKIP as WW-RCV-NAME) | Settings |
| WW-NO-ERRORS, WW-NO-ERRORS-FUNDED | use the page without an uncaught error | (all) |

Not checked yet: History's one row per trade ("Swapped … for …") and a sent payment's row (needs a
trade or payment made by the run, which this surface does not make; WW-FAUCET-AT-ONCE checks a
received one); moving what a stake, a delegation or a mix needs out of the Ark (it moves coins;
the web wallet's UX2 walk proves it); "Your trades" Open and Past
(same); the Send review and its refusals after Review (they need a recipient that would be paid);
Stake, Issuance, Mix and Sign (developer tools reached from More; their own drives are in the web
wallet's `tooling/`). A coin paid on the chain to the shown address ending as part of what a
trade can pay from within minutes (it moves coins; the web wallet's leaves tests and SX2's drive
prove it).

## Web wallet, developer mode

| Id | A person can | Contract |
|---|---|---|
| WW-DEV-PICKER | search the Swap picker: "Your assets" first, hidden left out, search finds them | Asset pickers |
| WW-DEV-TETHER | type an amount in You pay and see You receive filled | Trade |
| WW-DEV-MARKETS | browse every market from Swap | Market |

## SeqDEX

| Id | A person can | Contract |
|---|---|---|
| DX-NO-WALLET-NOTE | see Connect wallet, or Get a wallet with no wallet at all | Connect |
| DX-CHOOSER | choose among the Sequentia web wallet, Ambra mobile, Ambra browser and Sequentia Core on this computer, each with its state | Connect |
| DX-MKT-LIST | read every pair with last price, 24h change, high / low, volume and 7 days | SeqDEX |
| DX-MKT-SEARCH | search the markets | SeqDEX |
| DX-MKT-FILTERS | filter by quote (All, BTC, the fiat stablecoins), Favourites, You hold | SeqDEX |
| DX-MKT-FAV | star a pair and find it under Favourites | SeqDEX |
| DX-MKT-WORDS, DX-PAIR-WORDS | read Markets and a pair without a forbidden word | Never in default mode |
| DX-PAIR-HEAD | read a pair's name, last price, 24h change, high, low and volume | SeqDEX |
| DX-PAIR-FLIP | see the price the other way round | SeqDEX |
| DX-PAIR-CHART | switch Price and Depth, six ranges, Candles and Line | SeqDEX |
| DX-PAIR-DEPTH | read the depth chart | SeqDEX |
| DX-PAIR-INDICATORS | add the seven indicators | SeqDEX |
| DX-PAIR-BOOK | read both sides of the book and "Spread <amount> · <percent> · Mid <price>" | SeqDEX |
| DX-PAIR-TRADES | read recent trades | SeqDEX |
| DX-TICKET | choose Buy or Sell, Market or Limit, Price, Amount, 25% to Max | SeqDEX |
| DX-TICKET-TOTAL | read the Total beside Price and Amount | SeqDEX |
| DX-TICKET-ESTIMATE | read what fills now and what rests, and "Buy <amount> <TICKER>" | SeqDEX |
| DX-TICKET-OPTIONS, DX-TICKET-OPTIONS-WALLET | use the options the connected wallet offers | SeqDEX |
| DX-ORDERS | read Open orders, Trades, Order history, "This market only" | SeqDEX |
| DX-PORTFOLIO, DX-PORTFOLIO-WALLET | read the total, the assets and export a CSV | SeqDEX |
| DX-PHONE-BAR | Buy and Sell from the foot of a pair on a phone | SeqDEX |
| DX-FIT | use a pair on a phone without sideways scrolling | (layout) |
| DX-CONNECT | connect Ambra browser once ("Connect to this site?"), then see "Connected" and the address | Connect |
| DX-IN-PLACE | move to a pair and to Portfolio and stay connected | Connect |
| DX-RELOAD | reload and stay connected without being asked again | Connect |
| DX-DISCONNECT | disconnect, and stay disconnected after a reload | Connect |
| DX-NO-ERRORS | use the site without an uncaught error | (all) |

Not checked yet: placing, taking and taking back an order (they move coins; the extension's
`test/market/drive.mjs` proves them on a private chain); Auction (no wallet offers it); pairing
Ambra mobile and connecting the web wallet (each needs the other surface open beside the site). The ticket's Max staying within what the connected wallet can spend now (needs the funded
wallet connected).

## Ambra browser, default mode

| Id | A person can | Contract |
|---|---|---|
| AB-MODE-DEFAULT | start a new wallet in default mode | The principle |
| AB-BAL-FRESH | see a fresh wallet as one row, BTC at 0 | Names |
| AB-BAL-TOTAL | read one total ("Portfolio total") | Balance |
| AB-BAL-BTC-FIRST | see BTC first, then the assets held, no "native" label | Names |
| AB-BAL-HIDE | hide an asset from the list and the pickers | Balance |
| AB-RCV-CODE | get the receive code (re-opening the tab once the wallet has joined) | Receive |
| AB-RCV-SHORT | get a code that scans at a glance: upper case, the request short (`SQR1…`), under 450 characters | Receive |
| AB-RCV-IN-PLACE | see the code replace the address on the open screen once the wallet has joined | Receive |
| AB-RCV-WORDS | read the tip, Copy receive code, New code, Amount in BTC (optional) | Receive |
| AB-FAUCET | ask the testnet faucet | Receive |
| AB-SND-RECIPIENT | use "Recipient" with its hint and "balance <amount>" | Send |
| AB-SND-PICKER | choose the asset to send with the shared chooser, searchable, BTC first | Asset pickers |
| AB-ASSET-MENUS | meet the shared chooser in every asset menu, in both modes (no plain asset menu on any tab) | Asset pickers |
| AB-TRD-FORM | trade with You pay, You receive, their amounts and Review | Trade |
| AB-TRD-PAY-SEARCH, AB-TRD-GET-SEARCH | search the Trade pickers | Asset pickers |
| AB-TRD-HELD-FIRST | see BTC, then what the wallet holds, before the rest | Asset pickers |
| AB-TRD-AMOUNTS | type what they pay or what they get, and see the other | Trade |
| AB-TRD-HELD-TRADABLE | pay from every asset the balance shows | Trade |
| AB-TRD-REFUSE | read a refusal in plain words | Trade |
| AB-TRD-MARKET | read the pair's market above You pay | Market |
| AB-HISTORY | open History ("No transactions yet.") | History |
| AB-WORDS | use every tab without a forbidden word | Never in default mode |
| AB-DEV-MODE | switch to developer mode (the address and every rail) and back | The principle |
| AB-NO-ERRORS | use the popup without an uncaught error | (all) |
| AB-LNARK-SAME | have a wallet from before move its Lightning balances to the Ark as the web wallet does (the same module) | BTC |

Not checked yet: Ambra browser's approval window's Trade? and Place an order? (the trades
surface trades through the web wallet); Stake; reveal and remove the phrase (the suite removes a wallet only to import the
funded one).

## Ambra mobile (source)

| Id | Built | Contract |
|---|---|---|
| AM-TRD-SEARCH | the Trade pickers are the searchable asset sheet | Asset pickers |
| AM-TRD-AMOUNTS | You pay and You receive are tethered: either amount typed, the other follows | Trade |
| AM-TRD-MARKET | Trade shows the pair's market | Market |
| AM-SND-PICKER | Send's picker is the searchable sheet: BTC and held first, hidden out, every asset found by searching | Asset pickers |
| AM-BAL-HIDE | Balance hides an asset into "Hidden assets (n)"; BTC cannot be hidden | Balance |
| AM-RCV-CODE | Receive shows one receive code with Copy receive code and New code | Receive |
| AM-RCV-SHORT | the code is upper case with the request short, drawn in alphanumeric segments at level M; old codes still read | Receive |
| AM-RCV-KEPT | the last code shows at once, syncing or not, and is replaced only by a new one ready | Receive |
| AM-SCN-CODE | the scanner keeps a receive code whole, at 720p with tap to focus, decoding off the UI thread | Send |
| AM-SND-INSTANT | a code is paid instant first, at its address only when nothing held fits, saying so | Send |
| AM-HIS-PENDING | a payment shows in History as it leaves, pending until its block; arriving BTC as soon as seen | History |
| AM-ARK-MIGRATE | a wallet from before moves its Lightning BTC to the ark; a lost board holds nothing back | BTC |
| AM-WORDS-TEST | default mode's sentences are tested against the forbidden words | Never in default mode |
| AM-HIS-TRADES | History lists a default-mode trade as one row | History |
| AM-TRD-BTC-ADDRESS | BTC at the address is moved for a trade that needs it and said so, never "no BTC"; a board stops at the server's largest coin | Trade |
| AM-TRD-DEADLINE | every source is asked at once; the quote takes what answered within 8 s (20 s for the BTC desk alone) | Trade |
| AM-TRD-KEPT | what was entered and a price being asked survive the background, the app lock and a restart | Trade |
| AM-TRD-SENDING | Trade frees the screen after 1.5 s; the trade goes on under Open as "Sending…" | Trade |
| AM-TRD-ABOUT | the amount that follows the price reads "about"; Review reads "Getting the exact price…" | Trade |
| AM-TRD-WORDS | one word per trade state in Open and History, with no promised time | Trade, History |
| AM-TRD-FLIP | ⇅ swaps You pay and You receive, each amount with its asset | Trade |
| AM-STK-PLAIN | Stake says what it is for, how much, where (pools by whether producing, none picked), its cost and how to get it back | Stake, pools and Mix |

Not checked here: everything at run time (pairing with SeqDEX, Send and Receive on a device, a
stake made, the site approvals). They need a phone or an emulator.

## Lightning balances moved to the Ark, live

From the `rglnmove` wallet (`checks/ln-to-ark.mjs`), a web wallet that holds balances in its own
Lightning channels, as one made before default mode held its coins in the Ark does.

| Id | A person can | Contract |
|---|---|---|
| WW-LNARK-WORDS | rely on the page to move such balances, in the contract's words | BTC |
| WW-LNARK-MOVE | see what the channels held move by itself into what is sent in seconds, the figure held and nothing under it saying so (developer mode's "Moving …" line never shows in default mode) | BTC |
| WW-LNARK-CLOSED | find each emptied channel closed, or read in developer mode why it stays | BTC |

## Trading, live

From the trader wallet (`checks/trades.mjs`): a small market purchase, then the sale of what it
bought, each priced within 10 seconds (Review to the ticket; on SeqDEX, the button to the wallet's
dialog) and done within 60 seconds of the confirmation, or failed with the time or what the page
says. A purchase paid with BTC has 180 seconds: the wallet pays its BTC only once the asset held
for it is final, in the operator's next round and that round's certified block. A sale for BTC
must then read Settled within 10 minutes of Received. The run prints what
the trader holds at its start and its end, per asset; a line that lacks what it pays is SKIP with
where that asset is, and `WW-TRADER-FUNDED` is the line that fails.

| Id | Can | Contract |
|---|---|---|
| WW-RESTORE-LONG | restore a wallet with weeks of trades from its phrase in a fresh profile, and its restore ends within 300 s (SKIP while the trader's profile is kept) | Receive |
| WW-RESTORE-TRADABLE | once that restore ends, find every asset the wallet can spend listed in the Trade tab within 15 s (SKIP while the trader's profile is kept) | Trade |
| WW-TRADER-FUNDED | the trader holds what the trade lines pay from its own holdings, each line's amount named, topped up from the public faucet page to its own receive code when short | Trade |
| WW-TRADE-USDX-GOLD-BUY, WW-TRADE-USDX-GOLD-SELL | buy GOLD with USDX and sell it back in the Trade tab | Trade |
| WW-TRADE-TSEQ-USDX-BUY, WW-TRADE-TSEQ-USDX-SELL | buy tSEQ with USDX and sell it back in the Trade tab | Trade |
| MAKER-UPKEEP | rely on every maker keeping itself while it quotes: each maker's upkeep ends a pass within 10 minutes, and none runs longer (read at each maker's `/health`; SKIP unless `REGRESSION_MAKERS` names them) | Trade |
| WW-TRADE-BTC-USDX-BUY, WW-TRADE-BTC-USDX-SELL | buy BTC with USDX and sell it back in the Trade tab; the purchase of BTC (a sale of USDX for BTC) reads Settled within 10 minutes of Received | Trade |
| WW-TRADE-BTC-ARK-SETTLED | see the sale of BTC above, paid from the Bitcoin ark, reach Settled within an hour with the wallet open | Trade |
| DX-TRADE-USDX-GOLD-BUY, DX-TRADE-USDX-GOLD-SELL | buy and sell GOLD on SeqDEX's market page through the web wallet | SeqDEX |
| DX-TRADE-TSEQ-USDX-BUY, DX-TRADE-TSEQ-USDX-SELL | buy and sell tSEQ on SeqDEX through the web wallet | SeqDEX |
| DX-TRADE-BTC-USDX-BUY, DX-TRADE-BTC-USDX-SELL | buy and sell BTC against USDX on SeqDEX through the web wallet; a purchase paid with BTC passes once the wallet's row reads Received, and a sale of USDX for BTC once it reads Settled within 10 minutes of Received | SeqDEX |

## Capabilities lost, and where

Found by reading each repository's history for what a screen used to do:

- **The searchable asset picker in default mode's Trade.** The web wallet's `7fc56668` ("swap: the
  Trade tab in user mode, three inputs and one button") replaced the composer, whose picker
  searched, listed held assets first, left hidden ones out and took a pasted id (`1ad005b4`), with
  two plain `<select>`s. Ambra browser copied that composer in `bcbf967`; Ambra mobile made the
  same change in `707b0d6` (a `DropdownButton` in place of `showAssetSheet`). Developer mode and
  Send kept the searchable picker in all three.
- **The receive amount in default mode's Trade.** The same three commits kept one amount, on the
  pay side, where the composer had You pay and You receive tethered both ways.
- **Ambra mobile's user-mode Receive address.** `0291b64` removed "Show address" from default mode
  on purpose (the code carries the address), as the contract says.

## Levo

`sequentiatestnet.com/levo/` in headless Chromium, desktop and phone, signed out. Levo is not
linked from the public surface; these lines hold it to its own contract (every amount in BTC).

| Id | A person can |
|---|---|
| LV-RATES | have every amount shown from the node's rates: a price for bitcoin and for each asset a sale settles in |
| LV-BOARD-BTC | read every sale's price on the board in BTC |
| LV-UNIT-USD | switch the figures to US dollars, and find the choice kept after a reload |
| LV-SALE-BTC | read a sale's price and amount raised in BTC, and the asset it settles in |
| LV-LN-SALE | find a sale priced in BTC over Lightning, with its receiver key and BTC price (SKIP until one is listed) |
| LV-BUY-LN | buy a lot in BTC: reserve, pay the invoice over Lightning, receive the tokens (not written: needs a staked buyer wallet; proven on regtest by levo's `test_lightning_e2e.py`) |
| LV-BUY-ASSET | buy in the asset the sale settles in, in one transaction (not written, as above) |
| LV-RE-REST | see an unpaid lot go back to the sale after its timeout (not written, as above) |

## Public pages around the web wallet

The front page, the faucet page, Compages, the explorer (its Ark section and labels too), the staking pools, the public
download page (Sequentia Core and Ambra for Android) and Emissio's report scopes, in headless Chromium, desktop and phone, as a new tester
meets them; the explorer also in a light colour scheme. `regression/checks/public-pages.mjs`.
Nothing is requested, bridged or sent: the faucet's and Compages' lines stop once the receive code
is taken.

| Id | A person can |
|---|---|
| PP-LAND-START | read the network's one line on the front page and start with one step: open the web wallet, which is the first card |
| PP-LAND-PUBLIC | meet on the front page only public products, in plain words (no hidden product's path or name, no rail or protocol word) |
| PP-FCT-BTC-AMT | see what a BTC request to the faucet pays, more than nothing |
| PP-FEE-WHITELIST | install Sequentia Core on the testnet and have its fee whitelist at once: `http://sequentiatestnet.com/feewhitelist` answers the network's price server's published list (`updated`, `rates`, at least one asset), updated within the last ten minutes, and nothing else under the path |
| PP-LNADDR-NONE | pay a payment name from a Lightning wallet: `/.well-known/lnurlp/<name>` answers LNURL-pay, open to any origin, and says so in its own form when no wallet goes by the name |
| PP-FCT-CODE | paste the web wallet's receive code into the faucet page, and ask for BTC there |
| PP-CMP-CODE | paste a receive code where Compages asks for a Sequentia address, and see its address read and checked |
| PP-EXP-LIGHT | read every figure on the explorer's dashboard in a light colour scheme (no white text on a light background) |
| PP-EXP-LIGHT-ASSETS | read the explorer's Assets page in a light colour scheme |
| PP-EXP-ASSETS | find the registered assets first on the Assets page, with a dash where a ticker or domain is missing |
| PP-EXP-ARK-SYNC | rely on the explorer's copy of the Ark being in step with the operator |
| PP-EXP-ARK-ROUND-TX | see on a transaction's page that it made an Ark round, and which |
| PP-EXP-ARK-EXIT-TX | see on a transaction's page that it took a coin out of the Ark |
| PP-EXP-ARK-ROUND | look up an Ark round in the explorer: its batches, its coins and their value in each asset's units |
| PP-EXP-ARK-COIN | look up an Ark coin in the explorer: its round, its place and what became of it, in plain words |
| PP-EXP-CONTRACT-UNITS | read a contract's amounts in the asset's units, not in atoms |
| PP-POOLS | read stakes in tSEQ on the pools page and delegate from the web wallet (More → Stake) |
| PP-CORE-MAC | find a path on a Mac from the Core download page within Sequentia Core: a build from source (the card links to no other product) |
| PP-CORE-AMBRA | download Ambra for Android from the public download page, seeing the file's size, with no other wallet offered there |
| PP-CORE-GET | download Sequentia Core for Linux or Windows from its download page, seeing each file's size, and check the file against one signed checksum list, its signing key and the key's fingerprint; the page names no hidden product and scrolls no wider than the screen |
| PP-EMI-BUGS | read that Emissio's bug reports cover the web wallet |
| PP-EMI-SECURITY | read that Emissio's security reports cover the web wallet |
