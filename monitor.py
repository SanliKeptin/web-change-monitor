import argparse
import difflib
import hashlib
import json
import os
import re
import smtplib
import sys
import time
from datetime import datetime
from email.message import EmailMessage
from pathlib import Path
from typing import Optional

import requests
from bs4 import BeautifulSoup

STATE_FILE = ".monitor_state.json"
MIN_INTERVAL = 5
MAX_BACKOFF = 3600
VERIFY_DELAY = 5
HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
    ),
    "Accept-Language": "en-US,en;q=0.9,tr;q=0.8",
}


class SelectorNotFound(ValueError):
    pass


# ----------------------------------------------------------------- page parsing

def normalize_text(raw_text: str, ignore_patterns: list) -> str:
    """Strips empty lines, normalizes whitespace, and removes --ignore patterns."""
    lines = []
    for line in raw_text.splitlines():
        line = " ".join(line.split())
        for pattern in ignore_patterns:
            line = pattern.sub("", line).strip()
        if line:
            lines.append(line)
    return "\n".join(lines)


def fetch_page_content(
    session: requests.Session,
    url: str,
    selector: Optional[str] = None,
    ignore_patterns: Optional[list] = None,
    timeout: int = 15,
) -> str:
    """Fetches HTML from the URL and returns cleaned plain text."""
    response = session.get(url, timeout=timeout)
    response.raise_for_status()

    # Pass response.content (bytes) so BeautifulSoup auto-detects encoding via <meta charset>
    soup = BeautifulSoup(response.content, "html.parser")

    for tag in soup(["script", "style", "noscript"]):
        tag.decompose()

    if selector:
        targets = soup.select(selector)
        if not targets:
            raise SelectorNotFound(f"CSS selector not found on page: '{selector}'")
        raw_text = "\n".join(t.get_text(separator="\n", strip=True) for t in targets)
    else:
        raw_text = soup.get_text(separator="\n", strip=True)

    return normalize_text(raw_text, ignore_patterns or [])


def compute_hash(content: str) -> str:
    return hashlib.sha256(content.encode("utf-8")).hexdigest()


# ------------------------------------------------------------------------ state

def load_state(state_path: Path) -> dict:
    if not state_path.exists():
        return {}
    try:
        with open(state_path, "r", encoding="utf-8") as f:
            return json.load(f)
    except (json.JSONDecodeError, OSError) as e:
        # Back up corrupted state file instead of silently overwriting it
        backup = state_path.with_suffix(".json.bak")
        try:
            os.replace(state_path, backup)
            print(f"Warning: Could not read state file ({e}). Backed up to: {backup.name}")
        except OSError:
            print(f"Warning: Could not read state file ({e}).")
        return {}


def save_state(state_path: Path, state: dict) -> None:
    """Atomic write: write to a temporary file first, then swap via os.replace."""
    tmp_path = state_path.with_suffix(".json.tmp")
    with open(tmp_path, "w", encoding="utf-8") as f:
        json.dump(state, f, indent=2, ensure_ascii=False)
    os.replace(tmp_path, state_path)


# ------------------------------------------------------------------------- diff

def build_diff(old_text: str, new_text: str, limit: int = 15) -> list:
    """Returns added (+) and removed (-) lines."""
    diff = difflib.unified_diff(
        old_text.splitlines(), new_text.splitlines(), lineterm="", n=0
    )
    changes = [
        line for line in diff
        if not line.startswith(("---", "+++", "@@"))
    ]
    if len(changes) > limit:
        extra = len(changes) - limit
        changes = changes[:limit] + [f"... and {extra} more lines"]
    return changes


# ---------------------------------------------------------------- notifications

