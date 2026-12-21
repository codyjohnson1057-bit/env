import json
import logging
import re

from telegram import Update, InlineKeyboardButton, InlineKeyboardMarkup
from telegram.constants import ParseMode
from telegram.ext import (
    ApplicationBuilder,
    CommandHandler,
    CallbackQueryHandler,
    MessageHandler,
    filters,
    ContextTypes,
)

import admin as adminmod
import config
import db as dbmod

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(name)s: %(message)s",
)
log = logging.getLogger("gc.bot")

DB = dbmod.DB(config.DB_PATH)

# In-memory pending actions: uid -> {"action": str, "ts": float, "ctx": dict}
PENDING = {}
PENDING_TTL = 600


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------

def esc(s) -> str:
    return str(s).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def fmt_money(x) -> str:
    try:
        return f"${float(x):,.2f}"
    except Exception:
        return "$0.00"


def deep_link(code: str) -> str:
    return f"https://t.me/{config.BOT_USERNAME}?start={code}"


def web_link(code: str) -> str:
    return f"{config.DOMAIN}/r/{code}"


def is_private(update: Update) -> bool:
    return bool(update.effective_chat and update.effective_chat.type == "private")


def is_group(update: Update) -> bool:
    return bool(update.effective_chat and update.effective_chat.type in ("group", "supergroup"))


def _dm_blocked(update: Update) -> bool:
    if not is_private(update):
        return False
    uid = update.effective_user.id if update.effective_user else 0
    return not adminmod.dm_allowed(DB, uid)


async def _deny_dm(update: Update):
    msg = (
        "⛔ Direct messages are restricted.\n"
        f"Use the bot in a group, or contact support at {config.SUPPORT_HANDLE}."
    )
    if update.message:
        await update.message.reply_text(msg)
    elif update.callback_query:
        await update.callback_query.answer("DM restricted. Use a group.", show_alert=True)


async def on_any_update(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if _dm_blocked(update):
        await _deny_dm(update)
        return
    # freeze check for groups and users
    if is_group(update):
        chat_id = update.effective_chat.id
        g = DB.get_group(chat_id)
        if g and g["frozen"]:
            if update.message:
                await update.message.reply_text("❄️ This group is frozen.")
            return
    if update.effective_user and update.effective_user.id:
        if DB.is_frozen(update.effective_user.id):
            if update.message:
                await update.message.reply_text("❄️ Your account is frozen.")
            return


async def _on_error(update, context):
    log.warning("Update error: %s", context.error)


def _set_pending(uid: int, action: str, ctx: dict):
    PENDING[uid] = {"action": action, "ts": __import__("time").time(), "ctx": ctx}


def _get_pending(uid: int):
    p = PENDING.get(uid)
    if not p:
        return None
    if __import__("time").time() - p["ts"] > PENDING_TTL:
        PENDING.pop(uid, None)
        return None
    return p


def _clear_pending(uid: int):
    PENDING.pop(uid, None)


# ---------------------------------------------------------------------------
# keyboards
# ---------------------------------------------------------------------------

def main_menu_kb():
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("👤 Profile", callback_data="m:profile"),
         InlineKeyboardButton("💰 Funds", callback_data="m:funds")],
        [InlineKeyboardButton("👛 Wallet", callback_data="m:wallet"),
         InlineKeyboardButton("⚙️ Settings", callback_data="m:settings")],
        [InlineKeyboardButton("📈 Stats", callback_data="m:stats"),
         InlineKeyboardButton("🔗 Referral", callback_data="m:referral")],
        [InlineKeyboardButton("🛠 Admin", callback_data="m:admin")],
    ])


def settings_kb():
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("🔔 Notifications", callback_data="set:notif"),
         InlineKeyboardButton("✨ Vanity", callback_data="set:vanity")],
        [InlineKeyboardButton("💳 Top-ups", callback_data="set:topups"),
         InlineKeyboardButton("🛡 Support", callback_data="set:admins")],
        [InlineKeyboardButton("⚙️ Others", callback_data="set:other")],
        [InlineKeyboardButton("⬅️ Back", callback_data="m:home")],
    ])


def admin_kb():
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("👥 List Users", callback_data="a:listusers"),
         InlineKeyboardButton("🏘 List Groups", callback_data="a:listgroups")],
        [InlineKeyboardButton("✏️ Edit Group", callback_data="a:editgroup"),
         InlineKeyboardButton("✨ Set Vanity", callback_data="a:setvanity")],
        [InlineKeyboardButton("💵 Set Cut", callback_data="a:setcut"),
         InlineKeyboardButton("👛 Set Wallet", callback_data="a:setwallet")],
        [InlineKeyboardButton("🔗 Set Referral", callback_data="a:setref"),
         InlineKeyboardButton("❄️ Freeze Group", callback_data="a:freeze")],
        [InlineKeyboardButton("🔥 Unfreeze Group", callback_data="a:unfreeze"),
         InlineKeyboardButton("⬅️ Back", callback_data="m:home")],
    ])


def cancel_kb():
    return InlineKeyboardMarkup([[InlineKeyboardButton("✖ Cancel", callback_data="p:cancel")]])


# ---------------------------------------------------------------------------
# text builders — GROUP-CENTRIC when in a group
# ---------------------------------------------------------------------------

def group_profile_text(chat_id) -> str:
    g = DB.get_group(chat_id)
    if not g:
        return (
            "🏘 This group is not registered.\n"
            "An admin can register it with /create_gc in this group."
        )
    stats = DB.get_group_json(chat_id, "stats", {})
    code = g["vanity"] or g["referral_code"]
    clicks = DB.count_clicks(code)
    wallet = g["wallet_address"] or "—"
    frozen = " ❄️ Frozen" if g["frozen"] else ""
    return (
        f"🏘 <b>Group Profile</b>{frozen}\n"
        f"Title: {esc(g['title'] or '')}\n"
        f"Group ID: <code>{g['chat_id']}</code>\n"
        f"Cut: <b>{g['cut_pct']:.1f}%</b>\n"
        f"Balance: <b>{fmt_money(g['balance'])}</b>\n"
        f"Wallet: <code>{esc(wallet)}</code>\n"
        f"Referral code: <code>{code}</code>\n"
        f"Clicks: <b>{clicks}</b>\n"
        f"Stats: <code>{esc(json.dumps(stats))}</code>"
    )


def profile_text(uid) -> str:
    """Individual user card, used in DM only."""
    p = DB.get_profile(uid)
    if not p:
        return "No profile yet. Ask an admin to create one with /create_gc."
    stats = DB.get_json(uid, "stats", {})
    refs = DB.count_referrals(uid)
    clicks = DB.count_clicks(p["referral_code"])
    wallet = p["wallet_address"] or "—"
    frozen = " ❄️ Frozen" if p["frozen"] else ""
    return (
        f"👤 <b>Profile</b>{frozen}\n"
        f"ID: <code>{p['user_id']}</code>\n"
        f"Name: {esc(p['first_name'] or '')}\n"
        f"Cut: <b>{p['cut_pct']:.1f}%</b>\n"
        f"Balance: <b>{fmt_money(p['balance'])}</b>\n"
        f"Wallet: <code>{esc(wallet)}</code>\n"
        f"Referral code: <code>{p['referral_code']}</code>\n"
        f"Referrals: <b>{refs}</b>  •  Clicks: <b>{clicks}</b>\n"
        f"Stats: <code>{esc(json.dumps(stats))}</code>"
    )


