#!/usr/bin/env python3
"""Local Web Configuration & Job Tracker UI for the Multi-Profile Job Digest Agent.

Serves a clean HTML dashboard on http://127.0.0.1:8765 backed directly by:
  - `config/Job_Digest_Criteria#N.xlsx` (source of truth for search criteria & locations)
  - `job_agent.db` (SQLite deduplication & live portal expiry status store)
  - `output/<Profile_ID>_jobs.xlsx` (per-profile downloadable Excel trackers)

Edits made in the HTML UI write directly to `config/*.xlsx`, and the one-click
"Save & Sync to GitHub" action pushes updated configs so the daily 7:45 AM IST
GitHub Actions cron picks them up automatically.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import urllib.parse
from datetime import datetime
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

from openpyxl import Workbook, load_workbook
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter

try:
    from dotenv import load_dotenv
except ImportError:
    load_dotenv = None

import agent

BASE_DIR = Path(__file__).resolve().parent
UI_DIR = BASE_DIR / "ui"
CONFIG_DIR = agent.CONFIG_DIR
OUTPUT_DIR = agent.DEFAULT_OUTPUT_DIR
DB_PATH = agent.DEFAULT_DB_PATH

HOST = os.getenv("UI_HOST", "127.0.0.1")
PORT = int(os.getenv("UI_PORT", "8765"))

SAFE_PROFILE_ID_RE = re.compile(r"^[a-zA-Z0-9_#-]{2,64}$")


# ---------------------------------------------------------------------------
# Excel Config Read / Write Helpers (config/*.xlsx)
# ---------------------------------------------------------------------------


def _validate_profile_id(profile_id: str) -> str:
    pid = (profile_id or "").strip()
    if not SAFE_PROFILE_ID_RE.match(pid):
        raise ValueError(
            "Profile_ID must be 2–64 characters using only letters, numbers, '_', '-', or '#' "
            "(e.g., Job_Digest_Criteria#3)."
        )
    return pid


def _style_config_sheet(ws: Any, col_widths: dict[int, int], status_cols: tuple[int, ...] = ()) -> None:
    header_fill = PatternFill(start_color="0F172A", end_color="0F172A", fill_type="solid")
    header_font = Font(name="Calibri", size=11, bold=True, color="FFFFFF")
    body_font = Font(name="Calibri", size=10.5, color="0F172A")
    thin_side = Side(style="thin", color="CBD5E1")
    border = Border(left=thin_side, right=thin_side, top=thin_side, bottom=thin_side)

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
            val = str(cell.value or "").strip().upper()
            if cell.column in status_cols and val in ("YES", "NO"):
                if val == "YES":
                    cell.fill = PatternFill(start_color="DCFCE7", end_color="DCFCE7", fill_type="solid")
                    cell.font = Font(name="Calibri", size=10.5, bold=True, color="166534")
                else:
                    cell.fill = PatternFill(start_color="F1F5F9", end_color="F1F5F9", fill_type="solid")
                    cell.font = Font(name="Calibri", size=10.5, bold=True, color="64748B")

    for col_idx, width in col_widths.items():
        ws.column_dimensions[get_column_letter(col_idx)].width = width


def list_all_profile_configs() -> list[dict[str, Any]]:
    """Read ALL config/*.xlsx files (both Active=YES and Active=NO) for UI editing."""
    CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    excel_files = sorted(
        [p for p in CONFIG_DIR.glob("*.xlsx") if not p.name.startswith("~$")],
        key=agent._natural_sort_key,
    )

    items: list[dict[str, Any]] = []
    for xlsx_path in excel_files:
        try:
            wb = load_workbook(xlsx_path, data_only=True)
            sheet_map = {name.strip().lower(): name for name in wb.sheetnames}
            p_sheet = sheet_map.get("profile") or sheet_map.get("profiles")
            l_sheet = sheet_map.get("locations")
            if not p_sheet or not l_sheet:
                continue

            p_rows = agent._read_excel_sheet_as_dicts(wb[p_sheet])
            l_rows = agent._read_excel_sheet_as_dicts(wb[l_sheet])
            if not p_rows:
                continue

            row = p_rows[0]
            pid = row.get("profile_id", "").strip() or xlsx_path.stem
            locations = []
            for lrow in l_rows:
                region = (
                    lrow.get("country / region")
                    or lrow.get("country/region")
                    or lrow.get("region")
                    or ""
                ).strip()
                city = (
                    lrow.get("city / hub")
                    or lrow.get("city/hub")
                    or lrow.get("city")
                    or ""
                ).strip()
                active = (lrow.get("active", "YES").strip().upper() or "YES")
                if region or city:
                    locations.append({"region": region, "city": city, "active": active == "YES"})

            try:
                min_score = int(float(row.get("min_match_score", "80") or "80"))
            except ValueError:
                min_score = 80
            try:
                green_thr = int(float(row.get("green_threshold", "85") or "85"))
            except ValueError:
                green_thr = 85

            items.append(
                {
                    "profile_id": pid,
                    "profile_name": row.get("profile_name", "").strip() or pid,
                    "active": row.get("active", "NO").strip().upper() == "YES",
                    "recipient_email": row.get("recipient_email", "").strip(),
                    "min_match_score": min_score,
                    "green_threshold": green_thr,
                    "target_roles": (
                        row.get("target_seniority_roles") or row.get("target_roles") or ""
                    ).strip(),
                    "excluded_roles": row.get("excluded_roles", "").strip(),
                    "core_domain_profile": row.get("core_domain_profile", "").strip(),
                    "negative_filters": row.get("negative_filters", "").strip(),
                    "search_keywords": row.get("search_keywords", "").strip(),
                    "comp_format": row.get("comp_format", "").strip()
                    or "Monthly Gross in INR Lakhs (e.g., ₹10.0 L – ₹14.2 L/mo)",
                    "locations": locations,
                    "filename": xlsx_path.name,
                }
            )
        except Exception as exc:
            items.append(
                {
                    "profile_id": xlsx_path.stem,
                    "profile_name": f"{xlsx_path.stem} (Parse Error)",
                    "active": False,
                    "error": str(exc),
                    "locations": [],
                    "filename": xlsx_path.name,
                }
            )
    return items


def save_profile_config(payload: dict[str, Any]) -> dict[str, Any]:
    """Validate and save a profile configuration directly to config/<Profile_ID>.xlsx."""
    pid = _validate_profile_id(str(payload.get("profile_id", "")))
    profile_name = str(payload.get("profile_name") or pid).strip()
    active_str = "YES" if payload.get("active") in (True, "YES", "yes", "true", 1) else "NO"
    recipient_email = str(payload.get("recipient_email") or "").strip()

    min_score = max(0, min(99, int(payload.get("min_match_score", 80))))
    green_thr = max(min_score, min(99, int(payload.get("green_threshold", 85))))
    target_roles = str(payload.get("target_roles") or "").strip()
    excluded_roles = str(payload.get("excluded_roles") or "").strip()
    core_domain = str(payload.get("core_domain_profile") or "").strip()
    negative_filters = str(payload.get("negative_filters") or "").strip()
    search_keywords = str(payload.get("search_keywords") or "").strip()
    comp_format = str(payload.get("comp_format") or "Monthly Gross in INR Lakhs (e.g., ₹10.0 L – ₹14.2 L/mo)").strip()

    raw_locations = payload.get("locations") or []
    clean_locations: list[tuple[str, str, str]] = []
    for loc in raw_locations:
        if not isinstance(loc, dict):
            continue
        region = str(loc.get("region") or "").strip()
        city = str(loc.get("city") or "").strip()
        loc_active = "YES" if loc.get("active", True) in (True, "YES", "yes", "true", 1) else "NO"
        if region and city:
            clean_locations.append((region, city, loc_active))

    if not clean_locations:
        raise ValueError("Please add at least one target location (Country / Region and City / Hub).")

    CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    wb = Workbook()

    ws_profile = wb.active
    ws_profile.title = "Profile"
    ws_profile.append(
        [
            "Profile_ID",
            "Profile_Name",
            "Active",
            "Recipient_Email",
            "Min_Match_Score",
            "Green_Threshold",
            "Target_Seniority_Roles",
            "Excluded_Roles",
            "Core_Domain_Profile",
            "Negative_Filters",
            "Search_Keywords",
            "Comp_Format",
        ]
    )
    ws_profile.append(
        [
            pid,
            profile_name,
            active_str,
            recipient_email,
            min_score,
            green_thr,
            target_roles,
            excluded_roles,
            core_domain,
            negative_filters,
            search_keywords,
            comp_format,
        ]
    )
    _style_config_sheet(
        ws_profile,
        {1: 24, 2: 36, 3: 10, 4: 28, 5: 16, 6: 16, 7: 34, 8: 34, 9: 54, 10: 46, 11: 42, 12: 32},
        status_cols=(3,),
    )
    ws_profile.row_dimensions[2].height = 90

    ws_locs = wb.create_sheet(title="Locations")
    ws_locs.append(["Country / Region", "City / Hub", "Active"])
    for region, city, loc_active in clean_locations:
        ws_locs.append([region, city, loc_active])
    _style_config_sheet(ws_locs, {1: 22, 2: 32, 3: 12}, status_cols=(3,))

    ws_help = wb.create_sheet(title="Instructions")
    ws_help.append(["Topic", "How This Per-Criteria Config File Works"])
    ws_help.append(
        [
            "Managed by Web UI & Excel",
            f"Saved via Web Configuration Studio on {datetime.now(agent.IST).strftime('%Y-%m-%d %H:%M IST')}. "
            "You can edit this file either from the HTML UI or directly in Excel; push to GitHub so the daily 7:45 AM IST cron picks up changes.",
        ]
    )
    _style_config_sheet(ws_help, {1: 30, 2: 92})
    ws_help.row_dimensions[2].height = 46

    out_path = CONFIG_DIR / f"{pid}.xlsx"
    wb.save(out_path)
    return {"saved": True, "profile_id": pid, "filename": out_path.name}


def delete_profile_config(profile_id: str) -> dict[str, Any]:
    pid = _validate_profile_id(profile_id)
    target = CONFIG_DIR / f"{pid}.xlsx"
    if not target.exists():
        raise FileNotFoundError(f"Config file not found: {target.name}")
    target.unlink()
    return {"deleted": True, "profile_id": pid}


# ---------------------------------------------------------------------------
# SQLite Job Tracker Queries & Git Sync Helpers
# ---------------------------------------------------------------------------


def get_jobs_payload(profile_id: str) -> dict[str, Any]:
    pid = _validate_profile_id(profile_id)
    all_cfgs = {c["profile_id"]: c for c in list_all_profile_configs()}
    cfg = all_cfgs.get(pid)
    min_score = int(cfg["min_match_score"]) if cfg else 80
    green_thr = int(cfg["green_threshold"]) if cfg else 85

    stub_profile = agent.SearchProfile(
        profile_id=pid,
        profile_name=cfg["profile_name"] if cfg else pid,
        recipients=[],
        min_match_score=min_score,
        green_threshold=green_thr,
    )
    jobs = agent.get_qualifying_jobs_for_profile(stub_profile, db_path=DB_PATH, include_expired=True, lookback_days=0)

    for j in jobs:
        try:
            j["date_added"] = datetime.fromisoformat(j["created_at"]).astimezone(agent.IST).strftime("%Y-%m-%d")
        except ValueError:
            j["date_added"] = str(j.get("created_at", ""))[:10]

    excel_path = stub_profile.output_excel_path(OUTPUT_DIR)
    counts = {
        "total": len(jobs),
        "active": sum(1 for j in jobs if j["status"] == agent.STATUS_ACTIVE),
        "about_to_expire": sum(1 for j in jobs if j["status"] == agent.STATUS_ABOUT_TO_EXPIRE),
        "expired": sum(1 for j in jobs if j["status"] == agent.STATUS_EXPIRED),
    }
    return {
        "profile_id": pid,
        "min_match_score": min_score,
        "green_threshold": green_thr,
        "counts": counts,
        "excel_exists": excel_path.exists(),
        "excel_filename": excel_path.name,
        "jobs": jobs,
    }


def _run_git(args: list[str]) -> tuple[int, str]:
    proc = subprocess.run(
        ["git", *args],
        cwd=str(BASE_DIR),
        capture_output=True,
        text=True,
        timeout=30,
    )
    output = (proc.stdout + "\n" + proc.stderr).strip()
    return proc.returncode, output


def get_git_status_payload() -> dict[str, Any]:
    code, status_out = _run_git(["status", "--short", "config", "output", "job_agent.db"])
    changed_files = [line.strip() for line in status_out.splitlines() if line.strip()] if code == 0 else []
    _, branch_out = _run_git(["rev-parse", "--abbrev-ref", "HEAD"])
    _, ahead_out = _run_git(["rev-list", "--count", "origin/main..HEAD"])
    try:
        ahead_commits = int(ahead_out.strip())
    except ValueError:
        ahead_commits = 0
    return {
        "branch": branch_out.strip() or "main",
        "changed_files": changed_files,
        "ahead_commits": ahead_commits,
        "in_sync": len(changed_files) == 0 and ahead_commits == 0,
    }


def sync_configs_to_github() -> dict[str, Any]:
    _run_git(["add", "config"])
    if (OUTPUT_DIR).exists():
        _run_git(["add", "output"])
    if DB_PATH.exists():
        _run_git(["add", "job_agent.db"])

    diff_code, _ = _run_git(["diff", "--cached", "--quiet"])
    commit_msg = ""
    if diff_code != 0:
        c_code, c_out = _run_git(["commit", "-m", "chore: update job search criteria configs via Web UI"])
        if c_code != 0:
            raise RuntimeError(f"git commit failed: {c_out}")
        commit_msg = c_out

    p_code, p_out = _run_git(["push", "origin", "main"])
    if p_code != 0:
        raise RuntimeError(f"git push failed: {p_out}")
    return {"synced": True, "commit": commit_msg or "No new local changes; pushed existing commits.", "push": p_out}


def _find_active_search_profile(profile_id: str) -> agent.SearchProfile:
    pid = _validate_profile_id(profile_id)
    target_path = CONFIG_DIR / f"{pid}.xlsx"
    if not target_path.exists():
        raise FileNotFoundError(f"Config file not found: config/{pid}.xlsx")
    wb = load_workbook(target_path, data_only=True)
    # Temporarily allow running even if user tests a profile before enabling Active=YES
    sheet_map = {name.strip().lower(): name for name in wb.sheetnames}
    p_sheet = sheet_map.get("profile") or sheet_map.get("profiles")
    if p_sheet:
        ws = wb[p_sheet]
        headers = [str(c.value or "").strip().lower() for c in ws[1]]
        if "active" in headers:
            ws.cell(row=2, column=headers.index("active") + 1, value="YES")
    parsed = agent._parse_config_workbook(wb, default_profile_id=pid, source_label=f"config/{pid}.xlsx")
    if not parsed:
        raise ValueError(f"Profile '{pid}' has no active locations to scout.")
    return parsed[0]


# ---------------------------------------------------------------------------
# HTTP Request Handler
# ---------------------------------------------------------------------------


class ConfigStudioHandler(BaseHTTPRequestHandler):
    """REST API + static HTML handler for the Job Digest Configuration Studio."""

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
        sys.stdout.write(f"[UI] {self.address_string()} - {format % args}\n")
        sys.stdout.flush()

    def _send_json(self, data: Any, status: int = HTTPStatus.OK) -> None:
        raw = json.dumps(data, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(raw)

    def _send_file(self, path: Path, content_type: str, download_name: str | None = None) -> None:
        if not path.exists() or not path.is_file():
            self._send_json({"error": f"File not found: {path.name}"}, HTTPStatus.NOT_FOUND)
            return
        raw = path.read_bytes()
        self.send_response(HTTPStatus.OK)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(raw)))
        if download_name:
            self.send_header("Content-Disposition", f'attachment; filename="{download_name}"')
        self.end_headers()
        self.wfile.write(raw)

    def _read_json_body(self) -> dict[str, Any]:
        length = int(self.headers.get("Content-Length", "0") or "0")
        if length <= 0:
            return {}
        raw = self.rfile.read(length)
        return json.loads(raw.decode("utf-8"))

    def do_GET(self) -> None:  # noqa: N802
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path
        query = urllib.parse.parse_qs(parsed.query)

        try:
            if path in ("/", "/index.html"):
                self._send_file(UI_DIR / "index.html", "text/html; charset=utf-8")
                return

            if path == "/api/health":
                self._send_json({"status": "ok", "time_ist": datetime.now(agent.IST).isoformat(timespec="seconds")})
                return

            if path == "/api/profiles":
                self._send_json(
                    {
                        "profiles": list_all_profile_configs(),
                        "default_sender_configured": bool(os.getenv("GMAIL_USER", "").strip()),
                    }
                )
                return

            if path == "/api/jobs":
                pid = (query.get("profile_id") or [agent.DEFAULT_PROFILE_ID])[0]
                self._send_json(get_jobs_payload(pid))
                return

            if path == "/api/git/status":
                self._send_json(get_git_status_payload())
                return

            if path.startswith("/api/download/config/"):
                pid = _validate_profile_id(urllib.parse.unquote(path.removeprefix("/api/download/config/")))
                self._send_file(
                    CONFIG_DIR / f"{pid}.xlsx",
                    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                    download_name=f"{pid}.xlsx",
                )
                return

            if path.startswith("/api/download/output/"):
                pid = _validate_profile_id(urllib.parse.unquote(path.removeprefix("/api/download/output/")))
                out_path = OUTPUT_DIR / f"{pid}_jobs.xlsx"
                self._send_file(
                    out_path,
                    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                    download_name=out_path.name,
                )
                return

            self._send_json({"error": "Not found"}, HTTPStatus.NOT_FOUND)
        except ValueError as exc:
            self._send_json({"error": str(exc)}, HTTPStatus.BAD_REQUEST)
        except Exception as exc:
            self._send_json({"error": str(exc)}, HTTPStatus.INTERNAL_SERVER_ERROR)

    def do_POST(self) -> None:  # noqa: N802
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path

        try:
            if path == "/api/profiles":
                payload = self._read_json_body()
                result = save_profile_config(payload)
                self._send_json(result, HTTPStatus.OK)
                return

            if path == "/api/git/sync":
                result = sync_configs_to_github()
                self._send_json(result, HTTPStatus.OK)
                return

            if path.startswith("/api/check-expiry/"):
                pid = _validate_profile_id(urllib.parse.unquote(path.removeprefix("/api/check-expiry/")))
                profile = _find_active_search_profile(pid)
                stats = agent.check_and_update_job_statuses(profile, db_path=DB_PATH)
                excel_path = agent.export_profile_excel(profile, db_path=DB_PATH, output_dir=OUTPUT_DIR)
                self._send_json({"checked": True, "expiry_stats": stats, "excel": excel_path.name})
                return

            if path.startswith("/api/run/"):
                pid = _validate_profile_id(urllib.parse.unquote(path.removeprefix("/api/run/")))
                profile = _find_active_search_profile(pid)
                result = agent.run_profile_pipeline(profile, db_path=DB_PATH, output_dir=OUTPUT_DIR)
                self._send_json({"ran": True, "result": result})
                return

            self._send_json({"error": "Not found"}, HTTPStatus.NOT_FOUND)
        except ValueError as exc:
            self._send_json({"error": str(exc)}, HTTPStatus.BAD_REQUEST)
        except Exception as exc:
            self._send_json({"error": str(exc)}, HTTPStatus.INTERNAL_SERVER_ERROR)

    def do_DELETE(self) -> None:  # noqa: N802
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path
        try:
            if path.startswith("/api/profiles/"):
                pid = _validate_profile_id(urllib.parse.unquote(path.removeprefix("/api/profiles/")))
                result = delete_profile_config(pid)
                self._send_json(result, HTTPStatus.OK)
                return
            self._send_json({"error": "Not found"}, HTTPStatus.NOT_FOUND)
        except FileNotFoundError as exc:
            self._send_json({"error": str(exc)}, HTTPStatus.NOT_FOUND)
        except ValueError as exc:
            self._send_json({"error": str(exc)}, HTTPStatus.BAD_REQUEST)
        except Exception as exc:
            self._send_json({"error": str(exc)}, HTTPStatus.INTERNAL_SERVER_ERROR)


def main() -> None:
    if load_dotenv is not None:
        load_dotenv(BASE_DIR / ".env")
    agent.init_db(DB_PATH).close()

    server = ThreadingHTTPServer((HOST, PORT), ConfigStudioHandler)
    url = f"http://{HOST}:{PORT}"
    print(f"Job Digest Configuration Studio running at {url}")
    print("Press Ctrl+C to stop.")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nShutting down Configuration Studio...")
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
