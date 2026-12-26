import asyncio
import time
import unittest
from datetime import datetime

import aiohttp

from core.config import Settings
from core.scanner import Scanner, split_multiplier
from core.strategy import check, evaluate, origin_label
from aggregators.dexscreener import DexScreener, real_liquidity
from exchanges.base import ExchangeError
from exchanges.bingx import BingX
from exchanges.bybit import Bybit
from models import CoinStats, DexPrice, DexToken, Ticker
from core.tracker import Journal, PriceHistory
from utils.format import close_message, signal_message


def ticker(**kw):
    base = dict(exchange="bybit", symbol="FOOUSDT", base="FOO", bid=1.10, ask=1.101,
                last=1.10, volume24=5_000_000, change24_pct=35.0)
    base.update(kw)
    if "ask" not in kw:
        base["ask"] = base["bid"] * 1.001
    return Ticker(**base)


def dex_price(**kw):
    base = dict(chain="solana", address="MintFoo", pair_address="p", dex_id="raydium",
                price_usd=1.0, liquidity_usd=500_000, volume24_usd=1e6, url="https://dexscreener.com/x")
    base.update(kw)
    return DexPrice(**base)


SETTINGS = Settings(volume_usdt=100, min_profit_usdt=1.0, min_spread_pct=2.0)


class StrategyTests(unittest.TestCase):
    def test_signal_math(self):
        sig = evaluate(ticker(), dex_price(), SETTINGS)
        self.assertIsNotNone(sig)
        self.assertAlmostEqual(sig.spread_pct, 10.0, places=6)
        # short at bid 1.10, buy back at the DEX price 1.0 plus the bid/ask gap (0.001), fees 2 x 0.04%
        book = 0.001
        gross = (1.10 - 1.0 * (1 + book)) / 1.10
        self.assertAlmostEqual(sig.net_usdt, (gross - 0.0008) * 100, places=6)
        self.assertNotIn("dex_fee", sig.costs)  # nothing is bought on the DEX

    def test_dex_liquidity_is_not_a_cost(self):
        a = evaluate(ticker(), dex_price(liquidity_usd=20_000), SETTINGS)
        b = evaluate(ticker(), dex_price(liquidity_usd=5_000_000), SETTINGS)
        self.assertAlmostEqual(a.net_usdt, b.net_usdt, places=9)

    def test_filters(self):
        s = SETTINGS
        self.assertIsNone(evaluate(ticker(bid=1.01), dex_price(), s))  # spread too small
        self.assertIsNone(evaluate(ticker(bid=3.0), dex_price(), s))  # too large: a different token
        self.assertIsNone(evaluate(ticker(), dex_price(liquidity_usd=1000), s))
        self.assertIsNone(evaluate(ticker(volume24=1000), dex_price(), s))
        # dead pool: 700M$ of "liquidity" but 6$ traded in 24h: the price is stale
        self.assertIsNone(evaluate(ticker(), dex_price(liquidity_usd=719e6, volume24_usd=6), s))
        self.assertIsNone(evaluate(ticker(bid=0.9), dex_price(), s))  # futures cheaper than the DEX

    def test_fees_can_eat_the_profit(self):
        s = Settings(volume_usdt=100, min_profit_usdt=1.0, min_spread_pct=2.0)
        self.assertIsNotNone(evaluate(ticker(bid=1.05), dex_price(), s))  # spread 5%, net about 4.8$
        s.cex_fee_pct = 3.0  # 2 x 3% = 6% of fees, more than the spread
        self.assertIsNone(evaluate(ticker(bid=1.05), dex_price(), s))

    def test_split_multiplier(self):
        self.assertEqual(split_multiplier("1000PEPE"), ("PEPE", 1000))
        self.assertEqual(split_multiplier("1MBABYDOGE"), ("BABYDOGE", 1_000_000))
        self.assertEqual(split_multiplier("pepe"), ("PEPE", 1))

    def test_config_validation(self):
        with self.assertRaises(ValueError):
            Settings(exchanges=["mexc"]).validate()
        with self.assertRaises(ValueError):
            Settings(exchanges=[]).validate()

    def test_message(self):
        text = signal_message(evaluate(ticker(), dex_price(), SETTINGS))
        self.assertIn("Short futures on Bybit", text)
        self.assertIn("https://www.bybit.com/trade/usdt/FOOUSDT", text)
        self.assertIn("Contract: MintFoo", text)
        self.assertIn("volume 24h 1,000,000$", text)
        self.assertIn("Net profit of the short", text)
        self.assertIn("Origin:", text)
        self.assertIn("History: no closed signals", text)


