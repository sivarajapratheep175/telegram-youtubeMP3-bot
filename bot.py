import os
import re
import json
import shutil
import asyncio
import logging
import secrets
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse

import yt_dlp
from yt_dlp.utils import DownloadError
from dotenv import load_dotenv
from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Message, Update
from telegram.ext import (
    ApplicationBuilder,
    CallbackQueryHandler,
    CommandHandler,
    ContextTypes,
    MessageHandler,
    filters,
)

load_dotenv()

BOT_TOKEN = os.getenv("BOT_TOKEN")

MAX_FILE_SIZE = 49 * 1024 * 1024      # Telegram bot upload limit is 50 MB
AUDIO_BITRATES = (128, 192, 320)
MAX_PARALLEL_JOBS = 2                  # protects small Render instances (RAM/CPU)

logging.basicConfig(level=logging.INFO)
logging.getLogger("httpx").setLevel(logging.WARNING)   # keeps BOT_TOKEN out of logs
logging.getLogger("httpcore").setLevel(logging.WARNING)
logger = logging.getLogger(__name__)

job_slots = None        # asyncio.Semaphore, created inside the event loop
active_users = set()    # one download at a time per user


class UserError(Exception):
    """An error whose message is safe to show to the user."""


# --------------------------------------------------------------------------
# Health server (Render needs an open port for web services)
# --------------------------------------------------------------------------
class HealthCheckHandler(BaseHTTPRequestHandler):

    def _reply(self, send_body):
        if self.path in ("/", "/health", "/healthz"):
            body = json.dumps({
                "status": "ok",
                "service": "SPLANJOX YouTube Audio Bot",
            }).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            if send_body:
                self.wfile.write(body)
            return
        self.send_error(404)

    def do_GET(self):
        self._reply(True)

    def do_HEAD(self):           # uptime monitors often use HEAD
        self._reply(False)

    def log_message(self, format, *args):
        pass                     # keep logs clean


def start_health_server():
    try:
        port = int(os.getenv("PORT", "10000"))
    except ValueError:
        raise ValueError("PORT must be a valid integer")

    server = ThreadingHTTPServer(("0.0.0.0", port), HealthCheckHandler)
    logger.info("Health server listening on port %d", port)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


# --------------------------------------------------------------------------
# YouTube cookies (fixes "Sign in to confirm you're not a bot" on Render)
# --------------------------------------------------------------------------
def prepare_cookies():
    """
    Looks for cookies in:
      1. env var YOUTUBE_COOKIES  (full Netscape cookies.txt content)
      2. Render Secret File       /etc/secrets/cookies.txt
    yt-dlp writes back to the cookie file, and /etc/secrets is read-only,
    so we always work on a writable copy in the temp folder.
    """
    dest = Path(tempfile.gettempdir()) / "yt_cookies.txt"
    content = os.getenv("YOUTUBE_COOKIES")
    secret_file = Path(os.getenv("COOKIES_FILE", "/etc/secrets/cookies.txt"))

    if content:
        dest.write_text(content.replace("\\n", "\n"), encoding="utf-8")
    elif secret_file.is_file():
        shutil.copyfile(secret_file, dest)
    else:
        logger.warning("No YouTube cookies found. Downloads may be blocked on cloud servers.")
        return None

    logger.info("YouTube cookies loaded.")
    return str(dest)


COOKIE_FILE = None


# --------------------------------------------------------------------------
# Helpers
# --------------------------------------------------------------------------
def valid_youtube_url(url):
    try:
        parsed = urlparse(url)
        host = (parsed.hostname or "").lower()
        allowed = {
            "youtube.com",
            "www.youtube.com",
            "m.youtube.com",
            "youtu.be",
            "music.youtube.com",
        }
        return (
            parsed.scheme in ("https", "http")
            and host in allowed
            and (
                host == "youtu.be"
                or parsed.path.startswith(("/watch", "/shorts/", "/live/", "/embed/"))
            )
        )
    except Exception:
        return False


