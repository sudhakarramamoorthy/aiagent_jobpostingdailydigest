#!/usr/bin/env python3
"""Permanent Automated E2E & Security Test Suite (Zero Production Impact).

Runs completely offline using local mock HTTP servers for Supabase PostgREST v1
and Resend API + temporary SQLite DBs — never touches live user data or emails.

Execute with:
  python -m unittest discover -s tests -v
"""

from __future__ import annotations

import ast
import base64
import io
import json
import os
import py_compile
import re
import tempfile
import threading
import unittest
import urllib.parse
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from typing import Any
from unittest.mock import patch

from openpyxl import load_workbook

import agent
import cloud_backend
import migrate_to_supabase

ROOT_DIR = Path(__file__).resolve().parent.parent


class _MockCloudState:
    def __init__(self) -> None:
        self.profiles: list[dict[str, Any]] = [
            {"id": "uid-a", "email": "usera@gmail.com", "full_name": "User A", "onboarding_completed": True, "is_master_user": True, "max_criteria_limit": 5},
            {"id": "uid-b", "email": "userb@outlook.com", "full_name": "User B", "onboarding_completed": True, "is_master_user": False, "max_criteria_limit": 5},
        ]
        self.criteria: list[dict[str, Any]] = [
            {
                "id": "cid-a1",
                "user_id": "uid-a",
                "name": "Executive IT Leadership",
                "active": True,
                "recipient_emails": "usera@gmail.com, backupa@zohomail.in",
                "min_match_score": 80,
                "high_relevance_threshold": 85,
                "target_roles": "Director, Head of IT, CIO",
                "excluded_roles": "Manager, Associate Director",
                "core_domain_profile": "Retail Tech, POS, OMS, ERP",
                "negative_filters": "Helpdesk",
                "search_keywords": "Director of IT Retail",
                "comp_format": "Monthly Gross in INR Lakhs",
                "locations": [{"region": "India", "city": "Bengaluru", "active": True}],
                "created_at": "2026-12-20T00:00:00Z",
            },
            {
                "id": "cid-a2",
                "user_id": "uid-a",
                "name": "Finance Leadership Job Digest",
                "active": True,
                "recipient_emails": "usera@gmail.com",
                "min_match_score": 80,
                "high_relevance_threshold": 85,
                "target_roles": "Head of Finance, CFO",
                "excluded_roles": "Intern, Junior",
                "core_domain_profile": "Internal Audit, IFRS",
                "negative_filters": "Payroll",
                "search_keywords": "Head of Finance",
                "comp_format": "Monthly Gross in INR Lakhs",
                "locations": [{"region": "India", "city": "Chennai", "active": True}],
                "created_at": "2026-12-20T00:01:00Z",
            },
        ] + [
            {
                "id": f"cid-b{i}",
                "user_id": "uid-b",
                "name": f"User B Role #{i}",
                "active": True,
                "recipient_emails": "userb@outlook.com, b2@gmail.com, b3@zohomail.in" if i == 1 else "userb@outlook.com",
                "min_match_score": 80,
                "high_relevance_threshold": 85,
                "target_roles": "Director of Product",
                "excluded_roles": "Intern",
                "core_domain_profile": "SaaS Product",
                "negative_filters": "Hardware",
                "search_keywords": "Director of IT Retail" if i == 1 else f"Director of Product {i}",
                "comp_format": "Annual INR Lakhs",
                "locations": [{"region": "India", "city": "Bengaluru", "active": True}],
                "created_at": f"2026-12-20T00:0{i+1}:00Z",
            }
            for i in range(1, 6)
        ]
        self.tracked_jobs: list[dict[str, Any]] = []
        self.resend_emails: list[dict[str, Any]] = []
        self.last_auth_headers: list[dict[str, str]] = []


def _start_mock_cloud_server(state: _MockCloudState) -> tuple[HTTPServer, str]:
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:
            return

        def _send_json(self, code: int, body: Any) -> None:
            raw = json.dumps(body).encode("utf-8") if body is not None else b""
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            if raw:
                self.wfile.write(raw)

        def do_GET(self) -> None:
            parsed = urllib.parse.urlparse(self.path)
            qs = urllib.parse.parse_qs(parsed.query)
            state.last_auth_headers.append(
                {
                    "apikey": self.headers.get("apikey", ""),
                    "authorization": self.headers.get("Authorization", ""),
                }
            )

            if parsed.path == "/rest/v1/jd_user_profiles":
                rows = list(state.profiles)
                if "email" in qs:
                    target = qs["email"][0].replace("ilike.", "").lower()
                    rows = [r for r in rows if r["email"].lower() == target]
                if "is_master_user" in qs and qs["is_master_user"][0] == "eq.true":
                    rows = [r for r in rows if r.get("is_master_user") is True]
                return self._send_json(200, rows)

            if parsed.path == "/rest/v1/jd_job_criteria":
                rows = list(state.criteria)
                if "active" in qs and qs["active"][0] == "eq.true":
                    rows = [r for r in rows if r["active"]]
                if "user_id" in qs:
                    uid = qs["user_id"][0].replace("eq.", "")
                    rows = [r for r in rows if r["user_id"] == uid]
                return self._send_json(200, rows)

            if parsed.path == "/rest/v1/jd_tracked_jobs":
                rows = list(state.tracked_jobs)
                if "criteria_id" in qs:
                    cid = qs["criteria_id"][0].replace("eq.", "")
                    rows = [r for r in rows if r["criteria_id"] == cid]
                if "match_score" in qs and qs["match_score"][0].startswith("gt."):
                    thr = int(qs["match_score"][0][3:])
                    rows = [r for r in rows if int(r["match_score"]) > thr]
                if "status" in qs and qs["status"][0].startswith("neq."):
                    excl = qs["status"][0][4:]
                    rows = [r for r in rows if r["status"] != excl]
                if "first_seen_at" in qs and qs["first_seen_at"][0].startswith("lt."):
                    cutoff = qs["first_seen_at"][0][3:]
                    rows = [r for r in rows if str(r.get("first_seen_at") or "") < cutoff]
                return self._send_json(200, rows)

            self._send_json(404, {"error": parsed.path})

        def do_POST(self) -> None:
            length = int(self.headers.get("Content-Length", "0"))
            body = json.loads(self.rfile.read(length).decode("utf-8")) if length else {}
            parsed = urllib.parse.urlparse(self.path)

            if parsed.path == "/resend/emails":
                if self.headers.get("Authorization") != "Bearer re_ci_test_key":
                    return self._send_json(401, {"error": "invalid_key"})
                state.resend_emails.append(body)
                return self._send_json(200, {"id": f"email_{len(state.resend_emails)}"})

            if parsed.path == "/rest/v1/jd_tracked_jobs":
                items = body if isinstance(body, list) else [body]
                existing = {(j["criteria_id"], j["job_key"]) for j in state.tracked_jobs}
                for item in items:
                    k = (item["criteria_id"], item["job_key"])
                    if k not in existing:
                        existing.add(k)
                        state.tracked_jobs.append(item)
                return self._send_json(201, None)

            if parsed.path == "/rest/v1/jd_job_criteria":
                row = dict(body)
                row["id"] = f"cid-created-{len(state.criteria)+1}"
                state.criteria.append(row)
                return self._send_json(201, [row])

            self._send_json(404, {"error": parsed.path})

        def do_PATCH(self) -> None:
            length = int(self.headers.get("Content-Length", "0"))
            body = json.loads(self.rfile.read(length).decode("utf-8")) if length else {}
            parsed = urllib.parse.urlparse(self.path)
            qs = urllib.parse.parse_qs(parsed.query)

            if parsed.path == "/rest/v1/jd_tracked_jobs":
                cid = qs.get("criteria_id", [""])[0].replace("eq.", "")
                jkey = qs.get("job_key", [""])[0].replace("eq.", "")
                for row in state.tracked_jobs:
                    if row["criteria_id"] == cid and row["job_key"] == jkey:
                        row.update(body)
                return self._send_json(204, None)

            if parsed.path == "/rest/v1/jd_user_profiles":
                uid = qs.get("id", [""])[0].replace("eq.", "")
                for row in state.profiles:
                    if row["id"] == uid:
                        row.update(body)
                return self._send_json(204, None)

            self._send_json(404, {"error": parsed.path})

        def do_DELETE(self) -> None:
            parsed = urllib.parse.urlparse(self.path)
            qs = urllib.parse.parse_qs(parsed.query)
            if parsed.path == "/rest/v1/jd_tracked_jobs":
                cutoff = qs.get("first_seen_at", [""])[0].replace("lt.", "")
                deleted = [r for r in state.tracked_jobs if str(r.get("first_seen_at") or "") < cutoff]
                state.tracked_jobs[:] = [r for r in state.tracked_jobs if str(r.get("first_seen_at") or "") >= cutoff]
                return self._send_json(200, deleted)
            self._send_json(404, {"error": parsed.path})

    server = HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server, f"http://127.0.0.1:{server.server_address[1]}"


