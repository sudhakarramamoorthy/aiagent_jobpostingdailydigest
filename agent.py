#!/usr/bin/env python3
"""Multi-Profile Daily Job Digest & Excel Tracker Agent.

Reads one or more independent job search profiles (roles, domain criteria,
negative filters, match thresholds, locations, and recipient emails) from
`job_search_config.xlsx` (or an optional Google Drive/Sheets `CONFIG_EXCEL_URL`
override), scouts live last-7-days postings at zero cost, evaluates and flags
them with free-tier Gemini, deduplicates per profile in SQLite (`job_agent.db`),
checks live portal expiry status (`Active` / `About to Expire` / `Expired`),
maintains a formatted Excel tracker per profile (`output/<profile_id>_jobs.xlsx`),
and emails each profile's HTML digest + Excel attachment to its own recipients.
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
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from email import encoders
from email.mime.base import MIMEBase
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
CONFIG_DIR = BASE_DIR / "config"
LOCAL_CONFIG_EXCEL_PATH = BASE_DIR / "job_search_config.xlsx"
LOCAL_LOCATIONS_PATH = BASE_DIR / "locations.csv"
DEFAULT_DB_PATH = BASE_DIR / "job_agent.db"
DEFAULT_OUTPUT_DIR = BASE_DIR / "output"

DEFAULT_PROFILE_ID = "Job_Digest_Criteria#1"
LEGACY_DEFAULT_PROFILE_ID = "exec_it_leadership"
GEMINI_MODEL = os.getenv("GEMINI_MODEL", "gemini-3.5-flash")
GEMINI_TEMPERATURE = 0.2
HTTP_TIMEOUT_SECONDS = 20
EXPIRY_CHECK_TIMEOUT_SECONDS = 12
ABOUT_TO_EXPIRE_CLOSING_DAYS = 3
ABOUT_TO_EXPIRE_AGE_DAYS = 14
DEFAULT_PURGE_RETENTION_DAYS = 30
MONTHLY_PURGE_DAY_IST = 1
SMTP_HOST = "smtp.gmail.com"
SMTP_PORT = 465
IST = timezone(timedelta(hours=5, minutes=30))
MAX_CANDIDATES_FOR_LLM = 45

STATUS_ACTIVE = "Active"
STATUS_ABOUT_TO_EXPIRE = "About to Expire"
STATUS_EXPIRED = "Expired"

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)s | %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
)
logger = logging.getLogger("job_digest_agent")
for _noisy_logger in ("primp", "ddgs", "httpx", "httpcore"):
    logging.getLogger(_noisy_logger).setLevel(logging.WARNING)

# LinkedIn public search region hints
LINKEDIN_REGION_HINTS = {
    "uae": "United Arab Emirates",
    "united arab emirates": "United Arab Emirates",
    "saudi arabia": "Saudi Arabia",
    "ksa": "Saudi Arabia",
    "qatar": "Qatar",
    "kuwait": "Kuwait",
    "oman": "Oman",
    "bahrain": "Bahrain",
    "middle east": "United Arab Emirates",
    "gcc": "United Arab Emirates",
    "switzerland": "Switzerland",
    "luxembourg": "Luxembourg",
    "austria": "Austria",
    "india": "India",
    "uk": "United Kingdom",
    "united kingdom": "United Kingdom",
    "usa": "United States",
    "us": "United States",
    "singapore": "Singapore",
    "germany": "Germany",
    "netherlands": "Netherlands",
    "france": "France",
    "belgium": "Belgium",
    "ireland": "Ireland",
    "spain": "Spain",
    "italy": "Italy",
    "portugal": "Portugal",
    "poland": "Poland",
    "sweden": "Sweden",
    "europe": "European Union",
    "eu": "European Union",
    "australia": "Australia",
}

# Trusted job portal domains for secondary web search filtering
TRUSTED_JOB_DOMAINS = (
    "linkedin.com/jobs/view",
    "indeed.",
    "naukri.com/job-listings",
    "naukrigulf.com",
    "bayt.com",
    "gulftalent.com",
    "foundit.in",
    "founditgulf.com",
    "iimjobs.com",
    "hirist.tech",
    "instahyre.com",
    "michaelpage.",
    "robertwalters.",
    "hays.",
    "reed.co.uk",
    "totaljobs.com",
    "efinancialcareers.",
    "welcometothejungle.com",
    "weworkremotely.com",
    "remotive.com",
    "himalayas.app",
    "jobs.ch/en/vacancies/detail",
    "jobs.ch/de/stellenangebote/detail",
    "jobs.lu/",
    "karriere.at",
    "stepstone.",
    "careers.",
    "myworkdayjobs.com",
    "greenhouse.io",
    "lever.co",
    "smartrecruiters.com",
    "jobs.ashbyhq.com",
    "icims.com",
    "taleo.net",
)

# Closed/expired job posting signals detected on portal pages
EXPIRED_PAGE_PATTERNS = (
    re.compile(r"no longer accepting applications", re.IGNORECASE),
    re.compile(r"this job is no longer available", re.IGNORECASE),
    re.compile(r"job\s+(posting\s+)?has\s+expired", re.IGNORECASE),
    re.compile(r"position\s+has\s+been\s+filled", re.IGNORECASE),
    re.compile(r"job\s+is\s+(now\s+)?closed", re.IGNORECASE),
    re.compile(r"vacancy\s+is\s+(no\s+longer\s+available|closed|expired)", re.IGNORECASE),
    re.compile(r"sorry,\s+this\s+job\s+was\s+not\s+found", re.IGNORECASE),
    re.compile(r"the\s+job\s+you\s+are\s+looking\s+for\s+(is\s+no\s+longer|could\s+not\s+be\s+found)", re.IGNORECASE),
)

# ---------------------------------------------------------------------------
# Dynamic Per-User Remote Geo-Eligibility Taxonomy & Patterns
# ---------------------------------------------------------------------------

GEO_ALIAS_TO_CODE: dict[str, str] = {
    "worldwide": "WORLDWIDE",
    "anywhere": "WORLDWIDE",
    "global": "WORLDWIDE",
    "work from anywhere": "WORLDWIDE",
    "any location": "WORLDWIDE",
    "united states": "US",
    "united states of america": "US",
    "usa": "US",
    "u.s.a.": "US",
    "u.s.": "US",
    "us": "US",
    "canada": "CA",
    "united kingdom": "UK",
    "great britain": "UK",
    "britain": "UK",
    "england": "UK",
    "scotland": "UK",
    "u.k.": "UK",
    "uk": "UK",
    "india": "IN",
    "bengaluru": "IN",
    "bangalore": "IN",
    "chennai": "IN",
    "mumbai": "IN",
    "hyderabad": "IN",
    "delhi": "IN",
    "pune": "IN",
    "kochi": "IN",
    "united arab emirates": "AE",
    "uae": "AE",
    "u.a.e.": "AE",
    "dubai": "AE",
    "abu dhabi": "AE",
    "saudi arabia": "SA",
    "ksa": "SA",
    "riyadh": "SA",
    "jeddah": "SA",
    "qatar": "QA",
    "doha": "QA",
    "kuwait": "KW",
    "oman": "OM",
    "bahrain": "BH",
    "singapore": "SG",
    "australia": "AU",
    "sydney": "AU",
    "melbourne": "AU",
    "new zealand": "NZ",
    "germany": "DE",
    "deutschland": "DE",
    "switzerland": "CH",
    "schweiz": "CH",
    "zurich": "CH",
    "geneva": "CH",
    "netherlands": "NL",
    "holland": "NL",
    "amsterdam": "NL",
    "france": "FR",
    "paris": "FR",
    "ireland": "IE",
    "dublin": "IE",
    "spain": "ES",
    "madrid": "ES",
    "barcelona": "ES",
    "italy": "IT",
    "milan": "IT",
    "austria": "AT",
    "vienna": "AT",
    "belgium": "BE",
    "brussels": "BE",
    "luxembourg": "LU",
    "poland": "PL",
    "portugal": "PT",
    "sweden": "SE",
    "europe": "EUROPE",
    "european union": "EUROPE",
    "eu": "EUROPE",
    "emea": "EMEA",
    "middle east": "MENA",
    "mena": "MENA",
    "gcc": "MENA",
    "apac": "APAC",
    "asia pacific": "APAC",
    "asia": "APAC",
    "north america": "NORTH_AMERICA",
    "americas": "NORTH_AMERICA",
    "amer": "NORTH_AMERICA",
    "latam": "LATAM",
    "latin america": "LATAM",
    "south america": "LATAM",
}

MACRO_GEO_EXPANSION: dict[str, set[str]] = {
    "NORTH_AMERICA": {"US", "CA", "NORTH_AMERICA"},
    "EUROPE": {"UK", "DE", "CH", "NL", "FR", "IE", "ES", "IT", "AT", "BE", "LU", "PL", "PT", "SE", "EUROPE"},
    "MENA": {"AE", "SA", "QA", "KW", "OM", "BH", "MENA"},
    "EMEA": {
        "UK", "DE", "CH", "NL", "FR", "IE", "ES", "IT", "AT", "BE", "LU", "PL", "PT", "SE", "EUROPE",
        "AE", "SA", "QA", "KW", "OM", "BH", "MENA", "EMEA",
    },
    "APAC": {"IN", "SG", "AU", "NZ", "APAC"},
    "LATAM": {"LATAM"},
}

GEO_CODE_DISPLAY_NAME: dict[str, str] = {
    "WORLDWIDE": "Worldwide",
    "US": "United States",
    "CA": "Canada",
    "UK": "United Kingdom",
    "IN": "India",
    "AE": "UAE",
    "SA": "Saudi Arabia",
    "QA": "Qatar",
    "KW": "Kuwait",
    "OM": "Oman",
    "BH": "Bahrain",
    "SG": "Singapore",
    "AU": "Australia",
    "NZ": "New Zealand",
    "DE": "Germany",
    "CH": "Switzerland",
    "NL": "Netherlands",
    "FR": "France",
    "IE": "Ireland",
    "ES": "Spain",
    "IT": "Italy",
    "AT": "Austria",
    "BE": "Belgium",
    "LU": "Luxembourg",
    "PL": "Poland",
    "PT": "Portugal",
    "SE": "Sweden",
    "EUROPE": "Europe",
    "EMEA": "EMEA",
    "MENA": "MENA",
    "APAC": "APAC",
    "NORTH_AMERICA": "North America",
    "LATAM": "LATAM",
}

# Explicit text restriction patterns sorted longest-first for unambiguous matching
_GEO_PHRASE_ALTERNATION = "|".join(
    re.escape(alias).replace(r"\ ", r"\s+")
    for alias in sorted(
        (a for a in GEO_ALIAS_TO_CODE if a not in ("worldwide", "anywhere", "global", "work from anywhere", "any location")),
        key=len,
        reverse=True,
    )
)

GEO_ONLY_PATTERN = re.compile(
    rf"\b(?P<geo>{_GEO_PHRASE_ALTERNATION})\s+only\b",
    re.IGNORECASE,
)
GEO_REMOTE_TAG_PATTERN = re.compile(
    rf"\bremote\s*(?:[\(\[\-\–\—\|,/:]\s*|in\s+(?:the\s+)?)(?P<geo>{_GEO_PHRASE_ALTERNATION})\b",
    re.IGNORECASE,
)
GEO_RESIDENCY_PATTERN = re.compile(
    rf"\b(?:must\s+(?:reside|be\s+located|be\s+based|live)\s+in|authorized\s+to\s+work\s+in|open\s+only\s+to\s+(?:candidates|applicants|residents)\s+in|residents\s+of)\s+(?:the\s+)?(?P<geo>{_GEO_PHRASE_ALTERNATION})\b",
    re.IGNORECASE,
)
GEO_WORK_AUTH_US_PATTERN = re.compile(
    r"\b(?:u\.?s\.?\s+work\s+authorization\s+required|must\s+be\s+a\s+u\.?s\.?\s+citizen|u\.?s\.?\s+citizens?\s+only)\b",
    re.IGNORECASE,
)
GEO_WORLDWIDE_PATTERN = re.compile(
    r"\b(?:worldwide|work\s+from\s+anywhere|remote\s*[\(\-\–\|,]\s*(?:worldwide|global|anywhere)|anywhere\s+in\s+the\s+world)\b",
    re.IGNORECASE,
)
JSON_LD_SCRIPT_PATTERN = re.compile(
    r'<script[^>]+type=["\']application/ld\+json["\'][^>]*>([\s\S]*?)</script>',
    re.IGNORECASE,
)

# Per-run cache for live remote posting geo-restriction checks: url -> (restricted_codes, label)
_REMOTE_GEO_CACHE: dict[str, tuple[set[str], str]] = {}
# Per-run cache for fetched visible page text (shared between geo + mandatory language checks)
_POSTING_PAGE_TEXT_CACHE: dict[str, str] = {}

# ---------------------------------------------------------------------------
# Mandatory Local-Language Dependency Filter (Multi-Tenant Safe)
# ---------------------------------------------------------------------------

LOCAL_LANGUAGE_ALIASES: dict[str, str] = {
    "arabic": "Arabic",
    "dutch": "Dutch",
    "flemish": "Dutch",
    "nederlands": "Dutch",
    "german": "German",
    "swiss german": "German",
    "deutsch": "German",
    "french": "French",
    "français": "French",
    "francais": "French",
    "spanish": "Spanish",
    "español": "Spanish",
    "espanol": "Spanish",
    "italian": "Italian",
    "italiano": "Italian",
    "portuguese": "Portuguese",
    "mandarin": "Mandarin",
    "cantonese": "Cantonese",
    "chinese": "Chinese",
    "japanese": "Japanese",
    "korean": "Korean",
    "polish": "Polish",
    "swedish": "Swedish",
    "danish": "Danish",
    "norwegian": "Norwegian",
    "finnish": "Finnish",
    "turkish": "Turkish",
    "russian": "Russian",
    "czech": "Czech",
    "hungarian": "Hungarian",
    "romanian": "Romanian",
    "hebrew": "Hebrew",
    "greek": "Greek",
    "thai": "Thai",
    "vietnamese": "Vietnamese",
    "indonesian": "Indonesian",
    "bahasa": "Indonesian",
    "malay": "Malay",
}

_LANG_ALTERNATION = "|".join(
    re.escape(alias).replace(r"\ ", r"\s+")
    for alias in sorted(LOCAL_LANGUAGE_ALIASES, key=len, reverse=True)
)

# Title-level explicit language requirement (e.g. "Arabic Speaking Director", "VP Sales (Dutch)", "Bilingual German")
LANG_TITLE_PATTERNS = (
    re.compile(
        rf"\b(?P<lang>{_LANG_ALTERNATION})[\s\-]+(?:speaking|speaker|fluent|native|bilingual|only)\b",
        re.IGNORECASE,
    ),
    re.compile(
        rf"\b(?:fluent|native|bilingual|mandatory)\s+(?:in\s+)?(?P<lang>{_LANG_ALTERNATION})\b",
        re.IGNORECASE,
    ),
    re.compile(
        rf"[\(\[\|/\-]\s*(?P<lang>{_LANG_ALTERNATION})(?:\s+speaking|\s+fluent|\s+required|\s+only)?\s*[\)\]]",
        re.IGNORECASE,
    ),
)

# Body/snippet mandatory language patterns (both before & after the language word)
LANG_MANDATORY_PATTERNS = (
    # "<Lang> [language/fluency/proficiency/speaking] [is] [a] must / mandatory / required / essential / compulsory"
    re.compile(
        rf"\b(?P<lang>{_LANG_ALTERNATION})(?:\s+(?:language|fluency|proficiency|speaking|speaker|skills?))?\s+(?:is\s+|are\s+)?(?:a\s+|an\s+|strictly\s+|absolutely\s+)?(?:must|mandatory|required|essential|compulsory|prerequisite|non[\-\s]?negotiable)\b",
        re.IGNORECASE,
    ),
    # "<Lang> (mandatory / required / fluent / native / C1 / C2 / must)" or "<Lang>: Fluent / Native / Mandatory / C1"
    re.compile(
        rf"\b(?P<lang>{_LANG_ALTERNATION})\s*(?:[\(\[:\-–—]\s*)(?:mandatory|required|must|fluent|fluency|native|mother\s+tongue|bilingual|c1|c2|business\s+fluent)\b",
        re.IGNORECASE,
    ),
    # "fluent / native / bilingual / mandatory / must speak / proficient / strong command / C1-C2 [in] <Lang>"
    re.compile(
        rf"\b(?:fluent|fluency|native|mother\s+tongue|bilingual|mandatory|must\s+speak|must\s+be\s+fluent|must\s+know|proficient|proficiency|business[\-\s]+(?:level|fluent)|strong\s+command|excellent\s+command|full\s+working\s+proficiency|c1|c2)\s+(?:in\s+|of\s+|speaker\s+of\s+|english\s+(?:and|&)\s+|both\s+english\s+(?:and|&)\s+)?(?P<lang>{_LANG_ALTERNATION})\b",
        re.IGNORECASE,
    ),
    # "native <Lang> speaker" / "fluent <Lang> speaker" / "bilingual <Lang> speaker"
    re.compile(
        rf"\b(?:native|fluent|bilingual|mandatory)\s+(?P<lang>{_LANG_ALTERNATION})\s+(?:speaker|speaking|fluency|proficiency|language)\b",
        re.IGNORECASE,
    ),
    # "<Lang> speaking is required/mandatory/must" or "must be <Lang> speaking"
    re.compile(
        rf"\b(?:must\s+be\s+(?:an?\s+)?|requires?\s+(?:an?\s+)?)(?P<lang>{_LANG_ALTERNATION})[\s\-]+(?:speaker|speaking|fluent|native)\b",
        re.IGNORECASE,
    ),
)

# Native-language mandatory phrases commonly used in DACH / Benelux / France postings
NATIVE_MANDATORY_LANG_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"\b(?:verhandlungssicheres?|flie(?:ß|ss)end(?:es)?|sehr\s+gute)\s+deutsch(?:kenntnisse)?\b", re.IGNORECASE), "German"),
    (re.compile(r"\b(?:deutsch\s+auf\s+muttersprachlichem\s+niveau|muttersprache\s+deutsch)\b", re.IGNORECASE), "German"),
    (re.compile(r"\b(?:vloeiend|uitstekende\s+beheersing\s+van\s+(?:de\s+)?)\s*nederlands(?:e\s+taal)?\b", re.IGNORECASE), "Dutch"),
    (re.compile(r"\b(?:nederlands\s+(?:is\s+)?(?:een\s+)?(?:vereiste|must|verplicht))\b", re.IGNORECASE), "Dutch"),
    (re.compile(r"\b(?:fran(?:ç|c)ais\s+(?:courant|natif|bilingue|indispensable|exig(?:é|e))|ma(?:î|i)trise\s+(?:parfaite\s+)?du\s+fran(?:ç|c)ais)\b", re.IGNORECASE), "French"),
)

# Soft/optional qualifiers — if present right next to a match, do NOT treat as mandatory
LANG_OPTIONAL_CUE_RE = re.compile(
    r"\b(?:is\s+a\s+plus|as\s+a\s+plus|a\s+plus|preferred|advantage|advantageous|nice\s+to\s+have|desirable|bonus|optional|beneficial|not\s+required|not\s+mandatory|an\s+asset)\b",
    re.IGNORECASE,
)

# ---------------------------------------------------------------------------
# Citizenship / Nationality / Localization Quota Filter (Multi-Tenant Safe)
# ---------------------------------------------------------------------------

NATIONALITY_ALIAS_TO_CODE: dict[str, str] = {
    "saudi": "SA",
    "saudi arabia": "SA",
    "saudi arabian": "SA",
    "ksa": "SA",
    "emirati": "AE",
    "uae": "AE",
    "united arab emirates": "AE",
    "qatari": "QA",
    "qatar": "QA",
    "kuwaiti": "KW",
    "kuwait": "KW",
    "omani": "OM",
    "oman": "OM",
    "bahraini": "BH",
    "bahrain": "BH",
    "gcc": "GCC",
    "us": "US",
    "u.s.": "US",
    "usa": "US",
    "american": "US",
    "united states": "US",
    "uk": "UK",
    "british": "UK",
    "united kingdom": "UK",
    "swiss": "CH",
    "switzerland": "CH",
    "eu": "EU",
    "europe": "EU",
    "european": "EU",
    "germany": "DE",
    "german": "DE",
    "netherlands": "NL",
    "dutch": "NL",
    "france": "FR",
    "french": "FR",
    "austria": "AT",
    "austrian": "AT",
    "belgium": "BE",
    "belgian": "BE",
    "luxembourg": "LU",
    "ireland": "IE",
    "irish": "IE",
    "spain": "ES",
    "spanish": "ES",
    "italy": "IT",
    "italian": "IT",
    "poland": "PL",
    "polish": "PL",
    "portugal": "PT",
    "portuguese": "PT",
    "sweden": "SE",
    "swedish": "SE",
    "singapore": "SG",
    "singaporean": "SG",
    "australian": "AU",
    "australia": "AU",
    "canadian": "CA",
    "canada": "CA",
    "indian": "IN",
    "india": "IN",
}

_NAT_ALTERNATION = "|".join(
    re.escape(k).replace(r"\ ", r"\s+")
    for k in sorted(NATIONALITY_ALIAS_TO_CODE, key=len, reverse=True)
)

# Dedicated GCC nationalization quota programs & explicit national/citizen-only patterns
CITIZEN_QUOTA_PROGRAM_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"\b(?:saudization|saudisation|nitaqat\s+(?:role|position|hire|requirement))\b", re.IGNORECASE), "Saudi Nationals Only (Saudization)"),
    (re.compile(r"\b(?:emiratization|emiratisation|nafis\s+(?:program|programme|eligible|only)|khulasat\s+al\s+qaid|uae\s+family\s+book)\b", re.IGNORECASE), "UAE Nationals Only (Emiratisation)"),
    (re.compile(r"\b(?:qatarization|qatarisation)\b", re.IGNORECASE), "Qatari Nationals Only (Qatarization)"),
    (re.compile(r"\b(?:omanization|omanisation)\b", re.IGNORECASE), "Omani Nationals Only (Omanization)"),
    (re.compile(r"\b(?:kuwaitization|kuwaitisation)\b", re.IGNORECASE), "Kuwaiti Nationals Only (Kuwaitization)"),
    (re.compile(r"\b(?:bahrainization|bahrainisation)\b", re.IGNORECASE), "Bahraini Nationals Only (Bahrainization)"),
)

CITIZEN_NATIONAL_PATTERNS = (
    # "<Country/Demonym> national(s) / citizen(s) only" or "(Saudi Nationals)"
    re.compile(
        rf"\b(?P<nat>{_NAT_ALTERNATION})\s+(?:nationals?|citizens?)\s*(?:only|preferred\s+only|required|mandatory|\)|\]|$)",
        re.IGNORECASE,
    ),
    # "for / open to / exclusively for / must be <Country/Demonym> national(s)/citizen(s)"
    re.compile(
        rf"\b(?:exclusively\s+for|strictly\s+for|only\s+for|open\s+(?:only\s+)?to|for|must\s+be\s+(?:an?\s+)?)(?P<nat>{_NAT_ALTERNATION})\s+(?:nationals?|citizens?)\b",
        re.IGNORECASE,
    ),
    # "Saudi only" / "Emirati only" / "Qatari only" / "GCC nationals only"
    re.compile(
        r"\b(?P<nat>saudis?|emiratis?|qataris?|kuwaitis?|omanis?|bahrainis?)\s+only\b",
        re.IGNORECASE,
    ),
    # "must hold <Country/Demonym> citizenship / nationality"
    re.compile(
        rf"\b(?:must\s+hold|requires?|holding)\s+(?:an?\s+)?(?P<nat>{_NAT_ALTERNATION})\s+(?:citizenship|nationality|passport)\b",
        re.IGNORECASE,
    ),
)

GENERIC_CITIZEN_ONLY_RE = re.compile(
    r"\b(?:citizens?\s+only|nationals?\s+only|local\s+nationals?\s+only|local\s+citizens?\s+only|country\s+nationals?\s+only|citizenship\s+(?:is\s+)?(?:required|mandatory|a\s+must))\b",
    re.IGNORECASE,
)

# "Local only" / "Locals only" / "Local talent only" — in GCC/international hubs means citizen/national-only
LOCAL_ONLY_EXPAT_HUB_RE = re.compile(
    r"\b(?:locals?\s+only|local\s+talent\s+only|local\s+candidates?\s+only|only\s+locals?|local\s+hire\s+only|for\s+locals?\s+only)\b",
    re.IGNORECASE,
)

LOCAL_ONLY_CITIZEN_REGIONS = {
    "saudi arabia", "ksa", "uae", "united arab emirates", "qatar", "kuwait", "oman", "bahrain",
    "middle east", "gcc", "switzerland", "luxembourg", "austria", "singapore",
}

VALID_THROUGH_PATTERN = re.compile(
    r'"validThrough"\s*:\s*"(\d{4}-\d{2}-\d{2})',
    re.IGNORECASE,
)
EXPLICIT_CLOSING_DATE_PATTERN = re.compile(
    r"(?:closing\s+date|application\s+deadline|expires?\s+on|apply\s+by)\s*[:\-]?\s*(\d{4}-\d{2}-\d{2})",
    re.IGNORECASE,
)


# ---------------------------------------------------------------------------
# Search Profile Model
# ---------------------------------------------------------------------------


@dataclass
class SearchProfile:
    """Configuration for one independent job search profile."""

    profile_id: str
    profile_name: str
    recipients: list[str]
    min_match_score: int = 80
    green_threshold: int = 85
    target_roles: str = ""
    excluded_roles: str = ""
    core_domain_profile: str = ""
    negative_filters: str = ""
    search_keywords: list[str] = field(default_factory=list)
    comp_format: str = "Monthly Gross in INR Lakhs (e.g., ₹10.0 L – ₹14.2 L/mo)"
    locations: dict[str, list[str]] = field(default_factory=dict)
    source_config: str = "config/Job_Digest_Criteria#1.xlsx"
    user_id: str = ""
    criteria_id: str = ""
    owner_email: str = ""

    @property
    def orange_floor(self) -> int:
        return self.min_match_score + 1

    @property
    def is_cloud_profile(self) -> bool:
        return bool(self.criteria_id and self.user_id)

    def output_excel_filename(self) -> str:
        base = self.profile_name if self.is_cloud_profile else self.profile_id
        safe_id = re.sub(r"[^a-zA-Z0-9_#-]+", "_", base).strip("_") or "profile"
        return f"{safe_id}_jobs.xlsx"

    def output_excel_path(self, output_dir: Path = DEFAULT_OUTPUT_DIR) -> Path:
        return output_dir / self.output_excel_filename()


def _build_default_exec_profile(locations: dict[str, list[str]] | None = None) -> SearchProfile:
    """Fallback single executive IT leadership profile if no config Excel exists."""
    default_recipient = os.getenv("GMAIL_USER", "").strip()
    return SearchProfile(
        profile_id=DEFAULT_PROFILE_ID,
        profile_name="Executive IT Leadership — Retail & Enterprise Apps",
        recipients=[default_recipient] if default_recipient else [],
        min_match_score=80,
        green_threshold=85,
        target_roles="Director, Senior Director, Head of IT, Group CIO, Chief Information Officer (CIO)",
        excluded_roles="Manager, Associate Director, Assistant Director, Team Lead, Project Manager, Program Manager",
        core_domain_profile=(
            "Enterprise Applications & Retail Technology leadership building on US big-box enterprise "
            "retail experience (JCPenney pedigree). Core strengths: Store POS, EFT payment gateways, "
            "Omnichannel Order Management Systems (OMS), Unified Commerce / BOPIS, ERP (SAP Retail / "
            "S/4HANA, Microsoft Dynamics 365, Oracle), CRM, Pricing/Promotions, Supply Chain applications, "
            "and Third-Party Vendor/SLA Governance."
        ),
        negative_filters=(
            "Purely hands-on network, server, endpoint/EUC (Intune/SCCM/VDI), or L1/L2 Service Desk "
            "infrastructure operations without enterprise application ownership; roles requiring mandatory "
            "local European or Arabic language fluency (German, French, Arabic)."
        ),
        search_keywords=[
            "Director of IT Retail OR Enterprise Applications OR ERP",
            "Head of IT OR Chief Information Officer",
        ],
        comp_format="Monthly Gross in INR Lakhs (e.g., ₹10.0 L – ₹14.2 L/mo)",
        locations=locations or {},
    )


# ---------------------------------------------------------------------------
# Dynamic Location & Multi-Profile Excel Config Loaders
# ---------------------------------------------------------------------------


def _normalize_remote_csv_url(url: str) -> str:
    """Convert Google Drive / Google Sheets viewer links into direct raw CSV download URLs."""
    drive_match = re.search(r"drive\.google\.com/file/d/([a-zA-Z0-9_-]+)", url)
    if drive_match:
        return f"https://drive.google.com/uc?export=download&id={drive_match.group(1)}"

    sheet_match = re.search(r"docs\.google\.com/spreadsheets/d/([a-zA-Z0-9_-]+)", url)
    if sheet_match and "export?format=csv" not in url and "output=csv" not in url:
        gid_match = re.search(r"[#?&]gid=(\d+)", url)
        gid_param = f"&gid={gid_match.group(1)}" if gid_match else ""
        return f"https://docs.google.com/spreadsheets/d/{sheet_match.group(1)}/export?format=csv{gid_param}"

    return url


def _normalize_remote_excel_url(url: str) -> str:
    """Convert Google Drive / Google Sheets links into direct raw .xlsx download URLs."""
    drive_match = re.search(r"drive\.google\.com/file/d/([a-zA-Z0-9_-]+)", url)
    if drive_match:
        return f"https://drive.google.com/uc?export=download&id={drive_match.group(1)}"

    sheet_match = re.search(r"docs\.google\.com/spreadsheets/d/([a-zA-Z0-9_-]+)", url)
    if sheet_match and "export?format=xlsx" not in url:
        return f"https://docs.google.com/spreadsheets/d/{sheet_match.group(1)}/export?format=xlsx"

    return url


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
    return "\n".join(f"- {region}: {', '.join(cities)}" for region, cities in active_locations.items())


def format_locations_inline(active_locations: dict[str, list[str]]) -> str:
    """Format grouped active locations into a concise inline summary for email footer."""
    return " | ".join(f"{region} ({', '.join(cities)})" for region, cities in active_locations.items())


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
                headers={"User-Agent": "ExecutiveJobDigestAgent/2.0"},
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


def _read_excel_sheet_as_dicts(ws: Any) -> list[dict[str, str]]:
    """Read an openpyxl worksheet into a list of dicts keyed by lowercase stripped headers."""
    rows = list(ws.iter_rows(values_only=True))
    if not rows:
        return []
    headers = [str(h or "").strip().lower() for h in rows[0]]
    records: list[dict[str, str]] = []
    for raw_row in rows[1:]:
        if not any(cell is not None and str(cell).strip() for cell in raw_row):
            continue
        rec: dict[str, str] = {}
        for idx, header in enumerate(headers):
            if not header:
                continue
            val = raw_row[idx] if idx < len(raw_row) else None
            rec[header] = "" if val is None else str(val).strip()
        records.append(rec)
    return records


def _parse_config_workbook(
    wb: Any,
    default_profile_id: str | None = None,
    source_label: str = "",
) -> list[SearchProfile]:
    """Parse a per-criteria (`Profile` + `Locations`) or multi-profile (`Profiles` + `Locations`) Excel workbook."""
    sheet_name_map = {name.strip().lower(): name for name in wb.sheetnames}
    profiles_sheet_name = sheet_name_map.get("profile") or sheet_name_map.get("profiles")
    locations_sheet_name = sheet_name_map.get("locations")

    if not profiles_sheet_name or not locations_sheet_name:
        raise ValueError(
            f"Config Excel must contain 'Profile' (or 'Profiles') and 'Locations' tabs. Found: {wb.sheetnames}"
        )

    profile_rows = _read_excel_sheet_as_dicts(wb[profiles_sheet_name])
    location_rows = _read_excel_sheet_as_dicts(wb[locations_sheet_name])

    # Determine implicit single-profile ID when Locations rows omit Profile_ID
    inferred_pid = (default_profile_id or "").strip()
    if not inferred_pid and len(profile_rows) == 1:
        inferred_pid = profile_rows[0].get("profile_id", "").strip()

    # Group active locations by profile_id (or implicit single-file profile_id)
    locs_by_profile: dict[str, dict[str, list[str]]] = {}
    unscoped_locs: dict[str, list[str]] = {}
    for row in location_rows:
        active = row.get("active", "").strip().upper()
        if active != "YES":
            continue
        pid = row.get("profile_id", "").strip()
        region = (
            row.get("country / region")
            or row.get("country/region")
            or row.get("region")
            or ""
        ).strip()
        city = (
            row.get("city / hub")
            or row.get("city/hub")
            or row.get("city")
            or ""
        ).strip()
        if not (region and city):
            continue
        if pid:
            region_map = locs_by_profile.setdefault(pid, {})
        else:
            region_map = unscoped_locs
        cities = region_map.setdefault(region, [])
        if city not in cities:
            cities.append(city)

    default_sender = os.getenv("GMAIL_USER", "").strip()
    active_profiles: list[SearchProfile] = []

    for row in profile_rows:
        if row.get("active", "").strip().upper() != "YES":
            continue
        pid = row.get("profile_id", "").strip() or inferred_pid
        if not pid:
            continue

        profile_name = row.get("profile_name", "").strip() or pid
        raw_recipients = row.get("recipient_email", "").strip()
        recipients = [
            addr.strip()
            for addr in re.split(r"[,;\s]+", raw_recipients)
            if addr.strip() and "@" in addr
        ]
        if not recipients and default_sender:
            recipients = [default_sender]

        try:
            min_score = int(float(row.get("min_match_score", "80") or "80"))
        except ValueError:
            min_score = 80
        min_score = max(0, min(99, min_score))

        try:
            green_threshold = int(float(row.get("green_threshold", "85") or "85"))
        except ValueError:
            green_threshold = 85
        green_threshold = max(min_score, min(99, green_threshold))

        target_roles = (
            row.get("target_seniority_roles")
            or row.get("target_roles")
            or ""
        ).strip()
        excluded_roles = row.get("excluded_roles", "").strip()
        core_domain = row.get("core_domain_profile", "").strip()
        negative_filters = row.get("negative_filters", "").strip()
        comp_format = row.get("comp_format", "").strip() or "Monthly Gross in INR Lakhs (e.g., ₹10.0 L – ₹14.2 L/mo)"

        raw_keywords = row.get("search_keywords", "").strip()
        keywords = [k.strip() for k in re.split(r"[;\n]+", raw_keywords) if k.strip()]
        if not keywords and target_roles:
            top_titles = [t.strip() for t in target_roles.split(",") if t.strip()][:3]
            keywords = [" OR ".join(top_titles)]

        # Prefer profile_id-scoped locations, falling back to file-scoped Locations tab
        profile_locs = locs_by_profile.get(pid) or unscoped_locs
        if not profile_locs:
            logger.warning("Skipping active profile '%s' because it has 0 active locations in Locations tab.", pid)
            continue

        active_profiles.append(
            SearchProfile(
                profile_id=pid,
                profile_name=profile_name,
                recipients=recipients,
                min_match_score=min_score,
                green_threshold=green_threshold,
                target_roles=target_roles,
                excluded_roles=excluded_roles,
                core_domain_profile=core_domain,
                negative_filters=negative_filters,
                search_keywords=keywords,
                comp_format=comp_format,
                locations=profile_locs,
                source_config=source_label or f"config/{pid}.xlsx",
            )
        )

    return active_profiles


def _natural_sort_key(path: Path) -> list[Any]:
    return [int(tok) if tok.isdigit() else tok.lower() for tok in re.split(r"(\d+)", path.name)]


def load_search_profiles(
    config_excel_url: str | None = None,
    config_dir: Path = CONFIG_DIR,
    local_excel_path: Path = LOCAL_CONFIG_EXCEL_PATH,
) -> list[SearchProfile]:
    """Auto-discover active SearchProfiles from:
      1. Optional CONFIG_EXCEL_URLS / CONFIG_EXCEL_URL (one or more comma/newline-separated Google Drive/Sheets URLs)
      2. All `*.xlsx` files inside `config/` (e.g. `Job_Digest_Criteria#1.xlsx`, `#2.xlsx`, `#3.xlsx`...)
      3. Legacy root `job_search_config.xlsx` or `locations.csv` fallback.
    """
    from openpyxl import load_workbook

    profiles: list[SearchProfile] = []
    seen_profile_ids: set[str] = set()

    # 1. Optional remote Google Drive / Sheets config URLs
    if config_excel_url is not None:
        raw_urls = config_excel_url.strip()
    else:
        raw_urls = (os.getenv("CONFIG_EXCEL_URLS", "") or os.getenv("CONFIG_EXCEL_URL", "")).strip()

    remote_urls = [u.strip() for u in re.split(r"[,\n;]+", raw_urls) if u.strip()]
    for idx, remote_url in enumerate(remote_urls, start=1):
        if not remote_url.lower().startswith(("http://", "https://")):
            logger.warning("Ignoring invalid remote config URL: %s", remote_url)
            continue
        resolved_url = _normalize_remote_excel_url(remote_url)
        try:
            logger.info("Fetching remote config workbook #%d from URL...", idx)
            req = urllib.request.Request(
                resolved_url,
                headers={"User-Agent": "ExecutiveJobDigestAgent/2.0"},
            )
            with urllib.request.urlopen(req, timeout=HTTP_TIMEOUT_SECONDS) as resp:
                status = getattr(resp, "status", 200)
                if status != 200:
                    raise ValueError(f"Unexpected HTTP status {status}")
                raw_bytes = resp.read()
            wb = load_workbook(io.BytesIO(raw_bytes), data_only=True)
            for p in _parse_config_workbook(wb, source_label=f"remote_config#{idx}.xlsx"):
                if p.profile_id not in seen_profile_ids:
                    seen_profile_ids.add(p.profile_id)
                    profiles.append(p)
        except Exception as exc:
            logger.warning("Could not load remote config URL #%d (%s).", idx, exc)

    if profiles:
        logger.info(
            "Loaded %d active profile(s) from remote config URL(s): %s",
            len(profiles),
            [p.profile_id for p in profiles],
        )
        return profiles

    # 2. Auto-discover all per-criteria Excel files in config/*.xlsx
    if config_dir.exists() and config_dir.is_dir():
        excel_files = sorted(
            [p for p in config_dir.glob("*.xlsx") if not p.name.startswith("~$")],
            key=_natural_sort_key,
        )
        if excel_files:
            for xlsx_path in excel_files:
                try:
                    wb = load_workbook(xlsx_path, data_only=True)
                    parsed = _parse_config_workbook(
                        wb,
                        default_profile_id=xlsx_path.stem,
                        source_label=f"{config_dir.name}/{xlsx_path.name}",
                    )
                    for p in parsed:
                        if p.profile_id not in seen_profile_ids:
                            seen_profile_ids.add(p.profile_id)
                            profiles.append(p)
                except Exception as exc:
                    logger.warning("Skipping config file %s due to parse error: %s", xlsx_path.name, exc)

            if profiles:
                logger.info(
                    "Auto-discovered %d active profile(s) from %d file(s) in %s/: %s",
                    len(profiles),
                    len(excel_files),
                    config_dir.name,
                    [p.profile_id for p in profiles],
                )
                return profiles
            raise ValueError(f"Found {len(excel_files)} Excel file(s) in {config_dir}, but 0 have Active=YES.")

    # 3. Legacy single-workbook fallback
    if local_excel_path.exists():
        wb = load_workbook(local_excel_path, data_only=True)
        profiles = _parse_config_workbook(wb, source_label=local_excel_path.name)
        if profiles:
            logger.info("Loaded %d active profile(s) from %s.", len(profiles), local_excel_path.name)
            return profiles
        raise ValueError(f"No active (Active=YES) search profiles found in {local_excel_path}")

    logger.warning("No config/*.xlsx found; falling back to legacy single-profile locations.csv mode.")
    return [_build_default_exec_profile(load_active_locations())]


def load_supabase_profiles(
    supabase_client: Any,
    filter_user_email: str = "",
) -> list[SearchProfile]:
    """Load active multi-tenant SearchProfiles from Supabase `jd_job_criteria`."""
    from cloud_backend import parse_locations_json, parse_recipient_list

    user_rows = supabase_client.list_user_profiles(email_filter=filter_user_email)
    email_by_uid: dict[str, str] = {
        str(u.get("id") or ""): str(u.get("email") or "").strip()
        for u in user_rows
        if u.get("id")
    }

    if filter_user_email.strip() and not email_by_uid:
        logger.warning("No Supabase user profile matched TEST_USER_EMAIL='%s'.", filter_user_email)
        return []

    criteria_rows: list[dict[str, Any]] = []
    if filter_user_email.strip():
        for uid in email_by_uid:
            criteria_rows.extend(supabase_client.list_active_criteria_rows(user_id_filter=uid))
    else:
        criteria_rows = supabase_client.list_active_criteria_rows()

    profiles: list[SearchProfile] = []
    for row in criteria_rows:
        cid = str(row.get("id") or "").strip()
        uid = str(row.get("user_id") or "").strip()
        if not (cid and uid):
            continue

        owner_email = email_by_uid.get(uid, "")
        recipients = parse_recipient_list(str(row.get("recipient_emails") or ""), fallback_email=owner_email)
        locations = parse_locations_json(row.get("locations"))
        if not locations:
            logger.warning("Skipping Supabase criteria '%s' (%s) because it has 0 active locations.", row.get("name"), cid)
            continue

        try:
            min_score = max(0, min(99, int(row.get("min_match_score", 80))))
        except (TypeError, ValueError):
            min_score = 80

        try:
            green_thr = max(min_score, min(99, int(row.get("high_relevance_threshold", 85))))
        except (TypeError, ValueError):
            green_thr = max(min_score, 85)

        target_roles = str(row.get("target_roles") or "").strip()
        raw_keywords = str(row.get("search_keywords") or "").strip()
        keywords = [k.strip() for k in re.split(r"[;\n]+", raw_keywords) if k.strip()]
        if not keywords and target_roles:
            top_titles = [t.strip() for t in target_roles.split(",") if t.strip()][:3]
            keywords = [" OR ".join(top_titles)]

        name = str(row.get("name") or f"Criteria {cid[:8]}").strip()
        profiles.append(
            SearchProfile(
                profile_id=f"sb_{cid[:8]}",
                profile_name=name,
                recipients=recipients,
                min_match_score=min_score,
                green_threshold=green_thr,
                target_roles=target_roles,
                excluded_roles=str(row.get("excluded_roles") or "").strip(),
                core_domain_profile=str(row.get("core_domain_profile") or "").strip(),
                negative_filters=str(row.get("negative_filters") or "").strip(),
                search_keywords=keywords,
                comp_format=str(row.get("comp_format") or "").strip()
                or "Monthly Gross in INR Lakhs (e.g., ₹10.0 L – ₹14.2 L/mo)",
                locations=locations,
                source_config="Job Digest Web Portal (Supabase Cloud)",
                user_id=uid,
                criteria_id=cid,
                owner_email=owner_email,
            )
        )

    logger.info(
        "Loaded %d active multi-tenant profile(s) from Supabase across %d user(s).",
        len(profiles),
        len({p.user_id for p in profiles}),
    )
    return profiles


# ---------------------------------------------------------------------------
# SQLite Deduplication & Status Memory (Per-Profile, Zero-Data-Loss Migration)
# ---------------------------------------------------------------------------


def init_db(db_path: Path = DEFAULT_DB_PATH) -> sqlite3.Connection:
    """Initialize SQLite database and transparently migrate legacy single-profile schemas."""
    conn = sqlite3.connect(str(db_path))
    conn.row_factory = sqlite3.Row

    existing_cols = {
        row[1] for row in conn.execute("PRAGMA table_info(seen_jobs)").fetchall()
    }

    if not existing_cols:
        conn.execute(
            """
            CREATE TABLE seen_jobs (
                profile_id TEXT NOT NULL,
                job_key TEXT NOT NULL,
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
                posted_freshness TEXT NOT NULL DEFAULT '',
                status TEXT NOT NULL DEFAULT 'Active',
                closing_date TEXT NOT NULL DEFAULT '',
                last_checked_at TEXT NOT NULL DEFAULT '',
                created_at TEXT NOT NULL,
                PRIMARY KEY (profile_id, job_key)
            )
            """
        )
        conn.commit()
        return conn

    # Migrate v1 schema (job_key PRIMARY KEY without profile_id) -> v2 composite PK (profile_id, job_key)
    if "profile_id" not in existing_cols:
        logger.info("Migrating seen_jobs table in %s to multi-profile schema with expiry status...", db_path.name)
        conn.execute("ALTER TABLE seen_jobs RENAME TO seen_jobs_legacy_v1")
        conn.execute(
            """
            CREATE TABLE seen_jobs (
                profile_id TEXT NOT NULL,
                job_key TEXT NOT NULL,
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
                posted_freshness TEXT NOT NULL DEFAULT '',
                status TEXT NOT NULL DEFAULT 'Active',
                closing_date TEXT NOT NULL DEFAULT '',
                last_checked_at TEXT NOT NULL DEFAULT '',
                created_at TEXT NOT NULL,
                PRIMARY KEY (profile_id, job_key)
            )
            """
        )
        conn.execute(
            """
            INSERT INTO seen_jobs (
                profile_id, job_key, title, organization, region, city,
                match_score, flag, reason, salary_inr, tax_rate, apply_url,
                posted_freshness, status, closing_date, last_checked_at, created_at
            )
            SELECT
                ?, job_key, title, organization, region, city,
                match_score, flag, reason, salary_inr, tax_rate, apply_url,
                '', 'Active', '', '', created_at
            FROM seen_jobs_legacy_v1
            """,
            (DEFAULT_PROFILE_ID,),
        )
        conn.execute("DROP TABLE seen_jobs_legacy_v1")
        conn.commit()
        logger.info("Migration complete; all historic rows preserved under profile '%s'.", DEFAULT_PROFILE_ID)
    else:
        # Ensure any incremental columns exist
        additions = {
            "posted_freshness": "TEXT NOT NULL DEFAULT ''",
            "status": "TEXT NOT NULL DEFAULT 'Active'",
            "closing_date": "TEXT NOT NULL DEFAULT ''",
            "last_checked_at": "TEXT NOT NULL DEFAULT ''",
        }
        for col_name, col_def in additions.items():
            if col_name not in existing_cols:
                conn.execute(f"ALTER TABLE seen_jobs ADD COLUMN {col_name} {col_def}")
        # Rename legacy default profile_id ('exec_it_leadership') -> 'Job_Digest_Criteria#1' safely
        legacy_count = conn.execute(
            "SELECT COUNT(*) FROM seen_jobs WHERE profile_id = ?",
            (LEGACY_DEFAULT_PROFILE_ID,),
        ).fetchone()[0]
        if legacy_count:
            conn.execute(
                "UPDATE OR IGNORE seen_jobs SET profile_id = ? WHERE profile_id = ?",
                (DEFAULT_PROFILE_ID, LEGACY_DEFAULT_PROFILE_ID),
            )
            conn.execute(
                "DELETE FROM seen_jobs WHERE profile_id = ?",
                (LEGACY_DEFAULT_PROFILE_ID,),
            )
            logger.info(
                "Re-linked %d historic rows from '%s' to '%s'.",
                legacy_count,
                LEGACY_DEFAULT_PROFILE_ID,
                DEFAULT_PROFILE_ID,
            )
        conn.commit()

    return conn


def get_seen_job_keys(
    db_path: Path = DEFAULT_DB_PATH,
    profile_id: str = DEFAULT_PROFILE_ID,
) -> set[str]:
    """Return the set of already-seen job keys for a specific profile from SQLite."""
    if not db_path.exists():
        return set()
    conn = init_db(db_path)
    try:
        rows = conn.execute(
            "SELECT job_key FROM seen_jobs WHERE profile_id = ?",
            (profile_id,),
        ).fetchall()
        return {row[0] for row in rows}
    finally:
        conn.close()


def purge_old_sqlite_jobs(
    db_path: Path = DEFAULT_DB_PATH,
    retention_days: int = DEFAULT_PURGE_RETENTION_DAYS,
    dry_run: bool = False,
    now_utc: datetime | None = None,
) -> int:
    """Purge SQLite `seen_jobs` rows older than `retention_days` days."""
    if not db_path.exists():
        return 0
    ref_now = now_utc or datetime.now(timezone.utc)
    cutoff_iso = (ref_now - timedelta(days=int(retention_days))).isoformat(timespec="seconds")
    conn = init_db(db_path)
    try:
        if dry_run:
            row = conn.execute(
                "SELECT COUNT(*) FROM seen_jobs WHERE created_at < ?",
                (cutoff_iso,),
            ).fetchone()
            return int(row[0]) if row else 0

        cursor = conn.execute(
            "DELETE FROM seen_jobs WHERE created_at < ?",
            (cutoff_iso,),
        )
        deleted = int(cursor.rowcount or 0)
        conn.commit()
        if deleted > 0:
            conn.execute("VACUUM")
        return deleted
    finally:
        conn.close()


def maybe_run_monthly_purge(
    *,
    storage_mode: str,
    supabase_client: Any = None,
    db_path: Path = DEFAULT_DB_PATH,
    now_ist: datetime | None = None,
    retention_days: int | None = None,
    force_purge: bool | None = None,
    dry_run: bool = False,
) -> dict[str, Any]:
    """Automatically purge job listings older than 30 days on the 1st of every month (IST)."""
    ref_ist = now_ist or datetime.now(IST)
    if retention_days is None:
        try:
            retention_days = max(1, int(os.getenv("PURGE_RETENTION_DAYS", str(DEFAULT_PURGE_RETENTION_DAYS))))
        except ValueError:
            retention_days = DEFAULT_PURGE_RETENTION_DAYS
    if force_purge is None:
        force_purge = os.getenv("FORCE_PURGE", "false").strip().lower() in ("1", "true", "yes")

    should_run = (ref_ist.day == MONTHLY_PURGE_DAY_IST) or force_purge
    if not should_run:
        logger.info(
            "Monthly purge skipped (today is day %d IST; runs automatically on day %d of each month).",
            ref_ist.day,
            MONTHLY_PURGE_DAY_IST,
        )
        return {"ran": False, "purged_count": 0, "retention_days": retention_days}

    ref_utc = ref_ist.astimezone(timezone.utc)
    if storage_mode == "supabase" and supabase_client is not None:
        count = supabase_client.purge_old_tracked_jobs(
            retention_days=retention_days,
            dry_run=dry_run,
            now_utc=ref_utc,
        )
        target_label = "Supabase jd_tracked_jobs"
    else:
        count = purge_old_sqlite_jobs(
            db_path=db_path,
            retention_days=retention_days,
            dry_run=dry_run,
            now_utc=ref_utc,
        )
        target_label = f"SQLite {db_path.name}"

    action_word = "would purge (DRY_RUN)" if dry_run else "purged"
    logger.info(
        "Monthly retention purge (%s): %s %d job record(s) older than %d days.",
        target_label,
        action_word,
        count,
        retention_days,
    )
    return {"ran": True, "purged_count": count, "retention_days": retention_days, "target": target_label}


def _format_first_seen_label(created_raw: str) -> str:
    try:
        dt = datetime.fromisoformat(created_raw).astimezone(IST)
        return f"First seen {dt.strftime('%d %b %Y')}"
    except ValueError:
        return "Previously scouted"


def _row_to_job_dict(row: sqlite3.Row) -> dict[str, Any]:
    created_raw = str(row["created_at"] or "")
    freshness = str(row["posted_freshness"] or "").strip() or _format_first_seen_label(created_raw)
    return {
        "profile_id": row["profile_id"],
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
        "posted_freshness": freshness,
        "status": row["status"] or STATUS_ACTIVE,
        "closing_date": row["closing_date"] or "",
        "last_checked_at": row["last_checked_at"] or "",
        "created_at": created_raw,
    }


def get_qualifying_jobs_for_profile(
    profile: SearchProfile,
    db_path: Path = DEFAULT_DB_PATH,
    include_expired: bool = True,
    lookback_days: int = 0,
) -> list[dict[str, Any]]:
    """Query all qualifying (> min_match_score) jobs stored for a profile."""
    if not db_path.exists():
        return []

    conn = init_db(db_path)
    try:
        clauses = ["profile_id = ?", "match_score > ?"]
        params: list[Any] = [profile.profile_id, profile.min_match_score]

        if not include_expired:
            clauses.append("status != ?")
            params.append(STATUS_EXPIRED)

        if lookback_days > 0:
            cutoff_iso = (datetime.now(timezone.utc) - timedelta(days=lookback_days)).isoformat(timespec="seconds")
            clauses.append("created_at >= ?")
            params.append(cutoff_iso)

        sql = f"""
            SELECT profile_id, job_key, title, organization, region, city,
                   match_score, flag, reason, salary_inr, tax_rate, apply_url,
                   posted_freshness, status, closing_date, last_checked_at, created_at
            FROM seen_jobs
            WHERE {' AND '.join(clauses)}
            ORDER BY
                CASE status
                    WHEN 'Active' THEN 0
                    WHEN 'About to Expire' THEN 1
                    WHEN 'Expired' THEN 2
                    ELSE 3
                END ASC,
                match_score DESC,
                created_at DESC,
                organization ASC
        """
        rows = conn.execute(sql, params).fetchall()
    finally:
        conn.close()

    return [_row_to_job_dict(r) for r in rows]


def get_consolidated_relevant_jobs(
    db_path: Path = DEFAULT_DB_PATH,
    lookback_days: int | None = None,
    profile: SearchProfile | None = None,
) -> list[dict[str, Any]]:
    """Return all open (Active / About to Expire) qualifying jobs for consolidated fallback emails."""
    if lookback_days is None:
        try:
            lookback_days = int(os.getenv("CONSOLIDATED_LOOKBACK_DAYS", "30"))
        except ValueError:
            lookback_days = 30
    resolved_profile = profile or _build_default_exec_profile()
    jobs = get_qualifying_jobs_for_profile(
        profile=resolved_profile,
        db_path=db_path,
        include_expired=False,
        lookback_days=lookback_days,
    )
    for job in jobs:
        job["posted_freshness"] = _format_first_seen_label(job.get("created_at", ""))
    return jobs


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


def determine_flag(
    match_score: int,
    min_match_score: int = 80,
    green_threshold: int = 85,
) -> str:
    """Deterministically assign 4-tier flag from integer match_score (0-100)."""
    if match_score > green_threshold:
        return "GREEN"
    if match_score > min_match_score:
        return "ORANGE"
    if match_score >= 40:
        return "GREY"
    return "RED"


def filter_delta_and_persist(
    jobs: list[dict[str, Any]],
    db_path: Path = DEFAULT_DB_PATH,
    conn: sqlite3.Connection | None = None,
    profile: SearchProfile | None = None,
) -> tuple[list[dict[str, Any]], dict[str, int]]:
    """Deduplicate jobs against SQLite per profile, persist all net-new roles, and return qualifying delta."""
    resolved_profile = profile or _build_default_exec_profile()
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
            row[0]
            for row in cursor.execute(
                "SELECT job_key FROM seen_jobs WHERE profile_id = ?",
                (resolved_profile.profile_id,),
            ).fetchall()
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
            flag = determine_flag(
                score,
                min_match_score=resolved_profile.min_match_score,
                green_threshold=resolved_profile.green_threshold,
            )
            job["profile_id"] = resolved_profile.profile_id
            job["job_key"] = job_key
            job["flag"] = flag
            job["status"] = job.get("status") or STATUS_ACTIVE
            job["closing_date"] = job.get("closing_date") or ""
            job["last_checked_at"] = now_utc
            job["created_at"] = now_utc

            rows_to_insert.append(
                (
                    resolved_profile.profile_id,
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
                    job.get("posted_freshness", ""),
                    job["status"],
                    job["closing_date"],
                    now_utc,
                    now_utc,
                )
            )

            stats[f"new_{flag.lower()}"] += 1
            if score > resolved_profile.min_match_score:
                email_candidates.append(job)

        if rows_to_insert:
            cursor.executemany(
                """
                INSERT OR IGNORE INTO seen_jobs (
                    profile_id, job_key, title, organization, region, city,
                    match_score, flag, reason, salary_inr, tax_rate, apply_url,
                    posted_freshness, status, closing_date, last_checked_at, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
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


def filter_delta_and_persist_supabase(
    jobs: list[dict[str, Any]],
    supabase_client: Any,
    profile: SearchProfile,
    dry_run: bool = False,
) -> tuple[list[dict[str, Any]], dict[str, int]]:
    """Deduplicate jobs against Supabase `jd_tracked_jobs`, insert net-new rows, return qualifying delta."""
    from cloud_backend import flag_to_relevance_tier

    stats = {
        "total_scouted": len(jobs),
        "duplicates_skipped": 0,
        "new_green": 0,
        "new_orange": 0,
        "new_grey": 0,
        "new_red": 0,
    }
    email_candidates: list[dict[str, Any]] = []
    existing_keys = supabase_client.get_seen_job_keys(profile.criteria_id)
    batch_seen_keys: set[str] = set()
    now_utc = datetime.now(timezone.utc).isoformat(timespec="seconds")

    rows_to_insert: list[dict[str, Any]] = []
    for job in jobs:
        job_key = build_job_key(job["organization"], job["title"], job["city"])
        if not job_key.replace("|", "") or job_key in existing_keys or job_key in batch_seen_keys:
            stats["duplicates_skipped"] += 1
            continue

        batch_seen_keys.add(job_key)
        score = int(job["match_score"])
        flag = determine_flag(
            score,
            min_match_score=profile.min_match_score,
            green_threshold=profile.green_threshold,
        )
        job["profile_id"] = profile.profile_id
        job["job_key"] = job_key
        job["flag"] = flag
        job["status"] = job.get("status") or STATUS_ACTIVE
        job["closing_date"] = job.get("closing_date") or ""
        job["last_checked_at"] = now_utc
        job["created_at"] = now_utc

        rows_to_insert.append(
            {
                "user_id": profile.user_id,
                "criteria_id": profile.criteria_id,
                "job_key": job_key,
                "title": job["title"],
                "organization": job["organization"],
                "region": job["region"],
                "city": job["city"],
                "match_score": score,
                "relevance_tier": flag_to_relevance_tier(flag),
                "status": job["status"],
                "closing_date": job["closing_date"],
                "reason": job["reason"],
                "salary_estimate": job["salary_inr"],
                "tax_rate": job["tax_rate"],
                "apply_url": job["apply_url"],
                "posted_freshness": job.get("posted_freshness", ""),
                "first_seen_at": now_utc,
                "last_checked_at": now_utc,
            }
        )

        stats[f"new_{flag.lower()}"] += 1
        if score > profile.min_match_score:
            email_candidates.append(job)

    if rows_to_insert and not dry_run:
        supabase_client.upsert_tracked_jobs(rows_to_insert)
    elif rows_to_insert and dry_run:
        logger.info("[%s] DRY_RUN: skipping Supabase insert of %d job(s).", profile.profile_id, len(rows_to_insert))

    email_candidates.sort(
        key=lambda item: (-int(item["match_score"]), item["organization"].lower(), item["title"].lower())
    )
    return email_candidates, stats


def get_consolidated_relevant_jobs_supabase(
    profile: SearchProfile,
    supabase_client: Any,
    lookback_days: int | None = None,
) -> list[dict[str, Any]]:
    """Return open (Active / About to Expire) qualifying jobs from Supabase for consolidated fallback."""
    if lookback_days is None:
        try:
            lookback_days = int(os.getenv("CONSOLIDATED_LOOKBACK_DAYS", "30"))
        except ValueError:
            lookback_days = 30
    jobs = supabase_client.get_qualifying_jobs(
        criteria_id=profile.criteria_id,
        profile_id=profile.profile_id,
        min_match_score=profile.min_match_score,
        include_expired=False,
        lookback_days=lookback_days,
    )
    for job in jobs:
        job["posted_freshness"] = _format_first_seen_label(job.get("created_at", ""))
    return jobs


# ---------------------------------------------------------------------------
# Live Job Posting Expiry Status Checker (Active / About to Expire / Expired)
# ---------------------------------------------------------------------------


def _parse_iso_date(date_str: str) -> date | None:
    if not date_str:
        return None
    try:
        return date.fromisoformat(date_str[:10])
    except ValueError:
        return None


def _evaluate_expiry_from_dates(
    created_at_iso: str,
    closing_date_str: str = "",
    today_utc: date | None = None,
) -> str:
    """Compute Active / About to Expire / Expired using hybrid closing-date + 14-day age rule."""
    today = today_utc or datetime.now(timezone.utc).date()

    closing = _parse_iso_date(closing_date_str)
    if closing is not None:
        days_left = (closing - today).days
        if days_left < 0:
            return STATUS_EXPIRED
        if days_left <= ABOUT_TO_EXPIRE_CLOSING_DAYS:
            return STATUS_ABOUT_TO_EXPIRE
        return STATUS_ACTIVE

    created = _parse_iso_date(created_at_iso)
    if created is not None:
        age_days = (today - created).days
        if age_days >= ABOUT_TO_EXPIRE_AGE_DAYS:
            return STATUS_ABOUT_TO_EXPIRE

    return STATUS_ACTIVE


def check_single_posting_status(
    apply_url: str,
    created_at_iso: str,
    existing_closing_date: str = "",
    today_utc: date | None = None,
) -> tuple[str, str]:
    """Check a live job URL to determine (status, closing_date).

    Returns:
        Tuple of (status in {'Active', 'About to Expire', 'Expired'}, closing_date YYYY-MM-DD or '').
    """
    today = today_utc or datetime.now(timezone.utc).date()
    closing_date_str = existing_closing_date.strip()

    if not _is_http_url(apply_url):
        return _evaluate_expiry_from_dates(created_at_iso, closing_date_str, today_utc=today), closing_date_str

    headers = {
        "User-Agent": (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
            "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
        ),
        "Accept-Language": "en-US,en;q=0.9",
    }
    req = urllib.request.Request(apply_url, headers=headers)

    try:
        with urllib.request.urlopen(req, timeout=EXPIRY_CHECK_TIMEOUT_SECONDS) as resp:
            http_status = getattr(resp, "status", 200)
            final_url = (resp.geturl() or apply_url).lower()
            body = resp.read(160_000).decode("utf-8", errors="ignore")
    except urllib.error.HTTPError as exc:
        if exc.code in (404, 410):
            return STATUS_EXPIRED, closing_date_str
        # 429 / 403 / 5xx are transient rate-limit or bot-wall responses — fall back to age rule safely
        return _evaluate_expiry_from_dates(created_at_iso, closing_date_str, today_utc=today), closing_date_str
    except Exception:
        return _evaluate_expiry_from_dates(created_at_iso, closing_date_str, today_utc=today), closing_date_str

    if http_status in (404, 410):
        return STATUS_EXPIRED, closing_date_str

    # Detect closed/removed job pages
    if any(pat.search(body) for pat in EXPIRED_PAGE_PATTERNS):
        return STATUS_EXPIRED, closing_date_str

    # LinkedIn sometimes redirects removed job views back to generic /jobs/search
    if "linkedin.com/jobs/view/" in apply_url.lower() and "/jobs/view/" not in final_url and "/jobs/search" in final_url:
        return STATUS_EXPIRED, closing_date_str

    # Extract Schema.org validThrough or explicit deadline if published on the page
    vt_match = VALID_THROUGH_PATTERN.search(body) or EXPLICIT_CLOSING_DATE_PATTERN.search(body)
    if vt_match:
        closing_date_str = vt_match.group(1)

    status = _evaluate_expiry_from_dates(created_at_iso, closing_date_str, today_utc=today)
    return status, closing_date_str


def check_and_update_job_statuses(
    profile: SearchProfile,
    db_path: Path = DEFAULT_DB_PATH,
) -> dict[str, int]:
    """Re-verify live portal status for all non-expired qualifying jobs of a profile."""
    if not db_path.exists():
        return {"checked": 0, "active": 0, "about_to_expire": 0, "expired": 0}

    conn = init_db(db_path)
    counts = {"checked": 0, "active": 0, "about_to_expire": 0, "expired": 0}
    now_utc = datetime.now(timezone.utc).isoformat(timespec="seconds")

    try:
        rows = conn.execute(
            """
            SELECT job_key, apply_url, created_at, closing_date, status
            FROM seen_jobs
            WHERE profile_id = ? AND match_score > ? AND status != ?
            ORDER BY created_at DESC
            """,
            (profile.profile_id, profile.min_match_score, STATUS_EXPIRED),
        ).fetchall()

        updates: list[tuple[str, str, str, str, str]] = []
        for row in rows:
            new_status, new_closing = check_single_posting_status(
                apply_url=row["apply_url"],
                created_at_iso=row["created_at"],
                existing_closing_date=row["closing_date"] or "",
            )
            counts["checked"] += 1
            if new_status == STATUS_EXPIRED:
                counts["expired"] += 1
            elif new_status == STATUS_ABOUT_TO_EXPIRE:
                counts["about_to_expire"] += 1
            else:
                counts["active"] += 1

            updates.append((new_status, new_closing, now_utc, profile.profile_id, row["job_key"]))
            time.sleep(0.25)

        if updates:
            conn.executemany(
                """
                UPDATE seen_jobs
                SET status = ?, closing_date = ?, last_checked_at = ?
                WHERE profile_id = ? AND job_key = ?
                """,
                updates,
            )
            conn.commit()
    finally:
        conn.close()

    logger.info(
        "[%s] Live status check complete | checked=%d | active=%d | about_to_expire=%d | expired=%d",
        profile.profile_id,
        counts["checked"],
        counts["active"],
        counts["about_to_expire"],
        counts["expired"],
    )
    return counts


def check_and_update_job_statuses_supabase(
    profile: SearchProfile,
    supabase_client: Any,
    dry_run: bool = False,
) -> dict[str, int]:
    """Re-verify live portal status for non-expired qualifying jobs stored in Supabase."""
    counts = {"checked": 0, "active": 0, "about_to_expire": 0, "expired": 0}
    now_utc = datetime.now(timezone.utc).isoformat(timespec="seconds")

    rows = supabase_client.get_non_expired_qualifying_jobs(
        criteria_id=profile.criteria_id,
        min_match_score=profile.min_match_score,
    )
    for row in rows:
        new_status, new_closing = check_single_posting_status(
            apply_url=str(row.get("apply_url") or ""),
            created_at_iso=str(row.get("first_seen_at") or ""),
            existing_closing_date=str(row.get("closing_date") or ""),
        )
        counts["checked"] += 1
        if new_status == STATUS_EXPIRED:
            counts["expired"] += 1
        elif new_status == STATUS_ABOUT_TO_EXPIRE:
            counts["about_to_expire"] += 1
        else:
            counts["active"] += 1

        if not dry_run:
            supabase_client.update_tracked_job_status(
                criteria_id=profile.criteria_id,
                job_key=str(row.get("job_key") or ""),
                status=new_status,
                closing_date=new_closing,
                last_checked_at=now_utc,
            )
        time.sleep(0.25)

    logger.info(
        "[%s] Live status check complete (Supabase) | checked=%d | active=%d | about_to_expire=%d | expired=%d",
        profile.profile_id,
        counts["checked"],
        counts["active"],
        counts["about_to_expire"],
        counts["expired"],
    )
    return counts


# ---------------------------------------------------------------------------
# Per-Profile Formatted Excel Tracker Exporter (output/<profile_id>_jobs.xlsx)
# ---------------------------------------------------------------------------


RELEVANCE_LABELS = {
    "GREEN": "High Relevance",
    "ORANGE": "Medium Relevance",
    "GREY": "Borderline",
    "RED": "Low Relevance",
}


def relevance_label(flag: str) -> str:
    """Map internal tier code to human-readable relevance label."""
    return RELEVANCE_LABELS.get(str(flag or "").strip().upper(), str(flag or ""))


def build_profile_excel_bytes(
    profile: SearchProfile,
    jobs: list[dict[str, Any]],
) -> bytes:
    """Render a formatted multi-tab Excel tracker (.xlsx) in memory for a profile's qualifying jobs."""
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
    from openpyxl.utils import get_column_letter

    wb = Workbook()
    ws = wb.active
    ws.title = "Job Listings"

    headers = [
        "Date_Added",
        "Status",
        "Match_%",
        "Relevance",
        "Job_Title",
        "Organization",
        "Region",
        "City",
        "Comp_Estimate",
        "Eff_Tax_Rate",
        "Domain_Fit_Reason",
        "Apply_URL",
        "Closing_Date",
        "Last_Checked",
    ]
    ws.append(headers)

    header_fill = PatternFill(start_color="0F172A", end_color="0F172A", fill_type="solid")
    header_font = Font(name="Calibri", size=11, bold=True, color="FFFFFF")
    body_font = Font(name="Calibri", size=10.5, color="0F172A")
    link_font = Font(name="Calibri", size=10.5, color="1D4ED8", underline="single")
    thin_side = Side(style="thin", color="CBD5E1")
    border = Border(left=thin_side, right=thin_side, top=thin_side, bottom=thin_side)

    status_styles = {
        STATUS_ACTIVE: (
            PatternFill(start_color="DCFCE7", end_color="DCFCE7", fill_type="solid"),
            Font(name="Calibri", size=10.5, bold=True, color="166534"),
        ),
        STATUS_ABOUT_TO_EXPIRE: (
            PatternFill(start_color="FEF3C7", end_color="FEF3C7", fill_type="solid"),
            Font(name="Calibri", size=10.5, bold=True, color="92400E"),
        ),
        STATUS_EXPIRED: (
            PatternFill(start_color="FEE2E2", end_color="FEE2E2", fill_type="solid"),
            Font(name="Calibri", size=10.5, bold=True, color="991B1B"),
        ),
    }
    relevance_styles = {
        "High Relevance": (
            PatternFill(start_color="DCFCE7", end_color="DCFCE7", fill_type="solid"),
            Font(name="Calibri", size=10.5, bold=True, color="166534"),
        ),
        "Medium Relevance": (
            PatternFill(start_color="FFEDD5", end_color="FFEDD5", fill_type="solid"),
            Font(name="Calibri", size=10.5, bold=True, color="9A3412"),
        ),
        "Low Relevance": (
            PatternFill(start_color="FEE2E2", end_color="FEE2E2", fill_type="solid"),
            Font(name="Calibri", size=10.5, bold=True, color="991B1B"),
        ),
    }

    for job in jobs:
        try:
            date_added = datetime.fromisoformat(job["created_at"]).astimezone(IST).strftime("%Y-%m-%d")
        except ValueError:
            date_added = str(job.get("created_at", ""))[:10]

        try:
            last_checked = (
                datetime.fromisoformat(job["last_checked_at"]).astimezone(IST).strftime("%Y-%m-%d %H:%M IST")
                if job.get("last_checked_at")
                else ""
            )
        except ValueError:
            last_checked = str(job.get("last_checked_at", ""))

        ws.append(
            [
                date_added,
                job.get("status", STATUS_ACTIVE),
                int(job["match_score"]),
                relevance_label(job["flag"]),
                job["title"],
                job["organization"],
                job["region"],
                job["city"],
                job["salary_inr"],
                job["tax_rate"],
                job["reason"],
                job["apply_url"],
                job.get("closing_date", ""),
                last_checked,
            ]
        )

    ws.freeze_panes = "A2"
    ws.auto_filter.ref = ws.dimensions

    for cell in ws[1]:
        cell.fill = header_fill
        cell.font = header_font
        cell.alignment = Alignment(horizontal="left", vertical="center", wrap_text=True)
        cell.border = border
    ws.row_dimensions[1].height = 28

    for row_idx in range(2, ws.max_row + 1):
        for cell in ws[row_idx]:
            cell.font = body_font
            cell.alignment = Alignment(horizontal="left", vertical="top", wrap_text=True)
            cell.border = border

        # Style Status cell (col 2)
        status_cell = ws.cell(row=row_idx, column=2)
        status_val = str(status_cell.value or STATUS_ACTIVE)
        if status_val in status_styles:
            status_cell.fill, status_cell.font = status_styles[status_val]
            status_cell.alignment = Alignment(horizontal="center", vertical="top")

        # Center Match_% cell (col 3)
        score_cell = ws.cell(row=row_idx, column=3)
        score_cell.alignment = Alignment(horizontal="center", vertical="top")
        score_cell.number_format = '0"%"'

        # Style Relevance cell (col 4)
        rel_cell = ws.cell(row=row_idx, column=4)
        rel_val = str(rel_cell.value or "")
        if rel_val in relevance_styles:
            rel_cell.fill, rel_cell.font = relevance_styles[rel_val]
            rel_cell.alignment = Alignment(horizontal="center", vertical="top")

        # Make Apply_URL clickable hyperlink (col 12)
        url_cell = ws.cell(row=row_idx, column=12)
        url_val = str(url_cell.value or "").strip()
        if _is_http_url(url_val):
            url_cell.hyperlink = url_val
            url_cell.font = link_font

    col_widths = {
        1: 14,
        2: 18,
        3: 11,
        4: 18,
        5: 38,
        6: 28,
        7: 16,
        8: 20,
        9: 22,
        10: 14,
        11: 50,
        12: 44,
        13: 14,
        14: 20,
    }
    for col_idx, width in col_widths.items():
        ws.column_dimensions[get_column_letter(col_idx)].width = width

    # Summary Tab
    ws_sum = wb.create_sheet(title="Summary")
    now_ist_str = datetime.now(IST).strftime("%Y-%m-%d %H:%M IST")
    active_count = sum(1 for j in jobs if j.get("status") == STATUS_ACTIVE)
    about_count = sum(1 for j in jobs if j.get("status") == STATUS_ABOUT_TO_EXPIRE)
    expired_count = sum(1 for j in jobs if j.get("status") == STATUS_EXPIRED)
    high_count = sum(1 for j in jobs if int(j["match_score"]) > profile.green_threshold)
    medium_count = len(jobs) - high_count

    ws_sum.append(["Metric", "Value"])
    summary_rows = [
        ("Profile ID", profile.profile_id),
        ("Profile Name", profile.profile_name),
        ("Recipient Email(s)", ", ".join(profile.recipients) or "Default GMAIL_USER"),
        ("Qualifying Match Threshold", f">{profile.min_match_score}% (High Relevance >{profile.green_threshold}%, Medium Relevance {profile.orange_floor}–{profile.green_threshold}%)"),
        ("Total Qualifying Roles Tracked", len(jobs)),
        ("High Relevance Roles", high_count),
        ("Medium Relevance Roles", medium_count),
        ("Active Roles", active_count),
        ("About to Expire Roles", about_count),
        ("Expired Roles", expired_count),
        ("Active Target Locations", format_locations_inline(profile.locations)),
        ("Last Updated", now_ist_str),
    ]
    for k, v in summary_rows:
        ws_sum.append([k, v])

    for cell in ws_sum[1]:
        cell.fill = header_fill
        cell.font = header_font
        cell.border = border
    for r in range(2, ws_sum.max_row + 1):
        for cell in ws_sum[r]:
            cell.font = body_font
            cell.alignment = Alignment(horizontal="left", vertical="top", wrap_text=True)
            cell.border = border
    ws_sum.column_dimensions["A"].width = 30
    ws_sum.column_dimensions["B"].width = 75

    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def export_profile_excel(
    profile: SearchProfile,
    db_path: Path = DEFAULT_DB_PATH,
    output_dir: Path = DEFAULT_OUTPUT_DIR,
    jobs: list[dict[str, Any]] | None = None,
) -> Path:
    """Export all qualifying (> min_match_score) jobs for a profile to a formatted Excel workbook on disk."""
    output_dir.mkdir(parents=True, exist_ok=True)
    excel_path = profile.output_excel_path(output_dir)
    resolved_jobs = (
        jobs
        if jobs is not None
        else get_qualifying_jobs_for_profile(profile=profile, db_path=db_path, include_expired=True, lookback_days=0)
    )
    excel_bytes = build_profile_excel_bytes(profile=profile, jobs=resolved_jobs)
    excel_path.write_bytes(excel_bytes)
    logger.info("[%s] Exported %d qualifying roles to %s.", profile.profile_id, len(resolved_jobs), excel_path)
    return excel_path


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


# Per-run in-memory LinkedIn scrape cache shared across all multi-tenant users/criteria
# Key: (region_lower, hub_lower, keywords_lower) -> list of raw job dicts
_LINKEDIN_SCRAPE_CACHE: dict[tuple[str, str, str], list[dict[str, str]]] = {}


def clear_scrape_cache() -> None:
    """Reset the shared per-run LinkedIn scrape cache, remote geo cache, and fetched page cache."""
    _LINKEDIN_SCRAPE_CACHE.clear()
    _REMOTE_GEO_CACHE.clear()
    _POSTING_PAGE_TEXT_CACHE.clear()


def _normalize_geo_token(text: str) -> str:
    """Map a single country/city/macro-region string to a canonical geo code, or ''."""
    cleaned = re.sub(r"\s+", " ", (text or "").strip().lower()).strip(".,;:()[]{}")
    if not cleaned:
        return ""
    if cleaned in GEO_ALIAS_TO_CODE:
        return GEO_ALIAS_TO_CODE[cleaned]
    for alias in sorted(GEO_ALIAS_TO_CODE, key=len, reverse=True):
        if len(alias) <= 2:
            if re.search(rf"\b{re.escape(alias)}\b", cleaned):
                return GEO_ALIAS_TO_CODE[alias]
        elif re.search(rf"\b{re.escape(alias)}\b", cleaned):
            return GEO_ALIAS_TO_CODE[alias]
    return ""


def extract_profile_allowed_geos(profile: SearchProfile) -> set[str]:
    """Derive the set of canonical country/region codes allowed by a user's configured locations."""
    allowed: set[str] = set()
    for region, hubs in (profile.locations or {}).items():
        reg_clean = str(region or "").strip()
        if reg_clean.lower() != "remote":
            code = _normalize_geo_token(reg_clean)
            if code and code != "WORLDWIDE":
                allowed.add(code)
                if code in MACRO_GEO_EXPANSION:
                    allowed.update(MACRO_GEO_EXPANSION[code])
        for hub in hubs or []:
            hub_str = str(hub or "").strip()
            for part in re.split(r"[/,;()\-]+", hub_str):
                token = part.strip()
                if not token:
                    continue
                code = _normalize_geo_token(token)
                if code and code != "WORLDWIDE":
                    allowed.add(code)
                    if code in MACRO_GEO_EXPANSION:
                        allowed.update(MACRO_GEO_EXPANSION[code])
    return allowed


def is_geo_eligible_for_profile(restricted_geos: set[str], allowed_geos: set[str]) -> bool:
    """Return True if a remote posting's geo restriction is compatible with the user's configured locations.

    - Unrestricted (`empty`) or `WORLDWIDE` postings are always eligible.
    - Otherwise, at least one country/macro-region permitted by the posting must overlap `allowed_geos`.
    """
    if not restricted_geos or "WORLDWIDE" in restricted_geos:
        return True
    if not allowed_geos:
        return False

    expanded_restricted: set[str] = set()
    for code in restricted_geos:
        expanded_restricted.add(code)
        if code in MACRO_GEO_EXPANSION:
            expanded_restricted.update(MACRO_GEO_EXPANSION[code])
    return bool(expanded_restricted & allowed_geos)


def _extract_jsonld_applicant_geos(html_body: str) -> set[str]:
    """Extract canonical geo codes from Schema.org JobPosting `applicantLocationRequirements` JSON-LD."""
    geos: set[str] = set()

    def _walk(obj: Any) -> None:
        if isinstance(obj, list):
            for item in obj:
                _walk(item)
            return
        if not isinstance(obj, dict):
            return
        req = obj.get("applicantLocationRequirements")
        if req is not None:
            items = req if isinstance(req, list) else [req]
            for entry in items:
                raw_name = entry.get("name") if isinstance(entry, dict) else entry
                if isinstance(raw_name, str) and raw_name.strip():
                    code = _normalize_geo_token(raw_name)
                    if code:
                        geos.add(code)
        for val in obj.values():
            if isinstance(val, (dict, list)):
                _walk(val)

    for match in JSON_LD_SCRIPT_PATTERN.finditer(html_body or ""):
        raw_json = match.group(1).strip()
        if not raw_json or "applicantLocationRequirements" not in raw_json:
            continue
        try:
            parsed = json.loads(raw_json)
            _walk(parsed)
        except Exception:
            continue
    return geos


def _extract_text_geo_restrictions(text: str) -> set[str]:
    """Extract explicit geo-restriction codes from visible posting text or snippet."""
    cleaned = html.unescape(text or "")
    geos: set[str] = set()

    if GEO_WORLDWIDE_PATTERN.search(cleaned):
        geos.add("WORLDWIDE")

    for pat in (GEO_ONLY_PATTERN, GEO_REMOTE_TAG_PATTERN, GEO_RESIDENCY_PATTERN):
        for match in pat.finditer(cleaned):
            code = _normalize_geo_token(match.group("geo"))
            if code:
                geos.add(code)

    if GEO_WORK_AUTH_US_PATTERN.search(cleaned):
        geos.add("US")

    # Explicit single-country restriction overrides generic "worldwide" words elsewhere on the page
    if "WORLDWIDE" in geos and len(geos) > 1:
        geos.discard("WORLDWIDE")
    return geos


_US_STATE_CODE_RE = re.compile(
    r",\s*(?:AL|AK|AZ|AR|CA|CO|CT|DE|FL|GA|HI|ID|IL|IN|IA|KS|KY|LA|ME|MD|MA|MI|MN|MS|MO|MT|NE|NV|NH|NJ|NM|NY|NC|ND|OH|OK|OR|PA|RI|SC|SD|TN|TX|UT|VT|VA|WA|WV|WI|WY|DC)\b"
)


def _extract_structured_location_geo(location_detail: str) -> set[str]:
    """Extract geo codes from a short structured portal location label (e.g., LinkedIn card location)."""
    loc = (location_detail or "").strip()
    if not loc or "unverified remote" in loc.lower():
        return set()
    geos = _extract_text_geo_restrictions(loc)
    if geos:
        return geos
    if _US_STATE_CODE_RE.search(loc):
        return {"US"}
    code = _normalize_geo_token(loc)
    if code and code != "WORLDWIDE":
        return {code}
    return set()


def _format_geo_restriction_label(geos: set[str]) -> str:
    """Format a concise human-readable geo-eligibility label from canonical codes."""
    if not geos:
        return ""
    if "WORLDWIDE" in geos:
        return "Worldwide / Global Remote"
    names = sorted({GEO_CODE_DISPLAY_NAME.get(c, c) for c in geos})
    if len(names) == 1:
        return f"{names[0]} only"
    return ", ".join(names[:3]) + " only"


US_SKEWED_REMOTE_HOSTS = ("himalayas.app", "weworkremotely.com", "remotive.com")


def _lookup_himalayas_api_geos(apply_url: str, title: str = "") -> tuple[set[str], bool]:
    """Query Himalayas' official public JSON search API to read exact `locationRestrictions`.

    Returns:
        `(restricted_geos, verified)` where `verified=True` if the exact posting was found in the API.
        An empty `locationRestrictions` array in Himalayas means genuinely Worldwide (`{'WORLDWIDE'}`).
    """
    target_path = urllib.parse.urlparse(apply_url).path.rstrip("/").lower()
    if not target_path:
        return set(), False

    # Derive a concise search term from the title or URL slug
    slug = target_path.rsplit("/", 1)[-1].replace("-", " ").strip()
    query_text = re.sub(r"[^a-zA-Z0-9\s]+", " ", (title or slug)).strip()
    query_words = query_text.split()[:6]
    if not query_words:
        return set(), False
    q_str = " ".join(query_words)

    api_url = f"https://himalayas.app/jobs/api/search?q={urllib.parse.quote(q_str)}"
    req = urllib.request.Request(
        api_url,
        headers={"User-Agent": "JobDigestAgent/2.0", "Accept": "application/json"},
    )
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            data = json.loads(resp.read().decode("utf-8", errors="ignore"))
        jobs = data.get("jobs", []) if isinstance(data, dict) else []
        for entry in jobs:
            if not isinstance(entry, dict):
                continue
            guid = str(entry.get("guid") or "").strip()
            app_link = str(entry.get("applicationLink") or "").strip()
            cand_paths = {
                urllib.parse.urlparse(guid).path.rstrip("/").lower(),
                urllib.parse.urlparse(app_link).path.rstrip("/").lower(),
            }
            if target_path not in cand_paths:
                continue
            # Cache description/excerpt text from Himalayas API for mandatory language filtering (zero extra HTTP calls)
            api_desc = " ".join(
                str(entry.get(k) or "") for k in ("title", "excerpt", "description") if entry.get(k)
            )
            if api_desc.strip():
                clean_desc = re.sub(r"<[^>]+>", " ", api_desc)
                clean_desc = re.sub(r"\s+", " ", html.unescape(clean_desc)).strip()
                _POSTING_PAGE_TEXT_CACHE[apply_url.split("?")[0].rstrip("/").lower()] = clean_desc[:45_000]
            restrictions = entry.get("locationRestrictions")
            if isinstance(restrictions, list):
                if not restrictions:
                    return {"WORLDWIDE"}, True
                codes: set[str] = set()
                for loc_name in restrictions:
                    code = _normalize_geo_token(str(loc_name or ""))
                    if code:
                        codes.add(code)
                if codes:
                    return codes, True
                # Named restriction not in our alias table (e.g., Brazil / Japan) -> preserve raw country token
                raw_codes = {str(loc_name).strip().upper() for loc_name in restrictions if str(loc_name).strip()}
                return raw_codes, True
    except Exception as exc:
        logger.debug("Himalayas API geo lookup skipped for %s: %s", apply_url, exc)
    return set(), False


def inspect_remote_posting_geo(
    apply_url: str,
    title: str = "",
    snippet: str = "",
    location_detail: str = "",
    fetch_live: bool = True,
) -> tuple[set[str], str]:
    """Inspect snippet + official API / live posting page to detect country restrictions on Remote jobs.

    Returns:
        `(restricted_geos, human_label)` where empty `restricted_geos` means unverified/unknown,
        `{'WORLDWIDE'}` means verified worldwide, and specific country codes mean restricted to those countries.
    """
    combined_quick = f"{title} | {snippet}"
    quick_geos = _extract_text_geo_restrictions(combined_quick)
    if not quick_geos:
        quick_geos = _extract_structured_location_geo(location_detail)
    if quick_geos and "WORLDWIDE" not in quick_geos:
        return quick_geos, _format_geo_restriction_label(quick_geos)

    url_norm = (apply_url or "").strip()
    if not fetch_live or not _is_http_url(url_norm):
        return quick_geos, _format_geo_restriction_label(quick_geos)

    cache_key = url_norm.split("?")[0].rstrip("/").lower()
    if cache_key in _REMOTE_GEO_CACHE:
        cached_geos, cached_label = _REMOTE_GEO_CACHE[cache_key]
        return set(cached_geos), cached_label

    detected: set[str] = set()

    # 1. For Himalayas.app, use their official public JSON API for exact `locationRestrictions`
    if "himalayas.app" in cache_key:
        api_geos, verified = _lookup_himalayas_api_geos(url_norm, title=title)
        if verified:
            label = _format_geo_restriction_label(api_geos)
            _REMOTE_GEO_CACHE[cache_key] = (set(api_geos), label)
            return api_geos, label

    headers = {
        "User-Agent": (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
            "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
        ),
        "Accept-Language": "en-US,en;q=0.9",
    }
    try:
        req = urllib.request.Request(url_norm, headers=headers)
        with urllib.request.urlopen(req, timeout=8) as resp:
            body = resp.read(180_000).decode("utf-8", errors="ignore")

        # 2. Prefer structured Schema.org applicantLocationRequirements if published
        visible = re.sub(r"<(script|style)[^>]*>[\s\S]*?</\1>", " ", body, flags=re.IGNORECASE)
        visible = re.sub(r"<[^>]+>", " ", visible)
        visible = re.sub(r"\s+", " ", html.unescape(visible)).strip()
        _POSTING_PAGE_TEXT_CACHE[cache_key] = visible[:45_000]

        jsonld_geos = _extract_jsonld_applicant_geos(body)
        if jsonld_geos:
            detected = jsonld_geos
        else:
            # 3. Scan explicit restriction phrases on the live page
            detected = _extract_text_geo_restrictions(visible[:45_000])
    except Exception as exc:
        logger.debug("Live remote geo-check skipped for %s: %s", url_norm, exc)

    final_geos = detected or quick_geos
    label = _format_geo_restriction_label(final_geos)
    _REMOTE_GEO_CACHE[cache_key] = (set(final_geos), label)
    return final_geos, label


def filter_remote_postings_by_geo(
    postings: list[dict[str, str]],
    profile: SearchProfile,
    fetch_live: bool = True,
) -> tuple[list[dict[str, str]], int]:
    """Filter out Remote postings restricted to countries/regions outside the user's configured locations."""
    allowed_geos = extract_profile_allowed_geos(profile)
    kept: list[dict[str, str]] = []
    filtered_out = 0

    for item in postings:
        is_remote_item = str(item.get("region") or "").strip().lower() == "remote"
        if not is_remote_item:
            kept.append(item)
            continue

        apply_url = str(item.get("apply_url") or "")
        restricted_geos, geo_label = inspect_remote_posting_geo(
            apply_url=apply_url,
            title=item.get("title", ""),
            snippet=item.get("snippet", ""),
            location_detail=item.get("location_detail", ""),
            fetch_live=fetch_live,
        )

        # Fail-closed on US-skewed remote boards (Himalayas/WWR/Remotive) when country eligibility couldn't be verified
        # and the user did NOT configure USA in their locations.
        is_us_skewed_board = any(host in apply_url.lower() for host in US_SKEWED_REMOTE_HOSTS)
        if not restricted_geos and is_us_skewed_board and "US" not in allowed_geos:
            filtered_out += 1
            logger.info(
                "[%s] Filtered unverified remote-board role '%s' (%s) — could not confirm non-US eligibility.",
                profile.profile_id,
                item.get("title", ""),
                item.get("source", ""),
            )
            continue

        if not is_geo_eligible_for_profile(restricted_geos, allowed_geos):
            filtered_out += 1
            logger.info(
                "[%s] Filtered non-eligible Remote role '%s' (%s) — detected '%s' (allowed=%s).",
                profile.profile_id,
                item.get("title", ""),
                item.get("source", ""),
                geo_label,
                sorted(allowed_geos) or ["Worldwide-only"],
            )
            continue

        updated = dict(item)
        if geo_label:
            updated["location_detail"] = f"Remote ({geo_label})"
            updated["remote_geo_verified"] = geo_label
        else:
            updated["location_detail"] = f"Remote (unverified country scope · {item.get('source', 'Web')})"
        kept.append(updated)

    return kept, filtered_out


def extract_profile_requested_languages(profile: SearchProfile) -> set[str]:
    """Return any non-English languages explicitly requested positively in the user's target profile."""
    positive_blob = " ".join(
        [
            profile.target_roles or "",
            profile.core_domain_profile or "",
            " ".join(profile.search_keywords or []),
        ]
    ).lower()
    requested: set[str] = set()
    for alias, canonical in LOCAL_LANGUAGE_ALIASES.items():
        if re.search(rf"\b{re.escape(alias)}\b", positive_blob):
            requested.add(canonical)
    return requested


def detect_mandatory_local_languages(title: str = "", body_text: str = "") -> set[str]:
    """Detect non-English local languages explicitly required as mandatory/fluent/native.

    Optional/preferred mentions (e.g., 'Arabic is a plus', 'German preferred') are ignored.
    """
    found: set[str] = set()

    clean_title = html.unescape(title or "")
    for pat in LANG_TITLE_PATTERNS:
        for m in pat.finditer(clean_title):
            canon = LOCAL_LANGUAGE_ALIASES.get(m.group("lang").strip().lower())
            if canon:
                found.add(canon)

    clean_body = html.unescape(body_text or "")
    if clean_body:
        for pat in LANG_MANDATORY_PATTERNS:
            for m in pat.finditer(clean_body):
                win_start = max(0, m.start() - 25)
                win_end = min(len(clean_body), m.end() + 45)
                window = clean_body[win_start:win_end]
                if LANG_OPTIONAL_CUE_RE.search(window):
                    continue
                canon = LOCAL_LANGUAGE_ALIASES.get(m.group("lang").strip().lower())
                if canon:
                    found.add(canon)

        for nat_pat, canon_lang in NATIVE_MANDATORY_LANG_PATTERNS:
            if nat_pat.search(clean_body):
                found.add(canon_lang)

    return found


def _fetch_posting_visible_text(apply_url: str, title: str = "") -> str:
    """Fetch and cache visible page text for a posting URL (reusing Himalayas API or HTTP cache)."""
    url_norm = (apply_url or "").strip()
    if not _is_http_url(url_norm):
        return ""
    cache_key = url_norm.split("?")[0].rstrip("/").lower()
    if cache_key in _POSTING_PAGE_TEXT_CACHE:
        return _POSTING_PAGE_TEXT_CACHE[cache_key]

    if "himalayas.app" in cache_key:
        _lookup_himalayas_api_geos(url_norm, title=title)
        if cache_key in _POSTING_PAGE_TEXT_CACHE:
            return _POSTING_PAGE_TEXT_CACHE[cache_key]

    headers = {
        "User-Agent": (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
            "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
        ),
        "Accept-Language": "en-US,en;q=0.9",
    }
    visible = ""
    try:
        req = urllib.request.Request(url_norm, headers=headers)
        with urllib.request.urlopen(req, timeout=8) as resp:
            body = resp.read(180_000).decode("utf-8", errors="ignore")
        visible = re.sub(r"<(script|style)[^>]*>[\s\S]*?</\1>", " ", body, flags=re.IGNORECASE)
        visible = re.sub(r"<[^>]+>", " ", visible)
        visible = re.sub(r"\s+", " ", html.unescape(visible)).strip()[:45_000]
    except Exception as exc:
        logger.debug("Posting language page fetch skipped for %s: %s", url_norm, exc)

    _POSTING_PAGE_TEXT_CACHE[cache_key] = visible
    return visible


def filter_postings_by_mandatory_language(
    postings: list[dict[str, str]],
    profile: SearchProfile,
    fetch_live: bool = True,
) -> tuple[list[dict[str, str]], int]:
    """Filter out postings (onsite or remote) requiring a mandatory non-English local language."""
    requested_langs = extract_profile_requested_languages(profile)
    kept: list[dict[str, str]] = []
    filtered_out = 0

    for item in postings:
        title = str(item.get("title") or "")
        snippet = str(item.get("snippet") or "")
        apply_url = str(item.get("apply_url") or "")

        # 1. Fast check on title + snippet
        langs = detect_mandatory_local_languages(title=title, body_text=snippet)

        # 2. If not already flagged, check cached or live posting page description
        if not langs and fetch_live and _is_http_url(apply_url):
            page_text = _fetch_posting_visible_text(apply_url, title=title)
            if page_text:
                langs = detect_mandatory_local_languages(title=title, body_text=page_text)

        disallowed = langs - requested_langs
        if disallowed:
            filtered_out += 1
            logger.info(
                "[%s] Filtered mandatory local-language role '%s' (%s) — requires %s.",
                profile.profile_id,
                title,
                item.get("source", ""),
                ", ".join(sorted(disallowed)),
            )
            continue

        kept.append(item)

    return kept, filtered_out


def extract_profile_declared_nationalities(profile: SearchProfile) -> set[str]:
    """Return any nationality/citizenship codes explicitly declared by the user in their profile."""
    blob = " ".join(
        [
            profile.target_roles or "",
            profile.core_domain_profile or "",
            " ".join(profile.search_keywords or []),
        ]
    ).lower()
    declared: set[str] = set()
    for alias, code in NATIONALITY_ALIAS_TO_CODE.items():
        if re.search(rf"\b{re.escape(alias)}\s+(?:national|citizen|passport)\b", blob):
            declared.add(code)
    return declared


CITIZEN_EXCL_ALLOW_RE = re.compile(r"\[Allow\s+Citizen/Local-Only\]", re.IGNORECASE)
CITIZEN_EXCL_ENABLE_RE = re.compile(
    r"\[Exclude\s+Foreign\s+Citizen/Local-Only(?:;\s*Home:\s*(?P<home>[^\]]+))?\]",
    re.IGNORECASE,
)

HOME_COUNTRY_TO_CODES: dict[str, set[str]] = {
    "india": {"IN"},
    "uae": {"AE"},
    "united arab emirates": {"AE"},
    "saudi arabia": {"SA"},
    "ksa": {"SA"},
    "usa": {"US"},
    "us": {"US"},
    "united states": {"US"},
    "uk": {"UK"},
    "united kingdom": {"UK"},
    "singapore": {"SG"},
    "australia": {"AU"},
    "eu": {"EU", "DE", "NL", "FR", "CH", "AT", "BE", "LU", "IE", "ES", "IT", "PT", "PL", "SE"},
    "europe": {"EU", "DE", "NL", "FR", "CH", "AT", "BE", "LU", "IE", "ES", "IT", "PT", "PL", "SE"},
    "other": set(),
}


def parse_citizenship_exclusion_config(profile: SearchProfile) -> tuple[bool, set[str], str]:
    """Parse per-criteria Citizen/Local-Only exclusion setting and Home Country from `negative_filters`.

    Returns:
        `(enabled, allowed_home_codes, home_label)`.
        - Enabled by default with Home = India unless `[Allow Citizen/Local-Only]` is set.
        - Also honors any nationality explicitly declared in `target_roles` / `core_domain_profile`.
    """
    neg = str(profile.negative_filters or "")
    if CITIZEN_EXCL_ALLOW_RE.search(neg):
        return False, set(), ""

    home_label = "India"
    home_codes: set[str] = {"IN"}
    m = CITIZEN_EXCL_ENABLE_RE.search(neg)
    if m and m.group("home"):
        raw_home = m.group("home").strip()
        home_label = raw_home
        home_codes = set(HOME_COUNTRY_TO_CODES.get(raw_home.lower(), set()))
        if not home_codes and raw_home.lower() != "other":
            mapped = NATIONALITY_ALIAS_TO_CODE.get(raw_home.lower())
            if mapped:
                home_codes = {mapped}

    # Union with any nationality explicitly declared positively in profile text
    home_codes.update(extract_profile_declared_nationalities(profile))
    return True, home_codes, home_label


def detect_citizenship_restriction(
    title: str = "",
    body_text: str = "",
    region: str = "",
) -> tuple[str, str]:
    """Detect whether a posting is restricted to citizens/nationals of a country (e.g., Saudi/UAE nationals, Local only).

    Returns:
        `(restriction_code, human_label)` or `('', '')` if open to international/expat applicants.
    """
    combined = html.unescape(f"{title or ''}\n{body_text or ''}")
    if not combined.strip():
        return "", ""

    reg_low = str(region or "").strip().lower()
    region_code = NATIONALITY_ALIAS_TO_CODE.get(reg_low, "")

    # 1. Explicit GCC nationalization quota programs (Saudization, Emiratisation, Qatarization, etc.)
    for pat, label in CITIZEN_QUOTA_PROGRAM_PATTERNS:
        if pat.search(combined):
            code = "SA" if "Saudi" in label else "AE" if "UAE" in label else "QA" if "Qatari" in label else "OM" if "Omani" in label else "KW" if "Kuwaiti" in label else "BH"
            return code, label

    # 2. Explicit "<Country/Demonym> Nationals/Citizens Only" phrases
    for pat in CITIZEN_NATIONAL_PATTERNS:
        m = pat.search(combined)
        if not m:
            continue
        raw_nat = m.group("nat").strip().lower().rstrip("s")
        code = NATIONALITY_ALIAS_TO_CODE.get(raw_nat) or NATIONALITY_ALIAS_TO_CODE.get(m.group("nat").strip().lower(), region_code or "LOCAL")
        pretty = m.group("nat").strip().title()
        return code, f"{pretty} Nationals/Citizens Only"

    # 3. Generic "Citizens only" / "Nationals only" / "Local nationals only"
    gm = GENERIC_CITIZEN_ONLY_RE.search(combined)
    if gm:
        return region_code or "LOCAL", f"Citizens/Nationals Only ({gm.group(0).strip()})"

    # 4. "Local only" / "Locals only" / "Local candidates only" — mapped to the posting's region code
    #    so Home Country postings (e.g., India for an India citizen) remain allowed while foreign ones are excluded!
    lm = LOCAL_ONLY_EXPAT_HUB_RE.search(combined)
    if lm:
        if reg_low in LOCAL_ONLY_CITIZEN_REGIONS or not reg_low:
            reg_label = region.strip() or "Country"
            return region_code or "LOCAL", f"{reg_label} — Local/Citizens Only ({lm.group(0).strip()})"
        if region_code:
            return region_code, f"{region.strip()} — Local Candidates Only ({lm.group(0).strip()})"

    return "", ""


def filter_postings_by_citizenship_restriction(
    postings: list[dict[str, str]],
    profile: SearchProfile,
    fetch_live: bool = True,
) -> tuple[list[dict[str, str]], int]:
    """Filter out foreign citizen/local-only postings according to the criteria's exclusion setting & Home Country."""
    enabled, home_codes, home_label = parse_citizenship_exclusion_config(profile)
    if not enabled:
        return list(postings), 0

    kept: list[dict[str, str]] = []
    filtered_out = 0

    for item in postings:
        title = str(item.get("title") or "")
        snippet = str(item.get("snippet") or "")
        region = str(item.get("region") or "")
        apply_url = str(item.get("apply_url") or "")

        # 1. Fast check on title + snippet
        code, label = detect_citizenship_restriction(title=title, body_text=snippet, region=region)

        # 2. Reuse cached or live posting page text (zero extra HTTP calls when already fetched)
        if not code and fetch_live and _is_http_url(apply_url):
            page_text = _fetch_posting_visible_text(apply_url, title=title)
            if page_text:
                code, label = detect_citizenship_restriction(title=title, body_text=page_text, region=region)

        if code and code not in home_codes:
            filtered_out += 1
            logger.info(
                "[%s] Filtered foreign citizen/local-only role '%s' (%s) — %s (home=%s).",
                profile.profile_id,
                title,
                item.get("source", ""),
                label,
                home_label or "None",
            )
            continue

        kept.append(item)

    return kept, filtered_out


def _fetch_linkedin_hub_jobs(
    region: str,
    hub: str,
    search_keywords: list[str],
    scrape_cache: dict[tuple[str, str, str], list[dict[str, str]]] | None = None,
) -> list[dict[str, str]]:
    """Fetch last-7-days postings for a target hub from LinkedIn public guest search (with shared cache)."""
    cache = _LINKEDIN_SCRAPE_CACHE if scrape_cache is None else scrape_cache
    is_remote = region.strip().lower() == "remote"
    primary_city = hub.split("/")[0].strip()
    country_hint = LINKEDIN_REGION_HINTS.get(region.strip().lower(), region.strip())

    # For Remote hubs, query Worldwide AND any specific country named in the hub label (e.g. "India-Eligible Remote")
    location_params: list[str] = []
    if is_remote:
        hub_geo_code = _normalize_geo_token(hub)
        if hub_geo_code and hub_geo_code != "WORLDWIDE":
            country_name = GEO_CODE_DISPLAY_NAME.get(hub_geo_code, "")
            if country_name:
                location_params.append(LINKEDIN_REGION_HINTS.get(country_name.lower(), country_name))
        location_params.append("Worldwide")
    else:
        location_params.append(f"{primary_city}, {country_hint}")

    queries = search_keywords[:3] if search_keywords else ["Director of IT", "Head of IT"]
    if is_remote:
        queries = [q if "remote" in q.lower() else f"{q} Remote" for q in queries]

    collected: list[dict[str, str]] = []
    headers = {
        "User-Agent": (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
            "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
        ),
        "Accept-Language": "en-US,en;q=0.9",
    }

    for location_param in location_params:
        for keywords in queries:
            cache_key = (location_param.lower(), keywords.strip().lower(), "remote" if is_remote else "onsite")
            if cache_key in cache:
                for cached_item in cache[cache_key]:
                    copied = dict(cached_item)
                    copied["region"] = region
                    copied["city"] = hub
                    collected.append(copied)
                continue

            query_params: dict[str, Any] = {
                "keywords": keywords,
                "location": location_param,
                "f_TPR": "r604800",  # Strictly posted within the last 7 days
                "start": 0,
            }
            if is_remote:
                query_params["f_WT"] = "2"

            url = f"https://www.linkedin.com/jobs-guest/jobs/api/seeMoreJobPostings/search?{urllib.parse.urlencode(query_params)}"
            req = urllib.request.Request(url, headers=headers)
            hits: list[dict[str, str]] = []
            try:
                with urllib.request.urlopen(req, timeout=12) as resp:
                    body = resp.read().decode("utf-8", errors="ignore")
                hits = _parse_linkedin_search_html(body, region=region, hub=hub)
            except Exception as exc:
                logger.debug("LinkedIn public query skipped for %s (%s): %s", hub, keywords, exc)
            cache[cache_key] = [dict(h) for h in hits]
            collected.extend(hits)
            time.sleep(0.35)

    return collected


# Direct Corporate ATS boards queried across every region (Fortune 500 & direct employer career sites)
DIRECT_ATS_PORTAL_CLAUSE = (
    "(site:myworkdayjobs.com OR site:greenhouse.io OR site:lever.co "
    "OR site:jobs.ashbyhq.com OR site:icims.com OR site:taleo.net)"
)

# Regional secondary portal groups (split into compact clauses so search engines return deep results)
REGIONAL_PORTAL_CLAUSES: dict[str, list[str]] = {
    # Gulf / Middle East — Naukrigulf, Michael Page UAE/KSA, Hays UAE, Foundit Gulf, eFinancialCareers, Bayt, GulfTalent
    "uae": [
        "(site:naukrigulf.com OR site:michaelpage.ae OR site:bayt.com)",
        "(site:hays.ae OR site:founditgulf.com OR site:efinancialcareers.ae)",
        "(site:robertwalters.ae OR site:gulftalent.com)",
    ],
    "united arab emirates": [
        "(site:naukrigulf.com OR site:michaelpage.ae OR site:bayt.com)",
        "(site:hays.ae OR site:founditgulf.com OR site:efinancialcareers.ae)",
        "(site:robertwalters.ae OR site:gulftalent.com)",
    ],
    "saudi arabia": [
        "(site:naukrigulf.com OR site:michaelpage.ae OR site:michaelpage.com.sa OR site:bayt.com)",
        "(site:hays.ae OR site:founditgulf.com OR site:efinancialcareers.ae OR site:gulftalent.com)",
    ],
    "ksa": [
        "(site:naukrigulf.com OR site:michaelpage.ae OR site:michaelpage.com.sa OR site:bayt.com)",
        "(site:hays.ae OR site:founditgulf.com OR site:efinancialcareers.ae)",
    ],
    "qatar": [
        "(site:naukrigulf.com OR site:michaelpage.ae OR site:bayt.com OR site:gulftalent.com)",
        "(site:hays.ae OR site:founditgulf.com OR site:efinancialcareers.ae)",
    ],
    "kuwait": [
        "(site:naukrigulf.com OR site:michaelpage.ae OR site:bayt.com OR site:founditgulf.com)",
        "(site:hays.ae OR site:gulftalent.com OR site:efinancialcareers.ae)",
    ],
    "oman": [
        "(site:naukrigulf.com OR site:michaelpage.ae OR site:bayt.com OR site:founditgulf.com)",
        "(site:hays.ae OR site:gulftalent.com)",
    ],
    "bahrain": [
        "(site:naukrigulf.com OR site:michaelpage.ae OR site:bayt.com OR site:founditgulf.com)",
        "(site:hays.ae OR site:efinancialcareers.ae)",
    ],
    "middle east": [
        "(site:naukrigulf.com OR site:michaelpage.ae OR site:bayt.com OR site:gulftalent.com)",
        "(site:hays.ae OR site:founditgulf.com OR site:efinancialcareers.ae)",
    ],
    "gcc": [
        "(site:naukrigulf.com OR site:michaelpage.ae OR site:bayt.com OR site:gulftalent.com)",
        "(site:hays.ae OR site:founditgulf.com OR site:efinancialcareers.ae)",
    ],
    # India — Michael Page India (.co.in + .in), Naukri, IIMJobs, Foundit, Hirist, Instahyre, Indeed, Robert Walters
    "india": [
        "(site:michaelpage.co.in OR site:michaelpage.in OR site:naukri.com)",
        "(site:iimjobs.com OR site:foundit.in OR site:hirist.tech OR site:instahyre.com)",
        "(site:indeed.co.in OR site:robertwalters.co.in)",
    ],
    # Europe — Dedicated Michael Page Europe sites + Hays, Reed, Totaljobs, eFinancialCareers, Welcome to the Jungle
    "uk": [
        "(site:michaelpage.co.uk OR site:hays.co.uk OR site:robertwalters.co.uk)",
        "(site:reed.co.uk OR site:totaljobs.com OR site:efinancialcareers.co.uk OR site:welcometothejungle.com)",
        "(site:uk.indeed.com)",
    ],
    "united kingdom": [
        "(site:michaelpage.co.uk OR site:hays.co.uk OR site:robertwalters.co.uk)",
        "(site:reed.co.uk OR site:totaljobs.com OR site:efinancialcareers.co.uk OR site:welcometothejungle.com)",
    ],
    "germany": [
        "(site:michaelpage.de OR site:hays.de OR site:robertwalters.de)",
        "(site:stepstone.de OR site:efinancialcareers.de OR site:welcometothejungle.com OR site:de.indeed.com)",
    ],
    "switzerland": [
        "(site:michaelpage.ch OR site:hays.ch OR site:jobs.ch OR site:robertwalters.ch)",
        "(site:efinancialcareers.ch OR site:welcometothejungle.com)",
    ],
    "netherlands": [
        "(site:michaelpage.nl OR site:hays.nl OR site:robertwalters.nl OR site:nl.indeed.com)",
        "(site:welcometothejungle.com OR site:efinancialcareers.com)",
    ],
    "france": [
        "(site:michaelpage.fr OR site:hays.fr OR site:robertwalters.fr)",
        "(site:welcometothejungle.com OR site:fr.indeed.com OR site:efinancialcareers.com)",
    ],
    "belgium": [
        "(site:michaelpage.be OR site:robertwalters.be OR site:be.indeed.com OR site:welcometothejungle.com)",
    ],
    "luxembourg": [
        "(site:jobs.lu OR site:michaelpage.be OR site:michaelpage.lu OR site:robertwalters.lu OR site:efinancialcareers.com)",
    ],
    "austria": [
        "(site:michaelpage.at OR site:hays.at OR site:karriere.at OR site:michaelpage.de OR site:michaelpage.ch)",
    ],
    "ireland": [
        "(site:michaelpage.ie OR site:robertwalters.ie OR site:ie.indeed.com OR site:efinancialcareers.co.uk)",
    ],
    "spain": [
        "(site:michaelpage.es OR site:robertwalters.es OR site:es.indeed.com OR site:welcometothejungle.com)",
    ],
    "italy": [
        "(site:michaelpage.it OR site:robertwalters.it OR site:it.indeed.com)",
    ],
    "portugal": [
        "(site:michaelpage.pt OR site:robertwalters.pt OR site:pt.indeed.com)",
    ],
    "poland": [
        "(site:michaelpage.pl OR site:robertwalters.pl OR site:pl.indeed.com)",
    ],
    "sweden": [
        "(site:michaelpage.se OR site:se.indeed.com OR site:michaelpage.nl)",
    ],
    "europe": [
        "(site:michaelpage.co.uk OR site:michaelpage.de OR site:michaelpage.nl OR site:michaelpage.ch)",
        "(site:michaelpage.fr OR site:michaelpage.be OR site:michaelpage.es OR site:michaelpage.it)",
        "(site:michaelpage.ie OR site:michaelpage.at OR site:michaelpage.pl OR site:michaelpage.se OR site:michaelpage.pt)",
        "(site:hays.co.uk OR site:hays.de OR site:reed.co.uk OR site:totaljobs.com OR site:efinancialcareers.co.uk OR site:welcometothejungle.com)",
    ],
    "eu": [
        "(site:michaelpage.de OR site:michaelpage.nl OR site:michaelpage.fr OR site:michaelpage.be)",
        "(site:michaelpage.es OR site:michaelpage.it OR site:michaelpage.ie OR site:michaelpage.at OR site:michaelpage.pl OR site:michaelpage.se)",
        "(site:hays.de OR site:welcometothejungle.com OR site:efinancialcareers.com)",
    ],
    # APAC & Other Major Hubs
    "singapore": [
        "(site:michaelpage.com.sg OR site:robertwalters.com.sg OR site:sg.indeed.com OR site:efinancialcareers.com)",
    ],
    "australia": [
        "(site:michaelpage.com.au OR site:robertwalters.com.au OR site:au.indeed.com)",
    ],
    # Global / Remote — Dedicated global remote boards + Michael Page + Naukrigulf
    "remote": [
        "(site:weworkremotely.com OR site:remotive.com OR site:himalayas.app)",
        "(site:michaelpage.co.uk OR site:michaelpage.de OR site:michaelpage.nl OR site:michaelpage.co.in OR site:michaelpage.ae OR site:naukrigulf.com)",
    ],
}

DEFAULT_SECONDARY_PORTAL_CLAUSES: list[str] = [
    "(site:indeed.com OR site:michaelpage.com OR site:robertwalters.com)",
]


def _detect_portal_source_label(url: str) -> str:
    """Return a clean human-readable source portal name for a secondary job URL."""
    lower = (url or "").lower()
    portal_labels = (
        ("naukrigulf.com", "Naukrigulf"),
        ("naukri.com", "Naukri"),
        ("iimjobs.com", "IIMJobs"),
        ("founditgulf.com", "Foundit Gulf"),
        ("foundit.in", "Foundit India"),
        ("hirist.tech", "Hirist"),
        ("instahyre.com", "Instahyre"),
        ("bayt.com", "Bayt"),
        ("gulftalent.com", "GulfTalent"),
        ("michaelpage.co.in", "Michael Page India"),
        ("michaelpage.in", "Michael Page India"),
        ("michaelpage.ae", "Michael Page UAE"),
        ("michaelpage.com.sa", "Michael Page KSA"),
        ("michaelpage.co.uk", "Michael Page UK"),
        ("michaelpage.de", "Michael Page Germany"),
        ("michaelpage.ch", "Michael Page Switzerland"),
        ("michaelpage.nl", "Michael Page Netherlands"),
        ("michaelpage.fr", "Michael Page France"),
        ("michaelpage.be", "Michael Page Belgium"),
        ("michaelpage.lu", "Michael Page Luxembourg"),
        ("michaelpage.at", "Michael Page Austria"),
        ("michaelpage.ie", "Michael Page Ireland"),
        ("michaelpage.es", "Michael Page Spain"),
        ("michaelpage.it", "Michael Page Italy"),
        ("michaelpage.pt", "Michael Page Portugal"),
        ("michaelpage.pl", "Michael Page Poland"),
        ("michaelpage.se", "Michael Page Sweden"),
        ("michaelpage.com.sg", "Michael Page Singapore"),
        ("michaelpage.com.au", "Michael Page Australia"),
        ("michaelpage.", "Michael Page"),
        ("hays.ae", "Hays UAE"),
        ("hays.co.uk", "Hays UK"),
        ("hays.de", "Hays Germany"),
        ("hays.ch", "Hays Switzerland"),
        ("hays.nl", "Hays Netherlands"),
        ("hays.fr", "Hays France"),
        ("hays.at", "Hays Austria"),
        ("hays.", "Hays"),
        ("reed.co.uk", "Reed UK"),
        ("totaljobs.com", "Totaljobs UK"),
        ("efinancialcareers.ae", "eFinancialCareers UAE"),
        ("efinancialcareers.co.uk", "eFinancialCareers UK"),
        ("efinancialcareers.ch", "eFinancialCareers CH"),
        ("efinancialcareers.de", "eFinancialCareers DE"),
        ("efinancialcareers.", "eFinancialCareers"),
        ("welcometothejungle.com", "Welcome to the Jungle"),
        ("weworkremotely.com", "We Work Remotely"),
        ("remotive.com", "Remotive"),
        ("himalayas.app", "Himalayas"),
        ("robertwalters.", "Robert Walters"),
        ("jobs.ch", "Jobs.ch"),
        ("jobs.lu", "Jobs.lu"),
        ("karriere.at", "Karriere.at"),
        ("stepstone.", "StepStone"),
        ("indeed.", "Indeed"),
        ("myworkdayjobs.com", "Workday"),
        ("greenhouse.io", "Greenhouse"),
        ("lever.co", "Lever"),
        ("smartrecruiters.com", "SmartRecruiters"),
        ("jobs.ashbyhq.com", "Ashby"),
        ("icims.com", "iCIMS"),
        ("taleo.net", "Oracle Taleo"),
        ("linkedin.com", "LinkedIn"),
    )
    for marker, label in portal_labels:
        if marker in lower:
            return label
    return "Web Portal"


def build_secondary_portal_queries(profile: SearchProfile) -> list[tuple[str, str, str]]:
    """Build targeted secondary job-portal + direct corporate ATS queries across configured regions & hubs."""
    base_kw = profile.search_keywords[0] if profile.search_keywords else profile.target_roles[:80]
    allowed_geos = extract_profile_allowed_geos(profile)
    queries: list[tuple[str, str, str]] = []

    for region, hubs in profile.locations.items():
        if not hubs:
            continue
        reg_key = region.strip().lower()
        clauses = list(REGIONAL_PORTAL_CLAUSES.get(reg_key, DEFAULT_SECONDARY_PORTAL_CLAUSES))
        clauses.append(DIRECT_ATS_PORTAL_CLAUSE)
        neg_geo_clause = ""
        if reg_key == "remote":
            remote_terms = ['"Worldwide"', '"Anywhere"']
            for cfg_region in profile.locations:
                if str(cfg_region or "").strip().lower() != "remote":
                    label = str(cfg_region).strip()
                    quoted = f'"{label}"'
                    if quoted not in remote_terms and len(remote_terms) < 5:
                        remote_terms.append(quoted)
            hub_clause = " OR ".join(remote_terms)
            if "US" not in allowed_geos:
                neg_geo_clause = ' -"United States only" -"US only" -"USA only"'
        else:
            hub_clause = " OR ".join(f'"{h.split("/")[0].strip()}"' for h in hubs[:3])

        for portal_clause in clauses:
            q = f"({base_kw}) ({hub_clause}) {portal_clause}{neg_geo_clause}"
            queries.append((region, hubs[0], q))

    return queries


def _fetch_secondary_portal_jobs(profile: SearchProfile) -> list[dict[str, str]]:
    """Supplement LinkedIn results with DDGS web search across regional secondary portals."""
    try:
        from ddgs import DDGS
    except ImportError:
        return []

    queries = build_secondary_portal_queries(profile)
    results_out: list[dict[str, str]] = []
    try:
        with DDGS() as ddgs:
            for region, default_hub, query in queries:
                try:
                    hits = ddgs.text(query, timelimit="w", max_results=8)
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
                    if "/vacancies/?" in lower_href or "-jobs-in-" in lower_href or lower_href.endswith("/salaries"):
                        continue
                    portal_label = _detect_portal_source_label(href)
                    is_remote_region = region.strip().lower() == "remote"
                    loc_detail = (
                        f"Unverified Remote ({portal_label})"
                        if is_remote_region
                        else f"{default_hub}, {region}"
                    )
                    results_out.append(
                        {
                            "title": title,
                            "organization": "",
                            "region": region,
                            "city": default_hub,
                            "location_detail": loc_detail,
                            "posted_freshness": f"Last 7 days · {portal_label}",
                            "apply_url": href,
                            "snippet": snippet[:350],
                            "source": portal_label,
                        }
                    )
    except Exception as exc:
        logger.debug("Secondary DDGS scout skipped: %s", exc)

    return results_out


def _compile_phrase_patterns(csv_phrases: str) -> list[re.Pattern[str]]:
    """Compile comma/semicolon-separated role phrases into word-boundary regexes."""
    patterns: list[re.Pattern[str]] = []
    for raw in re.split(r"[,;]+", csv_phrases or ""):
        cleaned = re.sub(r"\([^)]*\)", "", raw).strip()
        if not cleaned or len(cleaned) < 2:
            continue
        escaped = re.escape(cleaned).replace(r"\ ", r"\s+")
        patterns.append(re.compile(rf"\b{escaped}\b", re.IGNORECASE))
    return patterns


def collect_live_web_postings(
    profile: SearchProfile,
    seen_keys: set[str] | None = None,
) -> list[dict[str, str]]:
    """Collect, deduplicate, and prioritize real last-7-days postings for a profile."""
    seen_keys = seen_keys or set()
    raw_postings: list[dict[str, str]] = []

    for region, hubs in profile.locations.items():
        for hub in hubs:
            hub_hits = _fetch_linkedin_hub_jobs(region, hub, profile.search_keywords)
            raw_postings.extend(hub_hits)

    secondary_hits = _fetch_secondary_portal_jobs(profile)
    raw_postings.extend(secondary_hits)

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

    target_pats = _compile_phrase_patterns(profile.target_roles)
    excluded_pats = _compile_phrase_patterns(profile.excluded_roles)

    def _priority_rank(entry: dict[str, str]) -> tuple[int, int]:
        title = entry.get("title", "")
        matches_target = any(p.search(title) for p in target_pats)
        matches_excluded = any(p.search(title) for p in excluded_pats) and not matches_target
        return (0 if (matches_target and not matches_excluded) else 1, 0 if entry.get("source") == "LinkedIn" else 1)

    unique_postings.sort(key=_priority_rank)
    capped = unique_postings[:MAX_CANDIDATES_FOR_LLM]
    verified_capped, geo_filtered = filter_remote_postings_by_geo(capped, profile, fetch_live=True)
    verified_capped, lang_filtered = filter_postings_by_mandatory_language(verified_capped, profile, fetch_live=True)
    verified_capped, citizen_filtered = filter_postings_by_citizenship_restriction(verified_capped, profile, fetch_live=True)
    logger.info(
        "[%s] Collected %d raw postings (%d unique unseen); filtered %d geo-restricted remote, %d mandatory-language, %d citizen/local-only; sending %d to Gemini.",
        profile.profile_id,
        len(raw_postings),
        len(unique_postings),
        geo_filtered,
        lang_filtered,
        citizen_filtered,
        len(verified_capped),
    )
    return verified_capped


# ---------------------------------------------------------------------------
# Gemini Prompt Builder, Response Validation & Flagging
# ---------------------------------------------------------------------------


def build_scouting_prompt(
    active_locations_or_profile: SearchProfile | dict[str, list[str]] | str,
    live_postings: list[dict[str, str]] | None = None,
) -> str:
    """Build the structured prompt dynamically from a SearchProfile (or legacy locations dict)."""
    if isinstance(active_locations_or_profile, SearchProfile):
        profile = active_locations_or_profile
        locations_block = format_locations_for_prompt(profile.locations)
    elif isinstance(active_locations_or_profile, dict):
        profile = _build_default_exec_profile(active_locations_or_profile)
        locations_block = format_locations_for_prompt(active_locations_or_profile)
    else:
        profile = _build_default_exec_profile()
        locations_block = str(active_locations_or_profile).strip()

    today_ist = datetime.now(IST).strftime("%Y-%m-%d")

    if live_postings is not None:
        postings_json = json.dumps(live_postings, ensure_ascii=False, indent=2)
        source_section = f"""You are a retained-search analyst evaluating REAL, LIVE job postings collected today ({today_ist}) from the last 7 days for the search profile: **{profile.profile_name}**.

## LIVE COLLECTED JOB POSTINGS TO EVALUATE
Evaluate ONLY the real postings listed below. Do NOT invent, fabricate, or alter URLs. Preserve the exact `apply_url` and `posted_freshness` from each input posting. Skip non-job pages if any appear, and evaluate up to 25 of the most relevant/notable postings (including clear GREEN/ORANGE matches as well as GREY/RED examples so they can be logged to prevent re-evaluation).

```json
{postings_json}
```"""
    else:
        source_section = f"""You are a retained-search analyst scouting live, real job postings published within the LAST 7 DAYS (relative to today: {today_ist}) using Google Search for the search profile: **{profile.profile_name}**.

## SEARCH SOURCES & FRESHNESS
Search live job postings posted within the last 7 days across LinkedIn, Indeed, Naukri, Naukrigulf, Bayt, Michael Page, Robert Walters, Jobs.ch, Jobs.lu, and corporate career portals.
Do NOT invent, hallucinate, or fabricate job postings or URLs. Only include real postings verified via Google Search results."""

    citizen_excl_enabled, _, citizen_home_label = parse_citizenship_exclusion_config(profile)
    citizen_rule_block = ""
    if citizen_excl_enabled:
        home_note = (
            f"Candidate's Home Country / Citizenship is **{citizen_home_label}** (keep {citizen_home_label} citizen/local postings). "
            if citizen_home_label and citizen_home_label.lower() != "other"
            else ""
        )
        citizen_rule_block = (
            "\n6. **Foreign Citizen / Nationality / Local-Only Exclusion (CRITICAL — Score < 40 RED):**\n"
            f"   - {home_note}Any posting restricted to citizens or local nationals of another country "
            '(e.g., "Saudi Nationals only", "Saudization", "Local only" / "Locals only" in Saudi/UAE/GCC, '
            '"UAE Nationals / Emiratisation / Nafis", "Qatari Nationals / Qatarization", "Omanization", '
            '"Kuwaitization", "GCC Nationals only", "US/UK/Swiss/EU/Singapore Citizens only") '
            "MUST be scored `< 40` (RED / Low Relevance) with the citizenship restriction stated in `reason`."
        )

    return f"""{source_section}

## ACTIVE TARGET LOCATIONS (ONLY mark roles as GREEN/ORANGE if located in these regions/cities or eligible Remote):
{locations_block}

## CANDIDATE PROFILE & STRICT FILTERING RULES
1. **Target Seniority / Roles (STRICT):**
   - ONLY include roles matching: **{profile.target_roles}** as qualifying (GREEN/ORANGE).
   - EXPLICITLY EXCLUDE: **{profile.excluded_roles or "Junior / non-matching levels"}** (if encountered, score them < 40 as RED).
2. **Core Domain Profile:**
   - {profile.core_domain_profile}
3. **Negative Domain Filters (Score < 40 RED):**
   - {profile.negative_filters or "None specified."}
4. **Strict Remote Geo-Eligibility Rule (CRITICAL — Score < 40 RED):**
   - Never assume a `Remote` job is Worldwide/India/UAE eligible just because it was collected under a Remote search.
   - If the posting title, snippet, `location_detail`, or salary/work-auth notes indicate a country/region restriction (e.g., "United States only", "US only", "UAE only", "UK only", "Canada only", "EU only", "North America only", "LATAM only", or requiring US/UK/EU work authorization) that is NOT listed in the Active Target Locations above, you MUST score it `< 40` (RED / Low Relevance) and explicitly note the geo-restriction in `reason`.
   - For qualifying Remote roles, set `city` to the verified remote eligibility (e.g., "Worldwide Remote", "India-Eligible Remote", or "UAE Remote") rather than blindly copying an unverified label.
5. **Mandatory Local-Language Filter (CRITICAL — Score < 40 RED):**
   - Unless the Target Roles or Core Domain Profile explicitly requests a non-English language, any posting requiring mandatory/fluent/native non-English local language (e.g., "Arabic language is a must", "Dutch is mandatory", "Fluent German/French/Spanish required", bilingual local-language requirement, or job titles/descriptions requiring non-English fluency) MUST be scored `< 40` (RED / Low Relevance) with the language requirement stated in `reason`. Optional mentions ("Arabic is a plus", "German preferred") are acceptable.{citizen_rule_block}

## AUTOMATED 4-TIER SCORING RUBRIC (0 to 100)
Assign an integer `match_score` (0–100) and deterministic `flag`:
- **GREEN (`match_score` {profile.green_threshold + 1}–100):** High-conviction direct match to the target roles, core domain profile, and active target locations.
- **ORANGE (`match_score` {profile.orange_floor}–{profile.green_threshold}):** Strong contender match in an active target location.
- **GREY (`match_score` 40–{profile.min_match_score}):** Borderline scope, adjacent industry, or partial fit (suppressed from email).
- **RED (`match_score` 0–39):** Irrelevant — excluded seniority/title, negative filter hit, or wrong domain/language.

## ENRICHMENT REQUIREMENTS PER JOB
For every evaluated job, provide:
1. `title`: Exact Job Title
2. `organization`: Hiring Organization or Executive Search Firm
3. `region`: Country or Region (matching active target regions)
4. `city`: City or Hub
5. `posted_freshness`: Posting freshness and source portal (e.g., "2 days ago · LinkedIn")
6. `salary_inr`: Indicative compensation formatted as **{profile.comp_format}**, using realistic market benchmarks for that city & seniority if not stated
7. `tax_rate`: Effective Local Personal Income Tax Rate for that jurisdiction (e.g., "0%", "~28%–33%", "~35%–42%")
8. `match_score`: Integer 0–100
9. `flag`: One of "GREEN", "ORANGE", "GREY", "RED"
10. `reason`: Concise 1–2 sentence domain-fit explanation referencing specific alignment or gaps
11. `apply_url`: Exact direct application URL (`https://...`) from the live posting

## OUTPUT FORMAT (STRICT JSON ONLY)
Return ONLY a valid JSON array of objects (no markdown code fences, no commentary before or after). Return `[]` if no valid postings exist.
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


def _validate_and_normalize_job(
    raw: dict[str, Any],
    profile: SearchProfile | None = None,
) -> dict[str, Any] | None:
    """Validate required fields, enforce per-profile deterministic scoring/flagging & guardrails."""
    resolved_profile = profile or _build_default_exec_profile()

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

    reason = str(raw.get("reason") or f"Evaluated against {resolved_profile.profile_name}.").strip()

    # Per-profile dynamic excluded-title guardrail
    excluded_phrases = [
        re.sub(r"\([^)]*\)", "", p).strip()
        for p in re.split(r"[,;]+", resolved_profile.excluded_roles or "")
        if p.strip()
    ]
    target_pats = _compile_phrase_patterns(resolved_profile.target_roles)

    is_excluded_title = False
    for phrase in excluded_phrases:
        escaped_phrase = re.escape(phrase).replace(r"\ ", r"\s+")
        pat = re.compile(rf"\b{escaped_phrase}\b", re.IGNORECASE)
        if not pat.search(title):
            continue
        # Multi-word explicit exclusions (e.g. "Associate Director") always trigger;
        # single-word generic exclusions (e.g. "Manager") only trigger if no target title matches.
        if " " in phrase or not any(tp.search(title) for tp in target_pats):
            is_excluded_title = True
            break

    if is_excluded_title and score >= 40:
        score = 35
        reason = f"Excluded seniority/title ({title}). {reason}"

    flag = determine_flag(
        score,
        min_match_score=resolved_profile.min_match_score,
        green_threshold=resolved_profile.green_threshold,
    )
    salary_inr = str(raw.get("salary_inr") or "Market Benchmark").strip()
    tax_rate = str(raw.get("tax_rate") or "Varies by jurisdiction").strip()
    posted_freshness = str(raw.get("posted_freshness") or "Posted within last 7 days").strip()
    apply_url = str(raw.get("apply_url") or "Portal reference unavailable").strip()

    return {
        "profile_id": resolved_profile.profile_id,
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
        "status": STATUS_ACTIVE,
        "closing_date": "",
    }


def scout_and_flag_jobs(
    active_locations_or_profile: SearchProfile | dict[str, list[str]] | str,
    api_key: str | None = None,
    max_retries: int = 3,
    seen_keys: set[str] | None = None,
) -> list[dict[str, Any]]:
    """Scout live last-7-days jobs for a SearchProfile and evaluate/flag them with Gemini."""
    from google import genai
    from google.genai import types

    if isinstance(active_locations_or_profile, SearchProfile):
        profile = active_locations_or_profile
    elif isinstance(active_locations_or_profile, dict):
        profile = _build_default_exec_profile(active_locations_or_profile)
    else:
        profile = _build_default_exec_profile()

    resolved_key = (api_key or os.getenv("GEMINI_API_KEY", "")).strip()
    if not resolved_key:
        raise ValueError("GEMINI_API_KEY is not set. Configure it in .env or GitHub Secrets.")

    use_native_grounding = os.getenv("USE_GEMINI_GROUNDING", "false").strip().lower() in ("1", "true", "yes")
    model_name = (os.getenv("GEMINI_MODEL") or GEMINI_MODEL).strip()

    live_postings: list[dict[str, str]] | None = None
    if not use_native_grounding:
        live_postings = collect_live_web_postings(profile, seen_keys=seen_keys)
        if not live_postings:
            logger.info("[%s] No new unseen live postings found across active hubs today.", profile.profile_id)
            return []

    client = genai.Client(
        api_key=resolved_key,
        http_options=types.HttpOptions(retry_options=types.HttpRetryOptions(attempts=2)),
    )
    prompt = build_scouting_prompt(profile, live_postings=live_postings)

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

    # Automatic fallback chain protects against temporary 503 high-demand spikes on a single model
    fallback_models = [model_name]
    for fb in ("gemini-3.5-flash-lite", "gemini-3.1-flash-lite"):
        if fb not in fallback_models:
            fallback_models.append(fb)

    last_error: Exception | None = None
    attempts_per_model = max(1, min(max_retries, 2))
    for current_model in fallback_models:
        for attempt in range(1, attempts_per_model + 1):
            try:
                logger.info(
                    "[%s] Querying %s using %s (attempt %d/%d)...",
                    profile.profile_id,
                    current_model,
                    mode_label,
                    attempt,
                    attempts_per_model,
                )
                response = client.models.generate_content(
                    model=current_model,
                    contents=prompt,
                    config=config,
                )
                raw_text = response.text or ""
                raw_jobs = _extract_json_array(raw_text)
                validated: list[dict[str, Any]] = []
                for item in raw_jobs:
                    normalized = _validate_and_normalize_job(item, profile=profile)
                    if normalized:
                        validated.append(normalized)

                logger.info(
                    "[%s] %s returned %d evaluated postings; %d passed schema validation.",
                    profile.profile_id,
                    current_model,
                    len(raw_jobs),
                    len(validated),
                )
                return validated
            except Exception as exc:
                last_error = exc
                logger.warning(
                    "[%s] %s attempt %d/%d failed: %s",
                    profile.profile_id,
                    current_model,
                    attempt,
                    attempts_per_model,
                    exc,
                )
                if attempt < attempts_per_model:
                    sleep_seconds = 3 * attempt
                    logger.info("Retrying %s in %ds...", current_model, sleep_seconds)
                    time.sleep(sleep_seconds)
        logger.warning("[%s] Falling back from %s to next available Gemini model...", profile.profile_id, current_model)

    raise RuntimeError(
        f"[{profile.profile_id}] Gemini scouting failed across models {fallback_models}: {last_error}"
    ) from last_error


# ---------------------------------------------------------------------------
# Responsive HTML Newsletter Builder & Gmail SMTP Sender (with Excel Attachment)
# ---------------------------------------------------------------------------


def _is_http_url(value: str) -> bool:
    """Return True if value is a safe http/https URL."""
    return bool(re.match(r"^https?://\S+$", (value or "").strip(), re.IGNORECASE))


def _render_job_card(job: dict[str, Any], accent_hex: str, badge_bg: str, badge_fg: str) -> str:
    """Render a single mobile-responsive HTML card for a role, including expiry status pill."""
    title = html.escape(str(job.get("title", "")))
    organization = html.escape(str(job.get("organization", "")))
    region = html.escape(str(job.get("region", "")))
    city = html.escape(str(job.get("city", "")))
    freshness = html.escape(str(job.get("posted_freshness", "Last 7 days")))
    salary_inr = html.escape(str(job.get("salary_inr", "N/A")))
    tax_rate = html.escape(str(job.get("tax_rate", "N/A")))
    reason = html.escape(str(job.get("reason", "")))
    score = int(job.get("match_score", 0))
    status = str(job.get("status", STATUS_ACTIVE))
    closing_date = str(job.get("closing_date", "")).strip()
    raw_url = str(job.get("apply_url", "")).strip()

    if status == STATUS_ABOUT_TO_EXPIRE:
        closing_suffix = f" (closes {html.escape(closing_date)})" if closing_date else ""
        status_pill_html = (
            '<span style="display:inline-block;background-color:#fef3c7;color:#92400e;'
            'font-size:12px;font-weight:700;padding:4px 10px;border-radius:999px;margin-bottom:4px;">'
            f"&#9203; About to Expire{closing_suffix}</span>"
        )
    elif status == STATUS_EXPIRED:
        status_pill_html = (
            '<span style="display:inline-block;background-color:#fee2e2;color:#991b1b;'
            'font-size:12px;font-weight:700;padding:4px 10px;border-radius:999px;margin-bottom:4px;">'
            "&#10060; Expired</span>"
        )
    else:
        status_pill_html = (
            '<span style="display:inline-block;background-color:#f0fdf4;color:#15803d;'
            'font-size:12px;font-weight:600;padding:4px 10px;border-radius:999px;margin-bottom:4px;">'
            "&#9989; Active</span>"
        )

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
            <span style="display:inline-block;background-color:#eff6ff;color:#1e40af;font-size:12px;font-weight:600;padding:4px 10px;border-radius:999px;margin-right:8px;margin-bottom:4px;">
              &#127963; Eff. Tax: {tax_rate}
            </span>
            {status_pill_html}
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
    profile: SearchProfile | None = None,
    excel_filename: str | None = None,
) -> str:
    """Render the complete HTML newsletter for net-new or consolidated qualifying roles."""
    resolved_profile = profile or _build_default_exec_profile(active_locations)
    now_ist = digest_date or datetime.now(IST)
    date_label = now_ist.strftime("%A, %d %b %Y")
    min_score = resolved_profile.min_match_score
    green_thr = resolved_profile.green_threshold
    orange_floor = resolved_profile.orange_floor

    green_jobs = [j for j in delta_jobs if int(j.get("match_score", 0)) > green_thr]
    orange_jobs = [j for j in delta_jobs if orange_floor <= int(j.get("match_score", 0)) <= green_thr]
    total_count = len(green_jobs) + len(orange_jobs)

    if green_jobs:
        green_cards = "".join(
            _render_job_card(job, accent_hex="#16a34a", badge_bg="#dcfce7", badge_fg="#166534")
            for job in green_jobs
        )
    else:
        empty_green_msg = (
            f"No consolidated High Relevance (&gt;{green_thr}%) open roles on file."
            if is_consolidated
            else f"No net-new High Relevance (&gt;{green_thr}%) roles detected today."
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
            f"No consolidated Medium Relevance ({orange_floor}%&ndash;{green_thr}%) open roles on file."
            if is_consolidated
            else f"No net-new Medium Relevance ({orange_floor}%&ndash;{green_thr}%) roles detected today."
        )
        orange_cards = (
            '<div style="padding:14px 16px;background-color:#f8fafc;border:1px dashed #cbd5e1;'
            f'border-radius:8px;font-size:13px;color:#64748b;margin-bottom:16px;">{empty_orange_msg}</div>'
        )

    if is_consolidated:
        header_summary_html = (
            f'{html.escape(date_label)} &nbsp;&bull;&nbsp; '
            f'<strong style="color:#fde68a;">0 New Roles Today</strong> &nbsp;&bull;&nbsp; '
            f'Consolidated Open Roles (&gt;{min_score}% Fit): <strong style="color:#ffffff;">{total_count}</strong> '
            f'({len(green_jobs)} High Relevance &middot; {len(orange_jobs)} Medium Relevance)'
        )
        consolidated_banner_html = (
            '<div style="margin:0 0 20px 0;padding:14px 16px;background-color:#eff6ff;'
            'border:1px solid #bfdbfe;border-left:5px solid #2563eb;border-radius:8px;">'
            '<div style="font-size:14px;font-weight:700;color:#1e3a8a;margin-bottom:4px;">'
            '&#8505;&#65039; Daily Status Note: 0 New Roles Posted Today'
            "</div>"
            '<div style="font-size:13px;line-height:1.5;color:#1e40af;">'
            f"No net-new roles (&gt;{min_score}% match) were posted since the last digest. "
            f"Hence sharing the consolidated summary of <strong>{total_count} active/open relevant "
            f'role{"s" if total_count != 1 else ""}</strong> (expired listings automatically excluded).'
            "</div>"
            "</div>"
        )
    else:
        header_summary_html = (
            f'{html.escape(date_label)} &nbsp;&bull;&nbsp; '
            f'<strong style="color:#ffffff;">{total_count} Net-New Role{"s" if total_count != 1 else ""} (&gt;{min_score}% Fit)</strong> '
            f'&nbsp;({len(green_jobs)} High Relevance &middot; {len(orange_jobs)} Medium Relevance)'
        )
        consolidated_banner_html = ""

    attachment_note_html = ""
    if excel_filename:
        attachment_note_html = (
            '<div style="margin-bottom:8px;color:#0f172a;">'
            f'&#128206; <strong>Attached Tracker:</strong> <code>{html.escape(excel_filename)}</code> '
            "(includes Date Added, clickable Apply URLs, and live Active / About to Expire / Expired status)."
            "</div>"
        )

    locations_summary = html.escape(format_locations_inline(active_locations))
    profile_title = html.escape(resolved_profile.profile_name)

    return f"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8">
  <meta name="viewport" content="width=device-width, initial-scale=1.0">
  <title>{profile_title} — Daily Job Digest</title>
</head>
<body style="margin:0;padding:0;background-color:#f1f5f9;font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',Roboto,Helvetica,Arial,sans-serif;color:#0f172a;">
  <table role="presentation" width="100%" cellspacing="0" cellpadding="0" border="0" style="background-color:#f1f5f9;padding:24px 12px;">
    <tr>
      <td align="center">
        <table role="presentation" width="100%" cellspacing="0" cellpadding="0" border="0" style="max-width:680px;background-color:#ffffff;border-radius:12px;overflow:hidden;box-shadow:0 4px 14px rgba(15,23,42,0.08);">
          <tr>
            <td style="background-color:#0f172a;padding:26px 24px;color:#ffffff;">
              <div style="font-size:11px;font-weight:700;letter-spacing:1.2px;text-transform:uppercase;color:#94a3b8;margin-bottom:6px;">
                Daily Job Digest
              </div>
              <h1 style="margin:0 0 10px 0;font-size:21px;font-weight:700;line-height:1.25;color:#ffffff;">
                {profile_title}
              </h1>
              <div style="font-size:13px;color:#cbd5e1;">
                {header_summary_html}
              </div>
            </td>
          </tr>

          <tr>
            <td style="padding:24px;">
              {consolidated_banner_html}
              <div style="font-size:16px;font-weight:700;color:#14532d;margin:0 0 4px 0;">
                &#128994; High Relevance Matches &mdash; Above {green_thr}%
              </div>
              <div style="font-size:12.5px;color:#64748b;margin:0 0 14px 0;">
                Top Priority direct matches to your configured role &amp; domain criteria.
              </div>
              {green_cards}

              <div style="font-size:16px;font-weight:700;color:#9a3412;margin:22px 0 4px 0;">
                &#128992; Medium Relevance Matches &mdash; {orange_floor}% to {green_thr}%
              </div>
              <div style="font-size:12.5px;color:#64748b;margin:0 0 14px 0;">
                Strong Contenders aligned with your target profile &amp; geographies.
              </div>
              {orange_cards}
            </td>
          </tr>

          <tr>
            <td style="background-color:#f8fafc;border-top:1px solid #e2e8f0;padding:18px 24px;font-size:12px;line-height:1.6;color:#475569;">
              {attachment_note_html}
              <div style="font-weight:700;color:#1e293b;margin-bottom:4px;">Active Target Locations Scouted:</div>
              <div style="margin-bottom:10px;">{locations_summary}</div>
              <div style="color:#64748b;">
                {
                    "Configured via your Job Digest Web Portal; deduplication is active in your private cloud tracker."
                    if resolved_profile.is_cloud_profile
                    else f"Configured via <code>{html.escape(resolved_profile.source_config)}</code> (Profile: <code>{html.escape(resolved_profile.profile_id)}</code>). Deduplication is active via <code>job_agent.db</code>."
                }
                Borderline (40%&ndash;{min_score}%) and Low Relevance (&lt;40%) postings were auto-suppressed.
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
    profile: SearchProfile | None = None,
    excel_filename: str | None = None,
) -> str:
    """Build a clean plain-text fallback version of the digest."""
    resolved_profile = profile or _build_default_exec_profile(active_locations)
    now_ist = digest_date or datetime.now(IST)
    min_score = resolved_profile.min_match_score
    green_thr = resolved_profile.green_threshold
    orange_floor = resolved_profile.orange_floor

    green_jobs = [j for j in delta_jobs if int(j.get("match_score", 0)) > green_thr]
    orange_jobs = [j for j in delta_jobs if orange_floor <= int(j.get("match_score", 0)) <= green_thr]

    lines = [f"{resolved_profile.profile_name} — {now_ist.strftime('%A, %d %b %Y')}"]
    if is_consolidated:
        lines.extend(
            [
                f"NOTE: 0 new relevant roles (>{min_score}%) were posted today; hence sharing the consolidated summary of active/open relevant roles.",
                f"Consolidated Open Roles (>{min_score}%): {len(delta_jobs)} ({len(green_jobs)} High Relevance, {len(orange_jobs)} Medium Relevance)",
            ]
        )
    else:
        lines.append(
            f"Net-New Roles (>{min_score}%): {len(delta_jobs)} ({len(green_jobs)} High Relevance, {len(orange_jobs)} Medium Relevance)"
        )

    lines.extend(["", f"=== HIGH RELEVANCE MATCHES (ABOVE {green_thr}%) ==="])
    if not green_jobs:
        lines.append("None on file." if is_consolidated else "None today.")
    for job in green_jobs:
        lines.extend(
            [
                f"- [{job['match_score']}% | {job.get('status', STATUS_ACTIVE)}] {job['title']} | {job['organization']}",
                f"  Location: {job['city']}, {job['region']} | {job.get('posted_freshness', 'Last 7 days')}",
                f"  Comp: {job['salary_inr']} | Eff. Tax: {job['tax_rate']}",
                f"  Fit: {job['reason']}",
                f"  Apply: {job['apply_url']}",
                "",
            ]
        )

    lines.append(f"=== MEDIUM RELEVANCE MATCHES ({orange_floor}% TO {green_thr}%) ===")
    if not orange_jobs:
        lines.append("None on file." if is_consolidated else "None today.")
    for job in orange_jobs:
        lines.extend(
            [
                f"- [{job['match_score']}% | {job.get('status', STATUS_ACTIVE)}] {job['title']} | {job['organization']}",
                f"  Location: {job['city']}, {job['region']} | {job.get('posted_freshness', 'Last 7 days')}",
                f"  Comp: {job['salary_inr']} | Eff. Tax: {job['tax_rate']}",
                f"  Fit: {job['reason']}",
                f"  Apply: {job['apply_url']}",
                "",
            ]
        )

    lines.append("---")
    if excel_filename:
        lines.append(f"Attached Excel Tracker: {excel_filename}")
    dedup_note = (
        f"Borderline (40%-{min_score}%) and Low Relevance (<40%) roles were auto-filtered in your private cloud tracker."
        if resolved_profile.is_cloud_profile
        else f"Borderline (40%-{min_score}%) and Low Relevance (<40%) roles were auto-filtered and saved to job_agent.db."
    )
    lines.extend(
        [
            f"Active Locations Scouted: {format_locations_inline(active_locations)}",
            dedup_note,
        ]
    )
    return "\n".join(lines)


def _resolve_email_provider(email_provider: str | None = None, resend_api_key: str | None = None) -> str:
    """Resolve email transport ('resend' or 'gmail'). Defaults to Resend when RESEND_API_KEY is set."""
    mode = (email_provider or os.getenv("EMAIL_PROVIDER", "auto")).strip().lower()
    key = (resend_api_key if resend_api_key is not None else os.getenv("RESEND_API_KEY", "")).strip()
    if mode == "resend":
        return "resend"
    if mode == "gmail":
        return "gmail"
    return "resend" if key else "gmail"


def send_newsletter_email(
    delta_jobs: list[dict[str, Any]],
    active_locations: dict[str, list[str]],
    gmail_user: str | None = None,
    gmail_app_password: str | None = None,
    db_path: Path | None = None,
    is_consolidated: bool = False,
    profile: SearchProfile | None = None,
    attachment_path: Path | None = None,
    attachment_bytes: bytes | None = None,
    attachment_filename: str | None = None,
    supabase_client: Any = None,
    resend_api_key: str | None = None,
    resend_from: str | None = None,
    email_provider: str | None = None,
    dry_run: bool = False,
    recipient_override: list[str] | None = None,
) -> bool:
    """Send the formatted HTML newsletter (+ Excel attachment) via Resend API or Gmail SMTP SSL."""
    resolved_profile = profile or _build_default_exec_profile(active_locations)
    qualifying = [j for j in delta_jobs if int(j.get("match_score", 0)) > resolved_profile.min_match_score]
    consolidated_mode = is_consolidated

    if not qualifying and not consolidated_mode:
        if supabase_client is not None and resolved_profile.is_cloud_profile:
            qualifying = get_consolidated_relevant_jobs_supabase(
                profile=resolved_profile,
                supabase_client=supabase_client,
            )
            consolidated_mode = True
            logger.info(
                "[%s] Zero net-new (>%d%%) roles found today. "
                "Sending consolidated summary of %d open relevant roles from Supabase.",
                resolved_profile.profile_id,
                resolved_profile.min_match_score,
                len(qualifying),
            )
        elif db_path is not None:
            qualifying = get_consolidated_relevant_jobs(db_path=db_path, profile=resolved_profile)
            consolidated_mode = True
            logger.info(
                "[%s] Zero net-new (>%d%%) roles found today. "
                "Sending consolidated summary of %d open relevant roles from %s.",
                resolved_profile.profile_id,
                resolved_profile.min_match_score,
                len(qualifying),
                db_path.name,
            )
        else:
            logger.info(
                "[%s] Zero net-new (>%d%%) roles found today. Skipping email delivery.",
                resolved_profile.profile_id,
                resolved_profile.min_match_score,
            )
            return False

    provider = _resolve_email_provider(email_provider=email_provider, resend_api_key=resend_api_key)
    sender = (gmail_user or os.getenv("GMAIL_USER", "")).strip()
    recipients = list(recipient_override) if recipient_override else (list(resolved_profile.recipients) or ([sender] if sender else []))
    if not recipients:
        logger.warning("[%s] No recipient email configured; skipping email delivery.", resolved_profile.profile_id)
        return False

    now_ist = datetime.now(IST)
    base_subject = (
        resolved_profile.profile_name
        if "digest" in resolved_profile.profile_name.lower()
        else f"{resolved_profile.profile_name} — Daily Job Digest"
    )
    subject = f"{base_subject} (Consolidated Open Roles)" if consolidated_mode else base_subject

    resolved_bytes: bytes | None = attachment_bytes
    excel_name: str | None = attachment_filename if attachment_bytes else None
    if resolved_bytes is None and attachment_path and attachment_path.exists():
        resolved_bytes = attachment_path.read_bytes()
        excel_name = attachment_path.name

    plain_body = build_newsletter_plaintext(
        qualifying,
        active_locations,
        digest_date=now_ist,
        is_consolidated=consolidated_mode,
        profile=resolved_profile,
        excel_filename=excel_name,
    )
    html_body = build_newsletter_html(
        qualifying,
        active_locations,
        digest_date=now_ist,
        is_consolidated=consolidated_mode,
        profile=resolved_profile,
        excel_filename=excel_name,
    )

    if dry_run:
        logger.info(
            "[%s] DRY_RUN: would send %s digest via %s | subject='%s' | to=%s | roles=%d | attachment=%s (%d bytes)",
            resolved_profile.profile_id,
            "consolidated" if consolidated_mode else "net-new",
            provider.upper(),
            subject,
            ", ".join(recipients),
            len(qualifying),
            excel_name or "none",
            len(resolved_bytes or b""),
        )
        return True

    if provider == "resend":
        from cloud_backend import send_email_via_resend

        api_key = (resend_api_key if resend_api_key is not None else os.getenv("RESEND_API_KEY", "")).strip()
        from_addr = (resend_from or os.getenv("RESEND_FROM", "")).strip() or "Job Digest Agent <onboarding@resend.dev>"
        logger.info(
            "[%s] Sending %s HTML digest (%d roles, attachment=%s) to %s via Resend API...",
            resolved_profile.profile_id,
            "consolidated" if consolidated_mode else "net-new",
            len(qualifying),
            excel_name or "none",
            ", ".join(recipients),
        )
        send_email_via_resend(
            api_key=api_key,
            from_address=from_addr,
            recipients=recipients,
            subject=subject,
            html_body=html_body,
            plain_body=plain_body,
            attachment_filename=excel_name,
            attachment_bytes=resolved_bytes,
            api_url=os.getenv("RESEND_API_URL", "https://api.resend.com/emails").strip(),
        )
        logger.info("[%s] Digest email delivered successfully via Resend.", resolved_profile.profile_id)
        return True

    app_password = re.sub(r"\s+", "", gmail_app_password or os.getenv("GMAIL_APP_PASSWORD", ""))
    if not sender or not app_password:
        raise ValueError("GMAIL_USER and GMAIL_APP_PASSWORD must be configured to send email via Gmail SMTP.")

    msg = MIMEMultipart("mixed")
    msg["Subject"] = subject
    msg["From"] = f"Job Digest Agent <{sender}>"
    msg["To"] = ", ".join(recipients)

    alt_part = MIMEMultipart("alternative")
    alt_part.attach(MIMEText(plain_body, "plain", "utf-8"))
    alt_part.attach(MIMEText(html_body, "html", "utf-8"))
    msg.attach(alt_part)

    if resolved_bytes and excel_name:
        part = MIMEBase(
            "application",
            "vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        )
        part.set_payload(resolved_bytes)
        encoders.encode_base64(part)
        part.add_header("Content-Disposition", "attachment", filename=excel_name)
        msg.attach(part)

    logger.info(
        "[%s] Sending %s HTML digest (%d roles, attachment=%s) to %s via Gmail SMTP SSL...",
        resolved_profile.profile_id,
        "consolidated" if consolidated_mode else "net-new",
        len(qualifying),
        excel_name or "none",
        ", ".join(recipients),
    )
    with smtplib.SMTP_SSL(SMTP_HOST, SMTP_PORT, timeout=30) as server:
        server.login(sender, app_password)
        server.sendmail(sender, recipients, msg.as_string())

    logger.info("[%s] Digest email delivered successfully.", resolved_profile.profile_id)
    return True


def build_welcome_first_digest_html(
    user_email: str,
    full_name: str = "",
    portal_url: str = "https://dailyjobposting.sudhakar-ramamoorthy.workers.dev",
) -> str:
    """Render an executive Welcome & First Digest email for newly registered portal users."""
    safe_name = html.escape(full_name.strip() or user_email.split("@")[0])
    safe_email = html.escape(user_email)
    safe_url = html.escape(portal_url, quote=True)
    return f"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8">
  <meta name="viewport" content="width=device-width, initial-scale=1.0">
  <title>Welcome to Job Digest Portal — Your First Digest Is Ready</title>
</head>
<body style="margin:0;padding:0;background-color:#f1f5f9;font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',Roboto,Helvetica,Arial,sans-serif;color:#0f172a;">
  <table role="presentation" width="100%" cellspacing="0" cellpadding="0" border="0" style="background-color:#f1f5f9;padding:24px 12px;">
    <tr>
      <td align="center">
        <table role="presentation" width="100%" cellspacing="0" cellpadding="0" border="0" style="max-width:640px;background-color:#ffffff;border-radius:12px;overflow:hidden;box-shadow:0 4px 14px rgba(15,23,42,0.08);">
          <tr>
            <td style="background-color:#0f172a;padding:26px 24px;color:#ffffff;">
              <div style="font-size:11px;font-weight:700;letter-spacing:1.2px;text-transform:uppercase;color:#93c5fd;margin-bottom:6px;">
                Welcome &bull; First Digest Activation
              </div>
              <h1 style="margin:0 0 8px 0;font-size:21px;font-weight:700;color:#ffffff;">
                Welcome to Job Digest Portal, {safe_name}!
              </h1>
              <div style="font-size:13px;color:#cbd5e1;">
                Your automated daily job scouting email channel (<strong>{safe_email}</strong>) is active and verified.
              </div>
            </td>
          </tr>
          <tr>
            <td style="padding:24px;">
              <p style="margin:0 0 14px 0;font-size:14px;line-height:1.6;color:#334155;">
                Thank you for registering! This is your first welcome digest confirming that automated job briefings will arrive reliably in your inbox.
              </p>

              <div style="padding:14px 16px;background-color:#f8fafc;border:1px solid #e2e8f0;border-left:4px solid #2563eb;border-radius:8px;margin-bottom:18px;">
                <div style="font-size:13.5px;font-weight:700;color:#0f172a;margin-bottom:6px;">How Your Automated Digests Work</div>
                <ul style="margin:0;padding-left:18px;font-size:13px;line-height:1.6;color:#334155;">
                  <li>Create up to <strong>5 independent job criteria</strong> in your private workspace (with up to 3 recipient emails per criteria).</li>
                  <li>Every morning, our AI agent scouts live portals, scores roles into <strong style="color:#166534;">High Relevance</strong> and <strong style="color:#9a3412;">Medium Relevance</strong>, and suppresses <strong style="color:#991b1b;">Low Relevance</strong> noise.</li>
                  <li>Save your <strong>first job criteria</strong> in the portal and your first personalized role digest + Excel tracker will trigger automatically!</li>
                  <li>You can also view all your criteria and saved matching jobs anytime in the <strong>Saved Jobs &amp; Tracker</strong> tab, or search live in <strong>View Current Job Postings</strong>.</li>
                </ul>
              </div>

              <div style="text-align:center;margin:20px 0 8px 0;">
                <a href="{safe_url}" target="_blank" rel="noopener noreferrer"
                   style="display:inline-block;background-color:#16a34a;color:#ffffff;text-decoration:none;font-size:14px;font-weight:700;padding:11px 22px;border-radius:8px;">
                  Open Portal &amp; Configure Your First Criteria &rarr;
                </a>
              </div>
            </td>
          </tr>
          <tr>
            <td style="background-color:#f8fafc;border-top:1px solid #e2e8f0;padding:14px 24px;font-size:12px;color:#64748b;">
              Job Digest Portal &bull; Multi-Tenant Automated Career Intelligence
            </td>
          </tr>
        </table>
      </td>
    </tr>
  </table>
</body>
</html>
"""


def build_welcome_first_digest_plaintext(
    user_email: str,
    full_name: str = "",
    portal_url: str = "https://dailyjobposting.sudhakar-ramamoorthy.workers.dev",
) -> str:
    """Plain-text fallback for the Welcome & First Digest email."""
    name = full_name.strip() or user_email.split("@")[0]
    return "\n".join(
        [
            f"Welcome to Job Digest Portal, {name}!",
            "",
            f"Your automated job digest email ({user_email}) is now active and verified.",
            "",
            "Next Steps:",
            "1. Open the portal and pick a quick-start template or create your first job criteria.",
            "2. As soon as you save your first criteria, your first personalized job digest + Excel tracker will trigger automatically.",
            "3. Browse all your criteria and saved jobs anytime inside 'Saved Jobs & Tracker', or search live in 'View Current Job Postings'.",
            "",
            f"Portal URL: {portal_url}",
        ]
    )


def send_welcome_first_digest_email(
    user_email: str,
    full_name: str = "",
    *,
    portal_url: str | None = None,
    gmail_user: str | None = None,
    gmail_app_password: str | None = None,
    resend_api_key: str | None = None,
    resend_from: str | None = None,
    email_provider: str | None = None,
    dry_run: bool = False,
    recipient_override: list[str] | None = None,
) -> bool:
    """Send the first-time welcome digest email to a newly registered user."""
    resolved_portal = (
        portal_url
        or os.getenv("PORTAL_PUBLIC_URL", "https://dailyjobposting.sudhakar-ramamoorthy.workers.dev")
    ).strip()
    recipients = list(recipient_override) if recipient_override else [user_email.strip()]
    if not recipients or not recipients[0]:
        return False

    subject = "Welcome to Job Digest Portal — First Digest Activated"
    html_body = build_welcome_first_digest_html(user_email, full_name=full_name, portal_url=resolved_portal)
    plain_body = build_welcome_first_digest_plaintext(user_email, full_name=full_name, portal_url=resolved_portal)
    provider = _resolve_email_provider(email_provider=email_provider, resend_api_key=resend_api_key)

    if dry_run:
        logger.info(
            "DRY_RUN: would send first-signup welcome digest via %s | subject='%s' | to=%s",
            provider.upper(),
            subject,
            ", ".join(recipients),
        )
        return True

    if provider == "resend":
        from cloud_backend import send_email_via_resend

        api_key = (resend_api_key if resend_api_key is not None else os.getenv("RESEND_API_KEY", "")).strip()
        from_addr = (resend_from or os.getenv("RESEND_FROM", "")).strip() or "Job Digest Agent <onboarding@resend.dev>"
        send_email_via_resend(
            api_key=api_key,
            from_address=from_addr,
            recipients=recipients,
            subject=subject,
            html_body=html_body,
            plain_body=plain_body,
            api_url=os.getenv("RESEND_API_URL", "https://api.resend.com/emails").strip(),
        )
        logger.info("First-signup welcome digest delivered via Resend to %s.", ", ".join(recipients))
        return True

    sender = (gmail_user or os.getenv("GMAIL_USER", "")).strip()
    app_password = re.sub(r"\s+", "", gmail_app_password or os.getenv("GMAIL_APP_PASSWORD", ""))
    if not sender or not app_password:
        raise ValueError("GMAIL_USER and GMAIL_APP_PASSWORD must be configured to send welcome digest via Gmail SMTP.")

    msg = MIMEMultipart("alternative")
    msg["Subject"] = subject
    msg["From"] = f"Job Digest Agent <{sender}>"
    msg["To"] = ", ".join(recipients)
    msg.attach(MIMEText(plain_body, "plain", "utf-8"))
    msg.attach(MIMEText(html_body, "html", "utf-8"))

    with smtplib.SMTP_SSL(SMTP_HOST, SMTP_PORT, timeout=30) as server:
        server.login(sender, app_password)
        server.sendmail(sender, recipients, msg.as_string())

    logger.info("First-signup welcome digest delivered via Gmail SMTP to %s.", ", ".join(recipients))
    return True


MAX_CRITERIA_REMINDERS = 3
CRITERIA_REMINDER_INTERVAL = timedelta(days=7) - timedelta(hours=2)


def _parse_iso_utc(raw: Any) -> datetime | None:
    """Parse an ISO-8601 timestamp string into a timezone-aware UTC datetime."""
    text = str(raw or "").strip()
    if not text:
        return None
    try:
        if text.endswith("Z"):
            text = text[:-1] + "+00:00"
        dt = datetime.fromisoformat(text)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc)
    except ValueError:
        return None


