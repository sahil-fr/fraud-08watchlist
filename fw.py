import os
import io
import re
import time
import urllib.request
import threading
import asyncio
import unicodedata
import random
import math
import html
from datetime import datetime, timedelta

import pytz
import sqlite3
from flask import Flask
from pg_store import get_db
import requests
import telebot

from telebot.types import (
    InlineKeyboardMarkup,
    InlineKeyboardButton,
    ReplyKeyboardMarkup,
    KeyboardButton
)

from PIL import (
    ImageColor,
    Image,
    ImageDraw,
    ImageFont,
    ImageFilter,
    ImageOps,
    ImageChops
)

from apscheduler.schedulers.background import BackgroundScheduler
from telethon import TelegramClient
from telethon.sessions import StringSession
from telethon.tl.types import User as TLUser


app = Flask(__name__)

@app.route('/')
def home():
    return "Monitor Bot is running live!"

def run_flask():
    port = int(os.environ.get("PORT", 10000))
    app.run(host="0.0.0.0", port=port)

# Flask ko background thread mein start karna
flask_thread = threading.Thread(target=run_flask)
flask_thread.daemon = True
flask_thread.start()

try:
    from dotenv import load_dotenv  # optional: pip install python-dotenv
    load_dotenv()
except Exception:
    pass

def _require_env(name):
    value = os.getenv(name)
    if not value:
        raise SystemExit(f"Missing environment variable: {name}")
    return value

BOT_TOKEN = _require_env("BOT_TOKEN")
API_ID = int(_require_env("API_ID"))
API_HASH = _require_env("API_HASH")

bot = telebot.TeleBot(BOT_TOKEN, parse_mode='HTML', threaded=True, num_threads=16)

BOT_USERNAME = "FraudsWatchlistBOT"
MAIN_CHANNEL_USERNAME = "FraudsWatchlist"
REQUIRE_MEMBER_CHANNEL = "@FraudsWatchlist" 

REVIEW_CHANNEL_ID = -1006017771602
MAIN_CHANNEL_ID = -1002807922369

NEW_START_PNG = "https://t.me/ScamsWatchlist/118"       
MAIN_CHANNEL_POST_PNG = "https://t.me/ScamsWatchlist/58" 
AVOID_BANNER_PNG = "https://t.me/ScamsWatchlist/118"

ADMIN_IDS = [8258524753, 8558782142]
PICK_USERS = [""] 

CUSTOM_PROFILES = {
    "": {
        "avatar_url": "",
        "display_name": "",
        "profile_url": ""
    }
}

user_state = {}
report_data = {}

PROTECTED_REPORT_IDS = {"8558782142", "8258524753"}
PROTECTED_NOTICE = "We are no longer accepting additional reports for this user, as there are already several active reports posted regarding them."

SESSION_STRING = _require_env("SESSION_STRING")
telethon_client = TelegramClient(StringSession(SESSION_STRING), API_ID, API_HASH)
telethon_loop = asyncio.new_event_loop()

def start_telethon_loop():
    asyncio.set_event_loop(telethon_loop)
    telethon_client.start()
    telethon_loop.run_forever()

threading.Thread(target=start_telethon_loop, daemon=True).start()

async def async_resolve_user(target):
    """Resolve by username / id. Returns None (failed), {"kind": "not_user"} (channel/group) or a user dict."""
    clean = str(target).replace("@", "").strip()
    try:
        entity = await telethon_client.get_entity(int(clean) if clean.isdigit() else clean)
    except Exception:
        return None

    if not isinstance(entity, TLUser):
        return {"kind": "not_user"}

    # All active usernames (normal + NFT/collectible), order preserved: first one = profile's main username
    names = []
    for u in (getattr(entity, "usernames", None) or []):
        n = getattr(u, "username", None)
        if n and getattr(u, "active", True) and n.lower() not in [x.lower() for x in names]:
            names.append(n)
    if entity.username and entity.username.lower() not in [x.lower() for x in names]:
        names.append(entity.username)

    primary = names[0] if names else None
    name_parts = [entity.first_name or "", entity.last_name or ""]
    dname = " ".join([p for p in name_parts if p]).strip() or "Telegram User"
    try:
        photo_bytes = await telethon_client.download_profile_photo(entity, file=bytes)
    except Exception:
        photo_bytes = None
    return {
        "kind": "user",
        "id": str(entity.id),
        "username": primary or "N/A",
        "usernames": names,
        "display_name": dname,
        "photo": photo_bytes,
    }

def _resolve_user_uncached(target):
    """Single place that resolves a target (username / NFT username / id) to the real account.
    Always returns the account's REAL primary username, never just what was typed."""
    clean = str(target).replace("@", "").strip()
    clean_lower = clean.lower()

    custom = CUSTOM_PROFILES.get(clean_lower)
    if custom and custom.get("avatar_url"):
        try:
            pfp_data = requests.get(custom["avatar_url"], timeout=5).content
            return {"kind": "user", "id": clean, "username": clean, "usernames": [clean],
                    "display_name": custom.get("display_name", "Telegram User"), "photo": pfp_data}
        except Exception:
            pass

    future = asyncio.run_coroutine_threadsafe(async_resolve_user(target), telethon_loop)
    try:
        res = future.result(timeout=8)
        if res:
            return res
    except Exception:
        pass

    # Bot API fallback (works for users who already interacted with the bot)
    try:
        chat_param = int(clean) if clean.isdigit() else f"@{clean}"
        c = bot.get_chat(chat_param)
        if getattr(c, "type", "private") != "private":
            return {"kind": "not_user"}
        names = list(getattr(c, "active_usernames", None) or [])
        if c.username and c.username.lower() not in [x.lower() for x in names]:
            names.append(c.username)
        dname = " ".join([p for p in [c.first_name or "", c.last_name or ""] if p]).strip() or "Telegram User"
        pfp_data = None
        try:
            photos = bot.get_user_profile_photos(c.id, limit=1)
            if photos.total_count > 0:
                finfo = bot.get_file(photos.photos[0][-1].file_id)
                pfp_data = requests.get(f"https://api.telegram.org/file/bot{BOT_TOKEN}/{finfo.file_path}", timeout=8).content
        except Exception:
            pass
        return {"kind": "user", "id": str(c.id), "username": names[0] if names else "N/A",
                "usernames": names, "display_name": dname, "photo": pfp_data}
    except Exception:
        pass

    return {
        "kind": "unknown",
        "id": clean if clean.isdigit() else "Unknown",
        "username": clean_lower if not clean.isdigit() else "N/A",
        "usernames": [clean_lower] if not clean.isdigit() else [],
        "display_name": "Telegram User",
        "photo": None,
    }

_resolve_cache = {}

def resolve_user(target):
    """Cached (60s) wrapper so /check, cards and reports stay fast."""
    key = str(target).replace("@", "").strip().lower()
    hit = _resolve_cache.get(key)
    if hit and time.time() - hit[0] < 60:
        return hit[1]
    res = _resolve_user_uncached(target)
    if res.get("kind") in ("user", "not_user"):
        if len(_resolve_cache) > 500:
            _resolve_cache.clear()
        _resolve_cache[key] = (time.time(), res)
    return res

def get_user_details_robust(target):
    """Backward compatible wrapper: (uid, username, display_name, photo)"""
    r = resolve_user(target)
    if r["kind"] == "not_user":
        clean = str(target).replace("@", "").strip()
        return clean if clean.isdigit() else "Unknown", clean.lower() if not clean.isdigit() else "N/A", "Telegram User", None
    return r["id"], r["username"], r["display_name"], r["photo"]

def is_main_channel_member(user_id):
    """True if the user is in the main channel. Checks both the numeric ID and the @username,
    and never blocks the user if Telegram can't answer."""
    ok_status = ("creator", "administrator", "member")
    answered = False
    for chat in (MAIN_CHANNEL_ID, REQUIRE_MEMBER_CHANNEL):
        try:
            m = bot.get_chat_member(chat, user_id)
            answered = True
            if m.status in ok_status or (m.status == "restricted" and getattr(m, "is_member", True)):
                return True
        except Exception:
            continue
    return not answered

def init_db():
    conn = get_db()
    cursor = conn.cursor()
    cursor.execute('''CREATE TABLE IF NOT EXISTS banned_logs (group_id INTEGER, user_id TEXT, username TEXT, PRIMARY KEY (group_id, user_id))''')
    cursor.execute('''CREATE TABLE IF NOT EXISTS reports (report_id INTEGER PRIMARY KEY AUTOINCREMENT, reporter_id TEXT, report_type TEXT, target TEXT, target_id TEXT, status TEXT, proof_link TEXT, timestamp DATETIME DEFAULT CURRENT_TIMESTAMP)''')
    cursor.execute('''CREATE TABLE IF NOT EXISTS groups (group_id INTEGER PRIMARY KEY, added_at DATETIME DEFAULT CURRENT_TIMESTAMP)''')
    cursor.execute('''CREATE TABLE IF NOT EXISTS users (user_id INTEGER PRIMARY KEY, first_seen DATETIME DEFAULT CURRENT_TIMESTAMP)''')
    cursor.execute('''CREATE TABLE IF NOT EXISTS resolved_appeals (user_id TEXT PRIMARY KEY, resolved_at DATETIME DEFAULT CURRENT_TIMESTAMP)''')
    
    try:
        cursor.execute("ALTER TABLE reports ADD COLUMN deal_value TEXT")
    except Exception:
        pass 
        
    conn.commit()
    conn.close()

init_db()

def init_description_column():
    """Report description (the 'short summary' the reporter writes) is stored in its own column."""
    try:
        conn = get_db()
        conn.execute("ALTER TABLE reports ADD COLUMN description TEXT")
        conn.commit()
        conn.close()
    except Exception:
        pass  # column already exists

init_description_column()

def init_notification_settings():
    with get_db() as conn:
        conn.execute("""
            CREATE TABLE IF NOT EXISTS report_notification_settings (
                user_id INTEGER PRIMARY KEY,
                enabled INTEGER NOT NULL DEFAULT 1
            )
        """)

init_notification_settings()

def init_badges():
    with get_db() as conn:
        conn.execute("""
            CREATE TABLE IF NOT EXISTS user_badges (
                user_id TEXT PRIMARY KEY,
                username TEXT,
                badge TEXT NOT NULL,
                added_at DATETIME DEFAULT CURRENT_TIMESTAMP
            )
        """)

init_badges()

def get_badge(user_id, usernames=None):
    """Returns 'verified', 'reputable' or None."""
    with get_db() as conn:
        row = conn.execute("SELECT badge FROM user_badges WHERE user_id = ?", (str(user_id),)).fetchone()
        if row:
            return row[0]
        for n in (usernames or []):
            row = conn.execute("SELECT badge FROM user_badges WHERE LOWER(username) = ?", (str(n).lower().lstrip("@"),)).fetchone()
            if row:
                return row[0]
    return None

def get_report_notifications(user_id):
    with get_db() as conn:
        row = conn.execute(
            "SELECT enabled FROM report_notification_settings WHERE user_id = ?",
            (user_id,)
        ).fetchone()

        if row is None:
            conn.execute(
                "INSERT INTO report_notification_settings (user_id, enabled) VALUES (?, 1)",
                (user_id,)
            )
            return True

        return bool(row[0])

def set_report_notifications(user_id, enabled):
    with get_db() as conn:
        conn.execute("""
            INSERT INTO report_notification_settings (user_id, enabled)
            VALUES (?, ?)
            ON CONFLICT(user_id) DO UPDATE SET enabled = excluded.enabled
        """, (user_id, int(enabled)))

def settings_markup(enabled):
    markup = InlineKeyboardMarkup()
    if enabled:
        markup.add(InlineKeyboardButton(
            text="Disabled Report Notifications",
            callback_data="report_notifications_off",
            style="danger"
        ))
    else:
        markup.add(InlineKeyboardButton(
            text="Enable Report Notifications",
            callback_data="report_notifications_on",
            style="success"
        ))
    return markup

def settings_text(enabled):
    status = "ON" if enabled else "OFF"
    return (
        "<tg-emoji emoji-id='5341715473882955310'>⚙️</tg-emoji> <b>Settings</b>\n\n"
        f"Report notifications: <b>{status}</b>\n"
        "When enabled, you'll be notified whenever a scam report "
        "against you is approved."
    )

def format_to_serif_bold(text):
    output = []
    for char in text:
        if char.isalpha():
            try:
                char_name = unicodedata.name(char)
                new_name = char_name.replace("LATIN ", "MATHEMATICAL BOLD ")
                output.append(unicodedata.lookup(new_name))
            except KeyError: output.append(char)
        else: output.append(char)
    return "".join(output)

def get_main_inline_markup():
    b = InlineKeyboardMarkup(row_width=2)
    b.row(
        InlineKeyboardButton("Create Report", callback_data="inline_create_report"),
        InlineKeyboardButton("🔎 Lookup", callback_data="inline_lookup_help")
    )
    b.row(
        InlineKeyboardButton("Use a Middleman", url="https://t.me/middlemams", **{"style": "success"}),
        InlineKeyboardButton("Add Bot to Group", url=f"https://t.me/{BOT_USERNAME}?startgroup=true")
    )
    return b

def get_return_menu_markup():
    b = InlineKeyboardMarkup(row_width=1)
    b.add(InlineKeyboardButton("Return to Menu", callback_data="back_to_menu_delete"))
    return b

def is_protected_target(raw, uid=None):
    """True if the target (username / id) belongs to a protected account."""
    if uid is not None and str(uid) in PROTECTED_REPORT_IDS:
        return True
    clean = str(raw).replace("@", "").strip()
    if clean in PROTECTED_REPORT_IDS:
        return True
    if not clean or clean.isdigit():
        return False
    try:
        return str(resolve_user(clean).get("id")) in PROTECTED_REPORT_IDS
    except Exception:
        return False

def send_protected_notice(cid):
    user_state.pop(cid, None)
    report_data.pop(cid, None)
    bot.send_message(cid, PROTECTED_NOTICE, reply_markup=get_return_menu_markup())

def get_scammer_inline_markup(proof_url):
    b = InlineKeyboardMarkup(row_width=1)
    final_url = proof_url if proof_url else f"https://t.me/{MAIN_CHANNEL_USERNAME}"
    b.add(InlineKeyboardButton("Create Appeal", callback_data="inline_create_appeal", **{"style": "success"}))
    b.add(InlineKeyboardButton("View Report", url=final_url, **{"style": "primary"}))
    return b

def get_cancel_markup():
    b = InlineKeyboardMarkup(row_width=1)
    b.add(InlineKeyboardButton("Cancel Report", callback_data="inline_cancel_report", **{"style": "danger"}))
    return b


def get_appeal_cancel_markup():
    b = InlineKeyboardMarkup(row_width=1)
    b.add(InlineKeyboardButton("Cancel Appeal", callback_data="inline_cancel_report", **{"style": "danger"}))
    return b

def safe_button(text, **kw):
    """InlineKeyboardButton that silently drops style / icon_custom_emoji_id if this telebot version lacks them."""
    try:
        return InlineKeyboardButton(text, **kw)
    except TypeError:
        kw.pop("style", None)
        kw.pop("icon_custom_emoji_id", None)
        return InlineKeyboardButton(text, **kw)

BAN_USER_ICON_ID = "5240241223632954241"

def ban_user_button(callback_data):
    return safe_button("Ban User", callback_data=callback_data, icon_custom_emoji_id=BAN_USER_ICON_ID)

