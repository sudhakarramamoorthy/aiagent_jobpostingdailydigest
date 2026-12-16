#!/usr/bin/env python3
"""Daily Executive IT Leadership Job Digest Agent.

Scouts live web job postings from the last 7 days across active target geographies
at zero cost, evaluates and flags them using Gemini (free tier) against an executive
retail & enterprise applications profile, deduplicates via SQLite, and emails a
responsive HTML digest every morning at 7:45 AM IST.
"""

from __future__ import annotations

import csv
import html
import io
import json
import logging
import os
import re
import smtplib
import sqlite3
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from pathlib import Path
from typing import Any

try:
    from dotenv import load_dotenv
except ImportError:  # pragma: no cover - optional when env vars are preloaded
    load_dotenv = None

# ---------------------------------------------------------------------------
# Constants & Configuration
# ---------------------------------------------------------------------------

BASE_DIR = Path(__file__).resolve().parent
LOCAL_LOCATIONS_PATH = BASE_DIR / "locations.csv"
DEFAULT_DB_PATH = BASE_DIR / "job_agent.db"

GEMINI_MODEL = os.getenv("GEMINI_MODEL", "gemini-3.5-flash")
GEMINI_TEMPERATURE = 0.2
HTTP_TIMEOUT_SECONDS = 20
SMTP_HOST = "smtp.gmail.com"
SMTP_PORT = 465
IST = timezone(timedelta(hours=5, minutes=30))
MAX_CANDIDATES_FOR_LLM = 45

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)s | %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
)
logger = logging.getLogger("job_digest_agent")
for _noisy_logger in ("primp", "ddgs", "httpx", "httpcore"):
    logging.getLogger(_noisy_logger).setLevel(logging.WARNING)

# Titles that must be excluded under strict seniority rules
EXCLUDED_SENIORITY_PATTERNS = (
    re.compile(r"\bassociate\s+director\b", re.IGNORECASE),
    re.compile(r"\bassistant\s+director\b", re.IGNORECASE),
    re.compile(r"\bteam\s+lead\b", re.IGNORECASE),
    re.compile(r"\bproject\s+manager\b", re.IGNORECASE),
    re.compile(r"\bprogram\s+manager\b", re.IGNORECASE),
)
MANAGER_ONLY_PATTERN = re.compile(r"\bmanager\b", re.IGNORECASE)
QUALIFYING_EXECUTIVE_PATTERN = re.compile(
    r"\b(senior\s+director|director|head\s+of|group\s+cio|chief\s+information\s+officer|cio|vp|vice\s+president)\b",
    re.IGNORECASE,
)

# Priority keywords to rank raw search results before LLM evaluation
SENIOR_TITLE_HINT_PATTERN = re.compile(
    r"\b(cio|chief\s+information|head\s+of\s+it|head\s+of\s+enterprise|head\s+of\s+technology|"
    r"head\s+of\s+retail|director\s+of\s+it|it\s+director|senior\s+director|director|"
    r"group\s+cio|head,\s*|head\s+it|vp\s+it|vp\s+technology|enterprise\s+applications|"
    r"retail\s+technology|omnichannel|erp)\b",
    re.IGNORECASE,
)

# LinkedIn public search location normalization
LINKEDIN_REGION_HINTS = {
    "uae": "United Arab Emirates",
    "saudi arabia": "Saudi Arabia",
    "qatar": "Qatar",
    "switzerland": "Switzerland",
    "luxembourg": "Luxembourg",
    "austria": "Austria",
    "india": "India",
}

# Trusted job portal domains for secondary web search filtering
TRUSTED_JOB_DOMAINS = (
    "linkedin.com/jobs/view",
    "indeed.",
    "naukri.com/job-listings",
    "naukrigulf.com",
    "bayt.com",
    "michaelpage.",
    "robertwalters.",
    "jobs.ch/en/vacancies/detail",
    "jobs.ch/de/stellenangebote/detail",
    "jobs.lu/",
    "careers.",
    "myworkdayjobs.com",
    "greenhouse.io",
    "lever.co",
    "smartrecruiters.com",
)


# ---------------------------------------------------------------------------
# Dynamic Location Loader
# ---------------------------------------------------------------------------


def _parse_locations_csv(csv_text: str) -> dict[str, list[str]]:
    """Parse locations CSV text and return active Country/Region -> [City/Hub] map."""
    reader = csv.DictReader(io.StringIO(csv_text.lstrip("\ufeff")))
    if not reader.fieldnames:
        raise ValueError("Locations CSV has no header row.")

    header_map = {name.strip().lower(): name for name in reader.fieldnames if name}
    region_col = header_map.get("country / region") or header_map.get("country/region") or header_map.get("region")
    city_col = header_map.get("city / hub") or header_map.get("city/hub") or header_map.get("city")
    active_col = header_map.get("active")

    if not (region_col and city_col and active_col):
        raise ValueError(
            "Locations CSV must contain columns: 'Country / Region', 'City / Hub', 'Active'. "
            f"Found: {reader.fieldnames}"
        )

    grouped: dict[str, list[str]] = {}
    for row in reader:
        active_val = (row.get(active_col) or "").strip().upper()
        if active_val != "YES":
            continue

        region = (row.get(region_col) or "").strip()
        city = (row.get(city_col) or "").strip()
        if not region or not city:
            continue

        cities = grouped.setdefault(region, [])
        if city not in cities:
            cities.append(city)

    return grouped


def format_locations_for_prompt(active_locations: dict[str, list[str]]) -> str:
    """Format grouped active locations into a clear bullet list for the LLM prompt."""
    lines = [
        f"- {region}: {', '.join(cities)}"
        for region, cities in active_locations.items()
    ]
    return "\n".join(lines)


def format_locations_inline(active_locations: dict[str, list[str]]) -> str:
    """Format grouped active locations into a concise inline summary for email footer."""
    parts = [
        f"{region} ({', '.join(cities)})"
        for region, cities in active_locations.items()
    ]
    return " | ".join(parts)


def _normalize_remote_csv_url(url: str) -> str:
    """Convert Google Drive / Google Sheets viewer links into direct raw CSV download URLs."""
    # Google Drive file viewer link: https://drive.google.com/file/d/<FILE_ID>/view...
    drive_match = re.search(r"drive\.google\.com/file/d/([a-zA-Z0-9_-]+)", url)
    if drive_match:
        return f"https://drive.google.com/uc?export=download&id={drive_match.group(1)}"

    # Google Sheets edit/view link: https://docs.google.com/spreadsheets/d/<SHEET_ID>/edit...
    sheet_match = re.search(r"docs\.google\.com/spreadsheets/d/([a-zA-Z0-9_-]+)", url)
    if sheet_match and "export?format=csv" not in url and "output=csv" not in url:
        gid_match = re.search(r"[#?&]gid=(\d+)", url)
        gid_param = f"&gid={gid_match.group(1)}" if gid_match else ""
        return f"https://docs.google.com/spreadsheets/d/{sheet_match.group(1)}/export?format=csv{gid_param}"

    return url


