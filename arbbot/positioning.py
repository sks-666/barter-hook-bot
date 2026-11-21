"""Crowd positioning for the heatmap's Crowd panel: is a move made of NEW positions (real) or of positions CLOSING
(often fake), which side is crowded, and where the big traders stand against the crowd. Read-only, not advice.

Nobody can see one trader's long or short. Binance publishes totals per period (all public, mainnet):

  open interest (OI)      the number of contracts open. Every new position has a long and a short side, so OI rises
                          when positions OPEN and falls when they CLOSE. Counted in contracts, not dollars (dollar OI
                          also rises when only the price rises).
  taker buy / sell        market-order buying vs selling volume: who is in a hurry (the heatmap's circles, summed).
  crowd long %            the share of ALL accounts holding a long (mostly small traders).
  top traders long %      the share of the biggest accounts' position SIZE that is long (Binance's top 20% by margin).
  funding                 what longs pay shorts (positive) or shorts pay longs (negative) each funding period.

The core read (price against OI over the last WINDOW periods):

  price up,   OI up    new longs opening       real buying
  price up,   OI down  shorts closing          rally on short covering: no new buyers, often fades (FAKE UP?)
  price down, OI up    new shorts opening      real selling
  price down, OI down  longs closing           drop on long exits: no new sellers, often bounces (FAKE DOWN?)

A move "counts" when it is bigger than MOVE_SHARE of the typical move over the same number of periods (measured on the
last ~24 periods), so a quiet coin and a wild one are judged alike. On top: a new high or low without new positions (a
likely fake breakout), market orders against the price (absorption), a crowded side (crowd %, funding) and the big
traders leaning against the crowd (trap / squeeze risk). Honest limits: these are totals with a few minutes' delay and
other exchanges are not included; they say what the crowd did, not what the price will do.
"""
import asyncio
import math
import statistics

PERIOD_OF = {"1m": "5m", "5m": "5m", "15m": "15m", "1h": "1h", "4h": "4h", "1d": "1d"}   # chart -> Binance's period
PERIOD_S = {"5m": 300, "15m": 900, "1h": 3600, "4h": 14_400, "1d": 86_400}
WINDOW = 6                     # periods the move is judged over (30 min on 5m, 6 h on 1h)
MOVE_SHARE = 0.75              # a move counts above this share of the typical WINDOW-period move...
MIN_PRICE_PCT = 0.10           # ...and at least this much
MIN_OI_PCT = 0.20
TAKER_BUY, TAKER_SELL = 1.05, 0.95
CROWD_LONG, CROWD_SHORT = 70.0, 40.0      # all accounts long % at / beyond which a side is crowded
GAP = 10.0                     # top traders vs crowd long %, in points, that counts as leaning against it
FUND_HIGH, FUND_VERY = 0.03, 0.05         # % per funding period (the usual baseline is 0.01%)
FUND_NEG, FUND_VERY_NEG = -0.01, -0.03


def _dur(s: float) -> str:
    if s >= 86_400:
        return f"{s / 86_400:g} day" + ("" if s == 86_400 else "s")
    return f"{s / 3600:g} h" if s >= 3600 else f"{s / 60:g} min"


def _chg(a, b):
    return None if a in (None, 0) or b is None else (b - a) / a * 100


def _typical(xs: list, w: int) -> float | None:
    """The median absolute % change over w steps along xs (None-free)."""
    ch = [abs(_chg(xs[i - w], xs[i])) for i in range(w, len(xs)) if xs[i - w] and xs[i] is not None]
    return statistics.median(ch) if ch else None


def _dir(chg, thr) -> int:
    return 0 if chg is None or abs(chg) < thr else (1 if chg > 0 else -1)