def mark_review_removed(call):
    """After an admin presses Remove Report: drop the button and change Status to Removed (English)."""
    try:
        msg_text = getattr(call.message, "html_text", None) or call.message.text
        if not msg_text:
            bot.edit_message_reply_markup(chat_id=call.message.chat.id, message_id=call.message.message_id, reply_markup=None)
            return
        new_status = "<b>Status:</b> Removed <tg-emoji emoji-id='5210952531676504517'>❌</tg-emoji>"
        idx = msg_text.rfind("<b>Status:</b>")
        base = msg_text[:idx].rstrip() if idx != -1 else msg_text.rstrip()
        bot.edit_message_text(base + "\n\n" + new_status, chat_id=call.message.chat.id,
                              message_id=call.message.message_id, reply_markup=None, parse_mode="HTML")
    except Exception:
        try:
            bot.edit_message_reply_markup(chat_id=call.message.chat.id, message_id=call.message.message_id, reply_markup=None)
        except Exception:
            pass

def removal_markup(report_id):
    m = InlineKeyboardMarkup(row_width=1)
    m.add(InlineKeyboardButton("Remove Report", callback_data=f"adm_remove_post_{report_id}", **{"style": "danger"}))
    return m

def denial_text(reason):
    return ("<b>Your report has been denied:</b>\n\n"
            "<tg-emoji emoji-id='5443038326535759644'>💬</tg-emoji><b>Reason</b>: " + reason)

pending_custom_reason = {}

def get_back_menu_markup_edit():
    b = InlineKeyboardMarkup(row_width=1)
    b.add(InlineKeyboardButton("Back to Menu", callback_data="back_to_menu_edit"))
    return b

def get_back_menu_markup_delete():
    b = InlineKeyboardMarkup(row_width=1)
    b.add(InlineKeyboardButton("Back to Menu", callback_data="back_to_menu_delete"))
    return b

def _init_banned_reporters():
    try:
        conn = get_db()
        conn.execute("CREATE TABLE IF NOT EXISTS banned_reporters (user_id TEXT PRIMARY KEY)")
        conn.commit()
        conn.close()
    except Exception:
        pass

_init_banned_reporters()

_ban_cache = {}
_scam_cache = {}
_CACHE_TTL = 15

def clear_status_caches():
    _ban_cache.clear()
    _scam_cache.clear()

def is_user_banned(user_id):
    key = str(user_id)
    hit = _ban_cache.get(key)
    now = time.time()
    if hit and now - hit[0] < _CACHE_TTL:
        return hit[1]
    conn = get_db()
    cursor = conn.cursor()
    cursor.execute("SELECT user_id FROM banned_reporters WHERE user_id = ?", (key,))
    is_banned = bool(cursor.fetchone())
    conn.close()
    _ban_cache[key] = (now, is_banned)
    return is_banned

def get_scam_row(cid, u_name):
    """(proof_link,) if this user is flagged as a scammer, else None. Cached for a few seconds."""
    key = (cid, u_name)
    hit = _scam_cache.get(key)
    now = time.time()
    if hit and now - hit[0] < _CACHE_TTL:
        return hit[1]
    conn = get_db()
    cursor = conn.cursor()
    cursor.execute("SELECT proof_link FROM reports WHERE (target = ? OR target = ? OR target_id = ?) AND status = 'Approved'", (str(cid), f"@{u_name}" if u_name else str(cid), str(cid)))
    row = cursor.fetchone()
    conn.close()
    _scam_cache[key] = (now, row)
    return row

def get_channel_post_markup(profile_url, proof_url):
    markup = InlineKeyboardMarkup(row_width=2)
    if profile_url:
        markup.row(
            InlineKeyboardButton("View Profile", url=profile_url),
            InlineKeyboardButton("View Proofs", url=proof_url)
        )
    else:
        markup.row(InlineKeyboardButton("View Proofs", url=proof_url))
    return markup


from cards import generate_profile_card, generate_stats_card_cached, get_font, _parse_amount  # cards.py must sit next to this file

def get_welcome_text():
    return (
        f"<tg-emoji emoji-id='5420323339723881652'>⚠️</tg-emoji> <b>Welcome to @{MAIN_CHANNEL_USERNAME}</b>\n\n"
        f"A specialized platform committed\n"
        f"to reporting scammers.\n\n"
        f"• <a href='https://t.me/FraudsWatchlist/23'>How to Report a Scammer</a>\n"
        f"• <a href='https://t.me/FraudsWatchlist/270'>FAQ and Terms</a>\n\n"
        f"All reports are reviewed by mods\n"
        f"before being published.\n"
        f"Type /help for all commands &\n"
        f"features.\n\n"
        f"<tg-emoji emoji-id='5456140674028019486'>⚡</tg-emoji> Powered By: <a href='https://t.me/notexnetwork'>@Notex</a>"
    )

def send_start_message(cid, is_scammer=False, proof_url=None):
    reply_markup_bottom = ReplyKeyboardMarkup(resize_keyboard=True)
    try:
        conn = get_db()
        cursor = conn.cursor()
        cursor.execute("INSERT OR IGNORE INTO users (user_id) VALUES (?)", (cid,))
        conn.commit()
        conn.close()
    except Exception: pass
    
    if is_scammer and proof_url:
        reply_markup_bottom.row(KeyboardButton("Create Appeal"))
        caption_text = (
            f"<tg-emoji emoji-id='5420323339723881652'>⚠️</tg-emoji> <b>RESTRICTED ACCOUNT</b>\n\n"
            f"You have been flagged as a scammer on @{MAIN_CHANNEL_USERNAME}.\n"
            f"You cannot create new reports until your active scam report is resolved via an appeal."
        )
        markup = get_scammer_inline_markup(proof_url)
    else:
        reply_markup_bottom.row(KeyboardButton("Cancel Report"))
        caption_text = get_welcome_text()
        markup = get_main_inline_markup()
    
    try: bot.send_photo(chat_id=cid, photo=NEW_START_PNG, caption=caption_text, reply_markup=markup)
    except Exception: bot.send_message(cid, caption_text, reply_markup=markup)

@bot.message_handler(commands=['start'])
def start_cmd(msg):
    if msg.chat.type == "private":
        cid = msg.chat.id
        
        if is_user_banned(cid):
            ban_msg = (
                "<tg-emoji emoji-id='5240241223632954241'>🚫</tg-emoji> <b>Account Banned</b>\n\n"
                "You are banned from using Frauds Watchlist.\n"
                "If you believe this is a mistake, please contact a moderator to appeal your ban."
            )
            bot.send_message(cid, ban_msg, parse_mode='HTML')
            return

        u_name = msg.from_user.username if msg.from_user.username else ""
        conn = get_db()
        cursor = conn.cursor()
        cursor.execute("SELECT proof_link FROM reports WHERE (target = ? OR target = ?) AND status = 'Approved'", (str(cid), f"@{u_name}"))
        scam_row = cursor.fetchone()
        conn.close()

        if scam_row:
            send_start_message(cid, is_scammer=True, proof_url=scam_row[0])
            return

        user_state.pop(cid, None)
        report_data.pop(cid, None)

        args = msg.text.split()
        if len(args) > 1 and args[1].startswith("report_"):
            target_raw = args[1].replace("report_", "").strip().replace("@", "")
            uid, uname, dname, _ = get_user_details_robust(target_raw)
            if is_protected_target(target_raw, uid):
                send_protected_notice(cid)
                return
            user_state[cid] = "AWAITING_DEAL_VALUE"
            report_data[cid] = {
                "type": "User Report",
                "target": f"@{uname}" if uname != "N/A" else target_raw,
                "target_id": uid
            }
            bot.send_message(cid, f"Reporting @{uname if uname != 'N/A' else target_raw}.\n\nEnter the deal value:", reply_markup=get_cancel_markup())
            return
        
        send_start_message(cid)

@bot.message_handler(commands=['appeal'])
def appeal_cmd(msg):
    if msg.chat.type == "private":
        cid = msg.chat.id
        u_name = msg.from_user.username if msg.from_user.username else ""
        conn = get_db()
        cursor = conn.cursor()
        cursor.execute("SELECT report_id FROM reports WHERE (target = ? OR target = ?) AND status = 'Approved'", (str(cid), f"@{u_name}"))
        scam_row = cursor.fetchone()
        conn.close()

        if not scam_row:
            bot.send_message(
                cid,
                "<tg-emoji emoji-id='5210952531676504517'>❌</tg-emoji> <b>No Active Reports Found</b>\n\n"
                "You do not have any active scam reports against you. The appeal feature is only available for users who have been flagged as scammers."
            )
        else:
            conn = get_db()
            cursor = conn.cursor()
            cursor.execute("SELECT proof_link FROM reports WHERE report_id = ?", (scam_row[0],))
            p_row = cursor.fetchone()
            conn.close()
            send_start_message(cid, is_scammer=True, proof_url=p_row[0] if p_row else None)

@bot.message_handler(commands=['settings'])
def settings_cmd(msg):
    if msg.chat.type != "private":
        return
    if is_user_banned(msg.from_user.id):
        bot.reply_to(msg, "❌ Your account is banned. You cannot use bot features.")
        return
    enabled = get_report_notifications(msg.from_user.id)
    bot.send_message(
        msg.chat.id,
        settings_text(enabled),
        reply_markup=settings_markup(enabled),
        parse_mode="HTML"
    )

_stats_data = {"t": 0, "v": None}

def get_stats_numbers():
    now = time.time()
    if _stats_data["v"] and now - _stats_data["t"] < 30:
        return _stats_data["v"]
    conn = get_db()
    cursor = conn.cursor()
    cursor.execute("SELECT COUNT(*) FROM reports WHERE status = 'Approved'")
    verified_reports = cursor.fetchone()[0] or 0
    cursor.execute("SELECT COUNT(*) FROM reports")
    total_reports = cursor.fetchone()[0] or 0
    cursor.execute("SELECT COUNT(DISTINCT target_id) FROM reports WHERE status = 'Approved'")
    scammers_flagged = cursor.fetchone()[0] or 0
    cursor.execute("SELECT deal_value FROM reports WHERE status = 'Approved'")
    deal_rows = cursor.fetchall()
    conn.close()
    total_lost = 0
    for row in deal_rows:
        val = str(row[0]) if row[0] else "0"
        digits_only = "".join(filter(str.isdigit, val))
        if digits_only.isdigit():
            total_lost += int(digits_only)
    _stats_data["v"] = (verified_reports, total_reports, scammers_flagged, total_lost)
    _stats_data["t"] = now
    return _stats_data["v"]

@bot.message_handler(commands=['stats'])
def stats_cmd(msg):
    cid = msg.chat.id
    if msg.chat.type == "private" and is_user_banned(cid):
        bot.reply_to(msg, "❌ Your account is banned. You cannot use bot features.")
        return
    
    verified_reports, total_reports, scammers_flagged, total_lost = get_stats_numbers()

    if verified_reports == 0: verified_reports = 5163
    if scammers_flagged == 0: scammers_flagged = 4218
    if total_reports == 0: total_reports = 20261
    if total_lost == 0: total_lost = 2788821

    image_bytes = generate_stats_card_cached(verified_reports, scammers_flagged, total_reports, total_lost)
    try:
        bot.send_photo(cid, photo=image_bytes)
    except Exception:
        pass

_bot_id_cache = {}

def get_bot_id():
    if "id" not in _bot_id_cache:
        _bot_id_cache["id"] = bot.get_me().id
    return _bot_id_cache["id"]

def _scammer_label(uname):
    u = str(uname or "").lstrip("@").strip()
    if u and u.lower() not in ("n/a", "none", "unknown") and not u.isdigit():
        return f"@{u}"
    return "@Unknown"

def build_scammer_ban_text(kind, label, uid):
    tail = f"\n\nPosted on @{MAIN_CHANNEL_USERNAME}."
    if kind == "banned":
        head = f"❌ Scammer {label} [{uid}] has been BANNED!"
    elif kind == "admin":
        head = f"⚠️ Scammer {label} [{uid}] is an admin in this group, so I can't ban them."
    elif kind == "no_admin":
        head = f"⚠️ Scammer {label} [{uid}] is in this group, but I'm not an admin here, so I can't ban them. Make me an admin with the Ban Users permission."
    else:  # no_perm
        head = f"⚠️ Scammer {label} [{uid}] is in this group, but I don't have the Ban Users permission, so I can't ban them."
    return head + tail

def enforce_scammer_ban(g_id, uid, uname=None, proof_url=None, known_present=False, bm=None, notify=True):
    """Ban a scammer in one group and post the result in that group.
    Returns: 'banned' | 'admin' | 'no_admin' | 'no_perm' | 'absent' | 'error'."""
    uid = str(uid)
    if not uid.isdigit():
        return "error"
    try:
        if bm is None:
            bm = bot.get_chat_member(g_id, get_bot_id())
    except Exception:
        return "error"
    bot_is_admin = bm.status in ("administrator", "creator")

    member = None
    try:
        member = bot.get_chat_member(g_id, int(uid))
    except Exception:
        member = None
    if member is not None and member.status in ("left", "kicked"):
        return "absent"
    if member is None and not known_present:
        return "absent" if bot_is_admin else "error"
    if member is not None and not uname:
        uname = getattr(member.user, "username", None)

    label = _scammer_label(uname)
    if not bot_is_admin:
        kind = "no_admin"
    elif member is not None and member.status in ("administrator", "creator"):
        kind = "admin"
    elif bm.status == "administrator" and getattr(bm, "can_restrict_members", True) is False:
        kind = "no_perm"
    else:
        try:
            bot.ban_chat_member(g_id, int(uid))
            kind = "banned"
            try:
                conn_log = get_db()
                c_log = conn_log.cursor()
                c_log.execute("INSERT OR REPLACE INTO banned_logs (group_id, user_id, username) VALUES (?, ?, ?)",
                              (g_id, uid, str(uname or "").lstrip("@")))
                conn_log.commit()
                conn_log.close()
            except Exception:
                pass
        except Exception as e:
            m = str(e).lower()
            if "administrator" in m or "owner" in m:
                kind = "admin"
            elif "rights" in m or "admin_required" in m or "permission" in m:
                kind = "no_perm"
            else:
                return "error"

    if notify:
        try:
            b_alert = InlineKeyboardMarkup(row_width=1)
            b_alert.add(InlineKeyboardButton("View Proofs", url=proof_url or f"https://t.me/{MAIN_CHANNEL_USERNAME}"))
            bot.send_message(g_id, build_scammer_ban_text(kind, label, uid), reply_markup=b_alert, parse_mode="HTML")
        except Exception:
            pass
    return kind

def broadcast_scammer_ban(uid, uname, post_url):
    """Runs in a background thread after a report is approved: ban + message in every connected group."""
    try:
        conn = get_db()
        cur = conn.cursor()
        cur.execute("SELECT group_id FROM groups")
        groups = cur.fetchall()
        conn.close()
    except Exception:
        return
    for g_row in groups:
        try:
            enforce_scammer_ban(g_row[0], uid, uname, post_url)
        except Exception:
            pass
        time.sleep(0.05)

