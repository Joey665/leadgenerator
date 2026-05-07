"""
parser.py — Structured data extraction from raw scraper output.

Takes raw dicts from scraper.py and normalises them into
the canonical Lead schema used throughout the pipeline.

Also visits company websites to extract:
  - Tech stack signals (job listings, meta tags, footer)
  - Founder names if missing
  - Social handles
"""

import re
import logging
from urllib.parse import urlparse
from typing import Optional

import requests
from bs4 import BeautifulSoup

import sys, os
sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))
import config
from modules.scraper import _get, _sleep

logger = logging.getLogger(__name__)


# ─── Canonical Lead Schema ───────────────────────────────────────────────────
LEAD_KEYS = [
    "company_name",
    "website",
    "description",
    "source",
    "batch",               # YC batch e.g. "W24"
    "founded_on",
    "funding_total_usd",
    "last_funding_type",   # seed / pre_seed / series_a
    "last_funded_at",
    "employee_range",
    "tags",                # list of category strings
    "is_hiring",
    "job_count",
    "open_roles",          # list of role titles
    "hiring_teams",        # e.g. ["Engineering", "Security"]
    "jobs_url",
    "founder_name",
    "founder_role",
    "founder_twitter",
    "founder_linkedin",
    "founder_email",
    "tech_stack",          # inferred list
    "twitter_bio",
    "twitter_followers",
    "recent_tweets",
    "ph_url",
    # Filled by enrich.py:
    "pain_points",
    "growth_signals",
    "urgency_score",
    "lead_score",
    "contact_channel",
    "personalized_dm",
]


# ─── Tech stack keyword signals ──────────────────────────────────────────────
TECH_SIGNALS = {
    "aws":         ["aws", "amazon web services", "ec2", "s3 bucket", "lambda"],
    "gcp":         ["google cloud", "gcp", "bigquery", "cloud run"],
    "azure":       ["azure", "microsoft cloud"],
    "kubernetes":  ["kubernetes", "k8s", "helm", "eks", "gke"],
    "docker":      ["docker", "containerized", "containers"],
    "react":       ["react", "nextjs", "next.js"],
    "node":        ["node.js", "nodejs", "express"],
    "python":      ["python", "django", "fastapi", "flask"],
    "postgres":    ["postgresql", "postgres"],
    "mongodb":     ["mongodb", "mongo"],
    "stripe":      ["stripe"],
    "openai":      ["openai", "gpt-4", "chatgpt"],
    "anthropic":   ["anthropic", "claude"],
    "langchain":   ["langchain", "langgraph"],
    "vercel":      ["vercel"],
    "supabase":    ["supabase"],
    "terraform":   ["terraform", "infrastructure as code", "iac"],
    "github_ci":   ["github actions", "ci/cd", "cicd"],
}

FOUNDER_ROLES = [
    "ceo", "cto", "co-founder", "cofounder", "founder", "chief executive",
    "chief technology", "president", "managing director",
]


def parse_lead(raw: dict, allow_external: bool = True) -> dict:
    """
    Convert a raw scraper dict into a canonical Lead dict.
    Visits the company website for additional signals.
    """
    lead = {k: None for k in LEAD_KEYS}

    # Map common raw fields
    lead["company_name"]      = _clean(raw.get("name", ""))
    lead["website"]           = _normalise_url(raw.get("website", ""))
    lead["description"]       = _clean(raw.get("description", ""))
    lead["source"]            = raw.get("source", "unknown")
    lead["batch"]             = raw.get("batch")
    lead["founded_on"]        = raw.get("founded_on")
    lead["funding_total_usd"] = raw.get("funding_total")
    lead["last_funding_type"] = raw.get("last_funding", raw.get("last_funding_type"))
    lead["last_funded_at"]    = raw.get("last_funded_at")
    lead["employee_range"]    = raw.get("employees", raw.get("team_size"))
    lead["tags"]              = raw.get("tags", []) or []
    lead["is_hiring"]         = bool(raw.get("is_hiring", False))
    lead["job_count"]         = raw.get("job_count", 0) or 0
    lead["open_roles"]        = raw.get("roles", []) or []
    lead["hiring_teams"]      = raw.get("teams", []) or []
    lead["jobs_url"]          = raw.get("jobs_url")
    lead["ph_url"]            = raw.get("ph_url")

    # Pre-filled from scraper enrichment steps
    lead["founder_name"]      = raw.get("founder_name")
    lead["founder_role"]      = raw.get("founder_role")
    lead["founder_twitter"]   = raw.get("founder_twitter")
    lead["founder_linkedin"]  = raw.get("founder_linkedin")
    lead["twitter_bio"]       = raw.get("twitter_bio")
    lead["twitter_followers"] = raw.get("twitter_followers")
    lead["recent_tweets"]     = raw.get("recent_tweets", [])

    # Visit website for deeper extraction (skip in offline/no-external mode)
    if lead["website"] and allow_external:
        site_data = _parse_website(lead["website"])
        lead["tech_stack"] = site_data.get("tech_stack", [])
        if not lead["founder_name"]:
            lead["founder_name"] = site_data.get("founder_name")
            lead["founder_role"] = site_data.get("founder_role")
        if not lead["founder_twitter"]:
            lead["founder_twitter"] = site_data.get("twitter_handle")
        if not lead["founder_linkedin"]:
            lead["founder_linkedin"] = site_data.get("linkedin_url")

    return lead


