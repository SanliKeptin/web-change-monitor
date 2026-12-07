# CLI Web Page Change & Announcement Monitor

A resilient, multi-URL web monitoring tool written in Python that detects content changes, computes line-by-line unified diffs, filters dynamic noise, and dispatches instant alerts via Telegram or custom webhooks.

## Features

- **Multi-URL Monitoring:** Track multiple web pages concurrently using independent `time.monotonic` schedules without blocking other targets.
- **Line-by-Line Diffing:** Uses `difflib.unified_diff` to isolate and display exact additions (`+`) and removals (`-`) rather than dumping raw HTML.
- **Noise Filtering & Double-Verification:** Strips dynamic patterns via regex (`--ignore`) and re-fetches changed pages after a short delay to eliminate false positives caused by transient page noise.
- **Exponential Backoff:** Automatically backs off failing URLs up to 1 hour on network errors while keeping healthy endpoints on schedule.
- **Atomic State Persistence:** Saves SHA-256 hashes and text snapshots atomically (`.tmp` + `os.replace`) and backs up corrupted state files automatically.
- **Instant Notifications:** Supports terminal audio alerts, Telegram Bot API (`TELEGRAM_BOT_TOKEN` & `TELEGRAM_CHAT_ID`), and Discord/Slack-compatible JSON webhooks.

## Requirements

- Python 3.9+
- Dependencies listed in `requirements.txt` (`requests`, `beautifulsoup4`)

## Installation

`pip install -r requirements.txt`

## Usage

**1. Basic & Interactive Monitoring**

- Interactive URL prompt:
  `python monitor.py`
- Monitor a single URL every 30 seconds:
  `python monitor.py -u "https://alanya.edu.tr" -i 30`

**2. Targeted & Multi-URL Monitoring**

- Track multiple URLs and target a specific CSS selector:
  `python monitor.py -u "https://example.com/news" -u "https://example.com/events" -s ".content-list"`
- Ignore dynamic counters or timestamps using regex:
  `python monitor.py -u "https://example.com" --ignore "\d+ views" --ignore "Updated:.*"`

**3. Notifications (Telegram & Webhook)**

- Windows PowerShell Telegram setup:
  `$env:TELEGRAM_BOT_TOKEN="your_bot_token"`
  `$env:TELEGRAM_CHAT_ID="your_chat_id"`
  `python monitor.py -u "https://alanya.edu.tr"`
- Custom Webhook (Discord / Slack):
  `python monitor.py -u "https://alanya.edu.tr" --webhook "https://discord.com/api/webhooks/..."`

## CLI Flags

| Flag | Description |
| :--- | :--- |
| `-u`, `--url` | Target URL to monitor (can be passed multiple times) |
| `-i`, `--interval` | Polling interval in seconds (default: `60`, minimum: `5`) |
| `-s`, `--selector` | Optional CSS selector to isolate a specific HTML element |
| `--ignore` | Regex pattern to strip dynamic noise before hashing (repeatable) |
| `--no-verify` | Disable the secondary verification fetch on detected changes |
| `--webhook` | Webhook URL to receive JSON POST notifications |