class TestCodebaseSafetyAndPortalIntegrity(unittest.TestCase):
    def test_python311_syntax_and_no_fstring_backslashes(self) -> None:
        targets = [
            ROOT_DIR / "agent.py",
            ROOT_DIR / "cloud_backend.py",
            ROOT_DIR / "migrate_to_supabase.py",
        ]
        for path in targets:
            py_compile.compile(str(path), doraise=True)
            src = path.read_text(encoding="utf-8")
            tree = ast.parse(src, filename=str(path))
            for node in ast.walk(tree):
                if isinstance(node, ast.JoinedStr):
                    for val in node.values:
                        if isinstance(val, ast.FormattedValue):
                            # Check val.value (the inner expression inside {...}), NOT val itself,
                            # because Python 3.11 sets FormattedValue's span to the whole f-string.
                            expr_seg = ast.get_source_segment(src, val.value) or ""
                            self.assertNotIn(
                                "\\",
                                expr_seg,
                                f"Python 3.11 incompatible backslash in f-string expression at {path.name}:{val.lineno}: {expr_seg}",
                            )

    def test_portal_dom_ids_security_headers_and_no_leaked_secrets(self) -> None:
        portal_dir = ROOT_DIR / "portal"
        index_html = (portal_dir / "index.html").read_text(encoding="utf-8")
        app_js = (portal_dir / "app.js").read_text(encoding="utf-8")
        config_js = (portal_dir / "config.js").read_text(encoding="utf-8")
        headers_txt = (portal_dir / "_headers").read_text(encoding="utf-8")
        manifest = json.loads((portal_dir / "manifest.json").read_text(encoding="utf-8"))
        wrangler = json.loads((ROOT_DIR / "wrangler.jsonc").read_text(encoding="utf-8"))

        # Every getElementById referenced in app.js must exist in index.html
        js_ids = set(re.findall(r'getElementById\("([^"]+)"\)', app_js))
        missing = [el_id for el_id in sorted(js_ids) if f'id="{el_id}"' not in index_html]
        self.assertEqual(missing, [], f"Missing DOM IDs in portal/index.html: {missing}")

        # Verify 3-slot recipient inputs (#1 disabled/readonly default, #2/#3 optional)
        # plus Criteria & Jobs Web View and First-Signup Digest Notification Banner
        for expected_id in (
            "view-auth-loading",
            "authLoadingTitle",
            "c_recipient_1",
            "c_recipient_2",
            "c_recipient_3",
            "page-live",
            "liveCriteriaSelect",
            "liveLocationToggleBtn",
            "liveLocationOptions",
            "liveLocApplyBtn",
            "liveJobsTableHead",
            "liveJobsTableBody",
            "runLiveSearchBtn",
            "mailLiveSearchBtn",
            "page-jobs",
            "trackerCardsContainer",
            "trackerLocationToggleBtn",
            "trackerLocationOptions",
            "trackerLocApplyBtn",
            "firstDigestBanner",
        ):
            self.assertIn(f'id="{expected_id}"', index_html)

        worker_js = (ROOT_DIR / "worker.js").read_text(encoding="utf-8")
        self.assertIn("/api/trigger-first-digest", worker_js)
        self.assertIn("/api/live-job-search", worker_js)
        self.assertIn("/api/mail-live-search", worker_js)

        # Ensure NO secret key ever leaks into public frontend or wrangler files
        for fname, text in [
            ("index.html", index_html),
            ("app.js", app_js),
            ("config.js", config_js),
            ("worker.js", worker_js),
            ("wrangler.jsonc", (ROOT_DIR / "wrangler.jsonc").read_text(encoding="utf-8")),
        ]:
            self.assertNotIn("sb_secret_", text, f"Secret Supabase key found in public {fname}!")
            self.assertNotIn("GOCSPX-", text, f"Google OAuth client secret found in public {fname}!")
            self.assertNotIn("github_pat_", text, f"GitHub PAT found in public {fname}!")

        # Security headers & Cloudflare Workers asset directory
        self.assertIn("Content-Security-Policy:", headers_txt)
        self.assertIn("X-Frame-Options: DENY", headers_txt)
        self.assertEqual(manifest.get("display"), "standalone")
        self.assertEqual(wrangler.get("main"), "worker.js")
        self.assertEqual(wrangler.get("assets", {}).get("directory"), "./portal")

    def test_supabase_rls_schema_completeness(self) -> None:
        sql = (ROOT_DIR / "supabase" / "schema.sql").read_text(encoding="utf-8")
        for required in (
            "jd_user_profiles",
            "jd_job_criteria",
            "jd_tracked_jobs",
            "ENABLE ROW LEVEL SECURITY",
            "auth.uid() = user_id",
            "jd_enforce_criteria_quota",
            "on_auth_user_created_jd",
            "is_master_user",
        ):
            self.assertIn(required, sql)


