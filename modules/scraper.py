"""
scraper.py — Multi-source startup data collector.

Sources (all legal, public data):
  1. YC Company Directory      — public HTML
  2. Product Hunt              — public HTML
  3. Crunchbase API            — free Basic tier (1k calls/mo)
  4. Wellfound / AngelList     — public company pages
  5. Job boards                — Lever / Greenhouse / Ashby (public JSON APIs)

Design principles:
  - Rotating User-Agent headers
  - Exponential-backoff retries (tenacity)
  - Randomised per-request sleep to mimic human rhythm
  - All scraping is of publicly accessible, non-authenticated pages
"""

import time
import random
import logging
from typing import Optional

import requests
import httpx
from bs4 import BeautifulSoup
from tenacity import retry, stop_after_attempt, wait_random, retry_if_exception_type

import sys, os
sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))
import config

logger = logging.getLogger(__name__)

# ─── Rotating User-Agent pool ────────────────────────────────────────────────
USER_AGENTS = [
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36",
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/605.1.15 "
    "(KHTML, like Gecko) Version/17.4 Safari/605.1.15",
    "Mozilla/5.0 (X11; Linux x86_64; rv:125.0) Gecko/20100101 Firefox/125.0",
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/123.0.0.0 Safari/537.36",
]

def _headers() -> dict:
    return {
        "User-Agent": random.choice(USER_AGENTS),
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        "Accept-Language": "en-US,en;q=0.5",
        "Accept-Encoding": "gzip, deflate, br",
        "Connection": "keep-alive",
        "DNT": "1",
    }

def _sleep():
    """Randomised rate-limit sleep between requests."""
    lo, hi = config.RATE_LIMIT_DELAY
    time.sleep(random.uniform(lo, hi))


@retry(
    stop=stop_after_attempt(config.RETRY_ATTEMPTS),
    wait=wait_random(min=config.RETRY_WAIT_MIN, max=config.RETRY_WAIT_MAX),
    retry=retry_if_exception_type((requests.RequestException, httpx.RequestError)),
    reraise=True,
)
def _get(url: str, params: dict = None, json_mode: bool = False) -> Optional[requests.Response]:
    """Resilient GET with headers, proxies, and retry logic."""
    try:
        resp = requests.get(
            url,
            headers=_headers(),
            params=params,
            timeout=config.REQUEST_TIMEOUT,
            proxies=config.PROXIES or None,
        )
        resp.raise_for_status()
        _sleep()
        return resp
    except requests.HTTPError as e:
        if e.response is not None and e.response.status_code in (403, 429, 503):
            logger.warning(f"Rate-limited / blocked on {url} — backing off")
        raise


# ══════════════════════════════════════════════════════════════════════════════
# SOURCE 1: YC Company Directory
# URL: https://www.ycombinator.com/companies
# Method: Public HTML — no auth required
# ══════════════════════════════════════════════════════════════════════════════

def scrape_yc_companies(batches: list = None, allow_mock: bool = False) -> list[dict]:
    """
    Scrape YC's public company directory via OSS API.
    Returns list of raw company dicts with hiring data.
    
    Endpoint: https://yc-oss.github.io/api/companies/hiring.json
    This endpoint returns companies with open hiring positions (high-intent signal).
    
    Args:
        batches: Ignored (endpoint returns all companies, we filter client-side if needed)
        allow_mock: If True, return mock data on failure; if False, raise error
    """
    url = "https://yc-oss.github.io/api/companies/hiring.json"
    companies = []

    logger.info("[YC] Fetching from YC OSS API (hiring companies)")
    try:
        resp = _get(url)
        data = resp.json()
        
        # API returns list of companies or dict with "companies" key
        companies_list = data if isinstance(data, list) else data.get("companies", [])
        
        for c in companies_list:
            companies.append({
                "source":       "yc",
                "name":         c.get("name", ""),
                "website":      c.get("website") or c.get("url", ""),
                "description":  c.get("description") or c.get("tagline", ""),
                "batch":        c.get("batch", ""),
                "team_size":    c.get("team_size") or c.get("headcount"),
                "tags":         c.get("tags", []) or c.get("categories", []),
                "is_hiring":    True,  # Endpoint only returns hiring companies
                "yc_slug":      c.get("slug", ""),
                "founded_at":   c.get("founded_at"),
                "funding_total": c.get("total_funding_usd"),
                "location":     c.get("location"),
            })
        
        logger.info(f"[YC] {len(companies)} hiring companies fetched")
        _sleep()
        return companies

    except Exception as e:
        logger.error(f"[YC] API fetch failed: {e}")
        if allow_mock:
            logger.warning("[YC] Falling back to mock data")
            return scrape_mock_data()
        raise


