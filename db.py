import json
import random
import sqlite3
import string
import threading
import time

SCHEMA = """
CREATE TABLE IF NOT EXISTS profiles (
    user_id INTEGER PRIMARY KEY,
    username TEXT,
    first_name TEXT,
    cut_pct REAL NOT NULL DEFAULT 20.0,
    balance REAL NOT NULL DEFAULT 0.0,
    created_at INTEGER NOT NULL,
    active INTEGER NOT NULL DEFAULT 1,
    frozen INTEGER NOT NULL DEFAULT 0,
    wallet_address TEXT,
    wallet_network TEXT,
    referral_code TEXT UNIQUE,
    referred_by INTEGER,
    notifications TEXT NOT NULL DEFAULT '{}',
    vanity TEXT UNIQUE,
    auto1 TEXT NOT NULL DEFAULT '{}',
    multisplit TEXT NOT NULL DEFAULT '[]',
    stats TEXT NOT NULL DEFAULT '{}'
);

CREATE TABLE IF NOT EXISTS groups (
    chat_id INTEGER PRIMARY KEY,
    title TEXT,
    owner_id INTEGER,
    referral_code TEXT UNIQUE,
    vanity TEXT UNIQUE,
    cut_pct REAL NOT NULL DEFAULT 20.0,
    balance REAL NOT NULL DEFAULT 0.0,
    wallet_address TEXT,
    wallet_network TEXT,
    stats TEXT NOT NULL DEFAULT '{}',
    notifications TEXT NOT NULL DEFAULT '{}',
    auto1 TEXT NOT NULL DEFAULT '{}',
    multisplit TEXT NOT NULL DEFAULT '[]',
    created_at INTEGER NOT NULL,
    frozen INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS wallets (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL,
    idx INTEGER NOT NULL,
    address TEXT NOT NULL,
    network TEXT,
    label TEXT,
    is_default INTEGER NOT NULL DEFAULT 0,
    created_at INTEGER NOT NULL,
    UNIQUE(user_id, idx)
);

CREATE TABLE IF NOT EXISTS referrals (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    referrer_id INTEGER NOT NULL,
    referred_id INTEGER NOT NULL UNIQUE,
    code TEXT NOT NULL,
    created_at INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS referral_clicks (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    code TEXT NOT NULL,
    ip TEXT,
    user_agent TEXT,
    created_at INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS admins (
    user_id INTEGER PRIMARY KEY,
    added_by INTEGER,
    added_at INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS topups (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL,
    amount REAL NOT NULL,
    method TEXT,
    status TEXT NOT NULL DEFAULT 'pending',
    created_at INTEGER NOT NULL,
    updated_at INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS click_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    code TEXT NOT NULL,
    referrer_id INTEGER,
    group_id INTEGER,
    ts INTEGER NOT NULL,
    client_ts INTEGER,
    ip TEXT,
    country TEXT,
    city TEXT,
    ua TEXT,
    device TEXT,
    os TEXT,
    browser TEXT,
    tz TEXT,
    lang TEXT,
    screen TEXT,
    referer TEXT,
    url TEXT,
    notified INTEGER NOT NULL DEFAULT 0
);
"""

# Migrate older DBs by adding columns if missing.
_MIGRATIONS = [
    ("profiles", "frozen", "ALTER TABLE profiles ADD COLUMN frozen INTEGER NOT NULL DEFAULT 0"),
    ("groups", "cut_pct", "ALTER TABLE groups ADD COLUMN cut_pct REAL NOT NULL DEFAULT 20.0"),
    ("groups", "balance", "ALTER TABLE groups ADD COLUMN balance REAL NOT NULL DEFAULT 0.0"),
    ("groups", "wallet_address", "ALTER TABLE groups ADD COLUMN wallet_address TEXT"),
    ("groups", "wallet_network", "ALTER TABLE groups ADD COLUMN wallet_network TEXT"),
    ("groups", "stats", "ALTER TABLE groups ADD COLUMN stats TEXT NOT NULL DEFAULT '{}'"),
    ("groups", "notifications", "ALTER TABLE groups ADD COLUMN notifications TEXT NOT NULL DEFAULT '{}'"),
    ("groups", "auto1", "ALTER TABLE groups ADD COLUMN auto1 TEXT NOT NULL DEFAULT '{}'"),
    ("groups", "multisplit", "ALTER TABLE groups ADD COLUMN multisplit TEXT NOT NULL DEFAULT '[]'"),
    ("groups", "frozen", "ALTER TABLE groups ADD COLUMN frozen INTEGER NOT NULL DEFAULT 0"),
    ("click_events", "group_id", "ALTER TABLE click_events ADD COLUMN group_id INTEGER"),
]


