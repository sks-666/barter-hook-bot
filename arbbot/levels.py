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

The PLAN for each side: long from the nearest support (a limit at its top, or now when the price is inside it), the
stop under the zone by STOP_ATR x ATR, target 1 at the nearest resistance, target 2 at the next one; short is the
mirror. A side whose reward:risk at target 1 is under MIN_RR is marked "wait".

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
MIN_RR = 1.5                # a plan under this reward:risk at target 1 is "wait"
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


def plan(side: str, price: float, sup: list[dict], res: list[dict], a: float) -> dict:
    """Entry, stop and two targets for one side from the zones."""
    long = side == "long"
    base = sup if long else res
    goal = [z for z in (res if long else sup) if (z["lo"] > price if long else z["hi"] < price)]
    if not base:
        return {"side": side, "ok": False, "why": f"no {'support' if long else 'resistance'} zone in reach"}
    in_half = lambda z: (z["lo"] <= price <= (z["lo"] + z["hi"]) / 2) if long else ((z["lo"] + z["hi"]) / 2 <= price <= z["hi"])  # noqa: E731
    base = [z for z in base if not (z["lo"] <= price <= z["hi"]) or in_half(z)]   # inside a zone: its near half only
    if not base:
        return {"side": side, "ok": False, "why": f"no {'support' if long else 'resistance'} zone in reach"}
    z = base[0]
    inside = z["lo"] <= price <= z["hi"]
    entry = price if inside else (z["hi"] if long else z["lo"])
    stop = z["lo"] - STOP_ATR * a if long else z["hi"] + STOP_ATR * a
    goal = [g for g in goal if (g["lo"] > entry if long else g["hi"] < entry)]
    if not goal:
        return {"side": side, "ok": False, "entry": entry, "stop": stop,
                "why": f"no {'resistance' if long else 'support'} zone to aim at"}
    tp1 = goal[0]["lo"] if long else goal[0]["hi"]
    tp2 = (goal[1]["lo"] if long else goal[1]["hi"]) if len(goal) > 1 else entry + 2 * (tp1 - entry)
    risk = abs(entry - stop)
    rr = abs(tp1 - entry) / risk if risk else 0.0
    out = {"side": side, "entry": entry, "type": "market" if inside else "limit", "stop": stop, "tp1": tp1, "tp2": tp2,
           "rr": round(rr, 2), "rr2": round(abs(tp2 - entry) / risk, 2) if risk else 0.0,
           "risk_pct": round(risk / entry * 100, 3), "zone": z["strength"], "ok": rr >= MIN_RR}
    out["why"] = (f"{'buy' if long else 'sell'} {'now, inside' if inside else 'at the edge of'} the "
                  f"{'support' if long else 'resistance'} zone (strength {z['strength']}: {', '.join(z['why'][:3])})")
    if not out["ok"]:
        out["why"] += f"; reward:risk {rr:.2f} is under {MIN_RR}: wait"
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


def read_tf(tf: str, kl: list[list], price: float, extra: list, imb: float | None, checked: dict | None = None) -> dict:
    """One timeframe: zones, supports, resistances, RSI, bias, both plans and the walk-forward check (`checked`: one
    already run on these closed candles)."""
    closes = [k[4] for k in kl]
    a = atr(kl)[-1]
    r = rsi(closes)
    vw, sd = vwap(kl, tf)
    cands = kline_candidates(kl, tf) + extra + [(p, "round", WEIGHTS["round"], "round number")
                                                for p in round_levels(price, REACH_ATR * a)]
    sup, res = split(zones(cands, price, a), price)
    div = divergence(kl, r)
    b, why = bias(price, closes, r[-1], vw[-1], div, imb)
    lp, sp = plan("long", price, sup, res, a), plan("short", price, sup, res, a)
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
    e = {m: ema(closes, m)[-1] for m in (20, 50, 200) if len(closes) >= m}
    return {"tf": tf, "price": price, "atr": a, "rsi": round(r[-1], 1) if r[-1] is not None else None, "divergence": div,
            "vwap": vw[-1], "vwap_sd": sd[-1], "ema": {str(k): v for k, v in e.items()}, "bias": b, "bias_why": why,
            "lean": side or "neutral", "supports": sup, "resistances": res, "long": lp, "short": sp,
            "plan": pick if pick and pick.get("ok") else None, "check": checked if checked is not None else check(kl[:-1], tf)}


class Levels:
    """The answers for /api/market/levels, cached TTL_S per coin. `heat`: the dashboard's Heatmap (or None), whose
    recorded book is used when it holds the coin."""

    def __init__(self, market, heat_ref=lambda: None, clock=time.time):
        self.market, self.heat_ref, self.clock = market, heat_ref, clock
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
        need = sorted(set(tfs) | {"1d", "1w"})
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
                       "certainties; read-only, not advice."}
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
            out["frames"].append(read_tf(tf, kl, price, extra, imb, c[1]))
        return out
