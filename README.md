# Daily Executive IT Leadership Job Digest Agent

A zero-cost, automated Python 3.11+ AI agent that scouts live web job postings daily for senior IT leadership roles (**Director, Senior Director, Head of IT, Group CIO, CIO**), evaluates and scores them using free-tier **Gemini 3.5 Flash** (`google-genai`), deduplicates against a tracked SQLite history (`job_agent.db`), reads target cities dynamically from a published Google Sheet (with local `locations.csv` fallback), and emails a mobile-responsive HTML executive brief every morning at **7:45 AM IST**.

---

## Architecture & 4-Tier Relevance System

| Component | Implementation |
| :--- | :--- |
| **Live Web Scouting** | Zero-cost collector (LinkedIn last-7-days public job search + `ddgs` multi-portal search across Naukri, Naukrigulf, Bayt, Indeed, Jobs.ch, Jobs.lu, Michael Page, Robert Walters) |
| **Evaluation & Enrichment** | `google-genai` SDK (`gemini-3.5-flash`, free tier, structured JSON output; optional `USE_GEMINI_GROUNDING=true` for Tier 1 native Google Search grounding) |
| **Dynamic Locations** | Published Google Sheet CSV (`LOCATIONS_SHEET_URL`) with automatic fallback to `locations.csv` |
| **Deduplication Memory** | Local SQLite database (`job_agent.db`) keyed on normalized `organization + title + city` |
| **Email Delivery** | Gmail SMTP SSL (`smtp.gmail.com:465`) delivering a responsive HTML + plain-text digest |
| **Daily Scheduler** | Free `cron-job.org` daily trigger (`07:45 AM IST`, `Asia/Kolkata`) calling GitHub Actions `workflow_dispatch` + automatic commit/push of `job_agent.db` |

### Automated 4-Tier Flagging

| Tier | Score | Criteria | Action |
| :--- | :---: | :--- | :--- |
| 🟢 **GREEN** | `86 – 100` | Retail, Omnichannel, POS/OMS, or Retail ERP leadership (Director / Head of IT / CIO) in an active target location | **Included in Email** — Top Priority section |
| 🟠 **ORANGE** | `81 – 85` | Enterprise Applications, Digital Transformation, or Regional Head of IT at Director+ level | **Included in Email** — Strong Contenders section |
| ⚪ **GREY** | `40 – 80` | Borderline scope, adjacent industry, or partial domain fit | Suppressed from email; saved to `job_agent.db` |
| 🔴 **RED** | `0 – 39` | Hands-on infra/EUC heavy, Manager/Associate Director seniority, or mandatory non-English fluency | Suppressed from email; saved to `job_agent.db` |

> If zero net-new Green or Orange (`>80%`) roles are discovered on a given day, the agent automatically sends a **Consolidated Open Roles** summary of all previously saved relevant (`>80%`) roles from the last 14 days, headed by a clear *"0 New Roles Posted Today"* status note.

---

## Setup Guide

### 1. Create a Google AI Studio API Key (`GEMINI_API_KEY`)
1. Go to [Google AI Studio](https://aistudio.google.com/apikey) and sign in with your Google account.
2. Click **Create API key** (100% free tier works out of the box with `gemini-3.5-flash`).
3. Copy the generated key for your `.env` file and GitHub Secrets.

### 2. Publish Your Dynamic Locations Google Sheet (`LOCATIONS_SHEET_URL`)
You can add new hubs (e.g., **Chennai**, **Hyderabad**) or pause a city anytime without touching code:
1. Create a new Google Sheet and import `locations.csv` (or create three columns with exact headers: `Country / Region`, `City / Hub`, `Active`).
2. Set `Active` to `YES` for every city you want scouted, or change it to `NO` to pause a hub.
   - To add a new city such as Chennai, simply add a row: `India | Chennai | YES`.
3. Publish the sheet as CSV:
   - Go to **File → Share → Publish to web**.
   - Select your sheet tab, choose **Comma-separated values (.csv)**, and click **Publish**.
   - Copy the resulting URL (or use `https://docs.google.com/spreadsheets/d/<SHEET_ID>/export?format=csv&gid=0` if link-sharing is set to *Anyone with the link can view*).
4. Leave `LOCATIONS_SHEET_URL` blank if you prefer to rely solely on the repository's local `locations.csv`.

### 3. Generate a Gmail App Password (`GMAIL_USER` & `GMAIL_APP_PASSWORD`)
1. Ensure **2-Step Verification** is enabled on your Google Account ([myaccount.google.com/security](https://myaccount.google.com/security)).
2. Visit [Google App Passwords](https://myaccount.google.com/apppasswords).
3. Enter an app name (e.g., `Executive Job Digest Agent`) and click **Create**.
4. Copy the 16-character App Password (spaces can be removed) — do **not** use your regular Gmail login password.

### 4. Push to a Private GitHub Repo & Configure Actions Secrets
1. Create a **private** repository on GitHub and push this project:
   ```bash
   git init
   git add .
   git commit -m "Initial commit: Daily Executive IT Leadership Job Digest Agent"
   git branch -M main
   git remote add origin https://github.com/<your-username>/<your-private-repo>.git
   git push -u origin main
   ```
2. In your GitHub repository, open **Settings → Secrets and variables → Actions → New repository secret** and add:
   - `GEMINI_API_KEY` — Your Google AI Studio API key
   - `GMAIL_USER` — Your Gmail address (used as both sender and recipient)
   - `GMAIL_APP_PASSWORD` — Your 16-character Gmail App Password
   - `LOCATIONS_SHEET_URL` — *(Optional)* Your published Google Sheet / Drive CSV URL
3. Confirm Actions has write permission (already declared via `permissions: contents: write` in `.github/workflows/daily_digest.yml`) so it can commit updated `job_agent.db` state after each run.
4. Trigger a manual test immediately under **Actions → Daily Executive IT Leadership Job Digest → Run workflow**.

---

## Local Development & Dry-Run

```bash
python -m venv .venv
# Windows PowerShell: .\.venv\Scripts\Activate.ps1
# macOS / Linux:      source .venv/bin/activate

pip install -r requirements.txt
cp .env.example .env
# Edit .env with your keys, then run:
python agent.py
```

---

## Project Structure

```text
.
├── .github/
│   └── workflows/
│       └── daily_digest.yml   # Daily 7:45 AM IST cron + job_agent.db auto-commit
├── .env.example               # Environment variable template
├── .gitignore                 # Ignores .env/.venv; intentionally tracks job_agent.db & locations.csv
├── README.md                  # Setup and usage documentation
├── agent.py                   # Core scouting, 4-tier flagging, SQLite dedup, & HTML mailer
├── locations.csv              # Local fallback & Google Sheet template (includes Chennai)
└── requirements.txt           # google-genai, python-dotenv, ddgs
```