def send_notifications(message: str, webhook: Optional[str]) -> None:
    """Dispatches alerts via Email, Telegram, and/or a custom webhook."""
    message = message[:3500]

    # Email notification (Gmail SMTP)
    email_sender = os.environ.get("EMAIL_SENDER")
    email_password = os.environ.get("EMAIL_APP_PASSWORD")
    email_receiver = os.environ.get("EMAIL_RECEIVER")
    if email_sender and email_password and email_receiver:
        try:
            msg = EmailMessage()
            msg["Subject"] = "Web Monitor: Change Detected!"
            msg["From"] = email_sender
            msg["To"] = email_receiver
            msg.set_content(message)

            with smtplib.SMTP_SSL("smtp.gmail.com", 465, timeout=10) as smtp:
                smtp.login(email_sender, email_password)
                smtp.send_message(msg)
        except Exception as e:
            print(f"  Failed to send Email notification: {e}")

    # Telegram notification
    token = os.environ.get("TELEGRAM_BOT_TOKEN")
    chat_id = os.environ.get("TELEGRAM_CHAT_ID")
    if token and chat_id:
        try:
            r = requests.post(
                f"https://api.telegram.org/bot{token}/sendMessage",
                data={"chat_id": chat_id, "text": message},
                timeout=10,
            )
            r.raise_for_status()
        except requests.RequestException as e:
            print(f"  Failed to send Telegram notification: {e}")

    # Custom webhook notification
    if webhook:
        try:
            r = requests.post(webhook, json={"text": message, "content": message}, timeout=10)
            r.raise_for_status()
        except requests.RequestException as e:
            print(f"  Failed to send webhook notification: {e}")


# ---------------------------------------------------------------------- monitor

def make_key(url: str, selector: Optional[str], ignore: list) -> str:
    return f"{url}|{selector or 'FULL'}|{'&'.join(sorted(ignore))}"


def check_url(
    session: requests.Session,
    url: str,
    selector: Optional[str],
    ignore_raw: list,
    ignore_patterns: list,
    verify: bool,
    state: dict,
    state_path: Path,
    webhook: Optional[str],
    validated: set,
) -> bool:
    """Performs a single check. Returns True on success, False on connection/transient error."""
    key = make_key(url, selector, ignore_raw)
    now = datetime.now().strftime("%H:%M:%S")
    stamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    label = url if len(url) <= 60 else url[:57] + "..."

    try:
        content = fetch_page_content(session, url, selector, ignore_patterns)
    except SelectorNotFound as e:
        if url not in validated:
            # Missing selector on the initial check is a configuration error: exit.
            print(f"[{now}] Error: {e}")
            sys.exit(1)
        print(f"[{now}] {label} -> Warning: {e} (page layout may have changed, continuing)")
        return False
    except requests.RequestException as e:
        print(f"[{now}] {label} -> Connection error: {e}")
        return False

    validated.add(url)
    current_hash = compute_hash(content)

    if key not in state:
        state[key] = {"hash": current_hash, "content": content, "last_checked": stamp}
        save_state(state_path, state)
        print(f"[{now}] {label} -> Initial snapshot saved. Waiting for changes...")
        return True

    if state[key]["hash"] == current_hash:
        state[key]["last_checked"] = stamp
        save_state(state_path, state)
        print(f"[{now}] {label} -> No changes.")
        return True

    # Hash differs: re-fetch after a brief delay to filter out transient noise
    if verify:
        time.sleep(VERIFY_DELAY)
        try:
            second = fetch_page_content(session, url, selector, ignore_patterns)
        except (requests.RequestException, SelectorNotFound) as e:
            print(f"[{now}] {label} -> Verification failed ({e}), will retry on next check.")
            return False
        if compute_hash(second) != current_hash:
            print(
                f"[{now}] {label} -> Content changes on every fetch (dynamic noise). "
                f"Alert skipped; try filtering this section with --ignore."
            )
            return True

    print(f"\n[{now}] !!! CHANGE DETECTED !!! {url}")
    print("\a", end="", flush=True)

    changes = build_diff(state[key]["content"], content)
    if changes:
        print("Changes (+ added, - removed):")
        for line in changes:
            print(f"  {line}")
    else:
        print("Content changed (may only be ordering or formatting differences).")

    send_notifications(
        f"Change detected: {url}\n\n" + "\n".join(changes[:10]), webhook
    )

    state[key] = {"hash": current_hash, "content": content, "last_checked": stamp}
    save_state(state_path, state)
    print("-" * 50)
    return True