def funds_text_group(chat_id) -> str:
    g = DB.get_group(chat_id)
    if not g:
        return "🏘 Group not registered."
    return (
        f"💰 <b>Group Funds</b>\n"
        f"Balance: <b>{fmt_money(g['balance'])}</b>"
    )


def funds_text(uid) -> str:
    p = DB.get_profile(uid)
    if not p:
        return "No profile. Ask an admin to create one."
    tops = DB.list_topups(uid, config.LIMITS["max_topups_list"])
    lines = [f"💰 <b>Funds</b>\nBalance: <b>{fmt_money(p['balance'])}</b>\n"]
    if tops:
        lines.append("<b>Recent top-ups</b>")
        for t in tops[:10]:
            lines.append(f"• #{t['id']} {fmt_money(t['amount'])} [{t['status']}] {t['method'] or ''}")
    else:
        lines.append("No top-ups yet.")
    lines.append("\nWithdraw: <code>/funds withdraw &lt;amount&gt; &lt;address&gt;</code>")
    return "\n".join(lines)


def wallet_text_group(chat_id) -> str:
    g = DB.get_group(chat_id)
    if not g:
        return "🏘 Group not registered."
    wallet = g["wallet_address"] or "—"
    return (
        f"👛 <b>Group Wallet</b>\n"
        f"Address: <code>{esc(wallet)}</code>\n"
        f"Network: {esc(g['wallet_network'] or '—')}\n\n"
        "Wallet changes are admin-only."
    )


def wallet_text(uid) -> str:
    rows = DB.list_wallets(uid)
    if not rows:
        return (
            "👛 <b>Wallet</b>\nNo wallets set.\n"
            f"Wallet is set by admins only. Contact {config.SUPPORT_HANDLE}."
        )
    lines = ["👛 <b>Wallets</b>"]
    for r in rows:
        mark = " ⭐" if r["is_default"] else ""
        lines.append(f"{r['idx']}. <code>{esc(r['address'])}</code>{mark} {esc(r['network'] or '')}")
    lines.append("\nWallet changes are admin-only.")
    return "\n".join(lines)


def stats_text_group(chat_id) -> str:
    stats = DB.get_group_json(chat_id, "stats", {})
    if not stats:
        return "📈 <b>Group Stats</b>\nNo stats recorded."
    lines = ["📈 <b>Group Stats</b>"]
    for k, v in stats.items():
        lines.append(f"• {esc(k)}: <b>{esc(v)}</b>")
    return "\n".join(lines)


def stats_text(uid) -> str:
    stats = DB.get_json(uid, "stats", {})
    if not stats:
        return "📈 <b>Stats</b>\nNo stats recorded."
    lines = ["📈 <b>Stats</b>"]
    for k, v in stats.items():
        lines.append(f"• {esc(k)}: <b>{esc(v)}</b>")
    return "\n".join(lines)


def referral_text_group(chat_id) -> str:
    g = DB.get_group(chat_id)
    if not g:
        return "🏘 Group not registered."
    code = g["vanity"] or g["referral_code"]
    return (
        "🔗 <b>Group Referral</b>\n"
        f"Code: <code>{code}</code>\n"
        f"Web: {web_link(code)}\n"
        f"Bot: {deep_link(code)}\n"
        f"Clicks: <b>{DB.count_clicks(code)}</b>\n\n"
        "Referral code is editable by admins only."
    )


def referral_text(uid) -> str:
    p = DB.get_profile(uid)
    if not p:
        return "No profile. Ask an admin to create one."
    code = p["vanity"] or p["referral_code"]
    refs = DB.list_referrals(uid, 20)
    lines = [
        "🔗 <b>Referral</b>",
        f"Code: <code>{code}</code>",
        f"Web: {web_link(code)}",
        f"Bot: {deep_link(code)}",
        f"Clicks: <b>{DB.count_clicks(code)}</b>",
        f"Referrals: <b>{DB.count_referrals(uid)}</b>",
    ]
    if refs:
        lines.append("\n<b>Latest referrals</b>")
        for r in refs[:10]:
            lines.append(f"• <code>{r['referred_id']}</code>")
    lines.append("\nReferral code is editable by admins only.")
    return "\n".join(lines)


def notifications_text_group(chat_id) -> str:
    n = DB.get_group_json(chat_id, "notifications", {})
    keys = ["hits", "topups", "referrals", "withdrawals", "clicks"]
    lines = ["🔔 <b>Group Notifications</b>"]
    for k in keys:
        state = "ON" if n.get(k, False) else "OFF"
        lines.append(f"• {k}: <b>{state}</b>")
    lines.append("\nToggle: <code>/notifications on|off &lt;key&gt;</code>")
    return "\n".join(lines)


def notifications_text(uid) -> str:
    n = DB.get_json(uid, "notifications", {})
    keys = ["hits", "topups", "referrals", "withdrawals", "clicks"]
    lines = ["🔔 <b>Notifications</b>"]
    for k in keys:
        state = "ON" if n.get(k, False) else "OFF"
        lines.append(f"• {k}: <b>{state}</b>")
    lines.append("\nToggle: <code>/notifications on|off &lt;key&gt;</code>")
    return "\n".join(lines)


def vanity_text() -> str:
    groups = DB.list_groups(50)
    lines = ["✨ <b>Group Vanity Links</b>\n"]
    if not groups:
        lines.append("No groups registered yet.")
    else:
        for g in groups:
            code = g["vanity"] or "(no vanity)"
            lines.append(
                f"• Group <code>{g['chat_id']}</code> — <b>{esc(g['title'] or '')}</b>\n"
                f"  Referral: <code>{g['referral_code']}</code>\n"
                f"  Vanity: <code>{code}</code>\n"
                f"  Web: {web_link(code)}\n"
                f"  Bot: {deep_link(code)}"
            )
    lines.append("\nUse /setvanity <group_id> <slug> (admin).")
    return "\n".join(lines)


def help_text(is_admin: bool = False) -> str:
    base = (
        "📖 <b>Commands</b>\n"
        "/start — open the menu\n"
        "/help — this list\n"
        "/profile — profile card\n"
        "/funds — balance\n"
        "/wallet — wallet\n"
        "/settings — settings\n"
        "/notifications — alert rules\n"
        "/vanity — group vanity links\n"
        "/resetstats — reset counters\n"
        "/delete_gc — delete\n"
    )
    if is_admin:
        base += (
            "\n🛠 <b>Staff / Admin</b>\n"
            "/create_gc [cut%] — create group profile (in group) or user profile (in DM)\n"
            "/groups — list groups\n"
            "/link — link a referral code\n"
            "/referral — referral overview\n"
            "/syncowner — sync owner/admin list\n"
            "/admin — admin panel\n"
            "/listusers — list users\n"
            "/listgroups — list groups\n"
            "/editgroup &lt;group_id&gt; &lt;field&gt; &lt;value&gt;\n"
            "/setcut &lt;id&gt; &lt;pct&gt;\n"
            "/setwallet &lt;id&gt; &lt;address&gt;\n"
            "/setvanity &lt;group_id&gt; &lt;slug&gt;\n"
            "/setreferral &lt;group_id&gt; &lt;code&gt;\n"
            "/freezegroup &lt;group_id&gt;\n"
            "/unfreezegroup &lt;group_id&gt;\n"
        )
    return base