def friendly_download_error(error):
    text = str(error).lower()
    if "confirm you" in text and "bot" in text:
        logger.error("YouTube is blocking this server. Add cookies (see README/notes).")
        return "YouTube is blocking the server right now. Please try again later."
    if "private video" in text:
        return "This video is private."
    if "sign in" in text and "age" in text:
        return "This video is age-restricted and cannot be downloaded."
    if "not available" in text or "unavailable" in text:
        return "This video is unavailable (removed or blocked in this region)."
    if "copyright" in text:
        return "This video is blocked for copyright reasons."
    if "members-only" in text or "members only" in text:
        return "This video is for channel members only."
    return "Unable to download this video. Please try another link."


def safe_filename(title):
    cleaned = re.sub(r'[\\/:*?"<>|\x00-\x1f]+', "", title).strip()
    return (cleaned[:60] or "audio") + ".mp3"


def convert_audio(url, output_folder, bitrate):
    options = {
        "format": "bestaudio/best",
        "outtmpl": str(Path(output_folder) / "%(id)s.%(ext)s"),
        "noplaylist": True,
        "quiet": True,
        "no_warnings": True,
        "socket_timeout": 30,
        "retries": 3,
        "max_filesize": MAX_FILE_SIZE,
        "postprocessors": [
            {
                "key": "FFmpegExtractAudio",
                "preferredcodec": "mp3",
                "preferredquality": str(bitrate),
            }
        ],
    }
    if COOKIE_FILE:
        options["cookiefile"] = COOKIE_FILE

    try:
        with yt_dlp.YoutubeDL(options) as ydl:
            # Step 1: get info only, and reject bad videos BEFORE downloading
            info = ydl.extract_info(url, download=False)

            if info.get("is_live") or info.get("live_status") in ("is_live", "is_upcoming"):
                raise UserError("Live streams cannot be converted.")

            duration = info.get("duration") or 0
            estimated_size = duration * bitrate * 1000 / 8
            if estimated_size > MAX_FILE_SIZE:
                max_minutes = int(MAX_FILE_SIZE / (bitrate * 1000 / 8) / 60)
                raise UserError(
                    f"This video is too long for {bitrate} kbps "
                    f"(Telegram limit is 50 MB, about {max_minutes} min at this quality). "
                    "Try a lower bitrate."
                )

            # Step 2: download + convert using the info we already have
            ydl.process_ie_result(info, download=True)

    except DownloadError as error:
        raise UserError(friendly_download_error(error)) from error

    audio_files = list(Path(output_folder).glob("*.mp3"))
    if not audio_files:
        raise RuntimeError("MP3 conversion failed.")

    audio_path = audio_files[0]
    if audio_path.stat().st_size > MAX_FILE_SIZE:
        raise UserError("The MP3 is larger than Telegram's 50 MB limit. Try a lower bitrate.")

    return audio_path, info.get("title", "YouTube Audio"), info.get("uploader"), duration


# --------------------------------------------------------------------------
# Handlers
# --------------------------------------------------------------------------
async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text(
        "🎵 Welcome to SPLANJOX YouTube Audio Bot!\n\n"
        "Send a YouTube URL for audio extraction "
        "when you own or have permission to download the content.\n\n"
        "🎧 Output: MP3\n"
        "🔊 Choose 128, 192, or 320 kbps for each download.\n\n"
        "/help - Instructions"
    )


async def help_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text(
        "📖 How to use:\n\n"
        "1. Copy an eligible YouTube video URL.\n"
        "2. Send the URL to this bot.\n"
        "3. Choose 128, 192, or 320 kbps.\n"
        "4. Wait for audio processing and receive the MP3.\n\n"
        "Limit: the MP3 must be under 50 MB (about 50 min at 128 kbps).\n"
        "Only use content you are authorized to download."
    )


async def handle_url(update: Update, context: ContextTypes.DEFAULT_TYPE):
    message = update.message
    if message is None or message.text is None:
        return

    url = message.text.strip()

    if not valid_youtube_url(url):
        await message.reply_text("❌ Please send a valid YouTube video URL.")
        return

    selection_id = secrets.token_hex(6)
    context.user_data["pending_download"] = {"id": selection_id, "url": url}

    buttons = [
        InlineKeyboardButton(
            f"{bitrate} kbps",
            callback_data=f"mp3:{selection_id}:{bitrate}",
        )
        for bitrate in AUDIO_BITRATES
    ]

    await message.reply_text(
        "Choose MP3 bitrate for this download:",
        reply_markup=InlineKeyboardMarkup([buttons]),
    )