class FakeGet:
    def __init__(self, payload):
        self.payload = payload

    async def __call__(self, path, params=None):
        self.path, self.params = path, params
        return self.payload


class ExchangeParsingTests(unittest.IsolatedAsyncioTestCase):
    async def test_bybit(self):
        ex = Bybit()
        ex._get = FakeGet({"retCode": 0, "result": {"list": [
            {"symbol": "FOOUSDT", "bid1Price": "1.09", "ask1Price": "1.11", "lastPrice": "1.1",
             "turnover24h": "5000000", "price24hPcnt": "0.35"},
            {"symbol": "1000PEPEUSDT", "bid1Price": "0.01", "ask1Price": "0.011", "lastPrice": "0.01",
             "turnover24h": "9", "price24hPcnt": "0.01"},
            {"symbol": "BTC-26DEC25", "bid1Price": "1", "ask1Price": "1"},  # dated contract: skipped
            {"symbol": "FOOUSDC", "bid1Price": "1", "ask1Price": "1"},  # not USDT: skipped
            {"symbol": "DEADUSDT", "bid1Price": "0", "ask1Price": "0"},  # no order book: skipped
        ]}})
        tickers = await ex.get_tickers()
        self.assertEqual([t.symbol for t in tickers], ["FOOUSDT", "1000PEPEUSDT"])
        foo = tickers[0]
        self.assertEqual((foo.base, foo.bid, foo.ask, foo.volume24), ("FOO", 1.09, 1.11, 5_000_000))
        self.assertAlmostEqual(foo.change24_pct, 35.0)
        self.assertEqual(tickers[1].base, "1000PEPE")
        self.assertEqual(ex._get.params, {"category": "linear"})

    async def test_bingx(self):
        ex = BingX()
        ex._get = FakeGet({"code": 0, "data": [
            {"symbol": "FOO-USDT", "lastPrice": "1.1", "bidPrice": "1.09", "askPrice": "1.11",
             "quoteVolume": "5000000", "priceChangePercent": "35.0"},
            {"symbol": "BAR-USDT", "lastPrice": "2", "quoteVolume": "1", "priceChangePercent": "1"},
            {"symbol": "BAZ-USDC", "lastPrice": "2"},
        ]})
        tickers = await ex.get_tickers()
        self.assertEqual([t.symbol for t in tickers], ["FOO-USDT", "BAR-USDT"])
        self.assertEqual((tickers[0].base, tickers[0].change24_pct, tickers[0].bid), ("FOO", 35.0, 1.09))
        self.assertEqual(tickers[1].bid, 2.0)  # no order book: last price

    async def test_errors(self):
        bybit, bingx = Bybit(), BingX()
        bybit._get = FakeGet({"retCode": 10001, "retMsg": "bad"})
        bingx._get = FakeGet({"code": 100400, "msg": "bad"})
        with self.assertRaises(ExchangeError):
            await bybit.get_tickers()
        with self.assertRaises(ExchangeError):
            await bingx.get_tickers()


class StrategyFilterTests(unittest.TestCase):
    S = Settings(volume_usdt=100, min_profit_usdt=0.5, min_spread_pct=1.5)

    def test_few_trades_in_pool_is_rejected(self):
        self.assertEqual(check(ticker(bid=1.05), dex_price(txns_h1=6), self.S)[1], "too few pool trades in 1h")
        self.assertIsNotNone(check(ticker(bid=1.05), dex_price(txns_h1=284), self.S)[0])

    def test_no_trades_in_last_5_minutes_is_rejected(self):
        self.assertEqual(check(ticker(bid=1.05), dex_price(txns_h1=300, txns_m5=0), self.S)[1],
                         "no pool trades in 5 min")
        self.assertIsNotNone(check(ticker(bid=1.05), dex_price(txns_h1=300, txns_m5=4), self.S)[0])

    def test_unknown_txns_is_not_a_reason_to_reject(self):
        self.assertIsNotNone(check(ticker(bid=1.05), dex_price(), self.S)[0])

    def test_origin_label(self):
        self.assertEqual(origin_label(3.0, -1.0, "BingX"), "BingX (PUMP)")
        self.assertEqual(origin_label(0.2, -5.0), "DEX (DUMP)")
        self.assertEqual(origin_label(0.2, 0.1), "none (idle spread)")
        self.assertEqual(origin_label(None, 2.0), "n/a")

    def test_message_shows_origin_and_moves(self):
        sig = check(ticker(bid=1.05), dex_price(change_m5=-1.0), self.S)[0]
        sig.futures_move_pct = 3.0
        text = signal_message(sig)
        self.assertIn("Origin: Bybit (PUMP) [F: 3% VS D: -1%]", text)
        

