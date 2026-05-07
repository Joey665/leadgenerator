"""
config.py — Central configuration for the Lead Generation System.
All tuneable parameters live here. No magic numbers scattered around.
"""

import os
from pathlib import Path
from dotenv import load_dotenv

# ─── Base directory ──────────────────────────────────────────────────────────
BASE_DIR = Path(__file__).resolve().parent
ENV_PATH = BASE_DIR / ".env"

# Explicitly load .env from project root, fail fast if missing in production
if ENV_PATH.exists():
    load_dotenv(ENV_PATH)
else:
    # On Azure, .env MUST exist for credentials
    import warnings
    warnings.warn(f"[CONFIG] .env not found at {ENV_PATH} — using environment variables only")

# ─── API Keys ────────────────────────────────────────────────────────────────
ANTHROPIC_API_KEY   = os.getenv("ANTHROPIC_API_KEY", "")
CRUNCHBASE_API_KEY  = os.getenv("CRUNCHBASE_API_KEY", "")
HUNTER_API_KEY      = os.getenv("HUNTER_API_KEY", "")
TWITTER_BEARER      = os.getenv("TWITTER_BEARER_TOKEN", "")

# ─── Outreach Identity ───────────────────────────────────────────────────────
SENDER_NAME         = os.getenv("SENDER_NAME", "Alex")
SENDER_SERVICE      = os.getenv("SENDER_SERVICE", "cybersecurity and AI automation")
SENDER_COMPANY      = os.getenv("SENDER_COMPANY", "StealthOps")

# ─── Database ────────────────────────────────────────────────────────────────
DB_PATH             = os.getenv("DB_PATH", str(BASE_DIR / "data" / "leads.db"))

# ─── HTTP / Scraping ─────────────────────────────────────────────────────────
REQUEST_TIMEOUT     = 15          # seconds per request
RETRY_ATTEMPTS      = 3           # tenacity retries
RETRY_WAIT_MIN      = 2           # seconds
RETRY_WAIT_MAX      = 8           # seconds
RATE_LIMIT_DELAY    = (2.0, 5.0)  # (min, max) random sleep between requests

PROXIES = {}
if os.getenv("PROXY_HTTP"):
    PROXIES = {
        "http":  os.getenv("PROXY_HTTP"),
        "https": os.getenv("PROXY_HTTPS", os.getenv("PROXY_HTTP")),
    }

# ─── Scraping Targets ────────────────────────────────────────────────────────
# YC batch codes to scrape (most recent first)
YC_BATCHES = ["W24", "S23", "W23", "S22"]

# Product Hunt: fetch this many pages of recent launches
PRODUCT_HUNT_PAGES = 3

# Max companies to process per run (keep low while testing)
MAX_LEADS_PER_RUN   = 50

# ─── Lead Scoring Weights ────────────────────────────────────────────────────
SCORE_WEIGHTS = {
    "recent_funding":    30,   # funded in last 12 months
    "hiring_signals":    25,   # active job postings
    "recent_launch":     20,   # product launched recently
    "tech_stack_match":  15,   # uses cloud/SaaS/modern stack
    "founder_reachable": 10,   # contact info findable
}

MIN_SCORE_THRESHOLD = 15       # leads below this are dropped
                               # Note: with --no-external, expect lower scores (no website enrichment)

# ─── Output ──────────────────────────────────────────────────────────────────
OUTPUT_CSV = os.getenv("OUTPUT_CSV", str(BASE_DIR / "output" / "leads_enriched.csv"))
OUTPUT_DB  = DB_PATH

# ─── Claude model for DM generation ─────────────────────────────────────────
CLAUDE_MODEL = "claude-sonnet-4-20250514"
DM_MAX_TOKENS = 300
