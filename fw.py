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
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta

import pytz
from flask import Flask
import sqlite3
from pg_store import get_db
import requests
import telebot
from telebot.apihelper import ApiTelegramException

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
    return "Middleman Bot is running live!"

def run_flask():
    port = int(os.environ.get("PORT", 10000))
    app.run(host="0.0.0.0", port=port)

# Flask ko background thread mein start karna
flask_thread = threading.Thread(target=run_flask)
flask_thread.daemon = True
flask_thread.start()


try:
    from dotenv import load_dotenv                                       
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

bot = telebot.TeleBot(BOT_TOKEN, parse_mode='HTML', num_threads=16)
BOT_ID = int(BOT_TOKEN.split(":")[0])

# ============ APNE PNG LINK YAHAN DAALEIN (khaali "" = custom image nahi) ============
MAIN_POST_IMAGE_URL = "https://t.me/ScamsWatchlist/158"   # main channel post (khaali = scammer card)
START_IMAGE_URL = "https://t.me/ScamsWatchlist/118"       # /start message
AVOID_IMAGE_URL = ""       # /avoid result aur auto-ban message
# =====================================================================================

def send_with_image(chat_id, image_url, text, **kwargs):
    """Photo + caption if a link is set, otherwise (or if the link fails) a normal message."""
    if image_url:
        try:
            return bot.send_photo(chat_id, photo=image_url, caption=text, **kwargs)
        except ApiTelegramException as e:
            if e.error_code == 429:
                raise
            print("Image send failed:", e)
    return bot.send_message(chat_id, text, **kwargs)

def edit_menu(chat_id, message_id, text, markup):
    """Edit a menu message whether it is a photo or plain text."""
    try:
        bot.edit_message_caption(caption=text, chat_id=chat_id, message_id=message_id, reply_markup=markup)
        return
    except Exception:
        pass
    try:
        bot.edit_message_text(text, chat_id=chat_id, message_id=message_id, reply_markup=markup)
    except Exception:
        try: bot.delete_message(chat_id, message_id)
        except Exception: pass
        bot.send_message(chat_id, text, reply_markup=markup)

BOT_USERNAME = os.getenv("BOT_USERNAME", "FraudsWatchlistBOT").lstrip("@")
MAIN_CHANNEL_USERNAME = os.getenv("MAIN_CHANNEL_USERNAME", "FraudsWatchlist").lstrip("@")
REQUIRE_MEMBER_CHANNEL = os.getenv("REQUIRE_MEMBER_CHANNEL", f"@{MAIN_CHANNEL_USERNAME}")

REVIEW_CHANNEL_ID = int(os.getenv("REVIEW_CHANNEL_ID", "-1006017771602"))
MAIN_CHANNEL_ID = int(os.getenv("MAIN_CHANNEL_ID", "8258524753"))


ADMIN_IDS = [int(x.strip()) for x in os.getenv("ADMIN_IDS", "").split(",") if x.strip()]
PICK_USERS = [x.strip() for x in os.getenv("PICK_USERS", "").split(",") if x.strip()] 

CUSTOM_PROFILES = {
    "": {
        "avatar_url": "",
        "display_name": "",
        "profile_url": ""
    }
}

user_state = {}
report_data = {}

PROTECTED_REPORT_IDS = {x.strip() for x in os.getenv("PROTECTED_REPORT_IDS", "").split(",") if x.strip()}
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
    if hit and time.time() - hit[0] < 300:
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
        
    cursor.execute("CREATE TABLE IF NOT EXISTS banned_reporters (user_id TEXT PRIMARY KEY)")
    conn.commit()
    conn.close()

    try:
        conn = get_db()
        conn.execute("ALTER TABLE reports ADD COLUMN proof_channel TEXT")
        conn.commit()
        conn.close()
    except Exception:
        pass

    conn = get_db()
    conn.execute("UPDATE reports SET status = 'Pending review' WHERE status = 'Posting'")
    conn.commit()
    conn.close()

init_db()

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

def edit_channel_post(message_id, text):
    try:
        bot.edit_message_caption(chat_id=MAIN_CHANNEL_ID, message_id=message_id, caption=text, reply_markup=None)
    except Exception:
        bot.edit_message_text(text, chat_id=MAIN_CHANNEL_ID, message_id=message_id, reply_markup=None)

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

def is_user_banned(user_id):
    conn = get_db()
    cursor = conn.cursor()
    cursor.execute("SELECT user_id FROM banned_reporters WHERE user_id = ?", (str(user_id),))
    is_banned = cursor.fetchone()
    conn.close()
    return bool(is_banned)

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


                                                                       
                                    
                                                                                          
                                                        
                                                                       
import base64
import functools

CARD_S = 1.25                                                  

def _s(v):
    return int(round(v * CARD_S))

def _c(h):
    return ImageColor.getrgb(h)

_FONT_URL = "https://github.com/googlefonts/roboto/raw/main/src/hinted/"
_FONT_FILES = {
    'black': "Roboto-Black.ttf",
    'bold': "Roboto-Bold.ttf",
    'medium': "Roboto-Medium.ttf",
    'regular': "Roboto-Regular.ttf",
}
_SYS_FONTS = [
    "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
    "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf",
    "C:/Windows/Fonts/arialbd.ttf",
    "/System/Library/Fonts/Supplemental/Arial Bold.ttf",
]
_font_paths = {}
_font_lock = threading.Lock()

def _font_path(weight):
    with _font_lock:
        if weight in _font_paths:
            return _font_paths[weight]
        name = _FONT_FILES[weight]
        if not os.path.exists(name) or os.path.getsize(name) < 10000:
            try:
                with urllib.request.urlopen(_FONT_URL + name, timeout=8) as r:
                    data = r.read()
                if len(data) > 10000:
                    with open(name, "wb") as f:
                        f.write(data)
            except Exception:
                pass
        ok = os.path.exists(name) and os.path.getsize(name) > 10000
        _font_paths[weight] = name if ok else None
        return _font_paths[weight]

@functools.lru_cache(maxsize=512)
def _font(weight, size):
    order = {'black': ['black', 'bold', 'medium', 'regular'], 'bold': ['bold', 'medium', 'regular'],
             'medium': ['medium', 'regular', 'bold'], 'regular': ['regular', 'medium', 'bold']}[weight]
    for w in order:
        p = _font_path(w)
        if p:
            try:
                return ImageFont.truetype(p, size)
            except Exception:
                pass
    for p in _SYS_FONTS:
        if os.path.exists(p):
            try:
                return ImageFont.truetype(p, size)
            except Exception:
                pass
    return ImageFont.load_default()

def get_font(size, bold=False):
    return _font('bold' if bold else 'regular', int(size))

def _preload_fonts():
    for w in _FONT_FILES:
        _font_path(w)

threading.Thread(target=_preload_fonts, daemon=True).start()

LOGO_B64 = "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"

@functools.lru_cache(maxsize=8)
def _logo(size):
    im = Image.open(io.BytesIO(base64.b64decode(LOGO_B64))).convert("RGBA")
    return im.resize((size, size), Image.LANCZOS)

                                                     
def _vgrad(size, top, bottom):
    w, h = size
    g = Image.linear_gradient('L').resize((max(w, 1), max(h, 1)), Image.BILINEAR)
    return Image.composite(Image.new('RGB', (w, h), bottom), Image.new('RGB', (w, h), top), g)

def _is_grad(c):
    return isinstance(c, tuple) and len(c) == 2 and isinstance(c[0], tuple)

def _fill_img(size, c):
    if _is_grad(c):
        return _vgrad(size, c[0], c[1])
    return Image.new('RGB', size, c)

def _paste_mask(img, mask, xy, fill, alpha=1.0):
    f = _fill_img(mask.size, fill)
    m = mask if alpha >= 1.0 else mask.point(lambda v: int(v * alpha))
    img.paste(f, xy, m)

@functools.lru_cache(maxsize=64)
def _rr_mask(w, h, r):
    k = 4
    m = Image.new('L', (w * k, h * k), 0)
    ImageDraw.Draw(m).rounded_rectangle([0, 0, w * k - 1, h * k - 1], radius=r * k, fill=255)
    return m.resize((w, h), Image.LANCZOS)

@functools.lru_cache(maxsize=64)
def _ring_mask(w, h, r, bw):
    outer = _rr_mask(w, h, r)
    inner = Image.new('L', (w, h), 0)
    inner.paste(_rr_mask(w - 2 * bw, h - 2 * bw, max(r - bw, 1)), (bw, bw))
    return ImageChops.subtract(outer, inner)