class TestMultiTenantCloudPipelineAndPurge(unittest.TestCase):
    def setUp(self) -> None:
        self.state = _MockCloudState()
        self.server, self.base_url = _start_mock_cloud_server(self.state)
        self.sb = cloud_backend.SupabaseClient(url=self.base_url, service_role_key="sb_secret_ci_test_key")

    def tearDown(self) -> None:
        self.server.shutdown()
        self.server.server_close()

    def test_sb_secret_header_omits_bearer_authorization(self) -> None:
        self.sb.list_user_profiles()
        last = self.state.last_auth_headers[-1]
        self.assertEqual(last["apikey"], "sb_secret_ci_test_key")
        self.assertEqual(last["authorization"], "")

    def test_multi_tenant_isolation_recipients_excel_and_consolidated_fallback(self) -> None:
        all_profiles = agent.load_supabase_profiles(self.sb)
        self.assertEqual(len(all_profiles), 7)
        user_a = agent.load_supabase_profiles(self.sb, filter_user_email="usera@gmail.com")
        user_b = agent.load_supabase_profiles(self.sb, filter_user_email="userb@outlook.com")
        self.assertEqual(len(user_a), 2)
        self.assertEqual(len(user_b), 5)

        def fake_scout(profile: agent.SearchProfile, seen_keys: set[str] | None = None) -> list[dict[str, Any]]:
            if profile.user_id == "uid-a":
                return [
                    {
                        "profile_id": profile.profile_id,
                        "title": "Director of Retail Technology",
                        "organization": "Global Retail Corp",
                        "region": "India",
                        "city": "Bengaluru",
                        "posted_freshness": "1 day ago · LinkedIn",
                        "salary_inr": "₹12.0 L – ₹15.0 L/mo",
                        "tax_rate": "~30%",
                        "match_score": 92,
                        "flag": "GREEN",
                        "reason": "Direct POS/OMS and SAP Retail leadership fit.",
                        "apply_url": "https://example.com/jobs/a1",
                        "status": "Active",
                        "closing_date": "",
                    },
                    {
                        "profile_id": profile.profile_id,
                        "title": "IT Helpdesk Lead",
                        "organization": "Noise Corp",
                        "region": "India",
                        "city": "Bengaluru",
                        "posted_freshness": "2 days ago · LinkedIn",
                        "salary_inr": "₹2.0 L/mo",
                        "tax_rate": "~20%",
                        "match_score": 25,
                        "flag": "RED",
                        "reason": "Excluded helpdesk role.",
                        "apply_url": "https://example.com/jobs/a_low",
                        "status": "Active",
                        "closing_date": "",
                    },
                ]
            return [
                {
                    "profile_id": profile.profile_id,
                    "title": "Director of Product — SaaS",
                    "organization": "CloudScale Inc",
                    "region": "India",
                    "city": "Bengaluru",
                    "posted_freshness": "2 days ago · LinkedIn",
                    "salary_inr": "₹85 L/yr",
                    "tax_rate": "~30%",
                    "match_score": 83,
                    "flag": "ORANGE",
                    "reason": "Strong SaaS product leadership alignment.",
                    "apply_url": "https://example.com/jobs/b1",
                    "status": "Active",
                    "closing_date": "",
                }
            ]

        env_patch = {
            "RESEND_API_KEY": "re_ci_test_key",
            "RESEND_API_URL": f"{self.base_url}/resend/emails",
            "RESEND_FROM": "Job Digest Agent <onboarding@resend.dev>",
            "EMAIL_PROVIDER": "resend",
        }
        with patch.dict(os.environ, env_patch, clear=False), patch.object(
            agent, "scout_and_flag_jobs", side_effect=fake_scout
        ), patch.object(agent, "check_single_posting_status", return_value=("Active", "")):
            # DRY_RUN must never write DB rows or send emails
            agent.run_profile_pipeline(user_a[0], supabase_client=self.sb, dry_run=True)
            self.assertEqual(len(self.state.tracked_jobs), 0)
            self.assertEqual(len(self.state.resend_emails), 0)

            # Live run for User A[0] and User B[0]
            agent.run_profile_pipeline(user_a[0], supabase_client=self.sb, dry_run=False)
            agent.run_profile_pipeline(user_b[0], supabase_client=self.sb, dry_run=False)
            self.assertEqual(len(self.state.resend_emails), 2)

            mail_a, mail_b = self.state.resend_emails
            self.assertEqual(mail_a["to"], ["usera@gmail.com", "backupa@zohomail.in"])
            self.assertEqual(mail_b["to"], ["userb@outlook.com", "b2@gmail.com", "b3@zohomail.in"])
            self.assertNotIn("Green", mail_a["subject"])
            self.assertNotIn("2026", mail_a["subject"])
            self.assertIn("High Relevance", mail_a["html"])
            self.assertIn("Global Retail Corp", mail_a["html"])
            self.assertNotIn("CloudScale Inc", mail_a["html"])
            self.assertIn("CloudScale Inc", mail_b["html"])
            self.assertNotIn("Global Retail Corp", mail_b["html"])

            # Verify valid Excel attachment
            wb = load_workbook(io.BytesIO(base64.b64decode(mail_a["attachments"][0]["content"])))
            self.assertEqual(wb.sheetnames, ["Job Listings", "Summary"])
            self.assertEqual(wb["Job Listings"]["D2"].value, "High Relevance")

            # Second run with identical postings -> consolidated fallback
            res_a2 = agent.run_profile_pipeline(user_a[0], supabase_client=self.sb, dry_run=False)
            self.assertEqual(res_a2["delta_stats"]["duplicates_skipped"], 2)
            self.assertIn("(Consolidated Open Roles)", self.state.resend_emails[2]["subject"])

    def test_shared_linkedin_scrape_cache(self) -> None:
        agent.clear_scrape_cache()
        calls = {"n": 0}
        sample_html = (
            '<li><h3 class="base-search-card__title">Director of IT Retail</h3>'
            '<h4 class="base-search-card__subtitle">Acme Retail</h4>'
            '<a class="base-card__full-link" href="https://in.linkedin.com/jobs/view/999"></a>'
            '<span class="job-search-card__location">Bengaluru, India</span>'
            '<time datetime="2026-12-20">1 day ago</time></li>'
        )

        class _FakeResp:
            def __enter__(self) -> "_FakeResp":
                return self

            def __exit__(self, *a: Any) -> None:
                return None

            def read(self) -> bytes:
                return sample_html.encode("utf-8")

        def fake_urlopen(req: Any, timeout: int = 12) -> _FakeResp:
            calls["n"] += 1
            return _FakeResp()

        with patch("urllib.request.urlopen", side_effect=fake_urlopen):
            r1 = agent._fetch_linkedin_hub_jobs("India", "Bengaluru", ["Director of IT Retail"])
            r2 = agent._fetch_linkedin_hub_jobs("India", "Bengaluru", ["Director of IT Retail"])
        self.assertEqual(calls["n"], 1)
        self.assertEqual(len(r1), 1)
        self.assertEqual(len(r2), 1)

    def test_monthly_30_day_purge_supabase_and_sqlite(self) -> None:
        jan1_ist = datetime(2027, 1, 1, 10, 0, 0, tzinfo=agent.IST)
        dec21_ist = datetime(2026, 12, 21, 10, 0, 0, tzinfo=agent.IST)
        jan1_utc = jan1_ist.astimezone(timezone.utc)

        self.state.tracked_jobs = [
            {"id": "old-45", "criteria_id": "cid-a1", "job_key": "k1", "first_seen_at": (jan1_utc - timedelta(days=45)).isoformat(timespec="seconds")},
            {"id": "old-31", "criteria_id": "cid-a1", "job_key": "k2", "first_seen_at": (jan1_utc - timedelta(days=31)).isoformat(timespec="seconds")},
            {"id": "fresh-10", "criteria_id": "cid-a1", "job_key": "k3", "first_seen_at": (jan1_utc - timedelta(days=10)).isoformat(timespec="seconds")},
        ]

        # Non-1st day skips purge
        skipped = agent.maybe_run_monthly_purge(storage_mode="supabase", supabase_client=self.sb, now_ist=dec21_ist)
        self.assertFalse(skipped["ran"])
        self.assertEqual(len(self.state.tracked_jobs), 3)

        # 1st of month dry-run deletes nothing
        dry = agent.maybe_run_monthly_purge(storage_mode="supabase", supabase_client=self.sb, now_ist=jan1_ist, dry_run=True)
        self.assertTrue(dry["ran"])
        self.assertEqual(dry["purged_count"], 2)
        self.assertEqual(len(self.state.tracked_jobs), 3)

        # 1st of month live purges only >30d rows
        live = agent.maybe_run_monthly_purge(storage_mode="supabase", supabase_client=self.sb, now_ist=jan1_ist, dry_run=False)
        self.assertTrue(live["ran"])
        self.assertEqual(live["purged_count"], 2)
        self.assertEqual([r["id"] for r in self.state.tracked_jobs], ["fresh-10"])

        # SQLite monthly purge on isolated temp DB
        with tempfile.TemporaryDirectory() as td:
            tmp_db = Path(td) / "temp_purge.db"
            conn = agent.init_db(tmp_db)
            for key, age in [("old", 35), ("keep", 5)]:
                ts = (jan1_utc - timedelta(days=age)).isoformat(timespec="seconds")
                conn.execute(
                    """
                    INSERT INTO seen_jobs (
                        profile_id, job_key, title, organization, region, city,
                        match_score, flag, reason, salary_inr, tax_rate, apply_url,
                        posted_freshness, status, closing_date, last_checked_at, created_at
                    ) VALUES ('p1', ?, 'Director', 'Org', 'India', 'Chennai', 90, 'GREEN', 'Fit', '12L', '30%', 'https://x', '', 'Active', '', ?, ?)
                    """,
                    (key, ts, ts),
                )
            conn.commit()
            conn.close()

            sq_res = agent.maybe_run_monthly_purge(storage_mode="local", db_path=tmp_db, now_ist=jan1_ist, dry_run=False)
            self.assertEqual(sq_res["purged_count"], 1)
            self.assertEqual(agent.get_seen_job_keys(db_path=tmp_db, profile_id="p1"), {"keep"})

    def test_idempotent_migration_dry_run_on_local_config(self) -> None:
        dry = migrate_to_supabase.migrate(owner_email="usera@gmail.com", dry_run=True)
        self.assertGreaterEqual(dry["profiles_found"], 1)

    def test_welcome_first_digest_email_delivery_and_dry_run(self) -> None:
        env_patch = {
            "RESEND_API_KEY": "re_ci_test_key",
            "RESEND_API_URL": f"{self.base_url}/resend/emails",
            "RESEND_FROM": "Job Digest Agent <onboarding@resend.dev>",
            "EMAIL_PROVIDER": "resend",
        }
        with patch.dict(os.environ, env_patch, clear=False):
            ok_dry = agent.send_welcome_first_digest_email(
                user_email="newuser@outlook.com",
                full_name="New User",
                dry_run=True,
            )
            self.assertTrue(ok_dry)
            self.assertEqual(len(self.state.resend_emails), 0)

            ok_live = agent.send_welcome_first_digest_email(
                user_email="newuser@outlook.com",
                full_name="New User",
                dry_run=False,
            )
            self.assertTrue(ok_live)
            self.assertEqual(len(self.state.resend_emails), 1)
            welcome = self.state.resend_emails[0]
            self.assertEqual(welcome["to"], ["newuser@outlook.com"])
            self.assertIn("Welcome to Job Digest Portal", welcome["subject"])
            self.assertIn("Saved Jobs &amp; Tracker", welcome["html"])
            self.assertIn("High Relevance", welcome["html"])

    def test_mask_email_and_master_user_signup_notification(self) -> None:
        self.assertEqual(agent.mask_email_address("john.doe@gmail.com"), "jo***@g***.com")
        self.assertEqual(agent.mask_email_address("ab@zohomail.in"), "a***@z***.in")
        self.assertEqual(agent.mask_email_address("x@outlook.com"), "*@o***.com")

        master_email = self.sb.get_master_user_email()
        self.assertEqual(master_email, "usera@gmail.com")
        total_users = self.sb.count_total_user_profiles()
        self.assertEqual(total_users, 2)

        env_patch = {
            "RESEND_API_KEY": "re_ci_test_key",
            "RESEND_API_URL": f"{self.base_url}/resend/emails",
            "RESEND_FROM": "Job Digest Agent <onboarding@resend.dev>",
            "EMAIL_PROVIDER": "resend",
        }
        with patch.dict(os.environ, env_patch, clear=False):
            # Self-signup by master user must skip notification
            self.assertFalse(
                agent.send_master_new_user_notification(
                    new_user_email="usera@gmail.com",
                    master_email=master_email,
                    total_user_profiles=total_users,
                )
            )
            self.assertEqual(len(self.state.resend_emails), 0)

            # DRY_RUN sends nothing
            self.assertTrue(
                agent.send_master_new_user_notification(
                    new_user_email="newsignup@outlook.com",
                    master_email=master_email,
                    total_user_profiles=total_users,
                    dry_run=True,
                )
            )
            self.assertEqual(len(self.state.resend_emails), 0)

            # Live notification to master user with masked email + total user count
            self.assertTrue(
                agent.send_master_new_user_notification(
                    new_user_email="newsignup@outlook.com",
                    master_email=master_email,
                    total_user_profiles=total_users,
                    dry_run=False,
                )
            )
            self.assertEqual(len(self.state.resend_emails), 1)
            alert = self.state.resend_emails[0]
            self.assertEqual(alert["to"], ["usera@gmail.com"])
            self.assertIn("Total Users: 2", alert["subject"])
            self.assertIn("ne***@o***.com", alert["text"])
            self.assertIn("Total User Profiles as on Date : 2", alert["text"])
            self.assertNotIn("newsignup@outlook.com", alert["text"])
            self.assertNotIn("newsignup@outlook.com", alert["html"])

    def test_mail_live_search_results_email_with_excel_attachment(self) -> None:
        user_a = agent.load_supabase_profiles(self.sb, filter_user_email="usera@gmail.com")
        sample_live = [
            {
                "title": "Director of Retail Tech",
                "organization": "RetailCloud Global",
                "region": "India",
                "city": "Chennai",
                "posted_freshness": "2 hours ago · LinkedIn",
                "match_score": 91,
                "relevance_tier": "High Relevance",
                "reason": "Matches target role (Director) · Domain signals: Retail, OMS",
                "apply_url": "https://in.linkedin.com/jobs/view/777",
            },
            {
                "title": "Head of Enterprise Systems",
                "organization": "OmniStore Co",
                "region": "UAE",
                "city": "Dubai",
                "posted_freshness": "1 day ago · LinkedIn",
                "match_score": 83,
                "relevance_tier": "Medium Relevance",
                "reason": "Matches target role (Head of IT)",
                "apply_url": "https://ae.linkedin.com/jobs/view/888",
            },
        ]
        env_patch = {
            "RESEND_API_KEY": "re_ci_test_key",
            "RESEND_API_URL": f"{self.base_url}/resend/emails",
            "RESEND_FROM": "Job Digest Agent <onboarding@resend.dev>",
            "EMAIL_PROVIDER": "resend",
        }
        with patch.dict(os.environ, env_patch, clear=False):
            ok_dry = agent.send_live_search_results_email(user_a[0], sample_live, dry_run=True)
            self.assertTrue(ok_dry)
            self.assertEqual(len(self.state.resend_emails), 0)

            ok_live = agent.send_live_search_results_email(user_a[0], sample_live, dry_run=False)
            self.assertTrue(ok_live)
            self.assertEqual(len(self.state.resend_emails), 1)
            sent = self.state.resend_emails[0]
            self.assertEqual(sent["to"], ["usera@gmail.com", "backupa@zohomail.in"])
            self.assertIn("Live Search Results", sent["subject"])
            self.assertIn("RetailCloud Global", sent["html"])
            self.assertIn("High Relevance", sent["html"])
            self.assertEqual(len(sent.get("attachments", [])), 1)
            wb = load_workbook(io.BytesIO(base64.b64decode(sent["attachments"][0]["content"])))
            self.assertEqual(wb.sheetnames, ["Job Listings", "Summary"])
            self.assertEqual(wb["Job Listings"].max_row, 3)

    def test_missing_criteria_weekly_reminders_cap_and_auto_disable(self) -> None:
        base_signup = datetime(2026, 12, 1, 4, 30, 0, tzinfo=timezone.utc)
        # Add two zero-criteria users:
        # - uid-c stays at 0 criteria across 4 weeks (must receive exactly 3 weekly reminders then stop)
        # - uid-d receives Reminder #1 on Week 1, then creates a criteria before Week 2 (must auto-disable)
        self.state.profiles.extend(
            [
                {
                    "id": "uid-c",
                    "email": "inactive.user@gmail.com",
                    "full_name": "Inactive User",
                    "onboarding_completed": False,
                    "is_master_user": False,
                    "max_criteria_limit": 5,
                    "created_at": base_signup.isoformat(),
                    "criteria_reminder_count": 0,
                    "last_criteria_reminder_at": None,
                    "criteria_reminder_disabled": False,
                },
                {
                    "id": "uid-d",
                    "email": "early.adopter@gmail.com",
                    "full_name": "Early Adopter",
                    "onboarding_completed": False,
                    "is_master_user": False,
                    "max_criteria_limit": 5,
                    "created_at": base_signup.isoformat(),
                    "criteria_reminder_count": 0,
                    "last_criteria_reminder_at": None,
                    "criteria_reminder_disabled": False,
                },
            ]
        )
        # Ensure existing users have reminder defaults populated
        for p in self.state.profiles[:2]:
            p.setdefault("created_at", base_signup.isoformat())
            p.setdefault("criteria_reminder_count", 0)
            p.setdefault("last_criteria_reminder_at", None)
            p.setdefault("criteria_reminder_disabled", False)

        env_patch = {
            "RESEND_API_KEY": "re_ci_test_key",
            "RESEND_API_URL": f"{self.base_url}/resend/emails",
            "RESEND_FROM": "Job Digest Agent <onboarding@resend.dev>",
            "EMAIL_PROVIDER": "resend",
        }
        with patch.dict(os.environ, env_patch, clear=False):
            # Day 3 (< 1 week): existing criteria owners get auto-disabled, zero-criteria users not yet due
            s_day3 = agent.process_missing_criteria_reminders(
                self.sb,
                now_utc=base_signup + timedelta(days=3),
                dry_run=False,
            )
            self.assertEqual(s_day3["sent"], 0)
            self.assertEqual(s_day3["disabled"], 2)
            self.assertEqual(len(self.state.resend_emails), 0)
            self.assertTrue(self.state.profiles[0]["criteria_reminder_disabled"])
            self.assertTrue(self.state.profiles[1]["criteria_reminder_disabled"])

            # Day 7 (Week 1) DRY_RUN: must not send or mutate counts
            s_w1_dry = agent.process_missing_criteria_reminders(
                self.sb,
                now_utc=base_signup + timedelta(days=7),
                dry_run=True,
            )
            self.assertEqual(s_w1_dry["sent"], 2)
            self.assertEqual(len(self.state.resend_emails), 0)
            self.assertEqual(self.state.profiles[2]["criteria_reminder_count"], 0)

            # Day 7 (Week 1) LIVE: sends Reminder #1 to both zero-criteria users
            s_w1 = agent.process_missing_criteria_reminders(
                self.sb,
                now_utc=base_signup + timedelta(days=7),
                dry_run=False,
            )
            self.assertEqual(s_w1["sent"], 2)
            self.assertEqual(len(self.state.resend_emails), 2)
            self.assertEqual(self.state.resend_emails[0]["to"], ["inactive.user@gmail.com"])
            self.assertIn("Reminder 1 of 3", self.state.resend_emails[0]["text"])
            self.assertEqual(self.state.profiles[2]["criteria_reminder_count"], 1)
            self.assertFalse(self.state.profiles[2]["criteria_reminder_disabled"])

            # Day 10 (mid-week): weekly cooldown must block duplicate reminders
            s_day10 = agent.process_missing_criteria_reminders(
                self.sb,
                now_utc=base_signup + timedelta(days=10),
                dry_run=False,
            )
            self.assertEqual(s_day10["sent"], 0)
            self.assertEqual(len(self.state.resend_emails), 2)

            # Before Week 2, uid-d creates a job criteria -> must auto-disable reminders for uid-d
            self.state.criteria.append(
                {
                    "id": "cid-d1",
                    "user_id": "uid-d",
                    "name": "Product Leadership",
                    "active": True,
                }
            )

            # Day 14 (Week 2): only uid-c gets Reminder #2; uid-d is auto-disabled with no email
            s_w2 = agent.process_missing_criteria_reminders(
                self.sb,
                now_utc=base_signup + timedelta(days=14),
                dry_run=False,
            )
            self.assertEqual(s_w2["sent"], 1)
            self.assertEqual(s_w2["disabled"], 1)
            self.assertEqual(len(self.state.resend_emails), 3)
            self.assertEqual(self.state.resend_emails[2]["to"], ["inactive.user@gmail.com"])
            self.assertIn("Reminder 2 of 3", self.state.resend_emails[2]["text"])
            self.assertEqual(self.state.profiles[2]["criteria_reminder_count"], 2)
            self.assertTrue(self.state.profiles[3]["criteria_reminder_disabled"])

            # Day 21 (Week 3): uid-c gets Final Reminder (#3) and gets disabled automatically
            s_w3 = agent.process_missing_criteria_reminders(
                self.sb,
                now_utc=base_signup + timedelta(days=21),
                dry_run=False,
            )
            self.assertEqual(s_w3["sent"], 1)
            self.assertEqual(len(self.state.resend_emails), 4)
            self.assertEqual(self.state.resend_emails[3]["to"], ["inactive.user@gmail.com"])
            self.assertIn("Final Reminder (3 of 3)", self.state.resend_emails[3]["text"])
            self.assertEqual(self.state.profiles[2]["criteria_reminder_count"], 3)
            self.assertTrue(self.state.profiles[2]["criteria_reminder_disabled"])

            # Day 28 (Week 4): hard cap reached — 0 emails sent forever after
            s_w4 = agent.process_missing_criteria_reminders(
                self.sb,
                now_utc=base_signup + timedelta(days=28),
                dry_run=False,
            )
            self.assertEqual(s_w4["sent"], 0)
            self.assertEqual(len(self.state.resend_emails), 4)

    def test_secondary_portal_queries_cover_naukrigulf_michaelpage_india_uae_and_europe(self) -> None:
        prof = agent.SearchProfile(
            profile_id="test_portals",
            profile_name="Global Leadership",
            recipients=["usera@gmail.com"],
            search_keywords=["Director of IT"],
            locations={
                "India": ["Bengaluru", "Chennai"],
                "UAE": ["Dubai"],
                "UK": ["London"],
                "Germany": ["Frankfurt"],
                "France": ["Paris"],
                "Netherlands": ["Amsterdam"],
                "Switzerland": ["Zurich"],
                "Spain": ["Madrid"],
                "Italy": ["Milan"],
                "Europe": ["London", "Berlin"],
                "Remote": ["Global / Remote"],
            },
        )
        queries = agent.build_secondary_portal_queries(prof)
        joined = "\n".join(q for _, _, q in queries)

        for expected_site in (
            "site:naukrigulf.com",
            "site:michaelpage.ae",
            "site:michaelpage.co.in",
            "site:michaelpage.in",
            "site:michaelpage.co.uk",
            "site:michaelpage.de",
            "site:michaelpage.fr",
            "site:michaelpage.nl",
            "site:michaelpage.ch",
            "site:michaelpage.es",
            "site:michaelpage.it",
            "site:michaelpage.be",
            "site:michaelpage.ie",
            "site:michaelpage.at",
            "site:michaelpage.pl",
            "site:michaelpage.se",
            "site:michaelpage.pt",
            # Group 1: Direct Corporate ATS
            "site:jobs.ashbyhq.com",
            "site:icims.com",
            "site:taleo.net",
            # Group 2: India Senior / Tech / Finance
            "site:iimjobs.com",
            "site:foundit.in",
            "site:hirist.tech",
            "site:instahyre.com",
            # Group 3: Middle East
            "site:hays.ae",
            "site:founditgulf.com",
            "site:efinancialcareers.ae",
            # Group 4: Europe / UK
            "site:hays.co.uk",
            "site:hays.de",
            "site:reed.co.uk",
            "site:totaljobs.com",
            "site:efinancialcareers.co.uk",
            "site:welcometothejungle.com",
            # Group 5: Global Remote
            "site:weworkremotely.com",
            "site:remotive.com",
            "site:himalayas.app",
        ):
            self.assertIn(expected_site, joined)

        self.assertEqual(agent._detect_portal_source_label("https://www.naukrigulf.com/job-detail-123"), "Naukrigulf")
        self.assertEqual(agent._detect_portal_source_label("https://www.michaelpage.co.in/job-detail/cio"), "Michael Page India")
        self.assertEqual(agent._detect_portal_source_label("https://www.michaelpage.in/job-detail/cio"), "Michael Page India")
        self.assertEqual(agent._detect_portal_source_label("https://www.michaelpage.ae/job-detail/head-it"), "Michael Page UAE")
        self.assertEqual(agent._detect_portal_source_label("https://www.michaelpage.co.uk/job-detail/vp"), "Michael Page UK")
        self.assertEqual(agent._detect_portal_source_label("https://www.michaelpage.de/job-detail/dir"), "Michael Page Germany")
        self.assertEqual(agent._detect_portal_source_label("https://www.michaelpage.nl/job-detail/dir"), "Michael Page Netherlands")
        self.assertEqual(agent._detect_portal_source_label("https://www.michaelpage.fr/job-detail/dir"), "Michael Page France")
        self.assertEqual(agent._detect_portal_source_label("https://www.iimjobs.com/j/vp-it-123.html"), "IIMJobs")
        self.assertEqual(agent._detect_portal_source_label("https://www.foundit.in/job/dir-123"), "Foundit India")
        self.assertEqual(agent._detect_portal_source_label("https://www.hirist.tech/j/cto-123"), "Hirist")
        self.assertEqual(agent._detect_portal_source_label("https://www.instahyre.com/job-123"), "Instahyre")
        self.assertEqual(agent._detect_portal_source_label("https://www.hays.ae/job-detail/123"), "Hays UAE")
        self.assertEqual(agent._detect_portal_source_label("https://www.founditgulf.com/job/123"), "Foundit Gulf")
        self.assertEqual(agent._detect_portal_source_label("https://www.efinancialcareers.ae/jobs-123"), "eFinancialCareers UAE")
        self.assertEqual(agent._detect_portal_source_label("https://www.hays.co.uk/job-detail/123"), "Hays UK")
        self.assertEqual(agent._detect_portal_source_label("https://www.reed.co.uk/jobs/123"), "Reed UK")
        self.assertEqual(agent._detect_portal_source_label("https://www.totaljobs.com/job/123"), "Totaljobs UK")
        self.assertEqual(agent._detect_portal_source_label("https://www.welcometothejungle.com/en/companies/x/jobs/y"), "Welcome to the Jungle")
        self.assertEqual(agent._detect_portal_source_label("https://weworkremotely.com/remote-jobs/123"), "We Work Remotely")
        self.assertEqual(agent._detect_portal_source_label("https://remotive.com/remote-jobs/123"), "Remotive")
        self.assertEqual(agent._detect_portal_source_label("https://himalayas.app/companies/x/jobs/y"), "Himalayas")
        self.assertEqual(agent._detect_portal_source_label("https://jobs.ashbyhq.com/acme/123"), "Ashby")
        self.assertEqual(agent._detect_portal_source_label("https://careers-acme.icims.com/jobs/123/job"), "iCIMS")
        self.assertEqual(agent._detect_portal_source_label("https://acme.taleo.net/careersection/ex/jobdetail.ftl?job=123"), "Oracle Taleo")

    def test_dynamic_remote_geo_eligibility_filter_for_us_uae_india_worldwide(self) -> None:
        # User 1: India + UAE + Remote (NO USA)
        prof_in_uae = agent.SearchProfile(
            profile_id="p_in_uae",
            profile_name="India + UAE Exec",
            recipients=["usera@gmail.com"],
            locations={
                "India": ["Bengaluru", "Chennai"],
                "UAE": ["Dubai"],
                "Remote": ["Global / India-Eligible Remote"],
            },
        )
        # User 2: India + Remote ONLY (NO UAE, NO USA)
        prof_in_only = agent.SearchProfile(
            profile_id="p_in_only",
            profile_name="India Only Exec",
            recipients=["userb@gmail.com"],
            locations={
                "India": ["Bengaluru"],
                "Remote": ["Global / Remote"],
            },
        )
        # User 3: USA + Remote
        prof_us = agent.SearchProfile(
            profile_id="p_us",
            profile_name="US Exec",
            recipients=["userc@gmail.com"],
            locations={
                "USA": ["New York"],
                "Remote": ["Global / Remote"],
            },
        )

        # Verify JSON-LD applicantLocationRequirements parsing (like Himalayas/Greenhouse)
        himalayas_html = (
            '<html><head><script type="application/ld+json">'
            '{"@type":"JobPosting","title":"Senior Director, Retail",'
            '"applicantLocationRequirements":{"@type":"Country","name":"United States"}}'
            "</script></head><body><span>United States only</span></body></html>"
        )
        self.assertEqual(agent._extract_jsonld_applicant_geos(himalayas_html), {"US"})
        self.assertEqual(agent._extract_text_geo_restrictions("Senior Director - UAE only"), {"AE"})
        self.assertEqual(agent._extract_text_geo_restrictions("Remote (Worldwide)"), {"WORLDWIDE"})

        sample_postings = [
            {
                "title": "Senior Director, Retail",
                "organization": "Syndigo",
                "region": "Remote",
                "city": "Global / India-Eligible Remote",
                "location_detail": "Unverified Remote (Himalayas)",
                "snippet": "Senior Director, Retail at Syndigo — United States only",
                "apply_url": "https://himalayas.app/companies/syndigo/jobs/senior-director-retail",
                "source": "Himalayas",
            },
            {
                "title": "Head of IT",
                "organization": "GulfCorp",
                "region": "Remote",
                "city": "Global / Remote",
                "location_detail": "Unverified Remote (Himalayas)",
                "snippet": "Head of IT — UAE only",
                "apply_url": "https://himalayas.app/companies/gulfcorp/jobs/head-of-it",
                "source": "Himalayas",
            },
            {
                "title": "VP Engineering",
                "organization": "GlobalTech",
                "region": "Remote",
                "city": "Global / Remote",
                "location_detail": "Unverified Remote (Remotive)",
                "snippet": "VP Engineering — Work from anywhere / Worldwide",
                "apply_url": "https://remotive.com/remote-jobs/vp-eng",
                "source": "Remotive",
            },
        ]

        # India + UAE user: drops US-only, keeps UAE-only + Worldwide
        kept_in_uae, dropped_in_uae = agent.filter_remote_postings_by_geo(sample_postings, prof_in_uae, fetch_live=False)
        self.assertEqual(dropped_in_uae, 1)
        self.assertEqual([j["organization"] for j in kept_in_uae], ["GulfCorp", "GlobalTech"])

        # India-only user: drops BOTH US-only AND UAE-only, keeps Worldwide
        kept_in_only, dropped_in_only = agent.filter_remote_postings_by_geo(sample_postings, prof_in_only, fetch_live=False)
        self.assertEqual(dropped_in_only, 2)
        self.assertEqual([j["organization"] for j in kept_in_only], ["GlobalTech"])

        # US user: drops UAE-only, keeps US-only + Worldwide
        kept_us, dropped_us = agent.filter_remote_postings_by_geo(sample_postings, prof_us, fetch_live=False)
        self.assertEqual(dropped_us, 1)
        self.assertEqual([j["organization"] for j in kept_us], ["Syndigo", "GlobalTech"])

    def test_mandatory_local_language_filter_blocks_must_have_and_keeps_optional(self) -> None:
        prof_english = agent.SearchProfile(
            profile_id="p_en",
            profile_name="Global IT Leadership",
            recipients=["usera@gmail.com"],
            target_roles="Director, Head of IT, CIO",
            core_domain_profile="Retail Tech, ERP, Omnichannel",
            locations={"UAE": ["Dubai"], "Netherlands": ["Amsterdam"], "India": ["Bengaluru"]},
        )
        prof_arabic = agent.SearchProfile(
            profile_id="p_ar",
            profile_name="Arabic Speaking Leadership",
            recipients=["userb@gmail.com"],
            target_roles="Arabic Speaking Head of IT",
            core_domain_profile="Retail Tech, ERP",
            locations={"UAE": ["Dubai"]},
        )

        # Direct detector checks
        self.assertEqual(agent.detect_mandatory_local_languages(body_text="Arabic language is a must for this role."), {"Arabic"})
        self.assertEqual(agent.detect_mandatory_local_languages(body_text="Dutch is mandatory for stakeholder alignment."), {"Dutch"})
        self.assertEqual(agent.detect_mandatory_local_languages(body_text="Verhandlungssicheres Deutsch erforderlich."), {"German"})
        self.assertEqual(agent.detect_mandatory_local_languages(title="Arabic Speaking Director of IT"), {"Arabic"})
        # Optional / nice-to-have mentions must NOT be blocked
        self.assertEqual(agent.detect_mandatory_local_languages(body_text="Arabic is a plus, English required."), set())
        self.assertEqual(agent.detect_mandatory_local_languages(body_text="Dutch preferred but not required."), set())

        postings = [
            {
                "title": "Head of IT",
                "organization": "DesertRetail",
                "region": "UAE",
                "city": "Dubai",
                "snippet": "Leading retail group in Dubai. Arabic language is a must.",
                "apply_url": "https://ae.linkedin.com/jobs/view/1",
                "source": "LinkedIn",
            },
            {
                "title": "Director of Enterprise Systems",
                "organization": "BeneluxCorp",
                "region": "Netherlands",
                "city": "Amsterdam",
                "snippet": "Amsterdam HQ. Dutch is mandatory for board communication.",
                "apply_url": "https://nl.linkedin.com/jobs/view/2",
                "source": "LinkedIn",
            },
            {
                "title": "Director of Retail Tech",
                "organization": "GlobalRetail",
                "region": "UAE",
                "city": "Dubai",
                "snippet": "English-first environment; Arabic is a plus.",
                "apply_url": "https://ae.linkedin.com/jobs/view/3",
                "source": "LinkedIn",
            },
        ]

        # Standard English profile: blocks Arabic-must & Dutch-mandatory, keeps Arabic-is-a-plus
        kept_en, dropped_en = agent.filter_postings_by_mandatory_language(postings, prof_english, fetch_live=False)
        self.assertEqual(dropped_en, 2)
        self.assertEqual([j["organization"] for j in kept_en], ["GlobalRetail"])

        # Arabic-speaking profile: allows Arabic-must, still blocks Dutch-mandatory
        kept_ar, dropped_ar = agent.filter_postings_by_mandatory_language(postings, prof_arabic, fetch_live=False)
        self.assertEqual(dropped_ar, 1)
        self.assertEqual([j["organization"] for j in kept_ar], ["DesertRetail", "GlobalRetail"])

    def test_citizenship_and_local_only_restriction_filter(self) -> None:
        # User from India searching BOTH India + Saudi Arabia + UAE (default Home = India)
        prof_india_home = agent.SearchProfile(
            profile_id="p_in_home",
            profile_name="India + GCC IT Leadership",
            recipients=["usera@gmail.com"],
            target_roles="Director, Head of IT, CIO",
            core_domain_profile="Retail Tech, Omnichannel, ERP",
            negative_filters="Helpdesk; [Exclude Foreign Citizen/Local-Only; Home: India]",
            locations={"Saudi Arabia": ["Riyadh"], "UAE": ["Dubai"], "India": ["Bengaluru"]},
        )
        # User who explicitly disabled Citizen/Local-Only exclusion
        prof_allow_all = agent.SearchProfile(
            profile_id="p_allow",
            profile_name="No Citizen Exclusion",
            recipients=["userb@gmail.com"],
            target_roles="Director, Head of IT",
            negative_filters="[Allow Citizen/Local-Only]",
            locations={"Saudi Arabia": ["Riyadh"], "UAE": ["Dubai"]},
        )

        # Direct detection checks
        self.assertEqual(agent.detect_citizenship_restriction(body_text="Riyadh role - Local only.", region="Saudi Arabia")[0], "SA")
        self.assertEqual(agent.detect_citizenship_restriction(body_text="Open to Saudi Nationals only under Saudization.", region="Saudi Arabia")[0], "SA")
        self.assertEqual(agent.detect_citizenship_restriction(body_text="Emiratisation role for UAE Nationals.", region="UAE")[0], "AE")
        self.assertEqual(agent.detect_citizenship_restriction(body_text="Bengaluru role - Local candidates only.", region="India")[0], "IN")
        self.assertEqual(agent.detect_citizenship_restriction(body_text="Must hold US citizenship.", region="USA")[0], "US")
        self.assertEqual(agent.detect_citizenship_restriction(body_text="Relocation and visa sponsorship provided in Riyadh.", region="Saudi Arabia")[0], "")

        postings = [
            {
                "title": "Director of IT (Local Only)",
                "organization": "RiyadhRetail",
                "region": "Saudi Arabia",
                "city": "Riyadh",
                "snippet": "Riyadh HQ — Local only.",
                "apply_url": "https://sa.linkedin.com/jobs/view/11",
                "source": "LinkedIn",
            },
            {
                "title": "Head of Digital — Emiratisation",
                "organization": "DubaiGroup",
                "region": "UAE",
                "city": "Dubai",
                "snippet": "Open exclusively to UAE Nationals (Nafis program).",
                "apply_url": "https://ae.linkedin.com/jobs/view/12",
                "source": "LinkedIn",
            },
            {
                "title": "VP IT — Bengaluru",
                "organization": "IndiaRetailCo",
                "region": "India",
                "city": "Bengaluru",
                "snippet": "Bengaluru HQ — Indian citizens / local candidates only.",
                "apply_url": "https://in.linkedin.com/jobs/view/14",
                "source": "LinkedIn",
            },
            {
                "title": "Group CIO",
                "organization": "GulfOmnichannel",
                "region": "Saudi Arabia",
                "city": "Riyadh",
                "snippet": "International retail transformation leadership in Riyadh; expats welcome.",
                "apply_url": "https://sa.linkedin.com/jobs/view/13",
                "source": "LinkedIn",
            },
        ]

        # Home = India: keeps India local role + open Saudi expat role; drops Saudi local-only & UAE Emiratisation
        kept_in, dropped_in = agent.filter_postings_by_citizenship_restriction(postings, prof_india_home, fetch_live=False)
        self.assertEqual(dropped_in, 2)
        self.assertEqual([j["organization"] for j in kept_in], ["IndiaRetailCo", "GulfOmnichannel"])

        # Exclusion disabled: keeps all 4 roles
        kept_all, dropped_all = agent.filter_postings_by_citizenship_restriction(postings, prof_allow_all, fetch_live=False)
        self.assertEqual(dropped_all, 0)
        self.assertEqual(len(kept_all), 4)


if __name__ == "__main__":
    unittest.main()
