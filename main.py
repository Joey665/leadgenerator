"""
main.py — Pipeline orchestrator for the Lead Generation System.

Full pipeline:
  1. Scrape → raw company data from multiple sources
  2. Parse  → canonical Lead schema + website enrichment
  3. Enrich → growth signals, pain points, contact info
  4. Filter → score and rank, drop low-quality leads
  5. DMs    → personalized cold messages via Claude
  6. Export → CSV + SQLite + Twitter DM queue

Usage:
  python main.py                    # Full run
  python main.py --dry-run          # Skip DM generation and sending
  python main.py --source yc        # Only scrape YC
  python main.py --max 20           # Limit to 20 leads
  python main.py --metrics          # Print outreach metrics
"""

import os
import sys
import json
import logging
import argparse
from datetime import datetime
from pathlib import Path

import pandas as pd
from rich.console import Console
from rich.table import Table
from rich.progress import track
from rich import print as rprint

# ─── Base directory (absolute paths for all resources) ───────────────────────
BASE_DIR = Path(__file__).resolve().parent

# ─── Module imports ───────────────────────────────────────────────────────────
sys.path.insert(0, str(BASE_DIR))
import config
from modules.scraper  import run_all_scrapers, scrape_yc_companies, scrape_product_hunt, scrape_crunchbase_recent
from modules.parser   import parse_all
from modules.enrich   import enrich_all
from modules.filter   import rank_and_filter
from modules.outreach import generate_all_dms, export_twitter_dm_queue, send_cold_email_for_lead
from modules.storage  import init_db, save_all_leads, get_metrics

# ─── Logging setup ───────────────────────────────────────────────────────────
(BASE_DIR / "logs").mkdir(parents=True, exist_ok=True)
(BASE_DIR / "output").mkdir(parents=True, exist_ok=True)
(BASE_DIR / "data").mkdir(parents=True, exist_ok=True)

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s — %(message)s",
    handlers=[
        logging.FileHandler(BASE_DIR / "logs" / f"run_{datetime.now().strftime('%Y%m%d_%H%M%S')}.log"),
        logging.StreamHandler(sys.stdout),
    ]
)
logger = logging.getLogger(__name__)
console = Console()


# ─── Export helpers ───────────────────────────────────────────────────────────

CSV_COLUMNS = [
    "company_name",
    "founder_name",
    "founder_role",
    "website",
    "source",
    "batch",
    "last_funding_type",
    "last_funded_at",
    "funding_total_usd",
    "job_count",
    "is_hiring",
    "tech_stack",
    "growth_signals",
    "pain_points",
    "urgency_score",
    "lead_score",
    "contact_channel",
    "founder_email",
    "founder_twitter",
    "founder_linkedin",
    "personalized_dm",
]

def export_csv(leads: list[dict], path: str = config.OUTPUT_CSV):
    rows = []
    for l in leads:
        row = {k: l.get(k, "") for k in CSV_COLUMNS}
        # Flatten lists to readable strings
        for list_col in ("tech_stack", "growth_signals", "pain_points", "open_roles"):
            val = row.get(list_col, []) or []
            row[list_col] = " | ".join(val) if isinstance(val, list) else val
        rows.append(row)

    df = pd.DataFrame(rows, columns=CSV_COLUMNS)
    df.to_csv(path, index=False)
    console.print(f"\n[bold green]✓ CSV exported:[/bold green] {path} ({len(df)} leads)")
    return path


def print_lead_table(leads: list[dict], max_rows: int = 15):
    table = Table(
        title=f"🎯 Top {min(len(leads), max_rows)} Leads",
        show_header=True,
        header_style="bold cyan",
    )
    table.add_column("Score", style="bold yellow", width=6)
    table.add_column("Company",        width=22)
    table.add_column("Founder",        width=18)
    table.add_column("Signal",         width=30)
    table.add_column("Channel",        width=16)

    for lead in leads[:max_rows]:
        signals = lead.get("growth_signals") or []
        table.add_row(
            str(lead.get("lead_score", 0)),
            lead.get("company_name", "")[:22],
            lead.get("founder_name", "—")[:18],
            signals[0][:30] if signals else "—",
            lead.get("contact_channel", "—"),
        )
    console.print(table)


