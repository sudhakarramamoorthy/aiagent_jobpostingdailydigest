#!/usr/bin/env python3
"""Cloud Backend Adapters for Multi-Tenant Job Digest Agent (Phase 2).

Provides zero-extra-dependency HTTP adapters using Python's standard library:
  1. SupabaseClient — PostgREST v1 client using SUPABASE_URL + SUPABASE_SERVICE_ROLE_KEY
     for `jd_user_profiles`, `jd_job_criteria`, and `jd_tracked_jobs`.
  2. send_email_via_resend — Transactional email delivery (HTML + plain text + Excel
     attachment) via Resend REST API (`RESEND_API_KEY`).
"""

from __future__ import annotations

import base64
import json
import logging
import re
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from typing import Any

logger = logging.getLogger("job_digest_agent")

DEFAULT_TIMEOUT_SECONDS = 25
RESEND_API_URL = "https://api.resend.com/emails"

FLAG_TO_RELEVANCE_TIER = {
    "GREEN": "High Relevance",
    "ORANGE": "Medium Relevance",
    "GREY": "Borderline",
    "RED": "Low Relevance",
}

RELEVANCE_TIER_TO_FLAG = {
    "high relevance": "GREEN",
    "medium relevance": "ORANGE",
    "borderline": "GREY",
    "low relevance": "RED",
}


def flag_to_relevance_tier(flag: str) -> str:
    """Convert internal flag code (GREEN/ORANGE/GREY/RED) to Supabase relevance_tier."""
    return FLAG_TO_RELEVANCE_TIER.get(str(flag or "").strip().upper(), "Low Relevance")


def relevance_tier_to_flag(tier: str) -> str:
    """Convert Supabase relevance_tier back to internal flag code."""
    return RELEVANCE_TIER_TO_FLAG.get(str(tier or "").strip().lower(), "RED")


def parse_recipient_list(raw_recipients: str, fallback_email: str = "") -> list[str]:
    """Parse up to 3 deduplicated recipient emails, prioritizing the owner's email."""
    out: list[str] = []
    seen: set[str] = set()

    def _add(addr: str) -> None:
        cleaned = (addr or "").strip()
        if not cleaned or "@" not in cleaned:
            return
        key = cleaned.lower()
        if key not in seen:
            seen.add(key)
            out.append(cleaned)

    for token in re.split(r"[,;\s]+", raw_recipients or ""):
        _add(token)

    if not out and fallback_email:
        _add(fallback_email)
    return out


def parse_locations_json(raw_locations: Any) -> dict[str, list[str]]:
    """Convert Supabase `jd_job_criteria.locations` JSONB array into {region: [cities]}."""
    grouped: dict[str, list[str]] = {}
    if isinstance(raw_locations, str):
        try:
            raw_locations = json.loads(raw_locations)
        except json.JSONDecodeError:
            raw_locations = []

    if not isinstance(raw_locations, list):
        return grouped

    for item in raw_locations:
        if not isinstance(item, dict):
            continue
        if item.get("active") is False:
            continue
        region = str(item.get("region") or item.get("country") or "").strip()
        city = str(item.get("city") or item.get("hub") or "").strip()
        if not (region and city):
            continue
        cities = grouped.setdefault(region, [])
        if city not in cities:
            cities.append(city)
    return grouped