class FakeExchange:
    def __init__(self, tickers=None, error=None):
        self.tickers, self.error = tickers or [], error

    async def get_tickers(self):
        if self.error:
            raise ExchangeError(self.error)
        return self.tickers

    async def close(self):
        pass


class FakeDex:
    def __init__(self, price):
        self.price = price
        self.token = DexToken("FOO", "solana", "MintFoo")

    def is_cached(self, symbol):
        return True

    def get_cached(self, symbol):
        return self.token if symbol == "FOO" else None

    async def resolve(self, symbol):
        return self.get_cached(symbol)

    async def prices(self, tokens):
        return {self.price.address: self.price}


class ScannerTests(unittest.IsolatedAsyncioTestCase):
    def make(self, exchanges, price=None, **kw):
        sent = []

        async def notify(text):
            sent.append(text)

        s = Settings(volume_usdt=100, min_profit_usdt=1.0, min_spread_pct=2.0, journal_path="", **kw)
        return Scanner(s, exchanges, FakeDex(price or dex_price()), notify), sent

    async def test_one_message_per_opportunity_not_per_pass(self):
        sc, sent = self.make({"bybit": FakeExchange([ticker()])})
        for _ in range(3):
            self.assertEqual(await sc.tick(), 1)
        self.assertEqual(len(sent), 1)
        self.assertIn("FOO/USDT", sent[0])

    async def test_repeat_sec_brings_back_message_every_pass(self):
        sc, sent = self.make({"bybit": FakeExchange([ticker()])}, repeat_sec=1e-9)
        for _ in range(3):
            await sc.tick()
        self.assertEqual(len(sent), 3)

    async def test_new_message_after_opportunity_closed_and_returned(self):
        ex = FakeExchange([ticker()])
        sc, sent = self.make({"bybit": ex})
        await sc.tick()
        ex.tickers = [ticker(bid=1.01, ask=1.011)]
        await sc.tick()
        await sc.tick()  # two missed passes = closed, a result message arrives
        self.assertEqual(len(sent), 2)
        self.assertIn("spread converged", sent[1])
        ex.tickers = [ticker()]
        await sc.tick()
        self.assertEqual(len(sent), 3)  # it came back: a new message again

    async def test_no_message_when_opportunity_is_gone(self):
        ex = FakeExchange([ticker()])
        sc, sent = self.make({"bybit": ex})
        await sc.tick()
        ex.tickers = [ticker(bid=1.01, ask=1.011)]  # the spread converged
        self.assertEqual(await sc.tick(), 0)
        self.assertEqual(len(sent), 1)

    async def test_coin_on_two_exchanges_only_best_is_sent(self):
        bingx = ticker(exchange="bingx", symbol="FOO-USDT", bid=1.15, ask=1.151)
        sc, sent = self.make({"bybit": FakeExchange([ticker()]), "bingx": FakeExchange([bingx])})
        self.assertEqual(await sc.tick(), 1)
        self.assertEqual(len(sent), 1)
        self.assertIn("Short futures on BingX", sent[0])  # more profitable
        self.assertIn("Also on the other exchange", sent[0])
        self.assertIn("Bybit", sent[0])

    async def test_one_exchange_down_other_works(self):
        sc, sent = self.make({"bingx": FakeExchange(error="down"), "bybit": FakeExchange([ticker()])})
        self.assertEqual(await sc.tick(), 1)
        self.assertEqual(len(sent), 1)

    async def test_all_down_raises(self):
        sc, sent = self.make({"bybit": FakeExchange(error="down")})
        with self.assertRaises(ExchangeError):
            await sc.tick()
        self.assertEqual(sent, [])

    async def test_blacklisted_coin_is_skipped(self):
        sc, sent = self.make({"bybit": FakeExchange([ticker()])}, black_list={"FOO"})
        self.assertEqual(await sc.tick(), 0)
        self.assertEqual(sent, [])

    async def test_multiplier_contract_is_scaled(self):
        # The 1000FOO futures costs 1100, the FOO token on the DEX is 1.0: a 10% spread
        t = ticker(symbol="1000FOOUSDT", base="1000FOO", bid=1100.0, ask=1101.0)
        sc, _ = self.make({"bybit": FakeExchange([t])})
        self.assertEqual(await sc.tick(), 1)