def monitor_urls(
    urls: list,
    interval: int,
    selector: Optional[str],
    ignore_raw: list,
    verify: bool,
    webhook: Optional[str],
) -> None:
    ignore_patterns = [re.compile(p) for p in ignore_raw]
    state_path = Path(__file__).resolve().parent / STATE_FILE
    state = load_state(state_path)

    session = requests.Session()
    session.headers.update(HEADERS)

    print(f"Monitoring started ({len(urls)} URL(s)):")
    for u in urls:
        print(f"  - {u}")
    if selector:
        print(f"Target area (CSS selector): {selector}")
    if ignore_raw:
        print(f"Ignored patterns: {', '.join(ignore_raw)}")
    print(f"Check interval: {interval}s (press Ctrl+C to stop)\n")

    next_due = {u: 0.0 for u in urls}
    failures = {u: 0 for u in urls}
    validated: set = set()

    while True:
        for url in urls:
            if next_due[url] > time.monotonic():
                continue

            ok = check_url(
                session, url, selector, ignore_raw, ignore_patterns,
                verify, state, state_path, webhook, validated,
            )

            if ok:
                failures[url] = 0
                delay = interval
            else:
                failures[url] += 1
                delay = min(interval * 2 ** failures[url], MAX_BACKOFF)
                print(f"  -> Next retry in {delay}s.")
            next_due[url] = time.monotonic() + delay

        wait = min(next_due.values()) - time.monotonic()
        time.sleep(max(1.0, wait))


def main() -> int:
    parser = argparse.ArgumentParser(description="CLI Web Page Change & Announcement Monitor")
    parser.add_argument("-u", "--url", action="append", help="URL to monitor (can be passed multiple times)")
    parser.add_argument("-i", "--interval", type=int, default=60, help="Check interval in seconds (default: 60)")
    parser.add_argument("-s", "--selector", type=str, default=None, help="Only monitor this CSS selector")
    parser.add_argument(
        "--ignore", action="append", default=[],
        help="Regex pattern to strip before comparison (e.g. '\\d+ views'). Repeatable",
    )
    parser.add_argument("--no-verify", action="store_true", help="Disable second-fetch verification on changes")
    parser.add_argument("--webhook", type=str, default=None, help="Webhook URL to receive JSON POST on changes")
    args = parser.parse_args()

    urls = args.url or []
    if not urls:
        entered = input("URL to monitor (e.g. https://alanya.edu.tr): ").strip()
        if not entered:
            print("Error: URL cannot be empty.")
            return 1
        urls = [entered]

    urls = [u if u.startswith(("http://", "https://")) else "https://" + u for u in urls]

    for pattern in args.ignore:
        try:
            re.compile(pattern)
        except re.error as e:
            print(f"Error: Invalid --ignore pattern '{pattern}': {e}")
            return 1

    interval = args.interval
    if interval < MIN_INTERVAL:
        print(f"Info: Interval must be at least {MIN_INTERVAL}s, using {MIN_INTERVAL}s.")
        interval = MIN_INTERVAL

    has_email = all(os.environ.get(k) for k in ("EMAIL_SENDER", "EMAIL_APP_PASSWORD", "EMAIL_RECEIVER"))
    has_telegram = all(os.environ.get(k) for k in ("TELEGRAM_BOT_TOKEN", "TELEGRAM_CHAT_ID"))
    if not has_email and not has_telegram and not args.webhook:
        print(
            "Info: No notification channel configured (terminal only). "
            "Set EMAIL_* or TELEGRAM_* environment variables, or use --webhook.\n"
        )

    monitor_urls(
        urls=urls,
        interval=interval,
        selector=args.selector,
        ignore_raw=args.ignore,
        verify=not args.no_verify,
        webhook=args.webhook,
    )
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        print("\nMonitoring stopped by user.")
        sys.exit(130)