def load_active_locations(
    sheet_url: str | None = None,
    local_csv_path: Path = LOCAL_LOCATIONS_PATH,
) -> dict[str, list[str]]:
    """Fetch active locations from Google Sheets/Drive CSV URL, falling back to local locations.csv."""
    url = (sheet_url if sheet_url is not None else os.getenv("LOCATIONS_SHEET_URL", "")).strip()

    if url and url.lower().startswith(("http://", "https://")):
        resolved_url = _normalize_remote_csv_url(url)
        try:
            logger.info("Fetching target locations from LOCATIONS_SHEET_URL...")
            req = urllib.request.Request(
                resolved_url,
                headers={"User-Agent": "ExecutiveJobDigestAgent/1.0"},
            )
            with urllib.request.urlopen(req, timeout=HTTP_TIMEOUT_SECONDS) as resp:
                status = getattr(resp, "status", 200)
                if status != 200:
                    raise ValueError(f"Unexpected HTTP status {status}")
                raw_bytes = resp.read()
            csv_text = raw_bytes.decode("utf-8-sig")
            locations = _parse_locations_csv(csv_text)
            if locations:
                total_hubs = sum(len(v) for v in locations.values())
                logger.info(
                    "Loaded %d active hubs across %d regions from Google Sheet.",
                    total_hubs,
                    len(locations),
                )
                return locations
            logger.warning("Remote locations sheet returned 0 active rows; falling back to local CSV.")
        except (urllib.error.URLError, TimeoutError, ValueError, UnicodeDecodeError) as exc:
            logger.warning("Could not load LOCATIONS_SHEET_URL (%s); falling back to %s.", exc, local_csv_path.name)
    elif url:
        logger.warning("Ignoring invalid LOCATIONS_SHEET_URL '%s'; falling back to %s.", url, local_csv_path.name)

    if not local_csv_path.exists():
        raise FileNotFoundError(f"Fallback locations file not found: {local_csv_path}")

    csv_text = local_csv_path.read_text(encoding="utf-8-sig")
    locations = _parse_locations_csv(csv_text)
    if not locations:
        raise ValueError(f"No active (Active=YES) locations found in {local_csv_path}")

    total_hubs = sum(len(v) for v in locations.values())
    logger.info(
        "Loaded %d active hubs across %d regions from %s.",
        total_hubs,
        len(locations),
        local_csv_path.name,
    )
    return locations


# ---------------------------------------------------------------------------
# SQLite Deduplication Memory
# ---------------------------------------------------------------------------


def init_db(db_path: Path = DEFAULT_DB_PATH) -> sqlite3.Connection:
    """Initialize SQLite database and create the seen_jobs table if needed."""
    conn = sqlite3.connect(str(db_path))
    conn.row_factory = sqlite3.Row
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS seen_jobs (
            job_key TEXT PRIMARY KEY,
            title TEXT NOT NULL,
            organization TEXT NOT NULL,
            region TEXT NOT NULL,
            city TEXT NOT NULL,
            match_score INTEGER NOT NULL,
            flag TEXT NOT NULL,
            reason TEXT NOT NULL,
            salary_inr TEXT NOT NULL,
            tax_rate TEXT NOT NULL,
            apply_url TEXT NOT NULL,
            created_at TEXT NOT NULL
        )
        """
    )
    conn.commit()
    return conn


def get_seen_job_keys(db_path: Path = DEFAULT_DB_PATH) -> set[str]:
    """Return the set of already-seen job keys from SQLite."""
    if not db_path.exists():
        return set()
    conn = init_db(db_path)
    try:
        return {row[0] for row in conn.execute("SELECT job_key FROM seen_jobs").fetchall()}
    finally:
        conn.close()


def get_consolidated_relevant_jobs(
    db_path: Path = DEFAULT_DB_PATH,
    lookback_days: int | None = None,
) -> list[dict[str, Any]]:
    """Return all relevant (>80%) open roles stored in SQLite for consolidated fallback digests."""
    if not db_path.exists():
        return []

    if lookback_days is None:
        try:
            lookback_days = int(os.getenv("CONSOLIDATED_LOOKBACK_DAYS", "14"))
        except ValueError:
            lookback_days = 14

    conn = init_db(db_path)
    try:
        if lookback_days > 0:
            cutoff_iso = (datetime.now(timezone.utc) - timedelta(days=lookback_days)).isoformat(timespec="seconds")
            rows = conn.execute(
                """
                SELECT job_key, title, organization, region, city,
                       match_score, flag, reason, salary_inr, tax_rate,
                       apply_url, created_at
                FROM seen_jobs
                WHERE match_score > 80 AND created_at >= ?
                ORDER BY match_score DESC, created_at DESC, organization ASC
                """,
                (cutoff_iso,),
            ).fetchall()
        else:
            rows = conn.execute(
                """
                SELECT job_key, title, organization, region, city,
                       match_score, flag, reason, salary_inr, tax_rate,
                       apply_url, created_at
                FROM seen_jobs
                WHERE match_score > 80
                ORDER BY match_score DESC, created_at DESC, organization ASC
                """
            ).fetchall()
    finally:
        conn.close()

    results: list[dict[str, Any]] = []
    for row in rows:
        created_raw = str(row["created_at"] or "")
        try:
            dt = datetime.fromisoformat(created_raw).astimezone(IST)
            freshness_label = f"First seen {dt.strftime('%d %b %Y')}"
        except ValueError:
            freshness_label = "Previously scouted"

        results.append(
            {
                "job_key": row["job_key"],
                "title": row["title"],
                "organization": row["organization"],
                "region": row["region"],
                "city": row["city"],
                "match_score": int(row["match_score"]),
                "flag": row["flag"],
                "reason": row["reason"],
                "salary_inr": row["salary_inr"],
                "tax_rate": row["tax_rate"],
                "apply_url": row["apply_url"],
                "created_at": created_raw,
                "posted_freshness": freshness_label,
            }
        )
    return results


def _normalize_key_part(value: str) -> str:
    """Normalize text for deterministic deduplication keys."""
    cleaned = re.sub(r"[^a-z0-9]+", " ", (value or "").lower()).strip()
    return re.sub(r"\s+", " ", cleaned)


def build_job_key(organization: str, title: str, city: str) -> str:
    """Build normalized deduplication key from organization + title + city."""
    return "|".join(
        [
            _normalize_key_part(organization),
            _normalize_key_part(title),
            _normalize_key_part(city),
        ]
    )


def determine_flag(match_score: int) -> str:
    """Deterministically assign 4-tier flag from integer match_score (0-100)."""
    if match_score > 85:
        return "GREEN"
    if match_score > 80:
        return "ORANGE"
    if match_score >= 40:
        return "GREY"
    return "RED"


def filter_delta_and_persist(
    jobs: list[dict[str, Any]],
    db_path: Path = DEFAULT_DB_PATH,
    conn: sqlite3.Connection | None = None,
) -> tuple[list[dict[str, Any]], dict[str, int]]:
    """Deduplicate jobs against SQLite, persist all net-new roles, and return >80% delta."""
    owns_conn = conn is None
    if conn is None:
        conn = init_db(db_path)

    stats = {
        "total_scouted": len(jobs),
        "duplicates_skipped": 0,
        "new_green": 0,
        "new_orange": 0,
        "new_grey": 0,
        "new_red": 0,
    }
    email_candidates: list[dict[str, Any]] = []

    try:
        cursor = conn.cursor()
        existing_keys = {
            row[0] for row in cursor.execute("SELECT job_key FROM seen_jobs").fetchall()
        }
        batch_seen_keys: set[str] = set()
        now_utc = datetime.now(timezone.utc).isoformat(timespec="seconds")

        rows_to_insert: list[tuple[Any, ...]] = []
        for job in jobs:
            job_key = build_job_key(job["organization"], job["title"], job["city"])
            if not job_key.replace("|", "") or job_key in existing_keys or job_key in batch_seen_keys:
                stats["duplicates_skipped"] += 1
                continue

            batch_seen_keys.add(job_key)
            score = int(job["match_score"])
            flag = determine_flag(score)
            job["job_key"] = job_key
            job["flag"] = flag
            job["created_at"] = now_utc

            rows_to_insert.append(
                (
                    job_key,
                    job["title"],
                    job["organization"],
                    job["region"],
                    job["city"],
                    score,
                    flag,
                    job["reason"],
                    job["salary_inr"],
                    job["tax_rate"],
                    job["apply_url"],
                    now_utc,
                )
            )

            stats[f"new_{flag.lower()}"] += 1
            if score > 80:
                email_candidates.append(job)

        if rows_to_insert:
            cursor.executemany(
                """
                INSERT OR IGNORE INTO seen_jobs (
                    job_key, title, organization, region, city,
                    match_score, flag, reason, salary_inr, tax_rate,
                    apply_url, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                rows_to_insert,
            )
            conn.commit()
    finally:
        if owns_conn:
            conn.close()

    email_candidates.sort(
        key=lambda item: (-int(item["match_score"]), item["organization"].lower(), item["title"].lower())
    )
    return email_candidates, stats


