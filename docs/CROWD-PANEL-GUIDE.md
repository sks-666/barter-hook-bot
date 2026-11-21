# The Crowd panel: an easy guide

The **Crowd** button on the heatmap (`/heatmap`) opens a panel that answers three questions:

1. **Is this move REAL or FAKE?** Is new money pushing the price, or are people just leaving?
2. **Who is crowded?** Are too many traders on one side (long or short)?
3. **Where is the big money?** Do the biggest traders agree with the small ones?

The same guide with pictures is at **`/heatmap/guide`** (the 📖 button in the panel).

> It shows what traders **did**, not what the price **will** do. Use it with the zones and diamonds on the chart.
> Read-only. Not advice.

---

## 1. Words to know

| Word | Simple meaning |
|---|---|
| **Long** | A bet that the price goes **up**. |
| **Short** | A bet that the price goes **down**. |
| **Open interest (OI)** | How many futures contracts are **open right now**. Every contract has one long and one short. |
| **Taker** | Someone who uses a **market order**: they are in a hurry. |
| **Crowd** | **All** Binance accounts: mostly small traders. |
| **Top traders** | The **biggest** Binance accounts (by size). |
| **Funding** | A small fee every few hours. Positive: **longs pay shorts**. Negative: **shorts pay longs**. |
| **Liquidation** | Binance **force-closes** a trader who ran out of margin (the diamonds on the chart). |

---

## 2. The one rule you must know

**Open interest goes UP when positions OPEN, and DOWN when positions CLOSE.**

So look at the **price** and the **open interest** together:

| Price | Open interest | What happened | Badge |
|:---:|:---:|---|---|
| ⬆ up | ⬆ up | **New buyers** opened longs | 🟢 **REAL UP** |
| ⬆ up | ⬇ down | **Shorts closed** (bought back). No new buyers | 🟠 **FAKE UP?** |
| ⬇ down | ⬆ up | **New sellers** opened shorts | 🔴 **REAL DOWN** |
| ⬇ down | ⬇ down | **Longs closed** (sold out). No new sellers | 🟠 **FAKE DOWN?** |

**Why "fake"?** When a move comes only from people **leaving**, it stops when they are all out. Nobody new is
pushing. So it often **fades** (a fake up) or **bounces** (a fake down).

**Memory trick:** *OI with the price = real. OI against the price = fake.*

---

## 3. All the badges

| Badge | Meaning | What it suggests |
|---|---|---|
| 🟢 **REAL UP** | Price up + OI up: new longs. | The rise has fuel. |
| 🔴 **REAL DOWN** | Price down + OI up: new shorts. | The fall has fuel. |
| 🟠 **FAKE UP?** | Price up + OI down: shorts leaving. | Don't chase it; it may fade. |
| 🟠 **FAKE DOWN?** | Price down + OI down: longs leaving. | Selling may dry up; it may bounce. |
| 🟠 **FAKE BREAKOUT?** | New **high** but OI falling. | The breakout has no new money: it often fails. |
| 🟠 **FAKE BREAKDOWN?** | New **low** but OI falling. | The breakdown has no new money: it often fails. |
| 🟠 **LOADING** | Price flat + OI up. | Both sides are adding. A big move is coming; wait to see which way. |
| 🟠 **LONG TRAP RISK** | Too many longs, and the big money / funding is against them. | If the price slips, longs get squeezed **down**. |
| 🟠 **SHORT SQUEEZE RISK** | Too many shorts, and the big money / funding is against them. | If the price pushes up, shorts get squeezed **up**. |
| ⚪ **WEAK** | Price moved, OI did not. | No new positions behind it: less reliable. |
| ⚪ **QUIET** | Both are inside their normal noise. | Nothing to read. Wait. |

A move only **counts** when it is bigger than about **¾ of its normal move** for that time. So a calm coin and a wild
coin are judged fairly.

---

## 4. The six tiles

| Tile | Look for | 🟢 Good sign | ⚠ Warning sign |
|---|---|---|---|
| **Price** | How far it moved in the window | — | — |
| **Open interest** | Same way as the price? | Rising with your direction | Falling while the price moves |
| **Crowd: all accounts long** | Is one side packed? | 45–65% | **70%+** (too many longs) or **40%−** (too many shorts) |
| **Top traders long** | Do they agree with the crowd? | Within 10 points | **10+ points apart**: the big money disagrees |
| **Taker buy ÷ sell** | Who is in a hurry? | Above **1.05** = buyers, below **0.95** = sellers, **with** the price | Against the price (see "absorption" below) |
| **Funding** | Is one side paying a lot? | About **+0.01%** (normal) | **+0.03%+** = crowded longs, **negative** = crowded shorts |

**Small traders are long most of the time.** 60–70% long is normal on BTC. Only 70%+ counts as crowded.

The little lines in each tile show the **trend**. A **falling OI line under a rising price line** is the "fake up"
picture.

---

## 5. The warning list (✓ ⚠ ·)

- **✓** supports the move. **⚠** is a warning. **·** is just information.

| Warning | Simple meaning |
|---|---|
| **Absorption** | Market orders **sell**, but the price goes **up** (or the opposite). A big player is soaking them up with limit orders. Usually that big player wins. |
| **Crowd buying the dip** | The price falls and **more** small traders go long. The fall often continues against them. |
| **Crowd shorting the rally** | The price rises and small traders go short. The rise often continues against them. |
| **Big money vs crowd** | Top traders lean the **other way** by 10+ points. The crowd's side usually gets squeezed. |
| **Crowded + funding extreme** | That side is the **fuel** for the next squeeze (liquidations). |
| **New high / low WITH OI rising** (✓) | A **real** breakout: new money joined. |

