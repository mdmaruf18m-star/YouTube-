"""
👑 Premium Video Bot  (v2)
- Telegram Premium (custom) emoji UI  — admin panel থেকে emoji সেট করা যায়
- Full admin panel (dashboard, users, VIP, broadcast, emoji manager, settings ...)
- Quality picker (360p–2160p + MP3), queue, progress bar
Only for videos you own or have permission to download.
"""
import os, re, io, csv, time, html, uuid, shutil, sqlite3, asyncio, logging, tempfile, threading
from pathlib import Path
from urllib.parse import urlparse
from datetime import datetime, timedelta, timezone

import yt_dlp
from aiohttp import web
from aiogram import Bot, Dispatcher, F, BaseMiddleware
from aiogram.client.default import DefaultBotProperties
from aiogram.client.session.aiohttp import AiohttpSession
from aiogram.client.telegram import TelegramAPIServer
from aiogram.enums import ParseMode
from aiogram.exceptions import TelegramBadRequest, TelegramForbiddenError, TelegramRetryAfter
from aiogram.filters import Command, CommandStart
from aiogram.types import (Message, CallbackQuery, InlineKeyboardMarkup, InlineKeyboardButton,
                           FSInputFile, BufferedInputFile, BotCommand, BotCommandScopeChat, ErrorEvent)

# ───────────────────────── CONFIG ─────────────────────────
TOKEN = os.getenv("BOT_TOKEN", "").strip()
_ids = [int(x) for x in re.findall(r"\d+", os.getenv("ADMIN_ID", "6397224347"))] or [6397224347]
OWNER_ID = _ids[0]
ENV_ADMINS = set(_ids)
DB_PATH = os.getenv("DB_PATH", "bot.db")
DOWNLOAD_DIR = Path(os.getenv("DOWNLOAD_DIR", "downloads"))
LOCAL_API = os.getenv("LOCAL_API_URL", "").strip()          # optional: local Bot API server (2000 MB uploads)
# Telegram cloud Bot API upload limit is 50 MB, so clamp unless a local Bot API server is used.
MAX_FILE_MB = int(os.getenv("MAX_FILE_MB", "2000" if LOCAL_API else "49"))
if not LOCAL_API:
    MAX_FILE_MB = min(MAX_FILE_MB, 49)
MAX_HEIGHT = int(os.getenv("MAX_HEIGHT", "1080"))
MAX_PARALLEL = int(os.getenv("MAX_PARALLEL", "2"))
PROXY = os.getenv("PROXY_URL", "").strip()
DOWNLOAD_DIR.mkdir(parents=True, exist_ok=True)

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
log = logging.getLogger("premium-bot")
START_TS = time.time()
BOT_USERNAME = ""

if not TOKEN:
    raise RuntimeError("BOT_TOKEN environment variable is missing.")

h = html.escape

# ───────────────────────── DATABASE ─────────────────────────
_con = sqlite3.connect(DB_PATH, check_same_thread=False)
_lock = threading.Lock()

def dbx(sql, args=()):
    with _lock:
        cur = _con.execute(sql, args)
        rows = cur.fetchall()
        _con.commit()
        return rows

def one(sql, args=()):
    rows = dbx(sql, args)
    return rows[0] if rows else None

def _ensure_col(table, col, ddl):
    cols = [r[1] for r in dbx(f"PRAGMA table_info({table})")]
    if col not in cols:
        dbx(f"ALTER TABLE {table} ADD COLUMN {col} {ddl}")

def init_db():
    dbx("PRAGMA journal_mode=WAL")
    dbx("""CREATE TABLE IF NOT EXISTS users(
        user_id INTEGER PRIMARY KEY, username TEXT, first_name TEXT,
        banned INTEGER DEFAULT 0, blocked INTEGER DEFAULT 0, vip_until TEXT,
        joined_at TEXT DEFAULT CURRENT_TIMESTAMP, last_seen TEXT DEFAULT CURRENT_TIMESTAMP)""")
    dbx("""CREATE TABLE IF NOT EXISTS downloads(
        id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER, url TEXT, title TEXT,
        kind TEXT, quality TEXT, size_mb REAL, status TEXT, error TEXT,
        created_at TEXT DEFAULT CURRENT_TIMESTAMP)""")
    dbx("CREATE TABLE IF NOT EXISTS settings(key TEXT PRIMARY KEY, value TEXT)")
    dbx("CREATE TABLE IF NOT EXISTS admins(user_id INTEGER PRIMARY KEY, added_at TEXT DEFAULT CURRENT_TIMESTAMP)")
    # migrate DB from the old version
    for col, ddl in [("blocked", "INTEGER DEFAULT 0"), ("vip_until", "TEXT"), ("last_seen", "TEXT")]:
        _ensure_col("users", col, ddl)
    for col, ddl in [("title", "TEXT"), ("kind", "TEXT"), ("quality", "TEXT"), ("size_mb", "REAL"), ("error", "TEXT")]:
        _ensure_col("downloads", col, ddl)

init_db()

SETTINGS = {k: v for k, v in dbx("SELECT key,value FROM settings")}
SUB_ADMINS = {r[0] for r in dbx("SELECT user_id FROM admins")}

def S(key, default=""):
    return SETTINGS.get(key, default)

def set_S(key, value):
    SETTINGS[key] = str(value)
    dbx("INSERT INTO settings(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value", (key, str(value)))

def del_S(key):
    SETTINGS.pop(key, None)
    dbx("DELETE FROM settings WHERE key=?", (key,))

def now_str():
    return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")

def is_admin(uid):
    return uid in ENV_ADMINS or uid in SUB_ADMINS

def is_vip(uid):
    r = one("SELECT vip_until FROM users WHERE user_id=?", (uid,))
    return bool(r and r[0] and r[0] > now_str())

def set_vip(uid, days):
    if days <= 0:
        dbx("UPDATE users SET vip_until=NULL WHERE user_id=?", (uid,))
        return
    r = one("SELECT vip_until FROM users WHERE user_id=?", (uid,))
    base = datetime.now(timezone.utc)
    if r and r[0] and r[0] > now_str():
        base = datetime.strptime(r[0], "%Y-%m-%d %H:%M:%S").replace(tzinfo=timezone.utc)
    dbx("UPDATE users SET vip_until=? WHERE user_id=?", ((base + timedelta(days=days)).strftime("%Y-%m-%d %H:%M:%S"), uid))

# ───────────────────────── PREMIUM EMOJI ─────────────────────────
# slot -> (fallback emoji, label)
SLOTS = {
    "crown": ("👑", "Crown"), "video": ("🎬", "Video"), "download": ("📥", "Download"),
    "music": ("🎵", "Music"), "stats": ("📊", "Stats"), "help": ("ℹ️", "Help"),
    "channel": ("📢", "Channel"), "success": ("✅", "Success"), "error": ("❌", "Error"),
    "loading": ("⚡", "Loading"), "search": ("🔎", "Search"), "upload": ("📤", "Upload"),
    "ban": ("⛔", "Ban"), "users": ("👥", "Users"), "settings": ("⚙️", "Settings"),
    "lock": ("🔒", "Lock"), "star": ("⭐", "VIP Star"), "link": ("🔗", "Link"),
    "maint": ("🛠", "Maintenance"), "broadcast": ("📣", "Broadcast"),
}
STRIP_HITS = 0
TGEMOJI_RE = re.compile(r"<tg-emoji[^>]*>(.*?)</tg-emoji>", re.S)
FALLBACK_RE = re.compile(r"emoji|entit|icon|style|button|parse", re.I)

def eid(slot):
    if S("premium_emoji", "on") != "on":
        return None
    return S("emoji:" + slot, "") or None