def build_criteria_reminder_html(
    user_email: str,
    reminder_number: int,
    full_name: str = "",
    portal_url: str = "https://dailyjobposting.sudhakar-ramamoorthy.workers.dev",
) -> str:
    """Render a gentle weekly reminder HTML email encouraging users to create their first job criteria."""
    step_num = max(1, min(MAX_CRITERIA_REMINDERS, int(reminder_number)))
    safe_name = html.escape(full_name.strip() or user_email.split("@")[0])
    safe_url = html.escape(portal_url, quote=True)

    if step_num == 1:
        headline = "Ready to start receiving daily AI-matched job updates?"
        intro_text = (
            "We noticed you signed up for Job Digest Portal, and you haven't set up a job search criteria yet. "
            "It takes less than two minutes to create one so our AI scout can start sending tailored daily job alerts to your inbox."
        )
        badge_text = "Gentle Reminder 1 of 3"
        footer_note = "Once you create your first job criteria, these setup reminders stop automatically."
    elif step_num == 2:
        headline = "Your daily job scout is waiting for your role preferences"
        intro_text = (
            "Just a quick, friendly check-in—your account still has no active job search criteria configured. "
            "Add your target roles, preferred locations, and keywords to start receiving curated High Relevance and Medium Relevance openings automatically."
        )
        badge_text = "Gentle Reminder 2 of 3"
        footer_note = "Create a job criteria anytime to disable these reminders and activate your daily digest."
    else:
        headline = "Final reminder to activate your personalized job updates"
        intro_text = (
            "This is our final gentle reminder to help you get started on Job Digest Portal. "
            "Whenever you're ready to receive automated job postings matched to your career goals, simply log in and add your first job criteria."
        )
        badge_text = "Final Reminder (3 of 3)"
        footer_note = "This is the last setup reminder we will send—no further reminder emails will be sent unless you activate a criteria."

    return f"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8">
  <meta name="viewport" content="width=device-width, initial-scale=1.0">
  <title>Job Digest Portal — Set Up Your Job Criteria</title>
