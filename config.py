from dotenv import load_dotenv
load_dotenv()

import os

BOT_TOKEN = os.getenv("BOT_TOKEN", "")
BOT_USERNAME = os.getenv("BOT_USERNAME", "gc_bot")
DOMAIN = os.getenv("DOMAIN", "http://localhost:8000")

WEB_HOST = os.getenv("WEB_HOST", "127.0.0.1")
WEB_PORT = int(os.getenv("WEB_PORT", "8000"))
DB_PATH = os.getenv("DB_PATH", "gc.db")


def _ids(name: str):
    raw = os.getenv(name, "")
    out = set()
    for part in raw.split(","):
        part = part.strip()
        if part.lstrip("-").isdigit():
            out.add(int(part))
    return out


STAFF_IDS = _ids("STAFF_IDS")
OWNER_ID = 0
_owner = os.getenv("OWNER_ID", "").strip()
if _owner.lstrip("-").isdigit():
    OWNER_ID = int(_owner)

SUPPORT_HANDLE = os.getenv("SUPPORT_HANDLE", "@bstycrypto")

LIMITS = {
    "max_wallets": 3,
    "max_multisplit": 5,
    "min_cut": 0.0,
    "max_cut": 100.0,
    "min_vanity_len": 3,
    "max_vanity_len": 32,
    "max_notification_rules": 10,
    "max_topups_list": 20,
}