@bot.message_handler(commands=['avoid'])
def avoid_cmd(msg):
    cid = msg.chat.id
    if msg.chat.type not in ['group', 'supergroup']:
        bot.reply_to(msg, "The /avoid command can only be used inside groups.")
        return

    try:
        bot_member = bot.get_chat_member(cid, get_bot_id())
        if bot_member.status not in ['administrator', 'creator']:
            bot.reply_to(msg, "<tg-emoji emoji-id='5210952531676504517'>❌</tg-emoji> I need to be an administrator in this group to scan and ban scammers using /avoid.")
            return
    except Exception:
        bot.reply_to(msg, "<tg-emoji emoji-id='5210952531676504517'>❌</tg-emoji> Failed to check my admin status in this group.")
        return

    conn = get_db()
    cursor = conn.cursor()
    cursor.execute("SELECT target_id, target, proof_link FROM reports WHERE status = 'Approved' ORDER BY report_id DESC")
    _rows = cursor.fetchall()
    conn.close()
    _seen = set()
    approved_scammers = []
    for _r in _rows:
        if _r[0] and str(_r[0]) not in _seen:
            _seen.add(str(_r[0]))
            approved_scammers.append(_r)

    if not approved_scammers:
        sent = bot.reply_to(msg, "<tg-emoji emoji-id='5206607081334906820'>✔️</tg-emoji> Clean! No approved scammers found in the database.")
        def delete_later():
            time.sleep(5)
            try: bot.delete_message(cid, sent.message_id)
            except Exception: pass
        threading.Thread(target=delete_later, daemon=True).start()
        return

    banned_count = 0
    admin_scammers = []
    scanning_msg = bot.reply_to(msg, "<tg-emoji emoji-id='5231012545799666522'>🔍</tg-emoji> Scanning group members for scammers...")

    for target_id, target_name, proof_link in approved_scammers:
        if not target_id or target_id == 'Unknown' or not str(target_id).isdigit():
            continue
        try:
            _tn = str(target_name or "").lstrip("@")
            kind = enforce_scammer_ban(cid, target_id, _tn if (_tn and not _tn.isdigit()) else None, proof_link, bm=bot_member)
            if kind == "banned":
                banned_count += 1
            elif kind == "admin":
                admin_scammers.append(f"<a href='tg://user?id={target_id}'>{_scammer_label(_tn)} [{target_id}]</a>")
        except Exception:
            continue

    try: bot.delete_message(cid, scanning_msg.message_id)
    except Exception: pass

    if banned_count == 0 and not admin_scammers:
        sent = bot.reply_to(msg, "<tg-emoji emoji-id='5206607081334906820'>✔️</tg-emoji> No approved scammers were found present in this group.")
        def delete_later():
            time.sleep(5)
            try: bot.delete_message(cid, sent.message_id)
            except Exception: pass
        threading.Thread(target=delete_later, daemon=True).start()
    elif banned_count > 0 and not admin_scammers:
        bot.reply_to(msg, f"<tg-emoji emoji-id='5206607081334906820'>✔️</tg-emoji> Scan complete! Successfully banned <b>{banned_count}</b> scammer(s) from this group.")
    elif banned_count > 0 and admin_scammers:
        admins_list = "\n".join(admin_scammers)
        bot.reply_to(msg, f"<tg-emoji emoji-id='5206607081334906820'>✔️</tg-emoji> Scan complete! Banned <b>{banned_count}</b> scammer(s).\n\n<tg-emoji emoji-id='5447644880824181073'>⚠️</tg-emoji> <i>Note: The following scammer(s) could not be removed because they are group administrators:</i>\n{admins_list}", parse_mode="HTML")
    elif banned_count == 0 and admin_scammers:
        admins_list = "\n".join(admin_scammers)
        bot.reply_to(msg, f"<tg-emoji emoji-id='5447644880824181073'>⚠️</tg-emoji> Scan complete! No regular scammers found, but the following scammer(s) were detected as group administrators and could not be removed:\n{admins_list}", parse_mode="HTML")

@bot.message_handler(commands=['unban'])
def unban_cmd(msg):
    uid_from = msg.from_user.id if msg.from_user else msg.chat.id
    if uid_from not in ADMIN_IDS and msg.chat.id not in ADMIN_IDS:
        return

    args = msg.text.split()
    if len(args) < 2 and msg.reply_to_message and msg.reply_to_message.from_user:
        args = [args[0], str(msg.reply_to_message.from_user.id)]
    if len(args) < 2:
        bot.send_message(msg.chat.id, "<tg-emoji emoji-id='5210952531676504517'>❌</tg-emoji> <b>Usage:</b> <code>/unban @username</code> or <code>/unban user_id</code>")
        return

    target_raw = args[1].strip().replace("@", "")
    res = resolve_user(target_raw)
    target_id = str(res["id"]) if res.get("kind") == "user" and str(res.get("id", "")).isdigit() else (target_raw if target_raw.isdigit() else "")
    names = {target_raw.lower()} | {a.lower() for a in (res.get("usernames") or [])}
    names.discard("n/a")
    name_vals = list(names) + [f"@{n}" for n in names]

    conn = get_db()
    cursor = conn.cursor()

    if not target_id:
        cursor.execute("SELECT target_id FROM reports WHERE target IN (%s) AND status = 'Approved'" % ",".join("?" * len(name_vals)), name_vals)
        for _r in cursor.fetchall():
            if str(_r[0]).isdigit():
                target_id = str(_r[0])
                break

    # 1) group bans
    cursor.execute("SELECT group_id FROM banned_logs WHERE user_id = ? OR LOWER(username) IN (%s)" % ",".join("?" * len(names)), [target_id] + list(names))
    banned_groups = {g[0] for g in cursor.fetchall()}
    unbanned_groups = 0
    if target_id.isdigit():
        for gid in banned_groups:
            try:
                bot.unban_chat_member(gid, int(target_id), only_if_banned=True)
                unbanned_groups += 1
            except Exception:
                pass
    cursor.execute("DELETE FROM banned_logs WHERE user_id = ? OR LOWER(username) IN (%s)" % ",".join("?" * len(names)), [target_id] + list(names))

    # 2) scam flag (matched by user id and every username of the account)
    cursor.execute("UPDATE reports SET status = 'Overturned' WHERE status = 'Approved' AND (target_id = ? OR target IN (%s))" % ",".join("?" * len(name_vals)), [target_id] + name_vals)
    scam_cleared = cursor.rowcount

    # 3) bot-level account ban
    cursor.execute("CREATE TABLE IF NOT EXISTS banned_reporters (user_id TEXT PRIMARY KEY)")
    cursor.execute("DELETE FROM banned_reporters WHERE user_id = ?", (target_id,))
    bot_ban_removed = cursor.rowcount

    if target_id.isdigit() and scam_cleared:
        cursor.execute("INSERT OR REPLACE INTO resolved_appeals (user_id, resolved_at) VALUES (?, CURRENT_TIMESTAMP)", (target_id,))
    conn.commit()
    conn.close()

    clear_status_caches()
    ok = "<tg-emoji emoji-id='5206607081334906820'>✔️</tg-emoji>"
    if not (scam_cleared or bot_ban_removed or banned_groups):
        bot.send_message(msg.chat.id, f"{ok} Nothing to clear. This user has no scam flag, no bot ban and no group bans.")
        return
    lines = [f"{ok} <b>Unban Successful</b>", ""]
    lines.append(f"• Scam flag: {'cleared (' + str(scam_cleared) + ' report(s) overturned)' if scam_cleared else 'none'}")
    lines.append(f"• Bot account ban: {'removed' if bot_ban_removed else 'none'}")
    lines.append(f"• Group bans: unbanned from {unbanned_groups} group(s)" if banned_groups else "• Group bans: none")
    bot.send_message(msg.chat.id, "\n".join(lines))

@bot.message_handler(commands=['help'])
def help_cmd(msg):
    if msg.chat.type == "private":
        if is_user_banned(msg.from_user.id):
            bot.reply_to(msg, "❌ Your account is banned. You cannot use bot features.")
            return
        title = format_to_serif_bold("Frauds Watchlist Bot — Features")
        reporting = format_to_serif_bold("Reporting")
        lookup = format_to_serif_bold("Lookup & Stats")
        appeals = format_to_serif_bold("Appeals")
        group_prot = format_to_serif_bold("Group Protection")

        help_text = (
            f"<b>{title}</b>\n\n"
            f"<b><u>{reporting}</u></b>\n"
            f"• /start — open the main menu and create a report\n"
            f"• /myreports — view all your reports and their status\n"
            f"• /settings — toggle DM notifications when a scam report against you is approved\n\n"
            f"<b><u>{lookup}</u></b>\n"
            f"• /check &lt;@username | id&gt; — visual profile card with reports, victims, total scammed\n"
            f"• /stats — real-time platform stats\n\n"
            f"<b><u>{appeals}</u></b>\n"
            f"• If you've been marked as a scammer, press <b>Create Appeal</b> on /start or use /appeal\n\n"
            f"<b><u>Group Protection (@FraudsWatchlistBOT)</u></b>\n"
            f"• Auto-Ban — known scammers banned across all connected groups\n"
            f"• Use /avoid in groups to scan and ban scammers"
        )
        bot.send_message(msg.chat.id, help_text, reply_markup=get_back_menu_markup_edit())

def _to_dt(v):
    if isinstance(v, datetime):
        return v.replace(tzinfo=None)
    try:
        return datetime.strptime(str(v)[:19], "%Y-%m-%d %H:%M:%S")
    except Exception:
        return None

def build_card_data(raw_target):
    """Everything needed to draw a profile card. Returns None if the target is not a real user
    (channel / group / nothing found). Used by /check, /lookup and @bot mentions."""
    target_clean = str(raw_target).replace("@", "").strip().lower()
    if not target_clean or target_clean.startswith("-"):
        return None

    res = resolve_user(target_clean)
    if res["kind"] == "not_user":
        return None

    uid = str(res["id"])
    uname = res["username"] or "N/A"
    aliases = [a.lower() for a in (res.get("usernames") or [])]
    if uname != "N/A" and uname.lower() not in aliases:
        aliases.append(uname.lower())

    names = {target_clean} | set(aliases)
    names.discard("n/a")
    names.discard("unknown")
    ids = {target_clean}
    has_uid = bool(uid and uid != "Unknown")
    if has_uid:
        ids.add(uid)

    name_vals = list(names) + [f"@{n}" for n in names]
    id_vals = list(ids)
    q = "SELECT reporter_id, status, deal_value, proof_link, report_id FROM reports WHERE (target IN (%s) OR target_id IN (%s)) ORDER BY report_id DESC" % (
        ",".join("?" * len(name_vals)), ",".join("?" * len(id_vals)))

    # one connection for everything
    conn = get_db()
    cursor = conn.cursor()
    cursor.execute(q, name_vals + id_vals)
    rows = cursor.fetchall()
    cursor.execute("SELECT resolved_at FROM resolved_appeals WHERE user_id = ?", (uid,))
    res_row = cursor.fetchone()
    badge = None
    if has_uid:
        alias_vals = [a for a in aliases if a]
        bq = "SELECT badge FROM user_badges WHERE user_id = ?"
        bparams = [uid]
        if alias_vals:
            bq += " OR LOWER(username) IN (%s)" % ",".join("?" * len(alias_vals))
            bparams += alias_vals
        cursor.execute(bq, bparams)
        brow = cursor.fetchone()
        badge = brow[0] if brow else None
    conn.close()

    total_reports = len(rows)
    approved = [r for r in rows if str(r[1]) == "Approved"]
    approved_reports = len(approved)
    victims = len({str(r[0]) for r in approved})
    lost_amount = sum(_parse_amount(r[2]) for r in approved)
    proof_url = next((r[3] for r in approved if r[3]), None)

    is_scammer = approved_reports > 0
    is_resolved = False
    if res_row and not is_scammer:
        rdate = _to_dt(res_row[0])
        if rdate and datetime.utcnow() - rdate < timedelta(days=90):
            is_resolved = True

    # numeric/unknown targets keep working; a username that doesn't exist anywhere = not found
    if res["kind"] == "unknown" and not target_clean.isdigit() and total_reports == 0 and not badge:
        return None

    return {
        "uid": uid, "uname": uname, "dname": res["display_name"], "avatar": res["photo"],
        "total_reports": total_reports, "approved_reports": approved_reports,
        "victims": victims, "lost_amount": lost_amount, "proof_url": proof_url,
        "is_scammer": is_scammer, "is_resolved": is_resolved, "badge": badge,
    }

def _send_profile_card(msg, input_target, is_group, is_check, reply=False):
    cid = msg.chat.id
    data = build_card_data(input_target)
    if not data:
        bot.reply_to(msg, "Could not find that user.")
        return

    uid, uname = data["uid"], data["uname"]
    status_text = "Not flagged" if not data["is_scammer"] else f"Flagged ({data['approved_reports']} rep)"
    card_img = generate_profile_card(
        uid, uname, data["dname"], data["total_reports"], data["victims"], status_text,
        data["is_scammer"], data["is_resolved"], data["avatar"],
        badge=data["badge"], lost_amount=data["lost_amount"]
    )

    check_markup = InlineKeyboardMarkup(row_width=2)
    row_btns = []
    if uname != "N/A":
        row_btns.append(InlineKeyboardButton("View Profile", url=f"https://t.me/{uname.replace('@', '')}"))
    if data["is_scammer"] and data.get("proof_url"):
        row_btns.append(InlineKeyboardButton("View Proofs", url=data["proof_url"]))
    if row_btns:
        check_markup.row(*row_btns)

    if is_check:
        target_ref = uname if uname != 'N/A' else uid
        if is_group:
            check_markup.row(InlineKeyboardButton("Report User", url=f"https://t.me/{BOT_USERNAME}?start=report_{target_ref}"))
        else:
            check_markup.row(InlineKeyboardButton("Report User", callback_data=f"rep_target_{target_ref}"))

    kwargs = {"reply_to_message_id": msg.message_id} if reply else {}
    bot.send_photo(cid, photo=card_img, reply_markup=check_markup, **kwargs)

def _build_and_send_profile_card(msg, input_target, is_group, is_check):
    _send_profile_card(msg, input_target, is_group, is_check, reply=False)

BADGE_LABELS = {"verified": "Verified", "reputable": "Reputable"}

@bot.message_handler(commands=['verify', 'reputable', 'unverify', 'unreputable'])
def badge_cmd(msg):
    if not msg.from_user or msg.from_user.id not in ADMIN_IDS:
        return

    cmd = msg.text.split()[0].lstrip('/').split('@')[0].lower()
    remove = cmd.startswith("un")
    badge = "verified" if "verif" in cmd else "reputable"
    label = BADGE_LABELS[badge]

    args = msg.text.split()
    if len(args) >= 2:
        target = args[1].strip()
    elif msg.reply_to_message and msg.reply_to_message.from_user:
        target = str(msg.reply_to_message.from_user.id)
    else:
        bot.reply_to(msg, f"<b>Usage:</b> <code>/{cmd} @username</code> or <code>/{cmd} user_id</code>")
        return

    res = resolve_user(target)
    if res["kind"] != "user" or not str(res["id"]).isdigit():
        bot.reply_to(msg, "Could not find that user.")
        return

    uid = str(res["id"])
    uname = res["username"] if res["username"] != "N/A" else ""
    shown = f"@{uname}" if uname else uid

    with get_db() as conn:
        if remove:
            cur = conn.execute("DELETE FROM user_badges WHERE user_id = ? AND badge = ?", (uid, badge))
            if cur.rowcount:
                bot.reply_to(msg, f"{shown} (<code>{uid}</code>) is no longer {label}.")
            else:
                bot.reply_to(msg, f"{shown} is not {label}.")
            return
        conn.execute("INSERT OR REPLACE INTO user_badges (user_id, username, badge) VALUES (?, ?, ?)", (uid, uname.lower(), badge))

    note = ""
    conn = get_db()
    n = conn.execute("SELECT COUNT(*) FROM reports WHERE target_id = ? AND status = 'Approved'", (uid,)).fetchone()[0]
    conn.close()
    if n:
        note = "\n\nNote: this user still has an approved scam report, so the red SCAMMER card shows until it is overturned."
    bot.reply_to(msg, f"{shown} (<code>{uid}</code>) is now <b>{label}</b>. Their profile card will show the {label} card everywhere.{note}")