def print_sample_dms(leads: list[dict], count: int = 3):
    console.print("\n[bold magenta]═══ SAMPLE PERSONALIZED DMs ═══[/bold magenta]\n")
    for lead in leads[:count]:
        console.print(f"[bold]Company:[/bold] {lead.get('company_name')} — "
                      f"[dim]Score: {lead.get('lead_score')} | "
                      f"Channel: {lead.get('contact_channel')}[/dim]")
        console.print(f"[dim]Founder:[/dim] {lead.get('founder_name') or 'Unknown'} "
                      f"({lead.get('founder_role') or 'Founder'})")
        console.print()
        dm = lead.get("personalized_dm", "[DM not generated]")
        for line in dm.split("\n"):
            console.print(f"  [green]{line}[/green]")
        console.print("\n" + "─" * 60 + "\n")


def print_metrics():
    m = get_metrics()
    if not m or not m.get("total_sent"):
        console.print("[yellow]No outreach data yet.[/yellow]")
        return

    console.print("\n[bold cyan]═══ OUTREACH METRICS ═══[/bold cyan]")
    console.print(f"  Total Sent:      {m.get('total_sent', 0)}")
    console.print(f"  Opens:           {m.get('total_opened', 0)}  ({m.get('open_rate_pct', 0)}%)")
    console.print(f"  Replies:         {m.get('total_replied', 0)}  ({m.get('reply_rate_pct', 0)}%)")
    console.print(f"  Conversions:     {m.get('total_converted', 0)}  ({m.get('conversion_rate_pct', 0)}%)")


# ─── Main Pipeline ────────────────────────────────────────────────────────────