# ══════════════════════════════════════════════════════════════════════════════
# SOURCE 2: Product Hunt Recent Launches
# URL: https://www.producthunt.com/
# Method: Public HTML scraping
# ══════════════════════════════════════════════════════════════════════════════

def scrape_product_hunt(pages: int = None, allow_mock: bool = False) -> list[dict]:
    """
    Scrape recent product launches from Product Hunt.
    Returns list of raw launch dicts.
    
    Args:
        pages: Number of pages to fetch
        allow_mock: If True, return mock data on failure; if False, raise error
    """
    pages = pages or config.PRODUCT_HUNT_PAGES
    launches = []
    base_url = "https://www.producthunt.com"

    for page in range(1, pages + 1):
        url = f"{base_url}?page={page}"
        logger.info(f"[ProductHunt] Fetching page {page}")
        try:
            resp = _get(url)
            soup = BeautifulSoup(resp.text, "lxml")

            # PH uses data-test attributes consistently
            items = soup.select('[data-test="homepage-section-0"] [data-test*="post-item"]')
            if not items:
                # fallback selector for layout variations
                items = soup.select("section li[class*='item']")

            for item in items:
                name_el    = item.select_one('[data-test="product-name"], h3')
                tagline_el = item.select_one('[data-test="product-tagline"], p')
                link_el    = item.select_one("a[href*='/posts/']")

                name    = name_el.get_text(strip=True)    if name_el    else ""
                tagline = tagline_el.get_text(strip=True) if tagline_el else ""
                ph_url  = base_url + link_el["href"]      if link_el    else ""

                if name:
                    launches.append({
                        "source":      "product_hunt",
                        "name":        name,
                        "description": tagline,
                        "ph_url":      ph_url,
                        "website":     "",   # enriched later from PH post page
                        "is_hiring":   False,
                        "tags":        [],
                    })

            logger.info(f"[ProductHunt] Page {page}: {len(items)} launches")
        except Exception as e:
            logger.error(f"[ProductHunt] Page {page} failed: {e}")

    return launches


def scrape_product_hunt_post(ph_url: str) -> dict:
    """
    Fetch individual PH post to get maker's website + maker names.
    Called during enrichment for PH leads.
    """
    data = {"website": "", "makers": []}
    try:
        resp = _get(ph_url)
        soup = BeautifulSoup(resp.text, "lxml")

        # Website link
        site_el = soup.select_one('a[data-test="visit-website-button"], a[href*="ref=producthunt"]')
        if site_el:
            href = site_el.get("href", "")
            # Strip PH redirect wrapper if present
            if "producthunt.com/r/" not in href:
                data["website"] = href

        # Maker names
        makers = soup.select('[data-test*="maker"] [data-test="user-name"], .maker [class*="name"]')
        data["makers"] = [m.get_text(strip=True) for m in makers]
    except Exception as e:
        logger.debug(f"[ProductHunt] Post detail fetch failed {ph_url}: {e}")
    return data


# ══════════════════════════════════════════════════════════════════════════════
# SOURCE 3: Crunchbase API (Basic tier — free, 1000 calls/month)
# Docs: https://data.crunchbase.com/docs
# Requires: CRUNCHBASE_API_KEY in .env
# ══════════════════════════════════════════════════════════════════════════════

def scrape_crunchbase_recent(days_back: int = 180, allow_mock: bool = False) -> list[dict]:
    """
    Fetch recently funded companies via Crunchbase Basic API.
    Filters: seed/series-a, founded < 24 months ago.
    
    Args:
        days_back: Number of days to look back for recent funding
        allow_mock: If True, return mock data on failure; if False, raise error
    """
    if not config.CRUNCHBASE_API_KEY:
        logger.warning("[Crunchbase] No API key — skipping. Get a free key at crunchbase.com/api")
        return []

    companies = []
    base = "https://api.crunchbase.com/api/v4"

    # Search for recently funded companies
    url = f"{base}/searches/organizations"
    payload = {
        "field_ids": [
            "identifier", "short_description", "homepage_url",
            "founded_on", "funding_total", "last_funding_type",
            "last_funding_at", "num_employees_enum", "categories",
        ],
        "predicate_values": [
            {
                "field_id": "last_funding_at",
                "operator_id": "gte",
                "values": [_days_ago_iso(days_back)],
            },
            {
                "field_id": "last_funding_type",
                "operator_id": "includes",
                "values": ["seed", "angel", "pre_seed", "series_a"],
            },
        ],
        "order": [{"field_id": "last_funding_at", "sort": "desc"}],
        "limit": 25,
    }

    try:
        resp = requests.post(
            url,
            json=payload,
            params={"user_key": config.CRUNCHBASE_API_KEY},
            headers={"Content-Type": "application/json"},
            timeout=config.REQUEST_TIMEOUT,
        )
        resp.raise_for_status()
        entities = resp.json().get("entities", [])

        for e in entities:
            p = e.get("properties", {})
            companies.append({
                "source":         "crunchbase",
                "name":           p.get("identifier", {}).get("value", ""),
                "website":        p.get("homepage_url", ""),
                "description":    p.get("short_description", ""),
                "founded_on":     p.get("founded_on", {}).get("value", ""),
                "funding_total":  p.get("funding_total", {}).get("value_usd"),
                "last_funding":   p.get("last_funding_type", ""),
                "last_funded_at": p.get("last_funding_at", ""),
                "employees":      p.get("num_employees_enum", ""),
                "tags":           [c.get("value") for c in p.get("categories", [])],
                "is_hiring":      False,
            })
        logger.info(f"[Crunchbase] {len(companies)} companies fetched")
    except Exception as e:
        logger.error(f"[Crunchbase] API error: {e}")

    return companies