---

## 6. Step by step: how to read it

**Step 1: Start BIG.** Click **4h**, then **1h**. Who was in control over the last day?

**Step 2: Then SMALL.** Click **15m**, then **5m**. Is the push right now real?

**Step 3: Read the badge.** REAL or FAKE? With you or against you?

**Step 4: Check the tiles.** Is a side crowded? Do the top traders agree? Is funding extreme?

**Step 5: Read the ⚠ list.** Any absorption, dip buying or rally shorting?

**Step 6: Look at the chart.** Where is the price: at a green **support** zone or a red **resistance** zone? Are
diamonds appearing (squeezes) or stopping?

The panel follows the chart's timeframe (1m uses the 5m data) and updates every 30 seconds.

---

## 7. Use it with the rest of the chart

| What you see | What it suggests |
|---|---|
| **FAKE DOWN?** into a **green support** zone, and the **pink diamonds** stop | Sellers are tired. Bounces often start here. |
| **FAKE UP?** into a **red resistance** zone | Don't chase. Only shorts are leaving. |
| **REAL DOWN** pushing into a **support** | The support is more likely to **break**. A long plan there is riskier. |
| **REAL UP** breaking a **resistance**, with **cyan diamonds** | A real breakout, helped by a short squeeze. |
| **LOADING** at a zone | Wait. The break will be strong, either way. |
| A **Levels plan** that **agrees** with the badge | Stronger. If they **disagree**, be careful or skip. |

Chart reminder: **green circle** = big market buy, **red circle** = big market sell, **pink diamond** = longs
liquidated, **cyan diamond** = shorts liquidated.

---

## 8. Examples

### Example A: a real live case (BTC, 21 Nov 2026)

| Timeframe | Badge | Numbers |
|---|---|---|
| **4h** (last day) | 🟠 FAKE DOWN? | price **−6.3%**, OI **−3.4%** |
| **1h** (last 6 h) | 🟠 FAKE UP? | price **+2.9%**, OI **−2.2%** |
| **15m / 5m** | ⚪ QUIET / WEAK | nothing clear |

**Reading:** the big drop was **longs leaving** (not new shorts). The bounce after it was **shorts leaving** (not new
buyers). Money is going **out** both ways. Nobody new is betting yet.

**What to watch:** open interest **starting to rise again**. If it rises with the price going up: REAL UP. If it
rises with the price going down: REAL DOWN.

### Example B: a real breakout

Price makes a **new high**, OI **+3%**, taker **1.20**, funding normal, top traders 65% long vs crowd 60%.
→ 🟢 **REAL UP** and **✓ "a breakout with new positions behind it"**. Everything agrees.

### Example C: a fake breakout

Price makes a **new high**, but OI **−2%**, taker **1.00**.
→ 🟠 **FAKE BREAKOUT?** The new high comes from shorts closing. It often falls back under the old high.

### Example D: a long trap

Price flat, crowd **76% long**, top traders **60% long** (16 points less), funding **+0.04%**.
→ 🟠 **LONG TRAP RISK**. Too many longs, and the big money is not with them. A small drop can trigger a chain of long
liquidations (many pink diamonds).

### Example E: a short squeeze

Price flat or falling, crowd **38% long** (most are short), top traders **55% long**, funding **−0.02%**.
→ 🟠 **SHORT SQUEEZE RISK**. A push up can liquidate shorts (many cyan diamonds), which pushes the price up faster.

---

## 9. Quick checklist before a trade

Answer these six questions:

1. Is the badge **REAL in my direction**? (FAKE UP? is bad for a long. FAKE DOWN? at support can be good for a long.)
2. Is **open interest rising** with my direction?
3. Am I joining an **overcrowded** side? (That is riskier.)
4. Are the **top traders** on my side?
5. Is **funding** extreme on my side? (That is riskier.)
6. Does the **bigger timeframe** (1h / 4h) agree with the smaller one (5m / 15m)?

**Mostly yes** → the crowd picture supports you. **Mixed** → wait. **Mostly no** → the crowd picture is against you.

---

## 10. Common mistakes

- **Reading one timeframe only.** A 5m REAL UP inside a 4h REAL DOWN is often just a small bounce.
- **Treating "crowded long" as a sell signal by itself.** Crowds can stay crowded for a long time. Wait for the price
  to move against them.
- **Trusting QUIET or WEAK.** They mean "no information", not "safe".
- **Forgetting "?"** FAKE UP? means *likely to fade*, not *will reverse*.
- **Using it alone.** Always check the zones, the diamonds and your stop.

---

## 11. Honest limits

- **Binance futures only.** Other exchanges are not included.
- The numbers are **a few minutes behind** (Binance publishes them per period).
- New coins have little history, so the panel may say **NO DATA**.
- It tells you what the crowd **did**. Nobody can tell you what the price will do.
- It never places an order. **Not advice.**

---

*Code: `arbbot/positioning.py` (the rules), `web/heatmap.html` (the panel), `web/crowd-guide.html` (this guide as a
page). The thresholds (6 periods, ¾ of the usual move, 70% / 40% crowd, 10 points, ±0.03% / −0.01% funding) are at
the top of `arbbot/positioning.py`.*