def E(slot):
    ch = SLOTS[slot][0]
    i = eid(slot)
    return f'<tg-emoji emoji-id="{i}">{ch}</tg-emoji>' if i else ch

def char_for_id(i):
    for slot, (ch, _) in SLOTS.items():
        if S("emoji:" + slot, "") == i:
            return ch
    return "•"

def B(text, slot=None, style=None, **kw):
    """Inline button. Uses a premium emoji icon if configured, otherwise a normal emoji."""
    if slot:
        i = eid(slot)
        if i:
            return InlineKeyboardButton(text=text, icon_custom_emoji_id=i, style=style, **kw)
        return InlineKeyboardButton(text=f"{SLOTS[slot][0]} {text}", style=style, **kw)
    return InlineKeyboardButton(text=text, style=style, **kw)

def KB(*rows):
    return InlineKeyboardMarkup(inline_keyboard=[list(r) for r in rows if r])

def strip_premium(method):
    """Remove premium emoji / button style from an outgoing request. Returns True if something changed."""
    changed = False
    for f in ("text", "caption"):
        v = getattr(method, f, None)
        if isinstance(v, str) and "<tg-emoji" in v:
            setattr(method, f, TGEMOJI_RE.sub(r"\1", v))
            changed = True
    rm = getattr(method, "reply_markup", None)
    if isinstance(rm, InlineKeyboardMarkup):
        rows, hit = [], False
        for row in rm.inline_keyboard:
            nr = []
            for b in row:
                if b.icon_custom_emoji_id or b.style:
                    t = b.text
                    if b.icon_custom_emoji_id:
                        t = f"{char_for_id(b.icon_custom_emoji_id)} {t}"
                    b = b.model_copy(update={"text": t, "icon_custom_emoji_id": None, "style": None})
                    hit = True
                nr.append(b)
            rows.append(nr)
        if hit:
            method.reply_markup = InlineKeyboardMarkup(inline_keyboard=rows)
            changed = True
    return changed

async def emoji_fallback_mw(make_request, bot, method):
    """If Telegram rejects premium emoji / button icons, resend the same request with normal emoji."""
    global STRIP_HITS
    try:
        return await make_request(bot, method)
    except TelegramBadRequest as e:
        if FALLBACK_RE.search(str(e)) and "not modified" not in str(e) and strip_premium(method):
            STRIP_HITS += 1
            log.warning("Premium emoji rejected by Telegram, retrying plain: %s", e)
            return await make_request(bot, method)
        raise

# ───────────────────────── BOT / SESSION ─────────────────────────
if LOCAL_API:
    session = AiohttpSession(api=TelegramAPIServer.from_base(LOCAL_API), timeout=900)
else:
    session = AiohttpSession(timeout=900)
session.middleware(emoji_fallback_mw)
bot = Bot(TOKEN, session=session,
          default=DefaultBotProperties(parse_mode=ParseMode.HTML, link_preview_is_disabled=True))
dp = Dispatcher()

# ───────────────────────── HELPERS ─────────────────────────
ALLOWED_HOSTS = ("youtube.com", "youtu.be", "facebook.com", "fb.watch", "instagram.com",
                 "tiktok.com", "x.com", "twitter.com")
URL_RE = re.compile(r"https?://[^\s<>\"']+")
ADMIN_STATE = {}      # admin_id -> tuple(mode, ...)
BC_DRAFT = {}         # admin_id -> (chat_id, message_id)

def safe_url(url):
    try:
        p = urlparse(url)
    except Exception:
        return False
    if p.scheme not in ("http", "https") or not p.hostname:
        return False
    host = p.hostname.lower()
    return any(host == d or host.endswith("." + d) for d in ALLOWED_HOSTS)

