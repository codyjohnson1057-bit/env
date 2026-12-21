# GC Telegram Bot System

Telegram bot, referral tracking API, SQLite storage, and admin controls.

## Components

- `bot.py`: Telegram commands, menus, referral registration, and admin workflows.
- `web.py`: referral redirects, click ingestion, stats, and health endpoint.
- `db.py`: SQLite schema, migrations, and persistence.
- `admin.py`: owner/staff/admin permissions and limits.
- `run.py`: starts the WSGI web service and Telegram polling.

## Local setup (Windows PowerShell)

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
pip install -r requirements.txt
Copy-Item .env.example .env
notepad .env
python run.py
```

Set real values in `.env`. Never commit `.env`, bot tokens, or database files.
The bot requires a valid `BOT_TOKEN` and `BOT_USERNAME`. Set `OWNER_ID` to
the numeric Telegram user ID of the owner.

## Configuration

- `DOMAIN`: public referral domain, e.g. `https://velvetai.web.app`.
- `DB_PATH`: SQLite database path; keep it on persistent server storage.
- `WEB_HOST` / `WEB_PORT`: bind address and port for the web API.
- `ALLOWED_ORIGINS`: comma-separated browser origins allowed to call
  `/api/click`; defaults to `https://velvetai.web.app`.
- `TRUST_PROXY_HEADERS`: set to `true` only when the app is reachable solely
  through one trusted reverse proxy. Do not trust forwarded IP headers from
  arbitrary clients.

## Endpoints

- `GET /`: basic landing page.
- `GET /r/<code>`: records a referral click and redirects to Telegram.
- `POST /api/click`: records detailed click metadata and optionally notifies
  the profile/group owner. JSON body: `{"code":"referral-code","ts":0,"tz":"","lang":"","screen":"","ref":"","url":""}`.
- `GET /api/stats/<code>`: public aggregate click count for a valid code.
- `GET /health`: application/database health check.

Click metadata is approximate. Country is only populated when a trusted
Cloudflare proxy supplies `CF-IPCountry`; the service does not infer precise
GPS location. IP addresses and user-agent strings are personal data: disclose
tracking in your privacy notice, minimize retention, and restrict database
access. Browser CORS is not authentication; the click endpoint is public and
uses validation and rate limits. Clicks are analytics events, not confirmed
Telegram referrals. A referral is confirmed only when a user starts the bot
with a valid referral code.

## Production notes

- The web service uses Waitress rather than Flask's development server.
- Put it behind HTTPS using a trusted reverse proxy or Cloudflare Tunnel.
- Keep the Telegram bot process running on a persistent host; Firebase Hosting
  serves static files and cannot run this Python process.
- Back up the SQLite database while the app is stopped or use SQLite's backup
  API. Do not copy only the main `.db` file while WAL mode is active.
- Configure monitoring for `/health`, process restarts, disk space, and
  notification delivery failures.

## Security

The `.gitignore` excludes environment files, virtual environments, logs, and
SQLite database/sidecar files. If a token or database has ever been committed
to a public repository, rotate the token and treat the exposed database as
compromised; adding `.gitignore` does not remove old Git history.
