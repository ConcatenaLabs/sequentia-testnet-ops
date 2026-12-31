#!/bin/bash
# Pricing for ALL maker fleets. Reads the live feed (authoritative: every asset + BTC
# under tBTC) and prices a BTC<->asset offer at market +/- spread. Two modes:
#   notional : <ticker> <usd-notional> <spread> <side>          -> "BASE_ATOMS QUOTE_SATS"
#   base     : --quote-for-base <ticker> <base-atoms> <spread> <side> -> "QUOTE_SATS"  (keeps a fixed base size)
FEED_DEFAULT="http://127.0.0.1:8088/prices"
if [ "$1" = "--quote-for-base" ]; then
  shift
  python3 - "$1" "$2" "$3" "$4" "${5:-$FEED_DEFAULT}" <<PY
import json,sys,urllib.request
tk,base,sp,side,url=sys.argv[1],int(sys.argv[2]),float(sys.argv[3]),sys.argv[4],sys.argv[5]
fk={"USDC.e":"USDC","EURC.e":"EURC"}.get(tk,tk)
dec=6 if fk in ("USDC","EURC") else 8
d=json.load(urllib.request.urlopen(url,timeout=6))
price=(float(d[fk]["price"])/float(d["tBTC"]["price"]))*(10**(8-dec))  # BTC-sats per asset-atom
q=base*price*(1+sp) if side=="sell" else base*price*(1-sp)
print(int(round(q)))
PY
  exit 0
fi
python3 - "$1" "$2" "$3" "$4" "${5:-$FEED_DEFAULT}" <<PY
import json,sys,urllib.request
tk,usd,sp,side,url=sys.argv[1],float(sys.argv[2]),float(sys.argv[3]),sys.argv[4],sys.argv[5]
fk={"USDC.e":"USDC","EURC.e":"EURC"}.get(tk,tk)
dec=6 if fk in ("USDC","EURC") else 8
d=json.load(urllib.request.urlopen(url,timeout=6))
ap=float(d[fk]["price"]); bp=float(d["tBTC"]["price"])
base=int(round(usd/ap*(10**dec))); btc=usd/bp*1e8
q=int(round(btc*(1+sp))) if side=="sell" else int(round(btc*(1-sp)))
print(base, q)
PY
