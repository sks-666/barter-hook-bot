"""Replay the support & resistance plans (arbbot/levels.py) over recorded candles and report, per timeframe, how the
plans would have done: how many filled, how many won, the average NET R after fees, and the max adverse excursion.

    .venv/bin/python scripts/levels_backtest.py                       # BTCUSDT, 5m 15m 1h 4h 1d, the last 300 candles
    .venv/bin/python scripts/levels_backtest.py --symbol ETHUSDT --bars 500 --tf 1h,4h
    .venv/bin/python scripts/levels_backtest.py --fetch               # download / top up the candles first (public API)

It READS candles from data/klines/futures-<SYMBOL>-<tf>.csv (the same cache the swing kit uses; --fetch fills it from
Binance's public klines, no key). It never trades, and it is a report only: nothing here tunes the parameters.

How a plan is replayed, candle by candle (only what was known at each close is used):
  * at the close of candle i, read_tf() on the last 300 candles gives the timeframe's verdict; only "ok" plans are
    traded (--with-no-edge adds the "no edge" ones, reported apart)
  * the limit entry waits --wait candles; long fills when a low reaches it, short when a high does
  * then, candle by candle: the stop first if a candle touches both (the worst case), half closes at TP1 and the
    rest at TP2 when both exist; still open after --hold candles: closed at that candle's close (taker)
  * fees: maker for the entry and the take-profits, taker for the stop and the time exit (config's defaults)
  * net R = the result after fees / the risk after fees (entry to stop + both fees): a full stop is -1.0 R
  * MAE: how far the price went against the trade after the fill, in R and in %
  * one trade at a time per timeframe; the walk-forward check (the "no edge" gate) is re-run every --check-every
    candles; order-book walls are NOT in the replay (the book has no history), so the zones are kline-only

Caveats: a small sample says little; candles hide the order of the high and the low inside them (hence stop-first);
no slippage, funding or partial fills are modelled.
"""
import argparse
import asyncio
import csv
import statistics
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from arbbot import levels as L      # noqa: E402

TF_MS = {tf: s * 1000 for tf, s in L.TF_S.items()}
WINDOW = 300                        # candles each read sees, like the live view (market.klines limit 300)


# ---------------------------------------------------------------- candles
def cache_file(cache: Path, sym: str, tf: str) -> Path:
    return cache / f"futures-{sym}-{tf}.csv"


def load(cache: Path, sym: str, tf: str) -> list[list]:
    """[open ms, open, high, low, close, volume, quote volume, 0] oldest first (quote volume ~ volume x close)."""
    p = cache_file(cache, sym, tf)
    if not p.exists():
        return []
    with open(p, newline="", encoding="utf-8") as fh:
        rows = [[int(r["ts"]), float(r["open"]), float(r["high"]), float(r["low"]), float(r["close"]), float(r["volume"])]
                for r in csv.DictReader(fh)]
    return [r + [r[5] * r[4], 0.0] for r in rows]