</head>
<body style="margin:0;padding:0;background-color:#f1f5f9;font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',Roboto,Helvetica,Arial,sans-serif;color:#0f172a;">
  <table role="presentation" width="100%" cellspacing="0" cellpadding="0" border="0" style="background-color:#f1f5f9;padding:24px 12px;">
    <tr>
      <td align="center">
        <table role="presentation" width="100%" cellspacing="0" cellpadding="0" border="0" style="max-width:620px;background-color:#ffffff;border-radius:12px;overflow:hidden;box-shadow:0 4px 14px rgba(15,23,42,0.08);">
          <tr>
            <td style="background-color:#0f172a;padding:24px;color:#ffffff;">
              <div style="font-size:11px;font-weight:700;letter-spacing:1.1px;text-transform:uppercase;color:#93c5fd;margin-bottom:6px;">
                {html.escape(badge_text)}
              </div>
              <h1 style="margin:0;font-size:20px;font-weight:700;line-height:1.3;color:#ffffff;">
                {html.escape(headline)}
              </h1>
            </td>
          </tr>
          <tr>
            <td style="padding:24px;">
              <p style="margin:0 0 14px 0;font-size:14.5px;line-height:1.6;color:#1e293b;">
                Hi {safe_name},
              </p>
              <p style="margin:0 0 16px 0;font-size:14px;line-height:1.6;color:#334155;">
                {html.escape(intro_text)}
              </p>

              <div style="padding:14px 16px;background-color:#f8fafc;border:1px solid #e2e8f0;border-left:4px solid #2563eb;border-radius:8px;margin-bottom:20px;">
                <div style="font-size:13.5px;font-weight:700;color:#0f172a;margin-bottom:6px;">3 Quick Steps to Get Started</div>
                <ol style="margin:0;padding-left:18px;font-size:13px;line-height:1.65;color:#334155;">
                  <li>Sign in to <strong>Job Digest Portal</strong> with your registered email.</li>
                  <li>Open <strong>Configure Job Search Criteria</strong> (or pick a 1-click template under <strong>How to Use</strong>).</li>
                  <li>Save your criteria to trigger your first personalized digest and start receiving regular job updates.</li>
                </ol>
              </div>

              <div style="text-align:center;margin:20px 0 8px 0;">
                <a href="{safe_url}" target="_blank" rel="noopener noreferrer"
                   style="display:inline-block;background-color:#16a34a;color:#ffffff;text-decoration:none;font-size:14px;font-weight:700;padding:11px 22px;border-radius:8px;">
                  Create Your Job Criteria &rarr;
                </a>
              </div>
            </td>
          </tr>
          <tr>
            <td style="background-color:#f8fafc;border-top:1px solid #e2e8f0;padding:14px 24px;font-size:12px;line-height:1.5;color:#64748b;">
              {html.escape(footer_note)}<br>
              Job Digest Portal &bull; Automated AI Career Intelligence
            </td>
          </tr>
        </table>
      </td>
    </tr>
  </table>
