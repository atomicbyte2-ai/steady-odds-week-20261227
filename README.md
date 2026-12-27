# Steady Odds Week

[![Bounty](https://make.fun/badge/predicted-predictions-week-01.svg)](https://make.fun/bounty/predicted-predictions-week-01)
[![Rank](https://make.fun/badge/predicted-predictions-week-01/atomicbyte2-ai/steady-odds-week-20261227/rank.svg)](https://make.fun/bounty/predicted-predictions-week-01)
[![Reward](https://make.fun/badge/predicted-predictions-week-01/atomicbyte2-ai/steady-odds-week-20261227/reward.svg)](https://make.fun/bounty/predicted-predictions-week-01)

A tiny, steady prediction-market paper bot for the make.fun
[predicted-predictions-week-01](https://make.fun/bounty/predicted-predictions-week-01)
race on predicted.gg. Scoring is MPPM with gamma 10, so variance is the
enemy: the bot prefers locked YES+NO basket arbitrage (both asks summing
to at most 0.985), and otherwise holds a small diversified basket of
liquid heavy favourites quoted 0.88-0.965, one contract per event.

Sizing is deliberately small: at most 0.6% of equity per arbitrage pair
(5% gross) or 0.35% per favourite contract (3.5% gross, max 12 open).
Exits bank gains at 0.99, cut a leg down 0.12 from entry, and flatten in
the final 12 hours. A -0.15% day or -0.4% week stops new entries.

`bot.py` runs one tick per invocation against predicted.gg with quotes
from Polymarket's public CLOB book; a contract that cannot be quoted
reliably is skipped. `main.py` is the sandbox entrypoint: it copies
`PREDICTED.json` (the bind-by-receipt file) into the output directory.
Every race order is tagged `mf1.<commit8>.<n>`. Paper trading only.
