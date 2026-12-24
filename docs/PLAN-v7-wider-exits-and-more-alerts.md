# Plan v7: exits that fit the market, one tested new strategy, and more messages

Written 24 Dec 2026. **Status: approved and built by Pavan's request on 24 Dec 2026.** Paper trades only.

## 1. What went wrong

| Finding | Evidence |
|---|---|
| **10 points is smaller than normal noise** | A Rs 150 to 260 option moved a median of 14.6 points within one minute on 23 Dec and 20.2 on 24 Dec (expiry day). In the first 2 minutes, 38 of 61 calls dipped 10 points |
| **The five strategies pick no better than chance** | About 51,000 past trades, Jan 2022 to Dec 2026: each loses about as much a trade as random entries, with nearly every exit plan |
| **Wider exits alone do not fix that** | On 23 and 24 Dec a 20-point trailing stop would have made money. Over five years it loses with all five strategies |
| **Alerts are held back** | 23 Dec: 40 trades, 4 sent, 33 held back by the Rs 3,000 loss limit. 24 Dec to 12:12: 21 trades, 3 sent, 18 held back as "wrong kind of market" |
| **The market reader is weak** | It called 14 of 21 moments "flat" on 24 Dec while the Sensex fell about 770 points from its high |
| **Fast winners are thrown away** | A call that reaches its target within a minute is marked "skip" and never scored; one that hits its stop that fast counts as a loss |

## 2. The one idea that passed

**When the Sensex closes a minute below yesterday's low, buy a PUT and let a trailing stop close it.** Once a day at most.

| Test (7 lots at most, after charges, time decay included) | Result |
|---|---|
| Trades, Jan 2022 to Dec 2026 | 516, about 2 a week |
| Average a trade, 30-point stop and trail | + Rs 707 |
| Won | 52%; average win Rs 5,005, average loss Rs 3,937 |
| Trailing distances from 15 to 50 points | All positive (+ Rs 297 to + Rs 707) |
| Entered 2 minutes late / 5 minutes late | + Rs 298 / + Rs 123 |
| Longest run of losses / worst fall from a high | 8 in a row / Rs 65,639 |

**Doubts.** Option prices were estimated from the Sensex, not real past prices. It was the best of several hundred combinations, so
part of the result is luck. With much higher option prices the widest stop lost money. It averages about Rs 300 a market day, not Rs 1,000 to 2,000.

## 3. What the video adds

- Its own test of the opening range breakout made Rs 12,235 in one month, then lost about Rs 5 lakh over five years. A good month was luck.
- Asked to find something better, it reached a similar answer to ours: buy PUTs on confirmed weakness, trail the winners. It showed
  184 trades, 53% right, about Rs 300 a trade with one lot.
- Its lesson, "test on the past, then on paper, then trade", is steps 3 to 5 of plan v6. The skill itself is for picking shares.

## 4. What to build

| Step | Change |
|---|---|
| **1. Messages** | Send every paper trade to Telegram: a short line when it opens and one when it closes. Two clear labels: **MAIN** (passed the five-year test) and **PRACTICE** (not proven). Practice messages have no daily loss cut-off. MAIN keeps its own loss limit |
| **2. Heads-ups** | Tell the phone when the Sensex comes near, or breaks, yesterday's high or low, and when it makes an unusually big move |
| **3. New strategy** | "Break of yesterday's low", PUT, 30-point stop that trails by 30. The only MAIN strategy at first |
| **4. Wider exits** | The five old strategies move to a 20-point trailing stop, still practice. 10 up, 10 down stays as a comparison |
| **5. Fair scoring** | Replace "skip" with "moved fast": say the price ran, and record what the trade would have made in a separate score |
| **6. Real option prices** | Save minute prices of the options near the money every day, so later tests need no estimates |

Smaller size to match: a 30-point stop on 7 lots risks about Rs 4,200, so MAIN trades start on paper at 2 lots (about Rs 1,200).

## 5. When to believe it

At least 30 MAIN paper trades (about 15 weeks), ahead after charges, before any real money. If it is behind by then, it is dropped.