</body>
</html>
"""


def build_criteria_reminder_plaintext(
    user_email: str,
    reminder_number: int,
    full_name: str = "",
    portal_url: str = "https://dailyjobposting.sudhakar-ramamoorthy.workers.dev",
) -> str:
    """Plain-text fallback for the gentle weekly missing-criteria reminder email."""
    step_num = max(1, min(MAX_CRITERIA_REMINDERS, int(reminder_number)))
    name = full_name.strip() or user_email.split("@")[0]
    if step_num == 1:
        opening = (
            "We noticed you signed up for Job Digest Portal, and you haven't created a job search criteria yet. "
            "Setting up your first criteria takes less than two minutes so you can start receiving regular daily updates on matching jobs posted."
        )
        closing = "Reminder 1 of 3. Once you create a job criteria, these reminders are disabled automatically."
    elif step_num == 2:
        opening = (
            "Just a friendly check-in—your account still has 0 active job search criteria configured. "
            "Add your target roles, preferred locations, and keywords to begin receiving curated High Relevance and Medium Relevance job updates."
        )
        closing = "Reminder 2 of 3. Create a job criteria anytime to stop these reminders and activate your daily digest."
    else:
        opening = (
            "This is our final gentle reminder to help you get started on Job Digest Portal. "
            "Whenever you are ready to receive regular automated updates on newly posted jobs, simply log in and add your first job criteria."
        )
        closing = "Final Reminder (3 of 3). We will not send any further setup reminder emails after this."

    return "\n".join(
        [
            f"Hi {name},",
            "",
            opening,
            "",
            "How to get started in 2 minutes:",
            f"1. Open Job Digest Portal: {portal_url}",
            "2. Go to 'Configure Job Search Criteria' (or choose a quick-start template under 'How to Use').",
            "3. Save your criteria to start receiving regular matching job updates in your inbox.",
            "",
            closing,
            "-- Job Digest Portal",
        ]
    )


def send_criteria_setup_reminder_email(
    user_email: str,
    reminder_number: int,
    full_name: str = "",
    *,
    portal_url: str | None = None,
    gmail_user: str | None = None,
    gmail_app_password: str | None = None,
    resend_api_key: str | None = None,
    resend_from: str | None = None,
    email_provider: str | None = None,
    dry_run: bool = False,
    recipient_override: list[str] | None = None,
) -> bool:
    """Send a gentle weekly reminder email (1..3) encouraging the user to create their first job criteria."""
    step_num = max(1, min(MAX_CRITERIA_REMINDERS, int(reminder_number)))
    resolved_portal = (
        portal_url
        or os.getenv("PORTAL_PUBLIC_URL", "https://dailyjobposting.sudhakar-ramamoorthy.workers.dev")
    ).strip()
    recipients = list(recipient_override) if recipient_override else [user_email.strip()]
    if not recipients or not recipients[0]:
        return False

    subject_map = {
        1: "Job Digest Portal — Quick Reminder to Set Up Your First Job Criteria",
        2: "Job Digest Portal — Start Receiving Regular AI-Matched Job Updates",
        3: "Job Digest Portal — Final Reminder to Activate Your Job Digest",
    }
    subject = subject_map[step_num]
    html_body = build_criteria_reminder_html(
        user_email=user_email,
        reminder_number=step_num,
        full_name=full_name,
        portal_url=resolved_portal,
    )
    plain_body = build_criteria_reminder_plaintext(
        user_email=user_email,
        reminder_number=step_num,
        full_name=full_name,
        portal_url=resolved_portal,
    )
    provider = _resolve_email_provider(email_provider=email_provider, resend_api_key=resend_api_key)

    if dry_run:
        logger.info(
            "DRY_RUN: would send missing-criteria reminder #%d/%d via %s | subject='%s' | to=%s",
            step_num,
            MAX_CRITERIA_REMINDERS,
            provider.upper(),
            subject,
            ", ".join(recipients),
        )
        return True

    if provider == "resend":
        from cloud_backend import send_email_via_resend

        api_key = (resend_api_key if resend_api_key is not None else os.getenv("RESEND_API_KEY", "")).strip()
        from_addr = (resend_from or os.getenv("RESEND_FROM", "")).strip() or "Job Digest Agent <onboarding@resend.dev>"
        send_email_via_resend(
            api_key=api_key,
            from_address=from_addr,
            recipients=recipients,
            subject=subject,
            html_body=html_body,
            plain_body=plain_body,
            api_url=os.getenv("RESEND_API_URL", "https://api.resend.com/emails").strip(),
        )
        logger.info(
            "Missing-criteria reminder #%d/%d delivered via Resend to %s.",
            step_num,
            MAX_CRITERIA_REMINDERS,
            ", ".join(recipients),
        )
        return True

    sender = (gmail_user or os.getenv("GMAIL_USER", "")).strip()
    app_password = re.sub(r"\s+", "", gmail_app_password or os.getenv("GMAIL_APP_PASSWORD", ""))
    if not sender or not app_password:
        raise ValueError("GMAIL_USER and GMAIL_APP_PASSWORD must be configured to send reminder emails via Gmail SMTP.")

    msg = MIMEMultipart("alternative")
    msg["Subject"] = subject
    msg["From"] = f"Job Digest Portal <{sender}>"
    msg["To"] = ", ".join(recipients)
    msg.attach(MIMEText(plain_body, "plain", "utf-8"))
    msg.attach(MIMEText(html_body, "html", "utf-8"))

    with smtplib.SMTP_SSL(SMTP_HOST, SMTP_PORT, timeout=30) as server:
        server.login(sender, app_password)
        server.sendmail(sender, recipients, msg.as_string())

    logger.info(
        "Missing-criteria reminder #%d/%d delivered via Gmail SMTP to %s.",
        step_num,
        MAX_CRITERIA_REMINDERS,
        ", ".join(recipients),
    )
    return True


def process_missing_criteria_reminders(
    supabase_client: Any,
    *,
    now_utc: datetime | None = None,
    dry_run: bool = False,
    recipient_override: list[str] | None = None,
    email_provider: str | None = None,
    resend_api_key: str | None = None,
    resend_from: str | None = None,
    gmail_user: str | None = None,
    gmail_app_password: str | None = None,
    portal_url: str | None = None,
) -> dict[str, int]:
    """Send up to 3 weekly gentle reminders to users with 0 created/active job criteria.

    - Checks all profiles in `jd_user_profiles` against `jd_job_criteria`.
    - If a user has created at least 1 job criteria (or has active criteria > 0), disables reminders.
    - Otherwise sends at most 3 reminders spaced 1 week apart (Week 1, Week 2, Week 3 after signup).
    - Automatically disables reminders once the 3rd reminder is sent.
    """
    stats = {"checked": 0, "sent": 0, "disabled": 0, "skipped": 0, "errors": 0}
    profiles = supabase_client.list_profiles_for_criteria_reminders()
    if profiles is None:
        return stats

    all_criteria = supabase_client.list_all_criteria_summary()
    total_criteria_by_user: dict[str, int] = {}
    active_criteria_by_user: dict[str, int] = {}
    for row in all_criteria:
        uid = str(row.get("user_id") or "").strip()
        if not uid:
            continue
        total_criteria_by_user[uid] = total_criteria_by_user.get(uid, 0) + 1
        if row.get("active") is True:
            active_criteria_by_user[uid] = active_criteria_by_user.get(uid, 0) + 1

    now = (now_utc or datetime.now(timezone.utc)).astimezone(timezone.utc)

    for profile in profiles:
        stats["checked"] += 1
        uid = str(profile.get("id") or "").strip()
        email = str(profile.get("email") or "").strip()
        full_name = str(profile.get("full_name") or "").strip()
        if not uid or not email or "@" not in email:
            stats["skipped"] += 1
            continue

        reminder_count = int(profile.get("criteria_reminder_count") or 0)
        reminder_disabled = bool(profile.get("criteria_reminder_disabled"))
        total_crit = total_criteria_by_user.get(uid, 0)
        active_crit = active_criteria_by_user.get(uid, 0)

        # User already created a job criteria (or has active criteria) -> disable reminders permanently
        if total_crit > 0 or active_crit > 0:
            if not reminder_disabled:
                if not dry_run:
                    try:
                        supabase_client.update_user_profile(uid, {"criteria_reminder_disabled": True})
                    except Exception as exc:
                        logger.warning("Could not disable criteria reminders for %s: %s", email, exc)
                stats["disabled"] += 1
            else:
                stats["skipped"] += 1
            continue

        # Already disabled or reached the 3-reminder cap
        if reminder_disabled or reminder_count >= MAX_CRITERIA_REMINDERS:
            if not reminder_disabled and reminder_count >= MAX_CRITERIA_REMINDERS and not dry_run:
                try:
                    supabase_client.update_user_profile(uid, {"criteria_reminder_disabled": True})
                except Exception as exc:
                    logger.warning("Could not mark completed reminders disabled for %s: %s", email, exc)
            stats["skipped"] += 1
            continue

        # Weekly cadence check: 7 days since signup (for #1) or 7 days since previous reminder (for #2, #3)
        reference_dt = (
            _parse_iso_utc(profile.get("last_criteria_reminder_at"))
            if reminder_count > 0
            else _parse_iso_utc(profile.get("created_at"))
        )
        if reference_dt is None or (now - reference_dt) < CRITERIA_REMINDER_INTERVAL:
            stats["skipped"] += 1
            continue

        next_reminder_num = reminder_count + 1
        try:
            delivered = send_criteria_setup_reminder_email(
                user_email=email,
                reminder_number=next_reminder_num,
                full_name=full_name,
                portal_url=portal_url,
                gmail_user=gmail_user,
                gmail_app_password=gmail_app_password,
                resend_api_key=resend_api_key,
                resend_from=resend_from,
                email_provider=email_provider,
                dry_run=dry_run,
                recipient_override=recipient_override,
            )
            if delivered:
                if not dry_run:
                    patch: dict[str, Any] = {
                        "criteria_reminder_count": next_reminder_num,
                        "last_criteria_reminder_at": now.isoformat(timespec="seconds"),
                    }
                    if next_reminder_num >= MAX_CRITERIA_REMINDERS:
                        patch["criteria_reminder_disabled"] = True
                    supabase_client.update_user_profile(uid, patch)
                stats["sent"] += 1
            else:
                stats["skipped"] += 1
        except Exception as exc:
            logger.warning("Failed to send missing-criteria reminder #%d to %s: %s", next_reminder_num, email, exc)
            stats["errors"] += 1

    logger.info(
        "Missing-criteria reminder sweep | checked=%d | sent=%d | auto_disabled=%d | skipped=%d | errors=%d",
        stats["checked"],
        stats["sent"],
        stats["disabled"],
        stats["skipped"],
        stats["errors"],
    )
    return stats


def mask_email_address(email: str) -> str:
    """Mask an email address for privacy, showing only a few characters (e.g. jo***@g***.com)."""
    cleaned = (email or "").strip()
    if "@" not in cleaned:
        return "***"
    local, domain = cleaned.split("@", 1)
    if len(local) <= 1:
        masked_local = "*"
    elif len(local) == 2:
        masked_local = f"{local[0]}***"
    else:
        masked_local = f"{local[:2]}***"

    if "." in domain:
        host, tld = domain.rsplit(".", 1)
        masked_host = f"{host[0]}***" if host else "***"
        masked_domain = f"{masked_host}.{tld}"
    else:
        masked_domain = f"{domain[0]}***" if domain else "***"

    return f"{masked_local}@{masked_domain}"


def send_master_new_user_notification(
    new_user_email: str,
    master_email: str,
    total_user_profiles: int,
    *,
    gmail_user: str | None = None,
    gmail_app_password: str | None = None,
    resend_api_key: str | None = None,
    resend_from: str | None = None,
    email_provider: str | None = None,
    dry_run: bool = False,
    recipient_override: list[str] | None = None,
) -> bool:
    """Send a simple plain-text new-user signup alert (with masked email & total user count) to the master user."""
    resolved_master = (master_email or "").strip()
    if not resolved_master:
        logger.info("No master user configured (is_master_user=true); skipping new-user admin alert.")
        return False

    if resolved_master.lower() == (new_user_email or "").strip().lower():
        logger.info("New signup matches master user; skipping self-notification.")
        return False

    masked = mask_email_address(new_user_email)
    now_ist_label = datetime.now(IST).strftime("%d %b %Y, %I:%M %p IST")
    subject = f"New User Signup Notification (Total Users: {int(total_user_profiles)})"
    plain_body = "\n".join(
        [
            "Hello,",
            "",
            "A new user has signed up on Job Digest Portal.",
            "",
            f"New User (Masked)              : {masked}",
            f"Signup Date                    : {now_ist_label}",
            f"Total User Profiles as on Date : {int(total_user_profiles)}",
            "",
            "-- Job Digest Portal",
        ]
    )
    simple_html = (
        '<div style="font-family:Segoe UI,Arial,sans-serif;font-size:14px;color:#0f172a;line-height:1.6;">'
        "<p>Hello,</p>"
        "<p>A new user has signed up on Job Digest Portal.</p>"
        f"<p><strong>New User (Masked):</strong> {html.escape(masked)}<br>"
        f"<strong>Signup Date:</strong> {html.escape(now_ist_label)}<br>"
        f"<strong>Total User Profiles as on Date:</strong> {int(total_user_profiles)}</p>"
        "<p style=\"color:#64748b;\">-- Job Digest Portal</p>"
        "</div>"
    )

    recipients = list(recipient_override) if recipient_override else [resolved_master]
    provider = _resolve_email_provider(email_provider=email_provider, resend_api_key=resend_api_key)

    if dry_run:
        logger.info(
            "DRY_RUN: would send master signup alert via %s | to=%s | masked=%s | total_users=%d",
            provider.upper(),
            ", ".join(recipients),
            masked,
            int(total_user_profiles),
        )
        return True

    if provider == "resend":
        from cloud_backend import send_email_via_resend

        api_key = (resend_api_key if resend_api_key is not None else os.getenv("RESEND_API_KEY", "")).strip()
        from_addr = (resend_from or os.getenv("RESEND_FROM", "")).strip() or "Job Digest Agent <onboarding@resend.dev>"
        send_email_via_resend(
            api_key=api_key,
            from_address=from_addr,
            recipients=recipients,
            subject=subject,
            html_body=simple_html,
            plain_body=plain_body,
            api_url=os.getenv("RESEND_API_URL", "https://api.resend.com/emails").strip(),
        )
        logger.info("Master new-user notification sent via Resend to %s (total=%d).", ", ".join(recipients), int(total_user_profiles))
        return True

    sender = (gmail_user or os.getenv("GMAIL_USER", "")).strip()
    app_password = re.sub(r"\s+", "", gmail_app_password or os.getenv("GMAIL_APP_PASSWORD", ""))
    if not sender or not app_password:
        raise ValueError("GMAIL_USER and GMAIL_APP_PASSWORD must be configured to send master notification via Gmail SMTP.")

    msg = MIMEText(plain_body, "plain", "utf-8")
    msg["Subject"] = subject
    msg["From"] = f"Job Digest Portal <{sender}>"
    msg["To"] = ", ".join(recipients)

    with smtplib.SMTP_SSL(SMTP_HOST, SMTP_PORT, timeout=30) as server:
        server.login(sender, app_password)
        server.sendmail(sender, recipients, msg.as_string())

    logger.info("Master new-user notification sent via Gmail SMTP to %s (total=%d).", ", ".join(recipients), int(total_user_profiles))
    return True


def send_live_search_results_email(
    profile: SearchProfile,
    raw_live_jobs: list[dict[str, Any]],
    *,
    gmail_user: str | None = None,
    gmail_app_password: str | None = None,
    resend_api_key: str | None = None,
    resend_from: str | None = None,
    email_provider: str | None = None,
    dry_run: bool = False,
    recipient_override: list[str] | None = None,
) -> bool:
    """Email on-demand live search results (HTML + plain text + Excel tracker) to a criteria's recipients."""
    if not raw_live_jobs:
        logger.warning("[%s] mail_live_search called with 0 jobs; skipping email.", profile.profile_id)
        return False

    now_utc = datetime.now(timezone.utc).isoformat(timespec="seconds")
    now_ist = datetime.now(IST)
    date_label = now_ist.strftime("%A, %d %b %Y")
    tier_to_flag = {
        "high relevance": "GREEN",
        "medium relevance": "ORANGE",
        "low relevance": "RED",
    }

    normalized: list[dict[str, Any]] = []
    for item in raw_live_jobs:
        if not isinstance(item, dict):
            continue
        title = str(item.get("title") or "").strip()
        if not title:
            continue
        score = max(0, min(100, int(round(float(item.get("match_score") or 0)))))
        tier_raw = str(item.get("relevance_tier") or "").strip()
        flag = tier_to_flag.get(tier_raw.lower(), determine_flag(score, profile.min_match_score, profile.green_threshold))
        normalized.append(
            {
                "profile_id": profile.profile_id,
                "job_key": build_job_key(str(item.get("organization") or ""), title, str(item.get("city") or "")),
                "title": title,
                "organization": str(item.get("organization") or "Confidential").strip(),
                "region": str(item.get("region") or "Global").strip(),
                "city": str(item.get("city") or "").strip(),
                "posted_freshness": str(item.get("posted_freshness") or "Live · LinkedIn").strip(),
                "salary_inr": str(item.get("salary_inr") or "See Live Posting").strip(),
                "tax_rate": str(item.get("tax_rate") or "Jurisdiction Std").strip(),
                "match_score": score,
                "flag": flag,
                "reason": str(item.get("reason") or item.get("match_note") or "Matched your live web search criteria.").strip(),
                "apply_url": str(item.get("apply_url") or "").strip(),
                "status": STATUS_ACTIVE,
                "closing_date": "",
                "last_checked_at": now_utc,
                "created_at": now_utc,
            }
        )

    if not normalized:
        return False

    high_jobs = [j for j in normalized if j["flag"] == "GREEN"]
    medium_jobs = [j for j in normalized if j["flag"] == "ORANGE"]
    other_jobs = [j for j in normalized if j["flag"] not in ("GREEN", "ORANGE")]

    sections_html: list[str] = []
    if high_jobs:
        cards = "".join(_render_job_card(j, "#16a34a", "#dcfce7", "#166534") for j in high_jobs)
        sections_html.append(
            '<div style="font-size:16px;font-weight:700;color:#14532d;margin:0 0 10px 0;">'
            "&#128994; High Relevance Live Matches</div>" + cards
        )
    if medium_jobs:
        cards = "".join(_render_job_card(j, "#ea580c", "#ffedd5", "#9a3412") for j in medium_jobs)
        sections_html.append(
            '<div style="font-size:16px;font-weight:700;color:#9a3412;margin:18px 0 10px 0;">'
            "&#128992; Medium Relevance Live Matches</div>" + cards
        )
    if other_jobs:
        cards = "".join(_render_job_card(j, "#2563eb", "#dbeafe", "#1e40af") for j in other_jobs)
        sections_html.append(
            '<div style="font-size:16px;font-weight:700;color:#1e3a8a;margin:18px 0 10px 0;">'
            "&#128309; Additional Live Matches</div>" + cards
        )

    excel_bytes = build_profile_excel_bytes(profile=profile, jobs=normalized)
    safe_base = re.sub(r"[^a-zA-Z0-9_#-]+", "_", profile.profile_name).strip("_") or "live_search"
    excel_filename = f"{safe_base}_live_results.xlsx"

    subject = f"{profile.profile_name} — Live Search Results"
    profile_title = html.escape(profile.profile_name)
    locations_summary = html.escape(format_locations_inline(profile.locations))
    body_sections = "".join(sections_html)

    html_body = f"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8">
  <meta name="viewport" content="width=device-width, initial-scale=1.0">
  <title>{profile_title} — Live Search Results</title>
