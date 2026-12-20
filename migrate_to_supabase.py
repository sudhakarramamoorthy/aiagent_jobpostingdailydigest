#!/usr/bin/env python3
"""One-Time Migration Utility: Local Excel + SQLite -> Supabase Multi-Tenant Cloud.

Imports your existing local `config/*.xlsx` criteria (e.g. `Job_Digest_Criteria#1`,
`Job_Digest_Criteria#2`) and all historic rows from `job_agent.db` into your
authenticated Supabase account (`jd_job_criteria` and `jd_tracked_jobs`).

Safety guarantees:
  - Idempotent: existing criteria with the same name for the user are reused
    (never duplicated), and tracked jobs use `on_conflict=criteria_id,job_key`.
  - Supports `--dry-run` to inspect exact counts before writing to Supabase.
  - Marks the user's `onboarding_completed = true` so User A lands directly on
    their migrated criteria console.

Usage:
  python migrate_to_supabase.py --email you@gmail.com --dry-run
  python migrate_to_supabase.py --email you@gmail.com
"""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path
from typing import Any

try:
    from dotenv import load_dotenv
except ImportError:  # pragma: no cover
    load_dotenv = None

from agent import (
    BASE_DIR,
    CONFIG_DIR,
    DEFAULT_DB_PATH,
    SearchProfile,
    init_db,
    load_search_profiles,
)
from cloud_backend import SupabaseClient, flag_to_relevance_tier


def _locations_dict_to_jsonb(locations: dict[str, list[str]]) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for region, cities in locations.items():
        for city in cities:
            rows.append({"region": region, "city": city, "active": True})
    return rows


def _format_recipients_for_user(profile: SearchProfile, owner_email: str) -> str:
    """Place owner's login email first (Recipient #1) and keep up to 2 additional recipients (#2, #3)."""
    primary = owner_email.strip()
    extras: list[str] = []
    seen = {primary.lower()} if primary else set()
    for addr in profile.recipients:
        cleaned = addr.strip()
        if not cleaned or "@" not in cleaned:
            continue
        key = cleaned.lower()
        if key in seen:
            continue
        seen.add(key)
        extras.append(cleaned)
        if len(extras) >= 2:
            break
    ordered = ([primary] if primary else []) + extras
    return ", ".join(ordered)


def _load_sqlite_rows_by_profile(db_path: Path) -> dict[str, list[dict[str, Any]]]:
    if not db_path.exists():
        return {}
    conn = init_db(db_path)
    try:
        rows = conn.execute(
            """
            SELECT profile_id, job_key, title, organization, region, city,
                   match_score, flag, reason, salary_inr, tax_rate, apply_url,
                   posted_freshness, status, closing_date, last_checked_at, created_at
            FROM seen_jobs
            ORDER BY created_at ASC
            """
        ).fetchall()
    finally:
        conn.close()

    grouped: dict[str, list[dict[str, Any]]] = {}
    for r in rows:
        grouped.setdefault(str(r["profile_id"]), []).append(dict(r))
    return grouped