def admin_text() -> str:
    return (
        "🛠 <b>Admin Panel</b>\n"
        "Pick an action, or use commands directly:\n"
        "/listusers, /listgroups, /editgroup, /setcut, /setwallet,\n"
        "/setvanity, /setreferral, /freezegroup, /unfreezegroup"
    )


# ---------------------------------------------------------------------------
# gate decorators
# ---------------------------------------------------------------------------

def staff_only(fn):
    async def wrapper(update: Update, context: ContextTypes.DEFAULT_TYPE):
        uid = update.effective_user.id if update.effective_user else 0
        if not adminmod.is_admin(DB, uid):
            if update.message:
                await update.message.reply_text("⛔ Admin only.")
            elif update.callback_query:
                await update.callback_query.answer("Admin only.", show_alert=True)
            return
        return await fn(update, context)
    return wrapper


admin_only = staff_only


# ---------------------------------------------------------------------------
# command handlers
# ---------------------------------------------------------------------------

async def cmd_start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    uid = user.id

    if is_private(update) and not adminmod.dm_allowed(DB, uid):
        await update.message.reply_text(
            "⛔ Direct messages are restricted.\n"
            f"Use the bot in a group, or contact {config.SUPPORT_HANDLE}."
        )
        return

    if context.args:
        code = context.args[0].strip()
        # referral resolution: groups first, then profiles
        grp = DB.get_group_by_code(code)
        if grp and grp["chat_id"] != update.effective_chat.id:
            DB.update_group_stats(grp["chat_id"], referrals=1)
        else:
            ref = DB.get_profile_by_code(code)
            if ref and ref["user_id"] != uid:
                if DB.add_referral(ref["user_id"], uid, code):
                    DB.update_stats(ref["user_id"], referrals=1)

    if is_group(update):
        chat_id = update.effective_chat.id
        g = DB.get_group(chat_id)
        if g:
            text = group_profile_text(chat_id)
        else:
            text = (
                "🏘 This group is not registered yet.\n"
                "An admin can register it with /create_gc."
            )
        await update.message.reply_text(text, parse_mode=ParseMode.HTML, reply_markup=main_menu_kb())
        return

    p = DB.get_profile(uid)
    is_adm = adminmod.is_admin(DB, uid)
    if not p:
        text = (
            "👋 Welcome.\n"
            "Profile creation is admin-only.\n\n" + help_text(is_adm)
        )
    else:
        text = "🏠 <b>Menu</b>\nPick an action."
    await update.message.reply_text(text, parse_mode=ParseMode.HTML, reply_markup=main_menu_kb())


async def cmd_help(update: Update, context: ContextTypes.DEFAULT_TYPE):
    uid = update.effective_user.id
    await update.message.reply_text(help_text(adminmod.is_admin(DB, uid)), parse_mode=ParseMode.HTML)


