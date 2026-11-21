"""Support and resistance per timeframe, and a trade plan from them (entry, stop, two targets), read-only.

A level is where many independent reasons for buyers or sellers to act sit at the same price ("confluence"). Each
source below adds candidate prices with a weight; candidates within a fraction of the ATR are merged into one ZONE,
whose score is the sum of its weights (one source type can only add so much). The sources, and why they matter:

  swing pivots      highs and lows the price turned at (a fractal: higher / lower than PIVOT_N candles each side).
                    The more turns at the same price and the more recent, the stronger.
  volume profile    the prices most volume traded at over the last PROFILE_N candles: the point of control (POC), the
                    edges of the value area (70% of the volume: VAH / VAL) and other high-volume nodes. Traders who
                    hold positions from there defend them.
  moving averages   EMA 20 / 50 / 200 of the closes: dynamic levels many traders and bots watch (200 the most).
  VWAP              the volume-weighted average price since the session start (UTC day; the week for 4h, the month
                    for 1d) and its 1 and 2 standard deviation bands: the reference price of the big desks.
  order book walls  resting liquidity from the Binance mainnet book, as the heatmap records it (asking for levels
                    starts recording the coin; it fills in over minutes, up to 24 h). A band counts by how long it was
                    a wall (pulled walls, spoofing, count little). Before any recording: one 1000-level snapshot,
                    which on BTC only reaches about 0.2% from the price.
  previous periods  the previous day's and week's high and low.
  round numbers     the nearest "big figures" (60,000 / 59,500 on BTC).

RSI (Wilder 14) is not a level: it says which side is stretched. Oversold (< 30) at a support, or overbought (> 70) at
a resistance, makes that level likelier to hold; a divergence (price makes a new low, RSI a higher low) too. It feeds
the BIAS, with the price against EMA 50 / 200, VWAP and the book's imbalance.

The PLAN for each side (`plan`): a LIMIT entry at the near edge of the nearest zone (top of a support for a long,
bottom of a resistance for a short), never a market order and never inside a zone. The stop sits beyond the zone's far
edge + STOP_ATR x ATR, at least max(1 x ATR(14), 0.5 x the next timeframe's typical candle) from the entry, and is
moved past the next zone when it would sit inside or just short of it. Targets at the near edge of the next opposing
zones. Fees from config (maker for the limit entry and targets, taker for the stop): a target whose NET reward:risk is
under MIN_RR is dropped; round-trip fees over FEE_SHARE of the risk make it "skip-fees" with no entry shown.

Each timeframe's verdict (`read_tf`): "chop" when the price is inside a zone or the nearest support and resistance
overlap; "no edge" when its side's zones did not hold at least EDGE_PTS points more often than a plain level in the
walk-forward check (few touches are flagged); else the plan. `cross_check` flags sequence conflicts between
timeframes, counter-trend plans (a higher timeframe oversold / overbought / diverging against it) and sums the
worst-case loss of plans in the same direction (one correlated position).

HONEST LIMITS: nobody can predict support and resistance perfectly; a level is a price where a reaction is more likely,
not certain. Every timeframe therefore also gets a walk-forward test over its own candles (`check`): how often the
nearest support / resistance (kline sources only: the book has no history) held when the price came back to it,
against a plain level at the same distance. Nothing here is advice, and nothing trades.
"""
import asyncio
import calendar
import math
import struct
import time

TIMEFRAMES = ("5m", "15m", "1h", "4h", "1d")
TF_S = {"1m": 60, "5m": 300, "15m": 900, "1h": 3600, "4h": 14_400, "1d": 86_400, "1w": 604_800}
PIVOT_N = 3                 # a swing high / low: the highest / lowest of PIVOT_N candles each side
PROFILE_N = 200             # the volume profile's candles
PROFILE_BINS = 80
VALUE_AREA = 0.70
CLUSTER_ATR = 0.30          # candidates closer than this x ATR are one zone
MAX_ZONE_ATR = 0.80         # ...and a zone is never wider than this x ATR
MIN_HALF_ATR = 0.08         # a zone is at least +-this x ATR wide
REACH_ATR = 10.0            # zones further than this x ATR from the price are left out
SHOW = 4                    # zones each side
STOP_ATR = 0.25             # the stop sits this x ATR beyond the zone
MIN_RR = 1.5                # a take-profit under this NET reward:risk (after fees) is dropped; none left: "wait"
FEE_SHARE = 0.20            # round-trip fees over this share of the risk: "skip-fees", no entry
FEES = {"maker": 0.0002, "taker": 0.0005}   # Binance USD-M regular; the bot passes config's [fees]
MIN_SL_ATR = 1.0            # the stop is at least max(this x ATR(14), HIGHER_RANGE x the next timeframe's candle)
HIGHER_RANGE = 0.5
HIGHER = {"1m": "5m", "5m": "15m", "15m": "1h", "1h": "4h", "4h": "1d", "1d": "1w"}
EDGE_PTS = 5                # a zone must hold this many points more often than a plain level, or: "no edge"
MIN_TOUCHES = 30            # fewer touches than this: the hold rate is flagged as unreliable
WALL_X = 4.0                # a book band at least this x the median band is a wall
TOP_WALLS = 6               # the biggest walls each side of the price count, no more
CAP = 3.0                   # one source type adds at most this to a zone's score
WEIGHTS = {"pivot": 1.0, "poc": 1.5, "va": 1.0, "hvn": 0.7, "ema20": 0.5, "ema50": 0.9, "ema200": 1.2, "vwap": 1.2,
           "vwap1": 0.5, "vwap2": 0.7, "wall": 1.8, "prev": 1.0, "round": 0.4}
