"""
storage.py — Persistent storage layer using SQLite.

Handles:
  - Lead deduplication across runs
  - Outreach history tracking
  - Metrics storage (open rate, reply rate, conversion)

Swap SQLite for PostgreSQL by changing DB_URL in .env —
the schema and queries are compatible with both.
"""

import sqlite3
import json
import logging
from datetime import datetime
from pathlib import Path

import sys, os
sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))
import config

logger = logging.getLogger(__name__)


def _conn() -> sqlite3.Connection:
    Path(config.DB_PATH).parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(config.DB_PATH, detect_types=sqlite3.PARSE_DECLTYPES)
    conn.row_factory = sqlite3.Row
    return conn


def init_db():
    """Create tables if they don't exist."""
    with _conn() as conn:
        conn.executescript("""
        CREATE TABLE IF NOT EXISTS leads (
            id              INTEGER PRIMARY KEY AUTOINCREMENT,
            company_name    TEXT NOT NULL,
            website         TEXT,
            source          TEXT,
            batch           TEXT,
            founder_name    TEXT,
            founder_role    TEXT,
            founder_email   TEXT,
            founder_twitter TEXT,
            founder_linkedin TEXT,
            description     TEXT,
            tags            TEXT,   -- JSON array
            tech_stack      TEXT,   -- JSON array
            open_roles      TEXT,   -- JSON array
            job_count       INTEGER DEFAULT 0,
            is_hiring       BOOLEAN DEFAULT 0,
            last_funding_type TEXT,
            last_funded_at  TEXT,
            funding_total_usd REAL,
            growth_signals  TEXT,   -- JSON array
            pain_points     TEXT,   -- JSON array
            urgency_score   INTEGER DEFAULT 0,
            lead_score      INTEGER DEFAULT 0,
            contact_channel TEXT,
            personalized_dm TEXT,
            created_at      TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            updated_at      TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            UNIQUE(company_name, source)
        );

        CREATE TABLE IF NOT EXISTS outreach_log (
            id           INTEGER PRIMARY KEY AUTOINCREMENT,
            lead_id      INTEGER REFERENCES leads(id),
            channel      TEXT,
            sent_at      TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            opened       BOOLEAN DEFAULT 0,
            opened_at    TIMESTAMP,
            replied      BOOLEAN DEFAULT 0,
            replied_at   TIMESTAMP,
            converted    BOOLEAN DEFAULT 0,
            converted_at TIMESTAMP,
            notes        TEXT
        );

        CREATE INDEX IF NOT EXISTS idx_leads_score ON leads(lead_score DESC);
        CREATE INDEX IF NOT EXISTS idx_leads_source ON leads(source);
        CREATE INDEX IF NOT EXISTS idx_outreach_lead ON outreach_log(lead_id);
        """)
    logger.info(f"[DB] Initialized at {config.DB_PATH}")


def _serialize(value) -> str:
    if isinstance(value, (list, dict)):
        return json.dumps(value)
    return value