class DexResolveTests(unittest.IsolatedAsyncioTestCase):
    async def test_single_letter_symbol_makes_no_request(self):
        d, calls = DexScreener(1000), []

        async def get(path):
            calls.append(path)
            return {}

        d._get = get
        self.assertIsNone(await d.resolve("W"))
        self.assertEqual(calls, [])
        self.assertTrue(d.is_cached("W"))  # not requested again

    async def test_http_400_is_remembered_as_miss(self):
        d, calls = DexScreener(1000), []

        async def get(path):
            calls.append(path)
            raise aiohttp.ClientResponseError(None, (), status=400, message="Bad Request")

        d._get = get
        self.assertIsNone(await d.resolve("WXYZ"))
        self.assertIsNone(await d.resolve("WXYZ"))
        self.assertEqual(len(calls), 1)


class RealLiquidityTests(unittest.TestCase):
    def test_one_sided_pool_is_dead(self):
        # CC: 10 billion tokens at 0.072$ give "719M$", but the pool holds only 23 USDC
        pair = {"priceUsd": "0.072", "priceNative": "0.072",
                "liquidity": {"usd": 719e6, "base": 9.99e9, "quote": 23.3}}
        self.assertLess(real_liquidity(pair), 100)

    def test_balanced_pool(self):
        pair = {"priceUsd": "2", "priceNative": "2", "liquidity": {"usd": 4e6, "base": 1e6, "quote": 2e6}}
        self.assertAlmostEqual(real_liquidity(pair), 4e6)

    def test_quote_priced_in_sol(self):
        # token 0.5$ = 0.0025 SOL, so SOL = 200$; the pool has 10k SOL = 2M$ and 4M tokens = 2M$
        pair = {"priceUsd": "0.5", "priceNative": "0.0025",
                "liquidity": {"usd": 4e6, "base": 4e6, "quote": 10_000}}
        self.assertAlmostEqual(real_liquidity(pair), 4e6)

    def test_without_breakdown_falls_back_to_usd(self):
        self.assertEqual(real_liquidity({"priceUsd": "1", "liquidity": {"usd": 123}}), 123)


class DexPoolChoiceTests(unittest.IsolatedAsyncioTestCase):
    @staticmethod
    def pair(addr, liq, vol, price="1.0"):
        return {"chainId": "solana", "baseToken": {"symbol": "FOO", "address": addr}, "priceUsd": price,
                "liquidity": {"usd": liq}, "volume": {"h24": vol}, "pairAddress": "p" + addr}

    async def test_dead_pool_is_ignored_and_busiest_pool_wins(self):
        d = DexScreener(1000, min_volume_usd=50_000)

        async def get(path):
            return {"pairs": [
                self.pair("Dead", 719e6, 6),  # huge "liquidity", no trading
                self.pair("Busy", 2e6, 900_000),
                self.pair("Quiet", 5e6, 60_000),
            ]}

        d._get = get
        token = await d.resolve("FOO")
        self.assertEqual(token.address, "Busy")

    async def test_only_dead_pools_means_not_found(self):
        d = DexScreener(1000, min_volume_usd=50_000)

        async def get(path):
            return {"pairs": [self.pair("Dead", 719e6, 6)]}

        d._get = get
        self.assertIsNone(await d.resolve("FOO"))

    async def test_prices_use_most_traded_pool(self):
        d = DexScreener(1000)

        async def get(path):
            return {"pairs": [self.pair("T", 9e6, 10, price="0.5"), self.pair("T", 1e6, 700_000, price="1.0")]}

        d._get = get
        prices = await d.prices([DexToken("FOO", "solana", "T")])
        self.assertEqual(prices["T"].price_usd, 1.0)