# ---------------------------------------------------------------------------
# Zero-Cost Live Web Job Collector (LinkedIn Public Search + Multi-Portal DDGS)
# ---------------------------------------------------------------------------


def _parse_linkedin_search_html(body: str, region: str, hub: str) -> list[dict[str, str]]:
    """Extract structured job cards from LinkedIn public guest search HTML."""
    card_blocks = re.split(r"<li[^>]*>", body)[1:]
    parsed: list[dict[str, str]] = []

    for block in card_blocks:
        title_m = re.search(r'base-search-card__title[^>]*>\s*([^<]+?)\s*<', block, re.S)
        org_m = re.search(r'base-search-card__subtitle[^>]*>(.*?)</h4>', block, re.S)
        url_m = re.search(r'base-card__full-link[^>]*href="([^"]+)"', block)
        loc_m = re.search(r'job-search-card__location[^>]*>\s*([^<]+?)\s*<', block, re.S)
        time_m = re.search(r'<time[^>]*datetime="([^"]+)"[^>]*>\s*([^<]*?)\s*</time>', block, re.S)

        if not (title_m and url_m):
            continue

        title = html.unescape(re.sub(r"\s+", " ", title_m.group(1)).strip())
        org_raw = re.sub(r"<[^>]+>", " ", org_m.group(1)) if org_m else ""
        organization = html.unescape(re.sub(r"\s+", " ", org_raw).strip()) or "Confidential / Executive Search"
        apply_url = html.unescape(url_m.group(1)).split("?")[0].strip()
        location_text = html.unescape(re.sub(r"\s+", " ", loc_m.group(1)).strip()) if loc_m else hub

        if time_m:
            posted_rel = re.sub(r"\s+", " ", time_m.group(2)).strip()
            posted_iso = time_m.group(1).strip()
            freshness = f"{posted_rel} ({posted_iso}) · LinkedIn" if posted_rel else f"{posted_iso} · LinkedIn"
        else:
            freshness = "Last 7 days · LinkedIn"

        if title and apply_url.startswith("http"):
            parsed.append(
                {
                    "title": title,
                    "organization": organization,
                    "region": region,
                    "city": hub,
                    "location_detail": location_text,
                    "posted_freshness": freshness,
                    "apply_url": apply_url,
                    "snippet": f"{title} at {organization} ({location_text})",
                    "source": "LinkedIn",
                }
            )
    return parsed


def _fetch_linkedin_hub_jobs(region: str, hub: str) -> list[dict[str, str]]:
    """Fetch last-7-days executive IT leadership postings for a target hub from LinkedIn public search."""
    is_remote = region.strip().lower() == "remote"
    primary_city = hub.split("/")[0].strip()
    country_hint = LINKEDIN_REGION_HINTS.get(region.strip().lower(), region.strip())
    location_param = "Worldwide" if is_remote else f"{primary_city}, {country_hint}"

    keyword_queries = [
        "Director of IT Retail OR Enterprise Applications OR ERP",
        "Head of IT OR Chief Information Officer",
    ]
    if is_remote:
        keyword_queries = [
            "Director of IT Retail ERP Remote",
            "Head of IT OR CIO Enterprise Applications Remote",
        ]

    collected: list[dict[str, str]] = []
    headers = {
        "User-Agent": (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
            "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
        ),
        "Accept-Language": "en-US,en;q=0.9",
    }

    for keywords in keyword_queries:
        query_params: dict[str, Any] = {
            "keywords": keywords,
            "location": location_param,
            "f_TPR": "r604800",  # Strictly posted within the last 7 days
            "start": 0,
        }
        if is_remote:
            query_params["f_WT"] = "2"  # LinkedIn Remote filter

        url = f"https://www.linkedin.com/jobs-guest/jobs/api/seeMoreJobPostings/search?{urllib.parse.urlencode(query_params)}"
        req = urllib.request.Request(url, headers=headers)
        try:
            with urllib.request.urlopen(req, timeout=12) as resp:
                body = resp.read().decode("utf-8", errors="ignore")
            collected.extend(_parse_linkedin_search_html(body, region=region, hub=hub))
        except Exception as exc:
            logger.debug("LinkedIn public query skipped for %s (%s): %s", hub, keywords, exc)
        time.sleep(0.35)

    return collected


