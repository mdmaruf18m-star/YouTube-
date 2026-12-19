import os, asyncio, logging, sqlite3, tempfile, shutil
from pathlib import Path
from urllib.parse import urlparse

import yt_dlp
from aiogram import Bot, Dispatcher, F
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode
from aiogram.filters import CommandStart, Command
from aiogram.types import Message, CallbackQuery, InlineKeyboardMarkup, InlineKeyboardButton, FSInputFile
from aiogram.utils.keyboard import InlineKeyboardBuilder

TOKEN = os.getenv("BOT_TOKEN", "").strip()
OWNER_ID = int(os.getenv("ADMIN_ID", "6397224347"))
DB_PATH = os.getenv("DB_PATH", "bot.db")
DOWNLOAD_DIR = Path(os.getenv("DOWNLOAD_DIR", "downloads"))
MAX_FILE_MB = int(os.getenv("MAX_FILE_MB", "1800"))
MAX_HEIGHT = int(os.getenv("MAX_HEIGHT", "2160"))
DOWNLOAD_DIR.mkdir(parents=True, exist_ok=True)

logging.basicConfig(level=logging.INFO)
log = logging.getLogger("premium-bot")

if not TOKEN:
    raise RuntimeError("BOT_TOKEN environment variable is missing.")

bot = Bot(TOKEN, default=DefaultBotProperties(parse_mode=ParseMode.HTML))
dp = Dispatcher()
user_states = {}

def db():
    con = sqlite3.connect(DB_PATH)
    con.execute("""CREATE TABLE IF NOT EXISTS users(
        user_id INTEGER PRIMARY KEY, username TEXT, first_name TEXT,
        banned INTEGER DEFAULT 0, joined_at TEXT DEFAULT CURRENT_TIMESTAMP)""")
    con.execute("""CREATE TABLE IF NOT EXISTS downloads(
        id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER, url TEXT,
        status TEXT, created_at TEXT DEFAULT CURRENT_TIMESTAMP)""")
    con.execute("""CREATE TABLE IF NOT EXISTS settings(
        key TEXT PRIMARY KEY, value TEXT)""")
    con.commit()
    return con

def setting(key, default):
    con = db()
    row = con.execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
    con.close()
    return row[0] if row else default