class ResolveLoopTests(unittest.IsolatedAsyncioTestCase):
    def make(self, failures):
        resolved = []

        class Dex:
            def is_cached(self, symbol):
                return False

            def get_cached(self, symbol):
                return None

            async def resolve(self, symbol):
                resolved.append(symbol)
                if symbol in failures:
                    raise failures[symbol]

            async def prices(self, tokens):
                return {}

        async def notify(text):
            pass

        s = Settings(resolve_per_tick=10)
        return Scanner(s, {}, Dex(), notify), resolved

    async def test_bad_symbol_does_not_block_the_rest(self):
        sc, resolved = self.make({"BAD": ValueError("boom")})
        await sc._resolve_new([ticker(base="BAD"), ticker(base="FOO", symbol="FOOUSDT")])
        self.assertEqual(resolved, ["BAD", "FOO"])

    async def test_rate_limit_stops_the_loop(self):
        sc, resolved = self.make({"BAD": RuntimeError("DexScreener rate limit (429)")})
        await sc._resolve_new([ticker(base="BAD"), ticker(base="FOO", symbol="FOOUSDT")])
        self.assertEqual(resolved, ["BAD"])


if __name__ == "__main__":
    unittest.main()


class ScannerExtrasTests(unittest.IsolatedAsyncioTestCase):
    def make(self, exchange, **kw):
        sent = []

        async def notify(text):
            sent.append(text)

        s = Settings(volume_usdt=100, min_profit_usdt=1.0, min_spread_pct=2.0, journal_path="", **kw)
        return Scanner(s, {"bybit": exchange}, FakeDex(dex_price()), notify), sent

    async def test_new_listing_skips_cex_volume_floor_and_is_marked(self):
        ex = FakeExchange([ticker(symbol="BARUSDT", base="BAR", volume24=1e9)])
        sc, sent = self.make(ex, min_cex_volume_usd=50_000)
        await sc.tick()  # the first pass is the baseline
        ex.tickers.append(ticker(volume24=1_000))  # FOO appeared later with almost no turnover
        self.assertEqual(await sc.tick(), 1)
        self.assertIn("🆕", sent[0])

    async def test_listed_before_start_is_not_new(self):
        sc, _ = self.make(FakeExchange([ticker(volume24=1_000)]), min_cex_volume_usd=50_000)
        self.assertEqual(await sc.tick(), 0)


class AmbiguityTests(unittest.IsolatedAsyncioTestCase):
    def pairs(self, vol2):
        def pair(addr, vol):
            return {"chainId": "solana", "pairAddress": "p" + addr, "baseToken": {"symbol": "FOO", "address": addr},
                    "priceUsd": "1", "priceNative": "1", "volume": {"h24": vol},
                    "liquidity": {"usd": 100_000, "base": 50_000, "quote": 50_000}}
        return {"pairs": [pair("A", 100_000), pair("B", vol2)]}

    async def resolve(self, vol2, ratio=0.3):
        dex = DexScreener(1000, min_volume_usd=1000, ambiguity_ratio=ratio, manual_map_path="/nonexistent.json")

        async def fake(path):
            return self.pairs(vol2)

        dex._get = fake
        return await dex.resolve("FOO")

    async def test_two_busy_tokens_with_same_ticker_are_skipped(self):
        self.assertIsNone(await self.resolve(60_000))

    async def test_tiny_clone_is_ignored(self):
        self.assertEqual((await self.resolve(5_000)).address, "A")

    async def test_check_can_be_disabled(self):
        self.assertIsNotNone(await self.resolve(60_000, ratio=0))