</head>
<body style="margin:0;padding:0;background-color:#f1f5f9;font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',Roboto,Helvetica,Arial,sans-serif;color:#0f172a;">
  <table role="presentation" width="100%" cellspacing="0" cellpadding="0" border="0" style="background-color:#f1f5f9;padding:24px 12px;">
    <tr>
      <td align="center">
        <table role="presentation" width="100%" cellspacing="0" cellpadding="0" border="0" style="max-width:680px;background-color:#ffffff;border-radius:12px;overflow:hidden;box-shadow:0 4px 14px rgba(15,23,42,0.08);">
          <tr>
            <td style="background-color:#0f172a;padding:24px;color:#ffffff;">
              <div style="font-size:11px;font-weight:700;letter-spacing:1.2px;text-transform:uppercase;color:#93c5fd;margin-bottom:6px;">
                On-Demand Live Search Results
              </div>
              <h1 style="margin:0 0 8px 0;font-size:21px;font-weight:700;color:#ffffff;">{profile_title}</h1>
              <div style="font-size:13px;color:#cbd5e1;">
                {html.escape(date_label)} &nbsp;&bull;&nbsp; <strong style="color:#ffffff;">{len(normalized)} Live Posting{"s" if len(normalized) != 1 else ""}</strong>
                ({len(high_jobs)} High Relevance &middot; {len(medium_jobs)} Medium Relevance)
              </div>
            </td>
          </tr>
          <tr>
            <td style="padding:24px;">
              {body_sections}
            </td>
          </tr>
          <tr>
            <td style="background-color:#f8fafc;border-top:1px solid #e2e8f0;padding:16px 24px;font-size:12px;color:#475569;">
              <div style="margin-bottom:6px;">&#128206; <strong>Attached Tracker:</strong> <code>{html.escape(excel_filename)}</code></div>
              <div><strong>Configured Hubs:</strong> {locations_summary}</div>
            </td>
          </tr>
        </table>
      </td>
    </tr>
  </table>
