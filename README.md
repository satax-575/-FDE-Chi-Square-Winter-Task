# Messy Lead Intake & Triage Pipeline

An open-access B2B lead intake and triage service that turns messy inbound messages (emails, forms, DMs, or bulk CSVs) into structured, verified, and routed leads. Built to run on free-tier infrastructure ($0/month) with no login wall.

- **Live App:** [https://fde-chi-square-winter-task.onrender.com](https://fde-chi-square-winter-task.onrender.com)
- **Interactive API Docs:** [https://fde-chi-square-winter-task.onrender.com/docs](https://fde-chi-square-winter-task.onrender.com/docs)

> **Heads-up:** this runs on Render's free tier, which goes to sleep after 15 minutes without traffic. A UptimeRobot monitor pings `/api/health` every 5 minutes to keep it awake, so responses are normally fast. If a request ever takes up to a minute (for example right after a redeploy or restart), that is the server waking up, and the dashboard shows a "waking server" banner.

## Try it in 60 seconds

1. Open the live app. Click **Sample 1**, then **Submit & Triage Lead**. You should see `AUTO_QUALIFIED`, with the live DNS and website check results.
2. Click **Sample 2** (a Gmail sender). You should see `NEEDS_REVIEW`. Open it in the table, edit a field, and click **Approve**.
3. Open the **Bulk CSV Upload** tab, download the sample CSV, and upload it. Watch each row's status update. A 25-row file takes about 3 minutes because of the LLM rate limit. Uploading the same file twice marks the rows as duplicates; that is the dedupe working.
4. Paste a webhook.site URL into the **Outbound Webhook** box. Auto-qualified and approved leads are POSTed there, and a failed delivery can be retried from the lead's trace drawer.

## How It Works

- **Single-container setup (Render, Singapore):** A multi-stage Dockerfile builds the React + TypeScript dashboard into `frontend/dist` and serves both the UI and the FastAPI backend from one Uvicorn process, avoiding CORS issues and extra hosting hops.
- **Stay-warm health checks (UptimeRobot + Neon):** An UptimeRobot monitor pings lightweight `GET`/`HEAD /api/health` every 5 minutes to keep the Render instance warm. Because `/api/health` does not query Postgres unless `?deep=1` is passed, Neon still scales to zero during idle periods and saves free-tier compute hours.
- **Database (Neon PostgreSQL, Singapore):** Async SQLAlchemy 2.0 + `asyncpg` over Neon's pooled endpoint (`-pooler.`), with automatic URL normalization (`statement_cache_size=0`, TLS required) and SQLite (`aiosqlite`) parity for fast offline tests.
- **LLM extraction with guards:** `gemini-3.5-flash-lite` produces structured JSON validated by Pydantic v2 (at most one repair retry). Deterministic post-checks normalize obfuscated contacts (`[at]`/`[dot]`), prevent guessed names from email handles, strip ungrounded emails/phones/domains, and send prompt-injection attempts to manual review.
- **Live enrichment and SSRF defense:** Independent async DNS (`MX`/`A`/`AAAA`) and HTTP checks verify company domains while blocking private, loopback, and cloud metadata IPs on every redirect hop. Batch runs share an in-memory domain cache to avoid duplicate lookups.
- **Deterministic triage and deduplication:** Routing is handled strictly in code (`AUTO_QUALIFIED`, `NEEDS_REVIEW`, `APPROVED`, `REJECTED`). Concurrent identical submissions share one LLM call via a per-hash `asyncio.Lock`, with a database `UNIQUE` constraint as the backstop.
- **Bulk CSV and 70/30 rate limiting:** CSV uploads are validated while streaming (1 MB / 100 rows, UTF-8 BOM safe) and processed in the background (`Semaphore(3)`, one DB session per row). A shared sliding-window limiter (`LLM_RPM=12`) caps batch traffic at 70% so single-lead requests always have reserved capacity. On server restart, a startup sweep marks interrupted batches `FAILED` while keeping finished leads intact.
- **Operator workflow and webhooks:** The dashboard pauses background polling when the browser tab is hidden, supports atomic `PATCH` review (`409` on concurrent edits) with conditional re-enrichment, exports formula-safe CSVs (without `raw_text`), and sends Slack/Discord/`webhook.site` alerts with masked URLs in delivery logs.

## Live API `curl` Examples

The quickest check, a single line that works in any shell:

```bash
curl -i -X POST https://fde-chi-square-winter-task.onrender.com/api/ingest -H "Content-Type: application/json" -d '{"source":"email","raw_text":"Hi, Rohan from Acme Logistics (rohan@acmelogistics.io). Need invoice automation ASAP, budget $8k."}'
```

**Mac, Linux, Git Bash or WSL:** run the command above as written.

**Windows PowerShell (5.1 and 7+):** use `curl.exe` (plain `curl` is an alias for something else) and pipe the JSON in, so no quote escaping is needed:

```powershell
'{"source":"email","raw_text":"Hi, Rohan from Acme Logistics (rohan@acmelogistics.io). Need invoice automation ASAP, budget $8k."}' | curl.exe -i -X POST https://fde-chi-square-winter-task.onrender.com/api/ingest -H "Content-Type: application/json" --data-binary "@-"
```

**cmd.exe or any other shell:** save the JSON below as `payload.json` in a text editor, then send the file, which avoids quoting problems:

```json
{"source":"email","raw_text":"Hi, Rohan from Acme Logistics (rohan@acmelogistics.io). Need invoice automation ASAP, budget $8k."}
```

```bat
curl -i -X POST https://fde-chi-square-winter-task.onrender.com/api/ingest -H "Content-Type: application/json" --data-binary "@payload.json"
```

Invalid input returns HTTP 400 with `{"error": {"code", "message", "field"}}`.

More examples:

```bash
APP="https://fde-chi-square-winter-task.onrender.com"

# 1. Deep health check (verifies Render + Neon DB connectivity)
curl -i "$APP/api/health?deep=1"

# 2. Ingest a single lead (201 new, 200 duplicate)
curl -i -X POST "$APP/api/ingest" \
  -H "Content-Type: application/json" \
  -d '{"source":"email","raw_text":"Hi, I am Neha at FreightPulse (freightpulse.com). We need automation for 40 ops staff before Q1. - neha@freightpulse.com"}'

# 3. Upload a Bulk CSV batch (202 Accepted) and poll progress (run from the repo root; uses ./sample_leads.csv)
curl -i -X POST "$APP/api/batches" -F "file=@sample_leads.csv;type=text/csv"
curl -i "$APP/api/batches/<batch_id>"

# 4. Human review. Only NEEDS_REVIEW leads can be edited or approved (anything else returns 409).
curl -i -X POST "$APP/api/ingest" \
  -H "Content-Type: application/json" \
  -d '{"source":"email","raw_text":"hey do u guys build custom ai agents? we might need one for our clinic soon, let me know pricing. reach me at doc.rahul99@gmail.com"}'
curl -i -X PATCH "$APP/api/leads/<lead_id_from_above>" \
  -H "Content-Type: application/json" \
  -d '{"status":"APPROVED","company_name":"Rahul Clinic"}'

# 5. View or update the outbound webhook URL (Slack, Discord, or webhook.site)
curl -i "$APP/api/settings/webhook"
curl -i -X PUT "$APP/api/settings/webhook" \
  -H "Content-Type: application/json" \
  -d '{"outbound_webhook_url":"https://webhook.site/your-unique-id"}'

# 6. Export filtered leads as a formula-safe CSV
curl -i "$APP/api/leads/export?status=AUTO_QUALIFIED"
```

## Environment Variables

| Variable | Required | Default | Description |
| --- | --- | --- | --- |
| `DATABASE_URL` | Prod | `sqlite+aiosqlite:///./dev.db` | Neon PostgreSQL pooled connection string (auto-normalized for `asyncpg`). |
| `GEMINI_API_KEY` | Yes | — | Google AI Studio API key (sent via `x-goog-api-key` header). |
| `GEMINI_MODEL` | No | `gemini-3.5-flash-lite` | Primary Gemini model ID. |
| `LLM_RPM` | No | `12` | Sliding-window RPM limit shared across interactive (30% reserve) and batch (70% cap). |
| `ALLOW_PRIVATE_TARGETS` | No | `false` | Must stay `false` in production so SSRF checks block private and metadata IPs. |
| `PORT` | No | `8000` | Listen port (set automatically by Render). |
| `POSTGRES_TEST_DATABASE_URL` | Tests only | — | Separate Postgres test branch/DB for `pytest -m postgres`. |

## Local Setup, Run & Tests

```bash
# 0. From the repo root: create your env file, then edit it
cp .env.example .env        # PowerShell: Copy-Item .env.example .env
# set GEMINI_API_KEY; set DATABASE_URL to your Neon URL, or delete that line to use local SQLite

# 1. Backend setup, offline test suite, and local server
cd backend
python -m venv .venv
# Windows PowerShell: .\.venv\Scripts\Activate.ps1  |  macOS/Linux: source .venv/bin/activate
pip install -r requirements.txt
python -m pytest -m "not postgres and not live" -v
uvicorn app.main:app --reload

# Optional: Postgres integration smoke tests (use a separate test branch, never prod)
# PowerShell: $env:POSTGRES_TEST_DATABASE_URL="postgresql://..."
python -m pytest -m postgres -v

# 2. Frontend dev server and production build
cd ../frontend
npm ci
npm run dev
npm run build

# 3. Run the production Docker container locally (from the repo root; values in .env must not be quoted)
cd ..
docker build -t lead-triage .
docker run -p 8000:8000 --env-file .env lead-triage
```

For architecture trade-offs, known limits, and next steps, see [DECISIONS.md](DECISIONS.md).