class SupabaseClient:
    """Lightweight Supabase PostgREST client for multi-tenant worker operations."""

    def __init__(
        self,
        url: str,
        service_role_key: str,
        timeout: int = DEFAULT_TIMEOUT_SECONDS,
    ) -> None:
        self.base_url = (url or "").strip().rstrip("/")
        self.service_role_key = (service_role_key or "").strip()
        self.timeout = timeout
        if not self.base_url or not self.service_role_key:
            raise ValueError("SUPABASE_URL and SUPABASE_SERVICE_ROLE_KEY are required.")

    def _request(
        self,
        method: str,
        path: str,
        params: dict[str, str] | None = None,
        payload: Any = None,
        extra_headers: dict[str, str] | None = None,
    ) -> Any:
        url = f"{self.base_url}{path}"
        if params:
            url = f"{url}?{urllib.parse.urlencode(params)}"

        headers = {
            "apikey": self.service_role_key,
            "Accept": "application/json",
            "User-Agent": "JobDigestAgent/2.0",
        }
        # Modern Supabase `sb_secret_...` keys are NOT JWTs and must ONLY be passed
        # in the `apikey` header; legacy `service_role` JWTs (`eyJ...`) also use Bearer.
        if not self.service_role_key.startswith("sb_secret_"):
            headers["Authorization"] = f"Bearer {self.service_role_key}"
        data: bytes | None = None
        if payload is not None:
            headers["Content-Type"] = "application/json"
            data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        if extra_headers:
            headers.update(extra_headers)

        req = urllib.request.Request(url, data=data, headers=headers, method=method.upper())
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                raw = resp.read().decode("utf-8", errors="replace").strip()
                if not raw:
                    return None
                return json.loads(raw)
        except urllib.error.HTTPError as exc:
            err_body = exc.read().decode("utf-8", errors="replace")[:500]
            raise RuntimeError(
                f"Supabase {method.upper()} {path} failed with HTTP {exc.code}: {err_body}"
            ) from exc

    # ------------------------------------------------------------------
    # Profiles & Criteria
    # ------------------------------------------------------------------

    def list_user_profiles(self, email_filter: str = "") -> list[dict[str, Any]]:
        """Fetch user profile rows from `jd_user_profiles`."""
        params: dict[str, str] = {"select": "id,email,full_name,onboarding_completed,max_criteria_limit"}
        if email_filter.strip():
            params["email"] = f"ilike.{email_filter.strip()}"
        rows = self._request("GET", "/rest/v1/jd_user_profiles", params=params)
        return rows if isinstance(rows, list) else []

    def get_master_user_email(self) -> str:
        """Fetch the master user's email dynamically from `jd_user_profiles` (`is_master_user=true`)."""
        try:
            rows = self._request(
                "GET",
                "/rest/v1/jd_user_profiles",
                params={
                    "select": "email",
                    "is_master_user": "eq.true",
                    "limit": "1",
                },
            )
            if isinstance(rows, list) and rows:
                return str(rows[0].get("email") or "").strip()
        except Exception as exc:
            logger.warning("Could not query is_master_user from jd_user_profiles: %s", exc)
        return ""

    def count_total_user_profiles(self) -> int:
        """Return total number of registered user profiles in `jd_user_profiles`."""
        rows = self._request(
            "GET",
            "/rest/v1/jd_user_profiles",
            params={"select": "id", "limit": "5000"},
        )
        return len(rows) if isinstance(rows, list) else 0

    def list_active_criteria_rows(self, user_id_filter: str = "") -> list[dict[str, Any]]:
        """Fetch active criteria rows from `jd_job_criteria`."""
        params: dict[str, str] = {
            "select": (
                "id,user_id,name,active,recipient_emails,min_match_score,"
                "high_relevance_threshold,target_roles,excluded_roles,"
                "core_domain_profile,negative_filters,search_keywords,"
                "comp_format,locations,created_at"
            ),
            "active": "eq.true",
            "order": "created_at.asc",
        }
        if user_id_filter.strip():
            params["user_id"] = f"eq.{user_id_filter.strip()}"
        rows = self._request("GET", "/rest/v1/jd_job_criteria", params=params)
        return rows if isinstance(rows, list) else []

    def list_user_criteria_rows(self, user_id: str) -> list[dict[str, Any]]:
        """Fetch all (active + paused) criteria rows owned by a single user."""
        params = {
            "select": "id,user_id,name,active",
            "user_id": f"eq.{user_id}",
            "order": "created_at.asc",
        }
        rows = self._request("GET", "/rest/v1/jd_job_criteria", params=params)
        return rows if isinstance(rows, list) else []

    def list_all_criteria_summary(self) -> list[dict[str, Any]]:
        """Fetch lightweight `(id, user_id, active)` rows across all users for reminder checks."""
        rows = self._request(
            "GET",
            "/rest/v1/jd_job_criteria",
            params={"select": "id,user_id,active", "limit": "5000"},
        )
        return rows if isinstance(rows, list) else []

    def list_profiles_for_criteria_reminders(self) -> list[dict[str, Any]] | None:
        """Fetch profile reminder-tracking fields; returns None gracefully if columns aren't migrated yet."""
        try:
            rows = self._request(
                "GET",
                "/rest/v1/jd_user_profiles",
                params={
                    "select": (
                        "id,email,full_name,created_at,"
                        "criteria_reminder_count,last_criteria_reminder_at,criteria_reminder_disabled"
                    ),
                    "order": "created_at.asc",
                    "limit": "5000",
                },
            )
            return rows if isinstance(rows, list) else []
        except RuntimeError as exc:
            err_text = str(exc).lower()
            if "http 400" in err_text or "does not exist" in err_text or "42703" in err_text:
                logger.warning(
                    "Criteria reminder columns not yet added to jd_user_profiles in Supabase; "
                    "skipping reminder checks until schema migration is applied. (%s)",
                    exc,
                )
                return None
            raise

    def insert_criteria_row(self, row: dict[str, Any]) -> dict[str, Any]:
        """Insert a single row into `jd_job_criteria` and return the created record."""
        res = self._request(
            "POST",
            "/rest/v1/jd_job_criteria",
            payload=row,
            extra_headers={"Prefer": "return=representation"},
        )
        if isinstance(res, list) and res:
            return res[0]
        if isinstance(res, dict):
            return res
        raise RuntimeError("Supabase insert_criteria_row returned unexpected empty payload.")

    def update_user_profile(self, user_id: str, patch: dict[str, Any]) -> None:
        """Patch fields on a `jd_user_profiles` row."""
        self._request(
            "PATCH",
            "/rest/v1/jd_user_profiles",
            params={"id": f"eq.{user_id}"},
            payload=patch,
            extra_headers={"Prefer": "return=minimal"},
        )

    def ensure_user_profile_by_email(self, email: str) -> dict[str, Any]:
        """Find a user profile by email, checking Supabase Auth Admin API as fallback and creating if needed."""
        cleaned = (email or "").strip().lower()
        existing = self.list_user_profiles(email_filter=cleaned)
        if existing:
            return existing[0]

        # Check auth.users via Supabase Admin API (handles shared projects or pre-login migration)
        auth_user: dict[str, Any] | None = None
        try:
            res = self._request("GET", "/auth/v1/admin/users", params={"page": "1", "per_page": "1000"})
            users = res.get("users", []) if isinstance(res, dict) else (res if isinstance(res, list) else [])
            for u in users:
                if str(u.get("email") or "").strip().lower() == cleaned:
                    auth_user = u
                    break
        except Exception as exc:
            logger.debug("Supabase Auth Admin lookup skipped: %s", exc)

        if auth_user is None:
            created = self._request(
                "POST",
                "/auth/v1/admin/users",
                payload={"email": cleaned, "email_confirm": True},
            )
            auth_user = created.get("user", created) if isinstance(created, dict) else None

        if not auth_user or not auth_user.get("id"):
            raise RuntimeError(
                f"Could not locate or create Supabase auth user for '{email}'. "
                "Please sign in once on the web portal first."
            )

        uid = str(auth_user["id"])
        profile_row = {
            "id": uid,
            "email": cleaned,
            "full_name": str((auth_user.get("user_metadata") or {}).get("full_name") or ""),
            "onboarding_completed": False,
        }
        self._request(
            "POST",
            "/rest/v1/jd_user_profiles",
            params={"on_conflict": "id"},
            payload=profile_row,
            extra_headers={"Prefer": "resolution=ignore-duplicates,return=minimal"},
        )
        return profile_row

    # ------------------------------------------------------------------
    # Tracked Jobs (Deduplication, Insert, Live Expiry Status, Queries)
    # ------------------------------------------------------------------

    def get_seen_job_keys(self, criteria_id: str) -> set[str]:
        """Return all `job_key` values already recorded for a criteria."""
        rows = self._request(
            "GET",
            "/rest/v1/jd_tracked_jobs",
            params={
                "select": "job_key",
                "criteria_id": f"eq.{criteria_id}",
                "limit": "5000",
            },
        )
        if not isinstance(rows, list):
            return set()
        return {str(r.get("job_key") or "") for r in rows if r.get("job_key")}

    def upsert_tracked_jobs(self, rows: list[dict[str, Any]]) -> int:
        """Insert net-new tracked job rows (ignoring duplicates on criteria_id,job_key)."""
        if not rows:
            return 0
        # Batch in chunks of 100 for reliable PostgREST payloads
        inserted = 0
        chunk_size = 100
        for idx in range(0, len(rows), chunk_size):
            batch = rows[idx : idx + chunk_size]
            self._request(
                "POST",
                "/rest/v1/jd_tracked_jobs",
                params={"on_conflict": "criteria_id,job_key"},
                payload=batch,
                extra_headers={"Prefer": "resolution=ignore-duplicates,return=minimal"},
            )
            inserted += len(batch)
        return inserted

    def get_non_expired_qualifying_jobs(
        self,
        criteria_id: str,
        min_match_score: int,
    ) -> list[dict[str, Any]]:
        """Fetch non-expired qualifying jobs for live portal expiry checking."""
        rows = self._request(
            "GET",
            "/rest/v1/jd_tracked_jobs",
            params={
                "select": "id,job_key,apply_url,first_seen_at,closing_date,status",
                "criteria_id": f"eq.{criteria_id}",
                "match_score": f"gt.{int(min_match_score)}",
                "status": "neq.Expired",
                "order": "first_seen_at.desc",
                "limit": "500",
            },
        )
        return rows if isinstance(rows, list) else []

    def update_tracked_job_status(
        self,
        criteria_id: str,
        job_key: str,
        status: str,
        closing_date: str,
        last_checked_at: str,
    ) -> None:
        """Update live expiry status fields on a single `jd_tracked_jobs` row."""
        self._request(
            "PATCH",
            "/rest/v1/jd_tracked_jobs",
            params={
                "criteria_id": f"eq.{criteria_id}",
                "job_key": f"eq.{job_key}",
            },
            payload={
                "status": status,
                "closing_date": closing_date,
                "last_checked_at": last_checked_at,
            },
            extra_headers={"Prefer": "return=minimal"},
        )

    def get_qualifying_jobs(
        self,
        criteria_id: str,
        profile_id: str,
        min_match_score: int,
        include_expired: bool = True,
        lookback_days: int = 0,
    ) -> list[dict[str, Any]]:
        """Query qualifying tracked jobs for a criteria and normalize to agent dict format."""
        params: dict[str, str] = {
            "select": (
                "job_key,title,organization,region,city,match_score,relevance_tier,"
                "status,closing_date,reason,salary_estimate,tax_rate,apply_url,"
                "posted_freshness,first_seen_at,last_checked_at"
            ),
            "criteria_id": f"eq.{criteria_id}",
            "match_score": f"gt.{int(min_match_score)}",
            "order": "match_score.desc,first_seen_at.desc",
            "limit": "1000",
        }
        if not include_expired:
            params["status"] = "neq.Expired"
        if lookback_days > 0:
            cutoff_iso = (datetime.now(timezone.utc) - timedelta(days=lookback_days)).isoformat(timespec="seconds")
            params["first_seen_at"] = f"gte.{cutoff_iso}"

        rows = self._request("GET", "/rest/v1/jd_tracked_jobs", params=params)
        if not isinstance(rows, list):
            return []

        status_rank = {"Active": 0, "About to Expire": 1, "Expired": 2}
        normalized: list[dict[str, Any]] = []
        for r in rows:
            normalized.append(
                {
                    "profile_id": profile_id,
                    "job_key": str(r.get("job_key") or ""),
                    "title": str(r.get("title") or ""),
                    "organization": str(r.get("organization") or ""),
                    "region": str(r.get("region") or ""),
                    "city": str(r.get("city") or ""),
                    "match_score": int(r.get("match_score") or 0),
                    "flag": relevance_tier_to_flag(str(r.get("relevance_tier") or "")),
                    "reason": str(r.get("reason") or ""),
                    "salary_inr": str(r.get("salary_estimate") or ""),
                    "tax_rate": str(r.get("tax_rate") or ""),
                    "apply_url": str(r.get("apply_url") or ""),
                    "posted_freshness": str(r.get("posted_freshness") or ""),
                    "status": str(r.get("status") or "Active"),
                    "closing_date": str(r.get("closing_date") or ""),
                    "last_checked_at": str(r.get("last_checked_at") or ""),
                    "created_at": str(r.get("first_seen_at") or ""),
                }
            )

        normalized.sort(
            key=lambda j: (
                status_rank.get(j["status"], 3),
                -int(j["match_score"]),
                j["organization"].lower(),
            )
        )
        return normalized

    def purge_old_tracked_jobs(
        self,
        retention_days: int = 30,
        dry_run: bool = False,
        now_utc: datetime | None = None,
    ) -> int:
        """Delete tracked jobs in `jd_tracked_jobs` older than `retention_days` days."""
        ref_now = now_utc or datetime.now(timezone.utc)
        cutoff_iso = (ref_now - timedelta(days=int(retention_days))).isoformat(timespec="seconds")

        if dry_run:
            rows = self._request(
                "GET",
                "/rest/v1/jd_tracked_jobs",
                params={
                    "select": "id",
                    "first_seen_at": f"lt.{cutoff_iso}",
                    "limit": "5000",
                },
            )
            return len(rows) if isinstance(rows, list) else 0

        deleted = self._request(
            "DELETE",
            "/rest/v1/jd_tracked_jobs",
            params={
                "select": "id",
                "first_seen_at": f"lt.{cutoff_iso}",
            },
            extra_headers={"Prefer": "return=representation"},
        )
        return len(deleted) if isinstance(deleted, list) else 0