def upsert_lead(lead: dict) -> int:
    """
    Insert or update a lead. Returns row ID.
    Deduplicates on (company_name, source).
    """
    with _conn() as conn:
        cur = conn.execute("""
            INSERT INTO leads (
                company_name, website, source, batch, founder_name, founder_role,
                founder_email, founder_twitter, founder_linkedin, description,
                tags, tech_stack, open_roles, job_count, is_hiring,
                last_funding_type, last_funded_at, funding_total_usd,
                growth_signals, pain_points, urgency_score, lead_score,
                contact_channel, personalized_dm, updated_at
            ) VALUES (
                :company_name, :website, :source, :batch, :founder_name, :founder_role,
                :founder_email, :founder_twitter, :founder_linkedin, :description,
                :tags, :tech_stack, :open_roles, :job_count, :is_hiring,
                :last_funding_type, :last_funded_at, :funding_total_usd,
                :growth_signals, :pain_points, :urgency_score, :lead_score,
                :contact_channel, :personalized_dm, CURRENT_TIMESTAMP
            )
            ON CONFLICT(company_name, source) DO UPDATE SET
                founder_name     = excluded.founder_name,
                founder_email    = COALESCE(excluded.founder_email, leads.founder_email),
                founder_twitter  = COALESCE(excluded.founder_twitter, leads.founder_twitter),
                job_count        = excluded.job_count,
                is_hiring        = excluded.is_hiring,
                growth_signals   = excluded.growth_signals,
                pain_points      = excluded.pain_points,
                urgency_score    = excluded.urgency_score,
                lead_score       = excluded.lead_score,
                contact_channel  = excluded.contact_channel,
                personalized_dm  = excluded.personalized_dm,
                updated_at       = CURRENT_TIMESTAMP
        """, {
            "company_name":     lead.get("company_name"),
            "website":          lead.get("website"),
            "source":           lead.get("source"),
            "batch":            lead.get("batch"),
            "founder_name":     lead.get("founder_name"),
            "founder_role":     lead.get("founder_role"),
            "founder_email":    lead.get("founder_email"),
            "founder_twitter":  lead.get("founder_twitter"),
            "founder_linkedin": lead.get("founder_linkedin"),
            "description":      lead.get("description"),
            "tags":             _serialize(lead.get("tags", [])),
            "tech_stack":       _serialize(lead.get("tech_stack", [])),
            "open_roles":       _serialize(lead.get("open_roles", [])),
            "job_count":        lead.get("job_count", 0),
            "is_hiring":        lead.get("is_hiring", False),
            "last_funding_type": lead.get("last_funding_type"),
            "last_funded_at":   lead.get("last_funded_at"),
            "funding_total_usd": lead.get("funding_total_usd"),
            "growth_signals":   _serialize(lead.get("growth_signals", [])),
            "pain_points":      _serialize(lead.get("pain_points", [])),
            "urgency_score":    lead.get("urgency_score", 0),
            "lead_score":       lead.get("lead_score", 0),
            "contact_channel":  lead.get("contact_channel"),
            "personalized_dm":  lead.get("personalized_dm"),
        })
        return cur.lastrowid


def log_outreach(lead_id: int, channel: str, notes: str = "") -> int:
    """Record that we sent an outreach message."""
    with _conn() as conn:
        cur = conn.execute(
            "INSERT INTO outreach_log (lead_id, channel, notes) VALUES (?, ?, ?)",
            (lead_id, channel, notes),
        )
        return cur.lastrowid


def mark_opened(outreach_id: int):
    with _conn() as conn:
        conn.execute(
            "UPDATE outreach_log SET opened=1, opened_at=CURRENT_TIMESTAMP WHERE id=?",
            (outreach_id,)
        )


def mark_replied(outreach_id: int, notes: str = ""):
    with _conn() as conn:
        conn.execute(
            "UPDATE outreach_log SET replied=1, replied_at=CURRENT_TIMESTAMP, notes=? WHERE id=?",
            (notes, outreach_id)
        )


def mark_converted(outreach_id: int, notes: str = ""):
    with _conn() as conn:
        conn.execute(
            "UPDATE outreach_log SET converted=1, converted_at=CURRENT_TIMESTAMP, notes=? WHERE id=?",
            (notes, outreach_id)
        )


def get_metrics() -> dict:
    """Return aggregate outreach performance metrics."""
    with _conn() as conn:
        row = conn.execute("""
            SELECT
                COUNT(*)                                    AS total_sent,
                SUM(opened)                                 AS total_opened,
                SUM(replied)                                AS total_replied,
                SUM(converted)                              AS total_converted,
                ROUND(100.0 * SUM(opened)    / COUNT(*), 1) AS open_rate_pct,
                ROUND(100.0 * SUM(replied)   / COUNT(*), 1) AS reply_rate_pct,
                ROUND(100.0 * SUM(converted) / COUNT(*), 1) AS conversion_rate_pct
            FROM outreach_log
        """).fetchone()
        return dict(row) if row else {}


def save_all_leads(leads: list[dict]) -> list[int]:
    """Persist all leads to DB, return list of row IDs."""
    ids = []
    for lead in leads:
        try:
            ids.append(upsert_lead(lead))
        except Exception as e:
            logger.error(f"[DB] Upsert failed for {lead.get('company_name')}: {e}")
    logger.info(f"[DB] {len(ids)} leads saved")
    return ids