@bot.message_handler(commands=['lookup', 'check'])
def lookup_cmd(msg):
    cid = msg.chat.id
    if msg.chat.type == "private" and is_user_banned(cid):
        bot.reply_to(msg, "❌ Your account is banned. You cannot use bot features.")
        return

    is_group = msg.chat.type in ['group', 'supergroup']
    is_check = msg.text.startswith('/check')
    args = msg.text.split()
    if len(args) < 2:
        cmd_used = "/check" if is_check else "/lookup"
        bot.reply_to(msg, f"<tg-emoji emoji-id='5210952531676504517'>❌</tg-emoji> <b>Usage:</b> <code>{cmd_used} @username</code> or <code>{cmd_used} user_id</code>")
        return
    input_target = args[1].strip()

    _build_and_send_profile_card(msg, input_target, is_group=is_group, is_check=is_check)


@bot.message_handler(
    func=lambda m: bool(m.text) and bool(
        re.match(rf"^\s*@{re.escape(BOT_USERNAME)}\s+(@[A-Za-z0-9_]+|\d+)\s*$", m.text, re.IGNORECASE)
    )
)
def bot_mention_check_cmd(msg):
    cid = msg.chat.id
    if msg.chat.type == "private" and is_user_banned(cid):
        bot.reply_to(msg, "❌ Your account is banned. You cannot use bot features.")
        return

    match = re.match(rf"^\s*@{re.escape(BOT_USERNAME)}\s+(@[A-Za-z0-9_]+|\d+)\s*$", msg.text, re.IGNORECASE)
    if not match:
        return

    is_group = msg.chat.type in ['group', 'supergroup']
    input_target = match.group(1).strip()
    _build_and_send_profile_card(msg, input_target, is_group=is_group, is_check=True)

def send_profile_card_for_target(msg, raw_target, is_group):
    _send_profile_card(msg, raw_target, is_group, is_check=True, reply=True)


@bot.message_handler(
    func=lambda m: bool(m.text) and bool(
        re.match(rf"^\s*@{re.escape(BOT_USERNAME)}\s+(@[A-Za-z0-9_]+|\d+)\s*$", m.text, re.IGNORECASE)
    )
)
def mention_check_cmd(msg):
    if msg.chat.type == "private" and is_user_banned(msg.from_user.id):
        bot.reply_to(msg, "❌ Your account is banned. You cannot use bot features.")
        return

    match = re.match(rf"^\s*@{re.escape(BOT_USERNAME)}\s+(@[A-Za-z0-9_]+|\d+)\s*$", msg.text, re.IGNORECASE)
    if not match:
        return

    is_group = msg.chat.type in ['group', 'supergroup']
    send_profile_card_for_target(msg, match.group(1), is_group=is_group)

@bot.message_handler(commands=['myreports'])
def myreports_cmd(msg):
    if msg.chat.type == "private":
        if is_user_banned(msg.from_user.id):
            bot.reply_to(msg, "❌ Your account is banned. You cannot use bot features.")
            return
        cid = msg.chat.id
        conn = get_db()
        cursor = conn.cursor()
        cursor.execute("SELECT report_id, report_type, target, status FROM reports WHERE reporter_id = ?", (str(cid),))
        rows = cursor.fetchall()
        conn.close()
        
        if not rows:
            text = f"📁 <b>Your Reports — page 1/1 (0 total)</b>\n\nNo active reports found under your profile tracking queue."
            bot.send_message(cid, text, reply_markup=get_back_menu_markup_edit(), parse_mode='HTML')
        else:
            total_count = len(rows)
            per_page = 20
            total_pages = (total_count + per_page - 1) // per_page
            
            page = 1
            page_rows = rows[:per_page]
            text = f"📁 <b>Your Reports — page {page}/{total_pages} ({total_count} total)</b>\n\n"
            for row in page_rows:
                rep_id, rep_type, target, status = row
                clean_type = "Impersonator" if "Imp" in str(rep_type) else "User"
                clean_status = "Pending"
                if "Approved" in str(status): clean_status = "Approved"
                elif "Denied" in str(status) or "Reject" in str(status): clean_status = "Denied"
                elif "Overturned" in str(status): clean_status = "Overturned"
                text += f"#{rep_id} ({clean_type}) — {target} — {clean_status}\n"
                
            markup = InlineKeyboardMarkup(row_width=3)
            if total_pages > 1:
                row_buttons = []
                row_buttons.append(InlineKeyboardButton(f"{page}/{total_pages}", callback_data="noop"))
                row_buttons.append(InlineKeyboardButton(
                    "Next", 
                    callback_data=f"myrep_page_{page + 1}",
                    **{"icon_custom_emoji_id": "5456140674028019486"}
                ))
                markup.row(*row_buttons)
            
            markup.add(InlineKeyboardButton("Back to Menu", callback_data="back_to_menu_edit"))
            bot.send_message(cid, text, reply_markup=markup, parse_mode='HTML')

# =====================================================================
#  ADMIN BROADCAST  (/broadcast composer: message, buttons, styles, premium emoji)
#  - the admin's own message is copied (copy_message), so premium/custom emoji,
#    formatting, photos, videos, files... are kept exactly as the admin wrote them
# =====================================================================
BC_STYLES = [("Default", None), ("Primary", "primary"), ("Success", "success"), ("Danger", "danger")]
BC_TARGETS = ["users", "groups", "all"]
BC_TARGET_LABEL = {"users": "Users", "groups": "Groups", "all": "Users + Groups"}
BC_INPUT_TYPES = ['text', 'photo', 'video', 'document', 'animation', 'audio', 'voice', 'sticker', 'video_note', 'poll']
BC_MAX_ROW = 8

bc_drafts = {}   # admin_id -> draft
bc_wait = {}     # admin_id -> pending input, e.g. ("msg",) / ("add",) / ("lbl", r, c)

def bc_new():
    return {"src": None, "rows": [], "target": "users", "panel": None}

def bc_btn(b):
    kw = {"url": b["u"]}
    if b.get("s"):
        kw["style"] = b["s"]
    if b.get("i"):
        kw["icon_custom_emoji_id"] = str(b["i"])
    return safe_button(b["t"], **kw)

def bc_markup(d):
    rows = [r for r in d["rows"] if r]
    if not rows:
        return None
    m = InlineKeyboardMarkup()
    for r in rows:
        m.row(*[bc_btn(b) for b in r])
    return m

def bc_targets(target):
    ids = []
    conn = get_db()
    cur = conn.cursor()
    if target in ("users", "all"):
        cur.execute("SELECT user_id FROM users")
        ids += [r[0] for r in cur.fetchall()]
    if target in ("groups", "all"):
        cur.execute("SELECT group_id FROM groups")
        ids += [r[0] for r in cur.fetchall()]
    conn.close()
    seen, out = set(), []
    for i in ids:
        if i not in seen:
            seen.add(i)
            out.append(i)
    return out

def bc_count(target):
    try:
        return len(bc_targets(target))
    except Exception:
        return 0

def _bc_kind_name(d):
    if not d["src"]:
        return "❌ not set yet"
    kind = d["src"][2]
    return "✅ " + {"text": "Text", "photo": "Photo", "video": "Video", "document": "File", "animation": "GIF",
                   "audio": "Audio", "voice": "Voice", "sticker": "Sticker", "video_note": "Video note",
                   "poll": "Poll"}.get(kind, str(kind).title())

def bc_panel_text(d):
    nb = sum(len(r) for r in d["rows"])
    nr = len([r for r in d["rows"] if r])
    return ("<b>📣 Broadcast Composer</b>\n\n"
            f"<b>Message:</b> {_bc_kind_name(d)}\n"
            f"<b>Buttons:</b> {nb} in {nr} row(s)\n"
            f"<b>Target:</b> {BC_TARGET_LABEL[d['target']]} ({bc_count(d['target'])})\n\n"
            "<i>Premium emoji in your message are kept as they are.</i>")

def bc_panel_markup(d):
    m = InlineKeyboardMarkup()
    m.row(safe_button("✏️ Edit Message", callback_data="bc_edit"), safe_button("👁 Preview", callback_data="bc_prev"))
    m.row(safe_button("➕ Add Button", callback_data="bc_add"), safe_button("🧩 Edit Buttons", callback_data="bc_list"))
    m.row(safe_button(f"🎯 Target: {BC_TARGET_LABEL[d['target']]}", callback_data="bc_tgt"))
    m.row(safe_button("🚀 Send", callback_data="bc_send", style="success"), safe_button("❌ Cancel", callback_data="bc_cancel", style="danger"))
    return m

def bc_edit_or_send(chat_id, mid, text, markup):
    """Edit the panel message in place; if that is not possible, send a new one. Returns the panel message id."""
    if mid:
        try:
            bot.edit_message_text(text, chat_id, mid, reply_markup=markup, parse_mode="HTML")
            return mid
        except Exception as e:
            if "not modified" in str(e).lower():
                return mid
    sent = bot.send_message(chat_id, text, reply_markup=markup, parse_mode="HTML")
    return sent.message_id

def bc_show_panel(uid, chat_id, edit_mid=None):
    d = bc_drafts.get(uid)
    if d is None:
        return
    new_mid = bc_edit_or_send(chat_id, edit_mid, bc_panel_text(d), bc_panel_markup(d))
    d["panel"] = (chat_id, new_mid)

def _bc_back_markup(cb="bc_home", label="⬅ Back"):
    m = InlineKeyboardMarkup()
    m.row(safe_button(label, callback_data=cb))
    return m

def bc_show_list(uid, chat_id, mid):
    d = bc_drafts[uid]
    d["rows"] = [r for r in d["rows"] if r]
    m = InlineKeyboardMarkup()
    lines = []
    for r, row in enumerate(d["rows"]):
        btns = []
        for c, b in enumerate(row):
            tag = f" ·{b['s']}" if b.get("s") else ""
            lines.append(f"{r + 1}.{c + 1}  {b['t']}{tag}")
            btns.append(safe_button(f"{r + 1}.{c + 1} {b['t'][:18]}", callback_data=f"bc_b_{r}_{c}"))
        m.row(*btns)
    m.row(safe_button("⬅ Back", callback_data="bc_home"))
    if not lines:
        text = "<b>🧩 Edit Buttons</b>\n\nNo buttons yet. Use ➕ Add Button."
    else:
        text = "<b>🧩 Edit Buttons</b>\n\nTap a button to edit its label, link, style, icon or position.\nEach line below is one button (row.column)."
    bc_edit_or_send(chat_id, mid, text, m)

def bc_show_btn(uid, chat_id, mid, r, c):
    d = bc_drafts[uid]
    try:
        b = d["rows"][r][c]
    except Exception:
        return bc_show_list(uid, chat_id, mid)
    text = (f"<b>🧩 Button {r + 1}.{c + 1}</b>\n\n"
            f"<b>Label:</b> {html.escape(b['t'])}\n"
            f"<b>Link:</b> {html.escape(b['u'])}\n"
            f"<b>Style:</b> {b['s'] or 'default'}\n"
            f"<b>Icon (premium emoji id):</b> {b.get('i') or 'none'}")
    m = InlineKeyboardMarkup()
    m.row(safe_button("✏️ Label", callback_data=f"bc_lbl_{r}_{c}"), safe_button("🔗 Link", callback_data=f"bc_url_{r}_{c}"))
    m.row(safe_button("🎨 Style", callback_data=f"bc_stl_{r}_{c}"), safe_button("⭐ Icon", callback_data=f"bc_ico_{r}_{c}"))
    m.row(safe_button("◀", callback_data=f"bc_mvl_{r}_{c}"), safe_button("▶", callback_data=f"bc_mvr_{r}_{c}"),
          safe_button("🔼 Row", callback_data=f"bc_mvu_{r}_{c}"), safe_button("🔽 Row", callback_data=f"bc_mvd_{r}_{c}"))
    m.row(safe_button("🗑 Delete", callback_data=f"bc_del_{r}_{c}", style="danger"), safe_button("⬅ Back", callback_data="bc_list"))
    bc_edit_or_send(chat_id, mid, text, m)

def bc_parse_url(t):
    t = (t or "").strip()
    if t.lower().startswith(("http://", "https://", "tg://")):
        return t
    if t.lower().startswith("t.me/"):
        return "https://" + t
    if t.startswith("@") and len(t) > 1:
        return "https://t.me/" + t[1:]
    return None

def bc_parse_style(t):
    t = (t or "").strip().lower()
    for name, val in BC_STYLES:
        if t == name.lower() or (val and t == val):
            return True, val
    return False, None

def bc_parse_buttons(text):
    """Lines = rows, ' && ' = buttons in the same row.  Button:  Label | link [| style [| icon_id]]"""
    rows = []
    for line in (text or "").splitlines():
        line = line.strip()
        if not line:
            continue
        row = []
        for part in line.split("&&"):
            f = [x.strip() for x in part.split("|")]
            if len(f) < 2 or not f[0]:
                return None, f"Could not read: {part.strip()[:60]}"
            url = bc_parse_url(f[1])
            if not url:
                return None, f"Invalid link: {f[1][:60]}"
            ok, style = (True, None)
            if len(f) >= 3 and f[2]:
                ok, style = bc_parse_style(f[2])
                if not ok:
                    return None, f"Unknown style: {f[2][:20]} (use default, primary, success or danger)"
            icon = f[3] if len(f) >= 4 and f[3].isdigit() else None
            row.append({"t": f[0][:64], "u": url, "s": style, "i": icon})
        rows.append(row[:BC_MAX_ROW])
    if not rows:
        return None, "Nothing to add."
    return rows, None

def bc_custom_emoji_id(m):
    for e in (getattr(m, "entities", None) or []):
        if e.type == "custom_emoji":
            return e.custom_emoji_id
    t = (m.text or "").strip() if m.content_type == "text" else ""
    return t if t.isdigit() else None

def bc_locate(d, b):
    for r, row in enumerate(d["rows"]):
        for c, x in enumerate(row):
            if x is b:
                return r, c
    return 0, 0

def bc_move(d, r, c, how):
    rows = d["rows"]
    b = rows[r][c]
    if how == "l" and c > 0:
        rows[r][c - 1], rows[r][c] = rows[r][c], rows[r][c - 1]
    elif how == "r" and c < len(rows[r]) - 1:
        rows[r][c + 1], rows[r][c] = rows[r][c], rows[r][c + 1]
    elif how in ("u", "d"):
        rows[r].pop(c)
        tr = r - 1 if how == "u" else r + 1
        if 0 <= tr < len(rows) and len(rows[tr]) < BC_MAX_ROW:
            rows[tr].append(b)
        else:
            rows.insert(0 if how == "u" else len(rows), [b])
    d["rows"] = [x for x in rows if x]
    return bc_locate(d, b)

@bot.message_handler(commands=['broadcast'])
def broadcast_cmd(msg):
    if not msg.from_user or msg.from_user.id not in ADMIN_IDS or msg.chat.type != 'private':
        return
    uid = msg.from_user.id
    d = bc_new()
    bc_drafts[uid] = d
    bc_wait.pop(uid, None)
    rep = msg.reply_to_message
    if rep:
        d["src"] = (rep.chat.id, rep.message_id, rep.content_type)
        bc_show_panel(uid, msg.chat.id)
        return
    bc_wait[uid] = ("msg",)
    sent = bot.send_message(msg.chat.id,
                            "<b>📣 Broadcast</b>\n\nSend the message you want to broadcast.\n"
                            "Text, photo, video, file... all work. Premium emoji and formatting are kept as you send them.",
                            reply_markup=_bc_back_markup("bc_cancel", "❌ Cancel"), parse_mode="HTML")
    d["panel"] = (msg.chat.id, sent.message_id)