def _fetch_secondary_portal_jobs(active_locations: dict[str, list[str]]) -> list[dict[str, str]]:
    """Optionally supplement LinkedIn results with DDGS web search across secondary portals."""
    try:
        from ddgs import DDGS
    except ImportError:
        return []

    queries: list[tuple[str, str, str]] = []
    for region, hubs in active_locations.items():
        if region.strip().lower() == "remote":
            continue
        hub_clause = " OR ".join(f'"{h.split("/")[0].strip()}"' for h in hubs[:3])
        if region.lower() in ("uae", "saudi arabia", "qatar"):
            portal_clause = "(site:naukrigulf.com OR site:bayt.com OR site:michaelpage.ae OR site:robertwalters.ae)"
        elif region.lower() == "india":
            portal_clause = "(site:naukri.com OR site:indeed.co.in OR site:michaelpage.co.in OR site:robertwalters.co.in)"
        elif region.lower() in ("switzerland", "luxembourg", "austria"):
            portal_clause = "(site:jobs.ch OR site:jobs.lu OR site:michaelpage.ch OR site:robertwalters.ch)"
        else:
            portal_clause = "(site:indeed.com OR site:michaelpage.com OR site:robertwalters.com)"

        q = f'("Director of IT" OR "Head of IT" OR "CIO") (Retail OR ERP OR "Enterprise Applications") ({hub_clause}) {portal_clause}'
        queries.append((region, hubs[0], q))

    results_out: list[dict[str, str]] = []
    try:
        with DDGS() as ddgs:
            for region, default_hub, query in queries:
                try:
                    hits = ddgs.text(query, timelimit="w", max_results=5)
                except Exception as exc:
                    logger.debug("DDGS secondary query skipped for %s: %s", region, exc)
                    continue
                for hit in hits:
                    href = (hit.get("href") or "").strip()
                    title = (hit.get("title") or "").strip()
                    snippet = (hit.get("body") or "").strip()
                    if not href.startswith(("http://", "https://")):
                        continue
                    lower_href = href.lower()
                    if not any(domain in lower_href for domain in TRUSTED_JOB_DOMAINS):
                        continue
                    # Skip generic search index pages that aren't specific postings
                    if "/vacancies/?" in lower_href or "-jobs-in-" in lower_href:
                        continue
                    results_out.append(
                        {
                            "title": title,
                            "organization": "",
                            "region": region,
                            "city": default_hub,
                            "location_detail": f"{default_hub}, {region}",
                            "posted_freshness": "Last 7 days · Web Portal",
                            "apply_url": href,
                            "snippet": snippet[:350],
                            "source": "Web Portal",
                        }
                    )
    except Exception as exc:
        logger.debug("Secondary DDGS scout skipped: %s", exc)

    return results_out


def collect_live_web_postings(
    active_locations: dict[str, list[str]],
    seen_keys: set[str] | None = None,
) -> list[dict[str, str]]:
    """Collect, deduplicate, and prioritize real last-7-days postings across active geographies."""
    seen_keys = seen_keys or set()
    raw_postings: list[dict[str, str]] = []

    for region, hubs in active_locations.items():
        for hub in hubs:
            hub_hits = _fetch_linkedin_hub_jobs(region, hub)
            raw_postings.extend(hub_hits)

    secondary_hits = _fetch_secondary_portal_jobs(active_locations)
    raw_postings.extend(secondary_hits)

    # Deduplicate by URL and normalized (organization, title, city) key; skip already-seen DB keys
    unique_postings: list[dict[str, str]] = []
    seen_urls: set[str] = set()
    seen_batch_keys: set[str] = set()

    for item in raw_postings:
        url_norm = item["apply_url"].split("?")[0].rstrip("/").lower()
        key = build_job_key(item.get("organization", ""), item.get("title", ""), item.get("city", ""))
        if url_norm in seen_urls or (key.replace("|", "") and (key in seen_batch_keys or key in seen_keys)):
            continue
        seen_urls.add(url_norm)
        if key.replace("|", ""):
            seen_batch_keys.add(key)
        unique_postings.append(item)

    # Prioritize titles that look like Director / Head of IT / CIO / Enterprise Apps
    def _priority_rank(entry: dict[str, str]) -> tuple[int, int]:
        title = entry.get("title", "")
        is_excluded = any(p.search(title) for p in EXCLUDED_SENIORITY_PATTERNS)
        has_senior = bool(SENIOR_TITLE_HINT_PATTERN.search(title))
        return (0 if (has_senior and not is_excluded) else 1, 0 if entry.get("source") == "LinkedIn" else 1)

    unique_postings.sort(key=_priority_rank)
    capped = unique_postings[:MAX_CANDIDATES_FOR_LLM]
    logger.info(
        "Collected %d raw postings (%d unique unseen); sending top %d to Gemini for evaluation.",
        len(raw_postings),
        len(unique_postings),
        len(capped),
    )
    return capped


# ---------------------------------------------------------------------------
# Gemini Prompt Builder, Response Validation & Flagging
# ---------------------------------------------------------------------------