@functools.lru_cache(maxsize=32)
def _circle_mask(d):
    k = 4
    m = Image.new('L', (d * k, d * k), 0)
    ImageDraw.Draw(m).ellipse([0, 0, d * k - 1, d * k - 1], fill=255)
    return m.resize((d, d), Image.LANCZOS)

def _rrect(img, x0, y0, x1, y1, r, fill, border=None, bw=1.6, alpha=1.0):
    w, h, rr = _s(x1 - x0), _s(y1 - y0), _s(r)
    _paste_mask(img, _rr_mask(w, h, rr), (_s(x0), _s(y0)), fill, alpha)
    if border is not None:
        _paste_mask(img, _ring_mask(w, h, rr, max(1, _s(bw))), (_s(x0), _s(y0)), border)

def _circle(img, cx, cy, d, fill, alpha=1.0):
    dp = _s(d)
    _paste_mask(img, _circle_mask(dp), (_s(cx) - dp // 2, _s(cy) - dp // 2), fill, alpha)

def _glow(img, cx, cy, r, color, strength=1.0):
    rr = _s(r)
    g = ImageOps.invert(Image.radial_gradient('L')).resize((rr * 2, rr * 2), Image.BILINEAR)
    g = g.point(lambda v: int(((v / 255.0) ** 2) * 255 * strength))
    img.paste(Image.new('RGB', (rr * 2, rr * 2), color), (_s(cx) - rr, _s(cy) - rr), g)

def _tlen(font, text):
    try:
        return font.getlength(text)
    except Exception:
        return font.getbbox(text)[2]

def _fit_size(weight, text, size, maxw, minimum=14):
    size = int(_s(size))
    lim = _s(maxw)
    mn = _s(minimum)
    while size > mn and _tlen(_font(weight, size), text) > lim:
        size -= 2
    return size

def _text(img, x, y, text, weight, size, fill, align='l', maxw=None, minimum=14):
    """x,y in design px. y = vertical centre. fill: rgb or (top,bottom) gradient."""
    px = _fit_size(weight, text, size, maxw, minimum) if maxw else _s(size)
    font = _font(weight, px)
    wlen = _tlen(font, text)
    left = _s(x) - (wlen / 2 if align == 'c' else (wlen if align == 'r' else 0))
    cy = _s(y)
    if not _is_grad(fill):
        ImageDraw.Draw(img).text((left, cy), text, font=font, fill=fill, anchor='lm')
        return wlen
    try:
        l, t, r, b = font.getbbox(text, anchor='lm')
    except Exception:
        l, t, r, b = 0, -px // 2, int(wlen), px // 2
    w, h = int(r - l) + 6, int(b - t) + 6
    m = Image.new('L', (w, h), 0)
    try:
        ImageDraw.Draw(m).text((3 - l, 3 - t), text, font=font, fill=255, anchor='lm')
    except Exception:
        ImageDraw.Draw(m).text((3, 3), text, font=font, fill=255)
    img.paste(_vgrad((w, h), fill[0], fill[1]), (int(left + l - 3), int(cy + t - 3)), m)
    return wlen

def _segments(img, x, y, segs, weight, size, normal, accent):
    px = _s(size)
    font = _font(weight, px)
    d = ImageDraw.Draw(img)
    cx = _s(x)
    for t, acc in segs:
        d.text((cx, _s(y)), t, font=font, fill=accent if acc else normal, anchor='lm')
        cx += _tlen(font, t)

                                                                    
def _P(k, pts):
    return [(x * k, y * k) for x, y in pts]

def _E(d, k, box, fill=255):
    d.ellipse([v * k for v in box], fill=fill)

def _R(d, k, box, r, fill=255):
    d.rounded_rectangle([v * k for v in box], radius=r * k, fill=fill)

def _G(d, k, pts, fill=255):
    d.polygon(_P(k, pts), fill=fill)

def _L(d, k, pts, w, fill=255):
    d.line(_P(k, pts), fill=fill, width=int(w * k), joint='curve')
    for x, y in (pts[0], pts[-1]):
        r = w / 2.0
        d.ellipse([(x - r) * k, (y - r) * k, (x + r) * k, (y + r) * k], fill=fill)

_SHIELD = [(128, 12), (216, 42), (216, 112), (208, 150), (184, 192), (150, 224), (128, 244),
           (106, 224), (72, 192), (48, 150), (40, 112), (40, 42)]

def _shield(d, k, scale=1.0, fill=255):
    pts = [(128 + (x - 128) * scale, 130 + (y - 130) * scale) for x, y in _SHIELD]
    _G(d, k, pts, fill)

def _star_pts(cx, cy, ro, ri, n=5):
    pts = []
    for i in range(n * 2):
        a = -math.pi / 2 + i * math.pi / n
        r = ro if i % 2 == 0 else ri
        pts.append((cx + r * math.cos(a), cy + r * math.sin(a)))
    return pts

def _skull(d, k, cx, cy, s, fill=255, cut=0):
    def T(x, y):
        return (cx + (x - 128) * s, cy + (y - 128) * s)
    def box(x0, y0, x1, y1):
        a, b = T(x0, y0), T(x1, y1)
        return [a[0] * k, a[1] * k, b[0] * k, b[1] * k]
    d.ellipse(box(56, 28, 200, 170), fill=fill)
    d.rounded_rectangle(box(88, 140, 168, 224), radius=int(16 * s * k), fill=fill)
    d.ellipse(box(80, 88, 118, 128), fill=cut)
    d.ellipse(box(138, 88, 176, 128), fill=cut)
    d.polygon([(T(128, 126)[0] * k, T(128, 126)[1] * k), (T(115, 154)[0] * k, T(115, 154)[1] * k), (T(141, 154)[0] * k, T(141, 154)[1] * k)], fill=cut)
    for x in (112, 126, 140):
        d.rectangle(box(x, 190, x + 5, 224), fill=cut)

def _ic_tg(d, k):
    _G(d, k, [(24, 124), (230, 40), (192, 216), (128, 168), (100, 202), (96, 152)])
    _L(d, k, [(102, 152), (200, 80)], 9, fill=0)

def _ic_report(d, k):
    _R(d, k, (26, 28, 230, 186), 36)
    _G(d, k, [(66, 176), (118, 176), (82, 232)])
    for y, x2 in ((70, 188), (102, 188), (134, 140)):
        _R(d, k, (66, y, x2, y + 20), 10, fill=0)

def _ic_victims(d, k):
    _E(d, k, (24, 74, 82, 132)); d.pieslice([v * k for v in (4, 142, 102, 240)], 180, 360, fill=255)
    _E(d, k, (174, 74, 232, 132)); d.pieslice([v * k for v in (154, 142, 252, 240)], 180, 360, fill=255)
    _E(d, k, (84, 26, 172, 114), fill=0); d.pieslice([v * k for v in (48, 120, 208, 280)], 180, 360, fill=0)
    _E(d, k, (92, 34, 164, 106)); d.pieslice([v * k for v in (56, 128, 200, 272)], 180, 360, fill=255)

def _ic_scam(d, k):
    d.pieslice([v * k for v in (48, 30, 208, 190)], 180, 360, fill=255)
    _R(d, k, (30, 104, 226, 136), 16)
    _R(d, k, (58, 146, 198, 214), 34)
    _E(d, k, (80, 164, 120, 194), fill=0)
    _E(d, k, (136, 164, 176, 194), fill=0)

def _ic_bag(d, k):
    _E(d, k, (40, 82, 216, 242))
    _G(d, k, [(90, 92), (166, 92), (188, 44), (68, 44)])
    _R(d, k, (74, 28, 182, 54), 13)
    try:
        d.text((128 * k, 168 * k), "$", font=_font('black', int(120 * k * 0.9)), fill=0, anchor='mm')
    except Exception:
        pass

def _ic_smile(d, k):
    d.ellipse([v * k for v in (22, 22, 234, 234)], outline=255, width=14 * k)
    _E(d, k, (80, 88, 108, 126)); _E(d, k, (148, 88, 176, 126))
    d.arc([v * k for v in (68, 92, 188, 196)], 22, 158, fill=255, width=14 * k)

def _ic_skull(d, k):
    _skull(d, k, 128, 128, 1.0)

def _ic_info(d, k):
    d.ellipse([v * k for v in (20, 20, 236, 236)], outline=255, width=14 * k)
    _E(d, k, (114, 58, 142, 86)); _R(d, k, (114, 104, 142, 192), 10)

def _ic_star(d, k):
    _G(d, k, _star_pts(128, 134, 114, 48))

def _ic_warn(d, k):
    _G(d, k, [(128, 26), (240, 214), (16, 214)])
    for x, y in ((128, 38), (228, 206), (28, 206)):
        _E(d, k, (x - 14, y - 14, x + 14, y + 14))
    _R(d, k, (115, 92, 141, 156), 10, fill=0)
    _E(d, k, (115, 170, 141, 196), fill=0)

def _ic_person(d, k):
    _E(d, k, (80, 30, 176, 126)); d.pieslice([v * k for v in (30, 138, 226, 334)], 180, 360, fill=255)

def _ic_noshield(d, k):
    _shield(d, k, 1.0); _shield(d, k, 0.8, fill=0)
    _L(d, k, [(48, 46), (208, 214)], 24, fill=0)
    _L(d, k, [(48, 46), (208, 214)], 12, fill=255)

def _ic_medal(d, k):
    d.ellipse([v * k for v in (20, 20, 236, 236)], outline=255, width=16 * k)
    _G(d, k, _star_pts(128, 134, 70, 29))

def _ic_shieldcheck(d, k):
    _shield(d, k, 1.0)
    _L(d, k, [(80, 126), (112, 160), (178, 90)], 22, fill=0)

def _ic_sealcheck(d, k):
    _E(d, k, (36, 36, 220, 220))
    for i in range(12):
        a = i * math.pi / 6
        cx, cy = 128 + 88 * math.cos(a), 128 + 88 * math.sin(a)
        _E(d, k, (cx - 30, cy - 30, cx + 30, cy + 30))
    _L(d, k, [(78, 130), (113, 166), (180, 92)], 22, fill=0)

def _ic_shield_ok(d, k):
    _shield(d, k, 1.0); _shield(d, k, 0.82, fill=0)
    _L(d, k, [(84, 128), (114, 158), (172, 94)], 18)

def _ic_shield_skull(d, k):
    _shield(d, k, 1.0); _shield(d, k, 0.82, fill=0)
    _skull(d, k, 128, 124, 0.5)

def _ic_shield_warn(d, k):
    _shield(d, k, 1.0); _shield(d, k, 0.82, fill=0)
    _R(d, k, (116, 70, 140, 138), 10)
    _E(d, k, (116, 152, 140, 176))

def _ic_shield_person(d, k):
    _shield(d, k, 1.0); _shield(d, k, 0.82, fill=0)
    _E(d, k, (102, 66, 154, 118)); d.pieslice([v * k for v in (78, 124, 178, 224)], 180, 360, fill=255)

def _ic_shield_star(d, k):
    _shield(d, k, 1.0); _shield(d, k, 0.82, fill=0)
    _G(d, k, _star_pts(128, 134, 52, 22))

_ICONS = {
    'tg': _ic_tg, 'report': _ic_report, 'victims': _ic_victims, 'scam': _ic_scam, 'bag': _ic_bag,
    'smile': _ic_smile, 'skull': _ic_skull, 'info': _ic_info, 'star': _ic_star, 'warn': _ic_warn,
    'person': _ic_person, 'noshield': _ic_noshield, 'medal': _ic_medal, 'shieldcheck': _ic_shieldcheck,
    'sealcheck': _ic_sealcheck, 'shield_ok': _ic_shield_ok, 'shield_skull': _ic_shield_skull,
    'shield_warn': _ic_shield_warn, 'shield_person': _ic_shield_person, 'shield_star': _ic_shield_star,
}

@functools.lru_cache(maxsize=64)
def _icon_base(name):
    k = 3
    im = Image.new('L', (256 * k, 256 * k), 0)
    _ICONS[name](ImageDraw.Draw(im), k)
    return im.resize((256, 256), Image.LANCZOS)

@functools.lru_cache(maxsize=256)
def _icon_mask(name, size):
    return _icon_base(name).resize((size, size), Image.LANCZOS)

def _icon(img, name, cx, cy, size, fill, alpha=1.0):
    sz = _s(size)
    _paste_mask(img, _icon_mask(name, sz), (_s(cx) - sz // 2, _s(cy) - sz // 2), fill, alpha)

def _powered_pill(img, cx, cy, ring, border, bg=(12, 4, 6), text_col=(255, 255, 255), h=44, fs=19):
    txt = "Powered by @fraudswatchlist"
    font = _font('medium', _s(fs))
    tw = _tlen(font, txt) / CARD_S
    w = tw + 52 + h
    x0, x1 = cx - w / 2, cx + w / 2
    _rrect(img, x0, cy - h / 2, x1, cy + h / 2, h / 2, bg, border=border, bw=1.6)
    lg = _s(h + 14)
    lg_img = _logo(lg)
    img.paste(lg_img, (_s(x0) - _s(8), _s(cy) - lg // 2), lg_img)
    _pd = ImageDraw.Draw(img)
    _tx = _s(x0 + h + 14)
    _pd.text((_tx, _s(cy)), "Powered by ", font=font, fill=text_col, anchor='lm')
    _pd.text((_tx + _tlen(font, "Powered by "), _s(cy)), "@fraudswatchlist", font=font, fill=(235, 40, 48), anchor='lm')


                                          
def _T(**kw):
    return kw

THEMES = {
    'scammer': _T(
        main=(255, 59, 59), main2=(176, 22, 28), tint=(255, 214, 214), dim=(150, 26, 26), border=(140, 24, 24),
        glow=(84, 0, 0), box_top=(38, 12, 12), box_bot=(18, 7, 7), box_border=(72, 24, 24),
        alert_top=(42, 13, 13), alert_bot=(28, 9, 9), alert_border=(128, 30, 30),
        badge=((248, 74, 74), (168, 18, 24)), badge_text="SCAMMER", badge_icon='warn', badge_fg=(255, 255, 255),
        alert_icon='skull', wm='shield_skull',
        lines=[[("This account has been flagged as", 0)], [("a ", 0), ("confirmed scammer", 1), (".", 0)]],
        boxes=[("Reports", 'report'), ("Victims", 'victims'), ("Total Scammed", 'bag')]),
    'resolved': _T(
        main=(236, 188, 80), main2=(164, 116, 30), tint=(248, 230, 176), dim=(146, 110, 36), border=(126, 96, 32),
        glow=(72, 50, 8), box_top=(32, 26, 10), box_bot=(16, 13, 6), box_border=(76, 60, 24),
        alert_top=(38, 30, 10), alert_bot=(26, 20, 8), alert_border=(136, 104, 36),
        badge=((240, 196, 88), (168, 120, 32)), badge_text="RESOLVED", badge_icon='noshield', badge_fg=(255, 255, 255),
        alert_icon='info', wm='noshield',
        lines=[[("This account was previously flagged as a ", 0), ("scammer", 1), (" but the ", 0), ("appeal was", 1)],
               [("accepted", 1), (". The case has been ", 0), ("resolved", 1), (".", 0)]],
        boxes=[("Reports", 'report'), ("Scams", 'scam'), ("Status", 'smile')]),
    'clean': _T(
        main=(214, 214, 220), main2=(120, 120, 130), tint=(238, 238, 244), dim=(112, 112, 120), border=(92, 92, 98),
        glow=(48, 48, 54), box_top=(32, 32, 34), box_bot=(18, 18, 20), box_border=(62, 62, 66),
        alert_top=(30, 30, 32), alert_bot=(21, 21, 23), alert_border=(88, 88, 94),
        badge=((232, 232, 236), (152, 152, 160)), badge_text="NON-SCAMMER", badge_icon='person', badge_fg=(24, 24, 28),
        alert_icon='info', wm='shield_person',
        lines=[[("This account has not been flagged.", 0)], [("No suspicious activity found.", 1)]],
        boxes=[("Reports", 'report'), ("Victims", 'victims'), ("Status", 'smile')]),
    'reputable': _T(
        main=(74, 104, 255), main2=(38, 58, 200), tint=(208, 218, 255), dim=(40, 60, 156), border=(46, 66, 176),
        glow=(10, 26, 96), box_top=(14, 18, 42), box_bot=(8, 10, 24), box_border=(38, 50, 104),
        alert_top=(18, 24, 56), alert_bot=(11, 15, 36), alert_border=(52, 72, 196),
        badge=((78, 108, 255), (40, 58, 204)), badge_text="REPUTABLE", badge_icon='medal', badge_fg=(255, 255, 255),
        alert_icon='star', wm='shield_star',
        lines=[[("Vouched for by the community.", 0)]],
        boxes=[("Reports", 'report'), ("Scams", 'scam'), ("Status", 'smile')]),
    'verified': _T(
        main=(36, 204, 98), main2=(18, 134, 64), tint=(212, 255, 228), dim=(22, 116, 54), border=(30, 164, 74),
        glow=(0, 74, 24), alert_top=(11, 38, 22), alert_bot=(8, 26, 15), alert_border=(30, 154, 72),
        badge=((44, 210, 104), (20, 144, 68)), badge_text="VERIFIED", badge_icon='shieldcheck', badge_fg=(255, 255, 255),
        alert_icon='sealcheck', wm='shield_ok',
        lines=[[("This account has been ", 0), ("scam-checked", 1)], [("and ", 0), ("verified", 1), (" as safe.", 0)]]),
}

def _bg(W, H, T, glows):
    img = Image.new('RGB', (_s(W), _s(H)), (5, 5, 7))
    for cx, cy, r, st in glows:
        _glow(img, cx, cy, r, T['glow'], st)
    return img

def _border(img, color, w=2):
    ImageDraw.Draw(img).rectangle([0, 0, img.width - 1, img.height - 1], outline=color, width=_s(w))

def _badge(img, T, x0, y0, x1, y1, fs=28):
    _rrect(img, x0, y0, x1, y1, (y1 - y0) / 2, T['badge'], border=T['tint'], bw=1.4)
    isz = 34
    avail = (x1 - x0) - 36 - isz - 10
    px = _fit_size('bold', T['badge_text'], fs, avail, minimum=14)
    font = _font('bold', px)
    tw = _tlen(font, T['badge_text']) / CARD_S
    total = isz + 10 + tw
    sx = x0 + ((x1 - x0) - total) / 2
    cy = (y0 + y1) / 2
    _icon(img, T['badge_icon'], sx + isz / 2, cy, isz, T['badge_fg'])
    ImageDraw.Draw(img).text((_s(sx + isz + 10), _s(cy)), T['badge_text'], font=font, fill=T['badge_fg'], anchor='lm')

def _alert_pill(img, T, x0, y0, x1, y1, text_x, line_ys, fs=20, icon_d=66):
    h = y1 - y0
    _rrect(img, x0, y0, x1, y1, h / 2, (T['alert_top'], T['alert_bot']), border=T['alert_border'], bw=1.8)
    icx, icy = x0 + 9 + icon_d / 2, (y0 + y1) / 2
    _circle(img, icx, icy, icon_d, (T['tint'], T['main2']) if False else (T['main'], T['main2']))
    _icon(img, T['alert_icon'], icx, icy, icon_d * 0.52, (255, 255, 255))
    avail = x1 - text_x - 28
    fs_eff = fs
    while fs_eff > 12 and max(sum(_tlen(_font('medium', _s(fs_eff)), t) for t, _a in line) / CARD_S for line in T['lines']) > avail:
        fs_eff -= 1
    for line, y in zip(T['lines'], line_ys):
        _segments(img, text_x, y, line, 'medium', fs_eff, (255, 255, 255), T['tint'] if T is not THEMES['clean'] else (124, 124, 132))

def _avatar(img, avatar_bytes, x, y, d, T):
    dp = _s(d)
    av = None
    if avatar_bytes:
        try:
            av = ImageOps.fit(Image.open(io.BytesIO(avatar_bytes)).convert('RGB'), (dp, dp), Image.LANCZOS)
        except Exception:
            av = None
    ring = 6
    _circle(img, x + d / 2, y + d / 2, d + ring * 2 + 4, (T['tint'], T['main']) if False else (T['main'], T['main2']))
    _circle(img, x + d / 2, y + d / 2, d + 4, (4, 4, 6))
    if av is None:
        av = _vgrad((dp, dp), T['box_top'] if 'box_top' in T else T['alert_top'], T['box_bot'] if 'box_bot' in T else T['alert_bot'])
        ph = Image.new('RGB', (dp, dp))
        ph.paste(av)
        _paste_mask(ph, _icon_mask('person', int(dp * 0.5)), (int(dp * 0.25), int(dp * 0.22)), T['dim'])
        av = ph
    img.paste(av, (_s(x), _s(y)), _circle_mask(dp))

def _tg_badge(img, cx, cy, d, T):
    _circle(img, cx, cy, d, (T['main'], T['main2']))
    _icon(img, 'tg', cx - 1, cy, d * 0.58, (255, 255, 255))

                                                                                         
@functools.lru_cache(maxsize=8)
def _profile_base(key):
    T = THEMES[key]
    img = _bg(1280, 730, T, [(0, 730, 560, 1.0), (1280, 0, 520, 0.85), (1280, 730, 420, 0.45), (0, 0, 300, 0.25)])
    _icon(img, T['wm'], 1010, 270, 470, T['main'], alpha=0.085)
    _border(img, T['border'], 2)

    d = ImageDraw.Draw(img)
    d.text((_s(428), _s(84)), "USERNAME", font=_font('bold', _s(20)), fill=T['main'], anchor='lm')
    d.text((_s(428), _s(193)), "DISPLAY NAME", font=_font('bold', _s(20)), fill=T['main'], anchor='lm')

    _badge(img, T, 968, 77, 1199, 141)
    n = len(T['lines'])
    _alert_pill(img, T, 428, 299, 1199, 380, 523, [340] if n == 1 else [328, 354], fs=20)

    boxes = [(82, 427), (468, 813), (853, 1199)]
    for (x0, x1), (label, icon) in zip(boxes, T['boxes']):
        _rrect(img, x0, 430, x1, 638, 40, (T['box_top'], T['box_bot']), border=T['box_border'], bw=1.8)
        cx = (x0 + x1) / 2
        _icon(img, icon, cx, 472, 50, (T['tint'], T['main']))
        ImageDraw.Draw(img).text((_s(cx), _s(520)), label, font=_font('medium', _s(26)), fill=(255, 255, 255), anchor='mm')

    _powered_pill(img, 640, 683, T['main'], T['border'], h=40, fs=18)
    return img

def _render_profile(key, username, display_name, avatar_bytes, values):
    T = THEMES[key]
    img = _profile_base(key).copy()
    _avatar(img, avatar_bytes, 82, 76, 300, T)

    _tg_badge(img, 448, 133, 42, T)
    _text(img, 482, 133, f"@{username}", 'black', 54, (( 255, 255, 255), T['tint']), maxw=470, minimum=24)
    dn = display_name if len(display_name) <= 40 else display_name[:38] + "…"
    _text(img, 428, 240, dn, 'bold', 56, ((255, 255, 255), T['tint']), maxw=760, minimum=26)

    centers = [254.5, 640.5, 1026]
    for i, (cx, val) in enumerate(zip(centers, values)):
        accent = (i == 2 and key in ('scammer', 'resolved', 'reputable')) or (i == 2 and key == 'clean')
        if i == 2:
            fill = ((T['tint'], T['main']) if key != 'clean' else ((232, 232, 238), (128, 128, 136)))
            _text(img, cx, 584, str(val), 'black', 72, fill, align='c', maxw=290, minimum=30)
        else:
            _text(img, cx, 584, str(val), 'black', 82, ((255, 255, 255), (214, 214, 222)), align='c', maxw=290, minimum=36)
    return img

                                                 
@functools.lru_cache(maxsize=1)
def _verified_base():
    T = THEMES['verified']
    img = _bg(1280, 516, T, [(0, 516, 520, 1.0), (1280, 0, 520, 0.9), (1280, 516, 380, 0.45)])
    _icon(img, T['wm'], 640, 270, 470, T['main'], alpha=0.07)
    _border(img, T['border'], 2)
    d = ImageDraw.Draw(img)
    d.text((_s(427), _s(139)), "USERNAME", font=_font('bold', _s(21)), fill=T['main'], anchor='lm')
    d.text((_s(427), _s(247)), "DISPLAY NAME", font=_font('bold', _s(21)), fill=T['main'], anchor='lm')
    _badge(img, T, 993, 133, 1199, 196, fs=27)
    _alert_pill(img, T, 427, 346, 930, 436, 536, [378, 406], fs=23, icon_d=76)
    _powered_pill(img, 640, 72, T['main'], T['border'], bg=(10, 14, 11), h=42, fs=19)
    return img

def _render_verified(username, display_name, avatar_bytes):
    T = THEMES['verified']
    img = _verified_base().copy()
    _avatar(img, avatar_bytes, 84, 132, 296, T)
    _tg_badge(img, 448, 190, 44, T)
    _text(img, 484, 190, f"@{username}", 'black', 56, ((255, 255, 255), T['tint']), maxw=470, minimum=24)
    dn = display_name if len(display_name) <= 40 else display_name[:38] + "…"
    _text(img, 427, 296, dn, 'bold', 58, ((255, 255, 255), T['tint']), maxw=760, minimum=26)
    return img

                                              
_MAP_POLYS = [
    [(100, 120), (250, 90), (330, 130), (350, 200), (300, 260), (250, 300), (210, 270), (150, 220), (100, 180)],
    [(260, 320), (340, 330), (380, 400), (350, 500), (300, 580), (270, 480), (250, 400)],
    [(560, 110), (680, 100), (700, 160), (640, 200), (570, 180)],
    [(570, 215), (680, 210), (720, 300), (690, 420), (630, 480), (590, 380), (560, 280)],
    [(700, 100), (900, 80), (1100, 130), (1150, 220), (1040, 290), (900, 250), (800, 230), (720, 200)],
    [(960, 420), (1100, 410), (1140, 480), (1050, 530), (970, 500)],
]

@functools.lru_cache(maxsize=1)
def _stats_base():
    W, H = 1280, 720
    img = Image.new('RGB', (_s(W), _s(H)), (6, 3, 5))
    red = (78, 0, 8)
    for cx, cy, r, st in [(0, 0, 520, 0.9), (1280, 0, 520, 0.9), (0, 720, 520, 0.9), (1280, 720, 520, 0.9), (640, 380, 420, 0.22)]:
        _glow(img, cx, cy, r, red, st)

                      
    mm = Image.new('L', (W, H), 0)
    md = ImageDraw.Draw(mm)
    for poly in _MAP_POLYS:
        md.polygon(poly, fill=255)
    d = ImageDraw.Draw(img)
    step = 13
    for gy in range(20, H - 20, step):
        for gx in range(20, W - 20, step):
            if mm.getpixel((gx, gy)) > 0:
                d.ellipse([_s(gx), _s(gy), _s(gx) + _s(2.6), _s(gy) + _s(2.6)], fill=(92, 18, 24))
    _border(img, (178, 20, 28), 2)

    cards = [
        (101, 452, (12, 46, 28), (6, 22, 14), (22, 84, 50), 'shield_ok', ((124, 244, 176), (30, 172, 92)), "VERIFIED REPORTS", (104, 168, 130)),
        (466, 817, (46, 10, 13), (24, 6, 8), (92, 20, 26), 'shield_skull', ((255, 120, 120), (200, 30, 36)), "SCAMMERS FLAGGED", (186, 92, 100)),
        (828, 1180, (36, 12, 60), (18, 6, 34), (72, 26, 108), 'shield_warn', ((216, 150, 252), (142, 62, 214)), "TOTAL SCAM REPORTS", (158, 110, 196)),
    ]
    for x0, x1, top, bot, bd, icon, icol, label, lcol in cards:
        _rrect(img, x0, 173, x1, 438, 62, (top, bot), border=bd, bw=1.8)
        cx = (x0 + x1) / 2
        _icon(img, icon, cx, 244, 70, icol)
        ImageDraw.Draw(img).text((_s(cx), _s(382)), label, font=_font('medium', _s(20)), fill=lcol, anchor='mm')

    _rrect(img, 101, 448, 1180, 602, 54, ((38, 8, 11), (20, 5, 7)), border=(88, 18, 22), bw=1.8)
    ImageDraw.Draw(img).text((_s(158), _s(562)), "LOST TO SCAMS", font=_font('medium', _s(20)), fill=(170, 66, 74), anchor='lm')
    _icon(img, 'bag', 1100, 526, 70, ((255, 120, 120), (200, 30, 36)))

    _powered_pill(img, 640, 100, (255, 51, 51), (84, 18, 24), h=48, fs=22)
    ImageDraw.Draw(img).text((_s(640), _s(641)), "See it. Avoid it. Don't get scammed.", font=_font('medium', _s(25)), fill=(238, 238, 242), anchor='mm')
    return img

def generate_stats_card(verified_reports, scammers_flagged, total_reports, lost_amount):
    img = _stats_base().copy()
    specs = [(276.5, verified_reports, ((140, 250, 190), (36, 180, 98))),
             (641.5, scammers_flagged, ((255, 130, 130), (206, 34, 40))),
             (1004, total_reports, ((222, 160, 254), (148, 66, 220)))]
    for cx, val, col in specs:
        _text(img, cx, 322, f"{int(val):,}", 'black', 74, col, align='c', maxw=300, minimum=30)
    _text(img, 156, 514, f"${int(lost_amount):,}", 'black', 66, ((255, 126, 126), (206, 34, 40)), maxw=780, minimum=30)
    return _png(img)

def _png(img):
    b = io.BytesIO()
    img.save(b, format='PNG', compress_level=3)
    return b.getvalue()

def generate_profile_card(user_id, username, display_name, reports, victims, status_text, is_scammer, is_resolved=False, avatar_bytes=None, badge=None, lost_amount=0):
    """Card types: scammer (red), resolved (gold), non-scammer (grey), reputable (blue), verified (green).
    A confirmed scammer always shows the red card, even if a badge exists."""
    username = str(username).lstrip("@")
    if is_scammer:
        return _png(_render_profile('scammer', username, display_name, avatar_bytes, [reports, victims, f"${int(lost_amount):,}"]))
    if badge == 'verified':
        return _png(_render_verified(username, display_name, avatar_bytes))
    if badge == 'reputable':
        return _png(_render_profile('reputable', username, display_name, avatar_bytes, [reports, 0, "Reputable"]))
    if is_resolved:
        return _png(_render_profile('resolved', username, display_name, avatar_bytes, [reports, 0, "Resolved"]))
    return _png(_render_profile('clean', username, display_name, avatar_bytes, [reports, victims, "Not flagged"]))

def _parse_amount(val):
    m = re.search(r'\d[\d,]*(?:\.\d+)?', str(val or ""))
    if not m:
        return 0
    try:
        return int(float(m.group(0).replace(",", "")))
    except Exception:
        return 0

_stats_cache = {"t": 0, "key": None, "img": None}

def generate_stats_card_cached(*args):
    now = time.time()
    if _stats_cache["key"] == args and now - _stats_cache["t"] < 30:
        return _stats_cache["img"]
    img = generate_stats_card(*args)
    _stats_cache.update({"t": now, "key": args, "img": img})
    return img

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
    
    send_with_image(cid, START_IMAGE_URL, caption_text, reply_markup=markup)

# ---------------- Scammer index + background auto-ban ----------------
ban_pool = ThreadPoolExecutor(max_workers=8)
_index = {"t": 0, "ids": {}, "names": {}}
_index_lock = threading.Lock()
_ban_lock = threading.Lock()
_banning = set()
_known_groups = set()

def scam_index(force=False):
    """Approved scammers in memory: ({user_id: proof_link}, {username: proof_link})."""
    with _index_lock:
        if force or time.time() - _index["t"] > 30:
            conn = get_db()
            cur = conn.cursor()
            cur.execute("SELECT target, target_id, proof_link FROM reports WHERE status = 'Approved'")
            rows = cur.fetchall()
            conn.close()
            ids, names = {}, {}
            for target, tid, link in rows:
                target, tid = str(target or "").strip(), str(tid or "").strip()
                if tid.isdigit():
                    ids[tid] = link
                elif target.isdigit():
                    ids[target] = link
                else:
                    name = target.lstrip("@").lower()
                    if name and name not in ("n/a", "unknown", "none"):
                        names[name] = link
            _index.update({"t": time.time(), "ids": ids, "names": names})
        return _index["ids"], _index["names"]

def find_scam(user_id, username=""):
    """(True, proof_link) if this account is an approved scammer."""
    ids, names = scam_index()
    if str(user_id) in ids:
        return True, ids[str(user_id)]
    name = (username or "").lower()
    if name and name in names:
        return True, names[name]
    return False, None

def save_group(group_id):
    if group_id in _known_groups:
        return
    try:
        conn = get_db()
        conn.execute("INSERT OR IGNORE INTO groups (group_id) VALUES (?)", (group_id,))
        conn.commit()
        conn.close()
        _known_groups.add(group_id)
    except Exception as e:
        print("save_group error:", e)

def all_groups():
    conn = get_db()
    cur = conn.cursor()
    cur.execute("SELECT group_id FROM groups")
    rows = cur.fetchall()
    conn.close()
    return [r[0] for r in rows]

def tg_call(fn, *args, **kwargs):
    """Telegram call that waits and retries on flood limit (429)."""
    for _ in range(3):
        try:
            return fn(*args, **kwargs)
        except ApiTelegramException as e:
            if e.error_code != 429:
                raise
            time.sleep(e.result_json.get("parameters", {}).get("retry_after", 3) + 1)
    return fn(*args, **kwargs)

def ban_and_announce(group_id, user_id, username, proof_link, joined=False):
    """Ban one scammer in one group and send the alert. Returns 'banned', 'admin' or None."""
    key = (group_id, str(user_id))
    with _ban_lock:
        if key in _banning:
            return None
        _banning.add(key)
    try:
        member = tg_call(bot.get_chat_member, group_id, int(user_id))
        if member.status in ('left', 'kicked'):
            return None
        if member.status in ('administrator', 'creator'):
            return 'admin'
        username = member.user.username or username or ""
        tg_call(bot.ban_chat_member, group_id, int(user_id))

        conn = get_db()
        conn.execute("INSERT OR REPLACE INTO banned_logs (group_id, user_id, username) VALUES (?, ?, ?)",
                     (group_id, str(user_id), username))
        conn.commit()
        conn.close()

        shown = f"@{username}" if username else "@N/A"
        text = f"❌ Scammer {shown} [{user_id}] has been BANNED!\n\nPosted on @{MAIN_CHANNEL_USERNAME}"
        b = InlineKeyboardMarkup()
        b.add(InlineKeyboardButton("View Report", url=proof_link or f"https://t.me/{MAIN_CHANNEL_USERNAME}"))
        if joined:
            text = f"{shown} ({user_id}) has been marked as a scammer and banned from this group."
            b = InlineKeyboardMarkup(row_width=1)
            b.add(InlineKeyboardButton("View Proof", url=f"https://t.me/{MAIN_CHANNEL_USERNAME}", **{"style": "primary"}))
        tg_call(send_with_image, group_id, AVOID_IMAGE_URL, text, reply_markup=b)
        return 'banned'
    except Exception:
        return None
    finally:
        with _ban_lock:
            _banning.discard(key)

def ban_everywhere(user_id, username, proof_link):
    for gid in all_groups():
        ban_pool.submit(ban_and_announce, gid, user_id, username, proof_link)

def sweep_group(group_id):
    """Check every approved scammer ID against one group. Returns (banned, admin_ids)."""
    ids, _ = scam_index()
    banned, admins = 0, []
    for uid, link in list(ids.items()):
        result = ban_and_announce(group_id, uid, "", link)
        if result == 'banned':
            banned += 1
        elif result == 'admin':
            admins.append(uid)
        time.sleep(0.05)
    return banned, admins

def sweep_all_groups():
    for gid in all_groups():
        try:
            me = tg_call(bot.get_chat_member, gid, BOT_ID)
            if me.status in ('administrator', 'creator'):
                sweep_group(gid)
        except Exception:
            continue

def watch_messages(messages):
    """Runs on every incoming message: saves the group and bans a scammer the moment they appear."""
    for m in messages:
        try:
            if m.chat.type not in ('group', 'supergroup'):
                continue
            save_group(m.chat.id)
            for u in [m.from_user] + list(m.new_chat_members or []):
                if not u or u.is_bot:
                    continue
                hit, link = find_scam(u.id, u.username)
                if hit:
                    joined = u in (m.new_chat_members or [])
                    ban_pool.submit(ban_and_announce, m.chat.id, u.id, u.username, link, joined)
        except Exception as e:
            print("watch error:", e)

bot.set_update_listener(watch_messages)

@bot.my_chat_member_handler()
def bot_membership_changed(update):
    if update.chat.type not in ('group', 'supergroup'):
        return
    status = update.new_chat_member.status
    if status in ('left', 'kicked'):
        _known_groups.discard(update.chat.id)
        conn = get_db()
        conn.execute("DELETE FROM groups WHERE group_id = ?", (update.chat.id,))
        conn.commit()
        conn.close()
        return
    save_group(update.chat.id)
    if status == 'administrator':
        threading.Thread(target=sweep_group, args=(update.chat.id,), daemon=True).start()

@bot.chat_member_handler()
def member_changed(update):
    u = update.new_chat_member.user
    if update.chat.type in ('group', 'supergroup') and update.new_chat_member.status in ('member', 'restricted'):
        save_group(update.chat.id)
        hit, link = find_scam(u.id, u.username)
        if hit:
            ban_pool.submit(ban_and_announce, update.chat.id, u.id, u.username, link, True)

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
        hit, link = find_scam(cid, u_name)
        scam_row = (link,) if hit else None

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
                "target": "@N/A" if target_raw.isdigit() else (f"@{uname}" if uname != "N/A" else target_raw),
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
        cursor.execute("SELECT report_id FROM reports WHERE (target = ? OR target = ? OR target_id = ?) AND status = 'Approved'", (str(cid), f"@{u_name}", str(cid)))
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

@bot.message_handler(commands=['stats'])
def stats_cmd(msg):
    cid = msg.chat.id
    if msg.chat.type == "private" and is_user_banned(cid):
        bot.reply_to(msg, "❌ Your account is banned. You cannot use bot features.")
        return
    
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
    total_lost = 0
    for row in deal_rows:
        val = str(row[0]) if row[0] else "0"
        digits_only = "".join(filter(str.isdigit, val))
        if digits_only.isdigit():
            total_lost += int(digits_only)
            
    conn.close()

    if verified_reports == 0: verified_reports = 5163
    if scammers_flagged == 0: scammers_flagged = 4218
    if total_reports == 0: total_reports = 20261
    if total_lost == 0: total_lost = 2788821

    image_bytes = generate_stats_card_cached(verified_reports, scammers_flagged, total_reports, total_lost)
    try:
        bot.send_photo(cid, photo=image_bytes)
    except Exception:
        pass

@bot.message_handler(commands=['avoid'])
def avoid_cmd(msg):
    cid = msg.chat.id
    if msg.chat.type not in ['group', 'supergroup']:
        bot.reply_to(msg, "The /avoid command can only be used inside groups.")
        return

    try:
        bot_member = bot.get_chat_member(cid, bot.get_me().id)
        if bot_member.status not in ['administrator', 'creator']:
            bot.reply_to(msg, "<tg-emoji emoji-id='5210952531676504517'>❌</tg-emoji> I need to be an administrator in this group to scan and ban scammers using /avoid.")
            return
    except Exception:
        bot.reply_to(msg, "<tg-emoji emoji-id='5210952531676504517'>❌</tg-emoji> Failed to check my admin status in this group.")
        return

    conn = get_db()
    cursor = conn.cursor()
    cursor.execute("SELECT DISTINCT target_id, target FROM reports WHERE status = 'Approved'")
    approved_scammers = cursor.fetchall()
    conn.close()

    if not approved_scammers:
        sent = send_with_image(cid, AVOID_IMAGE_URL, "<tg-emoji emoji-id='5206607081334906820'>✔️</tg-emoji> Clean! No approved scammers found in the database.")
        def delete_later():
            time.sleep(5)
            try: bot.delete_message(cid, sent.message_id)
            except Exception: pass
        threading.Thread(target=delete_later, daemon=True).start()
        return

    banned_count = 0
    admin_scammers = []
    scanning_msg = bot.reply_to(msg, "<tg-emoji emoji-id='5231012545799666522'>🔍</tg-emoji> Scanning group members for scammers...")

    for target_id, target_name in approved_scammers:
        if not target_id or target_id == 'Unknown':
            continue
        try:
            lookup_val = int(target_id) if str(target_id).isdigit() else str(target_id).replace("@", "").strip()
            member = bot.get_chat_member(cid, lookup_val)
            if member.status in ['left', 'kicked']:
                continue
            
            if member.status in ['administrator', 'creator']:
                display_name = f"@{member.user.username}" if member.user.username else (member.user.first_name or target_name)
                profile_link = f"<a href='tg://user?id={member.user.id}'>{display_name}</a>"
                admin_scammers.append(profile_link)
            else:
                bot.ban_chat_member(cid, member.user.id)
                banned_count += 1
                conn = get_db()
                cursor = conn.cursor()
                cursor.execute("INSERT OR REPLACE INTO banned_logs (group_id, user_id, username) VALUES (?, ?, ?)", 
                               (cid, str(member.user.id), member.user.username or ""))
                conn.commit()
                conn.close()
        except Exception:
            continue

    try: bot.delete_message(cid, scanning_msg.message_id)
    except Exception: pass

    if banned_count == 0 and not admin_scammers:
        sent = send_with_image(cid, AVOID_IMAGE_URL, "<tg-emoji emoji-id='5206607081334906820'>✔️</tg-emoji> No approved scammers were found present in this group.")
        def delete_later():
            time.sleep(5)
            try: bot.delete_message(cid, sent.message_id)
            except Exception: pass
        threading.Thread(target=delete_later, daemon=True).start()
    elif banned_count > 0 and not admin_scammers:
        send_with_image(cid, AVOID_IMAGE_URL, f"<tg-emoji emoji-id='5206607081334906820'>✔️</tg-emoji> Scan complete! Successfully banned <b>{banned_count}</b> scammer(s) from this group.")
    elif banned_count > 0 and admin_scammers:
        admins_list = "\n".join(admin_scammers)
        send_with_image(cid, AVOID_IMAGE_URL, f"<tg-emoji emoji-id='5206607081334906820'>✔️</tg-emoji> Scan complete! Banned <b>{banned_count}</b> scammer(s).\n\n<tg-emoji emoji-id='5447644880824181073'>⚠️</tg-emoji> <i>Note: The following scammer(s) could not be removed because they are group administrators:</i>\n{admins_list}")
    elif banned_count == 0 and admin_scammers:
        admins_list = "\n".join(admin_scammers)
        send_with_image(cid, AVOID_IMAGE_URL, f"<tg-emoji emoji-id='5447644880824181073'>⚠️</tg-emoji> Scan complete! No regular scammers found, but the following scammer(s) were detected as group administrators and could not be removed:\n{admins_list}")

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
        cursor.execute("SELECT target_id FROM reports WHERE target IN (%s) AND status = 'Approved' AND target_id GLOB '[0-9]*'" % ",".join("?" * len(name_vals)), name_vals)
        row = cursor.fetchone()
        if row:
            target_id = str(row[0])

                   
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

                                                                         
    cursor.execute("UPDATE reports SET status = 'Overturned' WHERE status = 'Approved' AND (target_id = ? OR target IN (%s))" % ",".join("?" * len(name_vals)), [target_id] + name_vals)
    scam_cleared = cursor.rowcount

                              
    cursor.execute("CREATE TABLE IF NOT EXISTS banned_reporters (user_id TEXT PRIMARY KEY)")
    cursor.execute("DELETE FROM banned_reporters WHERE user_id = ?", (target_id,))
    bot_ban_removed = cursor.rowcount

    if target_id.isdigit() and scam_cleared:
        cursor.execute("INSERT OR REPLACE INTO resolved_appeals (user_id, resolved_at) VALUES (?, CURRENT_TIMESTAMP)", (target_id,))
    conn.commit()
    conn.close()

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

def build_card_data(raw_target):
    """Everything needed to draw a profile card. Returns None if the target is not a real user
    (channel / group / nothing found). Used by /check, /lookup, /pick and @bot mentions."""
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
    if uid and uid != "Unknown":
        ids.add(uid)

    name_vals = list(names) + [f"@{n}" for n in names]
    id_vals = list(ids)
    q = "SELECT reporter_id, status, deal_value FROM reports WHERE (target IN (%s) OR target_id IN (%s))" % (
        ",".join("?" * len(name_vals)), ",".join("?" * len(id_vals)))

    conn = get_db()
    cursor = conn.cursor()
    cursor.execute(q, name_vals + id_vals)
    rows = cursor.fetchall()
    cursor.execute("SELECT resolved_at FROM resolved_appeals WHERE user_id = ?", (uid,))
    res_row = cursor.fetchone()
    conn.close()

    total_reports = len(rows)
    approved = [r for r in rows if str(r[1]) == "Approved"]
    approved_reports = len(approved)
    victims = len({str(r[0]) for r in approved})
    lost_amount = sum(_parse_amount(r[2]) for r in approved)

    is_scammer = approved_reports > 0
    is_resolved = False
    if res_row and not is_scammer:
        try:
            rdate = datetime.strptime(res_row[0], "%Y-%m-%d %H:%M:%S")
            if datetime.utcnow() - rdate < timedelta(days=90):
                is_resolved = True
        except Exception:
            pass

    badge = get_badge(uid, aliases) if (uid and uid != "Unknown") else None

                                                                                              
    if res["kind"] == "unknown" and not target_clean.isdigit() and total_reports == 0 and not badge:
        return None

    return {
        "uid": uid, "uname": uname, "dname": res["display_name"], "avatar": res["photo"],
        "total_reports": total_reports, "approved_reports": approved_reports,
        "victims": victims, "lost_amount": lost_amount,
        "is_scammer": is_scammer, "is_resolved": is_resolved, "badge": badge,
    }

def build_post_card(report_id, target_id, username):
    """Red SCAMMER card for the channel post, built only from this target's data."""
    tid = target_id if target_id.isdigit() else "-"
    name = f"@{username}".lower() if username else "-"
    conn = get_db()
    cur = conn.cursor()
    cur.execute("SELECT report_id, reporter_id, status, deal_value FROM reports WHERE target_id = ? OR LOWER(target) = ?", (tid, name))
    rows = cur.fetchall()
    conn.close()
    approved = [r for r in rows if r[2] == "Approved" or str(r[0]) == str(report_id)]
    _, _, dname, avatar = get_user_details_robust(target_id if target_id.isdigit() else username)
    return generate_profile_card(
        target_id, username or "N/A", dname, len(rows), len({str(r[1]) for r in approved}), "",
        True, avatar_bytes=avatar, lost_amount=sum(_parse_amount(r[3]) for r in approved))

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

    check_markup = InlineKeyboardMarkup(row_width=1)
    if uname != "N/A":
        check_markup.add(InlineKeyboardButton("View Profile", url=f"https://t.me/{uname.replace('@', '')}"))

    if is_check:
        target_ref = uname if uname != 'N/A' else uid
        if is_group:
            check_markup.add(InlineKeyboardButton("Report User", url=f"https://t.me/{BOT_USERNAME}?start=report_{target_ref}"))
        else:
            check_markup.add(InlineKeyboardButton("Report User", callback_data=f"rep_target_{target_ref}"))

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

@bot.callback_query_handler(func=lambda call: True)
def handle_callbacks(call):
    cid = call.message.chat.id
    mid = call.message.message_id
    data = call.data
    actor_id = call.from_user.id if call.from_user else cid

                                                           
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
        
        final_target_name = "@N/A" if target_name.isdigit() else (f"@{uname}" if uname != "N/A" else target_name)
        if target_name.isdigit():
            uid = target_name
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
            edit_menu(cid, mid, get_welcome_text(), get_main_inline_markup())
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
        hit, link = find_scam(cid, u_name)
        scam_row = (link,) if hit else None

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
                    bot.send_message(cid, text=restricted_text, reply_markup=markup, parse_mode='HTML')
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
        try: edit_menu(cid, mid, txt, get_back_menu_markup_edit())
        except Exception: pass
        return

    elif data == "inline_create_report":
        if is_user_banned(actor_id):
            bot.answer_callback_query(call.id, "You are banned.", show_alert=True)
            return

                                                                              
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
                        bot.send_message(cid, text=not_joined_text, reply_markup=main_markup, parse_mode='HTML')
                return
        except Exception:
            pass

                                                                   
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
            edit_menu(cid, mid, text, markup)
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

        # Lock the report first, so one report can only ever be posted once
        conn = get_db()
        cur = conn.cursor()
        cur.execute("UPDATE reports SET status = 'Posting' WHERE report_id = ? AND status = 'Pending review'", (report_id,))
        claimed = cur.rowcount
        conn.commit()
        cur.execute("SELECT target, target_id, proof_channel FROM reports WHERE report_id = ?", (report_id,))
        row = cur.fetchone()
        conn.close()

        if not claimed or not row:
            bot.answer_callback_query(call.id, "This report is already processed.", show_alert=True)
            return
        try: bot.answer_callback_query(call.id, "Posting...")
        except Exception: pass

        # Everything comes from this report's own DB row (never from memory of another report)
        target = str(row[0] or "").strip().lstrip("@")
        target_id = str(row[1] or "").strip() or "Unknown"
        proof_chan = row[2]
        if not proof_chan:  # reports submitted before this update
            found = re.findall(r"Proof:\s*(\S+)", call.message.text or "")
            proof_chan = found[-1] if found else f"https://t.me/{MAIN_CHANNEL_USERNAME}"
        if not proof_chan.startswith("http"):
            proof_chan = "https://" + proof_chan.lstrip("/")

        clean_uname = "" if target.lower() in ("n/a", "none", "unknown", "") or target.isdigit() else target
        formatted_target = f"@{clean_uname}" if clean_uname else "@N/A"
        public_text = f"❌ <b>User</b> {formatted_target} (<code>{target_id}</code>) <b>has been marked as a scammer.</b>"

        candidates = []
        if target_id.isdigit():
            candidates.append(f"tg://user?id={target_id}")
        if clean_uname:
            candidates.append(f"https://t.me/{clean_uname}")
        candidates.append(None)

        sent_message, last_err = None, None
        try:
            card_img = MAIN_POST_IMAGE_URL or build_post_card(report_id, target_id, clean_uname)
        except Exception as e:
            card_img, last_err, candidates = None, e, []
        for cand in candidates:
            try:
                sent_message = bot.send_photo(MAIN_CHANNEL_ID, photo=card_img, caption=public_text,
                                              reply_markup=get_channel_post_markup(cand, proof_chan))
                break
            except Exception as e:
                last_err = e

        conn = get_db()
        if sent_message is None:
            conn.execute("UPDATE reports SET status = 'Pending review' WHERE report_id = ?", (report_id,))
            conn.commit()
            conn.close()
            bot.send_message(cid, f"Error posting report #{report_id}: {html.escape(str(last_err))}")
            return
        post_url = f"https://t.me/{MAIN_CHANNEL_USERNAME}/{sent_message.message_id}"
        conn.execute("UPDATE reports SET status = 'Approved', proof_link = ? WHERE report_id = ?", (post_url, report_id))
        conn.commit()
        conn.close()
        scam_index(force=True)

        # remove Approve buttons immediately
        msg_text = getattr(call.message, 'html_text', call.message.text)
        if msg_text:
            try:
                bot.edit_message_text(msg_text + "\n\n<b>Status:</b> Approved <tg-emoji emoji-id='5206607081334906820'>✔️</tg-emoji>",
                                      chat_id=cid, message_id=mid, reply_markup=removal_markup(report_id))
            except Exception: pass

        if target_id.isdigit():
            ban_everywhere(target_id, clean_uname, post_url)
            try:
                if get_report_notifications(int(target_id)):
                    bot.send_message(int(target_id),
                        "<tg-emoji emoji-id='5420323339723881652'>⚠️</tg-emoji> <b>Report Approved Notification</b>\n\n"
                        "A scam report against you has been approved and published.\n"
                        f"<b>Report ID:</b> #{report_id}\n<b>Proof/Channel:</b> <a href='{post_url}'>View Post</a>")
            except Exception: pass

        b = InlineKeyboardMarkup(row_width=1)
        b.add(InlineKeyboardButton("View Report", url=post_url))
        try:
            bot.send_message(reporter_id,
                "<tg-emoji emoji-id='5206607081334906820'>✔️</tg-emoji> <b>Report Approved</b>\n\n"
                f"Your report against {formatted_target} is now live on @{MAIN_CHANNEL_USERNAME}.\n\n"
                "<b>Thanks for keeping the community safe.</b>", reply_markup=b)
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
                edit_channel_post(post_msg_id, removed_caption)
                conn_rm = get_db()
                conn_rm.execute("UPDATE reports SET status = 'Removed' WHERE report_id = ?", (report_id,))
                conn_rm.commit()
                conn_rm.close()
                bot.answer_callback_query(call.id, f"Report #{report_id} post successfully updated as removed.", show_alert=True)
            except Exception as e:
                bot.answer_callback_query(call.id, f"Failed to edit channel post: {e}", show_alert=True)
        else:
            conn = get_db()
            conn.execute("UPDATE reports SET status = 'Removed' WHERE report_id = ? AND status != 'Approved'", (report_id,))
            conn.commit()
            conn.close()
            try: bot.edit_message_reply_markup(chat_id=REVIEW_CHANNEL_ID, message_id=call.message.message_id, reply_markup=None)
            except Exception: pass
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
            InlineKeyboardButton("Ban User", callback_data=f"ban_usr_{reporter_id}_{report_id}", **{"style": "danger"})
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
        b.row(InlineKeyboardButton("Ban User", callback_data=f"ban_usr_{reporter_id}_{report_id}", **{"style": "danger"}))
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
            cursor.execute("SELECT group_id, username FROM banned_logs WHERE user_id = ? OR username = ?", (target_id, "-" if target_raw == "@N/A" else target_raw))
            for gid, guname in cursor.fetchall():
                try: bot.unban_chat_member(gid, int(target_id) if target_id.isdigit() else target_raw)
                except Exception: pass
            cursor.execute("DELETE FROM banned_logs WHERE user_id = ? OR username = ?", (target_id, "-" if target_raw == "@N/A" else target_raw))
            cursor.execute("UPDATE reports SET status = 'Overturned' WHERE report_id = ?", (report_id,))
            
            cursor.execute("SELECT COUNT(*) FROM reports WHERE (target_id = ? OR target = ? OR target = ?) AND status = 'Approved'", 
                           (str(target_id), "-" if str(target_raw) == "@N/A" else str(target_raw),
                            "-" if str(target_raw) == "@N/A" else f"@{str(target_raw).lstrip('@')}"))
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
                    edit_channel_post(post_msg_id, removed_caption)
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
 
@bot.message_handler(func=lambda msg: True, content_types=['text', 'photo', 'video', 'document'])
def handle_text_inputs(msg):
    cid = msg.chat.id
    if msg.chat.type != 'private':
        return

    if is_user_banned(cid):
        banned_reply = (
            "<tg-emoji emoji-id='5240241223632954241'>🚫</tg-emoji> <b>Account Banned</b>\n\n"
            "Your account is banned. You cannot use bot features."
        )
        bot.reply_to(msg, banned_reply, parse_mode='HTML')
        return

    u_name = msg.from_user.username if msg.from_user.username else ""
    hit, link = find_scam(cid, u_name)
    scam_row = (link,) if hit else None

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
            bot.send_message(cid, text=restricted_text, reply_markup=markup, parse_mode='HTML')
        else:
            cancel_txt = "Your report has been cancelled.\nClick the button below to create a new report."
            bot.send_message(cid, text=cancel_txt, reply_markup=get_main_inline_markup())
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
        cursor.execute("UPDATE reports SET status = 'Pending review', proof_channel = ? WHERE report_id = ?", (new_proof_link, report_id))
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
                InlineKeyboardButton("Ban User", callback_data=f"ban_usr_{cid}_{report_id}", **{"style": "danger"})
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

        if target_input.isdigit():
            final_target, uid = "@N/A", target_input
        else:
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
        cursor.execute("INSERT INTO reports (reporter_id, report_type, target, target_id, status, deal_value, proof_channel) VALUES (?, 'User Report', ?, ?, 'Pending review', ?, ?)", 
                       (cid, data.get('target', '@N/A'), data.get('target_id', 'Unknown'), data.get('deal_value', '0'), data.get('proof_channel')))
        report_data.pop(cid, None)
        conn.commit()
        current_report_id = cursor.lastrowid
        conn.close()
        
        b = InlineKeyboardMarkup(row_width=2)
        b.row(
            InlineKeyboardButton("Approve", callback_data=f"adm_app_{cid}_{current_report_id}", **{"style": "success"}),
            InlineKeyboardButton("Reject", callback_data=f"adm_rej_{cid}_{current_report_id}", **{"style": "danger"})
        )
        b.row(
            InlineKeyboardButton("Ban User", callback_data=f"ban_usr_{cid}_{current_report_id}", **{"style": "danger"})
        )
        review_msg = (
            f'<tg-emoji emoji-id="5395695537687123235">🚨</tg-emoji> <b>NEW REPORT #{current_report_id}</b>\n\n'
            f"<b>Reporter:</b> {rep_username} (<code>{cid}</code>)\n"
            f'<tg-emoji emoji-id="5240241223632954241">🚫</tg-emoji> Target: {data.get("target")} (<code>{data.get("target_id")}</code>)\n'
            f'<tg-emoji emoji-id="5197434882321567830">💵</tg-emoji> <b>Amount:</b> {data.get("deal_value", "N/A")}\n'
            f'<tg-emoji emoji-id="5206607081334906820">📝</tg-emoji> <b>Summary:</b> {html.escape(data.get("summary", "N/A"))}\n'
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
    scheduler.add_job(sweep_all_groups, 'interval', minutes=10, max_instances=1,
                      next_run_time=datetime.now(pytz.utc) + timedelta(seconds=20))
    scheduler.start()
    
    print("Bot is running with Auto-Promo (2h) and Broadcast enabled...")
    bot.infinity_polling(timeout=30, long_polling_timeout=25,
                         allowed_updates=["message", "callback_query", "channel_post", "my_chat_member", "chat_member"])
