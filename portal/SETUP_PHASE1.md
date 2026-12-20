# Phase 1 Setup Guide: Cloudflare Pages + Supabase Multi-Tenant Portal

This guide connects your existing **Supabase** project to the multi-tenant **Job Digest Portal** (`portal/`) and publishes it on a free **Cloudflare Pages** subdomain (`https://<your-project>.pages.dev`).

> Your existing daily production pipeline (`agent.py` + `config/*.xlsx`) is **completely untouched** in Phase 1.

---

## Step 1: Run the Multi-Tenant Schema in Supabase (1 min)
1. Open your Supabase Dashboard → **SQL Editor → New query**.
2. Paste the entire contents of [`supabase/schema.sql`](../supabase/schema.sql) and click **Run**.
3. This safely creates 3 dedicated tables (`jd_user_profiles`, `jd_job_criteria`, `jd_tracked_jobs`) with strict **Row-Level Security (`auth.uid() = user_id`)** and a per-user criteria quota trigger (default: `5` per user) without touching any other tables in your Supabase project.

---

## Step 2: Enable Authentication (Google 2FA + Any Email + TOTP 2FA)
1. **Email Provider (Any Email Service):**
   - In Supabase → **Authentication → Providers → Email** → ensure **Enable Email provider** is **ON**.
2. **Google OAuth (Inherits Google 2FA automatically):**
   - In Google Cloud Console → **APIs & Services → Credentials → Create OAuth Client ID (Web application)**.
   - Add **Authorized redirect URI:** `https://<YOUR-SUPABASE-REF>.supabase.co/auth/v1/callback`
   - Copy the **Client ID** and **Client Secret** into Supabase → **Authentication → Providers → Google** and toggle **Enabled ON**.
3. **Authenticator App (TOTP 2FA) for Non-Gmail Users:**
   - In Supabase → **Authentication → Multi-Factor** → ensure **TOTP (App Authenticator)** is **Enabled**.
4. **Redirect URLs:**
   - In Supabase → **Authentication → URL Configuration**, add your Cloudflare Pages URL (e.g., `https://<your-project>.pages.dev`) under **Site URL** and **Redirect URLs**.

---

## Step 3: Add Your Public Supabase Keys to `portal/config.js`
Open [`portal/config.js`](config.js) and paste your Supabase **Project URL** and **anon public key** (from Supabase → **Project Settings → API**):

```js
window.PORTAL_CONFIG = {
  APP_NAME: "Job Digest Portal",
  SUPABASE_URL: "https://<YOUR-SUPABASE-REF>.supabase.co",
  SUPABASE_ANON_KEY: "<YOUR-SUPABASE-ANON-PUBLIC-KEY>",
};
```
*(The `anon` key is safe for public frontends because PostgreSQL Row-Level Security blocks every unauthorized query at the database level.)*

---

## Step 4: Deploy to Cloudflare Pages (`*.pages.dev` — Free)
1. Log in to [dash.cloudflare.com](https://dash.cloudflare.com) → **Workers & Pages → Create → Pages → Connect to Git**.
2. Select your repository (`aiagent_jobpostingdailydigest`).
3. Configure build settings:
   - **Production branch:** `main`
   - **Framework preset:** `None`
   - **Build command:** *(leave empty)*
   - **Build output directory:** `portal`
4. Click **Save and Deploy** → within ~30 seconds your site is live at **`https://<your-project>.pages.dev`** with automatic SSL, Cloudflare CDN, and the security headers from [`portal/_headers`](_headers)!

---

## Testing Checklist Before Moving to Phase 2
- [ ] Open the site while logged out → confirm Landing Page + Google / Email Sign-In & Register card appears.
- [ ] Register **User A** → complete Self-Help Guide → create **2** job criteria → sign out.
- [ ] Register **User B** (using another email, e.g., Zoho/Outlook/secondary Gmail) → confirm **How to Use — Self-Help** opens automatically → create **5** job criteria → confirm User B sees **only** User B's 5 criteria (0 of User A's).
- [ ] Sign back in as **User A** → confirm User A sees **only** User A's 2 criteria (0 of User B's).
- [ ] Test **Account & 2FA** → enroll Google Authenticator QR code → sign out & sign back in → confirm 6-digit 2FA prompt works.