def set_setting(key, value):
    con = db()
    con.execute("INSERT INTO settings(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                (key, str(value)))
    con.commit()
    con.close()

def is_admin(uid): return uid == OWNER_ID

def main_menu():
    kb = InlineKeyboardBuilder()
    kb.button(text="📥 Download Video", callback_data="download")
    kb.button(text="📊 My Stats", callback_data="mystats")
    kb.button(text="ℹ️ Help", callback_data="help")
    kb.button(text="📢 Updates Channel", url=setting("channel_url", "https://t.me/"))
    kb.adjust(1, 2, 1)
    return kb.as_markup()

def admin_menu():
    kb = InlineKeyboardBuilder()
    for label, data in [
        ("📊 Dashboard", "ad_stats"), ("👥 Users", "ad_users"),
        ("📢 Broadcast", "ad_broadcast"), ("✏️ Welcome Text", "ad_welcome"),
        ("🔗 Channel Link", "ad_channel"), ("🛠 Maintenance", "ad_maintenance"),
        ("📜 Recent Downloads", "ad_downloads")
    ]:
        kb.button(text=label, callback_data=data)
    kb.adjust(2, 2, 1, 1, 1)
    return kb.as_markup()

def safe_url(url):
    p = urlparse(url)
    if p.scheme not in ("http", "https") or not p.netloc:
        return False
    host = p.netloc.lower().split(":")[0]
    allowed = ("youtube.com", "youtu.be", "facebook.com", "fb.watch",
               "instagram.com", "www.youtube.com", "m.youtube.com",
               "www.facebook.com", "www.instagram.com")
    return any(host == d or host.endswith("." + d) for d in allowed)

def progress_text(percent, phase="ডাউনলোড হচ্ছে"):
    blocks = 10
    filled = max(0, min(blocks, int(percent / 10)))
    bar = "🟪" * filled + "⬛" * (blocks - filled)
    return f"⚡ <b>{phase}</b>\n{bar} <b>{percent:.0f}%</b>\n\n👑 Premium Video Bot"

async def do_download(message: Message, url: str):
    uid = message.from_user.id
    if not safe_url(url):
        await message.answer("❌ সঠিক YouTube, Facebook বা Instagram URL দিন।")
        return

    status = await message.answer("🔎 <b>লিংক পরীক্ষা করা হচ্ছে...</b>")
    tmpdir = tempfile.mkdtemp(prefix="pvd_", dir=str(DOWNLOAD_DIR))
    last_update = 0
    loop = asyncio.get_running_loop()

    def hook(data):
        nonlocal last_update
        if data.get("status") == "downloading":
            total = data.get("total_bytes") or data.get("total_bytes_estimate")
            downloaded = data.get("downloaded_bytes", 0)
            pct = (downloaded / total * 100) if total else 0
            now = int(pct // 5)
            if now > last_update:
                last_update = now
                asyncio.run_coroutine_threadsafe(
                    status.edit_text(progress_text(pct)), loop
                )

    try:
        # This downloader is intended only for videos the user owns or has permission to download.
        opts = {
            "outtmpl": str(Path(tmpdir) / "%(title).80s.%(ext)s"),
            "format": f"best[height<={MAX_HEIGHT}][ext=mp4]/best[height<={MAX_HEIGHT}]",
            "merge_output_format": "mp4",
            "noplaylist": True,
            "quiet": True,
            "no_warnings": True,
            "max_filesize": MAX_FILE_MB * 1024 * 1024,
            "socket_timeout": 20,
            "retries": 2,
            "progress_hooks": [hook],
        }
        def extract():
            with yt_dlp.YoutubeDL(opts) as ydl:
                info = ydl.extract_info(url, download=True)
                return info
        info = await loop.run_in_executor(None, extract)
        paths = [p for p in Path(tmpdir).glob("*") if p.is_file()]
        if not paths:
            raise RuntimeError("No media file was produced.")
        media = max(paths, key=lambda p: p.stat().st_size)
        size_mb = media.stat().st_size / (1024 * 1024)
        if size_mb > MAX_FILE_MB:
            raise RuntimeError(f"File is larger than the configured {MAX_FILE_MB} MB limit.")
        await status.edit_text("📤 <b>Telegram-এ পাঠানো হচ্ছে...</b>")
        caption = f"✅ <b>Download complete!</b>\n🎬 {str(info.get('title','Video'))[:700]}\n📦 {size_mb:.1f} MB"
        if media.suffix.lower() in (".mp4", ".mov", ".mkv", ".webm"):
            await message.answer_video(FSInputFile(media), caption=caption, supports_streaming=True)
        else:
            await message.answer_document(FSInputFile(media), caption=caption)
        con = db()
        con.execute("INSERT INTO downloads(user_id,url,status) VALUES(?,?,?)", (uid, url, "success"))
        con.commit(); con.close()
        await status.delete()
    except Exception as e:
        log.exception("download failed")
        con = db()
        con.execute("INSERT INTO downloads(user_id,url,status) VALUES(?,?,?)", (uid, url, "failed"))
        con.commit(); con.close()
        await status.edit_text("❌ <b>ডাউনলোড করা যায়নি।</b>\nলিংকটি পাবলিক কি না, আপনার ডাউনলোডের অনুমতি আছে কি না এবং ভিডিওটি সাপোর্টেড কি না যাচাই করুন।")
    finally:
        shutil.rmtree(tmpdir, ignore_errors=True)

@dp.message(CommandStart())
async def start(message: Message):
    u = message.from_user
    con = db()
    con.execute("INSERT INTO users(user_id,username,first_name) VALUES(?,?,?) ON CONFLICT(user_id) DO UPDATE SET username=excluded.username, first_name=excluded.first_name",
                (u.id, u.username or "", u.first_name or ""))
    row = con.execute("SELECT banned FROM users WHERE user_id=?", (u.id,)).fetchone()
    con.commit(); con.close()
    if row and row[0]:
        await message.answer("⛔ আপনার অ্যাকাউন্টে বট ব্যবহারের অনুমতি নেই।"); return
    welcome = setting("welcome", "👑 <b>PREMIUM VIDEO DOWNLOADER</b>\n\nআসসালামু আলাইকুম! 🎬\nঅনুমতিপ্রাপ্ত পাবলিক ভিডিওর লিংক পাঠান।")
    await message.answer(welcome, reply_markup=main_menu())

@dp.message(Command("admin"))
async def admin(message: Message):
    if not is_admin(message.from_user.id): return
    await message.answer("👑 <b>SUPER ADMIN PANEL</b>\nসব কন্ট্রোল এখান থেকে পরিচালনা করুন।", reply_markup=admin_menu())

@dp.callback_query(F.data == "download")
async def ask_link(c: CallbackQuery):
    await c.message.answer("🔗 YouTube / Facebook / Instagram-এর অনুমতিপ্রাপ্ত পাবলিক ভিডিও লিংক পাঠান।")
    await c.answer()

@dp.callback_query(F.data == "help")
async def help_cb(c: CallbackQuery):
    await c.message.answer("📌 ব্যবহার: /start চাপুন, তারপর সমর্থিত ভিডিওর লিংক পাঠান।\nশুধু নিজের বা ডাউনলোডের অনুমতি থাকা কনটেন্ট ব্যবহার করুন। Private/DRM/login-protected কনটেন্ট সমর্থিত নয়.")
    await c.answer()

@dp.callback_query(F.data == "mystats")
async def my_stats(c: CallbackQuery):
    con = db()
    total = con.execute("SELECT COUNT(*) FROM downloads WHERE user_id=?", (c.from_user.id,)).fetchone()[0]
    ok = con.execute("SELECT COUNT(*) FROM downloads WHERE user_id=? AND status='success'", (c.from_user.id,)).fetchone()[0]
    con.close()
    await c.message.answer(f"📊 <b>Your Statistics</b>\n📥 মোট চেষ্টা: {total}\n✅ সফল: {ok}")
    await c.answer()

@dp.callback_query(F.data.startswith("ad_"))
async def admin_actions(c: CallbackQuery):
    if not is_admin(c.from_user.id):
        await c.answer("Not allowed", show_alert=True); return
    action = c.data
    con = db()
    if action == "ad_stats":
        users = con.execute("SELECT COUNT(*) FROM users").fetchone()[0]
        downloads = con.execute("SELECT COUNT(*) FROM downloads").fetchone()[0]
        success = con.execute("SELECT COUNT(*) FROM downloads WHERE status='success'").fetchone()[0]
        await c.message.answer(f"📊 <b>Dashboard</b>\n👥 Users: {users}\n📥 Downloads: {downloads}\n✅ Successful: {success}")
    elif action == "ad_users":
        users = con.execute("SELECT COUNT(*) FROM users WHERE banned=0").fetchone()[0]
        await c.message.answer(f"👥 Active users: {users}\nBan/unban command: /ban USER_ID or /unban USER_ID")
    elif action == "ad_downloads":
        rows = con.execute("SELECT user_id,status,created_at FROM downloads ORDER BY id DESC LIMIT 10").fetchall()
        body = "\n".join(f"• {r[0]} — {r[1]} — {r[2]}" for r in rows) or "No downloads yet."
        await c.message.answer("📜 <b>Recent Downloads</b>\n" + body)
    elif action == "ad_welcome":
        user_states[c.from_user.id] = "welcome"
        await c.message.answer("নতুন Welcome Message পাঠান:")
    elif action == "ad_channel":
        user_states[c.from_user.id] = "channel"
        await c.message.answer("নতুন Channel URL পাঠান:")
    elif action == "ad_broadcast":
        user_states[c.from_user.id] = "broadcast"
        await c.message.answer("Broadcast-এর মেসেজ পাঠান:")
    elif action == "ad_maintenance":
        current = setting("maintenance", "off")
        new = "off" if current == "on" else "on"
        set_setting("maintenance", new)
        await c.message.answer(f"🛠 Maintenance Mode: <b>{new.upper()}</b>")
    con.close()
    await c.answer()

@dp.message(Command("ban"))
async def ban_user(message: Message):
    if not is_admin(message.from_user.id): return
    parts = (message.text or "").split()
    if len(parts) != 2 or not parts[1].isdigit():
        await message.answer("ব্যবহার: /ban USER_ID"); return
    con = db(); con.execute("UPDATE users SET banned=1 WHERE user_id=?", (int(parts[1]),)); con.commit(); con.close()
    await message.answer("⛔ User banned (যদি user database-এ থাকে)।")

@dp.message(Command("unban"))
async def unban_user(message: Message):
    if not is_admin(message.from_user.id): return
    parts = (message.text or "").split()
    if len(parts) != 2 or not parts[1].isdigit():
        await message.answer("ব্যবহার: /unban USER_ID"); return
    con = db(); con.execute("UPDATE users SET banned=0 WHERE user_id=?", (int(parts[1]),)); con.commit(); con.close()
    await message.answer("✅ User unbanned (যদি user database-এ থাকে)।")

@dp.message()
async def all_messages(message: Message):
    uid = message.from_user.id
    if is_admin(uid) and uid in user_states:
        mode = user_states.pop(uid)
        value = message.text or ""
        if mode == "welcome":
            set_setting("welcome", value)
            await message.answer("✅ Welcome Message updated.")
        elif mode == "channel":
            if not value.startswith(("https://t.me/", "http://t.me/")):
                await message.answer("সঠিক Telegram channel URL দিন।"); return
            set_setting("channel_url", value)
            await message.answer("✅ Channel link updated.")
        elif mode == "broadcast":
            con = db(); ids = [r[0] for r in con.execute("SELECT user_id FROM users WHERE banned=0").fetchall()]; con.close()
            sent = 0
            for target in ids:
                try:
                    await bot.send_message(target, value)
                    sent += 1
                    await asyncio.sleep(0.04)
                except Exception:
                    pass
            await message.answer(f"📢 Broadcast complete: {sent}/{len(ids)}")
        return

    con = db()
    row = con.execute("SELECT banned FROM users WHERE user_id=?", (uid,)).fetchone()
    con.close()
    if row and row[0]:
        await message.answer("⛔ আপনার অ্যাকাউন্টে বট ব্যবহারের অনুমতি নেই।"); return
    if setting("maintenance", "off") == "on" and not is_admin(uid):
        await message.answer("🛠 বট বর্তমানে Maintenance Mode-এ আছে। পরে চেষ্টা করুন।"); return
    text = (message.text or "").strip()
    if text.startswith(("http://", "https://")):
        await do_download(message, text)
    else:
        await message.answer("👋 ভিডিও লিংক পাঠান অথবা /start চাপুন।")

async def main():
    db().close()
    await dp.start_polling(bot)

if __name__ == "__main__":
    asyncio.run(main())