BOOK_WEIGHT = {"1m": 1.0, "5m": 1.0, "15m": 0.9, "1h": 0.7, "4h": 0.45, "1d": 0.3}    # the book matters less higher up
PERSIST_S = {"1m": 1800, "5m": 3600, "15m": 3 * 3600, "1h": 6 * 3600, "4h": 24 * 3600, "1d": 24 * 3600}
CHECK_BARS = 160            # candles the walk-forward check starts from
CHECK_AHEAD = 24            # ...and how many it waits for the touch and the outcome
TTL_S = 20.0


# ---------------------------------------------------------------- indicators (candles: [t, o, h, l, c, vol, quote vol, taker buy])
def ema(vals: list[float], n: int) -> list[float]:
    a, e, out = 2 / (n + 1), None, []
    for v in vals:
        e = v if e is None else v * a + e * (1 - a)
        out.append(e)
    return out


def rsi(closes: list[float], n: int = 14) -> list[float | None]:
    """Wilder's RSI (the terminal chart's rsiOf)."""
    out: list[float | None] = [None] * len(closes)
    ag = al = 0.0
    for i in range(1, len(closes)):
        d = closes[i] - closes[i - 1]
        g, l = max(d, 0.0), max(-d, 0.0)
        if i <= n:
            ag += g / n
            al += l / n
            if i < n:
                continue
        else:
            ag = (ag * (n - 1) + g) / n
            al = (al * (n - 1) + l) / n
        out[i] = 100.0 if al == 0 else 100 - 100 / (1 + ag / al)
    return out


def atr(kl: list[list], n: int = 14) -> list[float]:
    out, a = [], None
    for i, k in enumerate(kl):
        tr = k[2] - k[3] if i == 0 else max(k[2] - k[3], abs(k[2] - kl[i - 1][4]), abs(k[3] - kl[i - 1][4]))
        a = tr if a is None else (a * (n - 1) + tr) / n
        out.append(a)
    return out


def session_start(t_ms: int, tf: str) -> int:
    """The VWAP's anchor for a candle: the UTC day (up to 1h), the week from Monday (4h) or the month (1d)."""
    day = t_ms // 86_400_000
    if tf == "4h":
        return (day - (day + 3) % 7) * 86_400_000             # 1970-01-01 was a Thursday
    if tf in ("1d", "1w"):
        tm = time.gmtime(t_ms / 1000)
        return calendar.timegm((tm.tm_year, tm.tm_mon, 1, 0, 0, 0)) * 1000
    return day * 86_400_000


def vwap(kl: list[list], tf: str) -> tuple[list[float], list[float]]:
    """The session VWAP and its volume-weighted standard deviation, candle by candle."""
    vw, sd, anchor = [], [], None
    pv = v = pv2 = 0.0
    for k in kl:
        a = session_start(k[0], tf)
        if a != anchor:
            anchor, pv, v, pv2 = a, 0.0, 0.0, 0.0
        tp = (k[2] + k[3] + k[4]) / 3
        pv, v, pv2 = pv + tp * k[5], v + k[5], pv2 + tp * tp * k[5]
        m = pv / v if v else k[4]
        vw.append(m)
        sd.append(math.sqrt(max(pv2 / v - m * m, 0.0)) if v else 0.0)
    return vw, sd


def pivots(kl: list[list], n: int = PIVOT_N) -> list[tuple[int, float, str]]:
    """Confirmed swing highs and lows: (index, price, 'high' | 'low')."""
    out = []
    for i in range(n, len(kl) - n):
        win = kl[i - n:i + n + 1]
        if kl[i][2] >= max(k[2] for k in win):
            out.append((i, kl[i][2], "high"))
        if kl[i][3] <= min(k[3] for k in win):
            out.append((i, kl[i][3], "low"))
    return out


def profile(kl: list[list], bins: int = PROFILE_BINS) -> dict | None:
    """Volume by price over the candles (each candle's quote volume spread evenly over its range): POC, VAH, VAL and
    the high-volume nodes (local peaks over 1.3x the average bin)."""
    if not kl:
        return None
    lo, hi = min(k[3] for k in kl), max(k[2] for k in kl)
    if hi <= lo:
        return None
    w = (hi - lo) / bins
    vol = [0.0] * bins
    for k in kl:
        a, b = int((k[3] - lo) / w), int((k[2] - lo) / w)
        a, b = min(max(a, 0), bins - 1), min(max(b, 0), bins - 1)
        share = k[6] / (b - a + 1)
        for j in range(a, b + 1):
            vol[j] += share
    mid = lambda j: lo + (j + 0.5) * w                                      # noqa: E731
    poc = max(range(bins), key=lambda j: vol[j])
    total, got, a, b = sum(vol), vol[poc], poc, poc
    while got < VALUE_AREA * total and (a > 0 or b < bins - 1):
        up = vol[b + 1] if b < bins - 1 else -1
        dn = vol[a - 1] if a > 0 else -1
        if up >= dn:
            b += 1
            got += up
        else:
            a -= 1
            got += dn
    avg = total / bins
    hvn = [mid(j) for j in range(1, bins - 1) if j != poc and vol[j] > 1.3 * avg and vol[j] >= vol[j - 1] and vol[j] >= vol[j + 1]]
    return {"poc": mid(poc), "vah": lo + (b + 1) * w, "val": lo + a * w, "hvn": hvn}


