# Messy Lead Intake & Triage Pipeline

Standalone, open-access (no login) B2B Lead Intake & Triage Pipeline built with FastAPI, SQLAlchemy 2.0 (Neon PostgreSQL), React/Vite, and Gemini 3.5 Flash-Lite.

## Quick Verification (`curl`)

Replace `$APP_URL` with your live Render URL (or `http://localhost:8000` locally):

```bash
curl -s -X POST "$APP_URL/api/ingest" \
  -H "Content-Type: application/json" \
  -d '{
    "source": "email",
    "raw_text": "Hey team, I am Rohan from Acme Logistics (rohan@acmelogistics.io). Looking to automate our invoice processing ASAP. Budget around $8k, need something live next month."
  }'
```

## Local Development

```powershell
# 1. Create virtualenv & install backend dependencies
python -m venv .venv
.venv\Scripts\Activate.ps1
pip install -r backend/requirements.txt

# 2. Configure environment
Copy-Item .env.example .env
# Edit .env with your Neon DATABASE_URL and GEMINI_API_KEY

# 3. Run unit tests (offline SQLite)
cd backend
pytest -m "not postgres and not live"

# 4. Run API locally
uvicorn app.main:app --reload --port 8000
```
