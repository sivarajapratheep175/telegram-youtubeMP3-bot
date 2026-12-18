
import os
import re
import asyncio
import logging
import tempfile
import json
import secrets
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from pathlib import Path
from urllib.parse import urlparse

import yt_dlp

from dotenv import load_dotenv
from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Message, Update
from telegram.ext import (
    ApplicationBuilder,
    CallbackQueryHandler,
    CommandHandler,
    MessageHandler,
    ContextTypes,
    filters,
)

load_dotenv()

BOT_TOKEN = os.getenv("BOT_TOKEN")

MAX_FILE_SIZE = 49 * 1024 * 1024
AUDIO_BITRATES = (128, 192, 320)

logging.basicConfig(level=logging.INFO)
logging.getLogger("httpx").setLevel(logging.WARNING)
logging.getLogger("httpcore").setLevel(logging.WARNING)
logger = logging.getLogger(__name__)


class HealthCheckHandler(BaseHTTPRequestHandler):

    def do_GET(self):
        if self.path in ("/", "/health", "/healthz"):
            body = json.dumps({
                "status": "ok",
                "service": "SPLANJOX YouTube Audio Bot",
            }).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return

        self.send_error(404)

    def log_message(self, format, *args):
        logger.info("HTTP health check: %s", format % args)


def start_health_server():
    try:
        port = int(os.getenv("PORT", "10000"))
    except ValueError:
        raise ValueError("PORT must be a valid integer")

    server = ThreadingHTTPServer(("0.0.0.0", port), HealthCheckHandler)
    logger.info("Health server listening on port %d", port)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server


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


def convert_audio(url, output_folder, bitrate):

    output_template = str(
        Path(output_folder) / "%(title).100s.%(ext)s"
    )

    options = {
        "format": "bestaudio/best",
        "outtmpl": output_template,
        "noplaylist": True,
        "quiet": True,
        "no_warnings": True,
        "socket_timeout": 30,
        "retries": 2,
        "max_filesize": MAX_FILE_SIZE,
        "postprocessors": [
            {
                "key": "FFmpegExtractAudio",
                "preferredcodec": "mp3",
                "preferredquality": str(bitrate),
            }
        ],
    }

    with yt_dlp.YoutubeDL(options) as ydl:

        info = ydl.extract_info(url, download=True)

        title = info.get("title", "YouTube Audio")

        audio_files = list(
            Path(output_folder).glob("*.mp3")
        )

        if not audio_files:
            raise RuntimeError("MP3 conversion failed.")

        audio_path = audio_files[0]

        if audio_path.stat().st_size > MAX_FILE_SIZE:
            raise ValueError("Audio exceeds Telegram upload limit.")

        return audio_path, title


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
        "Only use content you are authorized to download."
    )


async def handle_url(update: Update, context: ContextTypes.DEFAULT_TYPE):

    message = update.message
    if message is None or message.text is None:
        return

    url = message.text.strip()

    if not valid_youtube_url(url):

        await message.reply_text(
            "❌ Please send a valid YouTube video URL."
        )
        return

    selection_id = secrets.token_hex(6)
    context.user_data["pending_download"] = {
        "id": selection_id,
        "url": url,
    }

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


async def handle_quality_choice(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
):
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
        await query.answer(
            "This selection expired. Please send the URL again.",
            show_alert=True,
        )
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

    context.user_data.pop("pending_download", None)
    await query.answer()
    await process_audio(url, status, bitrate)


async def process_audio(url, status, bitrate):
    await status.edit_text("⏳ Processing audio...\nPlease wait.")

    try:

        with tempfile.TemporaryDirectory() as temp_dir:

            audio_path, title = await asyncio.to_thread(
                convert_audio,
                url,
                temp_dir,
                bitrate,
            )

            await status.edit_text(
                "✅ Audio conversion completed!\n"
                "📤 Uploading MP3..."
            )

            with open(audio_path, "rb") as audio:

                await status.reply_audio(
                    audio=audio,
                    title=title[:64],
                    filename="SPLANJOX_Audio.mp3",
                    caption=f"🎵 Converted by SPLANJOX • {bitrate} kbps"
                )

        await status.delete()

    except ValueError as error:

        await status.edit_text(f"⚠️ {error}")

    except Exception:

        logger.exception("Audio processing failed")

        await status.edit_text(
            "❌ Unable to process this audio.\n"
            "Please try again later."
        )


def main():

    if not BOT_TOKEN:
        raise ValueError("BOT_TOKEN missing in .env")

    health_server = start_health_server()

    app = (
        ApplicationBuilder()
        .token(BOT_TOKEN)
        .build()
    )

    app.add_handler(CommandHandler("start", start))
    app.add_handler(CommandHandler("help", help_command))
    app.add_handler(CallbackQueryHandler(handle_quality_choice, pattern=r"^mp3:"))

    app.add_handler(
        MessageHandler(
            filters.TEXT & ~filters.COMMAND,
            handle_url
        )
    )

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