async def handle_quality_choice(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    if query is None:
        return

    parts = (query.data or "").split(":")
    if len(parts) != 3 or parts[0] != "mp3":
        await query.answer("Invalid download selection.", show_alert=True)
        return

    try:
        bitrate = int(parts[2])
    except ValueError:
        await query.answer("Invalid download selection.", show_alert=True)
        return

    pending = context.user_data.get("pending_download")
    if (
        not isinstance(pending, dict)
        or pending.get("id") != parts[1]
        or bitrate not in AUDIO_BITRATES
    ):
        await query.answer("This selection expired. Please send the URL again.", show_alert=True)
        return

    status = query.message
    if not isinstance(status, Message):
        await query.answer("This download can no longer be started.", show_alert=True)
        return

    url = pending.get("url")
    if not isinstance(url, str) or not valid_youtube_url(url):
        context.user_data.pop("pending_download", None)
        await query.answer("Invalid download URL.", show_alert=True)
        return

    user_id = query.from_user.id
    if user_id in active_users:
        await query.answer("You already have a download running. Please wait.", show_alert=True)
        return

    context.user_data.pop("pending_download", None)
    await query.answer()

    active_users.add(user_id)
    try:
        await process_audio(url, status, bitrate)
    finally:
        active_users.discard(user_id)


async def process_audio(url, status, bitrate):
    await status.edit_text("⏳ Waiting for a free slot...")

    async with job_slots:
        await status.edit_text("⏳ Processing audio...\nPlease wait.")

        try:
            with tempfile.TemporaryDirectory() as temp_dir:
                audio_path, title, uploader, duration = await asyncio.to_thread(
                    convert_audio, url, temp_dir, bitrate
                )

                await status.edit_text("✅ Audio conversion completed!\n📤 Uploading MP3...")

                with open(audio_path, "rb") as audio:
                    await status.reply_audio(
                        audio=audio,
                        title=title[:64],
                        performer=(uploader or "")[:64] or None,
                        duration=int(duration) if duration else None,
                        filename=safe_filename(title),
                        caption=f"🎵 Converted by SPLANJOX • {bitrate} kbps",
                        read_timeout=300,
                        write_timeout=300,
                        connect_timeout=30,
                    )

            await status.delete()

        except UserError as error:
            await status.edit_text(f"⚠️ {error}")

        except Exception:
            logger.exception("Audio processing failed")
            await status.edit_text("❌ Unable to process this audio.\nPlease try again later.")


async def error_handler(update, context: ContextTypes.DEFAULT_TYPE):
    logger.error("Unhandled error", exc_info=context.error)


async def post_init(app):
    global job_slots
    job_slots = asyncio.Semaphore(MAX_PARALLEL_JOBS)


def main():
    global COOKIE_FILE

    if not BOT_TOKEN:
        raise ValueError("BOT_TOKEN missing in .env")

    COOKIE_FILE = prepare_cookies()
    health_server = start_health_server()

    app = (
        ApplicationBuilder()
        .token(BOT_TOKEN)
        .concurrent_updates(True)       # one slow download must not block other users
        .connect_timeout(30)
        .read_timeout(30)
        .write_timeout(60)
        .pool_timeout(30)
        .post_init(post_init)
        .build()
    )

    app.add_handler(CommandHandler("start", start))
    app.add_handler(CommandHandler("help", help_command))
    app.add_handler(CallbackQueryHandler(handle_quality_choice, pattern=r"^mp3:"))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, handle_url))
    app.add_error_handler(error_handler)

    logger.info("SPLANJOX YouTube Audio Bot started.")

    try:
        app.run_polling(
            allowed_updates=Update.ALL_TYPES,
            drop_pending_updates=True,
        )
    finally:
        health_server.shutdown()
        health_server.server_close()


if __name__ == "__main__":
    main()