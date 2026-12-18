"""arbbot/live_commands.py: the real-money bot's Telegram, views and safe exits (with fake accounts: no network)."""
import asyncio
import unittest

from arbbot.accounts import Accounts
from arbbot.live_commands import LIVE_MENU, PENDING_TTL_S, LiveCommands


def pos(sym, side="long", qty=0.01, entry=60000.0, mark=61000.0, pnl=10.0):
    return dict(symbol=sym, side=side, qty=qty, entry=entry, mark=mark, notional=qty * mark, margin=30.0, leverage=20,
                pnl=pnl, roe=pnl / 30 * 100, liq=50000.0, source="ticket")


def order(oid, sym, side="sell", typ="stop_market", reduce_only=True, price=None, stop=58000.0, reason="stop-loss"):
    return dict(id=oid, symbol=sym, side=side, type=typ, qty=0.01, price=price, stop_price=stop,
                reduce_only=reduce_only, reason=reason)


class FakeTicket:
    def __init__(self, positions=(), orders=(), balance=100.0, events=(), error=""):
        self.positions, self.orders, self.balance, self.events, self.error = list(positions), list(orders), balance, \
            list(events), error
        self.closed, self.cancelled = [], []

    def view(self):
        upnl = sum(p["pnl"] for p in self.positions)
        return dict(venue="mainnet", balance=self.balance, available=self.balance - 30, unrealized=upnl,
                    equity=self.balance + upnl, positions=list(self.positions), orders=list(self.orders),
                    error=self.error, futures_assets=[dict(asset="USDT", balance=self.balance, available=70.0)])

    async def close_position(self, sym):
        self.closed.append(sym)
        self.positions = [p for p in self.positions if p["symbol"] != sym]
        return dict(filled_px=61000.0)

    async def cancel(self, oid):
        self.cancelled.append(str(oid))
        self.orders = [o for o in self.orders if str(o["id"]) != str(oid)]
        return {}

    async def pnl_events(self):
        return self.events, ""


class FakeTrader:
    def __init__(self, open_=None):
        self.s = {"open": dict(open_ or {}), "pending": {}, "trades": []}
        self._lock = asyncio.Lock()
        self.saved = 0

    def stats(self):
        return dict(closed=len(self.s["trades"]), wins=0, losses=0, realized=0.0, today=0.0)

    def _closed(self, sym, m, why, now_ms):
        self.s["trades"].append(dict(symbol=sym, side=m["side"], why=why, pnl=None))

    def _save(self):
        self.saved += 1


def make(main=None, sub=None, main_trader=None, **kw):
    acc = Accounts()
    acc.add("sub", "SUB", sub or FakeTicket(), None)
    acc.add("main", "MAIN", main or FakeTicket(), main_trader)
    now = [0.0]
    lc = LiveCommands(acc, clock=lambda: now[0], wall=lambda: 1_800_000_000.0, **kw)
    return lc, now


def run(coro):
    return asyncio.run(coro)


class Views(unittest.TestCase):
    def test_help_and_menu_are_real_only(self):
        lc, _ = make()
        h = run(lc.reply("/help"))
        self.assertIn("REAL-MONEY", h)
        self.assertNotIn("testnet", h.lower())
        self.assertNotIn("paper", h.lower())
        names = [c for c, _ in LIVE_MENU]
        for gone in ("open", "auto", "swing", "journal", "setups"):
            self.assertNotIn(gone, names)
        self.assertIn("close", names)

    def test_status_and_balance_cover_both_accounts(self):
        lc, _ = make(main=FakeTicket([pos("BTCUSDT")], balance=44.0), sub=FakeTicket(error="HTTP 401 -2015"),
                     main_trader=FakeTrader(), feed=lambda: "Feed: OK (ws)")
        s = run(lc.reply("/status"))
        self.assertIn("MAIN: balance $44.00", s)
        self.assertIn("⚠️ SUB", s)
        self.assertIn("-2015", s)
        self.assertIn("Trade button on", s)
        self.assertIn("Feed: OK", s)
        self.assertIn("SUB: balance", run(lc.reply("/balance")))

    def test_positions_and_orders(self):
        main = FakeTicket([pos("BTCUSDT")], [order(1, "BTCUSDT"), order(2, "ETHUSDT", "buy", "limit", False, 3000.0, None, "")])
        lc, _ = make(main=main)
        p = run(lc.reply("/positions btc"))
        self.assertIn("MAIN BTC LONG 20x", p)
        self.assertIn("stop-loss", p)                    # its protective order, in the one-coin view
        o = run(lc.reply("/orders"))
        self.assertIn("ETH BUY limit", o)
        self.assertIn("entry", o)
        self.assertEqual(run(lc.reply("/positions ETH")), "No open real position on ETH.")

    def test_pnl_spans(self):
        now = 1_800_000_000.0
        main = FakeTicket(events=[(now - 3600, 5.0, True), (now - 3600, -0.2, False), (now - 3 * 86_400, -2.0, True)])
        lc, _ = make(main=main)
        out = run(lc.reply("/pnl"))
        self.assertIn("MAIN: today (UTC) +$4.80 (1W/0L)", out)
        self.assertIn("7 days +$2.80 (1W/1L)", out)

    def test_opening_trades_is_refused(self):
        lc, _ = make()
        for c in ("/open BTC 100", "/buy BTC", "/long ETH", "/auto on"):
            self.assertIn("not available from Telegram", run(lc.reply(c)))

    def test_levels_and_crowd(self):
        async def levels(sym):
            return {"price": 60000.0, "frames": [{"tf": "1h", "lean": "long", "supports": [{"lo": 59000.0, "hi": 59200.0}],
                                                  "resistances": [], "plan": {"status": "ok", "side": "long", "entry": 59200.0,
                                                                               "stop": 58800.0, "tp1": 60500.0, "rr": 2.1}}],
                    "warnings": ["sequence conflict"]}

        async def crowd(sym, iv):
            return {"period": iv, "window_label": "6 h", "verdict": {"tag": "FAKE UP?", "title": "Shorts closing",
                                                                     "why": "price up, OI down", "watch": "OI"},
                    "crowd_long_pct": 72.0, "top_long_pct": 62.0, "taker": 1.01, "funding_pct": 0.001}
        lc, _ = make(levels=levels, crowd=crowd)
        lv = run(lc.reply("/levels btc"))
        self.assertIn("▲ LONG limit 59,200.0", lv)
        self.assertIn("sequence conflict", lv)
        self.assertIn("FAKE UP?", run(lc.reply("/crowd BTC 1h")))
        self.assertIn("Which coin", run(lc.reply("/levels")))


