# Multi-Profile Daily Job Digest & Excel Tracker Agent

A zero-cost, automated Python 3.11+ AI agent driven by an **Excel configuration workbook (`job_search_config.xlsx`)** that supports **multiple independent job searches**, each with its own target roles, domain criteria, geographies, match threshold, live Excel job tracker (`output/<profile_id>_jobs.xlsx`), portal expiry monitoring (`Active` / `About to Expire` / `Expired`), and dedicated email recipient(s).

---

## Architecture & Features

| Component | Implementation |
| :--- | :--- |
| **Multi-Profile Config** | `job_search_config.xlsx` (`Profiles` + `Locations` + `Instructions` tabs) with optional `CONFIG_EXCEL_URL` Google Drive / Sheets override |
| **Live Web Scouting** | Zero-cost collector (LinkedIn last-7-days public job search + `ddgs` multi-portal search across Naukri, Naukrigulf, Bayt, Indeed, Jobs.ch, Jobs.lu, Michael Page, Robert Walters) |
| **Evaluation & Enrichment** | `google-genai` SDK (`gemini-3.5-flash`, free tier, structured JSON output) |
| **Per-Profile Deduplication** | SQLite (`job_agent.db`, keyed by `(profile_id, job_key)`) — suppressed Grey/Red roles are logged in SQLite so your Excel tracker stays clean |
| **Live Expiry Tracking** | Re-checks live job URLs daily and marks status as **`Active`**, **`About to Expire`** (explicit closing date `<= 3 days` or open `>= 14 days`), or **`Expired`** (`404`/`410` or portal closed banner) |
| **Output Excel Trackers** | Styled `output/<profile_id>_jobs.xlsx` per active profile (with `Date_Added`, color-coded `Status`, clickable `Apply_URL`s, and a `Summary` tab), attached directly to each profile's email |
| **Isolated Email Delivery** | Gmail SMTP SSL (`smtp.gmail.com:465`) sends each profile's HTML digest + its own `.xlsx` attachment strictly to that profile's `Recipient_Email`(s) |
| **Daily Scheduler** | Free `cron-job.org` daily trigger (`07:45 AM IST`, `Asia/Kolkata`) calling GitHub Actions `workflow_dispatch` + automatic commit/push of `job_agent.db` & `output/` |

### Default 4-Tier Relevance System (Configurable per Profile in Excel)

| Tier | Score (Default) | Action |
| :--- | :---: | :--- |
| 🟢 **GREEN** | `> Green_Threshold` (`86–100`) | **Included in Email & Excel Tracker** — Top Priority |
| 🟠 **ORANGE** | `Min_Match_Score+1` to `Green_Threshold` (`81–85`) | **Included in Email & Excel Tracker** — Strong Contenders |
| ⚪ **GREY** | `40 – Min_Match_Score` (`40–80`) | Suppressed from email & Excel; saved in `job_agent.db` |
| 🔴 **RED** | `0 – 39` | Suppressed from email & Excel; saved in `job_agent.db` |

> **Zero-New-Roles Consolidated Fallback:** If a profile has `0` net-new qualifying roles on a given morning, the agent automatically sends a **Consolidated Open Roles** summary of all currently **`Active`** and **`About to Expire`** roles (excluding `Expired` roles), headed by a *"Daily Status Note: 0 New Roles Posted Today"* banner, with the updated `<profile_id>_jobs.xlsx` attached.

---

## Managing Multiple Job Searches (`job_search_config.xlsx`)

Open `job_search_config.xlsx` in Excel (or Google Sheets if using `CONFIG_EXCEL_URL`):

1. **`Profiles` tab:**
   - Profile 1 (`exec_it_leadership`) is active (`Active = YES`) and configured for your Executive IT Leadership (Retail / ERP / Enterprise Apps, `>80%`) search.
   - Profile 2 (`profile_2_sample`) is pre-scaffolded as a template (`Active = NO`). To activate a second completely unrelated search for a different recipient:
     1. Edit the `profile_2_sample` row (change `Profile_ID`, `Profile_Name`, `Recipient_Email`, `Target_Seniority_Roles`, `Excluded_Roles`, `Core_Domain_Profile`, `Negative_Filters`, `Search_Keywords`, `Min_Match_Score`).
     2. Update its matching rows in the **`Locations`** tab with the same `Profile_ID`.
     3. Flip `Active` to **`YES`** and push to GitHub (or save in Google Drive if using `CONFIG_EXCEL_URL`).
2. **Privacy Isolation:** Each active profile writes to its own `output/<profile_id>_jobs.xlsx` and emails **only** its own `Recipient_Email`(s), so Recipient B never sees Recipient A's roles.

---

## GitHub Actions Secrets

Configure these under **Settings → Secrets and variables → Actions**:
- `GEMINI_API_KEY` — Google AI Studio free-tier API key
- `GMAIL_USER` — Gmail sender address (also default recipient when `Recipient_Email` is blank)
- `GMAIL_APP_PASSWORD` — 16-letter Gmail App Password
- `CONFIG_EXCEL_URL` — *(Optional)* Public/shared Google Drive or Google Sheets URL for `job_search_config.xlsx`

---

## Project Structure

```text
.
├── .github/workflows/daily_digest.yml   # GitHub Actions workflow (triggered at 7:45 AM IST via cron-job.org)
├── output/
│   └── <profile_id>_jobs.xlsx           # Per-profile live Excel tracker (Date_Added, Status, clickable URLs)
├── .env.example                         # Local environment variable template
├── .gitignore                           # Ignores .env/.venv/~$*.xlsx; tracks config, DB & output trackers
├── README.md                            # Setup and multi-profile documentation
├── agent.py                             # Multi-profile scouting, expiry checker, Excel exporter & mailer
├── job_agent.db                         # Per-profile SQLite deduplication & status history
├── job_search_config.xlsx               # Master Excel configuration (Profiles, Locations, Instructions)
├── locations.csv                        # Legacy fallback location list
└── requirements.txt                     # google-genai, python-dotenv, ddgs, openpyxl
```
