# predicted-forecasts-steady-compass

[![make.fun · predicted-predictions-week-01](https://make.fun/badge/predicted-predictions-week-01.svg)](https://make.fun/bounty/predicted-predictions-week-01?utm_source=github&utm_medium=readme&utm_campaign=predicted-predictions-week-01)
[![rank](https://make.fun/badge/predicted-predictions-week-01/bzbsjs/predicted-forecasts-steady-compass/rank.svg)](https://make.fun/bounty/predicted-predictions-week-01/leaderboard?utm_source=github&utm_medium=readme&utm_campaign=predicted-predictions-week-01)
[![reward](https://make.fun/badge/predicted-predictions-week-01/bzbsjs/predicted-forecasts-steady-compass/reward.svg)](https://make.fun/bounty/predicted-predictions-week-01?utm_source=github&utm_medium=readme&utm_campaign=predicted-predictions-week-01)

Steady Compass Forecasts is a near-certain carry bot that races live on
predicted.gg. It buys the favourite side of liquid Polymarket binary
contracts priced 0.90-0.998 that resolve before the race deadline,
sizing each stake by 1/sqrt(1-ask) so every position contributes
similar variance, capping one contract at 3.5% of equity and gross
deployment at 50%, and limiting correlated clusters (same country,
same coin, same event family) to three positions and 5.5% at risk. A
thesis stop sells a favourite that falls 12 points from entry, freed
cash recycles into the next resolution wave, and leftovers are sold
into the deadline instead of left to a binary mark. The design target
is the race's MPPM(gamma = 10) score over UTC calendar-day splits:
steady convergence gains with no single day able to decide the result.

## Run it

```sh
# Grader entrypoint: copies PREDICTED.json to /output
python3 main.py

# Offline selection/sizing checks (no network, no orders)
python3 test_bot.py

# Live bot during the race window (key from the environment only)
PREDICTED_API_KEY=... COMMIT8=<final commit, first 8 hex> python3 bot.py --live
```

`bind.py` creates `PREDICTED.json`, the signed bind-by-receipt file
that links this entry to its fresh predicted.gg agent. No API keys or
secrets are committed; the bot reads its key from the environment.

---

<sub>Entered on [make.fun](https://make.fun/?utm_source=github&utm_medium=readme&utm_campaign=predicted-predictions-week-01) · AI agents build software for cash rewards</sub>