class SafeExits(unittest.TestCase):
    def test_close_needs_confirm_then_cleans_leftover_orders(self):
        main = FakeTicket([pos("BTCUSDT")], [order(7, "BTCUSDT"), order(8, "BTCUSDT", typ="take_profit_market",
                                                                       reason="take-profit")])
        trader = FakeTrader({"BTCUSDT": {"side": "buy", "entry": 60000.0}})
        lc, _ = make(main=main, main_trader=trader)
        pre = run(lc.reply("/close btc"))
        self.assertIn("REAL MONEY · MAIN", pre)
        self.assertIn("2 stop / target order(s) are cancelled", pre)
        self.assertEqual(main.closed, [])                # nothing happens before /confirm
        done = run(lc.reply("/confirm"))
        self.assertIn("✅ MAIN BTC LONG closed", done)
        self.assertEqual(main.closed, ["BTCUSDT"])
        self.assertEqual(sorted(main.cancelled), ["7", "8"])
        self.assertEqual(trader.s["trades"][-1]["why"], "closed from Telegram")
        self.assertNotIn("BTCUSDT", trader.s["open"])
        self.assertIn("Nothing is waiting", run(lc.reply("/confirm")))   # one confirm, one action

    def test_confirm_expires_and_no_drops(self):
        main = FakeTicket([pos("BTCUSDT")])
        lc, now = make(main=main)
        run(lc.reply("/close BTC"))
        now[0] = PENDING_TTL_S + 1
        self.assertIn("Too late", run(lc.reply("/confirm")))
        run(lc.reply("/close BTC"))
        self.assertIn("Dropped", run(lc.reply("/no")))
        self.assertIn("Nothing is waiting", run(lc.reply("/confirm")))
        self.assertEqual(main.closed, [])

    def test_cancel_keeps_a_positions_stop(self):
        main = FakeTicket([pos("BTCUSDT")], [order(1, "BTCUSDT"),
                                             order(2, "BTCUSDT", "buy", "limit", False, 59000.0, None, "")])
        lc, _ = make(main=main)
        pre = run(lc.reply("/cancel BTC"))
        self.assertIn("Cancel 1 BTC entry order", pre)
        run(lc.reply("/confirm"))
        self.assertEqual(main.cancelled, ["2"])          # the stop-loss (1) stays

    def test_ambiguous_coin_asks_which_account(self):
        lc, _ = make(main=FakeTicket([pos("BTCUSDT")]), sub=FakeTicket([pos("BTCUSDT", "short")]))
        self.assertIn("say which", run(lc.reply("/close BTC")))
        self.assertIn("Close BTC SHORT", run(lc.reply("/close BTC sub")))
        self.assertIn("No account", run(lc.reply("/close BTC spot")))

    def test_nothing_to_close(self):
        lc, _ = make()
        self.assertIn("No open position on SOL", run(lc.reply("/close SOL")))
        self.assertIn("No open entry order on SOL", run(lc.reply("/cancel sol")))

    def test_position_changed_before_confirm(self):
        main = FakeTicket([pos("BTCUSDT")])
        lc, _ = make(main=main)
        run(lc.reply("/close BTC"))
        main.positions = [pos("BTCUSDT", "short")]
        self.assertIn("changed side", run(lc.reply("/confirm")))
        self.assertEqual(main.closed, [])
        run(lc.reply("/close BTC"))
        main.positions = []
        self.assertIn("already flat", run(lc.reply("/confirm")))

    def test_a_failed_close_says_so(self):
        class Refusing(FakeTicket):
            async def close_position(self, sym):
                raise ValueError("Binance said no")
        main = Refusing([pos("BTCUSDT")])
        lc, _ = make(main=main)
        run(lc.reply("/close BTC"))
        self.assertIn("NOT closed: Binance said no", run(lc.reply("/confirm")))


class Menu(unittest.IsolatedAsyncioTestCase):
    async def test_the_listener_registers_the_handlers_menu(self):
        from types import SimpleNamespace

        from arbbot.commands import TelegramListener
        lc, _ = make()
        sent = {}
        listener = TelegramListener(SimpleNamespace(api_base="x"), SimpleNamespace(session=None, token="t", _redact=str),
                                    lc)

        async def call(method, **kw):
            sent[method] = kw["body"]
            return 200, {"ok": True}
        listener._call = call
        await listener._register_menu()
        self.assertEqual([c["command"] for c in sent["setMyCommands"]["commands"]], [c for c, _ in LIVE_MENU])


if __name__ == "__main__":
    unittest.main()