def round_levels(price: float, span: float) -> list[float]:
    """The big figures within +-span: the power of ten under 2% of the price, and its halves."""
    step = 10 ** math.floor(math.log10(max(price * 0.02, 1e-12)))
    step = step * 5 if price * 0.02 / step >= 5 else step
    first = math.floor((price - span) / step) * step
    return [first + i * step for i in range(int(2 * span / step) + 3) if abs(first + i * step - price) <= span]


def divergence(kl: list[list], r: list[float | None]) -> int:
    """+1: the last two swing lows are a lower low in price and a higher low in RSI (bullish); -1: the mirror at the
    highs (bearish); 0: none. Only pivots in the last 60 candles count."""
    pv = [p for p in pivots(kl) if p[0] >= len(kl) - 60 and r[p[0]] is not None]
    lows, highs = [p for p in pv if p[2] == "low"][-2:], [p for p in pv if p[2] == "high"][-2:]
    if len(lows) == 2 and lows[1][1] < lows[0][1] and r[lows[1][0]] > r[lows[0][0]] + 2:
        return 1
    if len(highs) == 2 and highs[1][1] > highs[0][1] and r[highs[1][0]] < r[highs[0][0]] - 2:
        return -1
    return 0


# ---------------------------------------------------------------- candidates and zones
def kline_candidates(kl: list[list], tf: str, upto: int | None = None) -> list[tuple[float, str, float, str]]:
    """(price, kind, weight, label) from the candles up to index `upto` (exclusive; all by default) only, so the
    walk-forward check never sees the future."""
    kl = kl[:upto] if upto is not None else kl
    if len(kl) < 30:
        return []
    out = []
    n = len(kl)
    for i, p, side in pivots(kl):
        age = (n - i) / n                                               # 0 newest .. 1 oldest
        out.append((p, "pivot", WEIGHTS["pivot"] * (1.2 - 0.6 * age), f"swing {side}"))
    vp = profile(kl[-PROFILE_N:])
    if vp:
        out += [(vp["poc"], "poc", WEIGHTS["poc"], "volume POC"), (vp["vah"], "va", WEIGHTS["va"], "value area high"),
                (vp["val"], "va", WEIGHTS["va"], "value area low")]
        out += [(p, "hvn", WEIGHTS["hvn"], "high-volume node") for p in vp["hvn"]]
    closes = [k[4] for k in kl]
    for m in (20, 50, 200):
        if n >= m:
            out.append((ema(closes, m)[-1], f"ema{m}", WEIGHTS[f"ema{m}"], f"EMA {m}"))
    vw, sd = vwap(kl, tf)
    out.append((vw[-1], "vwap", WEIGHTS["vwap"], "VWAP"))
    if sd[-1] > 0:
        for s, key in ((1, "vwap1"), (2, "vwap2")):
            out += [(vw[-1] + s * sd[-1], key, WEIGHTS[key], f"VWAP +{s}σ"), (vw[-1] - s * sd[-1], key, WEIGHTS[key], f"VWAP −{s}σ")]
    return out


def zones(cands: list[tuple[float, str, float, str]], price: float, a: float) -> list[dict]:
    """Merge candidates within CLUSTER_ATR x ATR into zones: {lo, hi, mid, score, strength 0..100, why, kinds}."""
    if a <= 0:
        return []
    weight_of = {}
    for c in cands:
        weight_of[c[3]] = max(weight_of.get(c[3], 0), c[2])
    near = sorted((c for c in cands if abs(c[0] - price) <= REACH_ATR * a), key=lambda c: c[0])
    groups: list[list] = []
    for c in near:
        if groups and c[0] - groups[-1][-1][0] <= CLUSTER_ATR * a and c[0] - groups[-1][0][0] <= MAX_ZONE_ATR * a:
            groups[-1].append(c)
        else:
            groups.append([c])
    out = []
    for g in groups:
        by: dict[str, float] = {}
        for c in g:
            by[c[1]] = by.get(c[1], 0.0) + c[2]
        score = sum(min(v, CAP) for v in by.values())
        lo, hi = min(c[0] for c in g), max(c[0] for c in g)
        mid = sum(c[0] * c[2] for c in g) / sum(c[2] for c in g)
        half_w = MIN_HALF_ATR * a
        lo, hi = min(lo, mid - half_w), max(hi, mid + half_w)
        labels: dict[str, int] = {}
        for c in g:
            labels[c[3]] = labels.get(c[3], 0) + 1
        wall_usd = sum(c[4] for c in g if len(c) > 4)
        why = [(f"{k} ×{v}" if v > 1 else k) + (f" (${wall_usd / 1e6:.1f}M)" if k.endswith("wall") else "")
               for k, v in sorted(labels.items(), key=lambda kv: (-weight_of.get(kv[0], 0) * kv[1]))]
        out.append({"lo": lo, "hi": hi, "mid": mid, "score": round(score, 2), "wall_usd": round(wall_usd),
                    "strength": round(100 * (1 - math.exp(-score / 3))), "why": why, "kinds": sorted(by)})
    return out