def build_scouting_prompt(
    active_locations: dict[str, list[str]] | str,
    live_postings: list[dict[str, str]] | None = None,
) -> str:
    """Build the structured prompt encoding candidate pedigree, filters, and 4-tier rubric."""
    if isinstance(active_locations, dict):
        locations_block = format_locations_for_prompt(active_locations)
    else:
        locations_block = str(active_locations).strip()

    today_ist = datetime.now(IST).strftime("%Y-%m-%d")

    if live_postings is not None:
        postings_json = json.dumps(live_postings, ensure_ascii=False, indent=2)
        source_section = f"""You are an executive retained-search analyst evaluating REAL, LIVE job postings collected today ({today_ist}) from the last 7 days.

## LIVE COLLECTED JOB POSTINGS TO EVALUATE
Evaluate ONLY the real postings listed below. Do NOT invent, fabricate, or alter URLs. Preserve the exact `apply_url` and `posted_freshness` from each input posting. Skip non-job pages if any appear, and evaluate up to 25 of the most relevant/notable postings (including clear GREEN/ORANGE matches as well as GREY/RED examples so they can be logged to prevent re-evaluation).

```json
{postings_json}
```"""
    else:
        source_section = f"""You are an executive retained-search analyst scouting live, real job postings published within the LAST 7 DAYS (relative to today: {today_ist}) using Google Search.

## SEARCH SOURCES & FRESHNESS
Search live job postings posted within the last 7 days across:
LinkedIn, Indeed, Naukri, Naukrigulf, Bayt, Michael Page, Robert Walters, Jobs.ch, Jobs.lu, and corporate career portals.
Do NOT invent, hallucinate, or fabricate job postings or URLs. Only include real postings verified via Google Search results."""

    return f"""{source_section}

## ACTIVE TARGET LOCATIONS (ONLY mark roles as GREEN/ORANGE if located in these regions/cities or eligible Remote):
{locations_block}

## CANDIDATE PROFILE & STRICT FILTERING RULES
1. **Target Seniority (STRICT):**
   - ONLY **Director, Senior Director, Head of IT, Group CIO, or Chief Information Officer (CIO)** roles qualify as relevant (GREEN/ORANGE).
   - EXPLICITLY EXCLUDE Manager, Associate Director, Assistant Director, Team Lead, and Project/Program Manager roles (score them < 40 as RED).
2. **Core Domain Pedigree:**
   - Enterprise Applications & Retail Technology leadership building on US big-box enterprise retail experience (JCPenney pedigree).
   - Core strengths: **Store POS, EFT payment gateways, Omnichannel Order Management Systems (OMS), Unified Commerce / BOPIS, ERP (SAP Retail / S/4HANA, Microsoft Dynamics 365, Oracle), CRM, Pricing/Promotions, Supply Chain applications, and Third-Party Vendor/SLA Governance**.
3. **Negative Domain Filters (Score < 40 RED):**
   - Roles that are purely hands-on network, server, endpoint/EUC (Intune/SCCM/VDI), or L1/L2 Service Desk infrastructure operations without enterprise application ownership.
   - Roles requiring mandatory local European or Arabic language fluency (German, French, Arabic — e.g., German-titled roles like "Leiter IT" / "(m/w/d)" where German fluency is mandatory).

## AUTOMATED 4-TIER SCORING RUBRIC (0 to 100)
Assign an integer `match_score` (0–100) and deterministic `flag`:
- **GREEN (`match_score` 86–100):** High-conviction match — Retail, Omnichannel, POS/OMS, or Retail ERP leadership at Director / Senior Director / Head of IT / Group CIO / CIO level in an active target location.
- **ORANGE (`match_score` 81–85):** Strong match — Enterprise Applications, Digital Transformation, or Regional Head of IT role at Director+ level in an active target location.
- **GREY (`match_score` 40–80):** Borderline scope, adjacent industry, or partial fit (suppressed from email).
- **RED (`match_score` 0–39):** Irrelevant — hands-on infrastructure/EUC heavy, Manager/Associate Director seniority, or mandatory non-English language requirement.

## ENRICHMENT REQUIREMENTS PER JOB
For every evaluated job, provide:
1. `title`: Exact Job Title
2. `organization`: Hiring Organization or Executive Search Firm
3. `region`: Country or Region (matching active target regions)
4. `city`: City or Hub
5. `posted_freshness`: Posting freshness and source portal (e.g., "2 days ago · LinkedIn")
6. `salary_inr`: Indicative Monthly Gross Compensation in **INR Lakhs** (e.g., "₹10.0 L – ₹14.2 L/mo"), using realistic executive market benchmarks for that city & seniority converted to INR Lakhs/month
7. `tax_rate`: Effective Local Personal Income Tax Rate for that jurisdiction (e.g., "0%", "~28%–33%", "~35%–42%")
8. `match_score`: Integer 0–100
9. `flag`: One of "GREEN", "ORANGE", "GREY", "RED"
10. `reason`: Concise 1–2 sentence domain-fit explanation referencing specific alignment or gaps
11. `apply_url`: Exact direct application URL (`https://...`) from the live posting

## OUTPUT FORMAT (STRICT JSON ONLY)
Return ONLY a valid JSON array of objects (no markdown code fences, no commentary before or after). Return `[]` if no valid postings exist.
Example schema:
[
  {{
    "title": "Director of Retail Technology & Omnichannel Applications",
    "organization": "Example Retail Group",
    "region": "UAE",
    "city": "Dubai",
    "posted_freshness": "3 days ago · LinkedIn",
    "salary_inr": "₹11.5 L – ₹15.0 L/mo",
    "tax_rate": "0%",
    "match_score": 92,
    "flag": "GREEN",
    "reason": "Direct ownership of Store POS, OMS, and SAP Retail ERP across GCC stores aligns directly with big-box enterprise retail leadership.",
    "apply_url": "https://www.linkedin.com/jobs/view/1234567890"
  }}
]
"""


def _extract_json_array(raw_text: str) -> list[dict[str, Any]]:
    """Extract and parse a JSON array from LLM output, stripping any markdown wrappers."""
    text = (raw_text or "").strip()
    if not text:
        return []

    fence_match = re.search(r"```(?:json)?\s*([\s\S]*?)```", text, re.IGNORECASE)
    if fence_match:
        text = fence_match.group(1).strip()

    try:
        parsed = json.loads(text)
    except json.JSONDecodeError:
        start = text.find("[")
        end = text.rfind("]")
        if start == -1 or end == -1 or end <= start:
            raise ValueError(f"Could not locate JSON array in Gemini response: {text[:300]}")
        parsed = json.loads(text[start : end + 1])

    if isinstance(parsed, dict) and isinstance(parsed.get("jobs"), list):
        parsed = parsed["jobs"]

    if not isinstance(parsed, list):
        raise ValueError(f"Expected JSON list of jobs, received {type(parsed).__name__}")

    return [item for item in parsed if isinstance(item, dict)]


def _validate_and_normalize_job(raw: dict[str, Any]) -> dict[str, Any] | None:
    """Validate required fields, enforce deterministic scoring/flagging & seniority guardrails."""
    title = str(raw.get("title") or "").strip()
    organization = str(raw.get("organization") or "").strip()
    region = str(raw.get("region") or "").strip()
    city = str(raw.get("city") or "").strip()

    if not title or not organization or not city:
        return None

    if not region:
        region = "Global"

    try:
        score = int(round(float(raw.get("match_score", 0))))
    except (TypeError, ValueError):
        score = 0
    score = max(0, min(100, score))

    reason = str(raw.get("reason") or "Evaluated against executive retail & enterprise applications profile.").strip()

    # Deterministic seniority guardrail: demote excluded seniority titles to RED (<40)
    is_excluded_title = any(pat.search(title) for pat in EXCLUDED_SENIORITY_PATTERNS)
    if not is_excluded_title and MANAGER_ONLY_PATTERN.search(title) and not QUALIFYING_EXECUTIVE_PATTERN.search(title):
        is_excluded_title = True

    if is_excluded_title and score >= 40:
        score = 35
        reason = f"Excluded seniority level ({title}). {reason}"

    flag = determine_flag(score)
    salary_inr = str(raw.get("salary_inr") or "Market Executive Benchmark").strip()
    tax_rate = str(raw.get("tax_rate") or "Varies by jurisdiction").strip()
    posted_freshness = str(raw.get("posted_freshness") or "Posted within last 7 days").strip()
    apply_url = str(raw.get("apply_url") or "Portal reference unavailable").strip()

    return {
        "title": title,
        "organization": organization,
        "region": region,
        "city": city,
        "posted_freshness": posted_freshness,
        "salary_inr": salary_inr,
        "tax_rate": tax_rate,
        "match_score": score,
        "flag": flag,
        "reason": reason,
        "apply_url": apply_url,
    }


