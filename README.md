# GC Telegram Bot System

Four-part system:

1. **Telegram bot** (`bot.py`) — all commands: /help /start /create_gc /profile
   /funds /wallet /settings /notifications /auto1 /multisplit /cut /vanity
   /resetstats /delete_gc plus staff /link /referral /syncowner /admin.
2. **Website referral layer** (`web.py`) — `/r/<code>` records clicks, sets a
   cookie, redirects to the bot deep link. `/api/stats/<code>` returns click and
   referral counts. `/api/topup` credits a user.
3. **UI layer** — the bot composes profile cards, stats, wallets, referral
   links, and menus from the shared SQLite DB.
4. **Admin layer** (`admin.py`) — user IDs in `STAFF_IDS` / `OWNER_ID` or the
   `admins` table bypass all limits (wallet count, multisplit count, vanity
   length, notification rules).

## Setup

```bash
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt

export BOT_TOKEN="123456:ABC..."
export BOT_USERNAME="your_bot"
export DOMAIN="https://your.domain"
export OWNER_ID="123456789"
export STAFF_IDS="111111111,222222222"
export DB_PATH="gc.db"

python run.py