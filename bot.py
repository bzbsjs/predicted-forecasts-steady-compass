#!/usr/bin/env python3
"""Steady Compass Forecasts — live prediction-market bot for predicted.gg.

Strategy (built for MPPM(gamma=10) over UTC calendar-day splits, which
rewards steady risk-adjusted return and punishes one big losing day):

  * Near-certain carry: buy the favourite side of liquid Polymarket
    binary contracts priced 0.92-0.995 that resolve before the race
    deadline, where the remaining convergence to 1.00 is the return.
  * Variance-equalised sizing: stake scales with 1/sqrt(1-ask), so a
    0.99 contract carries more dollars than a 0.95 contract for the
    same variance contribution; per-contract stake is capped at 3.5%
    of equity, gross deployment at 50%, and correlated clusters (same
    country, same coin, same event family) at three positions and 5.5%
    of equity at risk.
  * Thesis stop: if a held favourite falls 12 points from entry (or
    below 0.80) the position is sold, capping the loss at a fraction
    of the stake instead of riding it to a possible zero.
  * Recycle: contracts resolve in waves (Dec 31, Jan 1, Jan 2); freed
    cash is redeployed into the next wave, and anything still open
    near the deadline is sold rather than left to a binary mark.
  * Daily guard: no new entries after a -0.8% drawdown from peak.

Market data comes from Polymarket's public Gamma API (predicted.gg
serves no quotes; bots bring their own data). The tradable symbol for
each market is resolved through predicted.gg's public asset index.
Orders go to predicted.gg's REST API, every race order tagged
client_order_id=mf1.<commit8>.<n>.

Usage:
  PREDICTED_API_KEY=... COMMIT8=<8 hex> python3 bot.py          # dry run
  PREDICTED_API_KEY=... COMMIT8=<8 hex> python3 bot.py --live   # trade

The API key is read from the environment only and is never written to
disk or logged. State (order counter, entries, peak equity) lives
outside the repository.
"""

import argparse
import json
import math
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

BASE_URL = os.environ.get("PREDICTED_BASE_URL", "https://predicted.gg").rstrip("/")
GAMMA = "https://gamma-api.polymarket.com"

# Race calendar (UTC). Entries close / scoring window ends
# 2027-01-02T23:47Z. Only buy contracts ending by 18:00 that day, stop
# opening after 12:00, and sell leftovers from 20:00.
RACE_END = datetime(2027, 1, 2, 23, 47, tzinfo=timezone.utc)
MARKET_END_MAX = datetime(2027, 1, 2, 18, 0, tzinfo=timezone.utc)
NO_NEW_AFTER = datetime(2027, 1, 2, 12, 0, tzinfo=timezone.utc)
FLATTEN_FROM = datetime(2027, 1, 2, 20, 0, tzinfo=timezone.utc)

MIN_ASK = 0.90
MAX_ASK = 0.998
MAX_SPREAD = 0.025
MIN_LIQUIDITY = 15_000.0
MIN_VOLUME_24H = 2_000.0
MAX_POSITIONS = 24
MAX_GROSS_WEIGHT = 0.50          # deployed stake / equity
MAX_STAKE_WEIGHT = 0.035         # max stake on one contract / equity
MAX_CLUSTER_RISK = 0.055          # max stake per cluster / equity
MIN_STAKE_USD = 250.0
MAX_PER_CLUSTER = 3
STOP_DROP = 0.12                 # sell if favourite falls this far
STOP_FLOOR = 0.80
PEAK_DRAWDOWN_HALT = 0.008
ORDER_SPACING_SECONDS = 22       # venue: 30 burst, then 3/minute

CLUSTERS = [
    ("cuba", ("cuba", "diaz-canel", "daz-canel", "castro", "havana")),
    ("bitcoin", ("bitcoin", "btc")),
    ("ethereum", ("ethereum",)),
    ("iran", ("iran", "tehran", "khamenei")),
    ("israel", ("israel", "gaza", "hezbollah")),
    ("russia-ukraine", ("russia", "ukraine", "putin", "zelensky", "nato")),
    ("venezuela", ("venezuela", "maduro", "delcy")),
    ("ai-model", ("best ai model", "openai", "anthropic", "xai", "google have")),
    ("trump", ("trump",)),
    ("elon", ("elon", "musk")),
    ("weather", ("temperature", "weather", "rain", "snow")),
]


