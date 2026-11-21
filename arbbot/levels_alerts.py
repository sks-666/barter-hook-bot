"""Telegram alerts for the heatmap's Support & resistance panel: a message when one of a watched coin's timeframes
turns into a tradeable plan (status "ok" in arbbot/levels.py: a limit entry at a zone's edge with a net R:R of at
least 1.5, the walk-forward check giving its zones an edge, not chop / wait / skip-fees / no edge). Watched coins are
switched from the panel's 🔔 button and saved in data/levels-alerts-<state>.json.

Every POLL_S it reads each watched coin's levels (the same view the panel shows) and sends one message per timeframe
that is newly "ok": side, the limit entry and its zone, the fill condition, stop, targets, net R:R, the hold-rate check
and the plan's warnings (sequence conflict, counter-trend, few touches). A plan is announced again only after it has
left "ok" (or flipped side) and at least one candle of its timeframe has passed since its last message, so a plan that
flickers is not spam. When a coin is switched on, and when the bot starts, the plans already "ok" are noted without a
message (the switch-on reply lists them). Read-only: it never places an order. A heuristic, not advice.
"""
import asyncio
import json
import logging
import os
import time
from pathlib import Path

log = logging.getLogger("levels-alerts")
POLL_S = 60.0
MAX_COINS = 10                 # each watched coin is read every POLL_S and its book recorded by the heatmap
TF_S = {"1m": 60, "5m": 300, "15m": 900, "1h": 3600, "4h": 14_400, "1d": 86_400}
KEEP_RECENT = 30


def _px(v) -> str:
    return "—" if v is None else f"{v:,.6g}" if abs(v) < 1000 else f"{v:,.1f}"


def message(sym: str, f: dict, venue: str = "") -> str:
    """One tradeable levels plan as a Telegram message."""
    p, long = f["plan"], f["plan"]["side"] == "long"
    e, z = p["entry"], p["zone"]
    pct = lambda x: f"{(x - e) / e * 100:+.2f}%" if x is not None else ""   # noqa: E731
    g = p.get("edge") or {}
    held = f"{'supports' if long else 'resistances'} held {g.get('held')}% (n {g.get('n')}) vs plain {g.get('plain')}%" \
        if g.get("held") is not None else ""
    lines = [
        f"🔔 S/R PLAN · {f['tf']} · {'▲ LONG' if long else '▼ SHORT'} {sym}{(' · ' + venue) if venue else ''}",
        f"Limit {_px(e)} at {z['name']} {_px(z['lo'])}–{_px(z['hi'])} (score {z['score']}) · {p['fill']}",
        f"Stop {_px(p['stop'])} {pct(p['stop'])} · TP1 {_px(p['tp1'])} {pct(p['tp1'])}"
        + (f" · TP2 {_px(p['tp2'])} {pct(p['tp2'])}" if p.get("tp2") is not None else "")
        + f" · net R:R {p['rr']}" + (f" / {p['rr2']}" if p.get("rr2") is not None else ""),
        f"Lean {f['lean']} · RSI {f.get('rsi')} · fees {p['fee_share'] * 100:.0f}% of the risk" + (f" · {held}" if held else ""),
    ]
    lines += [f"⚠ {x}" for x in p.get("flags") or []]
    lines.append("Not advice. Heatmap → Levels → Entry opens the ticket (limit only, you confirm).")
    return "\n".join(lines)