# ---------------------------------------------------------------------------
# Resend Transactional Email Adapter (Free Tier: 3,000 emails / month)
# ---------------------------------------------------------------------------


def send_email_via_resend(
    *,
    api_key: str,
    from_address: str,
    recipients: list[str],
    subject: str,
    html_body: str,
    plain_body: str,
    attachment_filename: str | None = None,
    attachment_bytes: bytes | None = None,
    api_url: str = RESEND_API_URL,
    timeout: int = DEFAULT_TIMEOUT_SECONDS,
) -> dict[str, Any]:
    """Send an HTML + plain-text email (with optional .xlsx attachment) via Resend REST API."""
    resolved_key = (api_key or "").strip()
    if not resolved_key:
        raise ValueError("RESEND_API_KEY must be configured to send email via Resend.")
    if not recipients:
        raise ValueError("At least one recipient email is required for Resend delivery.")

    payload: dict[str, Any] = {
        "from": (from_address or "").strip() or "Job Digest Agent <onboarding@resend.dev>",
        "to": recipients,
        "subject": subject,
        "html": html_body,
        "text": plain_body,
    }
    if attachment_filename and attachment_bytes:
        payload["attachments"] = [
            {
                "filename": attachment_filename,
                "content": base64.b64encode(attachment_bytes).decode("ascii"),
            }
        ]

    data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(
        api_url,
        data=data,
        headers={
            "Authorization": f"Bearer {resolved_key}",
            "Content-Type": "application/json",
            "Accept": "application/json",
            "User-Agent": "JobDigestAgent/2.0",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8", errors="replace").strip()
            return json.loads(raw) if raw else {"ok": True}
    except urllib.error.HTTPError as exc:
        err_body = exc.read().decode("utf-8", errors="replace")[:500]
        raise RuntimeError(f"Resend API failed with HTTP {exc.code}: {err_body}") from exc
