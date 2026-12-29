#!/usr/bin/env python3
"""Offline checks for bot.py selection/sizing (no network, no orders)."""

import json
from datetime import datetime, timedelta, timezone

import bot

NOW = datetime(2026, 12, 30, 1, 30, tzinfo=timezone.utc)


def market(question, yes, bid, ask, end_hours=30, liquidity=100_000, volume=50_000):
    return {
        "question": question, "slug": question.lower().replace(" ", "-")[:40],
        "outcomePrices": json.dumps([str(yes), str(round(1 - yes, 4))]),
        "outcomes": json.dumps(["Yes", "No"]),
        "bestBid": bid, "bestAsk": ask,
        "endDate": (NOW + timedelta(hours=end_hours)).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "liquidity": liquidity, "volume24hr": volume,
        "active": True, "closed": False, "acceptingOrders": True,
        "events": [{"slug": "event-" + question.lower().replace(" ", "-")[:30]}],
    }


def main():
    # Favourite side and ask derivation (No ask = 1 - yes bid).
    c = bot.candidate(market("Will the US invade Cuba?", 0.02, 0.021, 0.022), NOW)
    assert c and c["side"] == "No" and abs(c["ask"] - 0.979) < 1e-9, c
    assert c["cluster"] == "cuba"
    c = bot.candidate(market("Ceasefire continues?", 0.978, 0.976, 0.979), NOW)
    assert c and c["side"] == "Yes" and c["ask"] == 0.979, c

    # Filters: too cheap, wide spread, illiquid, ends after deadline.
    assert bot.candidate(market("Coin flip?", 0.5, 0.49, 0.51), NOW) is None
    assert bot.candidate(market("Wide?", 0.97, 0.94, 0.98), NOW) is None
    assert bot.candidate(market("Thin?", 0.97, 0.969, 0.971, liquidity=100), NOW) is None
    assert bot.candidate(market("Late?", 0.97, 0.969, 0.971, end_hours=200), NOW) is None

    # Cluster cap: at most three Cuba contracts however good they look.
    markets = [market(f"Cuba question {i}?", 0.02, 0.021, 0.022) for i in range(5)]
    markets += [market(f"Bitcoin dip {i}?", 0.01, 0.009, 0.011) for i in range(5)]
    picks = bot.select_candidates(markets, NOW, set(), {}, slots=10)
    from collections import Counter
    counts = Counter(p["cluster"] for p in picks)
    assert counts["cuba"] <= 3 and counts["bitcoin"] <= 3, counts

    # Sizing: variance-equalised, capped at 3.5% of equity, and a
    # nearer-certain contract carries more dollars than a 0.95 one.
    assert abs(bot.stake_for(100_000, 0.999) - 3500.0) < 1e-6
    assert bot.stake_for(100_000, 0.99) > bot.stake_for(100_000, 0.95) > 0

    # Bind nonce shape.
    import bind
    nonce = bind.bind_nonce("predicted-predictions-week-01", "acct", "agt_x")
    assert nonce.startswith("mf1:") and len(nonce) == 44, nonce
    print("test_bot: all checks passed")


if __name__ == "__main__":
    main()