def split(zs: list[dict], price: float, min_strength: int = 25) -> tuple[list[dict], list[dict]]:
    """Supports (below the price, nearest first) and resistances (above). A zone the price sits in counts as both."""
    keep = [z for z in zs if z["strength"] >= min_strength]
    sup = sorted((z for z in keep if z["lo"] <= price), key=lambda z: -z["hi"])
    res = sorted((z for z in keep if z["hi"] >= price), key=lambda z: z["lo"])
    return sup[:SHOW], res[:SHOW]


def typical_range(kl: list[list] | None, n: int = 50) -> float | None:
    """The median high-low range of the last n closed candles (the forming one left out)."""
    if not kl or len(kl) < 3:
        return None
    r = sorted(k[2] - k[3] for k in kl[-n - 1:-1])
    return r[len(r) // 2] if r else None


def min_stop(a: float, higher_range: float | None) -> float:
    """The smallest stop distance: max(MIN_SL_ATR x ATR(14) here, HIGHER_RANGE x the next timeframe's typical candle)."""
    return max(MIN_SL_ATR * a, HIGHER_RANGE * (higher_range or 0.0))


def net_rr(entry: float, stop: float, tp: float, fees: dict, market: bool = False) -> float:
    """Reward:risk AFTER fees, per unit: the entry pays maker (limit) or taker (market), the take-profit maker (a
    resting limit), the stop taker (a stop-market). Reward = move to TP - entry fee - TP fee; risk = move to the stop
    + entry fee + stop fee."""
    f_in = fees["taker"] if market else fees["maker"]
    risk = abs(entry - stop) + entry * f_in + stop * fees["taker"]
    gain = abs(tp - entry) - entry * f_in - tp * fees["maker"]
    return gain / risk if risk > 0 else 0.0


def _name(z: dict, sup: list[dict], res: list[dict]) -> str:
    for tag, lst in (("S", sup), ("R", res)):
        for i, x in enumerate(lst):
            if x is z:
                return f"{tag}{i + 1}"
    return "zone"


def plan(side: str, price: float, sup: list[dict], res: list[dict], a: float, min_sl: float | None = None,
         fees: dict | None = None) -> dict:
    """Entry, stop and up to two targets for one side, read-only (nothing here places an order).

    status: "ok" (a plan), "chop" (the price is inside a zone: no entry in the middle of one), "skip-fees" (the
    round-trip fees are over FEE_SHARE of the risk: no entry shown), "wait" (no zone, nothing to aim at, or no target
    with a net reward:risk of MIN_RR). Rules:
      entry  a LIMIT at the near edge of the nearest zone on its side (top of a support, bottom of a resistance);
             never a market order, never inside a zone.
      stop   beyond the zone's FAR edge + STOP_ATR x ATR, at least `min_sl` from the entry, and never inside or just
             short of the next zone beyond (it is then moved past that one too).
      fees   maker for the limit entry and the take-profits, taker for the stop (`fees` = {"maker", "taker"}).
      TPs    at the near edge of the next opposing zones (before the level); one under MIN_RR net is dropped."""
    long = side == "long"
    fees = fees or FEES
    min_sl = max(min_sl or 0.0, 0.0)
    base = sup if long else res
    out = {"side": side, "ok": False, "type": "limit"}
    if not base:
        return dict(out, status="wait", why=f"no {'support' if long else 'resistance'} zone in reach")
    z = base[0]
    if z["lo"] <= price <= z["hi"]:
        return dict(out, status="chop", why=f"price inside the zone {z['lo']:.6g}–{z['hi']:.6g}: no entry in its middle")
    buf = STOP_ATR * a
    entry = z["hi"] if long else z["lo"]
    stop = z["lo"] - buf if long else z["hi"] + buf
    if abs(entry - stop) < min_sl:
        stop = entry - min_sl if long else entry + min_sl
    moved = []
    for nz in base[1:]:                         # not inside, nor just short of, the next level beyond
        if (stop <= nz["hi"] + buf) if long else (stop >= nz["lo"] - buf):
            stop = min(stop, nz["lo"] - buf) if long else max(stop, nz["hi"] + buf)
            moved.append(_name(nz, sup, res))
        else:
            break
    risk = abs(entry - stop)
    fee_rt = entry * fees["maker"] + stop * fees["taker"]           # the losing round trip: maker in, taker out
    zone = {"name": _name(z, sup, res), "lo": z["lo"], "hi": z["hi"], "score": round(z.get("score", 0.0), 2),
            "strength": z["strength"], "why": z.get("why", [])[:3]}
    dist = entry - price
    out.update(zone=zone, min_sl=min_sl, risk_pts=risk, fee_rt_pct=round(fee_rt / entry * 100, 4),
               fee_share=round(fee_rt / risk, 3) if risk else None,
               dist_pts=dist, dist_pct=round(dist / price * 100, 3),
               fill=f"fills only if price {'drops' if dist < 0 else 'rallies'} {dist / price * 100:+.2f}% to {entry:.6g}")
    if risk <= 0 or fee_rt > FEE_SHARE * risk:
        return dict(out, status="skip-fees",
                    why=f"round-trip fees {fee_rt / entry * 100:.3f}% are {fee_rt / risk * 100 if risk else 999:.0f}% of the "
                        f"{risk / entry * 100:.3f}% risk (over {FEE_SHARE * 100:.0f}%): no entry",
                    risk_pts=risk, **{k: None for k in ("entry", "stop", "tp1", "tp2")})
    goal = [g for g in (res if long else sup)
            if ((g["lo"] > entry and g["lo"] > price) if long else (g["hi"] < entry and g["hi"] < price))]
    goal.sort(key=lambda g: g["lo"] if long else -g["hi"])
    tps, dropped = [], []
    for g in goal[:3]:
        tp = g["lo"] if long else g["hi"]                              # the near edge: before the level
        rr = net_rr(entry, stop, tp, fees)
        (tps if rr >= MIN_RR else dropped).append((tp, rr, _name(g, sup, res)))
        if len(tps) == 2:
            break
    out.update(entry=entry, stop=stop, stop_moved_past=moved, risk_pct=round((risk + fee_rt) / entry * 100, 3),
               tps_dropped=[{"tp": t, "rr": round(r, 2), "at": n} for t, r, n in dropped])
    if not tps:
        best = max((r for _, r, _ in dropped), default=None)
        return dict(out, status="wait", tp1=None, tp2=None,
                    why=(f"no {'resistance' if long else 'support'} zone to aim at" if best is None else
                         f"best net reward:risk {best:.2f} after fees is under {MIN_RR}: wait"))
    (tp1, rr1, n1), second = tps[0], (tps[1] if len(tps) > 1 else None)
    out.update(status="ok", ok=True, tp1=tp1, tp2=second[0] if second else None, tp1_at=n1,
               tp2_at=second[2] if second else None, rr=round(rr1, 2), rr2=round(second[1], 2) if second else None,
               rr_gross=round(abs(tp1 - entry) / risk, 2))
    out["why"] = (f"{'buy' if long else 'sell'} limit at the {'top' if long else 'bottom'} of {zone['name']} "
                  f"({z['lo']:.6g}–{z['hi']:.6g}, strength {z['strength']}: {', '.join(z.get('why', [])[:3])})")
    return out


def bias(price: float, closes: list[float], r: float | None, vw: float, div: int, imb: float | None) -> tuple[int, list[str]]:
    """-6 .. +6 and the reasons: price vs EMA 50, EMA 50 vs 200, price vs VWAP, RSI, divergence, book imbalance."""
    s, why = 0, []
    e50 = ema(closes, 50)[-1] if len(closes) >= 50 else None
    e200 = ema(closes, 200)[-1] if len(closes) >= 200 else None
    if e50 is not None:
        s += 1 if price > e50 else -1
        why.append(f"price {'above' if price > e50 else 'below'} EMA 50")
    if e50 is not None and e200 is not None:
        s += 1 if e50 > e200 else -1
        why.append(f"EMA 50 {'over' if e50 > e200 else 'under'} EMA 200")
    s += 1 if price > vw else -1
    why.append(f"{'above' if price > vw else 'below'} VWAP")
    if r is not None:
        if r >= 60 or r <= 40:
            s += 1 if r >= 60 else -1
        why.append(f"RSI {r:.0f}" + (" overbought" if r > 70 else " oversold" if r < 30 else ""))
    if div:
        s += div
        why.append("bullish RSI divergence" if div > 0 else "bearish RSI divergence")
    if imb is not None and abs(imb) >= 0.2:
        s += 1 if imb > 0 else -1
        why.append(f"book {'bids' if imb > 0 else 'asks'} heavier ({imb:+.2f})")
    return s, why


def check(kl: list[list], tf: str) -> dict:
    """Walk-forward test of the kline-only levels over the last CHECK_BARS candles: from each start, the nearest
    support (resistance) zone the price comes back to within CHECK_AHEAD candles HELD when the price then moved 1 ATR
    away from it before closing 0.5 ATR through it, and BROKE otherwise (unresolved touches are not counted). Events
    do not overlap. The baseline, per side: a plain level 1 ATR away, same rules (a zone is only worth more than
    a ruler if it holds more often than that)."""
    n = len(kl)
    a_s = atr(kl)
    res = {"sup": [0, 0], "res": [0, 0], "base_sup": [0, 0], "base_res": [0, 0]}

    def outcome(j0: int, lo: float, hi: float, long: bool, a: float) -> tuple[int, str | None]:
        """From candle j0: (the candle it was decided at, 'held' | 'broke' | None)."""
        touched = False
        for j in range(j0, min(n, j0 + CHECK_AHEAD)):
            h, l, c = kl[j][2], kl[j][3], kl[j][4]
            if not touched:
                touched = l <= hi if long else h >= lo
                if not touched:
                    continue
            if (c < lo - 0.5 * a) if long else (c > hi + 0.5 * a):
                return j, "broke"
            if (h >= hi + a) if long else (l <= lo - a):
                return j, "held"
        return j0, None

    for key, long in (("sup", True), ("res", False)):
        i = max(60, n - CHECK_BARS)
        while i < n - 2:
            price, a = kl[i - 1][4], a_s[i - 1]
            sup, rs = split(zones(kline_candidates(kl, tf, i), price, a), price)
            z = (sup if long else rs)
            z = [x for x in z if not (x["lo"] <= price <= x["hi"])]       # an untouched zone, not one the price is in
            if not z:
                i += 1
                continue
            j, out = outcome(i, z[0]["lo"], z[0]["hi"], long, a)
            if out:
                res[key][0 if out == "held" else 1] += 1
            lvl = price - a if long else price + a                          # the baseline: no confluence, 1 ATR away
            _, b = outcome(i, lvl, lvl, long, a)
            if b:
                res["base_" + key][0 if b == "held" else 1] += 1
            i = j + 1 if out else i + 1
    pct = lambda h_b: round(100 * h_b[0] / sum(h_b)) if sum(h_b) else None    # noqa: E731
    return {"support_held": pct(res["sup"]), "support_n": sum(res["sup"]), "resistance_held": pct(res["res"]),
            "resistance_n": sum(res["res"]), "plain_support_held": pct(res["base_sup"]),
            "plain_resistance_held": pct(res["base_res"]), "plain_n": sum(res["base_sup"]) + sum(res["base_res"]),
            "plain_support_n": sum(res["base_sup"]), "plain_resistance_n": sum(res["base_res"]),
            "bars": min(CHECK_BARS, n)}


# ---------------------------------------------------------------- the order book
def book_candidates(bands: dict[float, tuple[float, float]], tf: str, label: str, price: float) -> list[tuple]:
    """The TOP_WALLS biggest walls each side from {band price: (average $, share of the time it was a wall 0..1)}:
    (price, "wall", weight, label, $)."""
    if not bands:
        return []
    usd = sorted(v[0] for v in bands.values() if v[0] > 0)
    if len(usd) < 8:
        return []
    med = usd[len(usd) // 2]
    big = [(p, u, h) for p, (u, h) in bands.items() if med > 0 and u >= WALL_X * med]
    out = []
    for side in (lambda p: p < price, lambda p: p >= price):
        for p, u, held in sorted((x for x in big if side(x[0])), key=lambda x: -x[1] * (0.35 + 0.65 * x[2]))[:TOP_WALLS]:
            size = min(math.log(u / med, WALL_X), 2.5)                     # 1 at WALL_X x median, more for bigger
            w = WEIGHTS["wall"] * BOOK_WEIGHT.get(tf, 0.5) * size * (0.35 + 0.65 * held)
            out.append((p, "wall", w, label, u))
    return out


def snapshot_bands(depth: dict, step: float) -> dict[float, tuple[float, float]]:
    """One book snapshot in bands of `step`: {band mid: ($, 0.5)} (a snapshot cannot say how long a wall held)."""
    acc: dict[int, float] = {}
    for p, q in depth.get("bids", []) + depth.get("asks", []):
        acc[int(p // step)] = acc.get(int(p // step), 0.0) + p * q
    return {(b + 0.5) * step: (u, 0.5) for b, u in acc.items()}


def recorded_bands(rec, window_s: float, now: float) -> dict[float, tuple[float, float]]:
    """The heatmap recorder's columns over the last window_s: {band mid: (average $, share of columns it was a wall)}."""
    cols = [c for c in getattr(rec, "cols", ()) if c[0] >= now - window_s]
    step = getattr(rec, "step", None)
    if not cols or not step:
        return {}
    tot: dict[int, float] = {}
    wall: dict[int, int] = {}
    for _, lo, col, _ in cols:
        vals = struct.unpack(f"<{len(col) // 2}e", col)
        nz = sorted(v for v in vals if v > 0)
        med = nz[len(nz) // 2] if nz else 0.0
        for i, v in enumerate(vals):
            if v > 0:
                tot[lo + i] = tot.get(lo + i, 0.0) + v * 1000.0
                if med and v >= WALL_X * med:
                    wall[lo + i] = wall.get(lo + i, 0) + 1
    n = len(cols)
    return {(b + 0.5) * step: (u / n, wall.get(b, 0) / n) for b, u in tot.items()}


def prev_candidates(daily: list[list] | None, weekly: list[list] | None, tf: str) -> list[tuple[float, str, float, str]]:
    out = []
    if daily and len(daily) >= 2 and tf in ("1m", "5m", "15m", "1h", "4h"):
        y = daily[-2]
        out += [(y[2], "prev", WEIGHTS["prev"], "previous day high"), (y[3], "prev", WEIGHTS["prev"], "previous day low")]
    if weekly and len(weekly) >= 2 and tf in ("1h", "4h", "1d"):
        y = weekly[-2]
        out += [(y[2], "prev", WEIGHTS["prev"] * 1.2, "previous week high"),
                (y[3], "prev", WEIGHTS["prev"] * 1.2, "previous week low")]
    return out


def edge(chk: dict | None, long: bool) -> dict:
    """The walk-forward gate for one side: the zone's hold rate against a plain level's (same rules, 1 ATR away),
    and the sample sizes. edge: held >= plain + EDGE_PTS; few: under MIN_TOUCHES touches."""
    chk = chk or {}
    k = "support" if long else "resistance"
    held, plain = chk.get(f"{k}_held"), chk.get(f"plain_{k}_held")
    n, pn = chk.get(f"{k}_n") or 0, chk.get(f"plain_{k}_n") or 0
    return {"held": held, "plain": plain, "n": n, "plain_n": pn,
            "edge": held is not None and plain is not None and held - plain >= EDGE_PTS, "few": n < MIN_TOUCHES}


def verdict(price: float, sup: list[dict], res: list[dict], lp: dict, sp: dict, pick: dict | None,
            chk: dict | None) -> dict:
    """The timeframe's plan as shown: chop (price inside a zone, or the nearest support and resistance overlap),
    else the lean's plan (skip-fees / wait / ok), an "ok" one turned "no edge" by the walk-forward gate."""
    inside = [z for z in sup[:1] + res[:1] if z["lo"] <= price <= z["hi"]]
    overlap = bool(sup and res and sup[0] is not res[0] and sup[0]["hi"] >= res[0]["lo"])
    if inside or overlap:                       # chop: no trade on this timeframe, whatever the lean
        z = inside[0] if inside else None
        v = {"side": None, "ok": False, "status": "chop",
             "why": (f"price inside the zone {z['lo']:.6g}–{z['hi']:.6g}" if z else
                     f"support {sup[0]['lo']:.6g}–{sup[0]['hi']:.6g} and resistance "
                     f"{res[0]['lo']:.6g}–{res[0]['hi']:.6g} overlap") + ": chop / no trade"}
    elif pick is None:
        both = lp.get("status") == sp.get("status") == "skip-fees"
        v = {"side": None, "ok": False, "status": "skip-fees" if both else "wait",
             "why": lp["why"] if both else "no clear lean"}
    else:
        v = dict(pick, flags=[])
        if v["status"] == "ok":
            g = edge(chk, pick["side"] == "long")
            v["edge"] = g
            if not g["edge"]:
                v.update(status="no edge", ok=False)
                v["flags"].append(
                    f"no edge: {'supports' if pick['side'] == 'long' else 'resistances'} held "
                    f"{'—' if g['held'] is None else str(g['held']) + '%'} vs plain "
                    f"{'—' if g['plain'] is None else str(g['plain']) + '%'} (needs +{EDGE_PTS})")
            if g["few"]:
                v["flags"].append(f"only {g['n']} touches (< {MIN_TOUCHES}): the hold rate is unreliable")
    return v


def read_tf(tf: str, kl: list[list], price: float, extra: list, imb: float | None, checked: dict | None = None,
            higher_range: float | None = None, fees: dict | None = None) -> dict:
    """One timeframe: zones, supports, resistances, RSI, bias, both plans, the walk-forward check (`checked`: one
    already run on these closed candles) and the timeframe's verdict in plan["status"]: ok | no edge | chop |
    skip-fees | wait. `higher_range`: the next timeframe's typical candle range (for the minimum stop)."""
    closes = [k[4] for k in kl]
    a = atr(kl)[-1]
    r = rsi(closes)
    vw, sd = vwap(kl, tf)
    cands = kline_candidates(kl, tf) + extra + [(p, "round", WEIGHTS["round"], "round number")
                                                for p in round_levels(price, REACH_ATR * a)]
    sup, res = split(zones(cands, price, a), price)
    div = divergence(kl, r)
    b, why = bias(price, closes, r[-1], vw[-1], div, imb)
    min_sl = min_stop(a, higher_range)
    lp, sp = plan("long", price, sup, res, a, min_sl, fees), plan("short", price, sup, res, a, min_sl, fees)
    side = "long" if b >= 2 else "short" if b <= -2 else None
    near_strong = lambda zs: any(z["strength"] >= 60 and min(abs(price - z["lo"]), abs(price - z["hi"])) <= a  # noqa: E731
                                 or z["lo"] <= price <= z["hi"] for z in zs[:1])
    if side == "short" and r[-1] is not None and r[-1] < 30 and near_strong(sup):
        why.append("oversold right at a strong support: no short into it")
        side = None
    elif side == "long" and r[-1] is not None and r[-1] > 70 and near_strong(res):
        why.append("overbought right at a strong resistance: no long into it")
        side = None
    pick = lp if side == "long" else sp if side == "short" else None
    if r[-1] is not None and sup and r[-1] < 30 and price - sup[0]["hi"] <= a and not side:
        pick, side = lp, "long (bounce)"                                   # against the trend: says so
        why.append("oversold at a support")
    if r[-1] is not None and res and r[-1] > 70 and res[0]["lo"] - price <= a and not side:
        pick, side = sp, "short (fade)"
        why.append("overbought at a resistance")
    chk = checked if checked is not None else check(kl[:-1], tf)
    v = verdict(price, sup, res, lp, sp, pick, chk)
    e = {m: ema(closes, m)[-1] for m in (20, 50, 200) if len(closes) >= m}
    return {"tf": tf, "price": price, "atr": a, "min_sl": min_sl, "rsi": round(r[-1], 1) if r[-1] is not None else None,
            "divergence": div, "vwap": vw[-1], "vwap_sd": sd[-1], "ema": {str(k): v for k, v in e.items()}, "bias": b,
            "bias_why": why, "lean": side or "neutral", "supports": sup, "resistances": res, "long": lp, "short": sp,
            "plan": v, "check": chk}


def cross_check(frames: list[dict]) -> list[str]:
    """Across timeframes (lowest first): flags each plan with an entry for a SEQUENCE CONFLICT (another plan's entry
    lies past its stop, so it is stopped out before that one fills) and COUNTER-TREND (a higher timeframe is
    oversold / overbought or diverges against it). Returns the header lines: plans in the same direction are one
    correlated position, with their combined worst-case loss."""
    live = [f for f in frames if (f.get("plan") or {}).get("status") in ("ok", "no edge")]
    for f in live:
        f["plan"].setdefault("flags", [])
    for x in live:
        px_, long = x["plan"], x["plan"]["side"] == "long"
        for y in live:
            if y is x:
                continue
            e = y["plan"]["entry"]
            if (e <= px_["stop"]) if long else (e >= px_["stop"]):
                px_["flags"].append(f"sequence conflict: stopped at {px_['stop']:.6g} before the {y['tf']} entry "
                                    f"{e:.6g} fills")
                y["plan"]["flags"].append(f"sequence conflict: the {x['tf']} plan is stopped at {px_['stop']:.6g} "
                                          f"before this entry fills")
    order = {f["tf"]: i for i, f in enumerate(frames)}
    for x in live:
        long, why = x["plan"]["side"] == "long", []
        for h in frames:
            if order[h["tf"]] <= order[x["tf"]]:
                continue
            r, d = h.get("rsi"), h.get("divergence") or 0
            if r is not None and (r > 70 if long else r < 30):
                why.append(f"{h['tf']} RSI {r} {'overbought' if long else 'oversold'}")
            if (d < 0) if long else (d > 0):
                why.append(f"{h['tf']} {'bear' if long else 'bull'} divergence")
        if why:
            x["plan"]["flags"].append(f"counter-trend: {', '.join(why)} against this {'long' if long else 'short'}")
    out = []
    for side in ("long", "short"):
        same = [f for f in live if f["plan"]["side"] == side]
        if len(same) >= 2:
            worst = sum(f["plan"]["risk_pct"] for f in same)
            out.append(f"{len(same)} plans {side} ({', '.join(f['tf'] for f in same)}) = one position; combined "
                       f"worst-case loss = {worst:.2f}% (each stop incl. fees, as % of an equal-size position)")
    return out


class Levels:
    """The answers for /api/market/levels, cached TTL_S per coin. `heat`: the dashboard's Heatmap (or None), whose
    recorded book is used when it holds the coin."""

    def __init__(self, market, heat_ref=lambda: None, clock=time.time, fees: dict | None = None):
        self.market, self.heat_ref, self.clock = market, heat_ref, clock
        self.fees = dict(fees or FEES)
        self.cache: dict[str, tuple[float, dict]] = {}
        self.checks: dict[tuple, tuple[int, dict]] = {}       # (coin, tf) -> (last closed candle, its check)
        self.lock = asyncio.Lock()

    async def view(self, sym: str, tfs=TIMEFRAMES) -> dict:
        sym = self.market.check_symbol(sym)
        hit = self.cache.get(sym)
        if hit and self.clock() - hit[0] < TTL_S:
            return hit[1]
        async with self.lock:
            hit = self.cache.get(sym)
            if hit and self.clock() - hit[0] < TTL_S:
                return hit[1]
            body = await self._build(sym, tfs)
            self.cache[sym] = (self.clock(), body)
            if len(self.cache) > 20:
                self.cache.pop(min(self.cache, key=lambda s: self.cache[s][0]))
            return body

    async def _build(self, sym: str, tfs) -> dict:
        need = sorted(set(tfs) | {"1d", "1w"} | {HIGHER[t] for t in tfs if t in HIGHER})
        got = await asyncio.gather(*(self.market.klines(sym, tf) for tf in need), return_exceptions=True)
        kls = {tf: g for tf, g in zip(need, got) if not isinstance(g, BaseException)}
        if not kls:
            raise ValueError(f"no candles for {sym}: {got[0]}")
        price = next(kls[tf][-1][4] for tf in need if tf in kls)
        try:
            depth = await self.market.depth(sym, 1000)
        except Exception:
            depth = None
        heat = self.heat_ref()
        rec = None
        if heat is not None:                     # record this coin's book (the 1000-level snapshot reaches ~0.2% on BTC)
            try:
                rec = heat.want(sym)
            except Exception:
                rec = heat.rec.get(sym)
        imb, book_src = None, "none"
        if depth and depth.get("bids") and depth.get("asks"):
            mid = (depth["bids"][0][0] + depth["asks"][0][0]) / 2
            price = mid
            b = sum(p * q for p, q in depth["bids"] if p >= mid * 0.995)
            s = sum(p * q for p, q in depth["asks"] if p <= mid * 1.005)
            imb = (b - s) / (b + s) if b + s else None
            book_src = "snapshot"
        now = self.clock()
        out = {"symbol": sym, "price": price, "time": now, "frames": [], "book": book_src,
               "note": "Confluence of swing pivots, volume profile, EMA 20/50/200, VWAP and its bands, order-book "
                       "walls, previous day/week highs and lows and round numbers. Likelier reaction prices, not "
                       "certainties; read-only, not advice: nothing here places an order."}
        for tf in tfs:
            kl = kls.get(tf)
            if not kl or len(kl) < 60:
                continue
            a = atr(kl)[-1]
            step = max(a * 0.15, price * 1e-5)
            bands, label = {}, "book wall"
            if rec is not None and getattr(rec, "cols", None):
                bands = recorded_bands(rec, PERSIST_S.get(tf, 3600), now)
                label, out["book"] = "heatmap wall", "heatmap"              # at the heatmap's own band height
            if not bands and depth:
                bands = snapshot_bands(depth, step)
            extra = book_candidates(bands, tf, label, price) + prev_candidates(kls.get("1d"), kls.get("1w"), tf)
            c = self.checks.get((sym, tf))
            if c is None or c[0] != kl[-2][0]:                              # the check changes once a candle closes
                c = self.checks[(sym, tf)] = (kl[-2][0], await asyncio.to_thread(check, kl[:-1], tf))
            out["frames"].append(read_tf(tf, kl, price, extra, imb, c[1],
                                         higher_range=typical_range(kls.get(HIGHER.get(tf, ""))), fees=self.fees))
        out["warnings"] = cross_check(out["frames"])
        out["fees"] = self.fees
        return out