# ══════════════════════════════════════════════════════════════════════════════
# SOURCE 4: Public Job Boards — Lever, Greenhouse, Ashby
# These platforms expose PUBLIC JSON APIs (no auth required)
# Used to detect hiring signals and find company names/websites
# ══════════════════════════════════════════════════════════════════════════════

# Known startups with public Lever boards (expand this list or seed from DB)
LEVER_TARGETS = [
    # Add company slugs here, e.g. "openai", "anthropic", "perplexity"
    # We'll demonstrate the pattern; in production populate from YC/CB data
]

def scrape_lever_jobs(company_slug: str) -> dict:
    """
    Fetch public Lever job board for a company.
    Lever exposes: GET https://api.lever.co/v0/postings/{company}?mode=json
    """
    url = f"https://api.lever.co/v0/postings/{company_slug}?mode=json"
    try:
        resp = _get(url)
        postings = resp.json()
        roles = [p.get("text", "") for p in postings]
        teams = list({p.get("categories", {}).get("team", "") for p in postings})
        return {
            "job_count":    len(postings),
            "roles":        roles[:10],
            "teams":        [t for t in teams if t],
            "is_hiring":    len(postings) > 0,
            "jobs_url":     f"https://jobs.lever.co/{company_slug}",
        }
    except Exception:
        return {"job_count": 0, "roles": [], "teams": [], "is_hiring": False}


def scrape_greenhouse_jobs(company_slug: str) -> dict:
    """
    Fetch public Greenhouse job board.
    Greenhouse exposes: GET https://boards-api.greenhouse.io/v1/boards/{company}/jobs
    """
    url = f"https://boards-api.greenhouse.io/v1/boards/{company_slug}/jobs"
    try:
        resp = _get(url)
        jobs = resp.json().get("jobs", [])
        roles = [j.get("title", "") for j in jobs]
        return {
            "job_count": len(jobs),
            "roles":     roles[:10],
            "is_hiring": len(jobs) > 0,
            "jobs_url":  f"https://boards.greenhouse.io/{company_slug}",
        }
    except Exception:
        return {"job_count": 0, "roles": [], "is_hiring": False}


def scrape_ashby_jobs(company_slug: str) -> dict:
    """
    Fetch public Ashby job board.
    Ashby exposes: GET https://api.ashbyhq.com/posting-api/job-board/{company}
    """
    url = f"https://api.ashbyhq.com/posting-api/job-board/{company_slug}"
    try:
        resp = _get(url)
        jobs = resp.json().get("jobPostings", [])
        roles = [j.get("title", "") for j in jobs]
        return {
            "job_count": len(jobs),
            "roles":     roles[:10],
            "is_hiring": len(jobs) > 0,
            "jobs_url":  f"https://jobs.ashbyhq.com/{company_slug}",
        }
    except Exception:
        return {"job_count": 0, "roles": [], "is_hiring": False}


# ══════════════════════════════════════════════════════════════════════════════
# SOURCE 5: Twitter / X public profile data
# Method: Twitter API v2 Bearer token (free Developer account)
# ══════════════════════════════════════════════════════════════════════════════

