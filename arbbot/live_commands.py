"""Telegram commands for the REAL-MONEY mainnet bot: your Binance futures accounts (MAIN and SUB), read from the bot,
plus SAFE EXITS only.

  View     /status /balance /positions [coin] /orders [coin] /pnl /trades /ideas [tf] /levels coin /crowd coin [tf]
  Exits    /close coin [main|sub]   market-close a real position (then its leftover stop / targets are cancelled)
           /cancel coin [main|sub]  cancel a coin's ENTRY orders (limits not yet filled); a position's stop-loss and
                                    take-profits are never cancelled here, so nothing open is left unprotected
           both show a preview first and act only on /confirm within PENDING_TTL_S; /no drops it
  Never    opening a trade, adding to one, moving a stop, or changing any setting: those stay on the dashboard's
           ticket, where you check the numbers before you confirm.

Only the chat set in TELEGRAM_CHAT_ID is answered (arbbot.commands.TelegramListener). Every exit is logged and its
result sent back. The paper / testnet commands (arbbot/commands.py) are not offered here.
"""
import logging
import time
from datetime import datetime, timezone

log = logging.getLogger("live-commands")
PENDING_TTL_S = 60.0

LIVE_MENU = [
    ("status", "REAL accounts: health, balances, open trades"),
    ("balance", "MAIN / SUB futures balances"),
    ("positions", "Open real positions: /positions BTC for one"),
    ("orders", "Open orders (entries, stops, targets)"),
    ("pnl", "Realised P&L today, 7 and 30 days"),
    ("trades", "Trade-button trades: open and last closed"),
    ("ideas", "Combined signal LONG/SHORT ideas: /ideas 1h"),
    ("levels", "Support / resistance plans: /levels BTC"),
    ("crowd", "Crowd positioning, real or fake move: /crowd BTC 1h"),
    ("close", "Close a real position: /close BTC (asks /confirm)"),
    ("cancel", "Cancel a coin's entry orders: /cancel BTC (asks /confirm)"),
    ("confirm", "Do the pending /close or /cancel"),
    ("no", "Drop the pending /close or /cancel"),
    ("help", "What I can do"),
]

HELP = (
    "🔴 REAL-MONEY bot · Binance mainnet futures (MAIN and SUB accounts)\n\n"
    "See\n"
    "• /status: health, balances, open trades\n"
    "• /balance · /positions [BTC] · /orders [BTC]\n"
    "• /pnl: realised P&L today, 7 and 30 days (from Binance)\n"
    "• /trades: trades opened with the Trade / Entry buttons\n"
    "• /ideas [1h]: the combined signal · /levels BTC: support & resistance plans · /crowd BTC [1h]: real or fake move\n\n"
    "Safe exits (they only reduce risk)\n"
    "• /close BTC: market-close the real BTC position, then cancel its leftover stop and targets\n"
    "• /cancel BTC: cancel BTC's ENTRY orders that have not filled (a position's stop and targets stay)\n"
    "• Add main or sub when both accounts hold the coin: /close BTC sub\n"
    "• Each shows a preview first: /confirm within 60 s does it, /no drops it\n\n"
    "Not from Telegram: opening or adding to a trade, moving a stop, settings. Use the dashboard's ticket.\n"
    "Read-only views; nothing here is advice."
)


def _money(v: float) -> str:
    return f"{'+' if v > 0 else '-' if v < 0 else ''}${abs(v):,.2f}"


def _px(p) -> str:
    if p is None:
        return "—"
    a = abs(p)
    return f"{p:,.1f}" if a >= 1000 else f"{p:,.2f}" if a >= 100 else f"{p:.4g}"


def _coin(sym: str) -> str:
    return sym.removesuffix("USDT")


def _sym(token: str) -> str:
    t = "".join(ch for ch in (token or "").upper() if ch.isalnum())
    return t if t.endswith("USDT") else t + "USDT" if t else ""


