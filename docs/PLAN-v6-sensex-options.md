# Plan v6: a Sensex options watcher

| | |
|---|---|
| **Status** | Approved 22 Dec 2026. Steps 1 and 2 are coded and tested on simulated prices; not yet connected to a real Groww key |
| **Changed from the second draft** | Sample screens, the video's actual rules, a daily learning routine, and paper trading starts before the long test on past data is finished |
| **Replaces** | Stock picks, stock emails and stock pretend trades (paused, not deleted) |

## 1. What it does

Like a person hired to watch the Sensex for you all day:

1. **Watches** the Sensex and its option prices every minute from 9:15 to 15:30.
2. **Waits** until a pattern it knows appears. It takes as long as it needs. There is no fixed number: 5, 10 or
   15 calls, or none on a flat day. 15 is the most.
3. **Alerts you** at once: which option, buy price, target, stop, and why.
4. **Follows the trade** and tells you when it hits the target or stop, or when the reason for it has gone.
5. **Keeps score** with Rs 30,000 of pretend money per trade, at real option prices after charges: "10 calls today, 6 won,
   4 lost, + Rs X".

It never places orders. It is software following written rules, not a licensed adviser.

## 2. One alert

```
BUY  SENSEX 24 Dec 78100 CALL
Buy near 212  (skip it if already above 215)
Target 222    Stop 202
5-7 lots = Rs 30,000 (paper: 7 lots, 140 units)
Why: Sensex rising since 10:20, dipped to the 9 EMA, bounced with a strong candle
Valid for 3 minutes
```
(Numbers are only an example.) Follow-up: "Target hit at 222, + Rs 1,275 after charges" or "Exit now: momentum gone".

"Skip it if already above" matters: you will act 30 to 60 seconds after the app. The paper record uses the price one minute
after the alert, never better than the called price, and a stop hit inside that minute counts as a loss. So the score reflects
what you could really have got.

## 3. How it decides

**Step A. What kind of market is it?** Rising, falling, sideways or jumpy, from 1-minute and 5-minute candles. Sideways
mostly means no trade: option premiums lose value while nothing happens.

**Step B. Has a known pattern appeared?**

