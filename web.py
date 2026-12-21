"""HTTP referral and click-ingestion service.

Run behind a trusted reverse proxy in production (Waitress is used locally).
Only trust proxy headers when the service is not directly internet-accessible.
"""
import html
import ipaddress
import json
import logging
import re
import threading
import time
import urllib.parse
import urllib.request
from collections import defaultdict, deque

from flask import Flask, jsonify, make_response, redirect, request
from werkzeug.middleware.proxy_fix import ProxyFix

import config
import db as dbmod

log = logging.getLogger("gc.web")
DB = dbmod.DB(config.DB_PATH)
app = Flask(__name__)
app.config["MAX_CONTENT_LENGTH"] = 8 * 1024
# Enable only when requests can reach this app exclusively through one trusted proxy.
if getattr(config, "TRUST_PROXY_HEADERS", False):
    app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1)

ALLOWED_ORIGINS = set(getattr(
    config, "ALLOWED_ORIGINS", {"https://velvetai.web.app"}
))
CODE_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
_rate_lock = threading.Lock()
_rate_events = defaultdict(deque)
_RATE_LIMIT = 30
_RATE_WINDOW = 60
_RATE_MAX_KEYS = 10000

LANDING = """<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>GC</title></head><body><main><h1>GC</h1><p>Continue to our Telegram bot.</p>
<a href="https://t.me/__BOT__">Open Telegram bot</a></main></body></html>"""


def _cors(resp):
    origin = request.headers.get("Origin")
    if origin in ALLOWED_ORIGINS:
        resp.headers["Access-Control-Allow-Origin"] = origin
        resp.headers["Access-Control-Allow-Methods"] = "POST, OPTIONS"
        resp.headers["Access-Control-Allow-Headers"] = "Content-Type"
        resp.headers["Access-Control-Max-Age"] = "600"
        resp.headers["Vary"] = "Origin"
    return resp


def _client_ip():
    # Never trust client-supplied forwarding headers unless a trusted proxy is configured.
    if getattr(config, "TRUST_PROXY_HEADERS", False):
        candidate = request.headers.get("CF-Connecting-IP", "")
        try:
            return str(ipaddress.ip_address(candidate))
        except ValueError:
            pass
    return (request.remote_addr or "unknown")[:64]


def _rate_ok(key):
    now = time.monotonic()
    with _rate_lock:
        if len(_rate_events) > _RATE_MAX_KEYS:
            # Bound memory under high-cardinality traffic.
            stale_before = now - _RATE_WINDOW
            for old_key in list(_rate_events):
                q = _rate_events[old_key]
                while q and q[0] <= stale_before:
                    q.popleft()
                if not q:
                    _rate_events.pop(old_key, None)
                if len(_rate_events) <= _RATE_MAX_KEYS:
                    break
        q = _rate_events[key]
        while q and now - q[0] >= _RATE_WINDOW:
            q.popleft()
        if len(q) >= _RATE_LIMIT:
            return False
        q.append(now)
        return True


_UA_DEV = re.compile(r"(ipad|tablet|iphone|android|mobile|windows phone)", re.I)
_UA_OS = [
    (re.compile(r"windows nt", re.I), "Windows"),
    (re.compile(r"iphone|ipad|ios", re.I), "iOS"),
    (re.compile(r"android", re.I), "Android"),
    (re.compile(r"mac os x|macintosh", re.I), "macOS"),
    (re.compile(r"linux", re.I), "Linux"),
]
_UA_BR = [
    (re.compile(r"edg/", re.I), "Edge"),
    (re.compile(r"opr/|opera", re.I), "Opera"),
    (re.compile(r"chrome/", re.I), "Chrome"),
    (re.compile(r"firefox/", re.I), "Firefox"),
    (re.compile(r"safari/", re.I), "Safari"),
]


def _parse_ua(ua):
    ua = ua or ""
    device = "tablet" if re.search(r"ipad|tablet", ua, re.I) else (
        "mobile" if _UA_DEV.search(ua) else "desktop"
    )
    os_name = next((name for rx, name in _UA_OS if rx.search(ua)), "Other")
    browser = next((name for rx, name in _UA_BR if rx.search(ua)), "Other")
    return device, os_name, browser


def _resolve_code(code):
    # Groups take priority, matching the bot's referral resolution.
    group = DB.get_group_by_code(code)
    profile = None if group else DB.get_profile_by_code(code)
    return group, profile


def _telegram_notify(chat_id, message):
    if not config.BOT_TOKEN:
        log.error("Cannot send click notification: BOT_TOKEN is not configured")
        return False
    url = f"https://api.telegram.org/bot{config.BOT_TOKEN}/sendMessage"
    body = urllib.parse.urlencode({
        "chat_id": chat_id,
        "text": message,
        "parse_mode": "HTML",
        "disable_web_page_preview": "true",
    }).encode()
    req = urllib.request.Request(url, data=body, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=5) as response:
            result = json.loads(response.read().decode("utf-8"))
        return bool(result.get("ok"))
    except Exception:
        log.exception("Telegram click notification failed")
        return False


@app.after_request
def security_headers(resp):
    resp.headers.setdefault("X-Content-Type-Options", "nosniff")
    resp.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
    resp.headers.setdefault("X-Frame-Options", "DENY")
    resp.headers.setdefault("Cache-Control", "no-store")
    return resp


@app.errorhandler(413)
def too_large(_error):
    return jsonify(ok=False, error="request too large"), 413