def migrate(
    *,
    owner_email: str,
    dry_run: bool = False,
    config_dir: Path = CONFIG_DIR,
    db_path: Path = DEFAULT_DB_PATH,
    supabase_client: SupabaseClient | None = None,
) -> dict[str, Any]:
    """Migrate local Excel profiles and SQLite history into Supabase for `owner_email`."""
    profiles = load_search_profiles(config_excel_url="", config_dir=config_dir)
    sqlite_by_profile = _load_sqlite_rows_by_profile(db_path)

    summary: dict[str, Any] = {
        "owner_email": owner_email,
        "dry_run": dry_run,
        "profiles_found": len(profiles),
        "criteria_created": 0,
        "criteria_reused": 0,
        "jobs_migrated": 0,
        "details": [],
    }

    if dry_run and supabase_client is None:
        for p in profiles:
            hist = sqlite_by_profile.get(p.profile_id, [])
            summary["details"].append(
                {
                    "profile_id": p.profile_id,
                    "name": p.profile_name,
                    "recipients": _format_recipients_for_user(p, owner_email),
                    "hubs": sum(len(v) for v in p.locations.values()),
                    "historic_jobs": len(hist),
                }
            )
            summary["jobs_migrated"] += len(hist)
        return summary

    if supabase_client is None:
        supabase_client = SupabaseClient(
            url=os.getenv("SUPABASE_URL", ""),
            service_role_key=os.getenv("SUPABASE_SERVICE_ROLE_KEY", ""),
        )

    matched_users = supabase_client.list_user_profiles(email_filter=owner_email)
    if not matched_users:
        raise RuntimeError(
            f"No user profile found in `jd_user_profiles` for '{owner_email}'. "
            "Sign in once on the web portal first so Supabase creates your auth account & profile."
        )
    user_id = str(matched_users[0]["id"])
    existing_criteria = {
        str(c.get("name") or "").strip().lower(): str(c.get("id") or "")
        for c in supabase_client.list_user_criteria_rows(user_id)
        if c.get("id")
    }

    for p in profiles:
        name_key = p.profile_name.strip().lower()
        hist = sqlite_by_profile.get(p.profile_id, [])
        recipients_str = _format_recipients_for_user(p, owner_email)

        if name_key in existing_criteria:
            criteria_id = existing_criteria[name_key]
            summary["criteria_reused"] += 1
            action = "reused"
        else:
            criteria_payload = {
                "user_id": user_id,
                "name": p.profile_name,
                "active": True,
                "recipient_emails": recipients_str,
                "min_match_score": p.min_match_score,
                "high_relevance_threshold": p.green_threshold,
                "target_roles": p.target_roles,
                "excluded_roles": p.excluded_roles,
                "core_domain_profile": p.core_domain_profile,
                "negative_filters": p.negative_filters,
                "search_keywords": "; ".join(p.search_keywords),
                "comp_format": p.comp_format,
                "locations": _locations_dict_to_jsonb(p.locations),
            }
            if dry_run:
                criteria_id = f"dry-run-{p.profile_id}"
                summary["criteria_created"] += 1
                action = "would_create"
            else:
                created = supabase_client.insert_criteria_row(criteria_payload)
                criteria_id = str(created["id"])
                existing_criteria[name_key] = criteria_id
                summary["criteria_created"] += 1
                action = "created"

        job_rows: list[dict[str, Any]] = []
        for row in hist:
            status = str(row.get("status") or "Active")
            if status not in ("Active", "About to Expire", "Expired"):
                status = "Active"
            first_seen = str(row.get("created_at") or "").strip() or None
            last_checked = str(row.get("last_checked_at") or "").strip() or first_seen
            item: dict[str, Any] = {
                "user_id": user_id,
                "criteria_id": criteria_id,
                "job_key": str(row.get("job_key") or ""),
                "title": str(row.get("title") or ""),
                "organization": str(row.get("organization") or ""),
                "region": str(row.get("region") or ""),
                "city": str(row.get("city") or ""),
                "match_score": max(0, min(100, int(row.get("match_score") or 0))),
                "relevance_tier": flag_to_relevance_tier(str(row.get("flag") or "")),
                "status": status,
                "closing_date": str(row.get("closing_date") or ""),
                "reason": str(row.get("reason") or ""),
                "salary_estimate": str(row.get("salary_inr") or ""),
                "tax_rate": str(row.get("tax_rate") or ""),
                "apply_url": str(row.get("apply_url") or ""),
                "posted_freshness": str(row.get("posted_freshness") or ""),
            }
            if first_seen:
                item["first_seen_at"] = first_seen
            if last_checked:
                item["last_checked_at"] = last_checked
            job_rows.append(item)

        if job_rows and not dry_run:
            supabase_client.upsert_tracked_jobs(job_rows)

        summary["jobs_migrated"] += len(job_rows)
        summary["details"].append(
            {
                "profile_id": p.profile_id,
                "name": p.profile_name,
                "action": action,
                "criteria_id": criteria_id,
                "recipients": recipients_str,
                "historic_jobs": len(job_rows),
            }
        )

    if not dry_run:
        supabase_client.update_user_profile(user_id, {"onboarding_completed": True})

    return summary


def main() -> int:
    if load_dotenv is not None:
        load_dotenv(BASE_DIR / ".env")

    parser = argparse.ArgumentParser(
        description="Migrate local config/*.xlsx criteria and job_agent.db history to Supabase."
    )
    parser.add_argument(
        "--email",
        required=True,
        help="Your Supabase portal login email (User A's email address).",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Preview what would be migrated without writing to Supabase.",
    )
    args = parser.parse_args()

    has_sb_env = bool(os.getenv("SUPABASE_URL", "").strip() and os.getenv("SUPABASE_SERVICE_ROLE_KEY", "").strip())
    client: SupabaseClient | None = None
    if has_sb_env:
        client = SupabaseClient(
            url=os.getenv("SUPABASE_URL", ""),
            service_role_key=os.getenv("SUPABASE_SERVICE_ROLE_KEY", ""),
        )
    elif not args.dry_run:
        print(
            "ERROR: SUPABASE_URL and SUPABASE_SERVICE_ROLE_KEY must be set in .env or environment.",
            file=sys.stderr,
        )
        return 1

    result = migrate(owner_email=args.email, dry_run=args.dry_run, supabase_client=client)
    mode_tag = "DRY RUN (no changes written)" if args.dry_run else "LIVE MIGRATION COMPLETE"
    print(f"\n=== {mode_tag} ===")
    print(f"Target account : {result['owner_email']}")
    print(f"Profiles found : {result['profiles_found']}")
    print(f"Criteria added : {result['criteria_created']} | reused: {result['criteria_reused']}")
    print(f"Historic jobs  : {result['jobs_migrated']}")
    for d in result["details"]:
        print(
            f"  - {d['profile_id']} -> '{d['name']}' | recipients=[{d['recipients']}] | jobs={d['historic_jobs']}"
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