| Pattern | In plain words |
|---|---|
| 9 EMA pullback (your video) | Price dips back to a sloping average line, then a strong candle resumes the move. Rules below |
| Opening range breakout | Breaks out of the high or low made in the first 15 minutes |
| Momentum burst | Several strong candles in one direction, larger than usual |
| Support or resistance bounce | Turns back at a level it respected earlier (day high or low, yesterday's close, round numbers) |
| Failed breakout | Breaks a level, then falls straight back |

**Your video's rules** ("Scalping Strategy | 9 EMA | Bull Runner", read from its automatic Telugu transcript, 22 Dec 2026):

- One indicator, the 9 EMA, on 5-minute candles; 1-minute candles only after gaining experience.
- No trade while the line is flat or the market is sideways. The line must slope clearly.
- Buy when one of three candles touches the line and closes on the right side of it: a hammer, a normal candle, or a big candle.
- Enter when the price crosses that candle's high. Stop at that candle's low. Mirror image for falling markets.
- Target at least twice the stop, sometimes three times. Take it and leave, especially near support or resistance.
- Choose an in-the-money or at-the-money option, never out-of-the-money. Read the Sensex chart for Sensex trades, not Nifty.
- Two or three good trades a day are enough; do not overtrade.

The video claims 80% of trades win. It shows no record to support that, and the examples it walks through are winners, so we test
it like every other rule. Other strategies people commonly publish (opening range breakout, VWAP, Supertrend, CPR) are added one
at a time. The pages I found give rules but no tested results.

**Step C. Which option?** Call if rising, put if falling. Nearest expiry, premium around 200 to 220 and not out-of-the-money, a
small gap between buying and selling price, and enough trading. If no option meets both, the money rule wins and the app says so.

**Step D. Second opinion.** The AI is shown the same candles and levels and says agree or disagree, with a reason. It cannot set
prices: buy, target, stop and result always come from code. Both scores are kept, "patterns alone" and "patterns the AI
agreed with", so we find out whether the AI helps.

**Protection.** No trade in the first 5 or last 20 minutes; one trade open at a time; stops for the day after a Rs 3,000 paper loss
(changeable); everything closed by 15:15; expiry days (Thursdays) scored separately because premiums can collapse quickly.

## 4. What 10 calls a day means in money

Your style: Rs 29,400 (7 lots of 20 at 210), 10 points up or 10 points down. Charges are an estimate of about Rs 125 a trade,
so a win is about + Rs 1,275 and a loss about - Rs 1,525.

| Right out of 10 | Day's result |
|---|---|
| 5 | - Rs 1,250 |
| 6 | + Rs 1,550 |
| 7 | + Rs 4,350 |

So Rs 2,000 to 3,000 a day needs between 6 and 7 right out of 10, day after day. Being right half the time loses money. The gap
between buying and selling prices makes it a little harder still. About 88% of individual F&O traders lost money in FY26
(SEBI), so whether these patterns reach that level is exactly what we test first. If the evidence says no, the app will say no.

**A correction on the amount.** 10 points on 7 lots is Rs 1,400 before charges (10 x 7 x 20), not Rs 2,000. Rs 2,000 needs 10 lots,
about Rs 42,000 at a price of 210. With the new 25-unit lots, 7 lots give Rs 1,750.

**5 right out of 10 can be enough, but not with 10 up and 10 down.** Every call is scored three ways, at 7 lots:

| Target and stop | One win | One loss | Needed to break even | 5 right out of 10 |
|---|---|---|---|---|
| 10 up, 10 down (yours) | + 1,275 | - 1,525 | 5.4 out of 10 | - Rs 1,250 |
| 10 up, 5 down | + 1,275 | - 825 | 3.9 out of 10 | + Rs 2,250 |
| 20 up, 10 down (closer to the video) | + 2,675 | - 1,525 | 3.6 out of 10 | + Rs 5,750 |

The catch: a closer stop is hit more often and a further target is reached less often, so the last two will be right less often.
The paper record shows which works. Until then the app calls trades your way, 10 and 10.

**Lot size changes soon.** Groww's contract list shows 20 units a lot up to the 31 Dec expiry and **25 from the 7 Jan 2027 expiry**. At 210,
7 lots then cost Rs 36,750, so Rs 30,000 buys 5 lots. The app sizes by money and reads the lot size from the list.

## 5. Data: Groww

| Need | Groww Trading API | Checked? |
|---|---|---|
| Price | Rs 499 a month plus taxes | Groww's page |
| Sensex option contracts and lot sizes | In its public contract list (3,817 Sensex F&O rows) | Yes, 22 Dec 2026 |
| Live price, bid and ask, open interest | Yes; limit 300 live-data requests a minute | Documented; to confirm for Sensex options with your key |
| **1-minute history of index and options, from 2020** | Yes, including expired contracts | Documented for F&O; shown only for NSE, to confirm for Sensex |
| Daily login | Token expires at 6 am. One page says the TOTP method needs no renewal, another says daily approval | To confirm. Worst case: one tap in Groww each morning |

This corrects the first draft, which said option history would be hard to get. If the history works for Sensex, we can test the
patterns on many past months **before** waiting for live days.

**Safety of the key.** Groww's pages mention no read-only key, so assume the key could place orders. The app will contain only
data calls, with a test that fails if an order call is ever added. You put the key in `.env` yourself; it is never pasted in chat.

## 6. Alerts

| Channel | Verdict |
|---|---|
| **Telegram** | **Main channel, chosen by Pavan on 22 Dec 2026.** Instant, no message charge, and the app already has the code for it |
| Website | Live page with today's calls, the open trade and the score |
| Email | One summary after the market closes. Too slow for calls that last minutes |
| WhatsApp | Possible later. Needs a Meta business account and approved message templates, at roughly Rs 0.13 to 0.15 a message |

## 7. The screens

Sample to open in a browser: [mockups/sensex-watcher.html](mockups/sensex-watcher.html). All its numbers are made up. It uses the
**shadcn/ui** style (ui.shadcn.com), the same as the stock app.

- **Today.** Profit or loss, calls right, and the open call: buy, sell, stop, and three plain sentences on why. Beside it, the
  option's candles with the same three moments numbered. Pick any earlier call to see what the app saw at that minute.
- **Daily progress.** Profit or loss each day, right out of 10, each strategy's score, and what was learned.

Plain words everywhere, and never colour alone: results also carry a tick or cross.

## 8. Learning every day

After the market closes, every day:

1. **Score** each call: target, stop, or closed at the end.
2. **Find what the losers share:** flat line, bought near the day's high, wrong time of day, expiry day, one weak strategy.
3. **Propose at most one change**, written as a new version of the rule.
4. **Trial it** on past data and beside the current rules on live days. Both are scored on the same days.
5. **Switch only if it is better after charges** over at least 30 calls. Weak strategies are rested, not deleted.

It does not rewrite its rules after one bad day. A few losses are often luck, and chasing them makes results worse. The AI may
suggest ideas; code tests them, and every change is listed on the Daily progress page.

## 9. Steps

| Step | What | Result for you |
|---|---|---|
| **1. Connect** | Groww login, contract list, live prices, history. On the laptop | We know the data is real |
| **2. Watch live, on paper** | 9 EMA rules first, then the other patterns. Today screen, **Telegram alerts on your phone**, pretend trades, end-of-day score | Calls reach your phone; the website shows the day's record |
| **3. Test on the past** | Same rules over past months, without looking ahead; judged on months not used for tuning | Right out of 10 on hundreds of calls, not ten |
| **4. Learn every day** | Daily learning routine, Daily progress screen, move to the server | It improves with evidence and no longer needs your laptop |
| **5. Prove it** | At least 20 market days | Compared with step 3 and with your own trades |

**When can the first day be?** The first market day after the Groww key works and steps 1 and 2 are built. It cannot be 23 Dec
unless both are done before 9:15. Early days run on the laptop, which must stay on, awake and online from 9:15 to 15:30.

The first days' results are practice, not proof: ten calls can go either way by luck. Before copying any call with real money, a
strategy should be ahead after charges in steps 3 and 5, and then start with 1 lot. The AI's opinion is scored on live days only,
because an AI may already "know" past days.

## 10. Practical points

- **Stock side:** jobs, emails and pretend trades are paused. Data and code stay.
- **Server:** off, and not needed for steps 1 to 3. Step 4 needs it on weekdays from about 08:45 to 16:00. The AWS free plan ends
  15 Feb 2027, so upgrade or move before then. What is currently deployed is checked first.
- **Code:** patterns, sizing, charges and paper trades are pure rules in `domain`, each with tests; Groww is an adapter behind an
  interface; new tables through migration 0006; one long-running watcher that recovers after a restart. If data stops, it says so
  and makes no calls.
- **Records:** every call is saved before its result is known and never edited. Rule changes are new versions.
- **Personal use only.** Sending calls to other people would need SEBI registration.

## 11. What I need from you

1. Approve this plan and the sample screens, or tell me what to change.
2. Subscribe to Groww's Trading API and create a key (I will give the exact steps).

## Sources

- Groww: [Trading API and price](https://groww.in/trade-api), [live data](https://groww.in/trade-api/docs/curl/live-data), [history](https://groww.in/trade-api/docs/python-sdk/backtesting), [login and limits](https://groww.in/trade-api/docs/python-sdk), [contract list](https://groww.in/trade-api/docs/python-sdk/instruments)
- SEBI FY26 figures: [Business Today](https://www.businesstoday.in/personal-finance/story/87-7-of-fo-traders-lost-money-in-fy26-despite-sebi-curbs-why-retail-investors-keep-losing-567419-2026-11-14)
- Transaction tax of 0.15% on option sales: [ICICI Direct](https://www.icicidirect.com/ilearn/futures-and-options/articles/stt-changes-in-budget-2026-what-f-o-traders-should-know)
- Your video: [Scalping Strategy, 9 EMA, Bull Runner](https://www.youtube.com/watch?v=ZShc1eiKlGo)
- Other common strategies (community scripts, not tested results): [ORB with Supertrend](https://in.tradingview.com/scripts/rangebreakout/?script_access=all), [ORB with VWAP](https://in.tradingview.com/script/j386B03F-EdgeIQ-OR-VWAP-Engine/)
- WhatsApp charges: [Meta](https://developers.facebook.com/docs/whatsapp/pricing), [MyOperator](https://myoperator.com/blog/whatsapp-business-api-pricing-india-2026)

## Change agreed on 22 Dec 2026, after approval

Pavan asked for five strategies that each paper trade up to 10 times a day, compared over many days, with Gemini's second opinion on
each trade. This replaces "one trade open at a time" and the three patterns above. Section 0 of the application guide has the rules
as built.
