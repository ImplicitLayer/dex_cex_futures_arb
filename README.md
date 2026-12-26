# DEX-CEX Futures Arbitrage Bot

A Telegram bot for finding spreads between DEX token prices and perpetual futures on CEX exchanges (Bybit, BingX).

## Installation

1. Open the project folder

```
$ cd dex-cex-futures-arb
```

2. Installing dependencies (Python 3.11+)

```
$ pip install -r requirements.txt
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
Only a short on the futures is opened; nothing is bought on the DEX, which is used as the reference price.
Every `POLL_INTERVAL_SEC` seconds the bot:

1. Loads all USDT perpetual futures from Bybit and BingX and takes the top gainers of the last 24 hours,
   plus futures listed after the bot started.
2. Finds the token on a DEX through DexScreener. Coins with several
   different tokens under the same ticker are skipped.
3. Drops dead pools: low real liquidity or volume, few trades in the last hour, no trades in the last 5 minutes,
   or a DEX price that stayed unchanged for `FREEZE_WINDOW_SEC` while the futures moved.
4. Calculates the net profit of the short: entry at the futures bid, exit when the futures price returns to
   the DEX price (buy back at ask), minus futures fees.
5. If the coin is listed on both exchanges, only the one with the higher net profit is sent.
6. Sends one message when an opportunity appears (repeated every `REPEAT_SEC` seconds if set).
   When a coin stops being a signal, a closing message with the estimated result is sent
   and a row is added to `signals_log.csv`.

A message contains the token contract, links to the DEX pair and the futures contract, prices,
market cap, the `Origin` line (who started the spread, futures or DEX, pump or dump, with their 5-minute moves),
the token's history from `signals_log.csv` (wins / draws / losses, average close time, total, week and 24h result),
costs and the net profit.

## Settings

| Variable | Default | Description |
|----------|---------|-------------|
| `TELEGRAM_BOT_TOKEN` | – | Token from BotFather |
| `TELEGRAM_CHAT_ID` | – | Optional. Your chat id (not the bot id). If empty, the bot writes to the chat that sent `/start` |
| `EXCHANGES` | `bybit,bingx` | Exchanges to scan |
| `VOLUME` | `100` | Position size in USDT used for the calculation |
| `MIN_PROFIT` | `0.5` | Minimum net profit in USDT |
| `MIN_SPREAD_PCT` / `MAX_SPREAD_PCT` | `1.5` / `40` | Raw spread limits, %. Above the maximum is treated as a wrong token match |
| `MIN_DEX_LIQUIDITY_USD` | `5000` | Minimum real pool liquidity |
| `MIN_DEX_VOLUME_USD` | `5000` | Minimum pool 24h volume (filters dead pools with a stale price) |
| `MIN_CEX_VOLUME_USD` | `20000` | Minimum futures 24h volume |
| `MIN_DEX_TXNS_1H` / `MIN_DEX_TXNS_5M` | `20` / `1` | Minimum pool trades in the last hour / last 5 minutes |
| `FREEZE_WINDOW_SEC` / `FREEZE_MIN_MOVE_PCT` | `120` / `0.5` | Reject if the DEX price did not change for this long while the futures moved at least this % (`0` disables) |
| `ORIGIN_WINDOW_SEC` | `300` | Window for the futures move shown in the message |
| `AMBIGUITY_RATIO` | `0.3` | Skip a coin if another token with the same ticker has at least this share of the volume. `0` disables |
| `REPEAT_SEC` | `0` | `0` = one message per opportunity. A number repeats the message no more often than every N seconds |
| `JOURNAL_PATH` | `signals_log.csv` | CSV with closed opportunities and their result. Empty disables |
| `ALLOWED_CHAINS` | `solana` | DEX networks, comma separated. Empty means any |
| `BLACK_LIST` | `BTC,ETH,USDC` | Coins to skip |
| `WATCH` | – | Coins that are always checked, even if they are not top gainers. The console prints why each one was rejected, e.g. `WATCH=BROK,SIREN` |
| `CEX_FEE_PCT` | `0.04` | Futures fee per side, % |
| `POLL_INTERVAL_SEC` | `10` | Pause between passes |
| `CANDIDATES_LIMIT` | `100` | How many top gainers are checked on each exchange |

The result in a closing message and in the CSV is an estimate: entry at the bid, exit at the current ask,
with futures fees. Funding is not included.

## Tests

```
$ python -m unittest discover -s tests -t . -v
```
