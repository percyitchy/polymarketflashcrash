# Polymarket Flash Crash Alert Bot

A production-ready Telegram bot that detects and alerts on **sharp negative price movements** in Polymarket orderbooks.

## Features

- 🔍 **Real-time monitoring**: Scans Polymarket every 10 seconds
- 📉 **Drop detection only**: Ignores upward price moves entirely
- 📊 **Orderbook-based pricing**: Uses mid-price from best bid/ask, not last trade
- 🎚️ **Configurable thresholds**: Adjust via Telegram commands without restart
- 🛡️ **Smart filtering**: Volume and liquidity filters prevent noise
- ⏱️ **Cooldown protection**: Prevents alert spam per market

## Requirements

- Python 3.11+
- Telegram Bot Token (from [@BotFather](https://t.me/BotFather))

## Quick Start

### 1. Clone and Install

```bash
cd "polymarket flash crash"
python3 -m venv venv
source venv/bin/activate  # On Windows: venv\Scripts\activate
pip install -r requirements.txt
```

### 2. Configure

```bash
cp env.example .env
# Edit .env with your settings
```

**Required**: Set `TELEGRAM_BOT_TOKEN` from @BotFather

### 3. Run

```bash
python -m app.main
```

## Telegram Commands

| Command | Description |
|---------|-------------|
| `/start` | Subscribe to alerts |
| `/stop` | Unsubscribe from alerts |
| `/status` | View current settings and stats |
| `/set_threshold_pp X` | Set percentage point threshold (default: 10) |
| `/set_threshold_rel X` | Set relative % threshold (default: 20) |
| `/set_window X` | Set lookback window in seconds (default: 60) |
| `/set_volume_min X` | Set minimum market volume USD (default: 30000) |
| `/set_liquidity_min X` | Set minimum orderbook liquidity USD (default: 10000) |
| `/set_cooldown X` | Set alert cooldown in minutes (default: 30) |
| `/help` | Show all commands |

## Configuration Reference

### Environment Variables

| Variable | Default | Description |
|----------|---------|-------------|
| `TELEGRAM_BOT_TOKEN` | *required* | Bot token from @BotFather |
| `VOLUME_MIN_USD` | 30000 | Minimum market volume filter |
| `LIQUIDITY_MIN_USD` | 10000 | Minimum orderbook liquidity filter |
| `DROP_THRESHOLD_PP` | 10 | Trigger on X percentage point drop |
| `DROP_THRESHOLD_REL` | 20 | Trigger on X% relative drop |
| `WINDOW_SECONDS` | 60 | Price comparison lookback window |
| `COOLDOWN_MINUTES` | 30 | Min time between alerts per market |
| `TOP_N_LEVELS` | 50 | Orderbook depth for liquidity calc |
| `SCAN_INTERVAL_SECONDS` | 10 | How often to scan markets |

### Detection Logic

An alert triggers when:
- Price change is **negative** (downward only), AND
- Either:
  - `delta_pp <= -DROP_THRESHOLD_PP` (e.g., 60% → 50% = -10pp), OR
  - `delta_rel <= -DROP_THRESHOLD_REL` (e.g., 60% → 48% = -20%)

**Price Definition**:
```
mid_price = (best_bid + best_ask) / 2
```

**Liquidity Calculation**:
```
liquidity_usd = Σ(price × size) for top N bids + Σ(price × size) for top N asks
```

## Alert Format

```
🔻 Polymarket Drop Alert

Market: Will Bitcoin reach $100k by EOY?
YES price: 65.0% → 52.0%
Δ: -13.0pp (-20.0%)

Volume: $2.5M
Liquidity: $45.2K

Link:
https://polymarket.com/event/bitcoin-100k
```

## Project Structure

```
polymarket flash crash/
├── app/
│   ├── __init__.py
│   ├── main.py              # Entry point & orchestration
│   ├── config.py            # Configuration management
│   ├── storage.py           # SQLite for price history & dedup
│   ├── polymarket_markets.py # Gamma API client (market metadata)
│   ├── polymarket_clob.py   # CLOB API client (orderbooks)
│   ├── detector.py          # Drop detection logic
│   ├── telegram_bot.py      # Telegram bot & commands
│   ├── scheduler.py         # Async scanning loop
│   └── utils.py             # Utility functions
├── tests/
├── requirements.txt
├── env.example
├── README.md
└── polymarket-alert.service  # systemd service file
```

## Production Deployment (Ubuntu + systemd)

### 1. Setup on Server

```bash
# Install Python
sudo apt update
sudo apt install python3.11 python3.11-venv

# Create app directory
sudo mkdir -p /opt/polymarket-alert
sudo chown $USER:$USER /opt/polymarket-alert

# Clone/copy files
cp -r . /opt/polymarket-alert/
cd /opt/polymarket-alert

# Setup virtual environment
python3.11 -m venv venv
source venv/bin/activate
pip install -r requirements.txt

# Configure
cp env.example .env
nano .env  # Add your TELEGRAM_BOT_TOKEN
```

### 2. Install systemd Service

```bash
sudo cp polymarket-alert.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable polymarket-alert
sudo systemctl start polymarket-alert
```

### 3. Monitor

```bash
# View status
sudo systemctl status polymarket-alert

# View logs
sudo journalctl -u polymarket-alert -f

# Restart
sudo systemctl restart polymarket-alert
```

## API Notes

### Polymarket APIs Used

1. **Gamma API** (`https://gamma-api.polymarket.com`)
   - Endpoint: `GET /markets`
   - Purpose: Fetch active markets with metadata (volume, token IDs)

2. **CLOB API** (`https://clob.polymarket.com`)
   - Endpoint: `GET /book?token_id=...`
   - Endpoint: `POST /books` (batch)
   - Purpose: Fetch orderbook data (bids, asks)

### Rate Limits

- Public API has rate limits (~100 req/min estimated)
- Bot uses batching and semaphores to stay under limits
- If hitting limits, configure Builder API credentials

### Known API Behaviors

- Gamma API may return markets with empty/null token IDs (skipped)
- CLOB batch endpoint (`POST /books`) may not be available for all users
- Fallback to individual requests if batch fails

## Development

### Run Tests

```bash
pytest tests/ -v
```

### Debug Mode

Set log level in code or add to `.env`:
```python
# In app/main.py, change:
setup_logging(level="DEBUG")
```

## Troubleshooting

### Bot Not Responding

1. Check token is correct in `.env`
2. Verify bot is not blocked
3. Check logs: `journalctl -u polymarket-alert -f`

### No Alerts Triggering

1. Verify you've subscribed with `/start`
2. Check thresholds aren't too aggressive
3. Use `/status` to see current settings
4. Check logs for "Skipping" messages

### Rate Limit Errors

1. Increase `SCAN_INTERVAL_SECONDS`
2. Configure Builder API credentials

## Open Questions / API Ambiguities

1. **Gamma API Pagination**: The API may return data in different formats (list vs object with cursor). Bot handles both.

2. **CLOB Batch Endpoint**: `POST /books` availability varies. Bot falls back to individual requests.

3. **Token ID Format**: Some markets have different token ID formats in `tokens[]` vs `clobTokenIds[]`. Bot tries both.

4. **Volume Units**: Assumed USD. Some responses may show different units.

5. **Rate Limits**: Exact limits undocumented. Current implementation uses conservative batching.

## License

MIT

---

Built for the Polymarket ecosystem. Not affiliated with Polymarket Inc.

