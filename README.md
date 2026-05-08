#  Uptime Sentinel

A  monitoring tool that checks the uptime of websites
and servers every 60 seconds and sends alerts when services go down or recover.

---

## Project Structure

```
uptime_sentinel/
├── main.py            # Entry point: config loading, scheduler, orchestration
├── monitor.py         # HTTP & ping checkers, state machine, failure logic
├── alerts.py          # Alert channels (Telegram) + message formatting
├── database.py        # SQLite persistence (check logs + service status)
├── cli_display.py     # Live terminal status table (Rich or plain-text)
├── dashboard.py       # Optional Flask web dashboard
├── config.json        # Your configuration (edit before running)
├── requirements.txt   # Python dependencies
└── logs/
    └── sentinel.log   # Rotating log file (created at runtime)
```

---

## Features

| Feature | Details |
|---|---|
| **HTTP monitoring** | GET check with status code + response time |
| **Ping monitoring** | ICMP via ping3; TCP fallback if no root |
| **Failure logic** | Alert only after 3 consecutive failures |
| **Recovery alerts** | Sent when service returns UP, includes downtime duration |
| **Alert cooldown** | Configurable (default 5 min) to prevent alert spam |
| **Telegram alerts** | MarkdownV2-formatted messages with emoji |
| **SQLite logging** | Every check persisted; uptime stats queryable |
| **File logging** | Structured log to `logs/sentinel.log` |
| **CLI dashboard** | Live Rich table, refreshes every 10 seconds |
| **Flask dashboard** | Web UI at localhost:5000 (optional) |
| **Response trends** | Rolling avg/min/max per service |

---

## Setup

### 1. Prerequisites

- Python 3.11+
- pip

### 2. Install dependencies

```bash
# (Recommended) Create a virtual environment first
python3.11 -m venv .venv
source .venv/bin/activate          # Linux / macOS
# .venv\Scripts\activate           # Windows

pip install -r requirements.txt
```

> **Note on ping3:** ICMP ping requires root/admin privileges on most systems.
> If you run without root, the tool automatically falls back to a TCP port-80
> connectivity check. To enable true ICMP:
> ```bash
> sudo python main.py          # Linux / macOS
> # or run as Administrator   # Windows
> ```

### 3. Configure

Edit `config.json`:

```json
{
  "check_interval_seconds": 60,
  "failure_threshold": 3,
  "alert_cooldown_seconds": 300,

  "services": [
    { "name": "My Website", "type": "http", "target": "https://example.com" },
    { "name": "My Server",  "type": "ping", "target": "192.168.1.10" }
  ],

  "alerts": {
    "enabled": true,
    "telegram": {
      "enabled": true,
      "bot_token": "YOUR_BOT_TOKEN",
      "chat_id":   "YOUR_CHAT_ID"
    }
  },

  "dashboard": {
    "enabled": false,
    "port": 5000
  }
}
```

#### Getting Telegram credentials

1. Open Telegram → search **@BotFather** → `/newbot`
2. Copy the **bot_token** from BotFather's reply
3. Start a conversation with your new bot
4. Visit `https://api.telegram.org/bot<YOUR_TOKEN>/getUpdates`
5. Find `"chat":{"id": 123456789}` — that's your **chat_id**

### 4. Run

```bash
python main.py
```

The tool will:
1. Immediately run an initial check of all services
2. Display a live status table in the terminal
3. Schedule checks every `check_interval_seconds`
4. Write logs to `logs/sentinel.log` and `uptime_sentinel.db`
5. Send Telegram alerts on DOWN / RECOVERY events

Stop with **Ctrl+C** — graceful shutdown is handled.

---

## Alert Examples

**Service DOWN alert:**
```
🔴 SERVICE DOWN
━━━━━━━━━━━━━━━━━━━━
📛 Service  : My Website
🌐 Target   : https://example.com
🕐 Time     : 2024-01-15 14:32:11 UTC
❌ Error    : Connection error: ...
📊 Failures : 3 consecutive
🔢 HTTP     : 503
⏱️ RT       : 8432ms
━━━━━━━━━━━━━━━━━━━━
```

**Service RECOVERED alert:**
```
✅ SERVICE RECOVERED
━━━━━━━━━━━━━━━━━━━━
📛 Service  : My Website
🌐 Target   : https://example.com
🕐 Time     : 2024-01-15 14:45:03 UTC
⏳ Downtime : 12m 52s
⏱️ RT       : 142ms
━━━━━━━━━━━━━━━━━━━━
```

---

## Web Dashboard (optional)

Set `"dashboard": { "enabled": true, "port": 5000 }` in `config.json`, then open:

```
http://localhost:5000
```

API endpoints:

| Endpoint | Description |
|---|---|
| `GET /` | HTML status dashboard |
| `GET /api/status` | JSON snapshot of all services |
| `GET /api/logs` | JSON last 200 check log rows |
| `GET /api/logs/<name>` | JSON logs for one service |
| `GET /api/stats/<name>` | Uptime % + response time series |

---

## Configuration Reference

| Key | Default | Description |
|---|---|---|
| `check_interval_seconds` | 60 | How often to poll services |
| `failure_threshold` | 3 | Consecutive failures before alerting |
| `alert_cooldown_seconds` | 300 | Minimum seconds between repeated DOWN alerts |
| `services[].name` | — | Display name |
| `services[].type` | `http` | `http` or `ping` |
| `services[].target` | — | URL (http) or hostname/IP (ping) |
| `alerts.enabled` | true | Master switch for all alerts |
| `alerts.telegram.enabled` | false | Enable Telegram |
| `dashboard.enabled` | false | Start Flask dashboard |
| `dashboard.port` | 5000 | Dashboard port |

---

## Extending

To add a new alert channel (e.g. Slack, Email):

1. Create a class that inherits `AlertChannel` in `alerts.py`
2. Implement the `send(message: str) -> bool` method
3. Instantiate it inside `AlertManager.__init__` based on config