@app.route("/")
def index():
    return LANDING.replace("__BOT__", html.escape(config.BOT_USERNAME))


@app.route("/r/<code>")
def referral(code):
    if not CODE_RE.fullmatch(code):
        return redirect("/?ref=invalid", code=302)
    group, profile = _resolve_code(code)
    if not group and not profile:
        return redirect("/?ref=invalid", code=302)

    ip = _client_ip()
    ua = request.headers.get("User-Agent", "")[:512]
    try:
        DB.record_click(code, ip, ua)
    except Exception:
        log.exception("Could not record referral click")
        # Keep referral navigation working if analytics storage is temporarily down.

    target = f"https://t.me/{config.BOT_USERNAME}?start={urllib.parse.quote(code, safe='')}"
    response = make_response(redirect(target, code=302))
    response.set_cookie(
        "gc_ref", code, max_age=30 * 24 * 60 * 60,
        httponly=True, secure=request.is_secure, samesite="Lax",
    )
    return response


@app.route("/api/click", methods=["OPTIONS"])
def click_preflight():
    origin = request.headers.get("Origin")
    if origin not in ALLOWED_ORIGINS:
        return make_response("", 403)
    return _cors(make_response("", 204))


@app.route("/api/click", methods=["POST"])
def api_click():
    origin = request.headers.get("Origin")
    if origin and origin not in ALLOWED_ORIGINS:
        return jsonify(ok=False, error="origin not allowed"), 403
    if not _rate_ok(_client_ip()):
        return _cors(make_response(jsonify(ok=False, error="rate limited"), 429))

    if not request.is_json:
        return _cors(make_response(jsonify(ok=False, error="application/json required"), 415))
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return _cors(make_response(jsonify(ok=False, error="invalid JSON object"), 400))

    code = data.get("code")
    if not isinstance(code, str) or not CODE_RE.fullmatch(code):
        return _cors(make_response(jsonify(ok=False, error="invalid referral code"), 400))
    group, profile = _resolve_code(code)
    if not group and not profile:
        return _cors(make_response(jsonify(ok=False, error="unknown referral code"), 404))

    ip = _client_ip()
    duplicate = DB.recent_click_exists(code, ip, 60)
    ua = request.headers.get("User-Agent", "")[:512]
    device, os_name, browser = _parse_ua(ua)
    country = request.headers.get("CF-IPCountry", "")[:8]
    client_ts = data.get("ts")
    if not isinstance(client_ts, int) or abs(int(time.time() * 1000) - client_ts) > 7 * 24 * 60 * 60 * 1000:
        client_ts = None

    def bounded_text(key, maximum):
        value = data.get(key, "")
        return value[:maximum] if isinstance(value, str) else ""

    # Keep the legacy referral_clicks counter in sync with detailed click_events.
    DB.record_click(code, ip, ua)
    click_id = DB.insert_click(
        code=code,
        referrer_id=profile["user_id"] if profile else None,
        group_id=group["chat_id"] if group else None,
        ip=ip,
        country=country,
        city="",
        ua=ua,
        device=device,
        os_=os_name,
        browser=browser,
        tz=bounded_text("tz", 64),
        lang=bounded_text("lang", 32),
        screen=bounded_text("screen", 32),
        referer=bounded_text("ref", 512),
        url=bounded_text("url", 512),
        client_ts=client_ts,
    )

    owner_chat = None
    notifications = {}
    if group:
        owner_chat = group["owner_id"]
        notifications = DB.get_group_json(group["chat_id"], "notifications", {})
    elif profile:
        owner_chat = profile["user_id"]
        notifications = DB.get_json(profile["user_id"], "notifications", {})

    notified = False
    if not duplicate and owner_chat and (
        notifications.get("clicks") or notifications.get("referrals")
    ):
        location = country or "unknown"
        message = (
            "🔔 <b>New referral-link click</b>\n"
            f"Code: <code>{html.escape(code)}</code>\n"
            f"Device: {html.escape(device)} / {html.escape(os_name)} / {html.escape(browser)}\n"
            f"Country: {html.escape(location)}"
        )
        notified = _telegram_notify(owner_chat, message)
        if notified:
            DB.mark_click_notified(click_id)

    if profile:
        DB.update_stats(profile["user_id"], clicks=1)
    elif group:
        DB.update_group_stats(group["chat_id"], clicks=1)

    return _cors(make_response(jsonify(
        ok=True, click_id=click_id, notified=notified, duplicate=duplicate
    ), 200))


@app.route("/api/stats/<code>")
def api_stats(code):
    if not CODE_RE.fullmatch(code):
        return jsonify(ok=False, error="invalid referral code"), 400
    group, profile = _resolve_code(code)
    if not group and not profile:
        return jsonify(ok=False, error="unknown referral code"), 404
    return jsonify(
        ok=True,
        code=code,
        type="group" if group else "user",
        clicks=DB.count_clicks(code),
    )


@app.route("/health")
def health():
    try:
        DB._row("SELECT 1")
    except Exception:
        log.exception("Database health check failed")
        return jsonify(ok=False, database="unavailable"), 503
    return jsonify(ok=True, ts=int(time.time()), database="ok")


def run_web(host=None, port=None):
    # Waitress is a production-capable WSGI server on Windows and Linux.
    from waitress import serve
    serve(app, host=host or config.WEB_HOST, port=port or config.WEB_PORT)


if __name__ == "__main__":
    run_web()