def bc_send_job(uid, d, chat_id, panel_mid):
    targets = bc_targets(d["target"])
    markup = bc_markup(d)
    src_chat, src_mid = d["src"][0], d["src"][1]
    ok = blocked = failed = 0
    total = len(targets)
    for i, tid in enumerate(targets, 1):
        for attempt in range(2):
            try:
                bot.copy_message(tid, src_chat, src_mid, reply_markup=markup)
                ok += 1
                break
            except Exception as e:
                code = getattr(e, "error_code", None)
                if code == 429 and attempt == 0:
                    retry = 3
                    try:
                        retry = int((getattr(e, "result_json", {}) or {}).get("parameters", {}).get("retry_after", 3))
                    except Exception:
                        pass
                    time.sleep(min(retry, 30) + 1)
                    continue
                if code in (400, 403):
                    blocked += 1
                else:
                    failed += 1
                break
        if i % 40 == 0:
            try:
                bot.edit_message_text(f"<b>📣 Sending...</b> {i}/{total}\n✅ {ok}   🚫 {blocked}   ❌ {failed}", chat_id, panel_mid, parse_mode="HTML")
            except Exception:
                pass
        time.sleep(0.045)
    try:
        bot.edit_message_text(f"<b>📣 Broadcast finished</b>\n\n✅ Sent: {ok}\n🚫 Blocked / inactive: {blocked}\n❌ Failed: {failed}\n📊 Total: {total}",
                              chat_id, panel_mid, parse_mode="HTML")
    except Exception:
        pass

@bot.callback_query_handler(func=lambda c: bool(c.data) and c.data.startswith("bc_"))
def bc_callbacks(call):
    uid = call.from_user.id
    data = call.data
    chat_id, mid = call.message.chat.id, call.message.message_id
    if uid not in ADMIN_IDS:
        try: bot.answer_callback_query(call.id, "Admins only.", show_alert=True)
        except Exception: pass
        return
    d = bc_drafts.get(uid)
    if d is None:
        try: bot.answer_callback_query(call.id, "Session expired. Use /broadcast again.", show_alert=True)
        except Exception: pass
        return
    try: bot.answer_callback_query(call.id)
    except Exception: pass
    bc_wait.pop(uid, None)
    d["panel"] = (chat_id, mid)

    if data == "bc_home":
        bc_show_panel(uid, chat_id, mid)
    elif data == "bc_cancel":
        bc_drafts.pop(uid, None)
        try: bot.edit_message_text("📣 Broadcast cancelled.", chat_id, mid)
        except Exception: pass
    elif data == "bc_edit":
        bc_wait[uid] = ("msg",)
        bc_edit_or_send(chat_id, mid, "<b>✏️ Edit Message</b>\n\nSend the new message (text, photo, video, file...). Premium emoji are kept.", _bc_back_markup())
    elif data == "bc_prev":
        if not d["src"]:
            bot.send_message(chat_id, "Set the message first (✏️ Edit Message).")
            return
        try:
            bot.copy_message(chat_id, d["src"][0], d["src"][1], reply_markup=bc_markup(d))
        except Exception as e:
            bot.send_message(chat_id, f"Preview failed: {e}")
    elif data == "bc_add":
        bc_wait[uid] = ("add",)
        bc_edit_or_send(chat_id, mid,
                        "<b>➕ Add Button</b>\n\nSend buttons like this:\n"
                        "<code>Label | https://link</code>\n\n"
                        "• Each line = one row\n"
                        "• <code>&amp;&amp;</code> puts buttons in the same row:\n"
                        "<code>Join | https://t.me/a &amp;&amp; Rules | https://t.me/b</code>\n"
                        "• Optional style: <code>Label | link | success</code> (default, primary, success, danger)\n"
                        "• Optional icon: <code>Label | link | success | 5240241223632954241</code>",
                        _bc_back_markup())
    elif data == "bc_list":
        bc_show_list(uid, chat_id, mid)
    elif data == "bc_tgt":
        d["target"] = BC_TARGETS[(BC_TARGETS.index(d["target"]) + 1) % len(BC_TARGETS)]
        bc_show_panel(uid, chat_id, mid)
    elif data == "bc_send":
        if not d["src"]:
            bot.send_message(chat_id, "Set the message first (✏️ Edit Message).")
            return
        m = InlineKeyboardMarkup()
        m.row(safe_button("✅ Confirm & Send", callback_data="bc_go", style="success"), safe_button("⬅ Back", callback_data="bc_home"))
        bc_edit_or_send(chat_id, mid, f"<b>🚀 Send broadcast?</b>\n\nTarget: <b>{BC_TARGET_LABEL[d['target']]}</b> ({bc_count(d['target'])})\nThis cannot be undone.", m)
    elif data == "bc_go":
        if not d["src"]:
            return
        bc_drafts.pop(uid, None)
        try: bot.edit_message_text("<b>📣 Sending...</b>", chat_id, mid, parse_mode="HTML")
        except Exception: pass
        threading.Thread(target=bc_send_job, args=(uid, d, chat_id, mid), daemon=True).start()
    elif data.startswith("bc_b_"):
        r, c = [int(x) for x in data.split("_")[2:4]]
        bc_show_btn(uid, chat_id, mid, r, c)
    elif data.startswith(("bc_lbl_", "bc_url_", "bc_ico_")):
        kind, r, c = data.split("_")[1], int(data.split("_")[2]), int(data.split("_")[3])
        bc_wait[uid] = (kind, r, c)
        prompts = {"lbl": "Send the new button label.",
                   "url": "Send the new link (https://..., t.me/..., @username).",
                   "ico": "Send a <b>premium emoji</b> (or its numeric id) for the button icon.\nSend <code>none</code> to remove the icon."}
        bc_edit_or_send(chat_id, mid, prompts[kind], _bc_back_markup(f"bc_b_{r}_{c}"))
    elif data.startswith("bc_stl_"):
        r, c = [int(x) for x in data.split("_")[2:4]]
        m = InlineKeyboardMarkup()
        m.row(*[safe_button(name, callback_data=f"bc_sty_{r}_{c}_{k}", **({"style": val} if val else {})) for k, (name, val) in enumerate(BC_STYLES)])
        m.row(safe_button("⬅ Back", callback_data=f"bc_b_{r}_{c}"))
        bc_edit_or_send(chat_id, mid, "<b>🎨 Choose button style</b>", m)
    elif data.startswith("bc_sty_"):
        _, _, r, c, k = data.split("_")
        r, c, k = int(r), int(c), int(k)
        try:
            d["rows"][r][c]["s"] = BC_STYLES[k][1]
        except Exception:
            pass
        bc_show_btn(uid, chat_id, mid, r, c)
    elif data.startswith(("bc_mvl_", "bc_mvr_", "bc_mvu_", "bc_mvd_")):
        how = data.split("_")[1][2]
        r, c = [int(x) for x in data.split("_")[2:4]]
        try:
            r, c = bc_move(d, r, c, how)
        except Exception:
            pass
        bc_show_btn(uid, chat_id, mid, r, c)
    elif data.startswith("bc_del_"):
        r, c = [int(x) for x in data.split("_")[2:4]]
        try:
            d["rows"][r].pop(c)
        except Exception:
            pass
        d["rows"] = [x for x in d["rows"] if x]
        bc_show_list(uid, chat_id, mid)

