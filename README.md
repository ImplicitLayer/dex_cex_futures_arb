# DEX-CEX Futures Arbitrage Bot

A Telegram bot for finding spreads between DEX token prices and perpetual futures on CEX exchanges (Bybit, BingX).

## Installation

1. Open the project folder

```
$ cd dex-cex-futures-arb
```

2. Installing dependencies (Python 3.11+)

```
$ pip install aiohttp aiogram
```

3. Rename the `.env.example` file to `.env`, enter your token from [BotFather](https://t.me/BotFather),
specify a trading volume (VOLUME) in USDT and set the minimum profit (MIN_PROFIT) in USDT.
All other settings are optional (see below).

4. Starting

```
$ python main.py
```

5. Open your bot in Telegram and send `/start`. Messages will arrive in this chat (`/stop` stops the bot).

## How it works

Based on the idea that during a pump the futures price rises above the token price on a DEX.
Every `POLL_INTERVAL_SEC` seconds the bot:

1. Loads all USDT perpetual futures from Bybit and BingX and takes the top gainers of the last 24 hours.
2. Finds the token on a DEX through DexScreener (the pool with the highest 24h volume).
3. Calculates the net spread: futures bid against the DEX buy price, including pool slippage, DEX fee,
   futures fees (open and close) and gas.
4. If the net profit is at least `MIN_PROFIT`, sends a separate message for every such coin, on every pass.

A message contains the token contract, links to the DEX pair and the futures contract, prices, costs and the net spread.

## Settings

| Variable | Default | Description |
|----------|---------|-------------|
| `TELEGRAM_BOT_TOKEN` | – | Token from BotFather |
| `TELEGRAM_CHAT_ID` | – | Optional. Your chat id (not the bot id). If empty, the bot writes to the chat that sent `/start` |
| `EXCHANGES` | `bybit,bingx` | Exchanges to scan |
| `VOLUME` | `100` | Trade size in USDT used for the calculation |
| `MIN_PROFIT` | `1.0` | Minimum net profit in USDT |
| `MIN_SPREAD_PCT` / `MAX_SPREAD_PCT` | `2` / `40` | Raw spread limits, %. Above the maximum is treated as a wrong token match |
| `MIN_DEX_LIQUIDITY_USD` | `50000` | Minimum pool liquidity |
| `MIN_DEX_VOLUME_USD` | `50000` | Minimum pool 24h volume (filters dead pools with a stale price) |
| `MIN_CEX_VOLUME_USD` | `500000` | Minimum futures 24h volume |
| `ALLOWED_CHAINS` | `solana` | DEX networks, comma separated. Empty means any |
| `BLACK_LIST` | `BTC,ETH,USDC` | Coins to skip |
| `DEX_FEE_PCT` / `CEX_FEE_PCT` / `GAS_USD` | `0.3` / `0.04` / `0.5` | Costs: DEX pool fee, futures fee per side, gas |
| `POLL_INTERVAL_SEC` | `10` | Pause between passes (also how often messages repeat) |
| `CANDIDATES_LIMIT` | `100` | How many top gainers are checked on each exchange |


## Tests

```
$ python -m unittest discover -s tests -t . -v
```