class DexParsingTests(unittest.IsolatedAsyncioTestCase):
    async def test_price_change_and_txns_are_parsed(self):
        dex = DexScreener(1000, manual_map_path="/nonexistent.json")

        async def fake(path):
            return {"pairs": [{"chainId": "solana", "pairAddress": "p", "dexId": "raydium", "url": "u",
                               "baseToken": {"symbol": "FOO", "address": "A"}, "priceUsd": "2",
                               "priceNative": "0.01", "volume": {"h24": 9000},
                               "priceChange": {"h24": 12.5}, "txns": {"h1": {"buys": 3, "sells": 4}},
                               "liquidity": {"usd": 50_000, "base": 12_500, "quote": 125}}]}

        dex._get = fake
        res = await dex.prices([DexToken("FOO", "solana", "A")])
        self.assertEqual(res["A"].change_h24, 12.5)
        self.assertEqual(res["A"].txns_h1, 7)

    async def test_missing_fields_mean_unknown(self):
        dex = DexScreener(1000, manual_map_path="/nonexistent.json")

        async def fake(path):
            return {"pairs": [{"chainId": "solana", "baseToken": {"symbol": "FOO", "address": "A"},
                               "priceUsd": "2", "volume": {"h24": 9000}}]}

        dex._get = fake
        res = await dex.prices([DexToken("FOO", "solana", "A")])
        self.assertIsNone(res["A"].change_h24)
        self.assertEqual(res["A"].txns_h1, -1)


class PriceHistoryTests(unittest.TestCase):
    def test_frozen_dex_price_while_futures_moves(self):
        h = PriceHistory(300)
        for i in range(13):  # 2 minutes at 10 s steps: the DEX is flat, the futures rises 1%
            h.add("k", 1.0, 1.10 + i * 0.001, now=1000 + i * 10)
        self.assertTrue(h.frozen("k", 120, 0.5, now=1120))

    def test_moving_dex_price_is_not_frozen(self):
        h = PriceHistory(300)
        for i in range(13):
            h.add("k", 1.0 + i * 0.0001, 1.10 + i * 0.001, now=1000 + i * 10)
        self.assertFalse(h.frozen("k", 120, 0.5, now=1120))

    def test_flat_futures_is_not_frozen_evidence(self):
        h = PriceHistory(300)
        for i in range(13):
            h.add("k", 1.0, 1.10, now=1000 + i * 10)
        self.assertFalse(h.frozen("k", 120, 0.5, now=1120))

    def test_not_enough_history_never_blocks(self):
        h = PriceHistory(300)
        h.add("k", 1.0, 1.10, now=1000)
        h.add("k", 1.0, 1.20, now=1010)
        self.assertFalse(h.frozen("k", 120, 0.5, now=1010))
        self.assertIsNone(h.futures_move("k", 300, now=1010))

    def test_futures_move_over_window(self):
        h = PriceHistory(600)
        h.add("k", 1.0, 1.00, now=1000)
        h.add("k", 1.0, 1.03, now=1250)
        self.assertAlmostEqual(h.futures_move("k", 300, now=1250), 3.0, places=6)


CONVERGED = {"MintFoo": "spread below minimum"}


class JournalTests(unittest.TestCase):
    def signal(self):
        return evaluate(ticker(bid=1.05), dex_price(), Settings(volume_usdt=100, min_profit_usdt=0.5, min_spread_pct=1.5))

    def test_close_after_grace_and_pnl(self):
        import csv, os, tempfile
        path = os.path.join(tempfile.mkdtemp(), "log.csv")
        j = Journal(path, cex_fee_pct=0.04)
        sig = self.signal()
        self.assertEqual(j.update([sig], {}, now=0), [])
        gone = {"bybit:FOOUSDT": ticker(bid=1.0, ask=1.02)}  # price converged: buy back at 1.02
        self.assertEqual(j.update([], gone, now=60), [])  # one miss is not a close yet
        closed = j.update([], gone, now=120, reasons=CONVERGED)
        self.assertEqual(len(closed), 1)
        self.assertAlmostEqual(closed[0].minutes, 2.0)
        self.assertAlmostEqual(closed[0].pnl_pct, (1.05 - 1.02) / 1.05 * 100 - 0.08, places=6)
        self.assertIn("✅", close_message(closed[0]))
        self.assertIn("spread converged", close_message(closed[0]))
        with open(path, encoding="utf-8") as f:
            rows = list(csv.reader(f))
        self.assertEqual(len(rows), 2)  # header and one row

    def test_comeback_after_one_miss_is_same_event(self):
        j = Journal("", 0.04)
        sig = self.signal()
        j.update([sig], {}, now=0)
        j.update([], {}, now=10)
        j.update([sig], {}, now=20)
        self.assertEqual(j.update([], {}, now=30), [])  # the miss counter was reset

    def test_loss_is_marked(self):
        j = Journal("", 0.04)
        j.update([self.signal()], {}, now=0)
        losing = {"bybit:FOOUSDT": ticker(bid=1.2, ask=1.21)}
        j.update([], losing, now=10)
        closed = j.update([], losing, now=20, reasons=CONVERGED)
        self.assertLess(closed[0].pnl_pct, 0)
        self.assertIn("❌", close_message(closed[0]))