class DB:
    def __init__(self, path: str):
        self.path = path
        self.conn = sqlite3.connect(path, check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        self.lock = threading.RLock()
        with self.lock:
            self.conn.execute("PRAGMA journal_mode=WAL")
            self.conn.execute("PRAGMA foreign_keys=ON")
            self.conn.executescript(SCHEMA)
            self._migrate()
            self.conn.commit()

    def _migrate(self):
        for table, col, sql in _MIGRATIONS:
            try:
                cols = [r[1] for r in self.conn.execute(f"PRAGMA table_info({table})").fetchall()]
                if col not in cols:
                    self.conn.execute(sql)
            except sqlite3.OperationalError:
                pass

    @staticmethod
    def now() -> int:
        return int(time.time())

    @staticmethod
    def gen_code(n: int = 8) -> str:
        alphabet = string.ascii_lowercase + string.digits
        return "".join(random.choice(alphabet) for _ in range(n))

    def _row(self, sql, args=()):
        with self.lock:
            return self.conn.execute(sql, args).fetchone()

    def _all(self, sql, args=()):
        with self.lock:
            return self.conn.execute(sql, args).fetchall()

    def _exec(self, sql, args=()):
        with self.lock:
            cur = self.conn.execute(sql, args)
            self.conn.commit()
            return cur

    # ---- profiles (per-user, DM context) ----
    def gen_referral_code(self) -> str:
        for _ in range(20):
            c = "gc" + self.gen_code(6)
            if not self._row("SELECT 1 FROM profiles WHERE referral_code=?", (c,)) and \
               not self._row("SELECT 1 FROM groups WHERE referral_code=?", (c,)):
                return c
        return "gc" + self.gen_code(10)

    def gen_group_code(self) -> str:
        for _ in range(20):
            c = "grp" + self.gen_code(6)
            if not self._row("SELECT 1 FROM groups WHERE referral_code=?", (c,)) and \
               not self._row("SELECT 1 FROM profiles WHERE referral_code=?", (c,)):
                return c
        return "grp" + self.gen_code(10)

    def create_profile(self, user_id, username, first_name, cut_pct, referral_code):
        self._exec(
            """INSERT OR IGNORE INTO profiles(user_id, username, first_name, cut_pct, created_at, referral_code)
               VALUES(?,?,?,?,?,?)""",
            (user_id, username, first_name, cut_pct, self.now(), referral_code),
        )
        return self.get_profile(user_id)

    def get_profile(self, user_id):
        return self._row("SELECT * FROM profiles WHERE user_id=?", (user_id,))

    def get_profile_by_code(self, code):
        return self._row("SELECT * FROM profiles WHERE referral_code=? OR vanity=?", (code, code))

    def update_profile(self, user_id, **fields):
        if not fields:
            return
        keys = ", ".join(f"{k}=?" for k in fields)
        vals = list(fields.values()) + [user_id]
        self._exec(f"UPDATE profiles SET {keys} WHERE user_id=?", vals)

    def delete_profile(self, user_id):
        self._exec("DELETE FROM wallets WHERE user_id=?", (user_id,))
        self._exec("DELETE FROM referrals WHERE referred_id=? OR referrer_id=?", (user_id, user_id))
        self._exec("DELETE FROM profiles WHERE user_id=?", (user_id,))

    def list_profiles(self, limit=100):
        return self._all(
            "SELECT user_id, username, first_name, frozen, cut_pct, balance, created_at "
            "FROM profiles ORDER BY created_at DESC LIMIT ?",
            (limit,),
        )

    def set_frozen(self, user_id, frozen: bool):
        self.update_profile(user_id, frozen=1 if frozen else 0)

    def is_frozen(self, user_id) -> bool:
        p = self.get_profile(user_id)
        return bool(p and p["frozen"])

    # ---- groups ----
    def add_group(self, chat_id, title, owner_id, cut_pct=20.0, referral_code=None):
        existing = self.get_group(chat_id)
        if existing:
            self._exec(
                "UPDATE groups SET title=?, owner_id=? WHERE chat_id=?",
                (title, owner_id, chat_id),
            )
            return self.get_group(chat_id)
        code = referral_code or self.gen_group_code()
        self._exec(
            """INSERT INTO groups(chat_id, title, owner_id, referral_code, cut_pct, created_at)
               VALUES(?,?,?,?,?,?)""",
            (chat_id, title, owner_id, code, cut_pct, self.now()),
        )
        return self.get_group(chat_id)

    def get_group(self, chat_id):
        return self._row("SELECT * FROM groups WHERE chat_id=?", (chat_id,))

    def get_group_by_vanity(self, vanity):
        return self._row("SELECT * FROM groups WHERE vanity=?", (vanity,))

    def get_group_by_code(self, code):
        return self._row(
            "SELECT * FROM groups WHERE referral_code=? OR vanity=?",
            (code, code),
        )

    def list_groups(self, limit=100):
        return self._all("SELECT * FROM groups ORDER BY created_at DESC LIMIT ?", (limit,))

    def set_group_vanity(self, chat_id, vanity):
        self._exec("UPDATE groups SET vanity=? WHERE chat_id=?", (vanity, chat_id))

    def set_group_field(self, chat_id, **fields):
        if not fields:
            return
        keys = ", ".join(f"{k}=?" for k in fields)
        vals = list(fields.values()) + [chat_id]
        self._exec(f"UPDATE groups SET {keys} WHERE chat_id=?", vals)

    def get_group_json(self, chat_id, field, default):
        g = self.get_group(chat_id)
        if not g:
            return default
        try:
            return json.loads(g[field]) or default
        except Exception:
            return default

    def set_group_json(self, chat_id, field, value):
        self.set_group_field(chat_id, **{field: json.dumps(value)})

    def update_group_stats(self, chat_id, **deltas):
        stats = self.get_group_json(chat_id, "stats", {})
        for k, v in deltas.items():
            stats[k] = stats.get(k, 0) + v
        self.set_group_json(chat_id, "stats", stats)
        return stats

    def reset_group_stats(self, chat_id):
        self.set_group_json(chat_id, "stats", {})

    def set_group_frozen(self, chat_id, frozen: bool):
        self.set_group_field(chat_id, frozen=1 if frozen else 0)

    def is_group_frozen(self, chat_id) -> bool:
        g = self.get_group(chat_id)
        return bool(g and g["frozen"])

    # ---- JSON helpers (profiles) ----
    def get_json(self, user_id, field, default):
        row = self.get_profile(user_id)
        if not row:
            return default
        try:
            return json.loads(row[field]) or default
        except Exception:
            return default

    def set_json(self, user_id, field, value):
        self.update_profile(user_id, **{field: json.dumps(value)})

    def update_stats(self, user_id, **deltas):
        stats = self.get_json(user_id, "stats", {})
        for k, v in deltas.items():
            stats[k] = stats.get(k, 0) + v
        self.set_json(user_id, "stats", stats)
        return stats

    def reset_stats(self, user_id):
        self.set_json(user_id, "stats", {})

    # ---- wallets ----
    def list_wallets(self, user_id):
        return self._all("SELECT * FROM wallets WHERE user_id=? ORDER BY idx", (user_id,))

    def add_wallet(self, user_id, address, network=None, label=None):
        rows = self.list_wallets(user_id)
        idx = (max((r["idx"] for r in rows), default=0)) + 1
        is_default = 1 if not rows else 0
        self._exec(
            """INSERT INTO wallets(user_id, idx, address, network, label, is_default, created_at)
               VALUES(?,?,?,?,?,?,?)""",
            (user_id, idx, address, network, label, is_default, self.now()),
        )
        return idx

    def remove_wallet(self, user_id, idx):
        self._exec("DELETE FROM wallets WHERE user_id=? AND idx=?", (user_id, idx))
        rows = self.list_wallets(user_id)
        if rows and not any(r["is_default"] for r in rows):
            self._exec("UPDATE wallets SET is_default=1 WHERE user_id=? AND idx=?",
                       (user_id, rows[0]["idx"]))

    def set_default_wallet(self, user_id, idx):
        self._exec("UPDATE wallets SET is_default=0 WHERE user_id=?", (user_id,))
        self._exec("UPDATE wallets SET is_default=1 WHERE user_id=? AND idx=?", (user_id, idx))

    # ---- referrals ----
    def add_referral(self, referrer_id, referred_id, code):
        if referrer_id == referred_id:
            return False
        if self._row("SELECT 1 FROM referrals WHERE referred_id=?", (referred_id,)):
            return False
        self._exec(
            "INSERT INTO referrals(referrer_id, referred_id, code, created_at) VALUES(?,?,?,?)",
            (referrer_id, referred_id, code, self.now()),
        )
        self.update_profile(referred_id, referred_by=referrer_id)
        return True

    def count_referrals(self, referrer_id):
        r = self._row("SELECT COUNT(*) AS c FROM referrals WHERE referrer_id=?", (referrer_id,))
        return r["c"] if r else 0

    def list_referrals(self, referrer_id, limit=50):
        return self._all(
            "SELECT * FROM referrals WHERE referrer_id=? ORDER BY created_at DESC LIMIT ?",
            (referrer_id, limit),
        )

    def record_click(self, code, ip, user_agent):
        self._exec(
            "INSERT INTO referral_clicks(code, ip, user_agent, created_at) VALUES(?,?,?,?)",
            (code, ip, user_agent, self.now()),
        )

    def count_clicks(self, code):
        r = self._row("SELECT COUNT(*) AS c FROM referral_clicks WHERE code=?", (code,))
        return r["c"] if r else 0

    # ---- admins ----
    def add_admin(self, user_id, added_by=None):
        self._exec(
            "INSERT OR IGNORE INTO admins(user_id, added_by, added_at) VALUES(?,?,?)",
            (user_id, added_by, self.now()),
        )

    def remove_admin(self, user_id):
        self._exec("DELETE FROM admins WHERE user_id=?", (user_id,))

    def is_admin(self, user_id):
        return bool(self._row("SELECT 1 FROM admins WHERE user_id=?", (user_id,)))

    def list_admins(self):
        return self._all("SELECT * FROM admins ORDER BY added_at")

    # ---- topups ----
    def create_topup(self, user_id, amount, method=None):
        cur = self._exec(
            """INSERT INTO topups(user_id, amount, method, status, created_at, updated_at)
               VALUES(?,?,?,?,?,?)""",
            (user_id, amount, method, "pending", self.now(), self.now()),
        )
        return cur.lastrowid

    def list_topups(self, user_id, limit=20):
        return self._all(
            "SELECT * FROM topups WHERE user_id=? ORDER BY created_at DESC LIMIT ?",
            (user_id, limit),
        )

    def update_topup(self, topup_id, status):
        self._exec("UPDATE topups SET status=?, updated_at=? WHERE id=?",
                   (status, self.now(), topup_id))

    # ---- click events ----
    def insert_click(self, code, referrer_id, group_id, ip, country, city, ua,
                     device, os_, browser, tz, lang, screen, referer, url,
                     client_ts=None):
        cur = self._exec(
            """INSERT INTO click_events(
                   code, referrer_id, group_id, ts, client_ts, ip, country, city, ua,
                   device, os, browser, tz, lang, screen, referer, url, notified)
               VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,0)""",
            (code, referrer_id, group_id, self.now(), client_ts, ip, country, city, ua,
             device, os_, browser, tz, lang, screen, referer, url),
        )
        return cur.lastrowid

    def recent_click_exists(self, code, ip, window_sec=60):
        since = self.now() - window_sec
        r = self._row(
            "SELECT 1 FROM click_events WHERE code=? AND ip=? AND ts>=? LIMIT 1",
            (code, ip, since),
        )
        return bool(r)

    def mark_click_notified(self, click_id):
        self._exec("UPDATE click_events SET notified=1 WHERE id=?", (click_id,))

    def group_click_events(self, group_id, limit=50):
        return self._all(
            "SELECT * FROM click_events WHERE group_id=? ORDER BY id DESC LIMIT ?",
            (group_id, limit),
        )