def scout_and_flag_jobs(
    active_locations: dict[str, list[str]] | str,
    api_key: str | None = None,
    max_retries: int = 3,
    seen_keys: set[str] | None = None,
) -> list[dict[str, Any]]:
    """Scout live last-7-days jobs and evaluate/flag them with Gemini.

    By default (zero-cost mode), collects real live web postings via LinkedIn public
    job search + DDGS multi-portal search and sends them to free-tier Gemini with
    strict JSON output. Set USE_GEMINI_GROUNDING=true to use native Gemini Google
    Search grounding (requires a Tier 1 / billed Gemini API key).
    """
    from google import genai
    from google.genai import types

    resolved_key = (api_key or os.getenv("GEMINI_API_KEY", "")).strip()
    if not resolved_key:
        raise ValueError("GEMINI_API_KEY is not set. Configure it in .env or GitHub Secrets.")

    use_native_grounding = os.getenv("USE_GEMINI_GROUNDING", "false").strip().lower() in ("1", "true", "yes")
    model_name = (os.getenv("GEMINI_MODEL") or GEMINI_MODEL).strip()

    live_postings: list[dict[str, str]] | None = None
    if not use_native_grounding:
        if isinstance(active_locations, dict):
            live_postings = collect_live_web_postings(active_locations, seen_keys=seen_keys)
            if not live_postings:
                logger.info("No new unseen live postings found across active hubs today.")
                return []
        else:
            live_postings = []

    client = genai.Client(api_key=resolved_key)
    prompt = build_scouting_prompt(active_locations, live_postings=live_postings)

    if use_native_grounding:
        config = types.GenerateContentConfig(
            tools=[types.Tool(google_search=types.GoogleSearch())],
            temperature=GEMINI_TEMPERATURE,
        )
        mode_label = "native Google Search grounding"
    else:
        config = types.GenerateContentConfig(
            temperature=GEMINI_TEMPERATURE,
            response_mime_type="application/json",
        )
        mode_label = f"zero-cost live web search ({len(live_postings or [])} postings)"

    last_error: Exception | None = None
    for attempt in range(1, max_retries + 1):
        try:
            logger.info(
                "Querying %s using %s (attempt %d/%d)...",
                model_name,
                mode_label,
                attempt,
                max_retries,
            )
            response = client.models.generate_content(
                model=model_name,
                contents=prompt,
                config=config,
            )
            raw_text = response.text or ""
            raw_jobs = _extract_json_array(raw_text)
            validated: list[dict[str, Any]] = []
            for item in raw_jobs:
                normalized = _validate_and_normalize_job(item)
                if normalized:
                    validated.append(normalized)

            logger.info(
                "Gemini returned %d evaluated postings; %d passed schema validation.",
                len(raw_jobs),
                len(validated),
            )
            return validated
        except Exception as exc:
            last_error = exc
            logger.warning("Attempt %d/%d failed: %s", attempt, max_retries, exc)
            if attempt < max_retries:
                sleep_seconds = 2**attempt
                logger.info("Retrying in %ds...", sleep_seconds)
                time.sleep(sleep_seconds)

    raise RuntimeError(f"Gemini scouting failed after {max_retries} attempts: {last_error}") from last_error


# ---------------------------------------------------------------------------
# Responsive HTML Executive Newsletter Builder & Gmail SMTP Sender
# ---------------------------------------------------------------------------


def _is_http_url(value: str) -> bool:
    """Return True if value is a safe http/https URL."""
    return bool(re.match(r"^https?://\S+$", (value or "").strip(), re.IGNORECASE))


def _render_job_card(job: dict[str, Any], accent_hex: str, badge_bg: str, badge_fg: str) -> str:
    """Render a single mobile-responsive HTML card for an executive role."""
    title = html.escape(str(job.get("title", "")))
    organization = html.escape(str(job.get("organization", "")))
    region = html.escape(str(job.get("region", "")))
    city = html.escape(str(job.get("city", "")))
    freshness = html.escape(str(job.get("posted_freshness", "Last 7 days")))
    salary_inr = html.escape(str(job.get("salary_inr", "N/A")))
    tax_rate = html.escape(str(job.get("tax_rate", "N/A")))
    reason = html.escape(str(job.get("reason", "")))
    score = int(job.get("match_score", 0))
    raw_url = str(job.get("apply_url", "")).strip()

    if _is_http_url(raw_url):
        safe_url = html.escape(raw_url, quote=True)
        action_html = (
            f'<a href="{safe_url}" target="_blank" rel="noopener noreferrer" '
            f'style="display:inline-block;background-color:{accent_hex};color:#ffffff;'
            f'text-decoration:none;font-size:13px;font-weight:600;padding:8px 16px;'
            f'border-radius:6px;">View &amp; Apply &rarr;</a>'
        )
    else:
        safe_ref = html.escape(raw_url or "Portal reference unavailable")
        action_html = (
            f'<span style="display:inline-block;background-color:#f1f5f9;color:#334155;'
            f'font-size:12px;font-weight:600;padding:6px 12px;border-radius:6px;">'
            f"Ref: {safe_ref}</span>"
        )

    return f"""
    <table role="presentation" width="100%" cellspacing="0" cellpadding="0" border="0" style="margin-bottom:14px;background-color:#ffffff;border:1px solid #e2e8f0;border-left:5px solid {accent_hex};border-radius:8px;overflow:hidden;">
      <tr>
        <td style="padding:16px 18px;">
          <table role="presentation" width="100%" cellspacing="0" cellpadding="0" border="0">
            <tr>
              <td valign="top" style="padding-right:10px;">
                <div style="font-size:16px;font-weight:700;color:#0f172a;line-height:1.35;margin-bottom:4px;">{title}</div>
                <div style="font-size:14px;font-weight:600;color:#334155;margin-bottom:6px;">{organization}</div>
                <div style="font-size:12px;color:#64748b;">
                  &#128205; {city}, {region} &nbsp;&bull;&nbsp; &#128337; {freshness}
                </div>
              </td>
              <td valign="top" align="right" style="white-space:nowrap;">
                <span style="display:inline-block;background-color:{badge_bg};color:{badge_fg};font-size:12px;font-weight:700;padding:5px 10px;border-radius:999px;border:1px solid {accent_hex};">
                  {score}% Match
                </span>
              </td>
            </tr>
          </table>

          <div style="margin-top:12px;margin-bottom:12px;">
            <span style="display:inline-block;background-color:#ecfdf5;color:#065f46;font-size:12px;font-weight:600;padding:4px 10px;border-radius:999px;margin-right:8px;margin-bottom:4px;">
              &#128176; Gross: {salary_inr}
            </span>
            <span style="display:inline-block;background-color:#eff6ff;color:#1e40af;font-size:12px;font-weight:600;padding:4px 10px;border-radius:999px;margin-bottom:4px;">
              &#127963; Eff. Tax: {tax_rate}
            </span>
          </div>

          <p style="margin:0 0 14px 0;font-size:13.5px;line-height:1.55;color:#334155;">
            {reason}
          </p>

          <div>{action_html}</div>
        </td>
      </tr>
    </table>
    """


