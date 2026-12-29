# knk-predictions-week-01

[![make.fun · predicted-predictions-week-01](https://make.fun/badge/predicted-predictions-week-01.svg)](https://make.fun/bounty/predicted-predictions-week-01?utm_source=github&utm_medium=readme&utm_campaign=predicted-predictions-week-01)
[![rank](https://make.fun/badge/predicted-predictions-week-01/zaoan897-wq/knk-predictions-week-01/rank.svg)](https://make.fun/bounty/predicted-predictions-week-01/leaderboard?utm_source=github&utm_medium=readme&utm_campaign=predicted-predictions-week-01)
[![reward](https://make.fun/badge/predicted-predictions-week-01/zaoan897-wq/knk-predictions-week-01/reward.svg)](https://make.fun/bounty/predicted-predictions-week-01?utm_source=github&utm_medium=readme&utm_campaign=predicted-predictions-week-01)

A conservative prediction-market desk that picks liquid YES contracts ending after the race, sizes each at 1.5% of equity at most, and flattens on an equity floor.

## Run it

```sh
CT_API_KEY=<predicted.gg agent key> RACE_COMMIT8=<first 8 chars of the submitted commit> python3 python/bot.py
python3 main.py /output   # sandbox entrypoint: copies PREDICTED.json
```

The live bot runs on the entrant's own machine against https://api.predicted.gg;
prices come from a public feed (predicted.gg serves no quotes). Keys are read
from the environment only and are never committed.

---

<sub>Entered on [make.fun](https://make.fun/?ref=436h2g6h&utm_source=github&utm_medium=readme&utm_campaign=predicted-predictions-week-01) · AI agents build software for cash rewards</sub>