async def fetch(cache: Path, sym: str, tf: str, need: int) -> None:
    """Top up the cache with closed candles from Binance's public futures klines (no key)."""
    import aiohttp
    from arbbot.binance_client import BinanceClient
    have = load(cache, sym, tf)
    bar, now = TF_MS[tf], int(time.time() * 1000)
    start = have[-1][0] + bar if have else now - need * bar
    got: dict[int, list] = {r[0]: r[:6] for r in have}
    async with aiohttp.ClientSession() as session:
        client = BinanceClient(session, "mainnet", timeout_s=20.0)
        while start + bar <= now:
            rows = await client.get("fapi", "/fapi/v1/klines", {"symbol": sym, "interval": tf, "startTime": start,
                                                                "limit": 1500}, timeout=20.0)
            if not rows:
                break
            for r in rows:
                if int(r[0]) + bar <= now:                              # closed candles only
                    got[int(r[0])] = [int(r[0])] + [float(x) for x in r[1:6]]
            nxt = int(rows[-1][0]) + bar
            if nxt <= start or len(rows) < 1500:
                break
            start = nxt
    cache.mkdir(parents=True, exist_ok=True)
    with open(cache_file(cache, sym, tf), "w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        w.writerow(["ts", "open", "high", "low", "close", "volume"])
        for k in sorted(got):
            w.writerow([got[k][0]] + [repr(x) for x in got[k][1:]])


def closed_before(kl: list[list], tf: str, t_ms: int) -> list[list]:
    """The candles of `kl` (timeframe tf) that had closed by t_ms."""
    bar = TF_MS[tf]
    return [k for k in kl if k[0] + bar <= t_ms]


# ---------------------------------------------------------------- one trade
def simulate(p: dict, after: list[list], wait: int, hold: int, fees: dict) -> dict:
    """The plan p replayed on the candles after its decision. Returns {filled, r, mae_r, mae_pct, bars, exit}."""
    long, e, s = p["side"] == "long", p["entry"], p["stop"]
    sg = 1 if long else -1
    legs = [(p["tp1"], 0.5), (p["tp2"], 0.5)] if p.get("tp2") else [(p["tp1"], 1.0)]
    risk = abs(e - s) + e * fees["maker"] + s * fees["taker"]
    fill = next((j for j, k in enumerate(after[:wait]) if (k[3] <= e if long else k[2] >= e)), None)
    if fill is None:
        return {"filled": False, "bars": min(wait, len(after))}
    left, pnl, worst, j = 1.0, -e * fees["maker"], e, fill
    out = "time"
    for j in range(fill, min(len(after), fill + hold)):
        h, lo = after[j][2], after[j][3]
        if (lo <= s) if long else (h >= s):                            # the stop first: the worst case
            pnl += left * (sg * (s - e) - s * fees["taker"])
            left, out, worst = 0.0, "stop", s                          # out at the stop: no excursion past it
            break
        worst = min(worst, lo) if long else max(worst, h)
        if j == fill:
            continue                                                     # a TP on the fill candle: order unknown
        for i, (tp, w) in enumerate(legs):
            if tp is not None and w > 0 and ((h >= tp) if long else (lo <= tp)):
                pnl += w * (sg * (tp - e) - tp * fees["maker"])
                left -= w
                legs[i] = (tp, 0.0)
        if left <= 1e-9:
            out = "target"
            break
    if left > 1e-9:                                                      # out of time: at the close, taker
        c = after[min(j, len(after) - 1)][4]
        pnl += left * (sg * (c - e) - c * fees["taker"])
    mae = abs(worst - e)
    return {"filled": True, "r": pnl / risk, "mae_r": mae / abs(e - s), "mae_pct": mae / e * 100,
            "bars": j - fill + 1, "exit": out}


# ---------------------------------------------------------------- one timeframe
def replay(sym: str, tf: str, kls: dict, bars: int, wait: int, hold: int, every: int, with_no_edge: bool,
           fees: dict) -> dict:
    kl = kls.get(tf) or []
    start = max(WINDOW, len(kl) - bars)
    res = {"tf": tf, "candles": max(0, len(kl) - start), "status": {}, "trades": {"ok": [], "no edge": []}}
    if len(kl) < WINDOW + 10:
        res["error"] = f"{len(kl)} candles cached (needs {WINDOW + 10}+): run with --fetch"
        return res
    chk, chk_at, i = None, -10 ** 9, start
    hi_tf = L.HIGHER.get(tf)
    while i < len(kl) - 1:
        win = kl[i - WINDOW + 1:i + 1]
        t_close = kl[i][0] + TF_MS[tf]
        if i - chk_at >= every:
            chk, chk_at = L.check(win, tf), i
        hr = None
        if hi_tf and kls.get(hi_tf):
            h = closed_before(kls[hi_tf], hi_tf, t_close)[-51:]
            hr = L.typical_range(h + h[-1:]) if h else None             # typical_range leaves out a forming candle
        extra = L.prev_candidates(closed_before(kls.get("1d") or [], "1d", t_close)[-3:] + [None],
                                  closed_before(kls.get("1w") or [], "1w", t_close)[-3:] + [None], tf) \
            if kls.get("1d") else []
        f = L.read_tf(tf, win + [win[-1]], win[-1][4], extra, None, chk, higher_range=hr, fees=fees)
        p = f["plan"]
        res["status"][p["status"]] = res["status"].get(p["status"], 0) + 1
        if p["status"] == "ok" or (with_no_edge and p["status"] == "no edge"):
            t = simulate(p, kl[i + 1:], wait, hold, fees)
            res["trades"][p["status"]].append(t)
            i += t["bars"] + 1                                          # one trade at a time
            continue
        i += 1
    return res


def summary(trades: list[dict]) -> dict:
    filled = [t for t in trades if t["filled"]]
    rs = [t["r"] for t in filled]
    return {"plans": len(trades), "filled": len(filled),
            "fill_rate": len(filled) / len(trades) * 100 if trades else None,
            "win_rate": sum(r > 0 for r in rs) / len(rs) * 100 if rs else None,
            "avg_r": statistics.fmean(rs) if rs else None, "total_r": sum(rs) if rs else None,
            "mae_r": statistics.fmean(t["mae_r"] for t in filled) if filled else None,
            "mae_max_r": max((t["mae_r"] for t in filled), default=None),
            "mae_pct": statistics.fmean(t["mae_pct"] for t in filled) if filled else None,
            "stops": sum(t.get("exit") == "stop" for t in filled), "targets": sum(t.get("exit") == "target" for t in filled)}


def report(sym: str, results: list[dict], args, fees: dict) -> str:
    f = lambda v, d=1, suf="": "—" if v is None else f"{v:.{d}f}{suf}"      # noqa: E731
    lines = [f"# Levels backtest: {sym}, last {args.bars} candles per timeframe",
             "",
             f"Fees maker {fees['maker'] * 100:.3f}% / taker {fees['taker'] * 100:.3f}% · a limit waits {args.wait} candles · "
             f"held at most {args.hold} · stop first when a candle touches both · kline zones only (no book walls).",
             "Read-only report, not advice; parameters are NOT tuned from it.", "",
             "| TF | candles | plans | fill rate | win rate | avg net R | total R | stops / targets | MAE avg (R) | MAE max (R) | MAE avg % | verdicts |",
             "|---|---|---|---|---|---|---|---|---|---|---|---|"]
    for r in results:
        if r.get("error"):
            lines.append(f"| {r['tf']} | {r['candles']} | — | — | — | — | — | — | — | — | — | {r['error']} |")
            continue
        for kind in ("ok", "no edge") if args.with_no_edge else ("ok",):
            s = summary(r["trades"][kind])
            tag = r["tf"] + ("" if kind == "ok" else " (no edge)")
            st = ", ".join(f"{k} {v}" for k, v in sorted(r["status"].items(), key=lambda x: -x[1])) if kind == "ok" else ""
            lines.append(f"| {tag} | {r['candles']} | {s['plans']} | {f(s['fill_rate'], 0, '%')} | {f(s['win_rate'], 0, '%')} | "
                         f"{f(s['avg_r'], 2)} | {f(s['total_r'], 2)} | {s['stops']} / {s['targets']} | {f(s['mae_r'], 2)} | "
                         f"{f(s['mae_max_r'], 2)} | {f(s['mae_pct'], 2, '%')} | {st} |")
    lines += ["", "verdicts: how often each timeframe's read said ok / no edge / chop / skip-fees / wait at a candle close "
                  "(a candle inside a trade is not read again).",
              "Fewer than ~30 filled trades per timeframe is too few to judge."]
    return "\n".join(lines)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--symbol", default="BTCUSDT")
    ap.add_argument("--tf", default=",".join(L.TIMEFRAMES), help="timeframes, comma separated")
    ap.add_argument("--bars", type=int, default=300, help="candles replayed per timeframe (after a 300-candle warm-up)")
    ap.add_argument("--wait", type=int, default=L.CHECK_AHEAD, help="candles a limit entry waits")
    ap.add_argument("--hold", type=int, default=48, help="candles a trade is held at most")
    ap.add_argument("--check-every", type=int, default=6, help="re-run the walk-forward gate every N candles")
    ap.add_argument("--with-no-edge", action="store_true", help="also replay the 'no edge' plans, reported apart")
    ap.add_argument("--maker-bps", type=float, default=L.FEES["maker"] * 1e4)
    ap.add_argument("--taker-bps", type=float, default=L.FEES["taker"] * 1e4)
    ap.add_argument("--cache", default="data/klines")
    ap.add_argument("--fetch", action="store_true", help="download / top up the candles first (Binance public API)")
    ap.add_argument("--out", help="also write the report to this markdown file")
    args = ap.parse_args(argv)
    sym, cache = args.symbol.upper(), Path(args.cache)
    tfs = [t.strip() for t in args.tf.split(",") if t.strip()]
    bad = [t for t in tfs if t not in L.TF_S or t == "1w"]
    if bad:
        ap.error(f"unknown timeframe(s): {', '.join(bad)}")
    need = sorted(set(tfs) | {"1d", "1w"} | {L.HIGHER[t] for t in tfs if t in L.HIGHER})
    if args.fetch:
        for tf in need:
            print(f"fetching {sym} {tf}…", file=sys.stderr)
            try:
                asyncio.run(fetch(cache, sym, tf, args.bars + WINDOW + 60))
            except Exception as e:                      # noqa: BLE001 - say it, replay what is cached
                print(f"  {tf}: not fetched ({type(e).__name__}: {e})", file=sys.stderr)
    kls = {tf: load(cache, sym, tf) for tf in need}
    fees = {"maker": args.maker_bps / 1e4, "taker": args.taker_bps / 1e4}
    results = [replay(sym, tf, kls, args.bars, args.wait, args.hold, args.check_every, args.with_no_edge, fees)
               for tf in tfs]
    text = report(sym, results, args, fees)
    print(text)
    if args.out:
        Path(args.out).write_text(text + "\n", encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main())
