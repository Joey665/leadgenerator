"""
outreach.py — Personalized cold DM generation engine.

Uses Claude (claude-sonnet-4) to generate sharp, context-aware
cold DMs for each lead. Each DM:
  - References a SPECIFIC signal (funding, launch, hiring)
  - Sounds like a real person, not a template
  - Positions the sender as someone who understands startup pressure
  - Offers relevant value (cybersecurity / automation / AI)
  - Is 4–6 lines max
  - Ends with a low-friction CTA

Also includes:
  - Email sending (SMTP)
  - Twitter DM skeleton (manual-safe flow)
  - Tracking placeholders
"""

import os
import logging
import smtplib
import json
from email.mime.text import MIMEText
from email.mime.multipart import MIMEMultipart
from typing import Optional

import anthropic

import sys
sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))
import config

logger = logging.getLogger(__name__)

# ─── Claude client ────────────────────────────────────────────────────────────
_client: Optional[anthropic.Anthropic] = None

def _get_client() -> anthropic.Anthropic:
    global _client
    if _client is None:
        if not config.ANTHROPIC_API_KEY:
            raise ValueError("ANTHROPIC_API_KEY not set in .env")
        _client = anthropic.Anthropic(api_key=config.ANTHROPIC_API_KEY)
    return _client


# ─── DM Generation ───────────────────────────────────────────────────────────

DM_SYSTEM_PROMPT = """You are an expert B2B cold outreach copywriter who has generated 
millions in pipeline for cybersecurity and AI automation companies.

Your job is to write a SHORT, SHARP cold DM (4–6 lines max) that:
- Opens by referencing ONE specific, real signal about their company (funding, launch, hiring)
- Positions the sender as someone who deeply understands early-stage startup challenges
- Hints at a specific problem they likely have right now (don't be vague)
- Offers genuine value without overselling
- Ends with a SINGLE low-friction CTA (not "jump on a call" — more casual)
- Sounds like a smart founder texting another founder, NOT a salesperson

Tone: Direct, sharp, credible. No fluff. No "I hope this finds you well."
Format: Plain text. No bullet points. No signature block needed.

NEVER write generic lines like:
- "I help startups like yours..."  
- "I noticed your company..."
- "Would love to connect!"
- "Let me know if you'd be interested"

DO write lines like:
- "Saw you closed your seed round last month — that's usually when infra starts..."
- "Hiring 12 engineers while your security team is still 0? Classic early-stage trap."
- "Your PH launch looked solid — those usually come with an immediate abuse spike though."
"""

def _build_dm_prompt(lead: dict) -> str:
    """Build a rich, lead-specific prompt for Claude."""

    signals = lead.get("growth_signals") or []
    pain_points = lead.get("pain_points") or []
    tech = lead.get("tech_stack") or []

    # Pick the sharpest signal for the opening hook
    primary_signal = signals[0] if signals else "recent activity"
    primary_pain   = pain_points[0] if pain_points else "scaling fast without security guardrails"

    # Build context block
    context_parts = []
    if lead.get("last_funding_type") and lead.get("last_funded_at"):
        context_parts.append(
            f"Funding: {lead['last_funding_type'].replace('_', ' ').title()} "
            f"(closed around {str(lead['last_funded_at'])[:7]})"
        )
    if lead.get("job_count"):
        roles_preview = ", ".join((lead.get("open_roles") or [])[:3])
        context_parts.append(
            f"Currently hiring {lead['job_count']} roles including: {roles_preview}"
        )
    if lead.get("source") == "product_hunt":
        context_parts.append("Recently launched on Product Hunt")
    if lead.get("batch"):
        context_parts.append(f"YC {lead['batch']} company")
    if tech:
        context_parts.append(f"Tech stack: {', '.join(tech[:5])}")
    if lead.get("description"):
        context_parts.append(f"What they do: {lead['description'][:200]}")

    context = "\n".join(context_parts) if context_parts else "Early-stage startup"

    channel = lead.get("contact_channel", "DM")
    is_twitter = "twitter" in channel.lower()
    is_email   = "email" in channel.lower()

    channel_note = ""
    if is_twitter:
        channel_note = "This is a Twitter/X DM — keep it under 280 characters if possible."
    elif is_email:
        channel_note = "This is a cold email — you can go slightly longer (6–8 lines) and add a subject line."

    return f"""Write a cold DM for this specific lead.

SENDER CONTEXT:
Name: {config.SENDER_NAME}
Offering: {config.SENDER_SERVICE}
Company: {config.SENDER_COMPANY}

LEAD INFO:
Company: {lead.get("company_name", "Unknown")}
Founder: {lead.get("founder_name") or "the founder"}
Role: {lead.get("founder_role") or "Founder"}

COMPANY CONTEXT:
{context}

PRIMARY SIGNAL TO OPEN WITH:
{primary_signal}

CORE PAIN POINT TO HINT AT:
{primary_pain}

CHANNEL: {channel}
{channel_note}

Write the DM now. Plain text only. No placeholders like [Name] — use the actual names."""


