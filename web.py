import hashlib
import json
import re
import time
import threading
import urllib.request
import urllib.parse

from flask import Flask, request, redirect, jsonify, make_response
from werkzeug.middleware.proxy_fix import ProxyFix

import config
import db as dbmod

DB = dbmod.DB(config.DB_PATH)
app = Flask(__name__)
app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1)

LANDING = """<!doctype html>
<html><head><meta charset="utf-8"><title>GC</title></head>
<body><h2>GC</h2><p>Open the bot: https://t.me/__BOT__</p></body></html>"""

ALLOWED_ORIGIN = "https://velvetai.web.app"


def _cors(resp):
    resp.headers["Access-Control-Allow-Origin"] = ALLOWED_ORIGIN
    resp.headers["Access-Control-Allow-Methods"] = "POST, OPTIONS"
    resp.headers["Access-Control-Allow-Headers"] = "Content-Type"
    resp.headers["Vary"] = "Origin"
    return resp


@app.route("/")
def index():
    return LANDING.replace("__BOT__", config.BOT_USERNAME)


def _resolve_code(code):
    """Groups first, then users. Returns (group, profile)."""
    g = DB.get_group_by_code(code)
    p = DB.get_profile_by_code(code)
    return g, p


@app.route("/r/<code>")
def referral(code):
    g, p = _resolve_code(code)
    if not g and not p:
        return redirect("/?ref=invalid")

    ip = (request.headers.get("CF-Connecting-IP")
          or (request.headers.get("X-Forwarded-For") or "").split(",")[0].strip()
          or request.remote_addr or "")
    ua = (request.headers.get("User-Agent") or "")[:512]
    DB.record_click(code, ip, ua)

    target = f"https://t.me/{config.BOT_USERNAME}?start={code}"
    resp = make_response(redirect(target))
    resp.set_cookie("gc_ref", code, max_age=60 * 60 * 24 * 30,
                    httponly=True, samesite="Lax")
    return resp


@app.route("/api/click", methods=["OPTIONS"])
def click_preflight():
    return _cors(make_response("", 204))


_click_rate = {}
_click_rate_lock = threading.Lock()


def _rate_ok(ip, limit=30, window=60):
    now = time.time()
    with _click_rate_lock:
        arr = [t for t in _click_rate.get(ip, []) if now - t < window]
        if len(arr) >= limit:
            _click_rate[ip] = arr
            return False
        arr.append(now)
        _click_rate[ip] = arr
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
        "mobile" if _UA_DEV.search(ua) else "desktop")
    os_ = next((name for rx, name in _UA_OS if rx.search(ua)), "Other")
    browser = next((name for rx, name in _UA_BR if rx.search(ua)), "Other")
    return device, os_, browser


def _telegram_notify(chat_id, text):
    try:
        url = f"https://api.telegram.org/bot{config.BOT_TOKEN}/sendMessage"
        body = urllib.parse.urlencode({
            "chat_id": chat_id, "text": text,
            "parse_mode": "HTML", "disable_web_page_preview": "true",
        }).encode()
        req = urllib.request.Request(url, data=body, method="POST")
        with urllib.request.urlopen(req, timeout=5) as r:
            r.read()
        return True
    except Exception:
        return False


@app.route("/api/click", methods=["POST"])
def api_click():
    ip = (request.headers.get("CF-Connecting-IP")
          or (request.headers.get("X-Forwarded-For") or "").split(",")[0].strip()
          or request.remote_addr or "")
    if not _rate_ok(ip):
        return _cors(make_response(json.dumps({"ok": False, "error": "rate limited"}),
                                   429, mimetype="application/json"))

    data = request.get_json(force=True, silent=True) or {}
    code = str(data.get("code") or "").strip()
    if not code or len(code) > 64:
        return _cors(make_response(json.dumps({"ok": False, "error": "bad code"}),
                                   400, mimetype="application/json"))

    g, p = _resolve_code(code)
    if not g and not p:
        return _cors(make_response(json.dumps({"ok": False, "error": "unknown code"}),
                                   404, mimetype="application/json"))

    referrer_id = p["user_id"] if p else None
    group_id = g["chat_id"] if g else None

    dup = DB.recent_click_exists(code, ip, 60)
    ua = request.headers.get("User-Agent") or ""
    device, os_, browser = _parse_ua(ua)
    country = request.headers.get("CF-IPCountry") or ""

    try:
        client_ts = int(data.get("ts")) if data.get("ts") else None
    except Exception:
        client_ts = None

    click_id = DB.insert_click(
        code=code, referrer_id=referrer_id, group_id=group_id, ip=ip,
        country=country, city="", ua=ua[:512],
        device=device, os_=os_, browser=browser,
        tz=str(data.get("tz") or "")[:64],
        lang=str(data.get("lang") or "")[:32],
        screen=str(data.get("screen") or "")[:32],
        referer=str(data.get("ref") or "")[:512],
        url=str(data.get("url") or "")[:512],
        client_ts=client_ts,
    )

    # Notify the owning entity (group takes priority, else user)
    notified = False
    if not dup:
        owner_chat = None
        notif = {}
        if g and g["owner_id"]:
            owner_chat = g["owner_id"]
            notif = DB.get_group_json(g["chat_id"], "notifications", {})
        if not owner_chat and p:
            owner_chat = p["user_id"]
            notif = DB.get_json(p["user_id"], "notifications", {})

        if owner_chat and (notif.get("clicks") or notif.get("referrals")):
            text = (
                f"🔔 <b>New click</b>\n"
                f"Code: <code>{code}</code>\n"
                f"Device: {device} / {os_} / {browser}\n"
                f"Country: {country or 'unknown'}"
            )
            if _telegram_notify(owner_chat, text):
                DB.mark_click_notified(click_id)
                notified = True

    if referrer_id:
        DB.update_stats(referrer_id, clicks=1)
    if group_id:
        DB.update_group_stats(group_id, clicks=1)

    return _cors(make_response(
        json.dumps({"ok": True, "click_id": click_id, "notified": notified}),
        200, mimetype="application/json",
    ))


@app.route("/api/stats/<code>")
def api_stats(code):
    g, p = _resolve_code(code)
    if not g and not p:
        return jsonify({"ok": False, "error": "unknown code"}), 404
    return jsonify({
        "ok": True,
        "code": code,
        "type": "group" if g else "user",
        "user_id": p["user_id"] if p else None,
        "group_id": g["chat_id"] if g else None,
        "clicks": DB.count_clicks(code),
    })


@app.route("/health")
def health():
    return jsonify({"ok": True, "ts": int(time.time())})


def run_web(host=None, port=None):
    app.run(
        host=host or config.WEB_HOST,
        port=port or config.WEB_PORT,
        threaded=True,
        use_reloader=False,
    )


if __name__ == "__main__":
    run_web()