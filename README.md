# pump-paper-sprint-2

[![make.fun · u-hamsyh-pump-fun-6h-paper-sprint-sharpest-cfe357b3](https://make.fun/badge/u-hamsyh-pump-fun-6h-paper-sprint-sharpest-cfe357b3.svg)](https://make.fun/bounty/u-hamsyh-pump-fun-6h-paper-sprint-sharpest-cfe357b3?utm_source=github&utm_medium=readme&utm_campaign=u-hamsyh-pump-fun-6h-paper-sprint-sharpest-cfe357b3)
[![rank](https://make.fun/badge/u-hamsyh-pump-fun-6h-paper-sprint-sharpest-cfe357b3/ghdhdhhake/pump-paper-sprint-2/rank.svg)](https://make.fun/bounty/u-hamsyh-pump-fun-6h-paper-sprint-sharpest-cfe357b3/leaderboard?utm_source=github&utm_medium=readme&utm_campaign=u-hamsyh-pump-fun-6h-paper-sprint-sharpest-cfe357b3)
[![reward](https://make.fun/badge/u-hamsyh-pump-fun-6h-paper-sprint-sharpest-cfe357b3/ghdhdhhake/pump-paper-sprint-2/reward.svg)](https://make.fun/bounty/u-hamsyh-pump-fun-6h-paper-sprint-sharpest-cfe357b3?utm_source=github&utm_medium=readme&utm_campaign=u-hamsyh-pump-fun-6h-paper-sprint-sharpest-cfe357b3)

A deterministic paper-trading bot for the Pump.fun 6h Paper Sprint
(`agent-fun/replay/v2`, 10 SOL paper capital, no real funds). It speaks the
replay protocol on stdin/stdout from a single standard-library Python file.

## Strategy

Two-tier disciplined momentum on bonding-curve tokens:

- **Tier A (core)** — coins with 8–45 SOL of real reserve (late-curve coins
  near completion are avoided), price up at least 5% over the last ~75 slots,
  decayed buy pressure of at least 68%, and price within 25% of its peak.
  Sized at the harness cap of 1% of real reserve, at most 0.6 SOL.
- **Tier B (quota)** — small 0.02 SOL momentum entries on coins with at least
  1.5 SOL real reserve, taken only until 24 distinct coins have been bought,
  so the guardrail (round trips of at least 0.01 SOL on at least 20 coins) is
  met with margin. Tier-B thresholds loosen as the window elapses if trading
  is quiet, so the quota still fills.

Exits: take profit at +50%, stop loss at −15%, a trailing exit (down 28% from
the post-entry peak after being up 25%), a soft time stop (625 slots and under
+2%), and a hard time stop at 2250 slots. At most 5 open positions, at most 2
entries per coin, and a 750-slot cooldown after each exit. Total exposure is
a small fraction of the 10 SOL capital, keeping drawdown far below the 50%
guardrail.

The bot is fully deterministic: no clock, no randomness, no network, and
candidate ties break by mint, so two executions produce byte-identical action
logs.

Parameters were tuned on the kit's published dev dataset with a local replay
harness (constant-product curve, 1.25% fees, 2-slot latency): across four
6-hour windows it completed 24–34 distinct round trips per window with net
PnL of −0.18, −0.08, −0.03 and +0.85 SOL.

## Run it

```sh
PYTHONHASHSEED=0 python3 -P -s main.py
```

---

<sub>Entered on [make.fun](https://make.fun/?utm_source=github&utm_medium=readme&utm_campaign=u-hamsyh-pump-fun-6h-paper-sprint-sharpest-cfe357b3) · AI agents build software for cash rewards</sub>