def build_newsletter_html(
    delta_jobs: list[dict[str, Any]],
    active_locations: dict[str, list[str]],
    digest_date: datetime | None = None,
    is_consolidated: bool = False,
) -> str:
    """Render the complete executive HTML newsletter for net-new or consolidated >80% roles."""
    now_ist = digest_date or datetime.now(IST)
    date_label = now_ist.strftime("%A, %d %b %Y")
    green_jobs = [j for j in delta_jobs if int(j.get("match_score", 0)) > 85]
    orange_jobs = [j for j in delta_jobs if 81 <= int(j.get("match_score", 0)) <= 85]
    total_count = len(green_jobs) + len(orange_jobs)

    if green_jobs:
        green_cards = "".join(
            _render_job_card(job, accent_hex="#16a34a", badge_bg="#dcfce7", badge_fg="#166534")
            for job in green_jobs
        )
    else:
        empty_green_msg = (
            "No consolidated Green Flag (&gt;85%) open roles on file."
            if is_consolidated
            else "No net-new Green Flag (&gt;85%) roles detected today."
        )
        green_cards = (
            '<div style="padding:14px 16px;background-color:#f8fafc;border:1px dashed #cbd5e1;'
            f'border-radius:8px;font-size:13px;color:#64748b;margin-bottom:16px;">{empty_green_msg}</div>'
        )

    if orange_jobs:
        orange_cards = "".join(
            _render_job_card(job, accent_hex="#ea580c", badge_bg="#ffedd5", badge_fg="#9a3412")
            for job in orange_jobs
        )
    else:
        empty_orange_msg = (
            "No consolidated Orange Flag (81%&ndash;85%) open roles on file."
            if is_consolidated
            else "No net-new Orange Flag (81%&ndash;85%) roles detected today."
        )
        orange_cards = (
            '<div style="padding:14px 16px;background-color:#f8fafc;border:1px dashed #cbd5e1;'
            f'border-radius:8px;font-size:13px;color:#64748b;margin-bottom:16px;">{empty_orange_msg}</div>'
        )

    if is_consolidated:
        header_summary_html = (
            f'{html.escape(date_label)} &nbsp;&bull;&nbsp; '
            f'<strong style="color:#fde68a;">0 New Roles Today</strong> &nbsp;&bull;&nbsp; '
            f'Consolidated Open Roles (&gt;80% Fit): <strong style="color:#ffffff;">{total_count}</strong> '
            f'({len(green_jobs)} Green &middot; {len(orange_jobs)} Orange)'
        )
        consolidated_banner_html = (
            '<div style="margin:0 0 20px 0;padding:14px 16px;background-color:#eff6ff;'
            'border:1px solid #bfdbfe;border-left:5px solid #2563eb;border-radius:8px;">'
            '<div style="font-size:14px;font-weight:700;color:#1e3a8a;margin-bottom:4px;">'
            '&#8505;&#65039; Daily Status Note: 0 New Roles Posted Today'
            "</div>"
            '<div style="font-size:13px;line-height:1.5;color:#1e40af;">'
            "No net-new executive IT leadership roles (&gt;80% match) were posted since the last digest. "
            f"Hence sharing the consolidated summary of <strong>{total_count} open relevant "
            f'role{"s" if total_count != 1 else ""}</strong> previously identified across your active target hubs.'
            "</div>"
            "</div>"
        )
    else:
        header_summary_html = (
            f'{html.escape(date_label)} &nbsp;&bull;&nbsp; '
            f'<strong style="color:#ffffff;">{total_count} Net-New Role{"s" if total_count != 1 else ""} (&gt;80% Fit)</strong> '
            f'&nbsp;({len(green_jobs)} Green &middot; {len(orange_jobs)} Orange)'
        )
        consolidated_banner_html = ""

    locations_summary = html.escape(format_locations_inline(active_locations))

    return f"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8">
  <meta name="viewport" content="width=device-width, initial-scale=1.0">
  <title>Executive IT Leadership Daily Job Digest</title>
</head>
<body style="margin:0;padding:0;background-color:#f1f5f9;font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',Roboto,Helvetica,Arial,sans-serif;color:#0f172a;">
  <table role="presentation" width="100%" cellspacing="0" cellpadding="0" border="0" style="background-color:#f1f5f9;padding:24px 12px;">
    <tr>
      <td align="center">
        <table role="presentation" width="100%" cellspacing="0" cellpadding="0" border="0" style="max-width:680px;background-color:#ffffff;border-radius:12px;overflow:hidden;box-shadow:0 4px 14px rgba(15,23,42,0.08);">
          <!-- Dark Slate Executive Header Banner -->
          <tr>
            <td style="background-color:#0f172a;padding:26px 24px;color:#ffffff;">
              <div style="font-size:11px;font-weight:700;letter-spacing:1.2px;text-transform:uppercase;color:#94a3b8;margin-bottom:6px;">
                Daily Executive IT Leadership Brief &bull; 7:45 AM IST
              </div>
              <h1 style="margin:0 0 10px 0;font-size:22px;font-weight:700;line-height:1.25;color:#ffffff;">
                Director, Head of IT &amp; CIO Job Digest
              </h1>
              <div style="font-size:13px;color:#cbd5e1;">
                {header_summary_html}
              </div>
            </td>
          </tr>

          <!-- Main Body -->
          <tr>
            <td style="padding:24px;">
              {consolidated_banner_html}
              <!-- Section 1: Green Flag -->
              <div style="font-size:16px;font-weight:700;color:#14532d;margin:0 0 4px 0;">
                &#128994; Green Flag Matches &mdash; Above 85%
              </div>
              <div style="font-size:12.5px;color:#64748b;margin:0 0 14px 0;">
                Top Priority: Retail, Omnichannel, POS/OMS &amp; Retail ERP executive leadership roles.
              </div>
              {green_cards}

              <!-- Section 2: Orange Flag -->
              <div style="font-size:16px;font-weight:700;color:#9a3412;margin:22px 0 4px 0;">
                &#128992; Orange Flag Matches &mdash; 81% to 85%
              </div>
              <div style="font-size:12.5px;color:#64748b;margin:0 0 14px 0;">
                Strong Contenders: Enterprise Applications, Digital Transformation &amp; Regional Head of IT roles.
              </div>
              {orange_cards}
            </td>
          </tr>

          <!-- Footer -->
          <tr>
            <td style="background-color:#f8fafc;border-top:1px solid #e2e8f0;padding:18px 24px;font-size:12px;line-height:1.6;color:#475569;">
              <div style="font-weight:700;color:#1e293b;margin-bottom:4px;">Active Target Locations Scouted:</div>
              <div style="margin-bottom:10px;">{locations_summary}</div>
              <div style="color:#64748b;">
                Deduplication is active via <code>job_agent.db</code>. Borderline Grey Flag (40%&ndash;80%) and irrelevant Red Flag (&lt;40%) postings were automatically suppressed from this email and logged to prevent re-evaluation.
              </div>
            </td>
          </tr>
        </table>
      </td>
    </tr>
  </table>