class LevelsAlerts:
    def __init__(self, send, path: Path | None = None, clock=time.time, poll_s: float = POLL_S, venue: str = "",
                 view=None):
        self.send, self.path, self.clock, self.poll_s, self.venue = send, path, clock, poll_s, venue
        self.view_fn = view                         # async (symbol) -> the levels view (set by the dashboard)
        self.s = self._load() or {"symbols": []}
        self.s["symbols"] = [str(x).upper() for x in self.s.get("symbols", []) if isinstance(x, str)][:MAX_COINS]
        self.active: dict[str, float] = {}          # "symbol:tf:side" -> when it was last "ok" (this run)
        self.last_sent: dict[str, float] = {}
        self.primed: set[str] = set()               # coins whose current "ok" plans have been noted
        self.recent: list[dict] = []
        self.last_run, self.last_error = 0.0, ""

    def _load(self) -> dict | None:
        try:
            s = json.loads(Path(self.path).read_text(encoding="utf-8")) if self.path else None
            return s if isinstance(s, dict) else None
        except (OSError, ValueError):
            return None

    def _save(self) -> None:
        if not self.path:
            return
        p = Path(self.path)
        p.parent.mkdir(parents=True, exist_ok=True)
        tmp = p.with_suffix(".tmp")
        tmp.write_text(json.dumps({"symbols": self.s["symbols"]}), encoding="utf-8")
        os.replace(tmp, p)

    @property
    def symbols(self) -> list[str]:
        return list(self.s["symbols"])

    async def set_symbol(self, sym, on: bool) -> list[dict]:
        """Watch (on) or stop watching a coin. Returns its timeframes with an "ok" plan right now (noted, not sent)."""
        if not isinstance(sym, str) or not sym.strip():
            raise ValueError("symbol is missing")
        if not isinstance(on, bool):
            raise ValueError("on must be true or false")
        sym = sym.strip().upper()
        ws = list(self.s["symbols"])
        if on and sym not in ws:
            if len(ws) >= MAX_COINS:
                raise ValueError(f"at most {MAX_COINS} coins are watched; switch one off first ({', '.join(ws)})")
            now_ok = await self._pass(sym, quiet=True)            # a bad symbol raises here, before it is saved
            ws.append(sym)
        elif not on:
            if sym in ws:
                ws.remove(sym)
            self.primed.discard(sym)
            for k in [k for k in self.active if k.startswith(sym + ":")]:
                del self.active[k]
            now_ok = []
        else:
            now_ok = await self._pass(sym, quiet=True)
        self.s["symbols"] = ws
        self._save()
        if on:
            names = ", ".join(f"{f['tf']} {'▲' if f['plan']['side'] == 'long' else '▼'}" for f in now_ok)
            self.send(f"🔔 S/R plan alerts ON for {sym}: a message when one of its timeframes turns into a tradeable "
                      f"plan." + (f" Plans now: {names}." if names else " No tradeable plan right now."))
        else:
            self.send(f"🔕 S/R plan alerts OFF for {sym}.")
        log.info("levels alerts: %s %s", sym, "ON" if on else "OFF")
        return now_ok

    async def _pass(self, sym: str, quiet: bool = False) -> list[dict]:
        """Read one coin; send a message for each timeframe newly "ok" (quiet: only note them)."""
        if self.view_fn is None:
            raise ValueError("levels are not available in this bot")
        view = await self.view_fn(sym)
        now = self.clock()
        ok = [f for f in view.get("frames", []) if (f.get("plan") or {}).get("status") == "ok"]
        keys = {f"{sym}:{f['tf']}:{f['plan']['side']}": f for f in ok}
        for k in [k for k in self.active if k.startswith(sym + ":") and k not in keys]:
            del self.active[k]                                       # left "ok": may be announced again later
        for k, f in keys.items():
            new = k not in self.active
            self.active[k] = now
            if not new or quiet or sym not in self.primed:
                continue
            if now - self.last_sent.get(k, -1e18) < TF_S.get(f["tf"], 3600):   # flickered back within a candle
                continue
            self.last_sent[k] = now
            self.send(message(sym, f, self.venue))
            p = f["plan"]
            self.recent = ([dict(symbol=sym, tf=f["tf"], side=p["side"], at=int(now * 1000), entry=p["entry"],
                                 stop=p["stop"], tp1=p["tp1"], tp2=p.get("tp2"))] + self.recent)[:KEEP_RECENT]
            log.info("levels alert: %s %s %s", sym, f["tf"], p["side"])
        self.primed.add(sym)
        return ok

    async def step(self) -> None:
        for sym in self.symbols:
            try:
                await self._pass(sym)
            except ValueError as e:                                  # e.g. a coin delisted since: say it, go on
                log.warning("levels alerts: %s: %s", sym, e)

    async def run(self) -> None:
        await asyncio.sleep(60)                                      # let the bot connect first
        while True:
            try:
                await self.step()
                self.last_error = ""
            except asyncio.CancelledError:
                raise
            except Exception as e:                                   # never stop the bot; try again next pass
                self.last_error = f"{type(e).__name__}: {str(e)[:160]}"
                log.warning("levels alerts: %s", self.last_error)
            self.last_run = self.clock()
            await asyncio.sleep(self.poll_s)

    def view(self) -> dict:
        return dict(symbols=self.symbols, max_coins=MAX_COINS, poll_s=self.poll_s, last_run=int(self.last_run * 1000),
                    error=self.last_error, recent=self.recent)
