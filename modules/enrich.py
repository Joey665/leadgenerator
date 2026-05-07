"""
enrich.py — Lead intelligence enrichment layer.

For each parsed lead, this module:
  1. Finds founder contact info (Hunter.io email, Twitter, LinkedIn)
  2. Detects growth signals from hiring patterns + recent activity
  3. Infers likely pain points based on company stage + tech stack
  4. Assigns an urgency score
  5. Determines best contact channel

No hallucination. All inferences are rule-based from real signals.
"""

import re
import logging
from datetime import datetime, timedelta
from typing import Optional

import requests

import sys, os
sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))
import config
from modules.scraper import _get, _sleep

logger = logging.getLogger(__name__)


# ─── Pain point inference rules ──────────────────────────────────────────────
# Maps (company signals) → (likely pain points)

PAIN_POINT_RULES = [
    # Signal: recent seed/pre-seed funding
    {
        "condition": lambda l: l.get("last_funding_type") in ("seed", "pre_seed", "angel"),
        "pain_points": [
            "No dedicated security function yet — founders are wearing every hat",
            "Moving fast on product, likely skipping security basics",
            "Investor pressure to show traction may lead to cutting corners",
        ],
        "signal": "Recent seed/angel funding",
    },
    # Signal: Series A
    {
        "condition": lambda l: l.get("last_funding_type") == "series_a",
        "pain_points": [
            "Scaling infra fast — security gaps compound at this stage",
            "Enterprise clients will start asking for SOC2 / compliance",
            "Security tech debt from pre-series-A days becoming critical",
        ],
        "signal": "Series A funding",
    },
    # Signal: hiring engineers rapidly
    {
        "condition": lambda l: _has_engineering_roles(l),
        "pain_points": [
            "Rapid engineering hiring = sprawling access controls and secret management issues",
            "Each new dev is a potential insider threat vector if onboarding lacks security",
            "Code review cadence breaks down at scale — vulnerability surface grows",
        ],
        "signal": "Hiring engineers aggressively",
    },
    # Signal: AI/ML product
    {
        "condition": lambda l: _is_ai_company(l),
        "pain_points": [
            "LLM prompt injection and data leakage are now live attack surfaces",
            "Training data provenance and model access controls often ignored early on",
            "AI regulatory compliance (EU AI Act, NIST) is a 2024 reality",
        ],
        "signal": "AI/ML product",
    },
    # Signal: B2B SaaS with cloud infra
    {
        "condition": lambda l: _is_saas_b2b(l),
        "pain_points": [
            "Single-tenant to multi-tenant migration creates data isolation risks",
            "API security and customer data segregation are non-trivial at scale",
            "Enterprise deals stall without a security review package",
        ],
        "signal": "B2B SaaS on cloud",
    },
    # Signal: using AWS/GCP/Azure
    {
        "condition": lambda l: bool(set(l.get("tech_stack") or []) & {"aws", "gcp", "azure"}),
        "pain_points": [
            "Cloud misconfiguration is the #1 breach vector for early-stage startups",
            "IAM sprawl — too many devs with too-broad permissions",
            "No cloud spend anomaly detection = both financial and security risk",
        ],
        "signal": "Cloud infrastructure",
    },
    # Signal: product launched recently (YC, PH)
    {
        "condition": lambda l: l.get("source") in ("yc", "product_hunt"),
        "pain_points": [
            "Public launch = increased attack surface overnight",
            "Scraping, credential stuffing, and abuse hit immediately after launch",
            "No incident response plan for when (not if) something goes wrong",
        ],
        "signal": "Recent public launch",
    },
]


def _has_engineering_roles(lead: dict) -> bool:
    roles = " ".join(lead.get("open_roles") or []).lower()
    teams = " ".join(lead.get("hiring_teams") or []).lower()
    eng_keywords = ["engineer", "developer", "sre", "devops", "backend", "frontend", "security"]
    return any(k in roles or k in teams for k in eng_keywords)

def _is_ai_company(lead: dict) -> bool:
    text = " ".join([
        lead.get("description") or "",
        " ".join(lead.get("tags") or []),
        " ".join(lead.get("tech_stack") or []),
    ]).lower()
    return any(k in text for k in ["ai", "ml", "llm", "gpt", "machine learning", "openai", "anthropic"])

def _is_saas_b2b(lead: dict) -> bool:
    text = " ".join([
        lead.get("description") or "",
        " ".join(lead.get("tags") or []),
    ]).lower()
    return any(k in text for k in ["saas", "b2b", "enterprise", "api", "platform"])


# ─── Growth signals ──────────────────────────────────────────────────────────

GROWTH_SIGNAL_RULES = [
    (lambda l: int(l.get("job_count") or 0) > 10,           "Hiring 10+ roles simultaneously"),
    (lambda l: int(l.get("job_count") or 0) > 3,            "Active hiring across multiple roles"),
    (lambda l: l.get("last_funded_at") and _funded_recently(l, 90),  "Funded in last 90 days"),
    (lambda l: l.get("last_funded_at") and _funded_recently(l, 180), "Funded in last 6 months"),
    (lambda l: l.get("source") == "product_hunt",            "Recent Product Hunt launch"),
    (lambda l: l.get("source") == "yc" and l.get("batch") in ("W24", "S23"), "Recent YC batch"),
    (lambda l: _is_ai_company(l),                            "AI-first product"),
    (lambda l: int(l.get("twitter_followers") or 0) > 5000, "Growing social presence (5k+ followers)"),
    (lambda l: _has_engineering_roles(l),                    "Engineering team scaling"),
]

