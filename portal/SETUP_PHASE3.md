# Phase 3 — Production Security Hardening, Private Repo & Automated E2E CI

Phase 3 locks down your live multi-tenant Job Digest platform (`https://dailyjobposting.sudhakar-ramamoorthy.workers.dev`) and establishes safe, zero-impact E2E testing for all future features and fixes.

---

## 1. Flip Your GitHub Repository from Public to Private (1 Min — Recommended)

Making the repo **Private** hides your legacy local `config/*.xlsx`, `output/`, and historic `job_agent.db` commits from the public internet without breaking any live automation:

1. Open **https://github.com/sudhakarramamoorthy/aiagent_jobpostingdailydigest/settings**.
2. Scroll to the bottom (**Danger Zone**) → click **Change visibility** → **Change to private** → confirm.
3. **What continues working automatically on a Private repo:**
   - **Cloudflare Workers (`dailyjobposting`):** Auto-deploys `portal/` on every push to `main` via your authorized GitHub App connection.
   - **GitHub Actions (10:00 AM IST daily run + E2E CI):** Private repos include 2,000 free GitHub Actions minutes/month (your daily run uses ~30–60 min/month total).
   - **`cron-job.org` daily trigger:** Your existing fine-grained PAT already has `Actions: Read and write` scoped to this repository.

---

## 2. How to Safely Test Future Features (A/B & Pre-Merge E2E Without Impacting Live Users)

Every push and Pull Request now automatically triggers **`.github/workflows/ci_e2e_test.yml`** on Python 3.11 + Node 20 with **zero access to production secrets or live Supabase data**:

1. **Automated CI Checks (`tests/test_agent_e2e.py`):**
   - Python 3.11 AST & `py_compile` audit (blocks any Python 3.11 syntax regressions before merge).
   - Frontend JS syntax check (`node --check portal/config.js portal/app.js`) + DOM ID cross-check (`portal/index.html` vs `portal/app.js`).
   - Secret leak guard (fails CI immediately if `sb_secret_` or `GOCSPX-` ever appears in `portal/`).
   - Supabase RLS schema check (`jd_user_profiles`, `jd_job_criteria`, `jd_tracked_jobs`, `auth.uid() = user_id`).
   - Mocked multi-tenant Supabase + Resend E2E pipeline: User A (2 criteria) vs User B (5 criteria) isolation, 3-slot recipients (#1/#2/#3), shared LinkedIn scrape cache, in-memory Excel generation, `High/Medium/Low Relevance` naming, consolidated fallback, and `DRY_RUN=true`.
   - Monthly 30-day purge logic (1st of month IST vs non-1st day across both Supabase and SQLite).

2. **Safe Feature / A/B Testing Workflow:**
   - Create a feature branch (e.g. `git checkout -b feat/new-filter`) and open a **Pull Request** to `main`.
   - **GitHub Actions CI** automatically runs all E2E tests on the PR.
   - **Cloudflare Workers** can generate an isolated **Preview URL** for the branch so you can test UI changes live without affecting `dailyjobposting.sudhakar-ramamoorthy.workers.dev`.
   - For backend live staging tests locally without emailing other users:
     ```powershell
     $env:STORAGE_MODE="supabase"
     $env:DRY_RUN="true"
     $env:TEST_USER_EMAIL="sudhakar.ramamoorthy@gmail.com"
     .venv\Scripts\python.exe agent.py
     ```
   - Merge to `main` only after CI shows a green checkmark!

---

## 3. Optional Later Upgrades (When Ready)
- **Custom Domain + Resend:** Attach a custom domain (e.g., `jobdigest.in`) to Cloudflare + verify DNS in Resend (3,000 free emails/month) and add `RESEND_API_KEY` + `RESEND_FROM` to GitHub Secrets.
- **Google OAuth Production Mode:** In Google Cloud Console (`corded-racer-518318-m0`) → **OAuth consent screen → Audience**, ensure **Publishing status** is **In production** so any external Google user (not only listed test emails) can sign in seamlessly.
