import os
import time
from datetime import datetime, UTC  # ✅ use timezone-aware UTC

from app import create_app
from app.services.email_fetcher import fetch_and_process_rfq_emails


def _now_iso() -> str:
    """Return current UTC time in ISO format with seconds."""
    return datetime.now(UTC).isoformat(timespec="seconds")


def run_once():
    """Run a single RFQ fetch + process cycle."""
    result = fetch_and_process_rfq_emails()
    ts = _now_iso()
    print(f"[{ts}] RFQ run result: {result}")


def run_loop(interval_minutes: int):
    """Run RFQ fetch + process in an infinite loop every N minutes."""
    print(f"🔁 Starting RFQ cron loop | Interval = {interval_minutes} minute(s)")
    while True:
        start_ts = _now_iso()
        print(f"⏱  [{start_ts}] Triggering RFQ fetch...")
        try:
            result = fetch_and_process_rfq_emails()
            print(f"✅ [{start_ts}] RFQ run OK: {result}")
        except Exception as e:
            import traceback
            print(f"❌ [{start_ts}] RFQ run FAILED: {e}")
            traceback.print_exc()

        # Sleep until next run
        time.sleep(interval_minutes * 60)


if __name__ == "__main__":
    # Read config from environment
    interval_str = os.getenv("RFQ_FETCH_INTERVAL_MINUTES", "1")
    run_once_flag = os.getenv("RFQ_FETCH_RUN_ONCE", "0")

    try:
        interval = int(interval_str)
        if interval <= 0:
            interval = 1
    except ValueError:
        interval = 1

    app = create_app()
    with app.app_context():
        if run_once_flag == "1":
            # Debug / manual mode: run once and exit
            run_once()
        else:
            # Cron mode: keep running in a loop
            run_loop(interval)
