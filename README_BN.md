# 👑 Premium Video Bot (v2)

Aiogram 3 ভিত্তিক Telegram বট — **Premium Emoji UI** + **Full Admin Panel**।
শুধু নিজের বা ডাউনলোডের অনুমতি থাকা ভিডিও ব্যবহার করুন। Private / DRM / login-protected কনটেন্ট সমর্থিত নয়।

## কী কী ঠিক করা হয়েছে (পুরনো ভার্সনের ভুল)
- ফাইল লিমিট ছিল 1800 MB, কিন্তু Telegram সাধারণ Bot API-তে 50 MB-এর বেশি আপলোড নেয় না → এখন ডিফল্ট 49 MB (Local Bot API দিলে 2000 MB)।
- ভিডিওর title/লিংক HTML escape হতো না → মেসেজ ফেইল হতো। এখন escape করা হয়।
- Ban / Maintenance শুধু টেক্সট মেসেজে কাজ করত, বাটনে করত না। এখন Middleware সব জায়গায় চেক করে।
- `/start` না দিলে user database-এ যেত না, তাই ban/broadcast কাজ করত না। এখন প্রথম মেসেজেই রেজিস্টার হয়।
- Progress bar update-এ error/flood হতো → এখন সময়-ভিত্তিক throttle ও safe edit।
- Render-এ ffmpeg না থাকায় HD merge ফেইল করত → `imageio-ffmpeg` যোগ করা হয়েছে।
- YouTube এখন yt-dlp-এর জন্য JavaScript runtime চায় → `yt-dlp[default]` ও `deno` requirements-এ যোগ করা হয়েছে (বট নিজেই খুঁজে নেয়)।
- Render health check-এর handler ঠিক করা হয়েছে।
- Broadcast এখন যেকোনো মেসেজ (ছবি/ভিডিও/Premium emoji সহ) পাঠাতে পারে, blocked user আলাদা করে, flood-wait সামলায়।
- URL যাচাই আরও নিরাপদ (`youtube.com.evil.com` টাইপ লিংক আটকায়)।

## নতুন ফিচার
- 💎 **Premium Emoji**: মেসেজ ও বাটন আইকনে Telegram Premium custom emoji। না চললে নিজে থেকেই সাধারণ emoji-তে ফিরে যায়, বট ভাঙে না।
- 🎬 Quality picker (360p–2160p + MP3), Queue, একজন user-এর একসাথে একটি ডাউনলোড।
- ⭐ VIP system, দৈনিক লিমিট, Force-join চ্যানেল, Maintenance mode।

## Admin Panel (`/admin`) — শুধু Admin ID `6397224347`
| বাটন | কাজ |
|---|---|
| 📊 Dashboard | user/download/VIP/ব্যর্থ/uptime/DB সাইজ |
| 👥 Users | পেজিনেশন, সার্চ (ID/@username), Ban/Unban, VIP +7/30/365 দিন, সরাসরি মেসেজ |
| 📣 Broadcast | যেকোনো মেসেজ, কনফার্মেশন সহ, রিপোর্ট সহ |
| ⭐ Emoji Manager | slot অনুযায়ী Premium emoji সেট, Bulk Set, Test, Reset, ON/OFF |
| ⚙️ Settings | Maintenance, Welcome text (Premium emoji সহ), Channel link, Force Join, Daily limit, Max quality |
| 📥 Downloads | শেষ ১৫টি ডাউনলোড |
| 📤 Export Users | users.csv |
| 🔒 Admins | Owner অন্য Admin যোগ/বাদ দিতে পারেন |

কমান্ড: `/ban ID` `/unban ID` `/vip ID DAYS` `/addadmin ID` `/rmadmin ID` `/cancel` `/id`

## Premium Emoji কীভাবে সেট করবেন
1. `/admin` → **Emoji Manager**
2. কোনো slot (যেমন Crown) ট্যাপ করুন → একটি Premium emoji পাঠান। অথবা **Bulk Set** দিয়ে একসাথে অনেকগুলো।
3. **Test** চাপুন।

⚠️ Telegram নিয়ম অনুযায়ী মেসেজ-টেক্সটে custom emoji সাধারণত শুধু সেই বটে চলে যেটার **Fragment-এ অতিরিক্ত username** কেনা আছে (বা বাটন আইকনের শর্ত পূরণ করে)। শর্ত পূরণ না হলে Telegram সাধারণ emoji দেখাবে। Test বাটনে বোঝা যাবে।

## Deploy (Render)
1. @BotFather থেকে token নিন।
2. Repository-তে আপলোড করে Render-এ Blueprint দিয়ে `render.yaml` ব্যবহার করুন।
3. Environment-এ `BOT_TOKEN` দিন (`ADMIN_ID` আগে থেকেই `6397224347`)।
4. Deploy শেষে বটে `/start` দিন (Owner-কে প্রথমবার /start দিতে হবে, তারপর `/admin`)।
- Database স্থায়ী রাখতে চাইলে persistent disk লাগবে (`render.yaml`-এর কমেন্ট দেখুন)।
- Free plan-এ সার্ভিস ঘুমিয়ে যেতে পারে; পাশাপাশি YouTube অনেক সময় data-center IP ব্লক করে।

## VPS
```bash
sudo apt update && sudo apt install -y python3 python3-venv ffmpeg
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
export BOT_TOKEN='YOUR_TOKEN' ADMIN_ID='6397224347'
python bot.py
```
Token কখনো public repository-তে রাখবেন না। YouTube/Instagram পরিবর্তন হলে `pip install -U yt-dlp` করে রিস্টার্ট দিন।
