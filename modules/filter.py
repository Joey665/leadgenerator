"""
filter.py — Lead scoring and filtering engine.

Assigns a composite score to each lead based on:
  - Recency of funding
  - Hiring activity volume + role relevance
  - Company stage fit
  - Tech stack relevance
  - Contact reachability
  - Signal density

Leads below MIN_SCORE_THRESHOLD are dropped.
Remaining leads are sorted by score (descending).
"""

import logging
from datetime import datetime

import sys, os
sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))
import config

logger = logging.getLogger(__name__)

# ─── Score Components ─────────────────────────────────────────────────────────

def score_funding_recency(lead: dict) -> int:
    """Max 30 pts. More recent = higher score."""
    funded_at = lead.get("last_funded_at")
    if not funded_at:
        # YC companies are implicitly recently funded by batch
        if lead.get("batch") in ("W24", "S23"):
            return 22
        return 0

    try:
        funded = datetime.strptime(str(funded_at)[:10], "%Y-%m-%d")
        days   = (datetime.utcnow() - funded).days
        if days <= 30:   return 30
        if days <= 90:   return 25
        if days <= 180:  return 20
        if days <= 365:  return 12
        if days <= 730:  return 5
    except Exception:
        pass
    return 0


def score_hiring_activity(lead: dict) -> int:
    """Max 25 pts. More relevant hiring = higher score."""
    job_count = int(lead.get("job_count") or 0)
    roles     = " ".join(lead.get("open_roles") or []).lower()
    teams     = " ".join(lead.get("hiring_teams") or []).lower()

    base = 0
    if job_count > 15: base = 20
    elif job_count > 8: base = 16
    elif job_count > 3: base = 11
    elif job_count > 0: base = 6

    # Bonus for security / infra / platform roles (our target buyer)
    security_adjacent = ["security", "devops", "sre", "platform", "infra", "cloud"]
    if any(k in roles or k in teams for k in security_adjacent):
        base = min(base + 5, 25)

    return base


def score_recent_launch(lead: dict) -> int:
    """Max 20 pts. Product Hunt or YC recent batch."""
    if lead.get("source") == "product_hunt":
        return 20
    if lead.get("batch") in ("W24",):
        return 18
    if lead.get("batch") in ("S23",):
        return 14
    if lead.get("batch") in ("W23",):
        return 8
    return 0


def score_tech_relevance(lead: dict) -> int:
    """
    Max 15 pts. Cloud + AI = higher relevance for our services.
    Weighted because we offer cybersecurity + AI automation.
    """
    tech  = set(lead.get("tech_stack") or [])
    tags  = " ".join(lead.get("tags") or []).lower()
    desc  = (lead.get("description") or "").lower()

    score = 0
    high_value_tech = {"aws", "gcp", "azure", "kubernetes", "docker", "terraform"}
    ai_tech         = {"openai", "anthropic", "langchain"}

    score += min(len(tech & high_value_tech) * 3, 9)
    score += min(len(tech & ai_tech) * 3, 6)

    # Check tags/description for B2B SaaS signals
    if any(k in tags or k in desc for k in ["b2b", "enterprise", "saas", "api"]):
        score = min(score + 3, 15)

    return score


def score_contact_reachability(lead: dict) -> int:
    """Max 10 pts. Can we actually reach this person?"""
    if lead.get("founder_email"):       return 10
    if lead.get("founder_twitter"):     return 8
    if lead.get("founder_linkedin"):    return 6
    if lead.get("founder_name"):        return 3   # name known, channel unknown
    return 0


def compute_lead_score(lead: dict) -> int:
    """
    Composite lead score (0–100).
    Weights mirror config.SCORE_WEIGHTS for transparency.
    """
    score = (
        score_funding_recency(lead)    +  # max 30
        score_hiring_activity(lead)    +  # max 25
        score_recent_launch(lead)      +  # max 20
        score_tech_relevance(lead)     +  # max 15
        score_contact_reachability(lead)  # max 10
    )
    return min(score, 100)


def rank_and_filter(leads: list[dict], min_threshold: int = None) -> list[dict]:
    """
    Score all leads, drop those below threshold, sort descending.
    Returns the shortlist ready for DM generation.
    
    Args:
        leads: List of enriched lead dicts
        min_threshold: Override MIN_SCORE_THRESHOLD (defaults to config value)
    """
    threshold = min_threshold if min_threshold is not None else config.MIN_SCORE_THRESHOLD

    scored = []
    for lead in leads:
        s = compute_lead_score(lead)
        lead["lead_score"] = s
        scored.append(lead)

    # Filter
    shortlist = [l for l in scored if l["lead_score"] >= threshold]
    dropped   = len(scored) - len(shortlist)

    # Sort by score desc, urgency desc as tiebreaker
    shortlist.sort(
        key=lambda l: (l["lead_score"], l.get("urgency_score") or 0),
        reverse=True,
    )

    logger.info(
        f"[Filter] {len(shortlist)} leads passed (threshold={threshold}), "
        f"{dropped} dropped"
    )
    for lead in shortlist[:5]:
        logger.info(
            f"  → {lead['company_name']:<30} score={lead['lead_score']:>3}  "
            f"urgency={lead.get('urgency_score', 0):>3}  "
            f"channel={lead.get('contact_channel')}"
        )

    return shortlist
