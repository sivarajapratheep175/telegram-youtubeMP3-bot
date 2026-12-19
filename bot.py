import os
import json
import shutil
import asyncio
import logging
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse

import yt_dlp
from dotenv import load_dotenv
from telegram import Update
from telegram.ext import ApplicationBuilder, CommandHandler, ContextTypes, MessageHandler, filters

load_dotenv()
BOT_TOKEN = os.getenv("BOT_TOKEN")
DEBUG = os.getenv("DEBUG") == "1"      # DEBUG=1 -> show the real error in chat
MAX_SIZE = 49 * 1024 * 1024            # Telegram limit ~50 MB
BITRATE = "192"

logging.basicConfig(level=logging.INFO)
logging.getLogger("httpx").setLevel(logging.WARNING)
log = logging.getLogger(__name__)


# ---------- tiny web server (Render needs an open port) ----------
class Health(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.end_headers()
        self.wfile.write(b"ok")

    do_HEAD = do_GET

    def log_message(self, *args):
        pass


def start_health_server():
    port = int(os.getenv("PORT", "10000"))
    server = ThreadingHTTPServer(("0.0.0.0", port), Health)
    threading.Thread(target=server.serve_forever, daemon=True).start()


# ---------- cookies (helps when YouTube blocks Render) ----------
def load_cookies():
    dest = Path(tempfile.gettempdir()) / "cookies.txt"
    secret = Path("/etc/secrets/cookies.txt")      # Render Secret File
    if secret.is_file():
        shutil.copyfile(secret, dest)              # copy, because yt-dlp writes to it
        return str(dest)
    return None


COOKIES = load_cookies()


# ---------- download ----------
def is_youtube(url):
    host = (urlparse(url).hostname or "").lower()
    return host in ("youtu.be", "youtube.com", "www.youtube.com", "m.youtube.com", "music.youtube.com")


def download_mp3(url, folder):
    options = {
        "format": "bestaudio/best",
        "outtmpl": f"{folder}/%(id)s.%(ext)s",
        "noplaylist": True,
        "quiet": True,
        "max_filesize": MAX_SIZE,
        "postprocessors": [{
            "key": "FFmpegExtractAudio",
            "preferredcodec": "mp3",
            "preferredquality": BITRATE,
        }],
    }
    if COOKIES:
        options["cookiefile"] = COOKIES

    with yt_dlp.YoutubeDL(options) as ydl:
        info = ydl.extract_info(url, download=True)

    files = list(Path(folder).glob("*.mp3"))
    if not files:
        raise RuntimeError("MP3 file not created (maybe file too big)")
    return files[0], info.get("title", "Audio")


# ---------- telegram ----------
async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text("🎵 Send me a YouTube link, I will send you the MP3.")


async def handle_link(update: Update, context: ContextTypes.DEFAULT_TYPE):
    url = (update.message.text or "").strip()
    if not is_youtube(url):
        await update.message.reply_text("❌ Please send a valid YouTube link.")
        return

    status = await update.message.reply_text("⏳ Downloading...")
    try:
        with tempfile.TemporaryDirectory() as folder:
            path, title = await asyncio.to_thread(download_mp3, url, folder)
            await status.edit_text("📤 Uploading...")
            with open(path, "rb") as f:
                await update.message.reply_audio(
                    audio=f,
                    title=title[:64],
                    read_timeout=300,
                    write_timeout=300,
                )
        await status.delete()
    except Exception as error:
        log.exception("Download failed")
        text = "❌ Download failed. Try another link."
        if DEBUG:
            text += f"\n\n{str(error)[:300]}"
        await status.edit_text(text)


def main():
    if not BOT_TOKEN:
        raise ValueError("BOT_TOKEN missing")
    start_health_server()

    app = (
        ApplicationBuilder()
        .token(BOT_TOKEN)
        .concurrent_updates(True)
        .write_timeout(60)
        .build()
    )
    app.add_handler(CommandHandler("start", start))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, handle_link))
    app.run_polling(drop_pending_updates=True)


if __name__ == "__main__":
    main()
