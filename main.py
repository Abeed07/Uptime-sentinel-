"""
Uptime Sentinel - main.py
Entry point: loads config, initializes DB, starts the scheduler,
and (optionally) launches the Flask dashboard and CLI status display.
"""

import json
import logging
import os
import signal
import sys
import threading
import time
from pathlib import Path

import schedule

from alerts import AlertManager
from database import Database
from monitor import ServiceMonitor
from cli_display import CLIDisplay

# ─── Logging bootstrap ───────────────────────────────────────────────────────

LOG_DIR = Path("logs")
LOG_DIR.mkdir(exist_ok=True)

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    handlers=[
        logging.FileHandler(LOG_DIR / "sentinel.log"),
        logging.StreamHandler(sys.stdout),
    ],
)
logger = logging.getLogger("sentinel.main")


# ─── Config loader ────────────────────────────────────────────────────────────

def load_config(path: str = "config.json") -> dict:
    """Load and validate the JSON configuration file."""
    config_path = Path(path)
    if not config_path.exists():
        logger.critical("config.json not found. Copy config.example.json and edit it.")
        sys.exit(1)

    with config_path.open() as f:
        config = json.load(f)

    required_keys = ["services", "check_interval_seconds", "alerts"]
    for key in required_keys:
        if key not in config:
            logger.critical("Missing required config key: %s", key)
            sys.exit(1)

    if not config["services"]:
        logger.critical("No services defined in config.json")
        sys.exit(1)

    return config


# ─── Scheduler thread ─────────────────────────────────────────────────────────

def run_scheduler():
    """Run the schedule loop in a background thread."""
    while True:
        schedule.run_pending()
        time.sleep(1)


# ─── Graceful shutdown ────────────────────────────────────────────────────────

_shutdown_event = threading.Event()


def handle_signal(signum, frame):
    logger.info("Shutdown signal received (%s). Exiting gracefully…", signum)
    _shutdown_event.set()


# ─── Main ─────────────────────────────────────────────────────────────────────

def main():
    logger.info("=" * 60)
    logger.info("  Uptime Sentinel starting up")
    logger.info("=" * 60)

    config = load_config()

    # Wire up components
    db = Database(db_path="uptime_sentinel.db")
    alert_manager = AlertManager(config["alerts"])
    monitor = ServiceMonitor(
        services=config["services"],
        db=db,
        alert_manager=alert_manager,
        failure_threshold=config.get("failure_threshold", 3),
        alert_cooldown_seconds=config.get("alert_cooldown_seconds", 300),
    )
    cli = CLIDisplay(monitor)

    # Register graceful-shutdown signals
    signal.signal(signal.SIGINT, handle_signal)
    signal.signal(signal.SIGTERM, handle_signal)

    # Schedule the check job
    interval = config["check_interval_seconds"]
    logger.info("Scheduling checks every %d seconds for %d service(s).",
                interval, len(config["services"]))
    schedule.every(interval).seconds.do(monitor.run_all_checks)

    # Run an immediate first pass so we don't wait a full interval
    monitor.run_all_checks()

    # Start scheduler in background thread
    scheduler_thread = threading.Thread(target=run_scheduler, daemon=True, name="Scheduler")
    scheduler_thread.start()

    # Optionally start Flask dashboard
    if config.get("dashboard", {}).get("enabled", False):
        try:
            from dashboard import create_app
            dash_port = config["dashboard"].get("port", 5000)
            app = create_app(db, monitor)
            dash_thread = threading.Thread(
                target=lambda: app.run(host="0.0.0.0", port=dash_port, use_reloader=False),
                daemon=True,
                name="Dashboard",
            )
            dash_thread.start()
            logger.info("Flask dashboard running at http://0.0.0.0:%d", dash_port)
        except ImportError:
            logger.warning("Flask not installed; dashboard disabled.")

    # CLI status loop — refreshes every 10 seconds
    try:
        while not _shutdown_event.is_set():
            cli.render()
            _shutdown_event.wait(timeout=10)
    finally:
        db.close()
        logger.info("Uptime Sentinel stopped.")


if __name__ == "__main__":
    main()