def _funded_recently(lead: dict, days: int) -> bool:
    raw = lead.get("last_funded_at")
    if not raw:
        return False
    try:
        funded = datetime.strptime(str(raw)[:10], "%Y-%m-%d")
        return (datetime.utcnow() - funded).days <= days
    except Exception:
        return False


def _detect_growth_signals(lead: dict) -> list[str]:
    signals = []
    for condition, label in GROWTH_SIGNAL_RULES:
        try:
            if condition(lead):
                signals.append(label)
        except Exception:
            pass
    return list(dict.fromkeys(signals))  # dedup, preserve order


def _infer_pain_points(lead: dict) -> list[str]:
    pain_points = []
    for rule in PAIN_POINT_RULES:
        try:
            if rule["condition"](lead):
                pain_points.extend(rule["pain_points"][:1])  # 1 per matching rule
        except Exception:
            pass
    return list(dict.fromkeys(pain_points))


def _urgency_score(lead: dict, growth_signals: list[str]) -> int:
    """0–100 urgency score based on recency + volume of signals."""
    score = 0
    if _funded_recently(lead, 90):   score += 35
    elif _funded_recently(lead, 180): score += 20
    if int(lead.get("job_count") or 0) > 10: score += 25
    elif int(lead.get("job_count") or 0) > 3: score += 15
    if lead.get("source") == "product_hunt":  score += 15
    if _is_ai_company(lead): score += 10
    score += min(len(growth_signals) * 5, 20)
    return min(score, 100)


# ─── Contact information enrichment ──────────────────────────────────────────

def _find_email_hunter(name: str, domain: str) -> Optional[str]:
    """
    Use Hunter.io's free API (25 searches/month) to find founder email.
    https://hunter.io/api-documentation/v2#email-finder
    """
    if not config.HUNTER_API_KEY or not name or not domain:
        return None
    try:
        parts = name.strip().split()
        first = parts[0] if parts else ""
        last  = parts[-1] if len(parts) > 1 else ""
        resp = requests.get(
            "https://api.hunter.io/v2/email-finder",
            params={
                "domain":     domain,
                "first_name": first,
                "last_name":  last,
                "api_key":    config.HUNTER_API_KEY,
            },
            timeout=config.REQUEST_TIMEOUT,
        )
        resp.raise_for_status()
        data  = resp.json().get("data", {})
        email = data.get("email")
        score = data.get("score", 0)
        _sleep()
        return email if email and score > 50 else None
    except Exception as e:
        logger.debug(f"[Hunter] {name}@{domain}: {e}")
        return None


def _domain_from_url(url: str) -> str:
    from urllib.parse import urlparse
    parsed = urlparse(url or "")
    return parsed.netloc.lstrip("www.") if parsed.netloc else ""


def _best_contact_channel(lead: dict) -> str:
    """Determine highest-probability outreach channel."""
    if lead.get("founder_email"):
        return "Email"
    if lead.get("founder_twitter"):
        return "Twitter/X DM"
    if lead.get("founder_linkedin"):
        return "LinkedIn DM"
    if lead.get("website"):
        return "Website contact form"
    return "Unknown"


# ─── Main enrichment function ─────────────────────────────────────────────────

def enrich_lead(lead: dict, allow_external: bool = True) -> dict:
    """
    Enrich a single parsed lead with:
    - Growth signals
    - Pain points
    - Urgency score
    - Founder email (Hunter.io)
    - Best contact channel
    """
    growth_signals = _detect_growth_signals(lead)
    pain_points    = _infer_pain_points(lead)
    urgency        = _urgency_score(lead, growth_signals)

    lead["growth_signals"] = growth_signals
    lead["pain_points"]    = pain_points
    lead["urgency_score"]  = urgency

    # Try to find email if we have name + domain (skip external API lookups in offline mode)
    if allow_external and not lead.get("founder_email") and lead.get("founder_name") and lead.get("website"):
        domain = _domain_from_url(lead["website"])
        lead["founder_email"] = _find_email_hunter(lead["founder_name"], domain)

    lead["contact_channel"] = _best_contact_channel(lead)
    return lead


def enrich_all(leads: list[dict], allow_external: bool = True) -> list[dict]:
    enriched = []
    for i, lead in enumerate(leads):
        name = lead.get("company_name", "?")
        logger.info(f"[Enrich] {i+1}/{len(leads)} — {name}")
        try:
            enriched.append(enrich_lead(lead, allow_external=allow_external))
        except Exception as e:
            logger.error(f"[Enrich] Failed for {name}: {e}")
            enriched.append(lead)
    logger.info(f"[Enrich] {len(enriched)} leads enriched")
    return enriched