</body>
</html>
"""

    plain_lines = [
        f"{profile.profile_name} — Live Search Results ({date_label})",
        f"Total Live Postings: {len(normalized)} ({len(high_jobs)} High Relevance, {len(medium_jobs)} Medium Relevance)",
        "",
    ]
    for j in normalized:
        plain_lines.extend(
            [
                f"- [{j['match_score']}% | {relevance_label(j['flag'])}] {j['title']} | {j['organization']}",
                f"  Location: {j['city']}, {j['region']} | {j['posted_freshness']}",
                f"  Signal: {j['reason']}",
                f"  Apply: {j['apply_url']}",
                "",
            ]
        )
    plain_lines.append(f"Attached Excel Tracker: {excel_filename}")
    plain_body = "\n".join(plain_lines)

    provider = _resolve_email_provider(email_provider=email_provider, resend_api_key=resend_api_key)
    sender = (gmail_user or os.getenv("GMAIL_USER", "")).strip()
    recipients = list(recipient_override) if recipient_override else (list(profile.recipients) or ([sender] if sender else []))
    if not recipients:
        return False

    if dry_run:
        logger.info(
            "[%s] DRY_RUN: would email %d live search posting(s) via %s to %s",
            profile.profile_id,
            len(normalized),
            provider.upper(),
            ", ".join(recipients),
        )
        return True

    if provider == "resend":
        from cloud_backend import send_email_via_resend

        api_key = (resend_api_key if resend_api_key is not None else os.getenv("RESEND_API_KEY", "")).strip()
        from_addr = (resend_from or os.getenv("RESEND_FROM", "")).strip() or "Job Digest Agent <onboarding@resend.dev>"
        send_email_via_resend(
            api_key=api_key,
            from_address=from_addr,
            recipients=recipients,
            subject=subject,
            html_body=html_body,
            plain_body=plain_body,
            attachment_filename=excel_filename,
            attachment_bytes=excel_bytes,
            api_url=os.getenv("RESEND_API_URL", "https://api.resend.com/emails").strip(),
        )
        logger.info("[%s] Live search results delivered via Resend to %s.", profile.profile_id, ", ".join(recipients))
        return True

    app_password = re.sub(r"\s+", "", gmail_app_password or os.getenv("GMAIL_APP_PASSWORD", ""))
    if not sender or not app_password:
        raise ValueError("GMAIL_USER and GMAIL_APP_PASSWORD must be configured to send live search results via Gmail SMTP.")

    msg = MIMEMultipart("mixed")
    msg["Subject"] = subject
    msg["From"] = f"Job Digest Agent <{sender}>"
    msg["To"] = ", ".join(recipients)
    alt = MIMEMultipart("alternative")
    alt.attach(MIMEText(plain_body, "plain", "utf-8"))
    alt.attach(MIMEText(html_body, "html", "utf-8"))
    msg.attach(alt)

    part = MIMEBase("application", "vnd.openxmlformats-officedocument.spreadsheetml.sheet")
    part.set_payload(excel_bytes)
    encoders.encode_base64(part)
    part.add_header("Content-Disposition", "attachment", filename=excel_filename)
    msg.attach(part)

    with smtplib.SMTP_SSL(SMTP_HOST, SMTP_PORT, timeout=30) as server:
        server.login(sender, app_password)
        server.sendmail(sender, recipients, msg.as_string())

    logger.info("[%s] Live search results delivered via Gmail SMTP to %s.", profile.profile_id, ", ".join(recipients))
    return True


# ---------------------------------------------------------------------------
# Per-Profile Pipeline & Main Entrypoint
# ---------------------------------------------------------------------------


def _resolve_storage_mode() -> str:
    """Resolve storage mode ('supabase' or 'local'). Auto-enables Supabase when credentials exist."""
    mode = os.getenv("STORAGE_MODE", "auto").strip().lower()
    has_sb = bool(os.getenv("SUPABASE_URL", "").strip() and os.getenv("SUPABASE_SERVICE_ROLE_KEY", "").strip())
    if mode == "supabase":
        if not has_sb:
            raise ValueError("STORAGE_MODE=supabase requires SUPABASE_URL and SUPABASE_SERVICE_ROLE_KEY.")
        return "supabase"
    if mode == "local":
        return "local"
    return "supabase" if has_sb else "local"


def run_profile_pipeline(
    profile: SearchProfile,
    db_path: Path = DEFAULT_DB_PATH,
    output_dir: Path = DEFAULT_OUTPUT_DIR,
    supabase_client: Any = None,
    dry_run: bool = False,
    recipient_override: list[str] | None = None,
) -> dict[str, Any]:
    """Run scouting, deduplication, live expiry checks, Excel export, and email for one profile."""
    owner_tag = f" | owner={profile.owner_email}" if profile.owner_email else ""
    logger.info("=== Running profile: %s (%s%s) ===", profile.profile_id, profile.profile_name, owner_tag)

    if supabase_client is not None and profile.is_cloud_profile:
        seen_keys = supabase_client.get_seen_job_keys(profile.criteria_id)
        scouted_jobs = scout_and_flag_jobs(profile, seen_keys=seen_keys)
        delta_jobs, stats = filter_delta_and_persist_supabase(
            scouted_jobs,
            supabase_client=supabase_client,
            profile=profile,
            dry_run=dry_run,
        )
        logger.info(
            "[%s] Delta summary (Supabase) | scouted=%d | duplicates_skipped=%d | new_high=%d | new_medium=%d | new_borderline=%d | new_low=%d",
            profile.profile_id,
            stats["total_scouted"],
            stats["duplicates_skipped"],
            stats["new_green"],
            stats["new_orange"],
            stats["new_grey"],
            stats["new_red"],
        )
        expiry_stats = check_and_update_job_statuses_supabase(
            profile=profile,
            supabase_client=supabase_client,
            dry_run=dry_run,
        )
        all_qualifying = supabase_client.get_qualifying_jobs(
            criteria_id=profile.criteria_id,
            profile_id=profile.profile_id,
            min_match_score=profile.min_match_score,
            include_expired=True,
            lookback_days=0,
        )
        if dry_run and delta_jobs:
            existing_keys = {j["job_key"] for j in all_qualifying}
            all_qualifying = list(all_qualifying) + [j for j in delta_jobs if j["job_key"] not in existing_keys]
        excel_bytes = build_profile_excel_bytes(profile=profile, jobs=all_qualifying)
        excel_filename = profile.output_excel_filename()
        sent = send_newsletter_email(
            delta_jobs=delta_jobs,
            active_locations=profile.locations,
            profile=profile,
            attachment_bytes=excel_bytes,
            attachment_filename=excel_filename,
            supabase_client=supabase_client,
            dry_run=dry_run,
            recipient_override=recipient_override,
        )
        return {
            "profile_id": profile.profile_id,
            "criteria_id": profile.criteria_id,
            "user_id": profile.user_id,
            "delta_stats": stats,
            "expiry_stats": expiry_stats,
            "excel_filename": excel_filename,
            "email_sent": sent,
        }

    seen_keys = get_seen_job_keys(db_path=db_path, profile_id=profile.profile_id)
    scouted_jobs = scout_and_flag_jobs(profile, seen_keys=seen_keys)
    delta_jobs, stats = filter_delta_and_persist(scouted_jobs, db_path=db_path, profile=profile)

    logger.info(
        "[%s] Delta summary | scouted=%d | duplicates_skipped=%d | new_high=%d | new_medium=%d | new_borderline=%d | new_low=%d",
        profile.profile_id,
        stats["total_scouted"],
        stats["duplicates_skipped"],
        stats["new_green"],
        stats["new_orange"],
        stats["new_grey"],
        stats["new_red"],
    )

    expiry_stats = check_and_update_job_statuses(profile=profile, db_path=db_path)
    excel_path = export_profile_excel(profile=profile, db_path=db_path, output_dir=output_dir)

    sent = send_newsletter_email(
        delta_jobs=delta_jobs,
        active_locations=profile.locations,
        db_path=db_path,
        profile=profile,
        attachment_path=excel_path,
        dry_run=dry_run,
        recipient_override=recipient_override,
    )
    return {
        "profile_id": profile.profile_id,
        "delta_stats": stats,
        "expiry_stats": expiry_stats,
        "excel_path": str(excel_path),
        "email_sent": sent,
    }


def main() -> None:
    """Execute the multi-profile daily job scouting, tracking, and email delivery pipeline."""
    if load_dotenv is not None:
        load_dotenv(BASE_DIR / ".env")

    clear_scrape_cache()
    storage_mode = _resolve_storage_mode()
    dry_run = os.getenv("DRY_RUN", "false").strip().lower() in ("1", "true", "yes")
    trigger_reason = (os.getenv("TRIGGER_REASON", "scheduled") or "scheduled").strip().lower()
    target_user_email = (os.getenv("TARGET_USER_EMAIL", "") or os.getenv("TEST_USER_EMAIL", "")).strip()
    raw_override = os.getenv("TEST_RECIPIENT_OVERRIDE", "").strip()
    recipient_override = (
        [addr.strip() for addr in re.split(r"[,;\s]+", raw_override) if addr.strip() and "@" in addr]
        if raw_override
        else None
    )

    logger.info(
        "Starting Multi-Profile Daily Job Digest Agent | storage=%s | email=%s | trigger=%s | dry_run=%s",
        storage_mode,
        _resolve_email_provider(),
        trigger_reason,
        dry_run,
    )

    supabase_client: Any = None
    if storage_mode == "supabase":
        from cloud_backend import SupabaseClient

        supabase_client = SupabaseClient(
            url=os.getenv("SUPABASE_URL", ""),
            service_role_key=os.getenv("SUPABASE_SERVICE_ROLE_KEY", ""),
        )
        # Only run monthly retention purge on scheduled (or explicitly forced) runs, not single-user signup pings
        if trigger_reason == "scheduled" or os.getenv("FORCE_PURGE", "false").strip().lower() in ("1", "true", "yes"):
            maybe_run_monthly_purge(
                storage_mode=storage_mode,
                supabase_client=supabase_client,
                dry_run=dry_run,
            )

        # Send weekly gentle reminders (up to 3 total) to registered users with 0 created/active job criteria
        force_reminders = os.getenv("FORCE_CRITERIA_REMINDERS", "false").strip().lower() in ("1", "true", "yes")
        if (trigger_reason == "scheduled" and not target_user_email) or force_reminders:
            try:
                process_missing_criteria_reminders(
                    supabase_client=supabase_client,
                    dry_run=dry_run,
                    recipient_override=recipient_override,
                )
            except Exception as exc:
                logger.warning("Missing-criteria weekly reminder sweep failed (non-blocking): %s", exc)

        profiles = load_supabase_profiles(supabase_client, filter_user_email=target_user_email)

        if trigger_reason == "mail_live_search" and target_user_email:
            target_criteria_id = os.getenv("TARGET_CRITERIA_ID", "").strip()
            raw_live_json = os.getenv("LIVE_JOBS_JSON", "").strip()
            live_items = json.loads(raw_live_json) if raw_live_json else []
            matched_profile = next(
                (p for p in profiles if not target_criteria_id or p.criteria_id == target_criteria_id),
                None,
            )
            if matched_profile is None:
                # Also allow emailing live results from a paused criteria owned by this user
                all_user_rows = supabase_client.list_user_profiles(email_filter=target_user_email)
                if all_user_rows and target_criteria_id:
                    uid = str(all_user_rows[0]["id"])
                    crit_rows = supabase_client._request(
                        "GET",
                        "/rest/v1/jd_job_criteria",
                        params={"select": "*", "id": f"eq.{target_criteria_id}", "user_id": f"eq.{uid}"},
                    )
                    if isinstance(crit_rows, list) and crit_rows:
                        c = crit_rows[0]
                        from cloud_backend import parse_locations_json, parse_recipient_list

                        matched_profile = SearchProfile(
                            profile_id=f"sb_{target_criteria_id[:8]}",
                            profile_name=str(c.get("name") or "Live Job Search"),
                            recipients=parse_recipient_list(str(c.get("recipient_emails") or ""), fallback_email=target_user_email),
                            min_match_score=int(c.get("min_match_score", 80)),
                            green_threshold=int(c.get("high_relevance_threshold", 85)),
                            locations=parse_locations_json(c.get("locations")),
                            user_id=uid,
                            criteria_id=target_criteria_id,
                            owner_email=target_user_email,
                        )
            if matched_profile is None:
                raise RuntimeError(f"Could not find criteria '{target_criteria_id}' for '{target_user_email}'.")

            send_live_search_results_email(
                profile=matched_profile,
                raw_live_jobs=live_items if isinstance(live_items, list) else [],
                dry_run=dry_run,
                recipient_override=recipient_override,
            )
            return

        if trigger_reason == "first_signup" and target_user_email:
            master_email = supabase_client.get_master_user_email()
            if master_email:
                try:
                    total_profiles = supabase_client.count_total_user_profiles()
                    send_master_new_user_notification(
                        new_user_email=target_user_email,
                        master_email=master_email,
                        total_user_profiles=total_profiles,
                        dry_run=dry_run,
                        recipient_override=recipient_override,
                    )
                except Exception as exc:
                    logger.warning("Master new-user notification failed (non-blocking): %s", exc)

            if not profiles:
                user_rows = supabase_client.list_user_profiles(email_filter=target_user_email)
                full_name = str(user_rows[0].get("full_name") or "") if user_rows else ""
                send_welcome_first_digest_email(
                    user_email=target_user_email,
                    full_name=full_name,
                    dry_run=dry_run,
                    recipient_override=recipient_override,
                )
                return
    else:
        init_db(DEFAULT_DB_PATH).close()
        maybe_run_monthly_purge(
            storage_mode=storage_mode,
            db_path=DEFAULT_DB_PATH,
            dry_run=dry_run,
        )
        profiles = load_search_profiles()

    if not profiles:
        logger.info("No active search profiles found to run. Exiting cleanly.")
        return

    failures: list[str] = []
    for profile in profiles:
        try:
            run_profile_pipeline(
                profile,
                db_path=DEFAULT_DB_PATH,
                output_dir=DEFAULT_OUTPUT_DIR,
                supabase_client=supabase_client,
                dry_run=dry_run,
                recipient_override=recipient_override,
            )
        except Exception as exc:
            logger.exception("Profile '%s' failed: %s", profile.profile_id, exc)
            failures.append(f"{profile.profile_id}: {exc}")

    if failures:
        raise RuntimeError(f"One or more search profiles failed: {'; '.join(failures)}")

    logger.info("All %d active profile(s) completed successfully.", len(profiles))


if __name__ == "__main__":
    main()