class LiveCommands:
    """Answers the chat for the real-money bot. `accounts`: arbbot.accounts.Accounts (name -> label, ticket, trader).
    Optional: `ideas(arg)` (async, the combined signal text), `levels(sym)` and `crowd(sym, interval)` (async views),
    `feed()` (a one-line feed status)."""

    MENU = LIVE_MENU

    def __init__(self, accounts, ideas=None, levels=None, crowd=None, feed=None, clock=time.monotonic, wall=time.time):
        self.accounts, self.ideas, self.levels, self.crowd, self.feed = accounts, ideas, levels, crowd, feed
        self.clock, self.wall = clock, wall
        self.pending: dict | None = None             # {kind, account, symbol, expires, side, qty, orders}

    # ---- routing -------------------------------------------------------------------------------
    async def reply(self, text: str) -> str:
        t = (text or "").strip()
        if not t:
            return ""
        if not t.startswith("/"):
            return "I answer commands. /help lists them; /status is a good start."
        cmd, _, arg = t.partition(" ")
        cmd, arg = cmd.lower().split("@")[0], arg.strip()
        simple = {"/start": lambda: HELP, "/help": lambda: HELP, "/status": self._status,
                  "/balance": self._balance, "/bal": self._balance, "/account": self._balance, "/acct": self._balance,
                  "/positions": lambda: self._positions(arg), "/pos": lambda: self._positions(arg),
                  "/position": lambda: self._positions(arg), "/orders": lambda: self._orders(arg),
                  "/trades": self._trades, "/no": self._drop}
        if cmd in simple:
            return simple[cmd]()
        if cmd == "/pnl":
            return await self._pnl()
        if cmd in ("/ideas", "/idea", "/signals"):
            return await self.ideas(arg) if self.ideas else "The combined signal is not running in this bot."
        if cmd in ("/levels", "/level", "/sr"):
            return await self._levels(arg)
        if cmd == "/crowd":
            return await self._crowd(arg)
        if cmd == "/close":
            return self._ask("close", arg)
        if cmd == "/cancel":
            return self._ask("cancel", arg)
        if cmd == "/confirm":
            return await self._confirm()
        if cmd in ("/open", "/buy", "/sell", "/long", "/short", "/auto"):
            return ("Opening trades is not available from Telegram on the real-money bot. Use the dashboard's Trade or "
                    "Entry button, where you check every number before you confirm.")
        return f"Unknown command {cmd}. /help lists what I can do."

    # ---- views ---------------------------------------------------------------------------------
    def _items(self):
        return list(self.accounts.items.items())

    def _status(self) -> str:
        lines = ["🔴 REAL-MONEY bot · Binance mainnet futures"]
        if self.feed:
            lines.append(self.feed())
        for name, it in self._items():
            t = it["ticket"]
            v = t.view()
            mark = "⚠️" if v.get("error") else "✅"
            lines.append(f"{mark} {it['label']}: balance ${v['balance']:,.2f} · available ${v['available']:,.2f} · "
                         f"{len(v['positions'])} position(s) {_money(v['unrealized'])} · {len(v['orders'])} order(s)"
                         + (" · Trade button on" if it.get("trader") is not None else ""))
            if v.get("error"):
                lines.append(f"   {v['error'][:160]}")
        if self.pending and self.clock() < self.pending["expires"]:
            p = self.pending
            lines.append(f"⏳ Waiting for /confirm: {p['kind']} {_coin(p['symbol'])} on {p['label']}")
        return "\n".join(lines)

    def _balance(self) -> str:
        lines = ["💰 Futures balances (REAL)"]
        for name, it in self._items():
            v = it["ticket"].view()
            lines.append(f"{it['label']}: balance ${v['balance']:,.2f} · equity ${v['equity']:,.2f} · "
                         f"available ${v['available']:,.2f} · unrealised {_money(v['unrealized'])}")
            for a in v.get("futures_assets") or []:
                if a["asset"] != "USDT":
                    lines.append(f"   {a['asset']}: {a['balance']:,.4g} (available {a['available']:,.4g})")
            if v.get("error"):
                lines.append(f"   ⚠️ {v['error'][:160]}")
        return "\n".join(lines)

    def _held(self, sym: str = "") -> list[tuple[str, dict, dict]]:
        out = []
        for name, it in self._items():
            for p in it["ticket"].view()["positions"]:
                if not sym or p["symbol"] == sym:
                    out.append((name, it, p))
        return out

    def _positions(self, arg: str = "") -> str:
        sym = _sym(arg.split()[0]) if arg else ""
        rows = self._held(sym)
        if not rows:
            return f"No open real position{' on ' + _coin(sym) if sym else ''}."
        lines = [f"📈 Open positions (REAL){' · ' + _coin(sym) if sym else ''}"]
        for name, it, p in rows:
            lines.append(f"• {it['label']} {_coin(p['symbol'])} {p['side'].upper()} {p['leverage']}x · ${p['notional']:,.2f}"
                         f" · entry {_px(p['entry'])} → {_px(p['mark'])} · {_money(p['pnl'])} ({p['roe']:+.1f}%)"
                         + (f" · liq {_px(p['liq'])}" if p.get("liq") else ""))
            if sym:
                for o in it["ticket"].view()["orders"]:
                    if o["symbol"] == p["symbol"]:
                        lines.append("   " + self._order_line(o))
        return "\n".join(lines)

    @staticmethod
    def _order_line(o: dict) -> str:
        what = o.get("reason") or ("reduce-only" if o.get("reduce_only") else "entry")
        price = o.get("price") or o.get("stop_price")
        return (f"{_coin(o['symbol'])} {o['side'].upper()} {o['type'].replace('_', ' ')} {o['qty']:g} @ {_px(price)}"
                f" · {what}")

    def _orders(self, arg: str = "") -> str:
        sym = _sym(arg.split()[0]) if arg else ""
        lines = []
        for name, it in self._items():
            for o in it["ticket"].view()["orders"]:
                if not sym or o["symbol"] == sym:
                    lines.append(f"• {it['label']} " + self._order_line(o))
        if not lines:
            return f"No open order{' on ' + _coin(sym) if sym else ''}."
        return "\n".join([f"🧾 Open orders (REAL){' · ' + _coin(sym) if sym else ''}"] + lines)

    async def _pnl(self) -> str:
        now = self.wall()
        day0 = datetime.fromtimestamp(now, timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0).timestamp()
        spans = [("today (UTC)", day0), ("7 days", now - 7 * 86_400), ("30 days", now - 30 * 86_400)]
        lines = ["📊 Realised P&L (REAL, from Binance: closing fills, fees and funding)"]
        for name, it in self._items():
            try:
                events, _ = await it["ticket"].pnl_events()
            except Exception as e:                       # Binance refused (the key, the IP): say it, answer the rest
                lines.append(f"{it['label']}: could not read ({type(e).__name__}: {str(e)[:100]})")
                continue
            parts = []
            for label, since in spans:
                got = [(a, trade) for ts, a, trade in events if ts >= since]
                trades = [a for a, trade in got if trade]
                net = sum(a for a, _ in got)
                wins = sum(1 for a in trades if a > 0)
                parts.append(f"{label} {_money(net)}" + (f" ({wins}W/{len(trades) - wins}L)" if trades else ""))
            lines.append(f"{it['label']}: " + " · ".join(parts))
        return "\n".join(lines)

    def _trades(self) -> str:
        lines = ["🧾 Trade / Entry button trades (REAL)"]
        any_trader = False
        for name, it in self._items():
            tr = it.get("trader")
            if tr is None:
                continue
            any_trader = True
            st = tr.stats()
            lines.append(f"{it['label']}: {st['closed']} closed · {st['wins']}W/{st['losses']}L · "
                         f"realised {_money(st['realized'])} · today {_money(st['today'])}")
            for sym, m in tr.s["open"].items():
                lines.append(f"   open {_coin(sym)} {('LONG' if m['side'] == 'buy' else 'SHORT')} entry {_px(m.get('entry'))}"
                             f" · stop {_px(m.get('stop'))} · target {_px(m.get('target'))}")
            for sym, m in tr.s["pending"].items():
                lines.append(f"   waiting {_coin(sym)} {('LONG' if m['side'] == 'buy' else 'SHORT')} limit {_px(m.get('entry'))}")
            for t in tr.s["trades"][-5:][::-1]:
                pnl = "unsettled" if t.get("pnl") is None else _money(t["pnl"])
                lines.append(f"   closed {_coin(t['symbol'])} {('LONG' if t['side'] == 'buy' else 'SHORT')} {pnl} · {t.get('why', '')}")
        return "\n".join(lines) if any_trader else "The Trade button is off in this bot (start it with --signal-button)."

    async def _levels(self, arg: str) -> str:
        if not self.levels:
            return "Levels are not available in this bot."
        sym = _sym(arg.split()[0]) if arg else ""
        if not sym:
            return "Which coin? Example: /levels BTC"
        try:
            v = await self.levels(sym)
        except ValueError as e:
            return str(e)
        lines = [f"🧱 Support & resistance · {_coin(sym)} {_px(v.get('price'))}"]
        for f in v.get("frames", []):
            p = f.get("plan") or {}
            s1 = (f.get("supports") or [None])[0]
            r1 = (f.get("resistances") or [None])[0]
            zones = (f"S {_px(s1['lo'])}–{_px(s1['hi'])}" if s1 else "S —") + " · " + (
                f"R {_px(r1['lo'])}–{_px(r1['hi'])}" if r1 else "R —")
            if p.get("status") == "ok":
                plan = (f"{'▲ LONG' if p['side'] == 'long' else '▼ SHORT'} limit {_px(p['entry'])} · SL {_px(p['stop'])}"
                        f" · TP1 {_px(p['tp1'])} · net R:R {p['rr']}")
            else:
                plan = p.get("status", "wait")
            lines.append(f"{f['tf']}: {f.get('lean', '')} · {zones} · {plan}")
        for w in v.get("warnings") or []:
            lines.append(f"⚠️ {w}")
        lines.append("Entry from the heatmap's Levels panel (you confirm there). Not advice.")
        return "\n".join(lines)

    async def _crowd(self, arg: str) -> str:
        if not self.crowd:
            return "Crowd positioning is not available in this bot."
        words = arg.split()
        sym = _sym(words[0]) if words else ""
        if not sym:
            return "Which coin? Example: /crowd BTC 1h"
        iv = words[1].lower() if len(words) > 1 else "1h"
        try:
            d = await self.crowd(sym, iv)
        except ValueError as e:
            return str(e)
        v = d["verdict"]
        lines = [f"👥 Crowd · {_coin(sym)} · {d['period']} · last {d.get('window_label', '')}", f"{v['tag']}: {v['title']}",
                 v["why"]]
        if v.get("watch"):
            lines.append(f"👀 {v['watch']}")
        if d.get("crowd_long_pct") is not None:
            lines.append(f"Crowd {d['crowd_long_pct']:.0f}% long · top traders "
                         f"{(d.get('top_long_pct') or 0):.0f}% · taker {d.get('taker') or 0:.2f} · "
                         f"funding {(d.get('funding_pct') or 0):+.4f}%")
        lines.append("What the crowd did, not what the price will do. Guide: /heatmap/guide on the dashboard.")
        return "\n".join(lines)

    # ---- safe exits ----------------------------------------------------------------------------
    def _pick(self, kind: str, arg: str) -> tuple[str, dict] | str:
        """The account a /close or /cancel means: the one holding the coin, or the one named (main / sub)."""
        words = arg.split()
        if not words:
            return f"Which coin? Example: /{kind} BTC"
        sym = _sym(words[0])
        named = words[1].lower() if len(words) > 1 else ""
        if named and named not in self.accounts.items:
            return f"No account {named!r}: use {' or '.join(self.accounts.items)}."
        cands = []
        for name, it in self._items():
            if named and name != named:
                continue
            v = it["ticket"].view()
            has = any(p["symbol"] == sym for p in v["positions"]) if kind == "close" else any(
                o["symbol"] == sym and not o["reduce_only"] for o in v["orders"])
            if has:
                cands.append((name, it))
        what = "position" if kind == "close" else "entry order"
        if not cands:
            return f"No open {what} on {_coin(sym)}{' in ' + named.upper() if named else ''}."
        if len(cands) > 1:
            return f"Both accounts have an open {what} on {_coin(sym)}: say which, e.g. /{kind} {_coin(sym)} main"
        return cands[0][0], dict(cands[0][1], symbol=sym)

    def _ask(self, kind: str, arg: str) -> str:
        got = self._pick(kind, arg)
        if isinstance(got, str):
            return got
        name, it = got
        sym, v = it["symbol"], it["ticket"].view()
        if kind == "close":
            p = next(p for p in v["positions"] if p["symbol"] == sym)
            protect = [o for o in v["orders"] if o["symbol"] == sym and o["reduce_only"]]
            self.pending = dict(kind="close", account=name, label=it["label"], symbol=sym, side=p["side"],
                                qty=p["qty"], expires=self.clock() + PENDING_TTL_S)
            return (f"⚠️ REAL MONEY · {it['label']}\nClose {_coin(sym)} {p['side'].upper()} {p['qty']:g} "
                    f"(${p['notional']:,.2f}) at MARKET now · mark {_px(p['mark'])} · P&L now {_money(p['pnl'])} "
                    f"({p['roe']:+.1f}%)."
                    + (f"\nThen its {len(protect)} stop / target order(s) are cancelled." if protect else "")
                    + "\n/confirm within 60 s to do it · /no to drop it")
        entries = [o for o in v["orders"] if o["symbol"] == sym and not o["reduce_only"]]
        self.pending = dict(kind="cancel", account=name, label=it["label"], symbol=sym,
                            orders=[str(o["id"]) for o in entries], expires=self.clock() + PENDING_TTL_S)
        return (f"⚠️ REAL MONEY · {it['label']}\nCancel {len(entries)} {_coin(sym)} entry order(s):\n"
                + "\n".join("• " + self._order_line(o) for o in entries)
                + "\nA position's stop and targets are kept.\n/confirm within 60 s to do it · /no to drop it")

    def _drop(self) -> str:
        had, self.pending = self.pending, None
        return "Dropped: nothing was done." if had else "Nothing is waiting for /confirm."

    async def _confirm(self) -> str:
        p, self.pending = self.pending, None
        if p is None:
            return "Nothing is waiting for /confirm. Use /close BTC or /cancel BTC first."
        if self.clock() > p["expires"]:
            return "Too late: that request expired after 60 s and nothing was done. Ask again."
        it = self.accounts.items.get(p["account"])
        if it is None:
            return "That account is gone from this bot; nothing was done."
        t, sym = it["ticket"], p["symbol"]
        log.warning("telegram: %s %s on %s confirmed", p["kind"], sym, p["label"])
        if p["kind"] == "close":
            return await self._do_close(it, p)
        done, failed = 0, []
        for oid in p["orders"]:
            try:
                await t.cancel(oid)
                done += 1
            except Exception as e:                       # filled or gone meanwhile: say so, go on
                failed.append(f"{oid}: {str(e)[:80]}")
        return (f"✅ {it['label']} {_coin(sym)}: {done} entry order(s) cancelled."
                + (f"\nNot cancelled: {'; '.join(failed)}" if failed else ""))

    async def _do_close(self, it: dict, p: dict) -> str:
        t, sym, tr = it["ticket"], p["symbol"], it.get("trader")
        now = next((x for x in t.view()["positions"] if x["symbol"] == sym), None)
        if now is None:
            return f"{_coin(sym)} on {it['label']} is already flat; nothing was done."
        if now["side"] != p["side"]:
            return f"{_coin(sym)} on {it['label']} changed side since the preview; nothing was done. Ask again."
        pnl = now["pnl"]
        try:
            out = await t.close_position(sym)
        except Exception as e:
            log.warning("telegram close %s on %s failed: %s", sym, it["label"], e)
            return f"❌ {it['label']} {_coin(sym)} was NOT closed: {str(e)[:200]}"
        if tr is not None and sym in tr.s["open"]:       # the Trade button's record: closed by you, not by its stop
            async with tr._lock:
                m = tr.s["open"].pop(sym, None)
                if m is not None:
                    tr._closed(sym, m, "closed from Telegram", int(self.wall() * 1000))
                    tr._save()
        left, failed = 0, 0                              # flat now: its stop / targets would only linger
        for o in [o for o in t.view()["orders"] if o["symbol"] == sym and o["reduce_only"]]:
            try:
                await t.cancel(o["id"])
                left += 1
            except Exception:
                failed += 1
        px = (out or {}).get("filled_px")
        return (f"✅ {it['label']} {_coin(sym)} {p['side'].upper()} closed at market"
                + (f" ≈ {_px(px)}" if px else "") + f" · P&L about {_money(pnl)} before fees"
                + (f"\n{left} leftover stop / target order(s) cancelled." if left else "")
                + (f"\n⚠️ {failed} leftover order(s) could not be cancelled: check /orders." if failed else ""))
