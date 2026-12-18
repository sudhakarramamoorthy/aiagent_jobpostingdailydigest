# Multi-Profile Daily Job Digest & Excel Tracker Agent

A zero-cost, automated Python 3.11+ AI agent driven by **separate per-criteria Excel config files inside `config/`** (`Job_Digest_Criteria#1.xlsx`, `Job_Digest_Criteria#2.xlsx`, and automatic plug-and-play discovery of any future `Job_Digest_Criteria#3.xlsx`, `#4.xlsx`, etc.). Each search criteria file runs independently with its own roles, domain pedigree, target locations, match threshold, live Excel job tracker (`output/Job_Digest_Criteria#N_jobs.xlsx`), portal expiry monitoring (`Active` / `About to Expire` / `Expired`), and dedicated email recipient(s).

---

## Architecture & Features

| Component | Implementation |
| :--- | :--- |
| **Per-Criteria Configs** | Auto-discovers all `config/*.xlsx` files (`Job_Digest_Criteria#1.xlsx`, `Job_Digest_Criteria#2.xlsx`, `#3.xlsx`, …) — plus optional `CONFIG_EXCEL_URLS` Google Drive/Sheets override |
| **Live Web Scouting** | Zero-cost collector (LinkedIn last-7-days public job search + `ddgs` multi-portal search across Naukri, Naukrigulf, Bayt, Indeed, Jobs.ch, Jobs.lu, Michael Page, Robert Walters) |
| **Evaluation & Enrichment** | `google-genai` SDK (`gemini-3.5-flash`, free tier, structured JSON output) |
| **Per-Profile Deduplication** | SQLite (`job_agent.db`, keyed by `(profile_id, job_key)`) — suppressed Grey/Red roles stay in SQLite so your Excel trackers stay clean |
| **Live Expiry Tracking** | Re-checks live job URLs daily: **`Active`**, **`About to Expire`** (explicit closing date `<= 3 days` or open `>= 14 days`), or **`Expired`** (`404`/`410` or portal closed banner) |
| **Output Excel Trackers** | Styled `output/<Profile_ID>_jobs.xlsx` per active criteria (with `Date_Added`, color-coded `Status`, clickable `Apply_URL`s, and a `Summary` tab), attached directly to each profile's email |
| **Isolated Email Delivery** | Gmail SMTP SSL (`smtp.gmail.com:465`) sends each criteria's HTML digest + its own `.xlsx` attachment strictly to that criteria's `Recipient_Email`(s) |
| **Daily Scheduler** | Free `cron-job.org` daily trigger (`07:45 AM IST`, `Asia/Kolkata`) calling GitHub Actions `workflow_dispatch` + automatic commit/push of `job_agent.db` & `output/` |

---

## Installable Mobile App (PWA — `docs/`)

Manage all `config/Job_Digest_Criteria#N.xlsx` files, add new criteria (`#3`, `#4`…), view live `Active` / `About to Expire` / `Expired` jobs, and trigger GitHub Actions runs directly from your **Android or iPhone** with zero PC needed:

1. In GitHub, open **Settings → Pages → Source: Deploy from a branch → Branch: `main`, Folder: `/docs` → Save**.
2. Open **`https://<your-username>.github.io/<your-repo>/`** on your phone.
3. Tap **Add to Home Screen** (Android Chrome or iPhone Safari) to install it as a standalone full-screen mobile app.
4. In the app's **Run & Setup** tab, paste a Fine-Grained GitHub PAT (scoped strictly to this repo with **Contents: Read and write** + **Actions: Read and write**) — stored only locally on your phone (`localStorage`).

---

## Local Web Configuration Studio (`web_app.py` + `ui/index.html`)

Manage all criteria files (`config/Job_Digest_Criteria#1.xlsx`, `#2.xlsx`, `#3.xlsx`, …), browse your live SQLite job tracker (`Active` / `About to Expire` / `Expired`), download Excel files, run any digest on demand, and push updated configs to GitHub for the 7:45 AM IST cron in one click:

```powershell
# Double-click start_ui.bat, OR run:
.\.venv\Scripts\python.exe web_app.py
# Then open http://127.0.0.1:8765 in your browser
```

---

## Adding `Job_Digest_Criteria#2`, `#3`, `#4`… (Zero Code Changes)

Every Excel workbook inside **`config/`** has two data tabs (**`Profile`** and **`Locations`**) plus an **`Instructions`** tab:

1. **`config/Job_Digest_Criteria#1.xlsx`** — Active (`Active=YES`). Holds your unchanged Executive IT Leadership (Retail / ERP / Enterprise Apps, `>80%`, 13 hubs including Chennai) criteria. Outputs `output/Job_Digest_Criteria#1_jobs.xlsx`.
2. **`config/Job_Digest_Criteria#2.xlsx`** — Ready-to-fill template (`Active=NO`). Fill in your second completely unrelated role criteria, locations, and `Recipient_Email`, set `Active=YES`, and push to GitHub.
3. **Future `config/Job_Digest_Criteria#3.xlsx` (or `#4`, `#5`…):**
   - Duplicate any `.xlsx` in `config/`, rename it to `Job_Digest_Criteria#3.xlsx`, update `Profile_ID` to `Job_Digest_Criteria#3`, edit the `Profile` and `Locations` tabs + `Recipient_Email`, set `Active=YES`, and push.
   - `agent.py` automatically discovers every `*.xlsx` in `config/` on the next **7:45 AM IST** run—creating `output/Job_Digest_Criteria#3_jobs.xlsx` and emailing only its configured recipient(s).

> **Zero-New-Roles Consolidated Fallback:** If a criteria finds `0` net-new qualifying roles on a given morning, the agent automatically sends a **Consolidated Open Roles** summary of all currently **`Active`** and **`About to Expire`** roles (excluding `Expired` roles), headed by a *"Daily Status Note: 0 New Roles Posted Today"* banner, with that profile's updated Excel tracker attached.

---

## Project Structure

```text
.
├── .github/workflows/daily_digest.yml     # GitHub Actions workflow (triggered at 7:45 AM IST via cron-job.org)
├── config/
│   ├── Job_Digest_Criteria#1.xlsx         # Active: Executive IT Leadership (Retail/ERP, >80%, 13 hubs)
│   └── Job_Digest_Criteria#2.xlsx         # Template (Active=NO): Fill in Criteria #2 & different recipient
├── docs/
│   ├── index.html                         # Standalone Mobile PWA (GitHub Pages: manage configs, view jobs, run now)
│   ├── manifest.json                      # PWA install manifest
│   ├── sw.js                              # PWA service worker
│   ├── icon-192.png                       # App icon (192x192)
│   └── icon-512.png                       # App icon (512x512)
├── output/
│   └── Job_Digest_Criteria#1_jobs.xlsx    # Auto-maintained live Excel tracker (Date_Added, Status, URLs)
├── ui/
│   └── index.html                         # Local HTML dashboard for criteria config & expiry tracking
├── web_app.py                             # Local Excel + SQLite REST API & GitHub sync server
├── start_ui.bat                           # One-click Windows launcher for http://127.0.0.1:8765
├── .env.example                           # Local environment variable template
├── .gitignore                             # Ignores .env/.venv/~$*.xlsx; tracks config/, DB & output/
├── README.md                              # Setup and multi-criteria documentation
├── agent.py                               # Auto-discovery scouting, expiry checker, Excel exporter & mailer
├── job_agent.db                           # Per-profile SQLite deduplication & status history
├── locations.csv                          # Legacy fallback location list
└── requirements.txt                       # google-genai, python-dotenv, ddgs, openpyxl
```
