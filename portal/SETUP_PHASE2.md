# Phase 2 Setup & Testing Guide — Multi-Tenant Worker + Resend + Data Migration

Phase 2 connects your daily Python worker (`agent.py`) to **Supabase** (multi-tenant criteria + per-user job tracking) and **Resend** (zero-cost transactional email delivery with Excel attachments), while keeping your existing local Excel + SQLite + Gmail pipeline **100% intact** until you flip the secrets on.

---

## Step 1 — Get Your Keys (Zero-Cost Tier)

1. **Supabase Service Role Key** (Backend worker ONLY — **NEVER** put this in `portal/config.js`!):
   - Open your Supabase project → **Project Settings → API**
   - Copy:
     - `Project URL` → `SUPABASE_URL`
     - `service_role` secret key → `SUPABASE_SERVICE_ROLE_KEY`
2. **Resend API Key** (Free tier: 3,000 emails/month, 100/day):
   - Sign up at https://resend.com → **API Keys → Create API Key**
   - Copy `re_...` → `RESEND_API_KEY`
   - **Important note without a custom domain yet:**
     - Using Resend's default sender `onboarding@resend.dev` allows sending test emails to **your own Resend account email** only.
     - To email arbitrary external users (e.g., User B's Gmail/Outlook/Zoho), either:
       - Verify a custom domain in Resend later (free DNS TXT/DKIM records on Cloudflare), **OR**
       - Keep `EMAIL_PROVIDER=gmail` temporarily while testing multi-user emails before adding a custom domain.

---

## Step 2 — Migrate User A's Existing 2 Criteria & Historic Jobs to Supabase

1. Sign in once on your Cloudflare Pages portal as **User A** (so Supabase creates your `jd_user_profiles` row).
2. Add `SUPABASE_URL` and `SUPABASE_SERVICE_ROLE_KEY` to your local `.env` (gitignored).
3. First run a **dry-run preview** (writes nothing):
   ```powershell
   .venv\Scripts\python.exe migrate_to_supabase.py --email sudhakar.ramamoorthy@gmail.com --dry-run
   ```
4. Once counts look right, run the live idempotent migration:
   ```powershell
   .venv\Scripts\python.exe migrate_to_supabase.py --email sudhakar.ramamoorthy@gmail.com
   ```
5. Refresh the web portal as **User A** — you will immediately see your **2 criteria** (`Executive IT Leadership` and `Finance Leadership Job Digest`) plus all historic jobs in the **Tracked Jobs** tab!

---

## Step 3 — Safe Multi-Tenant Test Run (Zero Impact to Other Users)

Before activating GitHub Actions cloud mode, test locally against Supabase with safe overrides:

1. **Dry-run (reads Supabase, scouts live jobs, scores with Gemini, builds HTML + Excel in memory, writes NOTHING & sends NO email):**
   ```powershell
   $env:STORAGE_MODE="supabase"
   $env:DRY_RUN="true"
   $env:TEST_USER_EMAIL="sudhakar.ramamoorthy@gmail.com"
   .venv\Scripts\python.exe agent.py
   ```
2. **Live staging test (sends actual email ONLY to your own test inbox):**
   ```powershell
   $env:STORAGE_MODE="supabase"
   $env:DRY_RUN="false"
   $env:TEST_USER_EMAIL="sudhakar.ramamoorthy@gmail.com"
   $env:TEST_RECIPIENT_OVERRIDE="sudhakar.ramamoorthy@gmail.com"
   .venv\Scripts\python.exe agent.py
   ```

---

## Step 4 — Enable Cloud Multi-Tenant Mode in GitHub Actions

In GitHub → **Settings → Secrets and variables → Actions**, add:
- `SUPABASE_URL`
- `SUPABASE_SERVICE_ROLE_KEY`
- `RESEND_API_KEY` *(optional — omit or set `EMAIL_PROVIDER=gmail` if you want to keep Gmail SMTP until you attach a custom domain to Resend)*
- `RESEND_FROM` *(e.g., `Job Digest Agent <onboarding@resend.dev>` or `Job Digest Agent <digest@yourdomain.com>`)*

When `SUPABASE_URL` and `SUPABASE_SERVICE_ROLE_KEY` are present in GitHub Secrets, the daily **10:00 AM IST** run automatically executes across **all active users' criteria** in Supabase, deduplicates in `jd_tracked_jobs`, reuses a shared per-run LinkedIn scrape cache, and emails each user's criteria to Recipient #1, #2, and #3 with an in-memory `.xlsx` tracker attached (no user data is ever committed to Git!).