def _parse_website(url: str) -> dict:
    """
    Visit company website and extract:
     - Tech stack signals from meta tags / job page copy
     - Founder names from About or Team pages
     - Social handles
    """
    result = {
        "tech_stack": [],
        "founder_name": None,
        "founder_role": None,
        "twitter_handle": None,
        "linkedin_url": None,
    }
    try:
        resp = _get(url)
        soup = BeautifulSoup(resp.text, "lxml")
        full_text = resp.text.lower()

        # ── Tech stack detection ──────────────────────────────────────────
        found_tech = []
        for tech, keywords in TECH_SIGNALS.items():
            if any(kw in full_text for kw in keywords):
                found_tech.append(tech)
        result["tech_stack"] = found_tech

        # ── Social handles ────────────────────────────────────────────────
        for a in soup.find_all("a", href=True):
            href = a["href"]
            if "twitter.com/" in href or "x.com/" in href:
                handle = href.rstrip("/").split("/")[-1]
                if handle and handle not in ("share", "intent", "twitter"):
                    result["twitter_handle"] = handle
            if "linkedin.com/in/" in href:
                result["linkedin_url"] = href

        # ── Founder name from About/Team page ─────────────────────────────
        # Try common about-page patterns
        founder = _extract_founder_from_soup(soup)
        if founder:
            result["founder_name"] = founder["name"]
            result["founder_role"] = founder["role"]
        else:
            # Try /about or /team page
            about_urls = [
                url.rstrip("/") + "/about",
                url.rstrip("/") + "/team",
            ]
            for aurl in about_urls:
                try:
                    aresp = _get(aurl)
                    asoup = BeautifulSoup(aresp.text, "lxml")
                    founder = _extract_founder_from_soup(asoup)
                    if founder:
                        result["founder_name"] = founder["name"]
                        result["founder_role"] = founder["role"]
                        break
                except Exception:
                    pass

    except Exception as e:
        logger.debug(f"[Parser] Website parse failed for {url}: {e}")

    return result


def _extract_founder_from_soup(soup: BeautifulSoup) -> Optional[dict]:
    """
    Heuristic founder detection from HTML.
    Looks for role-adjacent name patterns.
    """
    # Strategy 1: Look for title/role text near a name-like string
    for el in soup.find_all(["h3", "h4", "p", "span", "div"]):
        text = el.get_text(strip=True).lower()
        for role in FOUNDER_ROLES:
            if role in text:
                # The name is often a sibling or parent element
                parent = el.find_parent()
                if parent:
                    name_el = parent.find(["h2", "h3", "strong", "b"])
                    if name_el:
                        name = name_el.get_text(strip=True)
                        if _is_person_name(name):
                            return {
                                "name": name,
                                "role": _best_match_role(text),
                            }
    return None


def _is_person_name(text: str) -> bool:
    """Rough heuristic: 2–4 words, title-cased, no special chars."""
    words = text.strip().split()
    if not 1 < len(words) <= 4:
        return False
    if not all(w[0].isupper() for w in words if w):
        return False
    if any(c in text for c in ["@", "http", ".", "–", "|", "/"]):
        return False
    return True


def _best_match_role(text: str) -> str:
    priority = ["ceo", "cto", "co-founder", "cofounder", "founder", "president"]
    for r in priority:
        if r in text:
            return r.title()
    return "Founder"


def _clean(text: str) -> str:
    if not text:
        return ""
    return re.sub(r"\s+", " ", text).strip()


def _normalise_url(url: str) -> str:
    if not url:
        return ""
    url = url.strip()
    if not url.startswith(("http://", "https://")):
        url = "https://" + url
    parsed = urlparse(url)
    return f"{parsed.scheme}://{parsed.netloc}"


def parse_all(raw_companies: list[dict], allow_external: bool = True) -> list[dict]:
    """Parse all raw companies into canonical leads."""
    leads = []
    for i, raw in enumerate(raw_companies):
        name = raw.get("name", "?")
        logger.info(f"[Parser] {i+1}/{len(raw_companies)} — {name}")
        try:
            lead = parse_lead(raw, allow_external=allow_external)
            if lead["company_name"]:
                leads.append(lead)
        except Exception as e:
            logger.error(f"[Parser] Failed for {name}: {e}")
    logger.info(f"[Parser] {len(leads)} leads parsed")
    return leads
