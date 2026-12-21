"""Environment-backed application configuration."""
import os
from dotenv import load_dotenv

load_dotenv()


def _int_env(name, default, minimum, maximum):
    raw = os.getenv(name, str(default)).strip()
    try:
        value = int(raw)
    except ValueError as exc:
        raise RuntimeError(f"{name} must be an integer") from exc
    if not minimum <= value <= maximum:
        raise RuntimeError(f"{name} must be between {minimum} and {maximum}")
    return value


def _ids(name):
    values = set()
    for part in os.getenv(name, "").split(","):
        part = part.strip()
        if part:
            if not part.lstrip("-").isdigit():
                raise RuntimeError(f"{name} contains an invalid Telegram user ID")
            values.add(int(part))
    return values


BOT_TOKEN = os.getenv("BOT_TOKEN", "").strip()
BOT_USERNAME = os.getenv("BOT_USERNAME", "gc_bot").strip().lstrip("@")
DOMAIN = os.getenv("DOMAIN", "http://localhost:8000").strip().rstrip("/")
WEB_HOST = os.getenv("WEB_HOST", "127.0.0.1").strip()
WEB_PORT = _int_env("WEB_PORT", 8000, 1, 65535)
DB_PATH = os.getenv("DB_PATH", "gc.db").strip()

STAFF_IDS = _ids("STAFF_IDS")
OWNER_ID = _int_env("OWNER_ID", 0, 0, 2**63 - 1)
SUPPORT_HANDLE = os.getenv("SUPPORT_HANDLE", "@bstycrypto").strip()
TRUST_PROXY_HEADERS = os.getenv("TRUST_PROXY_HEADERS", "false").lower() in {
    "1", "true", "yes", "on"
}
ALLOWED_ORIGINS = {
    item.strip().rstrip("/")
    for item in os.getenv("ALLOWED_ORIGINS", "https://velvetai.web.app").split(",")
    if item.strip()
}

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
