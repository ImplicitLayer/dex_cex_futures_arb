import unittest

import aiohttp

from core.config import Settings
from core.scanner import Scanner, split_multiplier
from core.strategy import evaluate
from aggregators.dexscreener import DexScreener, real_liquidity
from exchanges.base import ExchangeError
from exchanges.bingx import BingX
from exchanges.bybit import Bybit
from models import DexPrice, DexToken, Ticker
from utils.format import signal_message


def ticker(**kw):
    base = dict(exchange="bybit", symbol="FOOUSDT", base="FOO", bid=1.10, ask=1.101,
                last=1.10, volume24=5_000_000, change24_pct=35.0)
    base.update(kw)
    return Ticker(**base)


def dex_price(**kw):
    base = dict(chain="solana", address="MintFoo", pair_address="p", dex_id="raydium",
                price_usd=1.0, liquidity_usd=500_000, volume24_usd=1e6, url="https://dexscreener.com/x")
    base.update(kw)
    return DexPrice(**base)


SETTINGS = Settings(volume_usdt=100, min_profit_usdt=1.0, min_spread_pct=2.0, gas_usd=0.0)


class StrategyTests(unittest.TestCase):
    def test_signal_math(self):
        sig = evaluate(ticker(), dex_price(), SETTINGS)
        self.assertIsNotNone(sig)
        self.assertAlmostEqual(sig.spread_pct, 10.0, places=6)
        buy = 1.0 * (1 + 0.0004 + 0.003)  # проскальзывание 2*100/500000 + комиссия DEX 0.3%
        expected = ((1.10 - buy) / buy - 0.0008) * 100
        self.assertAlmostEqual(sig.net_usdt, expected, places=6)

    def test_filters(self):
        s = SETTINGS
        self.assertIsNone(evaluate(ticker(bid=1.01), dex_price(), s))  # спред мал
        self.assertIsNone(evaluate(ticker(bid=3.0), dex_price(), s))  # слишком велик → не тот токен
        self.assertIsNone(evaluate(ticker(), dex_price(liquidity_usd=1000), s))
        self.assertIsNone(evaluate(ticker(volume24=1000), dex_price(), s))
        # мёртвый пул: «ликвидность» 700M$, но торгов за сутки на 6$ — цена устарела
        self.assertIsNone(evaluate(ticker(), dex_price(liquidity_usd=719e6, volume24_usd=6), s))
        self.assertIsNone(evaluate(ticker(bid=0.9), dex_price(), s))  # фьючерс дешевле DEX

    def test_costs_can_eat_the_profit(self):
        s = Settings(volume_usdt=100, min_profit_usdt=1.0, min_spread_pct=2.0, gas_usd=0.0)
        self.assertIsNotNone(evaluate(ticker(bid=1.05), dex_price(), s))  # спред 5%, чисто ≈4.5$
        s.gas_usd = 5.0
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
        self.assertIn("Шорт фьючерса на Bybit", text)
        self.assertIn("https://www.bybit.com/trade/usdt/FOOUSDT", text)
        self.assertIn("Контракт: MintFoo", text)
        self.assertIn("объём 24ч 1,000,000$", text)
        self.assertIn("Чистый спред", text)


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
            {"symbol": "BTC-26DEC25", "bid1Price": "1", "ask1Price": "1"},  # датированный — пропуск
            {"symbol": "FOOUSDC", "bid1Price": "1", "ask1Price": "1"},  # не USDT — пропуск
            {"symbol": "DEADUSDT", "bid1Price": "0", "ask1Price": "0"},  # нет стакана — пропуск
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
        self.assertEqual(tickers[1].bid, 2.0)  # нет стакана → последняя цена

    async def test_errors(self):
        bybit, bingx = Bybit(), BingX()
        bybit._get = FakeGet({"retCode": 10001, "retMsg": "bad"})
        bingx._get = FakeGet({"code": 100400, "msg": "bad"})
        with self.assertRaises(ExchangeError):
            await bybit.get_tickers()
        with self.assertRaises(ExchangeError):
            await bingx.get_tickers()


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

        s = Settings(volume_usdt=100, min_profit_usdt=1.0, min_spread_pct=2.0, gas_usd=0.0, **kw)
        return Scanner(s, exchanges, FakeDex(price or dex_price()), notify), sent

    async def test_message_on_every_pass_even_for_same_coin(self):
        sc, sent = self.make({"bybit": FakeExchange([ticker()])})
        self.assertEqual(await sc.tick(), 1)
        self.assertEqual(await sc.tick(), 1)
        self.assertEqual(await sc.tick(), 1)
        self.assertEqual(len(sent), 3)  # без кулдаунов: каждый проход — новое сообщение
        self.assertTrue(all("FOO/USDT" in t for t in sent))

    async def test_no_message_when_opportunity_is_gone(self):
        ex = FakeExchange([ticker()])
        sc, sent = self.make({"bybit": ex})
        await sc.tick()
        ex.tickers = [ticker(bid=1.01, ask=1.011)]  # спред сошёлся
        self.assertEqual(await sc.tick(), 0)
        self.assertEqual(len(sent), 1)

    async def test_separate_message_per_coin_best_first(self):
        bingx = ticker(exchange="bingx", symbol="FOO-USDT", bid=1.15, ask=1.151)
        sc, sent = self.make({"bybit": FakeExchange([ticker()]), "bingx": FakeExchange([bingx])})
        self.assertEqual(await sc.tick(), 2)
        self.assertEqual(len(sent), 2)
        self.assertIn("BingX", sent[0])  # выгоднее — первым
        self.assertIn("Bybit", sent[1])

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
        # Фьючерс 1000FOO стоит 1100, токен FOO на DEX — 1.0 → спред 10%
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
        self.assertTrue(d.is_cached("W"))  # повторно не запрашивается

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
        # CC: 10 млрд токенов по 0.072$ дают «719M$», но USDC в пуле всего 23
        pair = {"priceUsd": "0.072", "priceNative": "0.072",
                "liquidity": {"usd": 719e6, "base": 9.99e9, "quote": 23.3}}
        self.assertLess(real_liquidity(pair), 100)

    def test_balanced_pool(self):
        pair = {"priceUsd": "2", "priceNative": "2", "liquidity": {"usd": 4e6, "base": 1e6, "quote": 2e6}}
        self.assertAlmostEqual(real_liquidity(pair), 4e6)

    def test_quote_priced_in_sol(self):
        # токен 0.5$ = 0.0025 SOL → SOL = 200$; в пуле 10k SOL = 2M$ и 4M токенов = 2M$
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
                self.pair("Dead", 719e6, 6),  # огромная «ликвидность», торгов нет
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