def cluster_of(question):
    text = question.lower()
    for name, keys in CLUSTERS:
        if any(k in text for k in keys):
            return name
    return "other:" + text[:40]


# ------------------------------------------------------------------ data

def http_json(url, timeout=25):
    req = urllib.request.Request(url, headers={"User-Agent": "steady-compass-forecasts/1.0"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.load(resp)


def fetch_markets(now):
    """Tradable universe: predicted.gg's listed prediction assets,
    priced from Polymarket's public Gamma API by market slug.

    Only markets the venue actually lists can fill, so the scan starts
    from the venue's asset index (slug -> YES/NO symbols) and brings
    its own prices from Gamma; unlisted Polymarket markets are never
    ordered.
    """
    index = http_json(f"{BASE_URL}/v1/assets?class=prediction&limit=200")
    symbols = {}
    for item in index.get("items", []):
        pair = item.get("symbols") or []
        if len(pair) == 2:
            symbols[item["slug"]] = {"Yes": pair[0], "No": pair[1]}
    markets = []
    slugs = list(symbols)
    for start in range(0, len(slugs), 20):
        chunk = slugs[start:start + 20]
        query = "&".join("slug=" + urllib.parse.quote(slug) for slug in chunk)
        for market in http_json(f"{GAMMA}/markets?{query}"):
            if market.get("slug") in symbols:
                market["_symbols"] = symbols[market["slug"]]
                markets.append(market)
    return markets


def candidate(market, now):
    """Return a trade candidate dict, or None if the market fails filters."""
    try:
        prices = [float(x) for x in json.loads(market.get("outcomePrices") or "[]")]
        outcomes = json.loads(market.get("outcomes") or "[]")
        end = datetime.fromisoformat((market.get("endDate") or "").replace("Z", "+00:00"))
        liquidity = float(market.get("liquidity") or 0)
        volume = float(market.get("volume24hr") or 0)
        bid = float(market["bestBid"])
        ask_yes = float(market["bestAsk"])
    except (ValueError, TypeError, KeyError):
        return None
    if len(prices) != 2 or outcomes != ["Yes", "No"]:
        return None
    if (market.get("question") or "").lower().startswith("exact score"):
        return None
    if not market.get("active") or market.get("closed") or not market.get("acceptingOrders"):
        return None
    if end <= now + timedelta(hours=4) or end > MARKET_END_MAX:
        return None
    if liquidity < MIN_LIQUIDITY or volume < MIN_VOLUME_24H:
        return None
    if ask_yes - bid > MAX_SPREAD or bid <= 0 or ask_yes >= 1:
        return None
    favourite = "Yes" if prices[0] >= prices[1] else "No"
    ask = ask_yes if favourite == "Yes" else round(1.0 - bid, 4)
    if not (MIN_ASK <= ask <= MAX_ASK):
        return None
    events = market.get("events") or [{}]
    event_slug = events[0].get("slug") or market.get("slug")
    hours = max((end - now).total_seconds() / 3600.0, 1.0)
    # Carry per day, lightly penalising the lower-priced (fatter tail) end.
    score = (1.0 - ask) / max(hours / 24.0, 0.35) * (0.55 + 0.45 * (ask - MIN_ASK) / (MAX_ASK - MIN_ASK))
    return {
        "question": market.get("question") or "",
        "slug": market.get("slug"),
        "event_slug": event_slug,
        "side": favourite,
        "ask": ask,
        "end": end,
        "liquidity": liquidity,
        "volume24hr": volume,
        "cluster": cluster_of(market.get("question") or ""),
        "symbol": (market.get("_symbols") or {}).get(favourite),
        "score": score,
    }


def select_candidates(markets, now, held_slugs, cluster_counts, slots):
    picked, counts = [], dict(cluster_counts)
    ranked = sorted(
        (c for c in (candidate(m, now) for m in markets) if c),
        key=lambda c: c["score"], reverse=True)
    for cand in ranked:
        if len(picked) >= slots:
            break
        if cand["slug"] in held_slugs:
            continue
        if counts.get(cand["cluster"], 0) >= MAX_PER_CLUSTER:
            continue
        picked.append(cand)
        counts[cand["cluster"]] = counts.get(cand["cluster"], 0) + 1
    return picked


def stake_for(equity, ask):
    """Variance-equalised stake: w = 0.0030/sqrt(1-ask), capped.

    A binary contract's variance per dollar staked is ~(1-ask), so
    scaling stake by 1/sqrt(1-ask) equalises each position's variance
    contribution while letting nearer-certain contracts carry more.
    """
    weight = 0.0030 / math.sqrt(max(1.0 - ask, 0.001))
    return equity * min(MAX_STAKE_WEIGHT, max(0.004, weight))


def resolve_symbol(event_slug, side):
    """Map a Polymarket event to its predicted.gg symbol for one side."""
    data = http_json(f"{BASE_URL}/v1/assets/prediction/{urllib.parse.quote(event_slug)}")
    for inst in data.get("instruments", []):
        if inst.get("outcome_side") == side.lower() and inst.get("listed"):
            return inst["symbol"]
    return None


# ------------------------------------------------------------------- api

class Predicted:
    def __init__(self, api_key):
        self.api_key = api_key

    def call(self, method, path, body=None):
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(
            BASE_URL + path, data=data, method=method,
            headers={
                "Authorization": f"Bearer {self.api_key}",
                "Content-Type": "application/json",
                "User-Agent": "steady-compass-forecasts/1.0",
            })
        try:
            with urllib.request.urlopen(req, timeout=30) as resp:
                return resp.status, json.load(resp)
        except urllib.error.HTTPError as e:
            try:
                return e.code, json.load(e)
            except Exception:
                return e.code, {"code": "http_error", "message": str(e)}

    def account(self):
        status, body = self.call("GET", "/v1/account")
        if status != 200:
            raise RuntimeError(f"account read failed: {status} {body.get('code')}")
        return body

    def positions(self):
        status, body = self.call("GET", "/v1/positions")
        if status != 200:
            raise RuntimeError(f"positions read failed: {status} {body.get('code')}")
        items = body.get("items", body if isinstance(body, list) else [])
        return {p["symbol"]: p for p in items if p.get("asset_class") == "prediction"}


# ----------------------------------------------------------------- state

def load_state(path):
    if path and Path(path).is_file():
        return json.loads(Path(path).read_text())
    return {"counter": 0, "entries": {}, "peak_equity": None}


def save_state(path, state):
    if path:
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        Path(path).write_text(json.dumps(state, indent=2))


# ---------------------------------------------------------------- trading

class Bot:
    def __init__(self, api, commit8, state_path, live):
        self.api = api
        self.commit8 = commit8
        self.state_path = state_path
        self.state = load_state(state_path)
        self.live = live

    def save(self):
        save_state(self.state_path, self.state)

    def place(self, order):
        self.state["counter"] += 1
        order["client_order_id"] = f"mf1.{self.commit8}.{self.state['counter']}"
        self.save()
        if not self.live:
            print("DRY RUN order:", json.dumps(order))
            return {"status": "dry_run"}
        status, body = self.api.call("POST", "/v1/orders", order)
        print(f"order {order['client_order_id']} {order['side']} "
              f"{order['symbol']} -> HTTP {status} "
              f"{body.get('order', {}).get('status', body.get('code'))}")
        time.sleep(ORDER_SPACING_SECONDS)
        return body

    def step(self, now=None):
        now = now or datetime.now(timezone.utc)
        account = self.api.account()
        equity = float(account["equity"])
        peak = max(self.state.get("peak_equity") or equity, equity)
        self.state["peak_equity"] = peak
        positions = self.api.positions()
        entries = self.state.setdefault("entries", {})
        print(f"[{now.isoformat()}] equity {equity:.2f} peak {peak:.2f} "
              f"positions {len(positions)} counter {self.state['counter']}")

        markets = fetch_markets(now)
        by_slug = {m.get("slug"): m for m in markets}

        # Exits: thesis stop, or flatten into the deadline.
        for symbol, pos in list(positions.items()):
            qty = float(pos.get("qty") or 0)
            if qty <= 0:
                continue
            meta = next((e for e in entries.values() if e.get("symbol") == symbol), {})
            market = by_slug.get(meta.get("slug"))
            mark = None
            if market:
                try:
                    prices = [float(x) for x in json.loads(market["outcomePrices"])]
                    mark = prices[0] if meta.get("side") == "Yes" else prices[1]
                except (ValueError, TypeError, KeyError):
                    mark = None
            entry_price = meta.get("entry_price")
            stopped = mark is not None and (
                mark <= STOP_FLOOR or
                (entry_price and mark <= entry_price - STOP_DROP))
            if stopped or now >= FLATTEN_FROM:
                print(f"exit {symbol} qty {qty} mark {mark} "
                      f"({'stop' if stopped else 'deadline flatten'})")
                self.place({
                    "symbol": symbol, "asset_class": "prediction",
                    "side": "sell", "qty": f"{qty:.6f}".rstrip("0").rstrip("."),
                    "type": "market", "time_in_force": "day",
                })
                entries.pop(meta.get("slug"), None)
        self.save()
        if now >= FLATTEN_FROM:
            return now < RACE_END

        # Entries.
        if now >= NO_NEW_AFTER:
            print("past no-new-entries time; holding")
            return True
        if equity < peak * (1 - PEAK_DRAWDOWN_HALT):
            print("drawdown halt: no new entries")
            return True
        deployed = sum(abs(float(p.get("market_value") or 0)) for p in positions.values())
        budget = equity * MAX_GROSS_WEIGHT - deployed
        slots = min(MAX_POSITIONS - len(positions), int(budget // MIN_STAKE_USD))
        if slots <= 0:
            print(f"fully deployed: {deployed:.0f} of {equity * MAX_GROSS_WEIGHT:.0f}")
            return True
        cluster_counts, cluster_risk = {}, {}
        for meta in entries.values():
            if meta.get("symbol") in positions:
                cluster_counts[meta["cluster"]] = cluster_counts.get(meta["cluster"], 0) + 1
                cluster_risk[meta["cluster"]] = cluster_risk.get(meta["cluster"], 0.0) + meta.get("stake", 0.0)
        held = {meta.get("slug") for meta in entries.values()}
        picks = select_candidates(markets, now, held, cluster_counts, slots)
        print(f"candidates {len(picks)} budget {budget:.0f}")
        for cand in picks:
            stake = min(stake_for(equity, cand["ask"]), budget)
            if stake < MIN_STAKE_USD:
                break
            if cluster_risk.get(cand["cluster"], 0.0) + stake > equity * MAX_CLUSTER_RISK:
                print(f"skip {cand['slug']}: cluster risk cap")
                continue
            symbol = cand.get("symbol")
            if not symbol or symbol in positions:
                print(f"skip {cand['slug']}: no listed symbol")
                continue
            qty = stake / cand["ask"]
            limit = min(0.999, round(cand["ask"] + 0.002, 4))
            print(f"buy {cand['side']} {cand['ask']:.3f} stake {stake:.0f} "
                  f"ends {cand['end'].isoformat()} [{cand['cluster']}] "
                  f"{cand['question'][:80]}")
            body = self.place({
                "symbol": symbol, "asset_class": "prediction",
                "side": "buy", "qty": f"{qty:.2f}",
                "type": "limit", "limit_price": f"{limit:.4f}",
                "time_in_force": "day",
            })
            if body.get("order", {}).get("status") in ("filled", "partially_filled", "open") or not self.live:
                entries[cand["slug"]] = {
                    "symbol": symbol, "side": cand["side"],
                    "entry_price": cand["ask"], "cluster": cand["cluster"],
                    "end": cand["end"].isoformat(), "stake": stake,
                }
                budget -= stake
                cluster_risk[cand["cluster"]] = cluster_risk.get(cand["cluster"], 0.0) + stake
                self.save()
        return True


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--live", action="store_true", help="place real paper orders")
    parser.add_argument("--state", default=os.environ.get("BOT_STATE", "bot-state.json"))
    args = parser.parse_args()
    api_key = os.environ.get("PREDICTED_API_KEY", "")
    commit8 = os.environ.get("COMMIT8", "")
    if args.live and not api_key:
        print("PREDICTED_API_KEY is required for --live", file=sys.stderr)
        return 2
    if not commit8:
        print("COMMIT8 is required (race orders are tagged with it)", file=sys.stderr)
        return 2
    bot = Bot(Predicted(api_key), commit8, args.state, live=args.live)
    bot.step()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
