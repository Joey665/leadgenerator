"""
scheduler.py — Automated pipeline scheduling.

Runs the full pipeline on a schedule (daily by default).
Can be:
  - Run directly: python scheduler.py
  - Added to crontab: 0 9 * * 1-5 cd /path/to/leadgen && python scheduler.py
  - Deployed to a VPS / Lambda / Cloud Run

For production: use systemd timer instead of this script.
"""

import schedule
import time
import logging
import subprocess
import sys
from pathlib import Path
from datetime import datetime

# ─── Base directory ─────────────────────────────────────────────────────────
BASE_DIR = Path(__file__).resolve().parent
MAIN_PY = BASE_DIR / "main.py"

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [SCHEDULER] %(message)s",
)
logger = logging.getLogger(__name__)


def run_pipeline():
    """Execute the main pipeline as a subprocess with absolute paths."""
    logger.info("═══ Scheduled run starting ═══")
    try:
        result = subprocess.run(
            [sys.executable, str(MAIN_PY), "--source", "all"],
            cwd=str(BASE_DIR),  # Always run from project root
            capture_output=False,
            text=True,
            timeout=3600,  # 1 hour max
        )
        if result.returncode == 0:
            logger.info("═══ Scheduled run completed successfully ═══")
        else:
            logger.error(f"Pipeline exited with code {result.returncode}")
    except subprocess.TimeoutExpired:
        logger.error("Pipeline timed out after 1 hour")
    except Exception as e:
        logger.error(f"Scheduler error: {e}")


def main():
    logger.info("Lead Generation Scheduler started")
    logger.info("Schedule: Monday–Friday at 09:00")

    # Run immediately on start
    run_pipeline()

    # Then schedule recurring runs
    schedule.every().monday.at("09:00").do(run_pipeline)
    schedule.every().tuesday.at("09:00").do(run_pipeline)
    schedule.every().wednesday.at("09:00").do(run_pipeline)
    schedule.every().thursday.at("09:00").do(run_pipeline)
    schedule.every().friday.at("09:00").do(run_pipeline)

    # Also run a quick YC-only check on weekends
    schedule.every().saturday.at("10:00").do(
        lambda: subprocess.run(
            [sys.executable, str(MAIN_PY), "--source", "yc", "--dry-run"],
            cwd=str(BASE_DIR),
        )
    )

    while True:
        schedule.run_pending()
        time.sleep(60)


if __name__ == "__main__":
    main()