def generate_dm(lead: dict, allow_external: bool = True) -> str:
    """
    Generate a personalized cold DM for a single lead using Claude.
    Returns the DM text string.
    """
    # If external calls are disabled, use the fallback template only
    if not allow_external:
        logger.info(f"[Outreach] Offline mode — using fallback DM for {lead.get('company_name')}")
        return _fallback_dm(lead)

    try:
        client = _get_client()
        prompt = _build_dm_prompt(lead)

        response = client.messages.create(
            model=config.CLAUDE_MODEL,
            max_tokens=config.DM_MAX_TOKENS,
            system=DM_SYSTEM_PROMPT,
            messages=[{"role": "user", "content": prompt}],
        )
        dm = response.content[0].text.strip()
        logger.info(f"[Outreach] DM generated for {lead.get('company_name')}")
        return dm

    except Exception as e:
        logger.error(f"[Outreach] DM generation failed for {lead.get('company_name')}: {e}")
        return _fallback_dm(lead)


def _fallback_dm(lead: dict) -> str:
    """Simple template fallback if Claude API is unavailable."""
    signal = (lead.get("growth_signals") or ["recent growth"])[0].lower()
    pain   = (lead.get("pain_points") or ["scaling fast"])[0][:80]
    name   = lead.get("founder_name") or "there"
    co     = lead.get("company_name") or "your company"

    return (
        f"Hey {name} — noticed {co} has been {signal}. "
        f"That stage usually comes with: {pain} "
        f"I work on exactly this with early-stage teams. "
        f"Worth a quick chat?"
    )


def generate_all_dms(leads: list[dict], allow_external: bool = True) -> list[dict]:
    """Generate DMs for all leads in the shortlist."""
    for i, lead in enumerate(leads):
        name = lead.get("company_name", "?")
        logger.info(f"[Outreach] {i+1}/{len(leads)} — {name}")
        lead["personalized_dm"] = generate_dm(lead, allow_external=allow_external)
    return leads


# ─── Email Sending ────────────────────────────────────────────────────────────

def send_email(
    to_email: str,
    subject: str,
    body: str,
    from_name: str = None,
) -> bool:
    """
    Send a cold email via SMTP.
    Configure SMTP_* variables in .env.

    For Gmail: use an App Password (not your main password).
    For deliverability: use a warmed sending domain (Instantly, Lemlist, etc.)
    """
    smtp_host = os.getenv("SMTP_HOST", "smtp.gmail.com")
    smtp_port = int(os.getenv("SMTP_PORT", 587))
    smtp_user = os.getenv("SMTP_USER")
    smtp_pass = os.getenv("SMTP_PASS")
    sender    = from_name or config.SENDER_NAME

    if not smtp_user or not smtp_pass:
        logger.warning("[Email] SMTP credentials not configured — skipping send")
        return False

    try:
        msg = MIMEMultipart("alternative")
        msg["Subject"] = subject
        msg["From"]    = f"{sender} <{smtp_user}>"
        msg["To"]      = to_email
        msg.attach(MIMEText(body, "plain"))

        with smtplib.SMTP(smtp_host, smtp_port) as server:
            server.ehlo()
            server.starttls()
            server.login(smtp_user, smtp_pass)
            server.sendmail(smtp_user, to_email, msg.as_string())

        logger.info(f"[Email] Sent to {to_email}")
        return True
    except Exception as e:
        logger.error(f"[Email] Failed to send to {to_email}: {e}")
        return False


def send_cold_email_for_lead(lead: dict) -> bool:
    """
    Send the generated DM as a cold email to a lead.
    Subject line is generated separately for email channel.
    """
    email = lead.get("founder_email")
    if not email:
        logger.debug(f"[Email] No email for {lead.get('company_name')} — skipping")
        return False

    dm = lead.get("personalized_dm", "")
    # Generate subject line from first line of DM
    first_line = dm.split("\n")[0][:60] if dm else "Quick thought"
    subject = first_line.rstrip(".,;").strip()

    return send_email(
        to_email=email,
        subject=subject,
        body=dm,
    )


# ─── Twitter DM (Manual-Safe Flow) ───────────────────────────────────────────
# Twitter's ToS prohibits automated DMs via unauthorized bots.
# Safe approach: export a queue of DMs to send manually or via
# an approved Twitter client like Hypefury or TweetDM.

def export_twitter_dm_queue(leads: list[dict], output_path: str = "output/twitter_dm_queue.json"):
    """
    Export a JSON queue of Twitter DMs to send manually.
    Open this file in your browser and copy-paste each DM.
    """
    queue = []
    for lead in leads:
        handle = lead.get("founder_twitter")
        if not handle:
            continue
        queue.append({
            "twitter_handle": f"@{handle}",
            "company":        lead.get("company_name"),
            "dm":             lead.get("personalized_dm", ""),
            "profile_url":    f"https://x.com/{handle}",
        })

    os.makedirs(os.path.dirname(output_path), exist_ok=True)
    with open(output_path, "w") as f:
        json.dump(queue, f, indent=2)

    logger.info(f"[Twitter] {len(queue)} DMs exported to {output_path}")
    return queue


# ─── Metrics Tracking ────────────────────────────────────────────────────────
# In production, store these in your SQLite/PostgreSQL DB (see storage.py)

OUTREACH_METRICS_SCHEMA = {
    "lead_id":         "TEXT PRIMARY KEY",
    "company_name":    "TEXT",
    "channel":         "TEXT",
    "sent_at":         "TIMESTAMP",
    "opened":          "BOOLEAN DEFAULT 0",
    "replied":         "BOOLEAN DEFAULT 0",
    "converted":       "BOOLEAN DEFAULT 0",
    "notes":           "TEXT",
}

# Track rates manually or with email tracking pixels (Mailtrack, HubSpot, etc.)
# Twitter: track manually (replied to your DM = positive signal)
# Email: use Instantly.ai or Lemlist for open/reply tracking at scale