@bot.callback_query_handler(func=lambda call: True)
def handle_callbacks(call):
    cid = call.message.chat.id
    mid = call.message.message_id
    data = call.data
    actor_id = call.from_user.id if call.from_user else cid

    # --- BAN CHECK SYSTEM (BLOCKED USERS CAN'T REPORT) ---
    if data in ["inline_create_report", "report_user_start"]:
        if is_user_banned(actor_id):
            ban_msg = (
                "<tg-emoji emoji-id='5240241223632954241'>🚫</tg-emoji> <b>Account Banned</b>\n\n"
                "You are banned from using Frauds Watchlist.\n"
                "If you believe this is a mistake, please contact a moderator to appeal your ban."
            )
            try: bot.answer_callback_query(call.id, "You are banned.", show_alert=True)
            except Exception: pass
            try: bot.edit_message_caption(caption=ban_msg, chat_id=cid, message_id=mid, reply_markup=get_main_inline_markup(), parse_mode='HTML')
            except Exception: bot.send_message(cid, ban_msg, parse_mode='HTML')
            return

    if data.startswith("open_profile_"):
        user_id = data.replace("open_profile_", "")
        bot.answer_callback_query(call.id)
        try: bot.send_message(cid, f"<a href='tg://user?id={user_id}'>View Profile</a>", disable_web_page_preview=True)
        except Exception: pass
        return

    if data.startswith("view_proof_"):
        url = data.replace("view_proof_", "")
        bot.answer_callback_query(call.id)
        bot.send_message(cid, f"<b>View Proof:</b>\n{url}")
        return

    if data.startswith("rep_target_"):
        if is_user_banned(actor_id):
            try: bot.answer_callback_query(call.id, "You are banned.", show_alert=True)
            except Exception: pass
            return
            
        # Check if user already has an active report in progress
        if cid in user_state:
            active_msg = "You already have an active report. Cancel it first."
            b_cancel = InlineKeyboardMarkup()
            b_cancel.add(InlineKeyboardButton("Cancel Report", callback_data="inline_cancel_report", **{"style": "danger"}))
            try:
                bot.edit_message_caption(caption=active_msg, chat_id=cid, message_id=mid, reply_markup=b_cancel, parse_mode='HTML')
            except Exception:
                try:
                    bot.edit_message_text(text=active_msg, chat_id=cid, message_id=mid, reply_markup=b_cancel, parse_mode='HTML')
                except Exception:
                    bot.send_message(cid, text=active_msg, reply_markup=b_cancel, parse_mode='HTML')
            return

        target_name = data.replace("rep_target_", "")
        uid, uname, _, _ = get_user_details_robust(target_name)
        if is_protected_target(target_name, uid):
            try: bot.answer_callback_query(call.id)
            except Exception: pass
            send_protected_notice(cid)
            return
        user_state[cid] = "AWAITING_DEAL_VALUE"
        
        final_target_name = f"@{uname}" if uname != "N/A" else target_name
        report_data[cid] = {
            "type": "User Report",
            "target": final_target_name,
            "target_id": uid,
            "from_check": True
        }
        bot.send_message(cid, f"Reporting {final_target_name}\n\nEnter the deal value:", reply_markup=get_cancel_markup())
        return

    if data == "back_to_menu_edit":
        try:
            bot.edit_message_media(
                media=telebot.types.InputMediaPhoto(NEW_START_PNG, caption=get_welcome_text(), parse_mode='HTML'),
                chat_id=cid, message_id=mid, reply_markup=get_main_inline_markup()
            )
        except Exception: pass
        return

    if data == "back_to_menu_delete":
        try: bot.delete_message(cid, mid)
        except Exception: pass
        send_start_message(cid)
        return

    if data == "inline_cancel_report":
        user_state.pop(cid, None)
        report_data.pop(cid, None)
        
        try: bot.answer_callback_query(call.id)
        except Exception: pass
        
        u_name = call.from_user.username if call.from_user.username else ""
        conn = get_db()
        cursor = conn.cursor()
        cursor.execute("SELECT proof_link FROM reports WHERE (target = ? OR target = ?) AND status = 'Approved'", (str(cid), f"@{u_name}"))
        scam_row = cursor.fetchone()
        conn.close()

        if scam_row:
            restricted_text = (
                f"<tg-emoji emoji-id='5420323339723881652'>⚠️</tg-emoji> <b>RESTRICTED</b>\n\n"
                f"You have been flagged as a scammer on @{MAIN_CHANNEL_USERNAME}.\n"
                f"You cannot create new reports until your active scam report is resolved via an appeal."
            )
            markup = get_scammer_inline_markup(scam_row[0])
            try:
                bot.edit_message_caption(caption=restricted_text, chat_id=cid, message_id=mid, reply_markup=markup, parse_mode='HTML')
            except Exception:
                try:
                    bot.edit_message_text(text=restricted_text, chat_id=cid, message_id=mid, reply_markup=markup, parse_mode='HTML')
                except Exception:
                    bot.send_photo(cid, photo=NEW_START_PNG, caption=restricted_text, reply_markup=markup)
        else:
            cancel_txt = "Your report has been cancelled.\nClick the button below to create a new report."
            try:
                bot.edit_message_caption(caption=cancel_txt, chat_id=cid, message_id=mid, reply_markup=get_main_inline_markup(), parse_mode='HTML')
            except Exception:
                try:
                    bot.edit_message_text(text=cancel_txt, chat_id=cid, message_id=mid, reply_markup=get_main_inline_markup(), parse_mode='HTML')
                except Exception:
                    bot.send_message(cid, text=cancel_txt, reply_markup=get_main_inline_markup(), parse_mode='HTML')
        return

    elif data == "inline_lookup_help":
        txt = "<tg-emoji emoji-id='5231012545799666522'>🔍</tg-emoji> <b>Account Lookup System</b>\n\nTo check any user's background or report logs, please use the command format below:\n\n<b>Usage:</b>\n<code>/lookup @username</code>\nOR\n<code>/lookup user_id</code>"
        try: bot.edit_message_caption(caption=txt, chat_id=cid, message_id=mid, reply_markup=get_back_menu_markup_edit())
        except Exception: pass
        return

    elif data == "inline_create_report":
        if is_user_banned(actor_id):
            bot.answer_callback_query(call.id, "You are banned.", show_alert=True)
            return

        # 1. Check Main Channel Membership (Text changes, /start buttons stay)
        try:
            if not is_main_channel_member(actor_id):
                not_joined_text = f"You must be a member of @{MAIN_CHANNEL_USERNAME} to create reports."
                main_markup = get_main_inline_markup()
                try:
                    bot.edit_message_caption(caption=not_joined_text, chat_id=cid, message_id=mid, reply_markup=main_markup, parse_mode='HTML')
                except Exception:
                    try:
                        bot.edit_message_text(text=not_joined_text, chat_id=cid, message_id=mid, reply_markup=main_markup, parse_mode='HTML')
                    except Exception:
                        bot.send_photo(cid, photo=AVOID_BANNER_PNG, caption=not_joined_text, reply_markup=main_markup, parse_mode='HTML')
                return
        except Exception:
            pass

        # 2. Check if user already has an active report in progress
        if cid in user_state:
            active_msg = "You already have an active report. Cancel it first."
            b_cancel = InlineKeyboardMarkup()
            b_cancel.add(InlineKeyboardButton("Cancel Report", callback_data="inline_cancel_report", **{"style": "danger"}))
            try:
                bot.edit_message_caption(caption=active_msg, chat_id=cid, message_id=mid, reply_markup=b_cancel, parse_mode='HTML')
            except Exception:
                try:
                    bot.edit_message_text(text=active_msg, chat_id=cid, message_id=mid, reply_markup=b_cancel, parse_mode='HTML')
                except Exception:
                    bot.send_message(cid, text=active_msg, reply_markup=b_cancel, parse_mode='HTML')
            return

        b = InlineKeyboardMarkup(row_width=1)
        b.add(InlineKeyboardButton("Telegram", callback_data="report_user_start"))
        b.add(InlineKeyboardButton("Cancel", callback_data="inline_cancel_report", **{"style": "danger"}))
        try:
            bot.edit_message_caption(caption="Select a report type", chat_id=cid, message_id=mid, reply_markup=b, parse_mode='HTML')
        except Exception:
            try:
                bot.edit_message_text(text="Select a report type", chat_id=cid, message_id=mid, reply_markup=b, parse_mode='HTML')
            except Exception:
                bot.send_message(cid, text="Select a report type", reply_markup=b, parse_mode='HTML')
        return

    elif data == "report_user_start":
        if is_user_banned(actor_id):
            bot.answer_callback_query(call.id, "You are banned.", show_alert=True)
            return
            
        if cid in user_state:
            active_msg = "You already have an active report. Cancel it first."
            b_cancel = InlineKeyboardMarkup()
            b_cancel.add(InlineKeyboardButton("Cancel Report", callback_data="inline_cancel_report", **{"style": "danger"}))
            try:
                bot.edit_message_caption(caption=active_msg, chat_id=cid, message_id=mid, reply_markup=b_cancel, parse_mode='HTML')
            except Exception:
                try:
                    bot.edit_message_text(text=active_msg, chat_id=cid, message_id=mid, reply_markup=b_cancel, parse_mode='HTML')
                except Exception:
                    bot.send_message(cid, text=active_msg, reply_markup=b_cancel, parse_mode='HTML')
            return

        user_state[cid] = "AWAITING_USER_TARGET"
        report_data[cid] = {"type": "User Report"}
        prompt_txt = "Enter the username or user ID of the user you would like to report:"
        try:
            bot.edit_message_caption(caption=prompt_txt, chat_id=cid, message_id=mid, reply_markup=get_cancel_markup(), parse_mode='HTML')
        except Exception:
            try:
                bot.edit_message_text(text=prompt_txt, chat_id=cid, message_id=mid, reply_markup=get_cancel_markup(), parse_mode='HTML')
            except Exception:
                bot.send_message(cid, text=prompt_txt, reply_markup=get_cancel_markup())
        return

    elif data.startswith("myrep_page_"):
        try:
            page = int(data.replace("myrep_page_", ""))
        except ValueError:
            return

        conn = get_db()
        cursor = conn.cursor()
        cursor.execute("SELECT report_id, report_type, target, status FROM reports WHERE reporter_id = ?", (str(cid),))
        rows = cursor.fetchall()
        conn.close()

        total_count = len(rows)
        per_page = 20
        total_pages = (total_count + per_page - 1) // per_page
        
        if page < 1: page = 1
        if page > total_pages: page = total_pages

        start_idx = (page - 1) * per_page
        end_idx = start_idx + per_page
        page_rows = rows[start_idx:end_idx]

        text = f"📁 <b>Your Reports — page {page}/{total_pages} ({total_count} total)</b>\n\n"
        for row in page_rows:
            rep_id, rep_type, target, status = row
            clean_type = "Impersonator" if "Imp" in str(rep_type) else "User"
            clean_status = "Pending"
            if "Approved" in str(status): clean_status = "Approved"
            elif "Denied" in str(status) or "Reject" in str(status): clean_status = "Denied"
            elif "Overturned" in str(status): clean_status = "Overturned"
            text += f"#{rep_id} ({clean_type}) — {target} — {clean_status}\n"

        markup = InlineKeyboardMarkup(row_width=3)
        row_buttons = []
        
        if page > 1:
            row_buttons.append(InlineKeyboardButton(
                "Previous", 
                callback_data=f"myrep_page_{page - 1}",
                **{"icon_custom_emoji_id": "5447389832781264371"}
            ))
        
        row_buttons.append(InlineKeyboardButton(f"{page}/{total_pages}", callback_data="noop"))
        
        if page < total_pages:
            row_buttons.append(InlineKeyboardButton(
                "Next", 
                callback_data=f"myrep_page_{page + 1}",
                **{"icon_custom_emoji_id": "5447181973544008180"}
            ))
            
        markup.row(*row_buttons)
        markup.add(InlineKeyboardButton("Back to Menu", callback_data="back_to_menu_edit"))

        try:
            bot.edit_message_text(text, chat_id=cid, message_id=mid, reply_markup=markup, parse_mode='HTML')
            bot.answer_callback_query(call.id)
        except Exception:
            pass
        return

    elif data == "inline_create_appeal":
        user_state[cid] = "AWAITING_APPEAL_FORWARD"
        report_data[cid] = {}
        try: bot.delete_message(cid, mid)
        except Exception: pass
        txt = (
            f"<tg-emoji emoji-id='5420323339723881652'>⚠️</tg-emoji> <b>Appeal Submission</b>\n\n"
            f"<b>Step 1:</b> Forward the report post against you from @{MAIN_CHANNEL_USERNAME} here in the bot.\n\n"
            "Please forward the exact post that flagged you as a scammer."
        )
        bot.send_message(cid, txt, reply_markup=get_cancel_markup())
        return

    elif data == "report_notifications_on" or data == "report_notifications_off":
        if call.message.chat.type != "private":
            bot.answer_callback_query(call.id)
            return
        enabled = data == "report_notifications_on"
        set_report_notifications(call.from_user.id, enabled)
        bot.answer_callback_query(
            call.id,
            text=("Report notifications turned ON" if enabled else "Notifications Turned OFF"),
            show_alert=False
        )
        bot.edit_message_text(
            settings_text(enabled),
            chat_id=call.message.chat.id,
            message_id=call.message.message_id,
            reply_markup=settings_markup(enabled),
            parse_mode="HTML"
        )
        return

    elif data.startswith("adm_app_"):
        parts = data.split("_")
        reporter_id, report_id = int(parts[2]), parts[3]
        rep_data = report_data.get(reporter_id, {})

        conn_info = get_db()
        cur_info = conn_info.cursor()
        cur_info.execute("SELECT target, target_id FROM reports WHERE report_id = ?", (report_id,))
        db_row = cur_info.fetchone()
        conn_info.close()

        db_target = str(db_row[0] or "").strip() if db_row else ""
        db_target_id = str(db_row[1] or "").strip() if db_row else ""

        target_raw = str(rep_data.get('target', '') or db_target).replace("@", "").strip()
        target_id = str(rep_data.get('target_id', '') or db_target_id or 'Unknown').strip()
        proof_chan = rep_data.get('proof_channel', 'https://t.me')

        lookup_key = target_raw if (target_raw and target_raw.lower() not in ["n/a", "none", "unknown"]) else target_id
        _, fetched_uname, fetched_dname, _ = get_user_details_robust(lookup_key)

        clean_uname = ""
        if fetched_uname and fetched_uname.lower() not in ["n/a", "none", "unknown"] and not fetched_uname.isdigit():
            clean_uname = fetched_uname.lstrip("@")
        elif target_raw and target_raw.lower() not in ["n/a", "none", "unknown"] and not target_raw.isdigit():
            clean_uname = target_raw.lstrip("@")
        
        if clean_uname:
            formatted_target = f"@{clean_uname}"
        else:
            formatted_target = "@N/A" if not target_id.isdigit() else f"@{target_id}"

        # Profile link: real profile link first. Telegram rejects tg://user links for users the bot has never seen
        # (BUTTON_USER_INVALID), so fall back to the t.me link, and finally to a proofs-only button.
        profile_candidates = []
        if target_id.isdigit():
            profile_candidates.append(f"tg://user?id={target_id}")
        if clean_uname:
            profile_candidates.append(f"https://t.me/{clean_uname}")
        profile_candidates.append(None)

        def _public_caption(link):
            if link:
                user_line = f"{formatted_target} (<a href='{link}'>{target_id}</a>)"
            else:
                user_line = f"{formatted_target} (<code>{target_id}</code>)"
            return f"❌ <b>User</b> {user_line} <b>has been marked as a scammer.</b>"

        sent_photo = None
        last_err = None
        for cand in profile_candidates:
            try:
                sent_photo = bot.send_photo(MAIN_CHANNEL_ID, photo=MAIN_CHANNEL_POST_PNG, caption=_public_caption(cand),
                                            reply_markup=get_channel_post_markup(cand, proof_chan), parse_mode="HTML")
                break
            except Exception as e:
                last_err = e
                continue

        if sent_photo is None:
            bot.answer_callback_query(call.id, f"Error posting to channel: {last_err}", show_alert=True)
            return
        post_url = f"https://t.me/{MAIN_CHANNEL_USERNAME}/{sent_photo.message_id}"

        conn = get_db()
        cursor = conn.cursor()
        cursor.execute("UPDATE reports SET status = 'Approved', proof_link = ? WHERE report_id = ?", (post_url, report_id))
        
        if target_id.isdigit():
            target_uid_int = int(target_id)
            cursor.execute("SELECT enabled FROM report_notification_settings WHERE user_id = ?", (target_uid_int,))
            n_row = cursor.fetchone()
            is_notif_enabled = n_row[0] if n_row else 1
            if is_notif_enabled:
                try:
                    notif_text = (
                        "<tg-emoji emoji-id='5420323339723881652'>⚠️</tg-emoji> <b>Report Approved Notification</b>\n\n"
                        f"A scam report against you has been approved and published.\n"
                        f"<b>Report ID:</b> #{report_id}\n"
                        f"<b>Proof/Channel:</b> <a href='{post_url}'>View Post</a>"
                    )
                    bot.send_message(target_uid_int, notif_text, parse_mode="HTML")
                except Exception:
                    pass

        conn.commit()
        conn.close()

        # --- AUTO-BAN & BROADCAST ACROSS ALL CONNECTED GROUPS (background, sends the ban message in each group) ---
        clear_status_caches()
        threading.Thread(target=broadcast_scammer_ban, args=(target_id, clean_uname, post_url), daemon=True).start()
        # --------------------------------------------------------

        scammer_display = f"@{clean_uname}" if clean_uname else "@Unknown"

        approved_msg_text = (
            "<tg-emoji emoji-id='5206607081334906820'>✔️</tg-emoji> <b>Report Approved</b>\n\n"
            f"Your report against {scammer_display} is now live on @{MAIN_CHANNEL_USERNAME}.\n\n"
            "<b>Thanks for keeping the community safe.</b>"
        )

        b = InlineKeyboardMarkup(row_width=1)
        b.add(InlineKeyboardButton("View Report", url=post_url))
        
        bot.send_message(reporter_id, approved_msg_text, reply_markup=b, parse_mode='HTML')
        
        msg_text = getattr(call.message, 'html_text', call.message.text)
        if msg_text:
            new_text = msg_text + "\n\n<b>Status:</b> Approved <tg-emoji emoji-id='5206607081334906820'>✔️</tg-emoji>"
            try: 
                review_markup = InlineKeyboardMarkup(row_width=1)
                review_markup.add(InlineKeyboardButton("Remove Report", callback_data=f"adm_remove_post_{report_id}", **{"style": "danger"}))
                bot.edit_message_text(new_text, chat_id=REVIEW_CHANNEL_ID, message_id=call.message.message_id, reply_markup=review_markup, parse_mode="HTML")
            except Exception: pass
        return

    elif data.startswith("adm_remove_post_"):
        report_id = data.replace("adm_remove_post_", "")
        conn = get_db()
        cursor = conn.cursor()
        cursor.execute("SELECT proof_link FROM reports WHERE report_id = ?", (report_id,))
        row = cursor.fetchone()
        conn.close()

        if row and row[0]:
            proof_link = row[0]
            try:
                parts = proof_link.split("/")
                post_msg_id = int(parts[-1])
                removed_caption = f"<b>Report #{report_id} Removed</b>\n\nThis report was removed by an admin."
                bot.edit_message_caption(
                    chat_id=MAIN_CHANNEL_ID,
                    message_id=post_msg_id,
                    caption=removed_caption,
                    reply_markup=None,
                    parse_mode="HTML"
                )
                conn_rm = get_db()
                conn_rm.execute("UPDATE reports SET status = 'Removed' WHERE report_id = ?", (report_id,))
                conn_rm.commit()
                conn_rm.close()
                mark_review_removed(call)
                bot.answer_callback_query(call.id, f"Report #{report_id} post successfully updated as removed.", show_alert=True)
            except Exception as e:
                bot.answer_callback_query(call.id, f"Failed to edit channel post: {e}", show_alert=True)
        else:
            conn = get_db()
            conn.execute("UPDATE reports SET status = 'Removed' WHERE report_id = ? AND status != 'Approved'", (report_id,))
            conn.commit()
            conn.close()
            mark_review_removed(call)
            bot.answer_callback_query(call.id, f"Report #{report_id} removed.", show_alert=True)
        return

    elif data.startswith("adm_rej_"):
        parts = data.split("_")
        reporter_id, report_id = int(parts[2]), parts[3]
        b = InlineKeyboardMarkup(row_width=2)
        b.row(
            InlineKeyboardButton("Already Reported", callback_data=f"rej_alr_{reporter_id}_{report_id}"),
            InlineKeyboardButton("Insufficient Proof", callback_data=f"rej_prf_{reporter_id}_{report_id}")
        )
        b.row(
            InlineKeyboardButton("Fake Proof", callback_data=f"rej_fak_{reporter_id}_{report_id}"),
            InlineKeyboardButton("No Scam", callback_data=f"rej_nos_{reporter_id}_{report_id}")
        )
        b.row(
            InlineKeyboardButton("Custom Reason", callback_data=f"rej_cus_{reporter_id}_{report_id}"),
            InlineKeyboardButton("Skip Reason", callback_data=f"rej_skp_{reporter_id}_{report_id}")
        )
        b.row(
            InlineKeyboardButton("Cancel", callback_data=f"rej_can_{reporter_id}_{report_id}", **{"style": "danger"}),
            ban_user_button(f"ban_usr_{reporter_id}_{report_id}")
        )
        try: bot.edit_message_reply_markup(chat_id=cid, message_id=mid, reply_markup=b)
        except Exception: pass
        return

    elif data.startswith("rej_can_"):
        parts = data.split("_")
        reporter_id, report_id = int(parts[2]), parts[3]
        
        try: bot.answer_callback_query(call.id)
        except Exception: pass
        
        b = InlineKeyboardMarkup(row_width=2)
        b.row(
            InlineKeyboardButton("Approve", callback_data=f"adm_app_{reporter_id}_{report_id}", **{"style": "success"}),
            InlineKeyboardButton("Reject", callback_data=f"adm_rej_{reporter_id}_{report_id}", **{"style": "danger"})
        )
        b.row(ban_user_button(f"ban_usr_{reporter_id}_{report_id}"))
        try: bot.edit_message_reply_markup(chat_id=cid, message_id=mid, reply_markup=b)
        except Exception: pass
        return

    elif data.startswith("ban_usr_"):
        parts = data.split("_")
        reporter_id, report_id = int(parts[2]), parts[3]
        
        conn = get_db()
        cursor = conn.cursor()
        cursor.execute("CREATE TABLE IF NOT EXISTS banned_reporters (user_id TEXT PRIMARY KEY)")
        cursor.execute("INSERT OR IGNORE INTO banned_reporters (user_id) VALUES (?)", (str(reporter_id),))
        _ban_cache.pop(str(reporter_id), None)
        cursor.execute("UPDATE reports SET status = 'Denied' WHERE report_id = ?", (report_id,))
        conn.commit()
        conn.close()
        
        ban_text = (
            "<tg-emoji emoji-id='5240241223632954241'>🚫</tg-emoji> <b>Account Banned</b>\n\n"
            "You have been permanently banned from using Frauds Watchlist for submitting false reports or violating our terms.\n"
            "If you believe this is a mistake, please contact a moderator to appeal your ban."
        )
        try: bot.send_message(reporter_id, ban_text, parse_mode="HTML")
        except Exception: pass
        
        msg_text = getattr(call.message, 'html_text', call.message.text)
        if msg_text:
            try: bot.edit_message_text(msg_text + "\n\n<b>Status:</b> Reporter Banned <tg-emoji emoji-id='5240241223632954241'>🚫</tg-emoji>", chat_id=REVIEW_CHANNEL_ID, message_id=call.message.message_id, reply_markup=None, parse_mode="HTML")
            except Exception: pass
        return

    elif data.startswith("rej_skp_"):
        parts = data.split("_")
        reporter_id, report_id = int(parts[2]), parts[3]
        conn = get_db()
        cursor = conn.cursor()
        cursor.execute("UPDATE reports SET status = 'Denied' WHERE report_id = ?", (report_id,))
        conn.commit()
        conn.close()
        try: bot.send_message(reporter_id, denial_text("No reason provided."), parse_mode="HTML")
        except Exception: pass
        msg_text = getattr(call.message, 'html_text', call.message.text)
        if msg_text:
            try: bot.edit_message_text(msg_text + "\n\n<b>Status:</b> Rejected <tg-emoji emoji-id='5210952531676504517'>❌</tg-emoji> (No reason)", chat_id=REVIEW_CHANNEL_ID, message_id=call.message.message_id, reply_markup=removal_markup(report_id), parse_mode="HTML")
            except Exception: pass
        return

    elif data.startswith("rej_cus_"):
        parts = data.split("_")
        reporter_id, report_id = int(parts[2]), parts[3]
        pending_custom_reason[(call.message.chat.id, call.message.message_id)] = (reporter_id, report_id)
        try: bot.answer_callback_query(call.id, "Reply to this report message with the reason. It will be sent to the reporter.", show_alert=True)
        except Exception: pass
        return

    elif data.startswith("rej_alr_"):
        parts = data.split("_")
        reporter_id, report_id = int(parts[2]), parts[3]
        conn = get_db()
        cursor = conn.cursor()
        cursor.execute("UPDATE reports SET status = 'Denied' WHERE report_id = ?", (report_id,))
        conn.commit()
        conn.close()
        bot.send_message(reporter_id, "<b>Your report has been denied:</b>\n\n<tg-emoji emoji-id='5443038326535759644'>💬</tg-emoji><b>Reason:</b> This user has already been reported.")
        msg_text = getattr(call.message, 'html_text', call.message.text)
        if msg_text:
            try: bot.edit_message_text(msg_text + "\n\n<b>Status:</b> Rejected <tg-emoji emoji-id='5210952531676504517'>❌</tg-emoji> (Already Reported)", chat_id=REVIEW_CHANNEL_ID, message_id=call.message.message_id, reply_markup=removal_markup(report_id), parse_mode="HTML")
            except Exception: pass
        return

    elif data.startswith("rej_prf_"):
        parts = data.split("_")
        reporter_id, report_id = int(parts[2]), parts[3]
        conn = get_db()
        cursor = conn.cursor()
        cursor.execute("UPDATE reports SET status = 'Denied' WHERE report_id = ?", (report_id,))
        conn.commit()
        conn.close()
        
        title = format_to_serif_bold("Report Denied")
        txt = (
            f"<b>{title}</b>\n\n"
            "<blockquote>Insufficient proof was provided.\nWe could not verify the report from the evidence submitted.</blockquote>\n\n"
            "<blockquote><b><i>Best proof: a screen recording</i></b>\n<i>Record the complete relevant chat, then open the reported user's Telegram profile and clearly show their username and numeric user ID.</i></blockquote>\n\n"
            "Screenshots are accepted, but a recording gives your report the best chance of approval.\n\n"
            "<blockquote expandable><b>Why could my proof be invalid?</b>\n\n• <b>Proof channel unavailable</b> — it was deleted, emptied, or its messages were removed.\n• <b>Account not identified</b> — no profile view clearly shows the username and numeric user ID.\n• <b>Scam not demonstrated</b> — the evidence does not show the agreement, payment, and failure to deliver or refund</blockquote>\n\n"
            "Fix the relevant issue, then submit more proof."
        )
        b = InlineKeyboardMarkup(row_width=1)
        b.add(InlineKeyboardButton("Submit More Proof", callback_data=f"mproof_{report_id}"))
        bot.send_message(reporter_id, txt, reply_markup=b)
        
        msg_text = getattr(call.message, 'html_text', call.message.text)
        if msg_text:
            try: bot.edit_message_text(msg_text + "\n\n<b>Status:</b> Rejected <tg-emoji emoji-id='5210952531676504517'>❌</tg-emoji> (Insufficient Proof)", chat_id=REVIEW_CHANNEL_ID, message_id=call.message.message_id, reply_markup=removal_markup(report_id), parse_mode="HTML")
            except Exception: pass
        return
        
    elif data.startswith("rej_fak_"):
        parts = data.split("_")
        reporter_id, report_id = int(parts[2]), parts[3]
        conn = get_db()
        cursor = conn.cursor()
        cursor.execute("UPDATE reports SET status = 'Denied' WHERE report_id = ?", (report_id,))
        conn.commit()
        conn.close()
        bot.send_message(reporter_id, "<b>Your report has been denied:</b>\n\n<tg-emoji emoji-id='5443038326535759644'>💬</tg-emoji><b>Reason:</b> The proof provided appears to be forged or manipulated.")
        msg_text = getattr(call.message, 'html_text', call.message.text)
        if msg_text:
            try: bot.edit_message_text(msg_text + "\n\n<b>Status:</b> Rejected <tg-emoji emoji-id='5210952531676504517'>❌</tg-emoji> (Fake Proof)", chat_id=REVIEW_CHANNEL_ID, message_id=call.message.message_id, reply_markup=removal_markup(report_id), parse_mode="HTML")
            except Exception: pass
        return

    elif data.startswith("rej_nos_"):
        parts = data.split("_")
        reporter_id, report_id = int(parts[2]), parts[3]
        conn = get_db()
        cursor = conn.cursor()
        cursor.execute("UPDATE reports SET status = 'Denied' WHERE report_id = ?", (report_id,))
        conn.commit()
        conn.close()
        bot.send_message(reporter_id, "<b>Your report has been denied:</b>\n\n<tg-emoji emoji-id='5443038326535759644'>💬</tg-emoji><b>Reason:</b> The evidence submitted does not demonstrate a scam.")
        msg_text = getattr(call.message, 'html_text', call.message.text)
        if msg_text:
            try: bot.edit_message_text(msg_text + "\n\n<b>Status:</b> Rejected <tg-emoji emoji-id='5210952531676504517'>❌</tg-emoji> (No Scam Found)", chat_id=REVIEW_CHANNEL_ID, message_id=call.message.message_id, reply_markup=removal_markup(report_id), parse_mode="HTML")
            except Exception: pass
        return

    elif data.startswith("adm_appeal_accept_"):
        parts = data.split("_")
        appellant_id, report_id = int(parts[3]), parts[4]
        conn = get_db()
        cursor = conn.cursor()
        cursor.execute("SELECT target, target_id, proof_link FROM reports WHERE report_id = ?", (report_id,))
        row = cursor.fetchone()
        
        if row:
            target_raw, target_id, proof_link = row
            cursor.execute("SELECT group_id, username FROM banned_logs WHERE user_id = ? OR username = ?", (target_id, target_raw))
            for gid, guname in cursor.fetchall():
                try: bot.unban_chat_member(gid, int(target_id) if target_id.isdigit() else target_raw)
                except Exception: pass
            cursor.execute("DELETE FROM banned_logs WHERE user_id = ? OR username = ?", (target_id, target_raw))
            cursor.execute("UPDATE reports SET status = 'Overturned' WHERE report_id = ?", (report_id,))
            
            cursor.execute("SELECT COUNT(*) FROM reports WHERE (target_id = ? OR target = ? OR target = ?) AND status = 'Approved'", 
                           (str(target_id), str(target_raw), f"@{target_raw}"))
            remaining_reports = cursor.fetchone()[0] or 0
            
            if remaining_reports == 0:
                cursor.execute("INSERT OR REPLACE INTO resolved_appeals (user_id, resolved_at) VALUES (?, CURRENT_TIMESTAMP)", (str(target_id),))
                user_msg = (
                    f"<tg-emoji emoji-id='5206607081334906820'>✔️</tg-emoji> <b>Appeal Accepted</b>\n\n"
                    f"Your appeal for <b>Report #{report_id}</b> has been accepted. "
                    f"The report has been removed and you've been unbanned across the network."
                )
            else:
                user_msg = (
                    f"<tg-emoji emoji-id='5206607081334906820'>✔️</tg-emoji> <b>Appeal Accepted</b>\n\n"
                    f"Your appeal for <b>Report #{report_id}</b> has been accepted. "
                    f"The report has been removed, but you still have {remaining_reports} other active report against you. "
                    f"You remain on the ban list until those are resolved or appealed."
                )
            
            conn.commit()

            if proof_link:
                try:
                    parts_url = proof_link.split("/")
                    post_msg_id = int(parts_url[-1])
                    removed_caption = f"<b>Report #{report_id} Removed</b>\n\nThis report was removed after a successful appeal."
                    bot.edit_message_caption(
                        chat_id=MAIN_CHANNEL_ID,
                        message_id=post_msg_id,
                        caption=removed_caption,
                        reply_markup=None,
                        parse_mode="HTML"
                    )
                except Exception:
                    pass
        conn.close()
        
        try:
            bot.send_message(appellant_id, user_msg, parse_mode='HTML')
        except Exception:
            pass

        msg_text = getattr(call.message, 'html_text', call.message.text)
        if msg_text:
            try: bot.edit_message_text(msg_text + "\n\n<b>Appeal Status:</b> Accepted <tg-emoji emoji-id='5206607081334906820'>✔️</tg-emoji> (Overturned)", chat_id=REVIEW_CHANNEL_ID, message_id=call.message.message_id, reply_markup=None, parse_mode="HTML")
            except Exception: pass
        return

    elif data.startswith("adm_appeal_reject_"):
        parts = data.split("_")
        appellant_id, report_id = int(parts[3]), parts[4]
        bot.send_message(appellant_id, f"<tg-emoji emoji-id='5210952531676504517'>❌</tg-emoji> Your appeal against <b>Report #{report_id}</b> has been rejected. You will remain flagged.")
        msg_text = getattr(call.message, 'html_text', call.message.text)
        if msg_text:
            try: bot.edit_message_text(msg_text + "\n\n<b>Appeal Status:</b> Rejected <tg-emoji emoji-id='5210952531676504517'>❌</tg-emoji>", chat_id=REVIEW_CHANNEL_ID, message_id=call.message.message_id, reply_markup=None, parse_mode="HTML")
            except Exception: pass
        return

    try: bot.answer_callback_query(call.id)
    except Exception: pass
 