async def cmd_create_gc(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """
    Admin-only.
    In a group: creates/updates the GROUP profile (chat_id-keyed) with a group referral code.
    In DM: creates the admin's own user profile (legacy behavior).
    """
    uid = update.effective_user.id
    if not adminmod.is_admin(DB, uid):
        await update.message.reply_text("⛔ Admin only.")
        return

    cut = 20.0
    args = list(context.args or [])
    if args:
        try:
            cut = float(args[0].replace("%", ""))
        except ValueError:
            await update.message.reply_text("Bad cut percent.")
            return
    lim = adminmod.limits_for(DB, uid)
    cut = max(lim["min_cut"], min(lim["max_cut"], cut))

    if is_group(update):
        chat = update.effective_chat
        g = DB.add_group(chat.id, chat.title, uid, cut_pct=cut)
        await update.message.reply_text(
            f"✅ Group profile created.\n"
            f"Group ID: <code>{g['chat_id']}</code>\n"
            f"Cut: <b>{cut:.1f}%</b>\n"
            f"Referral code: <code>{g['referral_code']}</code>",
            parse_mode=ParseMode.HTML,
        )
        return

    # DM path: create user profile
    if DB.get_profile(uid):
        await update.message.reply_text("Profile already exists.")
        return
    code = DB.gen_referral_code()
    DB.create_profile(uid, None, None, cut, code)
    await update.message.reply_text(
        f"✅ User profile created.\nCut: <b>{cut:.1f}%</b>\nReferral code: <code>{code}</code>",
        parse_mode=ParseMode.HTML,
    )


async def cmd_profile(update: Update, context: ContextTypes.DEFAULT_TYPE):
    uid = update.effective_user.id
    if is_private(update) and not adminmod.dm_allowed(DB, uid):
        await update.message.reply_text(f"⛔ DMs restricted. Contact {config.SUPPORT_HANDLE}.")
        return
    if is_group(update):
        text = group_profile_text(update.effective_chat.id)
    else:
        text = profile_text(uid)
    await update.message.reply_text(text, parse_mode=ParseMode.HTML, reply_markup=main_menu_kb())


async def cmd_funds(update: Update, context: ContextTypes.DEFAULT_TYPE):
    uid = update.effective_user.id
    if is_group(update):
        await update.message.reply_text(funds_text_group(update.effective_chat.id), parse_mode=ParseMode.HTML)
        return
    p = DB.get_profile(uid)
    if not p:
        await update.message.reply_text("No profile. Contact support.")
        return

    if context.args and context.args[0].lower() == "withdraw":
        if len(context.args) < 3:
            await update.message.reply_text("Usage: /funds withdraw <amount> <address>")
            return
        try:
            amount = float(context.args[1])
        except ValueError:
            await update.message.reply_text("Bad amount.")
            return
        address = context.args[2]
        if amount <= 0 or amount > float(p["balance"]):
            await update.message.reply_text("Invalid amount or insufficient balance.")
            return
        tid = DB.create_topup(uid, -amount, f"withdrawal:{address}")
        DB.update_profile(uid, balance=float(p["balance"]) - amount)
        DB.update_stats(uid, withdrawals=1)
        await update.message.reply_text(
            f"📤 Withdrawal requested: {fmt_money(amount)}\n"
            f"To: <code>{esc(address)}</code>\nRequest #{tid}",
            parse_mode=ParseMode.HTML,
        )
        return
    await update.message.reply_text(funds_text(uid), parse_mode=ParseMode.HTML)


async def cmd_wallet(update: Update, context: ContextTypes.DEFAULT_TYPE):
    uid = update.effective_user.id
    if is_group(update):
        await update.message.reply_text(wallet_text_group(update.effective_chat.id), parse_mode=ParseMode.HTML)
        return
    p = DB.get_profile(uid)
    if not p:
        await update.message.reply_text("No profile. Contact support.")
        return
    args = context.args
    if not args:
        await update.message.reply_text(wallet_text(uid), parse_mode=ParseMode.HTML)
        return
    if args[0].lower() in ("add", "del", "use") or args[0].isdigit():
        if not adminmod.is_admin(DB, uid):
            await update.message.reply_text("⛔ Wallet changes are admin-only.")
            return
        target = uid
        rest = list(args)
        if rest and rest[0].lstrip("-").isdigit() and len(rest) > 1:
            target = int(rest[0]); rest = rest[1:]
        sub = rest[0].lower()
        if sub == "add" and len(rest) >= 2:
            DB.add_wallet(target, rest[1], rest[2] if len(rest) > 2 else None)
            await update.message.reply_text("✅ Wallet added.")
            return
        if sub == "del" and len(rest) >= 2 and rest[1].isdigit():
            DB.remove_wallet(target, int(rest[1]))
            await update.message.reply_text("🗑 Removed.")
            return
        if sub == "use" and len(rest) >= 2 and rest[1].isdigit():
            DB.set_default_wallet(target, int(rest[1]))
            await update.message.reply_text("⭐ Default set.")
            return
    await update.message.reply_text("Wallet changes are admin-only.")


async def cmd_settings(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text("⚙️ <b>Settings</b>", parse_mode=ParseMode.HTML, reply_markup=settings_kb())


async def cmd_notifications(update: Update, context: ContextTypes.DEFAULT_TYPE):
    uid = update.effective_user.id
    args = context.args
    if is_group(update):
        chat_id = update.effective_chat.id
        if not args:
            await update.message.reply_text(notifications_text_group(chat_id), parse_mode=ParseMode.HTML)
            return
        if not adminmod.is_admin(DB, uid):
            await update.message.reply_text("⛔ Admin only.")
            return
        if len(args) < 2 or args[0].lower() not in ("on", "off"):
            await update.message.reply_text("Usage: /notifications on|off <key>")
            return
        val = args[0].lower() == "on"
        key = args[1].lower()
        n = DB.get_group_json(chat_id, "notifications", {})
        n[key] = val
        DB.set_group_json(chat_id, "notifications", n)
        await update.message.reply_text(f"🔔 {key} → {'ON' if val else 'OFF'}")
        return

    if not DB.get_profile(uid):
        await update.message.reply_text("No profile. Contact support.")
        return
    if not args:
        await update.message.reply_text(notifications_text(uid), parse_mode=ParseMode.HTML)
        return
    if len(args) < 2 or args[0].lower() not in ("on", "off"):
        await update.message.reply_text("Usage: /notifications on|off <key>")
        return
    val = args[0].lower() == "on"
    key = args[1].lower()
    n = DB.get_json(uid, "notifications", {})
    n[key] = val
    DB.set_json(uid, "notifications", n)
    await update.message.reply_text(f"🔔 {key} → {'ON' if val else 'OFF'}")


@staff_only
async def cmd_auto1(update: Update, context: ContextTypes.DEFAULT_TYPE):
    uid = update.effective_user.id
    args = context.args
    if is_group(update):
        chat_id = update.effective_chat.id
        a = DB.get_group_json(chat_id, "auto1", {})
        if not args:
            await update.message.reply_text(
                f"⚙️ <b>Group Auto1</b>\nEnabled: <b>{'ON' if a.get('enabled') else 'OFF'}</b>\n"
                f"Percent: <b>{a.get('pct', 0)}%</b>",
                parse_mode=ParseMode.HTML,
            )
            return
        sub = args[0].lower()
        if sub in ("on", "off"):
            a["enabled"] = sub == "on"
        elif sub == "set" and len(args) >= 2:
            try:
                a["pct"] = float(args[1])
            except ValueError:
                await update.message.reply_text("Bad percent.")
                return
        else:
            await update.message.reply_text("Usage: /auto1 on|off | /auto1 set <pct>")
            return
        DB.set_group_json(chat_id, "auto1", a)
        await update.message.reply_text("✅ Auto1 updated.")
        return

    if not DB.get_profile(uid):
        await update.message.reply_text("No profile.")
        return
    a = DB.get_json(uid, "auto1", {})
    if not args:
        await update.message.reply_text(
            f"⚙️ <b>Auto1</b>\nEnabled: <b>{'ON' if a.get('enabled') else 'OFF'}</b>\n"
            f"Percent: <b>{a.get('pct', 0)}%</b>",
            parse_mode=ParseMode.HTML,
        )
        return
    sub = args[0].lower()
    if sub in ("on", "off"):
        a["enabled"] = sub == "on"
    elif sub == "set" and len(args) >= 2:
        try:
            a["pct"] = float(args[1])
        except ValueError:
            await update.message.reply_text("Bad percent.")
            return
    else:
        await update.message.reply_text("Usage: /auto1 on|off | /auto1 set <pct>")
        return
    DB.set_json(uid, "auto1", a)
    await update.message.reply_text("✅ Auto1 updated.")


def multisplit_text_group(chat_id) -> str:
    items = DB.get_group_json(chat_id, "multisplit", [])
    if not items:
        return "🧩 <b>Group Multisplit</b>\nNo destinations.\n<code>/multisplit add &lt;address&gt; &lt;pct&gt;</code>"
    lines = ["🧩 <b>Group Multisplit</b>"]
    total = 0.0
    for i, it in enumerate(items, 1):
        total += float(it.get("pct", 0))
        lines.append(f"{i}. <code>{esc(it.get('address'))}</code> — {it.get('pct')}%")
    lines.append(f"Total: <b>{total:.1f}%</b>")
    return "\n".join(lines)


def multisplit_text(uid) -> str:
    items = DB.get_json(uid, "multisplit", [])
    if not items:
        return "🧩 <b>Multisplit</b>\nNo destinations.\n<code>/multisplit add &lt;address&gt; &lt;pct&gt;</code>"
    lines = ["🧩 <b>Multisplit</b>"]
    total = 0.0
    for i, it in enumerate(items, 1):
        total += float(it.get("pct", 0))
        lines.append(f"{i}. <code>{esc(it.get('address'))}</code> — {it.get('pct')}%")
    lines.append(f"Total: <b>{total:.1f}%</b>")
    return "\n".join(lines)


@staff_only
async def cmd_multisplit(update: Update, context: ContextTypes.DEFAULT_TYPE):
    uid = update.effective_user.id
    args = context.args
    if is_group(update):
        chat_id = update.effective_chat.id
        items = DB.get_group_json(chat_id, "multisplit", [])
        if not args:
            await update.message.reply_text(multisplit_text_group(chat_id), parse_mode=ParseMode.HTML)
            return
        sub = args[0].lower()
        if sub == "clear":
            DB.set_group_json(chat_id, "multisplit", [])
            await update.message.reply_text("🧩 Cleared.")
            return
        if sub == "add":
            if len(args) < 3:
                await update.message.reply_text("Usage: /multisplit add <address> <pct>")
                return
            try:
                pct = float(args[2])
            except ValueError:
                await update.message.reply_text("Bad percent.")
                return
            total = sum(float(i.get("pct", 0)) for i in items) + pct
            if total > 100.0:
                await update.message.reply_text(f"Total would be {total:.1f}% (max 100%).")
                return
            items.append({"address": args[1], "pct": pct})
            DB.set_group_json(chat_id, "multisplit", items)
            await update.message.reply_text("✅ Added.")
            return
        await update.message.reply_text("Usage: /multisplit [add <addr> <pct> | clear]")
        return

    if not DB.get_profile(uid):
        await update.message.reply_text("No profile.")
        return
    items = DB.get_json(uid, "multisplit", [])
    if not args:
        await update.message.reply_text(multisplit_text(uid), parse_mode=ParseMode.HTML)
        return
    sub = args[0].lower()
    if sub == "clear":
        DB.set_json(uid, "multisplit", [])
        await update.message.reply_text("🧩 Cleared.")
        return
    if sub == "add":
        if len(args) < 3:
            await update.message.reply_text("Usage: /multisplit add <address> <pct>")
            return
        try:
            pct = float(args[2])
        except ValueError:
            await update.message.reply_text("Bad percent.")
            return
        total = sum(float(i.get("pct", 0)) for i in items) + pct
        if total > 100.0:
            await update.message.reply_text(f"Total would be {total:.1f}% (max 100%).")
            return
        items.append({"address": args[1], "pct": pct})
        DB.set_json(uid, "multisplit", items)
        await update.message.reply_text("✅ Added.")
        return
    await update.message.reply_text("Usage: /multisplit [add <addr> <pct> | clear]")


@staff_only
async def cmd_cut(update: Update, context: ContextTypes.DEFAULT_TYPE):
    uid = update.effective_user.id
    if is_group(update):
        chat_id = update.effective_chat.id
        g = DB.get_group(chat_id)
        if not g:
            await update.message.reply_text("Group not registered. Use /create_gc first.")
            return
        if not context.args:
            await update.message.reply_text(
                f"Group share: <b>{g['cut_pct']:.1f}%</b>\nChange: <code>/cut &lt;pct&gt;</code>",
                parse_mode=ParseMode.HTML,
            )
            return
        try:
            cut = float(context.args[0].replace("%", ""))
        except ValueError:
            await update.message.reply_text("Bad percent.")
            return
        lim = adminmod.limits_for(DB, uid)
        cut = max(lim["min_cut"], min(lim["max_cut"], cut))
        DB.set_group_field(chat_id, cut_pct=cut)
        await update.message.reply_text(f"✅ Group share now <b>{cut:.1f}%</b>", parse_mode=ParseMode.HTML)
        return

    p = DB.get_profile(uid)
    if not p:
        await update.message.reply_text("No profile.")
        return
    if not context.args:
        await update.message.reply_text(
            f"Your share: <b>{p['cut_pct']:.1f}%</b>\nChange: <code>/cut &lt;pct&gt;</code>",
            parse_mode=ParseMode.HTML,
        )
        return
    try:
        cut = float(context.args[0].replace("%", ""))
    except ValueError:
        await update.message.reply_text("Bad percent.")
        return
    lim = adminmod.limits_for(DB, uid)
    cut = max(lim["min_cut"], min(lim["max_cut"], cut))
    DB.update_profile(uid, cut_pct=cut)
    await update.message.reply_text(f"✅ Share now <b>{cut:.1f}%</b>", parse_mode=ParseMode.HTML)


async def cmd_vanity(update: Update, context: ContextTypes.DEFAULT_TYPE):
    uid = update.effective_user.id
    if is_private(update) and not adminmod.dm_allowed(DB, uid):
        await update.message.reply_text(f"⛔ DMs restricted. Contact {config.SUPPORT_HANDLE}.")
        return
    if not context.args:
        await update.message.reply_text(vanity_text(), parse_mode=ParseMode.HTML)
        return
    if not adminmod.is_admin(DB, uid):
        await update.message.reply_text("⛔ Vanity is admin-only.")
        return
    if len(context.args) < 2:
        await update.message.reply_text("Usage: /vanity <group_id> <slug>")
        return
    try:
        gid = int(context.args[0])
    except ValueError:
        await update.message.reply_text("Bad group ID.")
        return
    slug = context.args[1].strip().lower()
    if not re.fullmatch(r"[a-z0-9_-]{1,64}", slug):
        await update.message.reply_text("Slug must be a-z 0-9 _ - up to 64 chars.")
        return
    if DB._row("SELECT 1 FROM groups WHERE vanity=? AND chat_id!=?", (slug, gid)):
        await update.message.reply_text("Slug taken.")
        return
    if DB._row("SELECT 1 FROM profiles WHERE vanity=? OR referral_code=?", (slug, slug)):
        await update.message.reply_text("Slug collides with an existing code.")
        return
    DB.set_group_vanity(gid, slug)
    await update.message.reply_text(
        f"✅ Group <code>{gid}</code> vanity set: <code>{slug}</code>\n"
        f"Web: {web_link(slug)}\nBot: {deep_link(slug)}",
        parse_mode=ParseMode.HTML,
    )


async def cmd_resetstats(update: Update, context: ContextTypes.DEFAULT_TYPE):
    uid = update.effective_user.id
    if is_group(update):
        if not adminmod.is_admin(DB, uid):
            await update.message.reply_text("⛔ Admin only.")
            return
        DB.reset_group_stats(update.effective_chat.id)
        await update.message.reply_text("♻️ Group stats reset.")
        return
    if not DB.get_profile(uid):
        await update.message.reply_text("No profile.")
        return
    DB.reset_stats(uid)
    await update.message.reply_text("♻️ Stats reset.")


async def cmd_delete_gc(update: Update, context: ContextTypes.DEFAULT_TYPE):
    uid = update.effective_user.id
    if is_group(update):
        await update.message.reply_text("Group profiles cannot be deleted via command.")
        return
    if not DB.get_profile(uid):
        await update.message.reply_text("No profile.")
        return
    if context.args and context.args[0].lower() in ("yes", "confirm"):
        DB.delete_profile(uid)
        await update.message.reply_text("🗑 Profile deleted.")
        return
    await update.message.reply_text("⚠️ Confirm: <code>/delete_gc yes</code>", parse_mode=ParseMode.HTML)


# ---------------------------------------------------------------------------
# staff commands
# ---------------------------------------------------------------------------

@staff_only
async def cmd_link(update: Update, context: ContextTypes.DEFAULT_TYPE):
    uid = update.effective_user.id
    if context.args and context.args[0].lstrip("-").isdigit():
        target = int(context.args[0])
        g = DB.get_group(target)
        if g:
            code = g["vanity"] or g["referral_code"]
            await update.message.reply_text(
                f"Group <code>{target}</code>\nCode: <code>{code}</code>\n"
                f"Web: {web_link(code)}\nBot: {deep_link(code)}",
                parse_mode=ParseMode.HTML,
            )
            return
        p = DB.get_profile(target)
        if not p:
            await update.message.reply_text("No such user or group.")
            return
        code = p["vanity"] or p["referral_code"]
        await update.message.reply_text(
            f"User <code>{target}</code>\nCode: <code>{code}</code>\n"
            f"Web: {web_link(code)}\nBot: {deep_link(code)}",
            parse_mode=ParseMode.HTML,
        )
        return
    await update.message.reply_text("Usage: /link <user_or_group_id>")


@staff_only
async def cmd_referral(update: Update, context: ContextTypes.DEFAULT_TYPE):
    target = None
    if context.args:
        arg = context.args[0]
        if arg.lstrip("-").isdigit():
            target = int(arg)
        else:
            g = DB.get_group_by_code(arg)
            if g:
                target = g["chat_id"]
            else:
                p = DB.get_profile_by_code(arg)
                if p:
                    target = p["user_id"]
    if target is None:
        target = update.effective_user.id

    g = DB.get_group(target)
    if g:
        code = g["vanity"] or g["referral_code"]
        await update.message.reply_text(
            f"📊 <b>Group referral</b>\nGroup: <code>{target}</code>\n"
            f"Code: <code>{code}</code>\nClicks: <b>{DB.count_clicks(code)}</b>",
            parse_mode=ParseMode.HTML,
        )
        return
    p = DB.get_profile(target)
    if not p:
        await update.message.reply_text("No such user or group.")
        return
    code = p["vanity"] or p["referral_code"]
    refs = DB.list_referrals(target, 50)
    lines = [
        "📊 <b>Referral overview</b>",
        f"User: <code>{target}</code>",
        f"Code: <code>{code}</code>",
        f"Clicks: <b>{DB.count_clicks(code)}</b>",
        f"Referrals: <b>{DB.count_referrals(target)}</b>",
    ]
    for r in refs[:20]:
        lines.append(f"• <code>{r['referred_id']}</code>")
    await update.message.reply_text("\n".join(lines), parse_mode=ParseMode.HTML)


@staff_only
async def cmd_syncowner(update: Update, context: ContextTypes.DEFAULT_TYPE):
    uid = update.effective_user.id
    added = 0
    for sid in config.STAFF_IDS:
        if not DB.is_admin(sid):
            DB.add_admin(sid, added_by=uid); added += 1
    if config.OWNER_ID and not DB.is_admin(config.OWNER_ID):
        DB.add_admin(config.OWNER_ID, added_by=uid); added += 1
    admins = DB.list_admins()
    lines = [f"✅ Synced {added} admin(s).", f"Total: {len(admins)}"]
    for a in admins:
        lines.append(f"• <code>{a['user_id']}</code>")
    await update.message.reply_text("\n".join(lines), parse_mode=ParseMode.HTML)


@staff_only
async def cmd_admin(update: Update, context: ContextTypes.DEFAULT_TYPE):
    uid = update.effective_user.id
    args = context.args
    if not args or args[0].lower() == "list":
        admins = DB.list_admins()
        lines = ["🛡 <b>Admins</b>"]
        for a in admins:
            lines.append(f"• <code>{a['user_id']}</code>")
        if not admins:
            lines.append("— none —")
        await update.message.reply_text("\n".join(lines), parse_mode=ParseMode.HTML, reply_markup=admin_kb())
        return
    sub = args[0].lower()
    if sub == "add" and len(args) >= 2 and args[1].lstrip("-").isdigit():
        DB.add_admin(int(args[1]), added_by=uid)
        await update.message.reply_text(f"✅ Admin added: <code>{args[1]}</code>", parse_mode=ParseMode.HTML)
        return
    if sub == "del" and len(args) >= 2 and args[1].lstrip("-").isdigit():
        DB.remove_admin(int(args[1]))
        await update.message.reply_text("🗑 Admin removed.", parse_mode=ParseMode.HTML)
        return
    await update.message.reply_text("Usage: /admin [list | add <id> | del <id>]")


@staff_only
async def cmd_listusers(update: Update, context: ContextTypes.DEFAULT_TYPE):
    rows = DB.list_profiles(100)
    lines = [f"👥 <b>Users</b> ({len(rows)})"]
    for r in rows[:50]:
        state = "❄️" if r["frozen"] else "✅"
        lines.append(f"{state} <code>{r['user_id']}</code> {esc(r['first_name'] or r['username'] or '')}")
    await update.message.reply_text("\n".join(lines), parse_mode=ParseMode.HTML)


@staff_only
async def cmd_listgroups(update: Update, context: ContextTypes.DEFAULT_TYPE):
    rows = DB.list_groups(100)
    lines = [f"🏘 <b>Groups</b> ({len(rows)})"]
    for g in rows:
        code = g["vanity"] or g["referral_code"]
        state = "❄️" if g["frozen"] else "✅"
        lines.append(f"{state} <code>{g['chat_id']}</code> — {esc(g['title'] or '')} — <code>{code}</code>")
    await update.message.reply_text("\n".join(lines), parse_mode=ParseMode.HTML)


@staff_only
async def cmd_editgroup(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if len(context.args) < 3:
        await update.message.reply_text(
            "Usage: /editgroup <group_id> <field> <value>\n"
            "Fields: cut, balance, wallet, referral, vanity, title"
        )
        return
    try:
        target = int(context.args[0])
    except ValueError:
        await update.message.reply_text("Bad group ID.")
        return
    field = context.args[1].lower()
    value = " ".join(context.args[2:])
    g = DB.get_group(target)
    if not g:
        await update.message.reply_text("No such group.")
        return
    if field == "cut":
        try: DB.set_group_field(target, cut_pct=float(value))
        except ValueError: await update.message.reply_text("Bad cut."); return
    elif field == "balance":
        try: DB.set_group_field(target, balance=float(value))
        except ValueError: await update.message.reply_text("Bad balance."); return
    elif field == "wallet":
        DB.set_group_field(target, wallet_address=value)
    elif field == "referral":
        DB.set_group_field(target, referral_code=value)
    elif field == "vanity":
        DB.set_group_field(target, vanity=value)
    elif field == "title":
        DB.set_group_field(target, title=value)
    else:
        await update.message.reply_text("Unknown field.")
        return
    await update.message.reply_text(f"✅ Updated group <code>{target}</code> {field}.", parse_mode=ParseMode.HTML)


@staff_only
async def cmd_setcut(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if len(context.args) < 2:
        await update.message.reply_text("Usage: /setcut <id> <pct>")
        return
    try:
        target = int(context.args[0]); pct = float(context.args[1])
    except ValueError:
        await update.message.reply_text("Bad args.")
        return
    if DB.get_group(target):
        DB.set_group_field(target, cut_pct=pct)
        await update.message.reply_text(f"✅ Group cut set to {pct:.1f}% for <code>{target}</code>.", parse_mode=ParseMode.HTML)
        return
    if not DB.get_profile(target):
        await update.message.reply_text("No such user or group.")
        return
    DB.update_profile(target, cut_pct=pct)
    await update.message.reply_text(f"✅ Cut set to {pct:.1f}% for <code>{target}</code>.", parse_mode=ParseMode.HTML)


@staff_only
async def cmd_setwallet(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if len(context.args) < 2:
        await update.message.reply_text("Usage: /setwallet <id> <address>")
        return
    try:
        target = int(context.args[0])
    except ValueError:
        await update.message.reply_text("Bad ID.")
        return
    if DB.get_group(target):
        DB.set_group_field(target, wallet_address=context.args[1])
        await update.message.reply_text(f"✅ Group wallet set for <code>{target}</code>.", parse_mode=ParseMode.HTML)
        return
    DB.update_profile(target, wallet_address=context.args[1])
    await update.message.reply_text(f"✅ Wallet set for <code>{target}</code>.", parse_mode=ParseMode.HTML)


@staff_only
async def cmd_setvanity(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if len(context.args) < 2:
        await update.message.reply_text("Usage: /setvanity <group_id> <slug>")
        return
    try:
        gid = int(context.args[0])
    except ValueError:
        await update.message.reply_text("Bad group ID.")
        return
    slug = context.args[1].strip().lower()
    if not re.fullmatch(r"[a-z0-9_-]{1,64}", slug):
        await update.message.reply_text("Slug must be a-z 0-9 _ - up to 64 chars.")
        return
    if not DB.get_group(gid):
        await update.message.reply_text("No such group.")
        return
    if DB._row("SELECT 1 FROM groups WHERE vanity=? AND chat_id!=?", (slug, gid)):
        await update.message.reply_text("Slug taken.")
        return
    DB.set_group_vanity(gid, slug)
    await update.message.reply_text(f"✅ Group <code>{gid}</code> vanity: <code>{slug}</code>", parse_mode=ParseMode.HTML)


@staff_only
async def cmd_setreferral(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if len(context.args) < 2:
        await update.message.reply_text("Usage: /setreferral <id> <code>")
        return
    try:
        target = int(context.args[0])
    except ValueError:
        await update.message.reply_text("Bad ID.")
        return
    code = context.args[1].strip()
    if not re.fullmatch(r"[a-z0-9_-]{1,64}", code):
        await update.message.reply_text("Code must be a-z 0-9 _ - up to 64 chars.")
        return
    if DB.get_group(target):
        DB.set_group_field(target, referral_code=code)
        await update.message.reply_text(f"✅ Group referral set to <code>{code}</code> for <code>{target}</code>.", parse_mode=ParseMode.HTML)
        return
    if not DB.get_profile(target):
        await update.message.reply_text("No such user or group.")
        return
    DB.update_profile(target, referral_code=code)
    await update.message.reply_text(f"✅ Referral code set to <code>{code}</code> for <code>{target}</code>.", parse_mode=ParseMode.HTML)


@staff_only
async def cmd_freezegroup(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not context.args or not context.args[0].lstrip("-").isdigit():
        await update.message.reply_text("Usage: /freezegroup <group_id>")
        return
    target = int(context.args[0])
    if not DB.get_group(target):
        await update.message.reply_text("No such group.")
        return
    DB.set_group_frozen(target, True)
    await update.message.reply_text(f"❄️ Group <code>{target}</code> frozen.", parse_mode=ParseMode.HTML)


@staff_only
async def cmd_unfreezegroup(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not context.args or not context.args[0].lstrip("-").isdigit():
        await update.message.reply_text("Usage: /unfreezegroup <group_id>")
        return
    target = int(context.args[0])
    DB.set_group_frozen(target, False)
    await update.message.reply_text(f"🔥 Group <code>{target}</code> unfrozen.", parse_mode=ParseMode.HTML)


@staff_only
async def cmd_groups(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await cmd_listgroups(update, context)


@staff_only
async def cmd_creategroup(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_group(update):
        await update.message.reply_text("Use this command in a group.")
        return
    chat = update.effective_chat
    uid = update.effective_user.id
    g = DB.add_group(chat.id, chat.title, uid)
    await update.message.reply_text(
        f"✅ Group registered: <code>{g['chat_id']}</code>\n"
        f"Referral code: <code>{g['referral_code']}</code>",
        parse_mode=ParseMode.HTML,
    )


# ---------------------------------------------------------------------------
# text input for pending actions
# ---------------------------------------------------------------------------

async def on_text(update: Update, context: ContextTypes.DEFAULT_TYPE):
    uid = update.effective_user.id
    p = _get_pending(uid)
    if not p:
        return
    text = (update.message.text or "").strip()
    action = p["action"]
    ctx = p["ctx"]

    if action == "editgroup":
        parts = text.split()
        if len(parts) < 2:
            await update.message.reply_text("Need: <group_id> <field> <value>")
            return
        gid = parts[0]
        field = parts[1].lower()
        value = " ".join(parts[2:])
        if field == "cut":
            try: DB.set_group_field(int(gid), cut_pct=float(value))
            except Exception: await update.message.reply_text("Bad cut."); return
        elif field == "balance":
            try: DB.set_group_field(int(gid), balance=float(value))
            except Exception: await update.message.reply_text("Bad balance."); return
        elif field == "wallet":
            DB.set_group_field(int(gid), wallet_address=value)
        elif field == "referral":
            DB.set_group_field(int(gid), referral_code=value)
        elif field == "vanity":
            DB.set_group_field(int(gid), vanity=value)
        elif field == "title":
            DB.set_group_field(int(gid), title=value)
        else:
            await update.message.reply_text("Unknown field.")
            return
        _clear_pending(uid)
        await update.message.reply_text(f"✅ Group <code>{gid}</code> {field} updated.", parse_mode=ParseMode.HTML)
        return

    if action == "setcut":
        parts = text.split()
        if len(parts) < 2:
            await update.message.reply_text("Need: <id> <pct>")
            return
        try:
            target = int(parts[0]); pct = float(parts[1])
        except ValueError:
            await update.message.reply_text("Bad args.")
            return
        if DB.get_group(target):
            DB.set_group_field(target, cut_pct=pct)
        elif DB.get_profile(target):
            DB.update_profile(target, cut_pct=pct)
        else:
            await update.message.reply_text("No such user or group.")
            return
        _clear_pending(uid)
        await update.message.reply_text(f"✅ Cut set to {pct:.1f}% for <code>{target}</code>.", parse_mode=ParseMode.HTML)
        return

    if action == "setwallet":
        parts = text.split()
        if len(parts) < 2:
            await update.message.reply_text("Need: <id> <address>")
            return
        target = int(parts[0]); address = " ".join(parts[1:])
        if DB.get_group(target):
            DB.set_group_field(target, wallet_address=address)
        elif DB.get_profile(target):
            DB.update_profile(target, wallet_address=address)
        else:
            await update.message.reply_text("No such user or group.")
            return
        _clear_pending(uid)
        await update.message.reply_text(f"✅ Wallet set for <code>{target}</code>.", parse_mode=ParseMode.HTML)
        return

    if action == "setvanity":
        parts = text.split()
        if len(parts) < 2:
            await update.message.reply_text("Need: <group_id> <slug>")
            return
        gid = int(parts[0]); slug = parts[1].strip().lower()
        if not re.fullmatch(r"[a-z0-9_-]{1,64}", slug):
            await update.message.reply_text("Bad slug.")
            return
        if not DB.get_group(gid):
            await update.message.reply_text("No such group.")
            return
        DB.set_group_vanity(gid, slug)
        _clear_pending(uid)
        await update.message.reply_text(f"✅ Vanity set for <code>{gid}</code>: <code>{slug}</code>", parse_mode=ParseMode.HTML)
        return

    if action == "setref":
        parts = text.split()
        if len(parts) < 2:
            await update.message.reply_text("Need: <id> <code>")
            return
        target = int(parts[0]); code = parts[1].strip()
        if DB.get_group(target):
            DB.set_group_field(target, referral_code=code)
        elif DB.get_profile(target):
            DB.update_profile(target, referral_code=code)
        else:
            await update.message.reply_text("No such user or group.")
            return
        _clear_pending(uid)
        await update.message.reply_text(f"✅ Referral set for <code>{target}</code>: <code>{code}</code>", parse_mode=ParseMode.HTML)
        return

    if action == "freeze":
        parts = text.split()
        if not parts or not parts[0].lstrip("-").isdigit():
            await update.message.reply_text("Need: <group_id>")
            return
        target = int(parts[0])
        if not DB.get_group(target):
            await update.message.reply_text("No such group.")
            return
        DB.set_group_frozen(target, True)
        _clear_pending(uid)
        await update.message.reply_text(f"❄️ Group <code>{target}</code> frozen.", parse_mode=ParseMode.HTML)
        return

    if action == "unfreeze":
        parts = text.split()
        if not parts or not parts[0].lstrip("-").isdigit():
            await update.message.reply_text("Need: <group_id>")
            return
        target = int(parts[0])
        DB.set_group_frozen(target, False)
        _clear_pending(uid)
        await update.message.reply_text(f"🔥 Group <code>{target}</code> unfrozen.", parse_mode=ParseMode.HTML)
        return


# ---------------------------------------------------------------------------
# callback router
# ---------------------------------------------------------------------------

async def on_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    uid = q.from_user.id
    data = q.data or ""

    async def edit(text, kb=None):
        try:
            await q.edit_message_text(text, parse_mode=ParseMode.HTML, reply_markup=kb)
        except Exception:
            await q.message.reply_text(text, parse_mode=ParseMode.HTML, reply_markup=kb)

    if is_private(update) and not adminmod.dm_allowed(DB, uid):
        await q.answer("DM restricted.", show_alert=True)
        return

    if data == "p:cancel":
        _clear_pending(uid)
        await edit("✖ Cancelled.", main_menu_kb())
        return

    if data == "m:home":
        await edit("🏠 <b>Menu</b>", main_menu_kb())
    elif data == "m:profile":
        await edit(profile_text(uid), main_menu_kb())
    elif data == "m:funds":
        await edit(funds_text(uid), main_menu_kb())
    elif data == "m:wallet":
        await edit(wallet_text(uid), main_menu_kb())
    elif data == "m:stats":
        await edit(stats_text(uid), main_menu_kb())
    elif data == "m:referral":
        await edit(referral_text(uid), main_menu_kb())
    elif data == "m:settings":
        await edit("⚙️ <b>Settings</b>", settings_kb())
    elif data == "m:admin":
        if adminmod.is_admin(DB, uid):
            await edit(admin_text(), admin_kb())
        else:
            await edit("🛠 Admin\n" + f"Contact {config.SUPPORT_HANDLE} for support.", main_menu_kb())
    elif data == "set:notif":
        await edit(notifications_text(uid), settings_kb())
    elif data == "set:vanity":
        await edit(vanity_text(), settings_kb())
    elif data == "set:topups":
        await edit(funds_text(uid), settings_kb())
    elif data == "set:admins":
        await edit(f"🛡 Support\nDM {config.SUPPORT_HANDLE} for support.", settings_kb())
    elif data == "set:other":
        await edit(
            "⚙️ <b>Others</b>\n"
            "Most settings are admin-only.\n"
            f"Contact {config.SUPPORT_HANDLE} for changes.",
            settings_kb(),
        )
    elif data == "a:listusers":
        if not adminmod.is_admin(DB, uid):
            await edit("⛔ Admin only.", main_menu_kb()); return
        rows = DB.list_profiles(50)
        lines = [f"👥 Users ({len(rows)})"]
        for r in rows:
            state = "❄️" if r["frozen"] else "✅"
            lines.append(f"{state} <code>{r['user_id']}</code>")
        await edit("\n".join(lines), admin_kb())
    elif data == "a:listgroups":
        if not adminmod.is_admin(DB, uid):
            await edit("⛔ Admin only.", main_menu_kb()); return
        rows = DB.list_groups(50)
        lines = [f"🏘 Groups ({len(rows)})"]
        for g in rows:
            code = g["vanity"] or g["referral_code"]
            state = "❄️" if g["frozen"] else "✅"
            lines.append(f"{state} <code>{g['chat_id']}</code> — {esc(g['title'] or '')} — <code>{code}</code>")
        await edit("\n".join(lines), admin_kb())
    elif data == "a:editgroup":
        _set_pending(uid, "editgroup", {})
        await edit("✏️ Send: <group_id> <field> <value>\n"
                   "Fields: cut, balance, wallet, referral, vanity, title", cancel_kb())
    elif data == "a:setvanity":
        _set_pending(uid, "setvanity", {})
        await edit("✨ Send: <group_id> <slug>", cancel_kb())
    elif data == "a:setcut":
        _set_pending(uid, "setcut", {})
        await edit("💵 Send: <id> <pct>", cancel_kb())
    elif data == "a:setwallet":
        _set_pending(uid, "setwallet", {})
        await edit("👛 Send: <id> <address>", cancel_kb())
    elif data == "a:setref":
        _set_pending(uid, "setref", {})
        await edit("🔗 Send: <id> <code>", cancel_kb())
    elif data == "a:freeze":
        _set_pending(uid, "freeze", {})
        await edit("❄️ Send: <group_id>", cancel_kb())
    elif data == "a:unfreeze":
        _set_pending(uid, "unfreeze", {})
        await edit("🔥 Send: <group_id>", cancel_kb())
    else:
        await edit("Unknown action.", main_menu_kb())


# ---------------------------------------------------------------------------
# app bootstrap
# ---------------------------------------------------------------------------

def build_app():
    app = ApplicationBuilder().token(config.BOT_TOKEN).build()

    # Global gate: runs first
    app.add_handler(MessageHandler(filters.ALL, on_any_update), group=-1)

    # Pending text inputs (admin panel prompts)
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, on_text), group=0)

    for name, fn in [
        ("start", cmd_start),
        ("help", cmd_help),
        ("create_gc", cmd_create_gc),
        ("profile", cmd_profile),
        ("funds", cmd_funds),
        ("wallet", cmd_wallet),
        ("settings", cmd_settings),
        ("notifications", cmd_notifications),
        ("auto1", cmd_auto1),
        ("multisplit", cmd_multisplit),
        ("cut", cmd_cut),
        ("vanity", cmd_vanity),
        ("resetstats", cmd_resetstats),
        ("delete_gc", cmd_delete_gc),
        ("link", cmd_link),
        ("referral", cmd_referral),
        ("syncowner", cmd_syncowner),
        ("admin", cmd_admin),
        ("listusers", cmd_listusers),
        ("listgroups", cmd_listgroups),
        ("editgroup", cmd_editgroup),
        ("setcut", cmd_setcut),
        ("setwallet", cmd_setwallet),
        ("setvanity", cmd_setvanity),
        ("setreferral", cmd_setreferral),
        ("freezegroup", cmd_freezegroup),
        ("unfreezegroup", cmd_unfreezegroup),
        ("groups", cmd_groups),
        ("creategroup", cmd_creategroup),
    ]:
        app.add_handler(CommandHandler(name, fn))

    app.add_handler(CallbackQueryHandler(on_callback))
    app.add_error_handler(_on_error)
    return app


def run_bot():
    if not config.BOT_TOKEN:
        raise SystemExit(
            "BOT_TOKEN is missing. Check that .env exists in the project folder "
            "and that config.py starts with:\n"
            "    from dotenv import load_dotenv\n"
            "    load_dotenv()"
        )
    app = build_app()
    log.info("Bot starting (polling)")
    app.run_polling(drop_pending_updates=True, bootstrap_retries=-1)


if __name__ == "__main__":
    run_bot()