# 👑 Premium Video Downloader Bot

## অন্তর্ভুক্ত
- Aiogram 3 Telegram bot
- YouTube / Facebook / Instagram-এর অনুমতিপ্রাপ্ত পাবলিক ভিডিও লিংক প্রসেসিং
- Inline keyboard, emoji status, progress update
- Admin dashboard, broadcast, welcome text, channel URL, maintenance mode
- User stats, ban/unban, download history
- SQLite database
- Render worker configuration

## গুরুত্বপূর্ণ সীমাবদ্ধতা
শুধু নিজের বা ডাউনলোডের স্পষ্ট অনুমতি থাকা ভিডিও ব্যবহার করুন। Private, login-protected, DRM-protected বা access-control bypass করে কোনো কনটেন্ট নামানোর ব্যবস্থা নেই। প্ল্যাটফর্মের Terms এবং কপিরাইট আইন মেনে চলুন। 4K সব ভিডিওতে পাওয়া যায় না এবং Telegram-এর ফাইল/বট সীমা প্রযোজ্য।

## Telegram Bot তৈরি
1. @BotFather থেকে bot token নিন।
2. Render-এ এই repository deploy করুন।
3. Environment-এ `BOT_TOKEN` দিন।
4. `ADMIN_ID` হবে আপনার Telegram numeric user ID: `6397224347`।
5. Deploy শেষে bot-এ `/start` এবং `/admin` পরীক্ষা করুন।

## Render-এ
- New > Blueprint দিয়ে repository connect করুন এবং `render.yaml` ব্যবহার করুন।
- `BOT_TOKEN` secret হিসেবে দিন।
- Persistent disk `/var/data`-এ mount হবে।
- Free instance সবসময় চালু নাও থাকতে পারে; persistent disk ও worker availability আপনার plan-এর ওপর নির্ভর করে।

## VPS-এ
Ubuntu server-এ Python 3.11+ ইনস্টল করে:
```bash
sudo apt update
sudo apt install -y python3 python3-venv ffmpeg
mkdir premium-video-bot && cd premium-video-bot
# project files এখানে upload করুন
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
export BOT_TOKEN='YOUR_TOKEN'
export ADMIN_ID='6397224347'
python bot.py
```
Production-এ systemd service ব্যবহার করুন এবং token কখনো public repository-তে রাখবেন না।

## Admin কমান্ড
- `/admin` — Admin panel
- `/ban USER_ID` — User ban
- `/unban USER_ID` — User unban

## নোট
এটি একটি starter implementation, production-ready guarantee নয়। Render/VPS deploy করার আগে নিজের bot token দিয়ে test করুন। High-volume ব্যবহার, বড় ফাইল এবং platform-specific extractor পরিবর্তনের জন্য maintenance লাগতে পারে।