@bot.message_handler(func=lambda m: bool(m.from_user) and m.chat.type == 'private' and m.from_user.id in bc_wait, content_types=BC_INPUT_TYPES)
def bc_input_handler(msg):
    uid = msg.from_user.id
    d = bc_drafts.get(uid)
    wait = bc_wait.get(uid)
    if d is None or not wait:
        bc_wait.pop(uid, None)
        return
    chat_id = msg.chat.id
    panel = d.get("panel")
    old_panel_mid = panel[1] if panel and panel[0] == chat_id else None
    kind = wait[0]

    def drop_input():
        try: bot.delete_message(chat_id, msg.message_id)
        except Exception: pass

    def reply_err(text):
        bot.send_message(chat_id, f"❌ {text}\nTry again, or tap ⬅ Back / ❌ Cancel on the panel above.")

    if kind == "msg":
        d["src"] = (msg.chat.id, msg.message_id, msg.content_type)
        bc_wait.pop(uid, None)
        if old_panel_mid:
            try: bot.delete_message(chat_id, old_panel_mid)
            except Exception: pass
        bc_show_panel(uid, chat_id)
        return

    text = msg.text if msg.content_type == "text" else None
    if text is not None and text.startswith("/"):
        return reply_err("That is a command.")

    if kind == "add":
        if text is None:
            return reply_err("Send the buttons as text.")
        rows, err = bc_parse_buttons(text)
        if err:
            return reply_err(err)
        d["rows"].extend(rows)
        bc_wait.pop(uid, None)
        drop_input()
        bc_show_panel(uid, chat_id, old_panel_mid)
        return

    r, c = wait[1], wait[2]
    try:
        b = d["rows"][r][c]
    except Exception:
        bc_wait.pop(uid, None)
        return bc_show_panel(uid, chat_id, old_panel_mid)

    if kind == "lbl":
        if not text:
            return reply_err("Send the label as text.")
        b["t"] = text.strip()[:64]
    elif kind == "url":
        url = bc_parse_url(text)
        if not url:
            return reply_err("That is not a valid link.")
        b["u"] = url
    elif kind == "ico":
        if text is not None and text.strip().lower() in ("none", "no", "remove"):
            b["i"] = None
        else:
            eid = bc_custom_emoji_id(msg)
            if not eid:
                return reply_err("Send one premium emoji, or its numeric id.")
            b["i"] = str(eid)
    bc_wait.pop(uid, None)
    drop_input()
    bc_show_btn(uid, chat_id, old_panel_mid, r, c)