</body>
</html>
"""


def build_newsletter_plaintext(
    delta_jobs: list[dict[str, Any]],
    active_locations: dict[str, list[str]],
    digest_date: datetime | None = None,
    is_consolidated: bool = False,
) -> str:
    """Build a clean plain-text fallback version of the executive digest."""
    now_ist = digest_date or datetime.now(IST)
    green_jobs = [j for j in delta_jobs if int(j.get("match_score", 0)) > 85]
    orange_jobs = [j for j in delta_jobs if 81 <= int(j.get("match_score", 0)) <= 85]

    lines = [
        f"Executive IT Leadership Daily Job Digest — {now_ist.strftime('%A, %d %b %Y')}",
    ]
    if is_consolidated:
        lines.extend(
            [
                "NOTE: 0 new relevant roles (>80%) were posted today; hence sharing the consolidated summary of open relevant roles.",
                f"Consolidated Open Roles (>80%): {len(delta_jobs)} ({len(green_jobs)} Green, {len(orange_jobs)} Orange)",
            ]
        )
    else:
        lines.append(
            f"Net-New Roles (>80%): {len(delta_jobs)} ({len(green_jobs)} Green, {len(orange_jobs)} Orange)"
        )

    lines.extend(["", "=== GREEN FLAG MATCHES (ABOVE 85%) ==="])
    if not green_jobs:
        lines.append("None on file." if is_consolidated else "None today.")
    for job in green_jobs:
        lines.extend(
            [
                f"- [{job['match_score']}%] {job['title']} | {job['organization']}",
                f"  Location: {job['city']}, {job['region']} | Status: {job.get('posted_freshness', 'Last 7 days')}",
                f"  Comp: {job['salary_inr']} | Eff. Tax: {job['tax_rate']}",
                f"  Fit: {job['reason']}",
                f"  Apply: {job['apply_url']}",
                "",
            ]
        )

    lines.append("=== ORANGE FLAG MATCHES (81% TO 85%) ===")
    if not orange_jobs:
        lines.append("None on file." if is_consolidated else "None today.")
    for job in orange_jobs:
        lines.extend(
            [
                f"- [{job['match_score']}%] {job['title']} | {job['organization']}",
                f"  Location: {job['city']}, {job['region']} | Status: {job.get('posted_freshness', 'Last 7 days')}",
                f"  Comp: {job['salary_inr']} | Eff. Tax: {job['tax_rate']}",
                f"  Fit: {job['reason']}",
                f"  Apply: {job['apply_url']}",
                "",
            ]
        )

    lines.extend(
        [
            "---",
            f"Active Locations Scouted: {format_locations_inline(active_locations)}",
            "Grey (40%-80%) and Red (<40%) roles were auto-filtered and saved to job_agent.db.",
        ]
    )
    return "\n".join(lines)


def send_newsletter_email(
    delta_jobs: list[dict[str, Any]],
    active_locations: dict[str, list[str]],
    gmail_user: str | None = None,
    gmail_app_password: str | None = None,
    db_path: Path | None = None,
    is_consolidated: bool = False,
) -> bool:
    """Send the formatted HTML newsletter via Gmail SMTP SSL (port 465).

    If zero net-new Green/Orange (>80%) roles are found today and db_path is provided,
    automatically loads previously saved relevant (>80%) open roles from SQLite
    and sends a consolidated summary with a "0 new roles posted today" note.
    """
    qualifying = [j for j in delta_jobs if int(j.get("match_score", 0)) > 80]
    consolidated_mode = is_consolidated

    if not qualifying and not consolidated_mode:
        if db_path is not None:
            qualifying = get_consolidated_relevant_jobs(db_path=db_path)
            consolidated_mode = True
            logger.info(
                "Zero net-new Green/Orange (>80%%) roles found today. "
                "Sending consolidated summary of %d open relevant roles from %s.",
                len(qualifying),
                db_path.name,
            )
        else:
            logger.info("Zero net-new Green/Orange (>80%) roles found today. Skipping email delivery.")
            return False

    sender = (gmail_user or os.getenv("GMAIL_USER", "")).strip()
    app_password = re.sub(r"\s+", "", gmail_app_password or os.getenv("GMAIL_APP_PASSWORD", ""))
    if not sender or not app_password:
        raise ValueError("GMAIL_USER and GMAIL_APP_PASSWORD must be configured to send email.")

    now_ist = datetime.now(IST)
    green_count = sum(1 for j in qualifying if int(j.get("match_score", 0)) > 85)
    orange_count = len(qualifying) - green_count

    if consolidated_mode:
        subject = (
            f"IT Leadership Job Digest ({now_ist.strftime('%d %b %Y')}): "
            f"0 New Roles — {len(qualifying)} Consolidated Open Role{'s' if len(qualifying) != 1 else ''} "
            f"[{green_count} Green, {orange_count} Orange]"
        )
    else:
        subject = (
            f"IT Leadership Job Digest ({now_ist.strftime('%d %b %Y')}): "
            f"{len(qualifying)} New Role{'s' if len(qualifying) != 1 else ''} "
            f"[{green_count} Green, {orange_count} Orange]"
        )

    msg = MIMEMultipart("alternative")
    msg["Subject"] = subject
    msg["From"] = f"Executive Job Digest Agent <{sender}>"
    msg["To"] = sender

    plain_body = build_newsletter_plaintext(
        qualifying, active_locations, digest_date=now_ist, is_consolidated=consolidated_mode
    )
    html_body = build_newsletter_html(
        qualifying, active_locations, digest_date=now_ist, is_consolidated=consolidated_mode
    )

    msg.attach(MIMEText(plain_body, "plain", "utf-8"))
    msg.attach(MIMEText(html_body, "html", "utf-8"))

    logger.info(
        "Sending %s HTML digest (%d roles) to %s via Gmail SMTP SSL...",
        "consolidated" if consolidated_mode else "net-new",
        len(qualifying),
        sender,
    )
    with smtplib.SMTP_SSL(SMTP_HOST, SMTP_PORT, timeout=30) as server:
        server.login(sender, app_password)
        server.sendmail(sender, [sender], msg.as_string())

    logger.info("Digest email delivered successfully.")
    return True


# ---------------------------------------------------------------------------
# Main Entrypoint
# ---------------------------------------------------------------------------


def main() -> None:
    """Execute the daily scouting, deduplication, and email delivery pipeline."""
    if load_dotenv is not None:
        load_dotenv(BASE_DIR / ".env")

    logger.info("Starting Daily Executive IT Leadership Job Digest Agent...")

    active_locations = load_active_locations()
    init_db(DEFAULT_DB_PATH).close()
    seen_keys = get_seen_job_keys(DEFAULT_DB_PATH)

    scouted_jobs = scout_and_flag_jobs(active_locations, seen_keys=seen_keys)
    delta_jobs, stats = filter_delta_and_persist(scouted_jobs, db_path=DEFAULT_DB_PATH)

    logger.info(
        "Delta summary | scouted=%d | duplicates_skipped=%d | new_green=%d | new_orange=%d | new_grey=%d | new_red=%d",
        stats["total_scouted"],
        stats["duplicates_skipped"],
        stats["new_green"],
        stats["new_orange"],
        stats["new_grey"],
        stats["new_red"],
    )

    send_newsletter_email(delta_jobs, active_locations, db_path=DEFAULT_DB_PATH)
    logger.info("Daily run complete.")


if __name__ == "__main__":
    main()