def analyse(rows: list[dict], klines: list[list], price: float, oi_now: float | None, funding: float | None,
            period: str, window: int = WINDOW) -> dict:
    """rows: arbbot.market.trading_data rows (newest first), klines of the same period, the live price, the live open
    interest (contracts) and funding rate (a fraction per period). Returns the panel's numbers, verdict and checks."""
    opens = {k[0]: k[1] for k in klines}
    hist = [r for r in sorted(rows, key=lambda r: r["ts"]) if r.get("oi") is not None]
    pts = [                                              # the price at each row: the candle opening then
dict(ts=r["ts"], price=opens.get(r["ts"]), oi=r["oi"], crowd=r.get("long_pct"), top=r.get("top_pos_long_pct"),
                taker=r.get("taker_ratio")) for r in hist]
    pts = [p for p in pts if p["price"] is not None]
    if oi_now is not None and price:
        pts.append(dict(ts=None, price=price, oi=oi_now, crowd=pts[-1]["crowd"] if pts else None,
                        top=pts[-1]["top"] if pts else None, taker=None))
    out = {"period": period, "window": window, "window_label": _dur(window * PERIOD_S.get(period, 300)),
           "price": price, "funding_pct": None if funding is None else funding * 100}
    if len(pts) < window + 2:
        out.update(verdict=dict(tag="NO DATA", tone="mut", title="Not enough history yet for this coin.",
                                why="Binance publishes these totals per period; a new listing has few.", watch=""),
                   checks=[], series={})
        return out
    w = min(window, len(pts) - 1)
    a, b = pts[-1 - w], pts[-1]
    pc, oc = _chg(a["price"], b["price"]), _chg(a["oi"], b["oi"])
    prices, ois = [p["price"] for p in pts], [p["oi"] for p in pts]
    p_thr = max(MIN_PRICE_PCT, MOVE_SHARE * (_typical(prices, w) or 0))
    o_thr = max(MIN_OI_PCT, MOVE_SHARE * (_typical(ois, w) or 0))
    pd, od = _dir(pc, p_thr), _dir(oc, o_thr)
    tk = [p["taker"] for p in pts[-1 - w:] if p["taker"]]
    taker = math.exp(sum(math.log(x) for x in tk) / len(tk)) if tk else None
    crowd = next((p["crowd"] for p in reversed(pts) if p["crowd"] is not None), None)
    top = next((p["top"] for p in reversed(pts) if p["top"] is not None), None)
    crowd_then = a["crowd"]
    gap = None if crowd is None or top is None else top - crowd
    f = out["funding_pct"]
    hi_before, lo_before = max(prices[:-1]), min(prices[:-1])
    new_high, new_low = b["price"] > hi_before, b["price"] < lo_before

    quad = {(1, 1): "new_longs", (1, -1): "short_cover", (-1, 1): "new_shorts", (-1, -1): "long_exit",
            (0, 1): "build_up", (0, -1): "unwind", (1, 0): "price_only", (-1, 0): "price_only", (0, 0): "quiet"}[(pd, od)]
    sp, so = f"price {pc:+.2f}%", f"open interest {oc:+.2f}%"
    QUAD = {
        "new_longs": ("REAL UP", "up", "New longs are opening", f"{sp} with {so}: buyers are putting on NEW positions, "
                      "so the rise has fresh money behind it.", "It stays real while OI keeps rising with the price."),
        "short_cover": ("FAKE UP?", "warn", "Shorts are closing, not new buyers", f"{sp} but {so}: the rise comes from "
                        "shorts buying back to exit. Once they are out, nobody is left to keep buying: such rallies "
                        "often fade.", "Real only if OI turns up (new longs join)."),
        "new_shorts": ("REAL DOWN", "down", "New shorts are opening", f"{sp} with {so}: sellers are putting on NEW "
                       "positions, so the fall has fresh money behind it.", "It stays real while OI keeps rising as the "
                       "price falls."),
        "long_exit": ("FAKE DOWN?", "warn", "Longs are closing, not new sellers", f"{sp} but {so}: the drop comes from "
                      "longs selling out (or being liquidated). Once they are out, the selling dries up: such drops "
                      "often bounce.", "Real only if OI turns up (new shorts join)."),
        "build_up": ("LOADING", "warn", "Positions are building while the price waits", f"{so} with the price flat "
                     f"({pc:+.2f}%): both sides are adding. A big move is loading; the side that is wrong gets squeezed "
                     "when it breaks.", "Watch which way it breaks, and the taker flow."),
        "unwind": ("QUIET", "mut", "Positions are closing, the price is flat", f"{so}, price {pc:+.2f}%: traders are "
                   "leaving; no conviction either way.", "Wait for OI to rise again."),
        "price_only": ("WEAK", "mut", "The price moved, positions did not", f"{sp} with OI flat ({oc:+.2f}%): no new "
                       "positions behind the move (spot-led or a thin book). Less reliable.", "Real once OI follows."),
        "quiet": ("QUIET", "mut", "Nothing much is happening", f"price {pc:+.2f}%, OI {oc:+.2f}%: both inside their "
                  "usual noise.", "Wait for a move with OI behind it."),
    }
    tag, tone, title, why, watch = QUAD[quad]

    checks = []                                           # (ok: True good / False warning / None info, text)
    def add(ok, text):
        checks.append({"ok": ok, "text": text})
    add(None, f"Move judged over the last {out['window_label']}: price counts beyond ±{p_thr:.2f}%, OI beyond "
              f"±{o_thr:.2f}% (¾ of its usual move over that time).")
    fake_break = None
    if new_high and od < 0:
        fake_break = ("FAKE BREAKOUT?", "A new high without new positions", f"New high {b['price']:,.6g} but open interest is FALLING ({oc:+.2f}%): the "
                      "breakout is made of shorts closing, not new buyers. Breakouts like this often fail.")
    elif new_low and od < 0:
        fake_break = ("FAKE BREAKDOWN?", "A new low without new positions", f"New low {b['price']:,.6g} but open interest is FALLING ({oc:+.2f}%): the "
                      "breakdown is made of longs closing, not new sellers. Breakdowns like this often fail.")
    if fake_break:
        tag, tone, title, why = fake_break[0], "warn", fake_break[1], fake_break[2]
        watch = "Real only if OI turns up and the price holds beyond the old " + ("high." if new_high else "low.")
        add(False, fake_break[2])
    elif new_high or new_low:
        add(od > 0, f"New {'high' if new_high else 'low'} of the last {len(pts)} periods "
                    + ("WITH open interest rising: a breakout with new positions behind it." if od > 0 else
                       "with open interest flat: not confirmed yet."))
    if taker is not None:
        side = "buyers" if taker >= TAKER_BUY else "sellers" if taker <= TAKER_SELL else None
        if side and ((side == "sellers" and pd > 0) or (side == "buyers" and pd < 0)):
            add(False, f"Market orders are mostly {side.upper()} (buy/sell {taker:.2f}) yet the price went "
                       f"{'UP' if pd > 0 else 'DOWN'}: a big {'buyer' if pd > 0 else 'seller'} is absorbing them with "
                       f"limit orders (often {'bullish' if pd > 0 else 'bearish'}), or spot is leading.")
        else:
            add(None if side is None else True,
                f"Taker flow {taker:.2f} (market buys ÷ sells): " + (f"{side} are in a hurry, with the move."
                                                                     if side else "balanced, nobody in a hurry."))
    if crowd is not None:
        lean = "LONG" if crowd >= CROWD_LONG else "SHORT" if crowd <= CROWD_SHORT else None
        moved = None if crowd_then is None else crowd - crowd_then
        txt = f"Crowd: {crowd:.0f}% of all accounts are long" + (f" ({moved:+.1f} pts)" if moved is not None else "")
        if lean:
            add(False, txt + f" → crowded {lean}. The crowd is usually the fuel for the next squeeze against it.")
        else:
            add(None, txt + " → not extreme.")
        if moved is not None and pd != 0 and abs(moved) >= 2 and (moved > 0) != (pd > 0):
            add(False, f"The crowd is {'buying the dip' if moved > 0 else 'shorting the rally'} ({moved:+.1f} pts while "
                       f"the price went {'down' if pd < 0 else 'up'}): the move tends to continue against them.")
    if gap is not None:
        if abs(gap) >= GAP:
            add(False, f"Top traders {top:.0f}% long vs the crowd {crowd:.0f}% ({gap:+.0f} pts): the big money leans "
                       f"{'MORE LONG' if gap > 0 else 'LESS LONG (more short)'} than the crowd. When they disagree, the "
                       "crowd's side is the one that usually gets squeezed.")
        else:
            add(None, f"Top traders {top:.0f}% long vs the crowd {crowd:.0f}%: close (under {GAP:g} pts apart).")
    if f is not None:
        if f >= FUND_HIGH:
            add(False, f"Funding {f:+.4f}% per period: longs pay {'a LOT ' if f >= FUND_VERY else ''}to hold. "
                       "Crowded long: a slip can cascade into long liquidations.")
        elif f <= FUND_NEG:
            add(False, f"Funding {f:+.4f}% per period: shorts pay {'a LOT ' if f <= FUND_VERY_NEG else ''}to hold. "
                       "Crowded short: a push up can cascade into short liquidations (squeeze).")
        else:
            add(None, f"Funding {f:+.4f}% per period: normal (the usual is about +0.01%).")

    # a trap needs the crowd crowded AND the big money (or the funding) against it: retail is long most of the time
    long_crowd = (crowd is not None and crowd >= CROWD_LONG and gap is not None and gap <= -GAP) or \
        (f is not None and f >= FUND_HIGH and (gap is None or gap <= 0))
    short_crowd = (crowd is not None and crowd <= CROWD_SHORT and gap is not None and gap >= GAP) or \
        (f is not None and f <= FUND_NEG and (gap is None or gap >= 0))
    if not fake_break and quad in ("new_longs", "build_up", "quiet", "price_only") and long_crowd:
        tag, tone, title = "LONG TRAP RISK", "warn", "The longs are crowded and the big money is not with them"
        why += " The crowd is heavily long (crowd %, funding) while top traders hold less: if the price slips, their " \
               "stops and liquidations can cascade down."
        watch = "A drop with OI falling = the longs giving up."
    elif not fake_break and quad in ("new_shorts", "build_up", "quiet", "price_only") and short_crowd:
        tag, tone, title = "SHORT SQUEEZE RISK", "warn", "The shorts are crowded and the big money is not with them"
        why += " The crowd leans short (crowd %, funding) while top traders hold more longs: a push up can trigger " \
               "short liquidations."
        watch = "A rise with OI falling and cyan diamonds = the squeeze."
    out.update(price_chg_pct=round(pc, 3), oi_chg_pct=round(oc, 3), price_thr=round(p_thr, 3), oi_thr=round(o_thr, 3),
               quadrant=quad, taker=None if taker is None else round(taker, 3), crowd_long_pct=crowd,
               crowd_chg=None if crowd is None or crowd_then is None else round(crowd - crowd_then, 2),
               top_long_pct=top, gap=None if gap is None else round(gap, 1), new_high=new_high, new_low=new_low,
               verdict=dict(tag=tag, tone=tone, title=title, why=why, watch=watch), checks=checks,
               series={k: [p[k] for p in pts] for k in ("price", "oi", "crowd", "top")} | {
                   "taker": [p["taker"] for p in pts if p["ts"] is not None],
                   "ts": [p["ts"] for p in pts]})
    return out


async def view(market, symbol: str, interval: str = "5m") -> dict:
    """The Crowd panel's answer for a coin and the chart's timeframe (1m reads the 5m totals)."""
    symbol = market.check_symbol(symbol)
    period = PERIOD_OF.get(interval)
    if period is None:
        raise ValueError(f"interval must be one of {', '.join(PERIOD_OF)}")
    data, kl, info = await asyncio.gather(market.trading_data(symbol, period), market.klines(symbol, period),
                                          market.info(symbol))
    out = analyse(data["rows"], kl, info["last"], info.get("open_interest"), info.get("funding_rate"), period)
    out.update(symbol=symbol, oi_usd=info.get("open_interest_usd"), next_funding=info.get("next_funding"),
               note="Binance futures totals (this exchange only, a few minutes behind). Open interest in contracts. "
                    "What the crowd DID, not what the price will do. Read-only, not advice.")
    return out