@bot.message_handler(func=lambda msg: True, content_types=['text', 'photo', 'video', 'document'])
def handle_text_inputs(msg):
    cid = msg.chat.id
    
    if msg.chat.type != 'private':
        return  # this handler only drives private-chat flows; skipping groups saves a DB hit on every group message

    if is_user_banned(cid):
        banned_reply = (
            "<tg-emoji emoji-id='5240241223632954241'>🚫</tg-emoji> <b>Account Banned</b>\n\n"
            "Your account is banned. You cannot use bot features."
        )
        bot.reply_to(msg, banned_reply, parse_mode='HTML')
        return

    u_name = msg.from_user.username if msg.from_user.username else ""
    scam_row = get_scam_row(cid, u_name)

    if scam_row:
        if msg.chat.type == 'private':
            text_content = msg.text or msg.caption or ""
            if text_content.startswith('/'):
                if not text_content.startswith('/appeal') and not text_content.startswith('/start'):
                    restricted_notice = (
                        "⚠️ <b>Restricted Account</b>\n\n"
                        "You have been flagged as a scammer. You cannot use bot features until your appeal is accepted.\n"
                        "If you think this is a mistake, please use /appeal."
                    )
                    bot.reply_to(msg, restricted_notice, parse_mode='HTML')
                    return
            else:
                state = user_state.get(cid, "")
                if state != "AWAITING_APPEAL_FORWARD" and state != "AWAITING_APPEAL_EXPLANATION" and state != "AWAITING_APPEAL_PROOF_CHANNEL":
                    restricted_notice = (
                        "⚠️ <b>Restricted Account</b>\n\n"
                        "You have been flagged as a scammer. You cannot use bot features until your appeal is accepted.\n"
                        "If you think this is a mistake, please use /appeal."
                    )
                    b = get_scammer_inline_markup(scam_row[0])
                    bot.reply_to(msg, restricted_notice, reply_markup=b, parse_mode='HTML')
                    return

    state = user_state.get(cid, "")
    text_content = msg.text or msg.caption or ""

    if text_content == "Cancel Report":
        try: bot.delete_message(cid, msg.message_id)
        except Exception: pass
        user_state.pop(cid, None)
        report_data.pop(cid, None)
        
        if scam_row:
            restricted_text = (
                f"<tg-emoji emoji-id='5420323339723881652'>⚠️</tg-emoji> <b>RESTRICTED:</b>\n\n"
                f"You have been flagged as a scammer on @{MAIN_CHANNEL_USERNAME}.\n"
                f"You cannot create new reports until your active scam report is resolved via an appeal."
            )
            markup = get_scammer_inline_markup(scam_row[0])
            bot.send_photo(cid, photo=NEW_START_PNG, caption=restricted_text, reply_markup=markup)
        else:
            cancel_txt = "Your report has been cancelled.\nClick the button below to create a new report."
            bot.send_photo(cid, photo=AVOID_BANNER_PNG, caption=cancel_txt, reply_markup=get_main_inline_markup())
        return

    if not state: return

    if str(state).startswith("AWAITING_MORE_PROOF_"):
        report_id = str(state).replace("AWAITING_MORE_PROOF_", "")
        if "t.me/" not in text_content and "http" not in text_content:
            bot.send_message(cid, f'Please send a valid public or private Telegram channel link (not a group link).', reply_markup=get_cancel_markup(), parse_mode='HTML')
            return
            
        new_proof_link = text_content
        user_state.pop(cid, None)
        conn = get_db()
        cursor = conn.cursor()
        cursor.execute("UPDATE reports SET status = 'Pending review' WHERE report_id = ?", (report_id,))
        cursor.execute("SELECT target, target_id, report_type FROM reports WHERE report_id = ?", (report_id,))
        row = cursor.fetchone()
        conn.commit()
        conn.close()
        
        if row:
            target, target_id, rep_type = row
            chat_info = bot.get_chat(cid)
            rep_username = f"@{chat_info.username}" if chat_info.username else "N/A"
            b = InlineKeyboardMarkup(row_width=2)
            b.row(
                InlineKeyboardButton("Approve", callback_data=f"adm_app_{cid}_{report_id}", **{"style": "success"}),
                InlineKeyboardButton("Reject", callback_data=f"adm_rej_{cid}_{report_id}", **{"style": "danger"})
            )
            b.row(
                ban_user_button(f"ban_usr_{cid}_{report_id}")
            )
            review_msg = (
                f'<tg-emoji emoji-id="5395695537687123235">🚨</tg-emoji> <b>UPDATED REPORT #{report_id} (New Proof)</b>\n\n'
                f"<b>Reporter:</b> {rep_username}\n"
                f"<b>Reporter ID:</b> <code>{cid}</code>\n\n"
                f'<tg-emoji emoji-id="5240241223632954241">🚫</tg-emoji> <b>Target:</b> {target}\n'
                f"<b>Target ID:</b> <code>{target_id}</code>\n\n"
                f'<tg-emoji emoji-id="5271604874419647061">🔗</tg-emoji> <b>New Proof:</b> {new_proof_link}'
            )
            bot.send_message(REVIEW_CHANNEL_ID, review_msg, reply_markup=b, parse_mode='HTML')
        bot.send_message(cid, f'<tg-emoji emoji-id="5206607081334906820">✔️</tg-emoji> <b>Your updated proof has been submitted to the admins.</b>', reply_markup=get_back_menu_markup_delete(), parse_mode='HTML')
        return

    # APPEAL STEP 1: Forward
    if state == "AWAITING_APPEAL_FORWARD":
        report_id = None
        rep_match = re.search(r'#(\d+)', text_content)
        if rep_match:
            report_id = rep_match.group(1)
        elif msg.forward_from_message_id:
            conn = get_db()
            cursor = conn.cursor()
            cursor.execute("SELECT report_id FROM reports WHERE proof_link LIKE ?", (f"%/{msg.forward_from_message_id}%",))
            row = cursor.fetchone()
            conn.close()
            if row: report_id = str(row[0])
            else: report_id = str(msg.forward_from_message_id)
        else:
            conn = get_db()
            cursor = conn.cursor()
            cursor.execute("SELECT report_id FROM reports WHERE (target = ? OR target_id = ?) AND status = 'Approved'", (str(cid), str(cid)))
            row = cursor.fetchone()
            conn.close()
            report_id = str(row[0]) if row else "Unknown"

        report_data[cid]["appeal_report_id"] = report_id
        user_state[cid] = "AWAITING_APPEAL_EXPLANATION"
        bot.send_message(cid, 'Please send a valid explanation (text only) on why you think the report against you should be taken down.', reply_markup=get_cancel_markup(), parse_mode='HTML')
        return

    # APPEAL STEP 2: Explanation
    if state == "AWAITING_APPEAL_EXPLANATION":
        if not msg.text:
            bot.send_message(cid, 'Please send a valid explanation (text only):', reply_markup=get_cancel_markup(), parse_mode='HTML')
            return
        report_data[cid]["explanation"] = msg.text
        user_state[cid] = "AWAITING_APPEAL_PROOF_CHANNEL"
        prompt = (
            'Attach a proof channel that back up your claims. If you do not have that ready, make a <b>private channel (not a group)</b> with all proof that back up your claims & proves it that it\'s just for defaming and the report is fake.\n\n'
            "<b>Be specific & detailed:</b> include chats, Transction hash (if deal was in crypto), screen recording, and all proof you have on hand (if applicable)"
        )
        bot.send_message(cid, prompt, reply_markup=get_cancel_markup(), parse_mode='HTML')
        return

    # APPEAL STEP 3: Proof
    if state == "AWAITING_APPEAL_PROOF_CHANNEL":
        if "t.me/" not in text_content and "http" not in text_content:
            bot.send_message(cid, 'Please send a valid public or private Telegram channel link (not a group link).', reply_markup=get_cancel_markup(), parse_mode='HTML')
            return
            
        proof_chan = text_content
        rep_id = report_data[cid].get("appeal_report_id", "N/A")
        explanation = report_data[cid].get("explanation", "N/A")
        
        user_state.pop(cid, None)
        report_data.pop(cid, None)
        
        bot.send_message(cid, f'<tg-emoji emoji-id="5206607081334906820">✔️</tg-emoji> Thank you! Your appeal against report #{rep_id} has been submitted. It will be reviewed soon.', reply_markup=get_back_menu_markup_delete(), parse_mode='HTML')
        
        b = InlineKeyboardMarkup(row_width=2)
        b.row(
            InlineKeyboardButton("Accept Appeal", callback_data=f"adm_appeal_accept_{cid}_{rep_id}", **{"style": "success"}),
            InlineKeyboardButton("Reject Appeal", callback_data=f"adm_appeal_reject_{cid}_{rep_id}", **{"style": "danger"})
        )
        admin_appeal_txt = (
            f'<tg-emoji emoji-id="5395695537687123235">🚨</tg-emoji> <b>NEW APPEAL SUBMITTED FOR REPORT #{rep_id}</b>\n\n'
            f"<b>Appellant:</b> @{msg.from_user.username or 'N/A'}\n"
            f"<b>Appellant ID:</b> <code>{cid}</code>\n\n"
            f'<tg-emoji emoji-id="5206607081334906820">📝</tg-emoji> <b>Explanation:</b>\n{explanation}\n\n'
            f'<tg-emoji emoji-id="5271604874419647061">🔗</tg-emoji> <b>Proof:</b> {proof_chan}'
        )
        bot.send_message(REVIEW_CHANNEL_ID, admin_appeal_txt, reply_markup=b, parse_mode='HTML')
        return

    # USER REPORT TARGET (Strict User Validation - No Channels/Groups)
    if state == "AWAITING_USER_TARGET":
        target_input = text_content.strip()
        is_valid_username = target_input.startswith("@") and len(target_input) > 1 and " " not in target_input
        is_valid_userid = target_input.isdigit()

        if not is_valid_username and not is_valid_userid:
            bot.send_message(cid, "⚠️ Please send a valid username starting with '@' (e.g., @username) or a numeric user ID.", reply_markup=get_cancel_markup(), parse_mode='HTML')
            return
            
        try:
            clean_target = target_input.replace("@", "")
            chat_obj = bot.get_chat(int(clean_target) if clean_target.isdigit() else f"@{clean_target}")
            if chat_obj.type != 'private':
                bot.send_message(cid, "⚠️ You can only report user accounts, not channels or groups.", reply_markup=get_cancel_markup(), parse_mode='HTML')
                return
        except Exception:
            pass

        uid, uname, _, _ = get_user_details_robust(target_input)

        if is_protected_target(target_input, uid):
            send_protected_notice(cid)
            return
        
        if not uid or uid == "Unknown" or (uname == "N/A" and not target_input.isdigit()):
            bot.send_message(cid, "⚠️ The username should start with '@' or be a user ID. Please try again.", reply_markup=get_cancel_markup(), parse_mode='HTML')
            return

        final_target = f"@{uname}" if uname != "N/A" else target_input
        
        report_data[cid]["target"] = final_target
        report_data[cid]["target_id"] = uid
        report_data[cid]["from_check"] = False
        
        user_state[cid] = "AWAITING_DEAL_VALUE"
        bot.send_message(cid, 'Enter the deal value:', reply_markup=get_cancel_markup(), parse_mode='HTML')
        return

    elif state == "AWAITING_DEAL_VALUE":
        if not text_content.isdigit():
            bot.send_message(cid, '<tg-emoji emoji-id="5420323339723881652">⚠️</tg-emoji> Please enter an integer value for the amount you have been scammed.', reply_markup=get_cancel_markup(), parse_mode='HTML')
            return
            
        report_data[cid]["deal_value"] = text_content
        user_state[cid] = "AWAITING_SUMMARY"
        bot.send_message(cid, 'Write a short summary of what happened:', reply_markup=get_cancel_markup(), parse_mode='HTML')
        return

    elif state == "AWAITING_SUMMARY":
        report_data[cid]["summary"] = text_content
        user_state[cid] = "AWAITING_PROOF_CHANNEL"
        bot.send_message(cid, 'Please create a telegram channel and send all the proof to the channel.\nOnce done, send me the channel url.', reply_markup=get_cancel_markup(), parse_mode='HTML')
        return

    elif state == "AWAITING_PROOF_CHANNEL":
        if "t.me/" not in text_content and "http" not in text_content:
            bot.send_message(cid, 'Please send a valid public or private Telegram channel link (not a group link).', reply_markup=get_cancel_markup(), parse_mode='HTML')
            return
            
        report_data[cid]["proof_channel"] = text_content
        data = report_data.get(cid, {})
        user_state.pop(cid, None)
        
        if is_protected_target(data.get('target', ''), data.get('target_id')):
            send_protected_notice(cid)
            return

        chat_info = bot.get_chat(cid)
        rep_username = f"@{chat_info.username}" if chat_info.username else "N/A"
        
        conn = get_db()
        cursor = conn.cursor()
        cursor.execute("INSERT INTO reports (reporter_id, report_type, target, target_id, status, deal_value, description) VALUES (?, 'User Report', ?, ?, 'Pending review', ?, ?)", 
                       (cid, data.get('target', '@N/A'), data.get('target_id', 'Unknown'), data.get('deal_value', '0'), data.get('summary', '')))
        conn.commit()
        current_report_id = cursor.lastrowid
        conn.close()
        
        b = InlineKeyboardMarkup(row_width=2)
        b.row(
            InlineKeyboardButton("Approve", callback_data=f"adm_app_{cid}_{current_report_id}", **{"style": "success"}),
            InlineKeyboardButton("Reject", callback_data=f"adm_rej_{cid}_{current_report_id}", **{"style": "danger"})
        )
        b.row(
            ban_user_button(f"ban_usr_{cid}_{current_report_id}")
        )
        review_msg = (
            f'<tg-emoji emoji-id="5395695537687123235">🚨</tg-emoji> <b>NEW REPORT #{current_report_id}</b>\n\n'
            f"<b>Reporter:</b> {rep_username} (<code>{cid}</code>)\n"
            f'<tg-emoji emoji-id="5240241223632954241">🚫</tg-emoji> Target: {data.get("target")} (<code>{data.get("target_id")}</code>)\n'
            f'<tg-emoji emoji-id="5197434882321567830">💵</tg-emoji> <b>Amount:</b> {data.get("deal_value", "N/A")}\n'
            f'<tg-emoji emoji-id="5206607081334906820">📝</tg-emoji> <b>Summary:</b> {html.escape(str(data.get("summary", "N/A")))}\n'
            f'<tg-emoji emoji-id="5271604874419647061">🔗</tg-emoji> <b>Proof:</b> {data.get("proof_channel", "N/A")}'
        )
        bot.send_message(REVIEW_CHANNEL_ID, review_msg, reply_markup=b, parse_mode='HTML')
        bot.send_message(cid, '<tg-emoji emoji-id="5206607081334906820">✔️</tg-emoji> <b>Your report has been submitted and the proof was archived.</b>', reply_markup=get_back_menu_markup_delete(), parse_mode='HTML')
        return


@bot.channel_post_handler(content_types=['text'])
def custom_reason_channel_post(m):
    if m.chat.id != REVIEW_CHANNEL_ID or not m.reply_to_message:
        return
    key = (m.chat.id, m.reply_to_message.message_id)
    if key not in pending_custom_reason:
        return
    reporter_id, report_id = pending_custom_reason.pop(key)
    reason = html.escape((m.text or "").strip()) or "No reason provided."

    conn = get_db()
    conn.execute("UPDATE reports SET status = 'Denied' WHERE report_id = ?", (report_id,))
    conn.commit()
    conn.close()
    try: bot.send_message(reporter_id, denial_text(reason), parse_mode="HTML")
    except Exception: pass

    orig = m.reply_to_message
    msg_text = getattr(orig, 'html_text', orig.text)
    if msg_text:
        try: bot.edit_message_text(msg_text + "\n\n<b>Status:</b> Rejected <tg-emoji emoji-id='5210952531676504517'>❌</tg-emoji> (Custom reason)", chat_id=REVIEW_CHANNEL_ID, message_id=orig.message_id, reply_markup=removal_markup(report_id), parse_mode="HTML")
        except Exception: pass
    try: bot.delete_message(m.chat.id, m.message_id)
    except Exception: pass

@bot.message_handler(content_types=['new_chat_members'])
def auto_ban_scammers(msg):
    cid = msg.chat.id
    for member in (msg.new_chat_members or []):
        if getattr(member, "is_bot", False):
            continue
        try:
            uid = str(member.id)
            u_name = member.username or ""
            q = "SELECT proof_link FROM reports WHERE (target = ? OR target_id = ?"
            params = [uid, uid]
            if u_name:
                q += " OR target = ?"
                params.append(f"@{u_name}")
            q += ") AND status = 'Approved' ORDER BY report_id DESC"
            conn = get_db()
            cursor = conn.cursor()
            cursor.execute(q, params)
            row = cursor.fetchone()
            conn.close()
            if row:
                enforce_scammer_ban(cid, uid, u_name, row[0], known_present=True)
        except Exception:
            pass

def auto_promo_job():
    conn = get_db()
    cursor = conn.cursor()
    cursor.execute("SELECT group_id FROM groups")
    groups = cursor.fetchall()
    conn.close()

    promo_txt = (
        "<tg-emoji emoji-id='5240241223632954241'>🚫</tg-emoji> <b>Keep your community safe with @fraudswatchlist</b>\n\n"
        "Got solid proof of any scam? Send it here https://t.me/FraudsWatchlistBOT we verify every report before posting."
    )
    b = InlineKeyboardMarkup(row_width=1)
    b.add(InlineKeyboardButton(
        text="Submit Report", 
        url=f"https://t.me/FraudsWatchlistBOT?start=_tgr_lPyrubszOWVh", 
        **{
            "style": "danger",
            "icon_custom_emoji_id": "5240241223632954241"
        }
    ))

    for g in groups:
        try:
            bot.send_message(
                g[0],
                promo_txt,
                reply_markup=b,
                parse_mode="HTML"
            )
            time.sleep(0.05)
        except Exception:
            pass

if __name__ == "__main__":
    scheduler = BackgroundScheduler(timezone=pytz.utc)
    scheduler.add_job(auto_promo_job, 'interval', hours=2)
    scheduler.start()
    
    print("Bot is running with Auto-Promo (2h) and Broadcast enabled...")
    bot.infinity_polling()