def fetch_twitter_profile(username: str) -> dict:
    """
    Fetch public Twitter/X profile using v2 API.
    Requires TWITTER_BEARER_TOKEN in .env (free dev account).
    Returns recent tweets + bio for signal detection.
    """
    if not config.TWITTER_BEARER:
        return {}

    headers = {"Authorization": f"Bearer {config.TWITTER_BEARER}"}
    base    = "https://api.twitter.com/2"

    try:
        # Get user by username
        resp = requests.get(
            f"{base}/users/by/username/{username}",
            headers=headers,
            params={
                "user.fields": "description,public_metrics,entities,url",
            },
            timeout=config.REQUEST_TIMEOUT,
        )
        resp.raise_for_status()
        user = resp.json().get("data", {})
        uid  = user.get("id")
        if not uid:
            return {}

        _sleep()

        # Get recent tweets (last 10)
        tweets_resp = requests.get(
            f"{base}/users/{uid}/tweets",
            headers=headers,
            params={"max_results": 10, "tweet.fields": "created_at,text"},
            timeout=config.REQUEST_TIMEOUT,
        )
        tweets = tweets_resp.json().get("data", []) if tweets_resp.ok else []

        return {
            "twitter_bio":       user.get("description", ""),
            "twitter_followers": user.get("public_metrics", {}).get("followers_count", 0),
            "recent_tweets":     [t["text"] for t in tweets],
        }
    except Exception as e:
        logger.debug(f"[Twitter] {username}: {e}")
        return {}


# ──────────────────────────────────────────────────────────────────────────────
# Utilities
# ──────────────────────────────────────────────────────────────────────────────

def _days_ago_iso(days: int) -> str:
    from datetime import datetime, timedelta
    return (datetime.utcnow() - timedelta(days=days)).strftime("%Y-%m-%d")


def scrape_mock_data() -> list[dict]:
    """
    Generate test startup data for development/testing (no external APIs required).
    """
    mock_companies = [
        {
            "name": "SecureAI Labs",
            "website": "https://secureailabs.com",
            "description": "LLM security and content filtering for enterprises",
            "source": "mock",
            "batch": "W24",
            "team_size": 12,
            "hiring_status": "hiring",
            "founder_name": "Alice Chen",
        },
        {
            "name": "CloudGuard Systems",
            "website": "https://cloudguardsys.io",
            "description": "Cloud access control and compliance automation",
            "source": "mock",
            "batch": "S23",
            "team_size": 8,
            "hiring_status": "hiring",
            "founder_name": "Bob Martinez",
        },
        {
            "name": "DataVault Inc",
            "website": "https://datavaultinc.com",
            "description": "Zero-trust data encryption and access",
            "source": "mock",
            "batch": "W24",
            "team_size": 15,
            "hiring_status": "hiring",
            "founder_name": "Carol Singh",
        },
        {
            "name": "ThreatDetect AI",
            "website": "https://threatdetect.ai",
            "description": "ML-powered threat detection and response",
            "source": "mock",
            "batch": "S24",
            "team_size": 5,
            "hiring_status": "hiring",
            "founder_name": "Dave Kim",
        },
    ]
    logger.info("[Mock] Using test data (no external API calls)")
    return mock_companies


def run_all_scrapers(allow_mock: bool = False) -> list[dict]:
    """
    Master scraper: run all sources and return unified raw lead list.
    Deduplicates by normalized company name.
    
    Args:
        allow_mock: If True, fall back to mock data if all sources fail.
                   If False, raise RuntimeError if no real data collected.
    
    Raises:
        RuntimeError: If allow_mock=False and all sources return no data
    """
    all_companies: list[dict] = []

    logger.info("═══ SCRAPER: Starting all sources ═══")

    # 1. YC (currently disabled - endpoint unreachable)
    yc = scrape_yc_companies(allow_mock=False)
    all_companies.extend(yc)
    logger.info(f"YC → {len(yc)} companies")

    # 2. Product Hunt
    ph = scrape_product_hunt(allow_mock=False)
    all_companies.extend(ph)
    logger.info(f"ProductHunt → {len(ph)} launches")

    # 3. Crunchbase (if key provided)
    cb = scrape_crunchbase_recent(allow_mock=False)
    all_companies.extend(cb)
    logger.info(f"Crunchbase → {len(cb)} companies")

    # Handle empty result
    if not all_companies:
        if allow_mock:
            logger.warning("No data from external sources — using mock test data (DEV ONLY)")
            all_companies = scrape_mock_data()
        else:
            error_msg = (
                "No real data collected from any source. Check:\n"
                "  1. Network connectivity\n"
                "  2. API keys (CRUNCHBASE_API_KEY, etc.)\n"
                "  3. Source endpoints\n"
                "Use --mock-data flag to enable test data fallback for development."
            )
            logger.error(error_msg)
            raise RuntimeError(error_msg)

    # Deduplicate by normalized name
    seen  = set()
    deduped = []
    for c in all_companies:
        key = c.get("name", "").lower().strip()
        if key and key not in seen:
            seen.add(key)
            deduped.append(c)

    logger.info(f"═══ SCRAPER: {len(deduped)} unique companies after dedup ═══")
    return deduped[:config.MAX_LEADS_PER_RUN]