class ScannerFreezeTests(unittest.IsolatedAsyncioTestCase):
    def make(self):
        sent = []

        async def notify(text):
            sent.append(text)

        s = Settings(volume_usdt=100, min_profit_usdt=1.0, min_spread_pct=2.0, journal_path="")
        return Scanner(s, {"bybit": FakeExchange([ticker()])}, FakeDex(dex_price()), notify), sent

    async def test_signal_is_not_delayed_without_history(self):
        sc, sent = self.make()
        self.assertEqual(await sc.tick(), 1)

    async def test_frozen_pool_is_rejected(self):
        sc, sent = self.make()
        now = time.monotonic()
        for i in range(13):  # history: the DEX price is flat for 2 minutes while the futures goes up
            sc.history.add("bybit:FOOUSDT", 1.0, 1.05 + i * 0.002, now=now - 120 + i * 10)
        self.assertEqual(await sc.tick(), 0)
        self.assertEqual(sent, [])


class DexMomentumParsingTests(unittest.IsolatedAsyncioTestCase):
    async def test_five_minute_fields(self):
        dex = DexScreener(1000, manual_map_path="/nonexistent.json")

        async def fake(path):
            return {"pairs": [{"chainId": "solana", "baseToken": {"symbol": "FOO", "address": "A"},
                               "priceUsd": "2", "volume": {"h24": 9000},
                               "priceChange": {"m5": -1.2}, "txns": {"m5": {"buys": 2, "sells": 3}}}]}

        dex._get = fake
        res = (await dex.prices([DexToken("FOO", "solana", "A")]))["A"]
        self.assertEqual(res.change_m5, -1.2)
        self.assertEqual(res.txns_m5, 5)


class CoinStatsTests(unittest.TestCase):
    def close_event(self, journal, now, ask):
        journal.update([JournalTests().signal()], {}, now=now)
        gone = {"bybit:FOOUSDT": ticker(bid=ask - 0.01, ask=ask)}
        journal.update([], gone, now=now + 60)
        return journal.update([], gone, now=now + 120, reasons=CONVERGED)[0]

    def test_stats_survive_restart_and_count_wins_draws_losses(self):
        import os, tempfile
        path = os.path.join(tempfile.mkdtemp(), "log.csv")
        j = Journal(path, cex_fee_pct=0.04)
        self.assertIsNone(j.stats("MintFoo"))
        self.close_event(j, 0, 1.02)  # win
        self.close_event(j, 1000, 1.06)  # entry 1.05, buy back 1.06: loss
        self.close_event(j, 2000, 1.03)  # win
        s = Journal(path, cex_fee_pct=0.04).stats("MintFoo")  # a fresh journal reads the CSV
        self.assertEqual((s.closed, s.wins, s.losses), (3, 2, 1))
        self.assertAlmostEqual(s.avg_minutes, 2.0, places=1)
        self.assertAlmostEqual(s.day_pct, s.total_pct, places=6)

    def test_message_shows_history_and_market_cap(self):
        sig = JournalTests().signal()
        sig.market_cap, sig.history = 2_500_000, CoinStats(61, 48, 2, 11, 3.1, 210.0, 210.0, 106.0)
        text = signal_message(sig)
        self.assertIn("Market cap: $2.5M", text)
        self.assertIn("Win / Draw / Lose: 48 / 2 / 11", text)
        self.assertIn("Total / Week / 24H: +210% / +210% / +106%", text)
        self.assertIn("Avg close time: 3 min", text)

    def test_fdv_is_used_when_market_cap_is_unknown(self):
        sig = JournalTests().signal()
        sig.fdv = 12_000_000
        self.assertIn("FDV: $12.0M", signal_message(sig))

    def test_scanner_attaches_history(self):
        sent = []

        async def notify(text):
            sent.append(text)

        s = Settings(volume_usdt=100, min_profit_usdt=1.0, min_spread_pct=2.0, journal_path="")
        sc = Scanner(s, {"bybit": FakeExchange([ticker()])}, FakeDex(dex_price()), notify)
        sc.journal._records["MintFoo"] = [(datetime.now(), 5.0, 2.0)]
        asyncio.run(sc.tick())
        self.assertIn("Win / Draw / Lose: 1 / 0 / 0", sent[0])


