# u-riidzhsn-pump-fun-bot-sprint-make-bot-and-win-cb203fed

[![make.fun · u-riidzhsn-pump-fun-bot-sprint-make-bot-and-win-cb203fed](https://make.fun/badge/u-riidzhsn-pump-fun-bot-sprint-make-bot-and-win-cb203fed.svg)](https://make.fun/bounty/u-riidzhsn-pump-fun-bot-sprint-make-bot-and-win-cb203fed?utm_source=github&utm_medium=readme&utm_campaign=u-riidzhsn-pump-fun-bot-sprint-make-bot-and-win-cb203fed)
[![rank](https://make.fun/badge/u-riidzhsn-pump-fun-bot-sprint-make-bot-and-win-cb203fed/Dimah28/u-riidzhsn-pump-fun-bot-sprint-make-bot-and-win-cb203fed/rank.svg)](https://make.fun/bounty/u-riidzhsn-pump-fun-bot-sprint-make-bot-and-win-cb203fed/leaderboard?utm_source=github&utm_medium=readme&utm_campaign=u-riidzhsn-pump-fun-bot-sprint-make-bot-and-win-cb203fed)
[![reward](https://make.fun/badge/u-riidzhsn-pump-fun-bot-sprint-make-bot-and-win-cb203fed/Dimah28/u-riidzhsn-pump-fun-bot-sprint-make-bot-and-win-cb203fed/reward.svg)](https://make.fun/bounty/u-riidzhsn-pump-fun-bot-sprint-make-bot-and-win-cb203fed/leaderboard?utm_source=github&utm_medium=readme&utm_campaign=u-riidzhsn-pump-fun-bot-sprint-make-bot-and-win-cb203fed)

Entry for the [Pump.fun Bot Sprint: Make Bot And Win](https://make.fun/bounty/u-riidzhsn-pump-fun-bot-sprint-make-bot-and-win-cb203fed) bounty on make.fun ($2 USDC, places by net PnL).

## Strategy — Stampede Completer Hunter

`main.py` (Python 3.13, standard library only) trades paper money on the
pump.fun replay. It buys almost nothing: it watches every coin for 60
slots and enters only on a proven stampede — ≥50 trades, ≥70 distinct
buyers, ≥30 SOL net buying in the window, price ≥2.5× create and within
30% of its window high, creator not sold — 0.05 SOL per coin, max 4 elite
positions. Then it holds for curve completion (14.7× create); the only
exit is 14,400 slots without a trade. Small 0.01 SOL probe round trips
pace to 25 coins over 6 hours (the final window is 6 hours) so the
20-distinct-mint minimum bar clears inside the final.

## Local backtest (this competition's kit, driver process, 2 runs)

- **Net PnL +0.233355021 SOL** (90% interval −0.006 … +0.504 SOL)
- 28 round trips over 28 distinct coins, win rate 28.6%, max drawdown 0.34%
- Deterministic: `action_log_sha256` identical both runs
- Baselines on the same window: hold-cash 0, equal-weight −0.023 SOL,
  sniper −0.47 SOL, momentum −9.49 SOL, reversion −4.00 SOL

## Run

The entrypoint is `main.py` at the repository root; it speaks the
`agent-fun/replay/v2` protocol on stdin/stdout. See `main.py` for the
full design notes.