def progress_text(pct, phase="ডাউনলোড হচ্ছে"):
    pct = max(0, min(100, pct))
    filled = int(pct // 10)
    bar = "🟪" * filled + "⬛" * (10 - filled)
    return f"{E('loading')} <b>{phase}</b>\n{bar} <b>{pct:.0f}%</b>\n\n{E('crown')} Premium Video Bot"

async def safe_edit(msg, text, kb=None):
    try:
        await msg.edit_text(text, reply_markup=kb)
    except (TelegramBadRequest, TelegramRetryAfter):
        pass
    except Exception:
        log.debug("safe_edit failed", exc_info=True)

def cmsg(c):
    return c.message if isinstance(c.message, Message) else None

def display_name(first, username, uid):
    return (first or (f"@{username}" if username else str(uid)))[:22]

def has_state(m: Message):
    return (bool(m.from_user) and m.from_user.id in ADMIN_STATE
            and not (m.text or "").startswith("/"))

def custom_ids(m: Message):
    ents = sorted([e for e in (m.entities or m.caption_entities or []) if e.type == "custom_emoji"],
                  key=lambda e: e.offset)
    ids = [e.custom_emoji_id for e in ents]
    if not ids and m.sticker and m.sticker.custom_emoji_id:
        ids = [m.sticker.custom_emoji_id]
    return ids

def onoff(v):
    return "ON ✅" if v == "on" else "OFF ❌"

# ───────────────────────── MENUS / TEXTS ─────────────────────────
def main_menu(uid):
    rows = [
        [B("Download Video", "download", style="primary", callback_data="menu:dl")],
        [B("My Stats", "stats", callback_data="menu:stats"), B("Help", "help", callback_data="menu:help")],
    ]
    ch = S("channel_url", "")
    if ch.startswith("https://t.me/") and len(ch) > len("https://t.me/"):
        rows.append([B("Updates Channel", "channel", url=ch)])
    if is_admin(uid):
        rows.append([B("Admin Panel", "crown", style="success", callback_data="menu:admin")])
    return KB(*rows)

def welcome_text(first_name):
    custom = S("welcome", "")
    if custom:
        return custom.replace("{name}", h(first_name or ""))
    return (f"{E('crown')} <b>PREMIUM VIDEO DOWNLOADER</b>\n\n"
            f"আসসালামু আলাইকুম, <b>{h(first_name or 'বন্ধু')}</b>! {E('video')}\n"
            f"{E('link')} YouTube / Facebook / Instagram / TikTok / X-এর অনুমতিপ্রাপ্ত পাবলিক ভিডিওর লিংক পাঠান।\n"
            f"{E('loading')} Quality বেছে নিন, বাকিটা আমি করছি।")

def help_text():
    return (f"{E('help')} <b>কিভাবে ব্যবহার করবেন</b>\n\n"
            "1️⃣ ভিডিওর লিংক পাঠান\n2️⃣ Quality / MP3 বেছে নিন\n3️⃣ ফাইল পেয়ে যাবেন\n\n"
            f"{E('lock')} শুধু নিজের বা ডাউনলোডের অনুমতি থাকা কনটেন্ট ব্যবহার করুন। "
            "Private / DRM / login-protected কনটেন্ট সমর্থিত নয়।\n"
            f"📦 ফাইল সাইজ লিমিট: <b>{MAX_FILE_MB} MB</b>")

async def send_panel(target: Message, panel):
    t, kb = panel
    await target.answer(t, reply_markup=kb)

# ───────────────────────── GATE MIDDLEWARE ─────────────────────────
_member_cache = {}

async def joined(uid):
    ch = S("force_join", "")
    if not ch:
        return True
    t = _member_cache.get((uid, ch))
    if t and time.time() - t < 60:
        return True
    try:
        m = await bot.get_chat_member(ch, uid)
        ok = str(getattr(m.status, "value", m.status)) not in ("left", "kicked")
    except Exception as e:
        log.warning("force-join check failed (%s) — allowing user", e)
        return True
    if ok:
        _member_cache[(uid, ch)] = time.time()
    return ok

def join_kb():
    ch = S("force_join", "")
    url = f"https://t.me/{ch.lstrip('@')}" if ch.startswith("@") else S("channel_url", "https://t.me/")
    return KB([B("Join Channel", "channel", url=url)],
              [B("আমি জয়েন করেছি", "success", style="success", callback_data="chkjoin")])

def register_user(u):
    dbx("""INSERT INTO users(user_id,username,first_name,last_seen) VALUES(?,?,?,?)
           ON CONFLICT(user_id) DO UPDATE SET username=excluded.username,
           first_name=excluded.first_name, last_seen=excluded.last_seen, blocked=0""",
        (u.id, u.username or "", u.first_name or "", now_str()))

class Gate(BaseMiddleware):
    async def __call__(self, handler, event, data):
        user = data.get("event_from_user")
        if not user or user.is_bot:
            return await handler(event, data)
        if isinstance(event, Message) and event.chat.type != "private":
            return
        register_user(user)
        if is_admin(user.id):
            return await handler(event, data)
        row = one("SELECT banned FROM users WHERE user_id=?", (user.id,))
        if row and row[0]:
            await self._deny(event, f"{E('ban')} আপনার অ্যাকাউন্টে বট ব্যবহারের অনুমতি নেই।", "⛔ আপনি ব্যান আছেন।")
            return
        if S("maintenance", "off") == "on":
            await self._deny(event, f"{E('maint')} বট বর্তমানে Maintenance Mode-এ আছে। পরে চেষ্টা করুন।",
                             "🛠 Maintenance চলছে, পরে চেষ্টা করুন।")
            return
        if getattr(event, "data", None) != "chkjoin" and not await joined(user.id):
            txt = f"{E('lock')} বটটি ব্যবহার করতে আগে আমাদের চ্যানেলে জয়েন করুন।"
            if isinstance(event, CallbackQuery):
                await event.answer("আগে চ্যানেলে জয়েন করুন।", show_alert=True)
                if cmsg(event):
                    await cmsg(event).answer(txt, reply_markup=join_kb())
            else:
                await event.answer(txt, reply_markup=join_kb())
            return
        return await handler(event, data)

    @staticmethod
    async def _deny(event, text, alert):
        try:
            if isinstance(event, CallbackQuery):
                await event.answer(alert, show_alert=True)
            else:
                await event.answer(text)
        except Exception:
            pass

dp.message.outer_middleware(Gate())
dp.callback_query.outer_middleware(Gate())

# ───────────────────────── ADMIN: PANELS ─────────────────────────
LIMITS = [0, 3, 5, 10, 20, 50]
HEIGHTS = [360, 480, 720, 1080, 1440, 2160]

def back_row(to="ad:home"):
    return [B("Back", None, callback_data=to)]

def panel_home():
    t = f"{E('crown')} <b>SUPER ADMIN PANEL</b>\nসব কন্ট্রোল এখান থেকে পরিচালনা করুন।"
    kb = KB(
        [B("Dashboard", "stats", callback_data="ad:dash"), B("Users", "users", callback_data="ad:ul:0")],
        [B("Broadcast", "broadcast", callback_data="ad:bc"), B("Emoji Manager", "star", callback_data="ad:em")],
        [B("Settings", "settings", callback_data="ad:set"), B("Downloads", "download", callback_data="ad:dls")],
        [B("Export Users", "upload", callback_data="ad:export"), B("Admins", "lock", callback_data="ad:adm")],
        [B("Close", "error", style="danger", callback_data="ad:close")],
    )
    return t, kb

def panel_dash():
    g = lambda sql, a=(): one(sql, a)[0]
    total = g("SELECT COUNT(*) FROM users")
    new_today = g("SELECT COUNT(*) FROM users WHERE date(joined_at)=date('now')")
    active = g("SELECT COUNT(*) FROM users WHERE date(last_seen)=date('now')")
    banned = g("SELECT COUNT(*) FROM users WHERE banned=1")
    blocked = g("SELECT COUNT(*) FROM users WHERE blocked=1")
    vip = g("SELECT COUNT(*) FROM users WHERE vip_until>?", (now_str(),))
    dl = g("SELECT COUNT(*) FROM downloads")
    ok = g("SELECT COUNT(*) FROM downloads WHERE status='success'")
    fail = g("SELECT COUNT(*) FROM downloads WHERE status='failed'")
    today = g("SELECT COUNT(*) FROM downloads WHERE date(created_at)=date('now')")
    mb = g("SELECT COALESCE(SUM(size_mb),0) FROM downloads WHERE status='success'")
    up = str(timedelta(seconds=int(time.time() - START_TS)))
    try:
        dbsize = os.path.getsize(DB_PATH) / 1024
    except OSError:
        dbsize = 0
    t = (f"{E('stats')} <b>Dashboard</b>\n\n"
         f"{E('users')} <b>Users:</b> {total}  (আজ নতুন {new_today}, আজ active {active})\n"
         f"{E('ban')} Banned: {banned} | 🚫 Bot block করেছে: {blocked}\n"
         f"{E('star')} VIP: {vip}\n\n"
         f"{E('download')} <b>Downloads:</b> {dl} (আজ {today})\n"
         f"{E('success')} সফল: {ok} | {E('error')} ব্যর্থ: {fail}\n"
         f"📦 মোট ডেলিভারি: {mb / 1024:.2f} GB\n\n"
         f"⏱ Uptime: {up}\n🔄 চলমান ডাউনলোড: {len(ACTIVE)}\n🗄 DB: {dbsize:.0f} KB\n"
         f"📏 ফাইল লিমিট: {MAX_FILE_MB} MB")
    return t, KB([B("Refresh", "loading", callback_data="ad:dash")], back_row())

def panel_users(page):
    per = 8
    total = one("SELECT COUNT(*) FROM users")[0]
    rows = dbx("SELECT user_id,first_name,username,banned,vip_until FROM users ORDER BY joined_at DESC, rowid DESC LIMIT ? OFFSET ?",
               (per, page * per))
    kb_rows = []
    now = now_str()
    for uid, first, un, banned, vipu in rows:
        icon = "⛔" if banned else ("⭐" if vipu and vipu > now else "👤")
        kb_rows.append([InlineKeyboardButton(text=f"{icon} {display_name(first, un, uid)} · {uid}", callback_data=f"ad:u:{uid}")])
    nav = []
    if page > 0:
        nav.append(InlineKeyboardButton(text="◀️ Prev", callback_data=f"ad:ul:{page - 1}"))
    if (page + 1) * per < total:
        nav.append(InlineKeyboardButton(text="Next ▶️", callback_data=f"ad:ul:{page + 1}"))
    kb_rows.append(nav)
    kb_rows.append([B("Search User", "search", callback_data="ad:search")])
    kb_rows.append(back_row())
    pages = max(1, -(-total // per))
    return f"{E('users')} <b>Users</b> — মোট {total} (পেজ {page + 1}/{pages})", KB(*kb_rows)

def panel_user(uid):
    r = one("SELECT user_id,first_name,username,banned,blocked,vip_until,joined_at,last_seen FROM users WHERE user_id=?", (uid,))
    if not r:
        return "User পাওয়া যায়নি।", KB(back_row("ad:ul:0"))
    uid, first, un, banned, blocked, vipu, joined_at, last_seen = r
    dls = one("SELECT COUNT(*), SUM(status='success') FROM downloads WHERE user_id=?", (uid,))
    vip_on = bool(vipu and vipu > now_str())
    t = (f"{E('users')} <b>User Details</b>\n\n"
         f"🆔 <code>{uid}</code>\n👤 {h(first or '-')}\n🔗 {('@' + h(un)) if un else '-'}\n"
         f"📅 Joined: {h(str(joined_at)[:16])}\n🕒 Last seen: {h(str(last_seen)[:16])}\n"
         f"{E('ban')} Banned: {'হ্যাঁ' if banned else 'না'} | 🚫 Blocked bot: {'হ্যাঁ' if blocked else 'না'}\n"
         f"{E('star')} VIP: {('হ্যাঁ (' + h(vipu[:10]) + ' পর্যন্ত)') if vip_on else 'না'}\n"
         f"{E('download')} Downloads: {dls[0]} (সফল {dls[1] or 0})")
    ban_btn = (B("Unban", "success", style="success", callback_data=f"ad:ban:{uid}") if banned
               else B("Ban", "ban", style="danger", callback_data=f"ad:ban:{uid}"))
    kb = KB(
        [ban_btn, B("Message", "broadcast", callback_data=f"ad:dm:{uid}")],
        [B("VIP +7d", "star", callback_data=f"ad:vip:{uid}:7"), B("VIP +30d", "star", callback_data=f"ad:vip:{uid}:30"),
         B("VIP +365d", "star", callback_data=f"ad:vip:{uid}:365")],
        [B("Remove VIP", "error", callback_data=f"ad:vip:{uid}:0")],
        back_row("ad:ul:0"),
    )
    return t, kb

def panel_settings():
    ch = S("channel_url", "") or "—"
    fj = S("force_join", "") or "OFF"
    lim = int(S("daily_limit", "0"))
    mh = int(S("max_height", str(MAX_HEIGHT)))
    t = (f"{E('settings')} <b>Settings</b>\n\n"
         f"{E('maint')} Maintenance: <b>{onoff(S('maintenance', 'off'))}</b>\n"
         f"{E('star')} Premium Emoji: <b>{onoff(S('premium_emoji', 'on'))}</b>\n"
         f"{E('channel')} Channel: {h(ch)}\n{E('lock')} Force Join: <code>{h(fj)}</code>\n"
         f"{E('download')} Daily limit (non-VIP): <b>{lim if lim else 'Unlimited'}</b>\n"
         f"{E('video')} Max quality: <b>{mh}p</b>\n📏 Max file: <b>{MAX_FILE_MB} MB</b> (env)")
    kb = KB(
        [B(f"Maintenance: {onoff(S('maintenance', 'off'))}", "maint", callback_data="ad:s:maint"),
         B(f"Premium Emoji: {onoff(S('premium_emoji', 'on'))}", "star", callback_data="ad:s:prem")],
        [B("Welcome Text", None, callback_data="ad:s:welcome"), B("Channel Link", "channel", callback_data="ad:s:channel")],
        [B("Force Join", "lock", callback_data="ad:s:fj"), B(f"Daily Limit: {lim or '∞'}", "download", callback_data="ad:s:limit")],
        [B(f"Max Quality: {mh}p", "video", callback_data="ad:s:qual"), B("Reset Welcome", None, callback_data="ad:s:welcome_reset")],
        back_row(),
    )
    return t, kb

def panel_emoji():
    n = sum(1 for s in SLOTS if S("emoji:" + s, ""))
    t = (f"{E('star')} <b>Premium Emoji Manager</b>\n\n"
         f"Status: <b>{onoff(S('premium_emoji', 'on'))}</b> | সেট করা আছে: <b>{n}/{len(SLOTS)}</b>\n\n"
         "যে slot-এর emoji বদলাতে চান সেটায় ট্যাপ করুন, তারপর একটি <b>Premium emoji</b> পাঠান।\n"
         "অথবা <b>Bulk Set</b> দিয়ে একসাথে অনেক Premium emoji পাঠান।\n\n"
         "ℹ️ Telegram শুধু যোগ্য বটের জন্য Premium emoji দেখায় — না হলে আপনাআপনি সাধারণ emoji দেখাবে, বট ভাঙবে না।")
    slot_btns = [InlineKeyboardButton(text=f"{'✅' if S('emoji:' + s, '') else '➕'} {lab}", callback_data=f"ad:em:{s}")
                 for s, (_, lab) in SLOTS.items()]
    rows = [slot_btns[i:i + 3] for i in range(0, len(slot_btns), 3)]
    rows.append([B(f"Premium Emoji: {onoff(S('premium_emoji', 'on'))}", "star", callback_data="ad:s:prem_em"),
                 B("Bulk Set", "upload", callback_data="ad:embulk")])
    rows.append([B("Test", "search", callback_data="ad:emtest"), B("Reset All", "error", style="danger", callback_data="ad:emreset")])
    rows.append(back_row())
    return t, KB(*rows)

def panel_admins():
    subs = sorted(SUB_ADMINS)
    lines = "\n".join(f"• <code>{a}</code>" for a in subs) or "—"
    t = (f"{E('lock')} <b>Admins</b>\n\n👑 Owner: <code>{OWNER_ID}</code>\n"
         f"👮 Sub-admins:\n{lines}\n\nযোগ: <code>/addadmin USER_ID</code>\nসরানো: <code>/rmadmin USER_ID</code>")
    rows = [[InlineKeyboardButton(text=f"❌ Remove {a}", callback_data=f"ad:rmadm:{a}")] for a in subs]
    rows.append(back_row())
    return t, KB(*rows)

def panel_downloads():
    rows = dbx("SELECT user_id,status,quality,title,created_at FROM downloads ORDER BY id DESC LIMIT 15")
    body = "\n".join(f"{'✅' if r[1] == 'success' else '❌'} <code>{r[0]}</code> · {h(str(r[2] or '-'))} · {h((r[3] or '-')[:28])} · {h(str(r[4])[5:16])}"
                     for r in rows) or "এখনও কোনো ডাউনলোড নেই।"
    return f"{E('download')} <b>Recent Downloads</b>\n\n{body}", KB(back_row())

async def show(c: CallbackQuery, text, kb):
    m = cmsg(c)
    if not m:
        return
    try:
        await m.edit_text(text, reply_markup=kb)
    except TelegramBadRequest as e:
        if "not modified" not in str(e):
            await m.answer(text, reply_markup=kb)

# ───────────────────────── ADMIN: INPUT STATES (registered first so it wins) ─────────────────────────
@dp.message(has_state)
async def admin_input(m: Message):
    uid = m.from_user.id
    st = ADMIN_STATE.pop(uid, None)
    if not st:
        return
    mode = st[0]
    text = (m.text or "").strip()
    if mode == "welcome":
        set_S("welcome", m.html_text)
        await m.answer(f"{E('success')} Welcome Message আপডেট হয়েছে।", reply_markup=KB(back_row("ad:set")))
    elif mode == "channel":
        if text.lower() == "off":
            del_S("channel_url")
            await m.answer(f"{E('success')} Channel link মুছে ফেলা হয়েছে।", reply_markup=KB(back_row("ad:set")))
        elif text.startswith(("https://t.me/", "http://t.me/")):
            set_S("channel_url", text)
            await m.answer(f"{E('success')} Channel link আপডেট হয়েছে।", reply_markup=KB(back_row("ad:set")))
        else:
            ADMIN_STATE[uid] = st
            await m.answer("❌ সঠিক Telegram channel URL দিন (https://t.me/...)।")
    elif mode == "fj":
        if text.lower() == "off":
            del_S("force_join")
            await m.answer(f"{E('success')} Force Join বন্ধ করা হয়েছে।", reply_markup=KB(back_row("ad:set")))
            return
        try:
            ch = int(text) if text.lstrip("-").isdigit() else text
            me = await bot.get_chat_member(ch, bot.id)
            if str(getattr(me.status, "value", me.status)) not in ("administrator", "creator"):
                raise ValueError("বট ওই চ্যানেলের admin নয়")
            set_S("force_join", str(ch))
            await m.answer(f"{E('success')} Force Join চালু: <code>{h(str(ch))}</code>", reply_markup=KB(back_row("ad:set")))
        except Exception as e:
            ADMIN_STATE[uid] = st
            await m.answer(f"❌ সেট করা যায়নি: {h(str(e))}\nবটকে ওই চ্যানেলে Admin বানিয়ে আবার পাঠান।")
    elif mode == "search":
        q = text.lstrip("@")
        r = one("SELECT user_id FROM users WHERE user_id=?", (int(q),)) if q.isdigit() else \
            one("SELECT user_id FROM users WHERE lower(username)=lower(?)", (q,))
        if not r:
            await m.answer("❌ User পাওয়া যায়নি।", reply_markup=KB(back_row("ad:ul:0")))
        else:
            await send_panel(m, panel_user(r[0]))
    elif mode == "dm":
        try:
            await bot.copy_message(st[1], m.chat.id, m.message_id)
            await m.answer(f"{E('success')} পাঠানো হয়েছে।", reply_markup=KB(back_row(f"ad:u:{st[1]}")))
        except Exception as e:
            await m.answer(f"❌ পাঠানো যায়নি: {h(str(e))}")
    elif mode == "emoji":
        slot = st[1]
        if text.lower() == "clear":
            del_S("emoji:" + slot)
            await m.answer(f"{E('success')} {SLOTS[slot][1]} slot মুছে ফেলা হয়েছে।", reply_markup=KB(back_row("ad:em")))
            return
        ids = custom_ids(m)
        if not ids:
            ADMIN_STATE[uid] = st
            await m.answer("❌ কোনো Premium emoji পাওয়া যায়নি। শুধু একটি Premium emoji পাঠান (সাধারণ emoji নয়)।")
            return
        set_S("emoji:" + slot, ids[0])
        await m.answer(f"{E('success')} <b>{SLOTS[slot][1]}</b> সেট হয়েছে: {E(slot)}", reply_markup=KB(back_row("ad:em")))
    elif mode == "embulk":
        ids = custom_ids(m)
        if not ids:
            ADMIN_STATE[uid] = st
            await m.answer("❌ কোনো Premium emoji পাওয়া যায়নি। আবার পাঠান।")
            return
        for slot, i in zip(SLOTS.keys(), ids):
            set_S("emoji:" + slot, i)
        await m.answer(f"{E('success')} {min(len(ids), len(SLOTS))}টি slot সেট হয়েছে।", reply_markup=KB(back_row("ad:em")))
    elif mode == "broadcast":
        BC_DRAFT[uid] = (m.chat.id, m.message_id)
        n = one("SELECT COUNT(*) FROM users WHERE banned=0 AND blocked=0")[0]
        await m.answer(f"{E('broadcast')} উপরের মেসেজটি <b>{n}</b> জনকে পাঠানো হবে। নিশ্চিত?",
                       reply_markup=KB([B("পাঠান", "success", style="success", callback_data="ad:bcgo"),
                                        B("বাতিল", "error", style="danger", callback_data="ad:bcno")]))

# ───────────────────────── USER HANDLERS ─────────────────────────
async def send_welcome(chat_id, user):
    await bot.send_message(chat_id, welcome_text(user.first_name), reply_markup=main_menu(user.id))

@dp.message(CommandStart())
async def start(m: Message):
    await send_welcome(m.chat.id, m.from_user)

@dp.message(Command("help"))
async def help_cmd(m: Message):
    await m.answer(help_text())

@dp.message(Command("id"))
async def id_cmd(m: Message):
    await m.answer(f"🆔 <code>{m.from_user.id}</code>")

@dp.callback_query(F.data == "chkjoin")
async def chk_join(c: CallbackQuery):
    if await joined(c.from_user.id):
        await c.answer("✅ ধন্যবাদ!")
        if cmsg(c):
            try:
                await cmsg(c).delete()
            except Exception:
                pass
        await send_welcome(c.from_user.id, c.from_user)
    else:
        await c.answer("এখনও জয়েন করেননি।", show_alert=True)

def usage_today(uid):
    return one("SELECT COUNT(*) FROM downloads WHERE user_id=? AND status='success' AND date(created_at)=date('now')", (uid,))[0]

def limit_state(uid):
    """(allowed, used_today, limit)"""
    limit = int(S("daily_limit", "0"))
    if limit <= 0 or is_admin(uid) or is_vip(uid):
        return True, usage_today(uid), 0
    used = usage_today(uid)
    return used < limit, used, limit

@dp.callback_query(F.data.startswith("menu:"))
async def menu_cb(c: CallbackQuery):
    act = c.data.split(":")[1]
    uid = c.from_user.id
    m = cmsg(c)
    if act == "dl":
        await c.answer()
        if m:
            await m.answer(f"{E('link')} YouTube / Facebook / Instagram / TikTok / X-এর অনুমতিপ্রাপ্ত পাবলিক ভিডিও লিংক পাঠান।")
    elif act == "help":
        await c.answer()
        if m:
            await m.answer(help_text())
    elif act == "stats":
        total = one("SELECT COUNT(*) FROM downloads WHERE user_id=?", (uid,))[0]
        ok = one("SELECT COUNT(*) FROM downloads WHERE user_id=? AND status='success'", (uid,))[0]
        _, used, limit = limit_state(uid)
        vip = one("SELECT vip_until FROM users WHERE user_id=?", (uid,))
        vip_line = f"\n{E('star')} VIP মেয়াদ: <b>{h(vip[0][:10])}</b> পর্যন্ত" if vip and vip[0] and vip[0] > now_str() else ""
        lim_line = f"\n📅 আজকের ব্যবহার: <b>{used}/{limit if limit else '∞'}</b>"
        await c.answer()
        if m:
            await m.answer(f"{E('stats')} <b>Your Statistics</b>\n{E('download')} মোট চেষ্টা: {total}\n"
                           f"{E('success')} সফল: {ok}{lim_line}{vip_line}")
    elif act == "admin":
        if not is_admin(uid):
            await c.answer("Not allowed", show_alert=True)
            return
        await c.answer()
        if m:
            await send_panel(m, panel_home())

@dp.message(lambda m: bool(m.text and URL_RE.search(m.text)))
async def got_link(m: Message):
    url = URL_RE.search(m.text).group(0)
    if not safe_url(url):
        await m.answer(f"{E('error')} সঠিক YouTube, Facebook, Instagram, TikTok বা X URL দিন।")
        return
    ok, used, limit = limit_state(m.from_user.id)
    if not ok:
        await m.answer(f"{E('lock')} আজকের ডাউনলোড লিমিট ({limit}) শেষ। কাল আবার চেষ্টা করুন অথবা VIP নিন।")
        return
    tok = new_token(m.from_user.id, url)
    await m.answer(f"{E('search')} <b>লিংক পাওয়া গেছে!</b>\nকোন quality-তে নামাবেন বেছে নিন:", reply_markup=quality_kb(tok))

@dp.message(F.text & ~F.text.startswith("/"))
async def other_text(m: Message):
    await m.answer("👋 ভিডিও লিংক পাঠান অথবা /start চাপুন।")

# ───────────────────────── DOWNLOADER ─────────────────────────
PENDING = {}
ACTIVE = set()
SEM = asyncio.Semaphore(MAX_PARALLEL)

def new_token(uid, url):
    now = time.time()
    for k in [k for k, v in PENDING.items() if now - v[2] > 3600]:
        PENDING.pop(k, None)
    t = uuid.uuid4().hex[:10]
    PENDING[t] = (uid, url, now)
    return t

def quality_kb(tok):
    maxh = int(S("max_height", str(MAX_HEIGHT)))
    hs = [x for x in (360, 480, 720, 1080, 1440, 2160) if x <= maxh] or [360]
    btns = [B(f"{x}p", "video", callback_data=f"dl:{tok}:{x}") for x in hs]
    rows = [btns[i:i + 3] for i in range(0, len(btns), 3)]
    rows.append([B("MP3 Audio", "music", style="success", callback_data=f"dl:{tok}:mp3")])
    rows.append([B("Cancel", "error", style="danger", callback_data=f"dl:{tok}:x")])
    return KB(*rows)

def _find_ffmpeg_dir():
    if shutil.which("ffmpeg"):
        return None
    try:
        import imageio_ffmpeg
        exe = imageio_ffmpeg.get_ffmpeg_exe()
        bindir = Path(tempfile.gettempdir()) / "pvb_bin"
        bindir.mkdir(exist_ok=True)
        link = bindir / "ffmpeg"
        if not link.exists():
            try:
                link.symlink_to(exe)
            except OSError:
                shutil.copy2(exe, link)
        return str(bindir)
    except Exception:
        log.warning("ffmpeg not found — merging HD streams may fail")
        return None

FFMPEG_DIR = _find_ffmpeg_dir()

def _find_deno():
    import sysconfig
    extra = os.pathsep.join([os.environ.get("PATH", ""), sysconfig.get_path("scripts") or "",
                             str(Path.home() / ".deno" / "bin")])
    return shutil.which("deno", path=extra)

DENO_PATH = _find_deno()   # YouTube needs a JS runtime for yt-dlp (installed via `deno` pip package)

class NoMedia(Exception):
    pass

def friendly_error(e):
    msg = str(e).lower()
    if isinstance(e, NoMedia) or "larger than" in msg or "max-filesize" in msg:
        return f"ফাইলটি {MAX_FILE_MB} MB-এর বেশি হতে পারে। কম quality বা MP3 বেছে নিন।"
    if any(k in msg for k in ("private", "login", "sign in", "cookies", "confirm you")):
        return "লিংকটি private / login-protected অথবা প্ল্যাটফর্ম সার্ভার ব্লক করেছে।"
    if "unsupported url" in msg:
        return "এই লিংকে ভিডিও পাওয়া যায়নি বা সাপোর্টেড নয়।"
    if "unavailable" in msg or "removed" in msg:
        return "ভিডিওটি আর available নেই।"
    return "লিংকটি পাবলিক কি না, অনুমতি আছে কি না এবং ভিডিওটি সাপোর্টেড কি না যাচাই করুন।"

@dp.callback_query(F.data.startswith("dl:"))
async def dl_cb(c: CallbackQuery):
    _, tok, q = c.data.split(":")
    item = PENDING.get(tok)
    m = cmsg(c)
    if not item or item[0] != c.from_user.id or not m:
        await c.answer("Session শেষ হয়ে গেছে। লিংকটি আবার পাঠান।", show_alert=True)
        return
    if q == "x":
        PENDING.pop(tok, None)
        await c.answer()
        try:
            await m.delete()
        except Exception:
            pass
        return
    if q != "mp3" and not q.isdigit():
        await c.answer()
        return
    if c.from_user.id in ACTIVE:
        await c.answer("আপনার একটি ডাউনলোড চলছে, শেষ হওয়া পর্যন্ত অপেক্ষা করুন।", show_alert=True)
        return
    ok, _, limit = limit_state(c.from_user.id)
    if not ok:
        await c.answer(f"আজকের লিমিট ({limit}) শেষ।", show_alert=True)
        return
    PENDING.pop(tok, None)
    await c.answer()
    await run_download(m, c.from_user.id, item[1], q)

async def run_download(status: Message, uid: int, url: str, q: str):
    kind = "audio" if q == "mp3" else "video"
    height = 0 if q == "mp3" else int(q)
    ACTIVE.add(uid)
    tmpdir = tempfile.mkdtemp(prefix="pvd_", dir=str(DOWNLOAD_DIR))
    loop = asyncio.get_running_loop()
    title, size_mb = "", 0.0
    try:
        if SEM.locked():
            await safe_edit(status, f"{E('loading')} <b>Queue-এ আছে...</b>\nএকটু অপেক্ষা করুন, আপনার পালা আসছে।")
        async with SEM:
            await safe_edit(status, f"{E('search')} <b>লিংক পরীক্ষা করা হচ্ছে...</b>")
            st = {"t": 0.0, "pct": -1}

            def hook(d):
                try:
                    if d.get("status") == "downloading":
                        total = d.get("total_bytes") or d.get("total_bytes_estimate")
                        if not total:
                            return
                        pct = d.get("downloaded_bytes", 0) / total * 100
                        now = time.monotonic()
                        if now - st["t"] < 2.5 or int(pct) == st["pct"]:
                            return
                        st["t"], st["pct"] = now, int(pct)
                        asyncio.run_coroutine_threadsafe(safe_edit(status, progress_text(pct)), loop)
                    elif d.get("status") == "finished":
                        asyncio.run_coroutine_threadsafe(
                            safe_edit(status, f"{E('loading')} <b>প্রসেসিং হচ্ছে...</b>"), loop)
                except Exception:
                    pass

            opts = {
                "outtmpl": str(Path(tmpdir) / "%(id).60s.%(ext)s"),
                "noplaylist": True, "quiet": True, "no_warnings": True,
                "max_filesize": MAX_FILE_MB * 1024 * 1024,
                "socket_timeout": 20, "retries": 3, "fragment_retries": 3,
                "concurrent_fragment_downloads": 4,
                "progress_hooks": [hook], "restrictfilenames": True,
            }
            if FFMPEG_DIR:
                opts["ffmpeg_location"] = FFMPEG_DIR
            if DENO_PATH:
                opts["js_runtimes"] = {"deno": {"path": DENO_PATH}}
            if PROXY:
                opts["proxy"] = PROXY
            if kind == "audio":
                opts["format"] = "bestaudio/best"
                opts["postprocessors"] = [{"key": "FFmpegExtractAudio", "preferredcodec": "mp3", "preferredquality": "192"}]
            else:
                opts["format"] = (f"bv*[height<={height}][ext=mp4]+ba[ext=m4a]/bv*[height<={height}]+ba/"
                                  f"b[height<={height}][ext=mp4]/b[height<={height}]/b")
                opts["merge_output_format"] = "mp4"

            def extract():
                with yt_dlp.YoutubeDL(opts) as ydl:
                    return ydl.extract_info(url, download=True)

            info = await loop.run_in_executor(None, extract)
            if info and info.get("entries"):
                info = next((x for x in info["entries"] if x), info)
            files = [p for p in Path(tmpdir).glob("*") if p.is_file() and p.suffix.lower() not in (".part", ".ytdl")]
            if not files:
                raise NoMedia()
            media = max(files, key=lambda p: p.stat().st_size)
            size_mb = media.stat().st_size / (1024 * 1024)
            if size_mb > MAX_FILE_MB:
                raise NoMedia()
            title = str(info.get("title") or "Video")
            await safe_edit(status, f"{E('upload')} <b>Telegram-এ পাঠানো হচ্ছে...</b>")
            caption = (f"{E('success')} <b>Download complete!</b>\n{E('video')} {h(title[:300])}\n"
                       f"📦 {size_mb:.1f} MB\n\n{E('crown')} @{h(BOT_USERNAME)}")
            chat_id = status.chat.id
            dur = int(info.get("duration") or 0) or None
            if kind == "audio":
                await bot.send_audio(chat_id, FSInputFile(media), caption=caption, title=title[:100],
                                     performer=str(info.get("uploader") or "")[:60] or None, duration=dur)
            elif media.suffix.lower() in (".mp4", ".mov", ".mkv", ".webm"):
                await bot.send_video(chat_id, FSInputFile(media), caption=caption, supports_streaming=True,
                                     duration=dur, width=info.get("width"), height=info.get("height"))
            else:
                await bot.send_document(chat_id, FSInputFile(media), caption=caption)
            dbx("INSERT INTO downloads(user_id,url,title,kind,quality,size_mb,status) VALUES(?,?,?,?,?,?,?)",
                (uid, url, title[:200], kind, q, round(size_mb, 2), "success"))
            try:
                await status.delete()
            except Exception:
                pass
    except Exception as e:
        log.exception("download failed")
        dbx("INSERT INTO downloads(user_id,url,title,kind,quality,size_mb,status,error) VALUES(?,?,?,?,?,?,?,?)",
            (uid, url, title[:200], kind, q, round(size_mb, 2), "failed", str(e)[:300]))
        await safe_edit(status, f"{E('error')} <b>ডাউনলোড করা যায়নি।</b>\n{friendly_error(e)}")
    finally:
        ACTIVE.discard(uid)
        shutil.rmtree(tmpdir, ignore_errors=True)

# ───────────────────────── ADMIN: COMMANDS & CALLBACKS ─────────────────────────
@dp.message(Command("admin", "panel"))
async def admin_cmd(m: Message):
    if not is_admin(m.from_user.id):
        return
    ADMIN_STATE.pop(m.from_user.id, None)
    await send_panel(m, panel_home())

@dp.message(Command("cancel"))
async def cancel_cmd(m: Message):
    if ADMIN_STATE.pop(m.from_user.id, None) is not None:
        BC_DRAFT.pop(m.from_user.id, None)
        await m.answer(f"{E('success')} বাতিল করা হয়েছে।")

@dp.callback_query(F.data.startswith("ad:"))
async def admin_cb(c: CallbackQuery):
    global STRIP_HITS
    if not is_admin(c.from_user.id):
        await c.answer("Not allowed", show_alert=True)
        return
    p = c.data.split(":")
    act = p[1]
    uid = c.from_user.id
    m = cmsg(c)
    ADMIN_STATE.pop(uid, None)

    async def ask(prompt, state):
        ADMIN_STATE[uid] = state
        await c.answer()
        if m:
            await m.answer(prompt + "\n\n/cancel — বাতিল")

    if act == "home":
        await show(c, *panel_home())
    elif act == "close":
        if m:
            try:
                await m.delete()
            except Exception:
                pass
    elif act == "dash":
        await show(c, *panel_dash())
    elif act == "ul":
        await show(c, *panel_users(int(p[2])))
    elif act == "u":
        await show(c, *panel_user(int(p[2])))
    elif act == "search":
        return await ask(f"{E('search')} User ID অথবা @username পাঠান:", ("search",))
    elif act == "ban":
        t = int(p[2])
        if is_admin(t):
            await c.answer("Admin-কে ban করা যাবে না", show_alert=True)
            return
        dbx("UPDATE users SET banned = 1 - COALESCE(banned,0) WHERE user_id=?", (t,))
        await show(c, *panel_user(t))
    elif act == "vip":
        t, days = int(p[2]), int(p[3])
        set_vip(t, days)
        await c.answer("✅ Updated")
        await show(c, *panel_user(t))
        return
    elif act == "dm":
        return await ask(f"{E('broadcast')} <code>{p[2]}</code>-কে যে মেসেজ (text/photo/video) পাঠাতে চান সেটি পাঠান:", ("dm", int(p[2])))
    elif act == "dls":
        await show(c, *panel_downloads())
    elif act == "export":
        rows = dbx("SELECT user_id,username,first_name,banned,blocked,vip_until,joined_at,last_seen FROM users ORDER BY joined_at")
        buf = io.StringIO()
        w = csv.writer(buf)
        w.writerow(["user_id", "username", "first_name", "banned", "blocked", "vip_until", "joined_at", "last_seen"])
        w.writerows(rows)
        await c.answer()
        await bot.send_document(uid, BufferedInputFile(buf.getvalue().encode("utf-8-sig"), "users.csv"),
                                caption=f"{E('success')} মোট {len(rows)} জন user")
        return
    elif act == "adm":
        await show(c, *panel_admins())
    elif act == "rmadm":
        if uid != OWNER_ID:
            await c.answer("শুধু Owner পারবেন", show_alert=True)
            return
        t = int(p[2])
        SUB_ADMINS.discard(t)
        dbx("DELETE FROM admins WHERE user_id=?", (t,))
        await show(c, *panel_admins())
    # ── settings
    elif act == "set":
        await show(c, *panel_settings())
    elif act == "s":
        k = p[2]
        if k == "maint":
            set_S("maintenance", "off" if S("maintenance", "off") == "on" else "on")
            await show(c, *panel_settings())
        elif k in ("prem", "prem_em"):
            set_S("premium_emoji", "off" if S("premium_emoji", "on") == "on" else "on")
            await show(c, *(panel_settings() if k == "prem" else panel_emoji()))
        elif k == "limit":
            cur = int(S("daily_limit", "0"))
            nxt = LIMITS[(LIMITS.index(cur) + 1) % len(LIMITS)] if cur in LIMITS else 0
            set_S("daily_limit", nxt)
            await show(c, *panel_settings())
        elif k == "qual":
            cur = int(S("max_height", str(MAX_HEIGHT)))
            nxt = HEIGHTS[(HEIGHTS.index(cur) + 1) % len(HEIGHTS)] if cur in HEIGHTS else 720
            set_S("max_height", nxt)
            await show(c, *panel_settings())
        elif k == "welcome":
            return await ask("✏️ নতুন Welcome Message পাঠান (Premium emoji ও formatting সহ)।\n<code>{name}</code> লিখলে user-এর নাম বসবে:", ("welcome",))
        elif k == "welcome_reset":
            del_S("welcome")
            await c.answer("Default welcome ফিরে এসেছে")
            await show(c, *panel_settings())
            return
        elif k == "channel":
            return await ask(f"{E('channel')} নতুন Channel URL পাঠান (https://t.me/...)\nমুছতে <code>off</code> লিখুন:", ("channel",))
        elif k == "fj":
            return await ask(f"{E('lock')} Force-join channel পাঠান: <code>@channelusername</code> অথবা <code>-100...</code> ID।\n"
                             "⚠️ বটকে ওই চ্যানেলে Admin বানাতে হবে। বন্ধ করতে <code>off</code> লিখুন:", ("fj",))
    # ── emoji
    elif act == "em":
        if len(p) == 2:
            await show(c, *panel_emoji())
        else:
            slot = p[2]
            if slot not in SLOTS:
                await c.answer()
                return
            return await ask(f"{SLOTS[slot][0]} <b>{SLOTS[slot][1]}</b> slot-এর জন্য একটি <b>Premium emoji</b> পাঠান "
                             "(মেসেজে শুধু ওই emoji দিন)। মুছতে <code>clear</code> লিখুন:", ("emoji", slot))
    elif act == "embulk":
        order = "\n".join(f"{i + 1}. {ch} {lab}" for i, (s, (ch, lab)) in enumerate(SLOTS.items()))
        return await ask("📤 <b>Bulk Set</b>\nনিচের ক্রমে Premium emoji গুলো <b>একটি মেসেজে</b> পাঠান "
                         f"(কম পাঠালে শুরু থেকে যতগুলো দেবেন ততগুলোই সেট হবে):\n\n{order}", ("embulk",))
    elif act == "emreset":
        for s in SLOTS:
            del_S("emoji:" + s)
        await c.answer("সব Premium emoji মুছে ফেলা হয়েছে")
        await show(c, *panel_emoji())
        return
    elif act == "emtest":
        before = STRIP_HITS
        line = " ".join(E(s) for s in SLOTS)
        test_kb = KB([B("Test Button", "crown", style="primary", callback_data="ad:close")])
        await c.answer()
        await bot.send_message(uid, f"{E('star')} <b>Emoji Test</b>\n{line}", reply_markup=test_kb)
        note = ("⚠️ Telegram Premium emoji/বাটন আইকন রিজেক্ট করেছে, তাই সাধারণ emoji পাঠানো হয়েছে।"
                if STRIP_HITS > before else
                "✅ Telegram কোনো error দেয়নি। উপরের মেসেজে Premium emoji অ্যানিমেটেড দেখলে সব ঠিক আছে "
                "(না দেখালে বটে Fragment username/Premium যোগ্যতা লাগতে পারে)।")
        await bot.send_message(uid, note)
        return
    # ── broadcast
    elif act == "bc":
        n = one("SELECT COUNT(*) FROM users WHERE banned=0 AND blocked=0")[0]
        return await ask(f"{E('broadcast')} <b>Broadcast</b> — {n} জন user পাবে।\n"
                         "যে মেসেজটি পাঠাতে চান সেটি পাঠান (text, photo, video, Premium emoji — সব কিছু যেমন আছে তেমন যাবে):",
                         ("broadcast",))
    elif act == "bcgo":
        d = BC_DRAFT.pop(uid, None)
        await c.answer()
        if d and m:
            asyncio.create_task(do_broadcast(uid, d[0], d[1], m))
        return
    elif act == "bcno":
        BC_DRAFT.pop(uid, None)
        await show(c, *panel_home())
    await c.answer()

async def do_broadcast(admin_id, src_chat, src_mid, status: Message):
    ids = [r[0] for r in dbx("SELECT user_id FROM users WHERE banned=0 AND blocked=0")]
    ok = fail = 0
    for i, t in enumerate(ids, 1):
        for attempt in range(2):
            try:
                await bot.copy_message(t, src_chat, src_mid)
                ok += 1
                break
            except TelegramRetryAfter as e:
                await asyncio.sleep(e.retry_after + 1)
            except TelegramForbiddenError:
                dbx("UPDATE users SET blocked=1 WHERE user_id=?", (t,))
                fail += 1
                break
            except Exception:
                fail += 1
                break
        await asyncio.sleep(0.05)
        if i % 25 == 0:
            await safe_edit(status, f"{E('broadcast')} <b>Broadcast চলছে...</b> {i}/{len(ids)}")
    await safe_edit(status, f"{E('success')} <b>Broadcast শেষ</b>\n✅ পাঠানো: {ok}\n❌ ব্যর্থ: {fail}\n👥 মোট: {len(ids)}",
                    KB(back_row()))

def arg_int(m: Message, idx=1):
    parts = (m.text or "").split()
    return int(parts[idx]) if len(parts) > idx and parts[idx].lstrip("-").isdigit() else None

@dp.message(Command("ban"))
async def ban_cmd(m: Message):
    if not is_admin(m.from_user.id):
        return
    t = arg_int(m)
    if t is None:
        return await m.answer("ব্যবহার: /ban USER_ID")
    if is_admin(t):
        return await m.answer("❌ Admin-কে ban করা যাবে না।")
    dbx("INSERT OR IGNORE INTO users(user_id) VALUES(?)", (t,))
    dbx("UPDATE users SET banned=1 WHERE user_id=?", (t,))
    await m.answer(f"{E('ban')} <code>{t}</code> ban করা হয়েছে।")

@dp.message(Command("unban"))
async def unban_cmd(m: Message):
    if not is_admin(m.from_user.id):
        return
    t = arg_int(m)
    if t is None:
        return await m.answer("ব্যবহার: /unban USER_ID")
    dbx("UPDATE users SET banned=0 WHERE user_id=?", (t,))
    await m.answer(f"{E('success')} <code>{t}</code> unban করা হয়েছে।")

@dp.message(Command("vip"))
async def vip_cmd(m: Message):
    if not is_admin(m.from_user.id):
        return
    t, days = arg_int(m), arg_int(m, 2)
    if t is None or days is None:
        return await m.answer("ব্যবহার: /vip USER_ID DAYS  (বাতিল: /vip USER_ID 0)")
    dbx("INSERT OR IGNORE INTO users(user_id) VALUES(?)", (t,))
    set_vip(t, days)
    await m.answer(f"{E('star')} VIP আপডেট হয়েছে: <code>{t}</code> ({days} দিন)")

@dp.message(Command("addadmin"))
async def addadmin_cmd(m: Message):
    if m.from_user.id != OWNER_ID:
        return
    t = arg_int(m)
    if t is None:
        return await m.answer("ব্যবহার: /addadmin USER_ID")
    SUB_ADMINS.add(t)
    dbx("INSERT OR IGNORE INTO admins(user_id) VALUES(?)", (t,))
    await m.answer(f"{E('success')} <code>{t}</code> এখন Admin।")

@dp.message(Command("rmadmin"))
async def rmadmin_cmd(m: Message):
    if m.from_user.id != OWNER_ID:
        return
    t = arg_int(m)
    if t is None:
        return await m.answer("ব্যবহার: /rmadmin USER_ID")
    SUB_ADMINS.discard(t)
    dbx("DELETE FROM admins WHERE user_id=?", (t,))
    await m.answer(f"{E('success')} <code>{t}</code> আর Admin নয়।")

# ───────────────────────── ERRORS / STARTUP ─────────────────────────
@dp.error()
async def on_error(event: ErrorEvent):
    log.error("Unhandled error: %s", event.exception, exc_info=event.exception)
    return True

async def start_health():
    port = os.getenv("PORT")
    if not port:
        return
    async def ok(_request):
        return web.Response(text="Premium Video Bot is running")
    app = web.Application()
    app.router.add_get("/", ok)
    runner = web.AppRunner(app)
    await runner.setup()
    await web.TCPSite(runner, "0.0.0.0", int(port)).start()
    log.info("Health server on :%s", port)

async def main():
    global BOT_USERNAME
    for p in DOWNLOAD_DIR.glob("pvd_*"):
        shutil.rmtree(p, ignore_errors=True)
    await start_health()
    me = await bot.get_me()
    BOT_USERNAME = me.username or ""
    await bot.delete_webhook(drop_pending_updates=True)
    try:
        await bot.set_my_commands([BotCommand(command="start", description="বট চালু করুন"),
                                   BotCommand(command="help", description="সাহায্য")])
        for a in ENV_ADMINS | SUB_ADMINS:
            await bot.set_my_commands(
                [BotCommand(command="start", description="বট চালু করুন"), BotCommand(command="help", description="সাহায্য"),
                 BotCommand(command="admin", description="Admin panel"), BotCommand(command="cancel", description="বাতিল")],
                scope=BotCommandScopeChat(chat_id=a))
    except Exception:
        log.warning("set_my_commands failed", exc_info=True)
    try:
        await bot.send_message(OWNER_ID, f"{E('success')} <b>Bot started!</b> @{h(BOT_USERNAME)}\n/admin দিয়ে panel খুলুন।")
    except Exception:
        log.warning("Owner has not started the bot yet — open the bot and press /start")
    log.info("Bot @%s started. Admin(s): %s", BOT_USERNAME, sorted(ENV_ADMINS | SUB_ADMINS))
    await dp.start_polling(bot, allowed_updates=dp.resolve_used_update_types())

if __name__ == "__main__":
    asyncio.run(main())