class MarketCapParsingTests(unittest.IsolatedAsyncioTestCase):
    async def test_market_cap_and_fdv_are_parsed(self):
        dex = DexScreener(1000, manual_map_path="/nonexistent.json")

        async def fake(path):
            return {"pairs": [{"chainId": "solana", "baseToken": {"symbol": "FOO", "address": "A"},
                               "priceUsd": "2", "volume": {"h24": 9000}, "marketCap": 2_500_000, "fdv": 3_000_000}]}

        dex._get = fake
        res = (await dex.prices([DexToken("FOO", "solana", "A")]))["A"]
        self.assertEqual((res.market_cap, res.fdv), (2_500_000, 3_000_000))


class DroppedOutTests(unittest.TestCase):
    def test_filter_drop_is_not_a_convergence_and_not_counted(self):
        import os, tempfile
        path = os.path.join(tempfile.mkdtemp(), "log.csv")
        j = Journal(path, cex_fee_pct=0.04)
        sig = JournalTests().signal()
        j.update([sig], {}, now=0)
        same = {"bybit:FOOUSDT": ticker(bid=1.05, ask=1.05)}  # prices did not move at all
        why = {"MintFoo": "DEX liquidity"}
        j.update([], same, now=60, reasons=why)
        closed = j.update([], same, now=120, reasons=why)[0]
        self.assertFalse(closed.converged)
        text = close_message(closed)
        self.assertIn("dropped out of signals", text)
        self.assertIn("Reason: DEX liquidity", text)
        self.assertIn("Not counted in the statistics", text)
        self.assertIsNone(j.stats("MintFoo"))
        self.assertIsNone(Journal(path, 0.04).stats("MintFoo"))  # also after a restart

    def test_small_results_are_not_shown_as_minus_zero(self):
        sig = JournalTests().signal()
        sig.history = CoinStats(2, 0, 1, 1, 4.0, -0.04, -0.04, -0.04)
        self.assertNotIn("-0%", signal_message(sig))


class WatchTests(unittest.IsolatedAsyncioTestCase):
    def make(self, **kw):
        async def notify(text):
            pass

        s = Settings(volume_usdt=100, min_profit_usdt=1.0, min_spread_pct=2.0, journal_path="", **kw)
        quiet = ticker(volume24=1_000, change24_pct=0.1)  # low volume and not a gainer
        return Scanner(s, {"bybit": FakeExchange([quiet])}, FakeDex(dex_price()), notify)

    async def test_ordinary_quiet_coin_is_not_checked(self):
        sc = self.make(min_cex_volume_usd=50_000)
        self.assertEqual(await sc.tick(), 0)

    async def test_watched_coin_is_checked_and_logged(self):
        sc = self.make(min_cex_volume_usd=50_000, watch={"FOO"})
        with self.assertLogs("core.scanner", level="INFO") as logs:
            self.assertEqual(await sc.tick(), 1)
        self.assertTrue(any("WATCH FOO on bybit" in line and "SIGNAL" in line for line in logs.output))

    async def test_watch_logs_reason_when_rejected(self):
        sc = self.make(watch={"FOO"}, min_dex_liquidity_usd=10_000_000)
        with self.assertLogs("core.scanner", level="INFO") as logs:
            await sc.tick()
        self.assertTrue(any("WATCH FOO" in line and "DEX liquidity" in line for line in logs.output))

    async def test_watch_reports_missing_contract(self):
        sc = self.make(watch={"NOPE"})
        with self.assertLogs("core.scanner", level="INFO") as logs:
            await sc.tick()
        self.assertTrue(any("WATCH NOPE: no futures contract" in line for line in logs.output))
