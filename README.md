# Fresh-Coin Momentum — Pump.fun 6H Paper Sprint

![bounty](https://make.fun/badge/u-bryanphan-pump-fun-6h-paper-sprint-dec-17-87d6f123.svg)
![rank](https://make.fun/badge/u-bryanphan-pump-fun-6h-paper-sprint-dec-17-87d6f123/txwhoyy/pump-dec17-325/rank.svg)
![reward](https://make.fun/badge/u-bryanphan-pump-fun-6h-paper-sprint-dec-17-87d6f123/txwhoyy/pump-dec17-325/reward.svg)

Entry for the [Pump.fun 6H Paper Sprint (Dec 17)](https://make.fun/bounty/u-bryanphan-pump-fun-6h-paper-sprint-dec-17-87d6f123) on [make.fun](https://make.fun).

A deterministic paper-trading bot (`main.py`, Python 3.13, standard library
only, speaking `agent-fun/replay/v2` via `vendor/makefun_bot.py`):

- Watches each coin's early tape and buys a fixed 0.35 SOL slice only when a
  young coin (120–2500 slots old) shows broad, accelerating buy pressure near
  its 45-slot window high.
- Exits whole on a balanced pair — take-profit +38%, stop-loss −7% — plus a
  trailing stop once a trade is up 15%, and a 900-slot time stop, so every
  position round-trips well before the window ends.
- Five position slots maximum, orders capped by the 1%-of-real-reserve rule,
  and tiny probe round trips keep the ≥20-coin guardrail pace.
- No clock, no network, no randomness: identical input, identical orders.

Referral code: `g586rfkm`