def run_pipeline(args):
    start = datetime.now()
    console.print("\n[bold cyan]╔══════════════════════════════════════╗[/bold cyan]")
    console.print("[bold cyan]║   LEAD GENERATION SYSTEM — RUNNING  ║[/bold cyan]")
    console.print("[bold cyan]╚══════════════════════════════════════╝[/bold cyan]\n")

    # ── Init DB ──────────────────────────────────────────────────────────────
    init_db()

    # ── STEP 1: Scrape ───────────────────────────────────────────────────────
    console.print("[bold]STEP 1/5:[/bold] Scraping data sources...")

    if args.source == "yc":
        raw = scrape_yc_companies(allow_mock=args.mock_data)
    elif args.source == "ph":
        raw = scrape_product_hunt(allow_mock=args.mock_data)
    elif args.source == "crunchbase":
        raw = scrape_crunchbase_recent(allow_mock=args.mock_data)
    else:
        raw = run_all_scrapers(allow_mock=args.mock_data)

    if args.max:
        raw = raw[:args.max]

    console.print(f"  → {len(raw)} raw companies collected\n")

    if not raw:
        console.print("[red]No data collected. Check your configuration and API keys.[/red]")
        return

    # ── STEP 2: Parse ────────────────────────────────────────────────────────
    console.print("[bold]STEP 2/5:[/bold] Parsing + normalizing leads...")
    leads = parse_all(raw, allow_external=not args.no_external)
    console.print(f"  → {len(leads)} leads parsed\n")

    # ── STEP 3: Enrich ───────────────────────────────────────────────────────
    console.print("[bold]STEP 3/5:[/bold] Enriching with signals + contact info...")
    leads = enrich_all(leads, allow_external=not args.no_external)
    console.print(f"  → {len(leads)} leads enriched\n")

    # ── STEP 4: Filter + Rank ─────────────────────────────────────────────────
    console.print("[bold]STEP 4/5:[/bold] Scoring and filtering leads...")
    shortlist = rank_and_filter(leads, min_threshold=args.min_score)
    console.print(f"  → {len(shortlist)} leads in shortlist\n")

    if not shortlist:
        console.print("[yellow]No leads passed the score threshold. "
                      "Lower MIN_SCORE_THRESHOLD in config.py or adjust sources.[/yellow]")
        return

    # ── STEP 5: Generate DMs ─────────────────────────────────────────────────
    if args.dry_run:
        console.print("[bold]STEP 5/5:[/bold] [yellow]DRY RUN — skipping DM generation[/yellow]\n")
    else:
        console.print("[bold]STEP 5/5:[/bold] Generating personalized DMs via Claude...")
        if not config.ANTHROPIC_API_KEY:
            console.print("  [yellow]⚠ ANTHROPIC_API_KEY not set — using fallback templates[/yellow]")
        shortlist = generate_all_dms(shortlist, allow_external=not args.no_external)
        console.print(f"  → DMs generated for {len(shortlist)} leads\n")

    # ── Export ───────────────────────────────────────────────────────────────
    csv_path = export_csv(shortlist)
    save_all_leads(shortlist)

    # Export Twitter DM queue
    twitter_leads = [l for l in shortlist if l.get("founder_twitter")]
    if twitter_leads:
        export_twitter_dm_queue(twitter_leads)
        console.print(f"[bold green]✓ Twitter DM queue:[/bold green] output/twitter_dm_queue.json "
                      f"({len(twitter_leads)} targets)")

    # Send cold emails (if enabled and SMTP configured)
    email_leads = [l for l in shortlist if l.get("founder_email")]
    if email_leads and args.send_emails:
        console.print(f"\n[bold]Sending emails:[/bold] {len(email_leads)} leads")
        sent_count = 0
        for lead in email_leads:
            if send_cold_email_for_lead(lead):
                sent_count += 1
        console.print(f"[bold green]✓ Emails sent:[/bold green] {sent_count}/{len(email_leads)}")
    elif email_leads and not args.send_emails:
        console.print(f"[dim]ℹ {len(email_leads)} leads have email addresses. "
                      f"Use --send-emails to send cold emails.[/dim]")

    # ── Print results ─────────────────────────────────────────────────────────
    print_lead_table(shortlist)

    if not args.dry_run:
        print_sample_dms(shortlist, count=3)

    elapsed = (datetime.now() - start).seconds
    console.print(f"\n[bold green]✓ Pipeline complete in {elapsed}s[/bold green]")
    console.print(f"  Leads ready for outreach: [bold]{len(shortlist)}[/bold]")
    console.print(f"  Output: [underline]{csv_path}[/underline]\n")


# ─── Entry point ─────────────────────────────────────────────────────────────

def main():
    parser = argparse.ArgumentParser(
        description="Startup Lead Generation + Outreach Intelligence System"
    )
    parser.add_argument("--dry-run",  action="store_true",
                        help="Run pipeline without DM generation or sending")
    parser.add_argument("--source",   choices=["all", "yc", "ph", "crunchbase"], default="all",
                        help="Limit to a specific data source")
    parser.add_argument("--max",      type=int, default=config.MAX_LEADS_PER_RUN,
                        help="Maximum leads to process")
    parser.add_argument("--min-score", type=int, default=config.MIN_SCORE_THRESHOLD,
                        help=f"Lead score threshold for filtering (default: {config.MIN_SCORE_THRESHOLD})")
    parser.add_argument("--mock-data", action="store_true",
                        help="Allow mock data fallback if real sources fail (dev only)")
    parser.add_argument("--no-external", action="store_true",
                        help="Disable external HTTP/API calls (offline mode)")
    parser.add_argument("--send-emails", action="store_true",
                        help="Send cold emails to leads with email addresses (requires SMTP config)")
    parser.add_argument("--metrics",  action="store_true",
                        help="Print outreach metrics and exit")
    args = parser.parse_args()

    if args.metrics:
        init_db()
        print_metrics()
        return

    run_pipeline(args)


if __name__ == "__main__":
    main()
