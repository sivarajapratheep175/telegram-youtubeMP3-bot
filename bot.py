
import os
import asyncio
import shutil
import uuid
import json
import time
import re
import logging
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
import img2pdf
import qrcode
import yt_dlp

from telegram import (
    Update,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    ReplyKeyboardMarkup,
)

from telegram.ext import (
    ApplicationBuilder,
    CommandHandler,
    MessageHandler,
    CallbackQueryHandler,
    ContextTypes,
    PicklePersistence,
    filters,
)
from telegram.request import HTTPXRequest

from config import BOT_TOKEN
from services.downloader import (
    convert_video_to_telegram_mp4,
    extract_link_metadata,
    instagram_cookie_options,
    javascript_runtime_option,
    social_download_format_options,
    youtube_cookie_options,
)
from utils.links import extract_supported_url
from utils.progress import format_progress_percent


LOGGER = logging.getLogger(__name__)
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(name)s: %(message)s",
)
logging.getLogger("httpx").setLevel(logging.WARNING)
logging.getLogger("httpcore").setLevel(logging.WARNING)


class HealthCheckHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        body = b"Bot is running"
        self.send_response(200)
        self.send_header("Content-Type", "text/plain; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


def start_health_server():
    port = int(os.environ.get("PORT", 10000))
    server = HTTPServer(("0.0.0.0", port), HealthCheckHandler)
    threading.Thread(target=server.serve_forever, daemon=True).start()


DATA_DIR = os.path.abspath(os.environ.get("BOT_DATA_DIR", os.getcwd()))
BOT_FILES_DIR = os.path.join(DATA_DIR, "bot_files")
os.makedirs(BOT_FILES_DIR, exist_ok=True)


STORAGE_RETENTION_SECONDS = 3 * 24 * 60 * 60
STORAGE_WARNING_SECONDS = 24 * 60 * 60
STORAGE_CLEANUP_INTERVAL_SECONDS = 6 * 60 * 60
STORAGE_STATE_FILE = os.path.join(
    BOT_FILES_DIR,
    ".storage_cleanup_state.json",
)


def get_storage_chat_id(path):
    name = os.path.basename(os.path.normpath(path))
    match = re.match(r"^(?:social_)?(\d+)(?:_|\.|$)", name)
    return int(match.group(1)) if match else None


def load_storage_cleanup_state():
    if not os.path.isfile(STORAGE_STATE_FILE):
        return {"warnings": {}, "deletions": {}}

    try:
        with open(STORAGE_STATE_FILE, "r", encoding="utf-8") as state_file:
            state = json.load(state_file)
        state.setdefault("warnings", {})
        state.setdefault("deletions", {})
        return state
    except (OSError, json.JSONDecodeError):
        return {"warnings": {}, "deletions": {}}


def save_storage_cleanup_state(state):
    os.makedirs(os.path.dirname(STORAGE_STATE_FILE), exist_ok=True)
    temporary_file = STORAGE_STATE_FILE + ".tmp"
    with open(temporary_file, "w", encoding="utf-8") as state_file:
        json.dump(state, state_file)
    os.replace(temporary_file, STORAGE_STATE_FILE)


async def clean_old_storage(application):
    now = time.time()
    warning_cutoff = now - (STORAGE_RETENTION_SECONDS - STORAGE_WARNING_SECONDS)
    deletion_cutoff = now - STORAGE_RETENTION_SECONDS
    state = load_storage_cleanup_state()
    warning_chat_ids = set()
    deleted_chat_ids = set()
    storage_paths = []

    if os.path.isdir(BOT_FILES_DIR):
        for name in os.listdir(BOT_FILES_DIR):
            path = os.path.join(BOT_FILES_DIR, name)
            if name == ".storage_cleanup_state.json":
                continue
            if os.path.isfile(path) or os.path.isdir(path):
                storage_paths.append(path)

    for name in os.listdir(DATA_DIR):
        path = os.path.join(DATA_DIR, name)
        if not os.path.isfile(path):
            continue
        if re.match(r"^\d+(?:_|\.).*\.(?:img|pdf|png|mp3|mp4|m4a|webm|mkv|mov)$", name):
            storage_paths.append(path)

    for path in storage_paths:
        try:
            modified_at = os.path.getmtime(path)
        except OSError:
            continue

        chat_id = get_storage_chat_id(path)

        if modified_at <= deletion_cutoff:
            if chat_id is not None:
                deleted_chat_ids.add(chat_id)
            if os.path.isdir(path):
                shutil.rmtree(path, ignore_errors=True)
            else:
                try:
                    os.remove(path)
                except FileNotFoundError:
                    pass
        elif modified_at <= warning_cutoff and chat_id is not None:
            last_warning = float(state["warnings"].get(str(chat_id), 0))
            if now - last_warning >= 24 * 60 * 60:
                warning_chat_ids.add(chat_id)
                state["warnings"][str(chat_id)] = now

    save_storage_cleanup_state(state)

    for chat_id in warning_chat_ids:
        try:
            await application.bot.send_message(
                chat_id=chat_id,
                text="Storage notice: your older bot files are scheduled for automatic deletion after 3 days.",
            )
        except Exception:
            pass

    for chat_id in deleted_chat_ids:
        last_deletion = float(state["deletions"].get(str(chat_id), 0))
        if now - last_deletion >= 24 * 60 * 60:
            try:
                await application.bot.send_message(
                    chat_id=chat_id,
                    text="Storage cleanup complete: bot files older than 3 days have been automatically deleted.",
                )
                state["deletions"][str(chat_id)] = now
            except Exception:
                pass

    save_storage_cleanup_state(state)


async def storage_cleanup_loop(application):
    await clean_old_storage(application)
    while True:
        await asyncio.sleep(STORAGE_CLEANUP_INTERVAL_SECONDS)
        await clean_old_storage(application)


storage_cleanup_task = None


async def post_init(application):
    global storage_cleanup_task
    storage_cleanup_task = asyncio.create_task(
        storage_cleanup_loop(application)
    )


async def post_shutdown(application):
    global storage_cleanup_task
    if storage_cleanup_task is not None:
        storage_cleanup_task.cancel()


# ---------- TEXTS ----------

TEXTS = {
    "ta": {
        "lang_set": "மொழி தமிழ் ஆக அமைக்கப்பட்டது ✅",
        "welcome": "வணக்கம்! 👋\nகீழே உள்ள பொத்தான்களில் ஒன்றைத் தேர்ந்தெடுங்கள்:",

        "btn_pdf": "📄 PDF உருவாக்க",
        "btn_qr": "🔳 QR உருவாக்க",
        "btn_mp3": "🎵 MP3 பதிவிறக்க",
        "btn_social": "📥 Social பதிவிறக்க",
        "btn_lang": "🌐 மொழி",

        "pdf_ask": "📄 PDF உருவாக்க, உங்கள் படங்களை (ஒன்று அல்லது பல) அனுப்புங்கள்.\nஅனுப்பி முடிந்ததும் வரும் பொத்தானை அழுத்துங்கள்.",
        "qr_ask": "🔳 QR ஆக மாற்ற வேண்டிய text அல்லது link-ஐ அனுப்புங்கள்.",
        "mp3_ask": "🎵 பாடல் பெயர் அல்லது YouTube link-ஐ அனுப்புங்கள்.\nஎடுத்துக்காட்டு: Kadhal Sadugudu",
        "social_ask": "📥 Instagram Reel/Post/Carousel/Story/Highlight அல்லது TikTok link-ஐ அனுப்புங்கள்.\nகிடைக்கும் public content மட்டும் பதிவிறக்கப்படும்.",

        "img_added": "படம் {n} சேர்க்கப்பட்டது ✅\nமேலும் அனுப்பலாம், அல்லது கீழே அழுத்துங்கள்:",

        "make_pdf_btn": "✅ PDF உருவாக்கு",
        "clear_btn": "🗑 அழி",

        "no_images": "முதலில் படங்களை அனுப்புங்கள்.",
        "cleared": "அழிக்கப்பட்டது.",

        "downloading": "பதிவிறக்குகிறது... காத்திருங்கள் ⏳",
        "too_big": "கோப்பு 50 MB-ஐ விட பெரியது, அனுப்ப முடியாது.",

        "preview_loading": "இணைப்பை சரிபார்க்கிறது... ⏳",
        "preview_caption": "🎬 {title}\n👤 {uploader}\n⏱ {duration}",
        "preview_spotify_note": "Spotify பாடல்கள் DRM பாதுகாப்பில் உள்ளன. YouTube-ல் பொருத்தமான பாடலைத் தேடி MP3 ஆக வழங்குகிறேன்.",
        "preview_error": "இந்த இணைப்பின் விவரங்களைப் பெற முடியவில்லை. அது தனிப்பட்டதாகவோ கிடைக்காததாகவோ இருக்கலாம்.",
        "preview_retry": "🔄 மீண்டும் முயற்சி",
        "preview_video": "▶ வீடியோ",
        "preview_mp3": "🎵 MP3",
        "preview_thumbnail": "🖼 Thumbnail",
        "preview_cancel": "✖ ரத்து",
        "preview_choose_quality": "வீடியோ தரத்தைத் தேர்ந்தெடுக்கவும்:",
        "preview_cancelled": "பதிவிறக்கம் ரத்து செய்யப்பட்டது.",
        "preview_thumbnail_error": "Thumbnail-ஐ அனுப்ப முடியவில்லை. மீண்டும் முயற்சிக்கவும்.",
        "unknown_duration": "தெரியவில்லை",
        "quality_360": "360p",
        "quality_480": "480p",
        "quality_720": "720p",
        "quality_best": "சிறந்த தரம்",
        "preview_back": "⬅ திரும்பு",

        "error": "பிழை: {e}",
        "unknown": "புரியவில்லை 😕 கீழே உள்ள பொத்தான்களில் ஒன்றை அழுத்துங்கள்.",
    },

    "en": {
        "lang_set": "Language set to English ✅",
        "welcome": "Hello! 👋\nChoose one of the buttons below:",

        "btn_pdf": "📄 Make PDF",
        "btn_qr": "🔳 Make QR",
        "btn_mp3": "🎵 Download MP3",
        "btn_social": "📥 Social Download",
        "btn_lang": "🌐 Language",

        "pdf_ask": "📄 To make a PDF, send your images (one or many).\nWhen done, press the button that appears.",
        "qr_ask": "🔳 Send the text or link you want as a QR code.",
        "mp3_ask": "🎵 Send a song name or a YouTube link.\nExample: Kadhal Sadugudu",
        "social_ask": "📥 Send an Instagram Reel/Post/Carousel/Story/Highlight or TikTok link.\nOnly publicly available content can be downloaded.",

        "img_added": "Image {n} added ✅\nSend more, or press below:",

        "make_pdf_btn": "✅ Make PDF",
        "clear_btn": "🗑 Clear",

        "no_images": "Please send some images first.",
        "cleared": "Cleared.",

        "downloading": "Downloading... please wait ⏳",
        "too_big": "File is bigger than 50 MB, cannot send.",

        "preview_loading": "Checking link... ⏳",
        "preview_caption": "🎬 {title}\n👤 {uploader}\n⏱ {duration}",
        "preview_spotify_note": "Spotify tracks are DRM-protected. I’ll search YouTube for a match and offer it as an MP3.",
        "preview_error": "I couldn’t read this link. It may be private or unavailable.",
        "preview_retry": "🔄 Retry",
        "preview_video": "▶ Video",
        "preview_mp3": "🎵 MP3",
        "preview_thumbnail": "🖼 Thumbnail",
        "preview_cancel": "✖ Cancel",
        "preview_choose_quality": "Choose video quality:",
        "preview_cancelled": "Download cancelled.",
        "preview_thumbnail_error": "Could not send the thumbnail. Please try again.",
        "unknown_duration": "Unknown",
        "quality_360": "360p",
        "quality_480": "480p",
        "quality_720": "720p",
        "quality_best": "Best",
        "preview_back": "⬅ Back",

        "error": "Error: {e}",
        "unknown": "I didn't understand 😕 Please press one of the buttons below.",
    },
}


# ---------- LANGUAGE TEXT HELPER ----------

def tr(context, key, **kw):
    lang = context.user_data.get("lang", "ta")
    return TEXTS[lang][key].format(**kw)


# ---------- MAIN MENU ----------

def menu_keyboard(context):
    lang = context.user_data.get("lang", "ta")
    t = TEXTS[lang]

    return ReplyKeyboardMarkup(
        [
            [t["btn_pdf"], t["btn_qr"]],
            [t["btn_mp3"], t["btn_social"]],
            [t["btn_lang"]],
        ],
        resize_keyboard=True,
        is_persistent=True,
    )


# ---------- START / LANGUAGE ----------

async def ask_language(update: Update, context: ContextTypes.DEFAULT_TYPE):

    keyboard = InlineKeyboardMarkup([
        [
            InlineKeyboardButton("தமிழ்", callback_data="lang_ta"),
            InlineKeyboardButton("English", callback_data="lang_en"),
        ]
    ])

    await update.effective_message.reply_text(
        "மொழியைத் தேர்ந்தெடுங்கள் / Choose your language:",
        reply_markup=keyboard,
    )


async def language_chosen(update: Update, context: ContextTypes.DEFAULT_TYPE):

    q = update.callback_query
    await q.answer()

    context.user_data["lang"] = q.data.split("_")[1]

    # Preserve existing images when changing language.
    context.user_data.setdefault("images", [])

    context.user_data["mode"] = None

    await q.edit_message_text(
        tr(context, "lang_set")
    )

    await q.message.reply_text(
        tr(context, "welcome"),
        reply_markup=menu_keyboard(context),
    )


async def help_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):

    await update.effective_message.reply_text(
        tr(context, "welcome"),
        reply_markup=menu_keyboard(context),
    )


# ---------- PDF ----------

async def handle_image(update: Update, context: ContextTypes.DEFAULT_TYPE):

    msg = update.message

    if msg.document and msg.document.mime_type.startswith("image/"):
        tg_file = await msg.document.get_file()

    elif msg.photo:
        tg_file = await msg.photo[-1].get_file()

    else:
        return

    context.user_data["mode"] = "pdf"

    images = context.user_data.setdefault("images", [])

    path = os.path.join(DATA_DIR, f"{msg.chat_id}_{len(images)}.img")

    await tg_file.download_to_drive(path)

    images.append(path)

    keyboard = InlineKeyboardMarkup([
        [
            InlineKeyboardButton(
                tr(context, "make_pdf_btn"),
                callback_data="makepdf",
            ),
            InlineKeyboardButton(
                tr(context, "clear_btn"),
                callback_data="clearimg",
            ),
        ]
    ])

    await msg.reply_text(
        tr(context, "img_added", n=len(images)),
        reply_markup=keyboard,
    )


async def do_pdf(message, context):

    images = [
        p for p in context.user_data.get("images", [])
        if os.path.exists(p)
    ]

    if not images:
        await message.reply_text(
            tr(context, "no_images")
        )
        return

    out = os.path.join(DATA_DIR, f"{message.chat_id}.pdf")

    with open(out, "wb") as f:
        f.write(img2pdf.convert(images))

    with open(out, "rb") as f:
        await message.reply_document(
            f,
            filename="converted.pdf",
        )

    for p in images + [out]:
        os.remove(p)

    context.user_data["images"] = []


async def clear_images(message, context):

    for p in context.user_data.get("images", []):

        if os.path.exists(p):
            os.remove(p)

    context.user_data["images"] = []

    await message.reply_text(
        tr(context, "cleared")
    )


async def pdf_buttons(update: Update, context: ContextTypes.DEFAULT_TYPE):

    q = update.callback_query
    await q.answer()

    if q.data == "makepdf":
        await do_pdf(q.message, context)

    else:
        await clear_images(q.message, context)


async def pdf_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):

    await do_pdf(update.message, context)


async def clear_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):

    await clear_images(update.message, context)


# ---------- QR ----------

async def do_qr(message, context, text):

    path = os.path.join(DATA_DIR, f"{message.chat_id}_qr.png")

    qrcode.make(text).save(path)

    with open(path, "rb") as f:
        await message.reply_photo(f)

    os.remove(path)


async def qr_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):

    text = " ".join(context.args)

    if not text:

        context.user_data["mode"] = "qr"

        await update.message.reply_text(
            tr(context, "qr_ask")
        )

        return

    await do_qr(update.message, context, text)


# ---------- MP3 ----------

async def do_mp3(message, context, query):

    chat_id = message.chat_id
    status_message = await message.reply_text(tr(context, "downloading"))
    progress = {"status": "Downloading"}
    finished = asyncio.Event()

    if not query.startswith("http"):
        query = f"ytsearch1:{query}"

    def progress_hook(data):
        if data.get("status") == "downloading":
            percent = format_progress_percent(data)
            progress["status"] = f"Downloading{f' {percent}' if percent else ''}"
        elif data.get("status") == "finished":
            progress["status"] = "Converting to MP3"

    opts = {
        "format": "bestaudio/best",
        "outtmpl": os.path.join(DATA_DIR, f"{chat_id}_%(id)s.%(ext)s"),
        "noplaylist": True,
        "playlist_items": "1",
        "max_filesize": 50 * 1024 * 1024,
        "socket_timeout": 30,
        "retries": 3,
        "fragment_retries": 3,
        "progress_hooks": [progress_hook],
        "remote_components": ["ejs:github"],
        "postprocessors": [
            {
                "key": "FFmpegExtractAudio",
                "preferredcodec": "mp3",
                "preferredquality": "128",
            }
        ],
    }
    opts.update(javascript_runtime_option())

    def run():
        with yt_dlp.YoutubeDL(opts) as ydl:
            info = ydl.extract_info(query, download=True)
            if "entries" in info:
                info = info["entries"][0]
            fn = os.path.splitext(ydl.prepare_filename(info))[0] + ".mp3"
            return fn, info.get("title", "song")

    async def update_status():
        while not finished.is_set():
            await asyncio.sleep(5)
            if finished.is_set():
                break
            try:
                await status_message.edit_text(
                    f"{tr(context, 'downloading').split('...')[0]}...\n"
                    f"{progress['status']} ⏳"
                )
            except Exception:
                pass

    status_task = None

    try:
        opts.update(youtube_cookie_options(query))
        status_task = asyncio.create_task(update_status())
        path, title = await asyncio.to_thread(run)
        finished.set()
        await status_task
        try:
            await status_message.delete()
        except Exception:
            pass

        if os.path.getsize(path) > 50 * 1024 * 1024:
            await message.reply_text(
                tr(context, "too_big")
            )
        else:
            with open(path, "rb") as f:
                await message.reply_audio(
                    f,
                    title=title,
                )
    except asyncio.TimeoutError:
        finished.set()
        try:
            await status_message.delete()
        except Exception:
            pass
        await message.reply_text(tr(context, "error", e="Request timed out"))
    except Exception as e:
        finished.set()
        try:
            await status_message.delete()
        except Exception:
            pass
        await message.reply_text(
            tr(context, "error", e=e)
        )
    finally:
        finished.set()
        if status_task is not None:
            status_task.cancel()
        try:
            os.remove(path)
        except (NameError, FileNotFoundError):
            pass


async def mp3_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):

    query = " ".join(context.args)

    if not query:

        context.user_data["mode"] = "mp3"

        await update.message.reply_text(
            tr(context, "mp3_ask")
        )

        return

    await do_mp3(
        update.message,
        context,
        query,
    )


def format_duration(seconds, context):
    if seconds is None:
        return tr(context, "unknown_duration")

    total_seconds = int(seconds)
    minutes, seconds = divmod(total_seconds, 60)
    hours, minutes = divmod(minutes, 60)
    if hours:
        return f"{hours}:{minutes:02}:{seconds:02}"
    return f"{minutes}:{seconds:02}"


def preview_caption(context, info):
    title = str(info.get("title") or "Unknown title")[:250]
    uploader = str(info.get("uploader") or "Unknown")[:150]
    duration = format_duration(info.get("duration"), context)
    caption = tr(
        context,
        "preview_caption",
        title=title,
        uploader=uploader,
        duration=duration,
    )
    if info.get("is_spotify"):
        caption += "\n\n" + tr(context, "preview_spotify_note")
    return caption


def preview_keyboard(context, info):
    buttons = []
    if not info.get("is_spotify"):
        buttons.append([
            InlineKeyboardButton(
                tr(context, "preview_video"),
                callback_data="preview_video",
            )
        ])

    actions = [
        InlineKeyboardButton(
            tr(context, "preview_mp3"),
            callback_data="preview_mp3",
        )
    ]
    if info.get("thumbnail"):
        actions.append(
            InlineKeyboardButton(
                tr(context, "preview_thumbnail"),
                callback_data="preview_thumbnail",
            )
        )
    buttons.append(actions)
    buttons.append([
        InlineKeyboardButton(
            tr(context, "preview_cancel"),
            callback_data="preview_cancel",
        )
    ])
    return InlineKeyboardMarkup(buttons)


def quality_keyboard(context):
    return InlineKeyboardMarkup([
        [
            InlineKeyboardButton("360p", callback_data="preview_quality_360"),
            InlineKeyboardButton("480p", callback_data="preview_quality_480"),
        ],
        [
            InlineKeyboardButton("720p", callback_data="preview_quality_720"),
            InlineKeyboardButton(
                tr(context, "quality_best"),
                callback_data="preview_quality_best",
            ),
        ],
        [
            InlineKeyboardButton(
                tr(context, "preview_back"),
                callback_data="preview_back",
            ),
            InlineKeyboardButton(
                tr(context, "preview_cancel"),
                callback_data="preview_cancel",
            ),
        ],
    ])


def preview_retry_keyboard(context):
    return InlineKeyboardMarkup([
        [
            InlineKeyboardButton(
                tr(context, "preview_retry"),
                callback_data="preview_retry",
            ),
            InlineKeyboardButton(
                tr(context, "preview_cancel"),
                callback_data="preview_cancel",
            ),
        ]
    ])


async def show_link_preview(message, context, url):
    try:
        status_message = await message.reply_text(
            tr(context, "preview_loading")
        )
    except Exception:
        LOGGER.exception("Could not send link preview status")
        raise

    context.user_data.pop("link_preview", None)
    context.user_data["preview_request"] = url
    try:
        info = await asyncio.to_thread(extract_link_metadata, url)
    except Exception:
        LOGGER.exception("Could not prepare link preview")
        try:
            await status_message.edit_text(
                tr(context, "preview_error"),
                reply_markup=preview_retry_keyboard(context),
            )
        except Exception:
            LOGGER.exception("Could not display link preview error")
            raise
        return

    info["source_url"] = url
    context.user_data["link_preview"] = info
    caption = preview_caption(context, info)
    keyboard = preview_keyboard(context, info)

    if info.get("thumbnail"):
        try:
            await message.reply_photo(
                photo=info["thumbnail"],
                caption=caption,
                reply_markup=keyboard,
            )
        except Exception:
            LOGGER.exception("Could not send link preview thumbnail")
            try:
                await status_message.edit_text(
                    tr(context, "preview_error"),
                    reply_markup=preview_retry_keyboard(context),
                )
            except Exception:
                LOGGER.exception("Could not display thumbnail failure")
                raise
            return

        try:
            await status_message.delete()
        except Exception:
            LOGGER.exception("Could not remove link preview status message")
    else:
        try:
            await status_message.edit_text(
                caption,
                reply_markup=keyboard,
            )
        except Exception:
            LOGGER.exception("Could not display link preview")
            raise


async def edit_preview_message(query, context, text, reply_markup=None):
    if query.message.photo:
        await query.edit_message_caption(
            caption=text,
            reply_markup=reply_markup,
        )
    else:
        await query.edit_message_text(
            text=text,
            reply_markup=reply_markup,
        )


async def preview_buttons(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    try:
        await query.answer()
    except Exception:
        LOGGER.exception("Could not acknowledge link preview button")
        raise

    action = query.data.removeprefix("preview_")
    if action == "retry":
        url = context.user_data.get("preview_request")
        if url:
            await show_link_preview(query.message, context, url)
        return

    if action == "cancel":
        context.user_data.pop("link_preview", None)
        context.user_data.pop("preview_request", None)
        await edit_preview_message(
            query,
            context,
            tr(context, "preview_cancelled"),
        )
        return

    info = context.user_data.get("link_preview")
    if not info:
        await edit_preview_message(
            query,
            context,
            tr(context, "preview_error"),
        )
        return

    if action == "video":
        await edit_preview_message(
            query,
            context,
            tr(context, "preview_choose_quality"),
            reply_markup=quality_keyboard(context),
        )
        return

    if action == "back":
        await edit_preview_message(
            query,
            context,
            preview_caption(context, info),
            reply_markup=preview_keyboard(context, info),
        )
        return

    if action == "thumbnail":
        try:
            await query.message.reply_photo(
                photo=info["thumbnail"],
                caption=str(info.get("title") or "")[:900],
            )
        except Exception:
            LOGGER.exception("Could not send requested thumbnail")
            await query.message.reply_text(
                tr(context, "preview_thumbnail_error")
            )
        return

    if action == "mp3":
        await do_mp3(
            query.message,
            context,
            info["download_url"],
        )
        return

    if action.startswith("quality_"):
        quality = action.split("_", 1)[1]
        heights = {"360": 360, "480": 480, "720": 720, "best": None}
        if quality not in heights:
            return
        await do_social_download(
            query.message,
            context,
            info["download_url"],
            max_height=heights[quality],
        )


# ---------- SOCIAL DOWNLOAD ----------

async def do_social_download(message, context, url, max_height=None):
    if not url.startswith("http"):
        await message.reply_text(
            tr(context, "social_ask")
        )
        return

    chat_id = message.chat_id
    download_dir = os.path.join(
        BOT_FILES_DIR,
        f"social_{chat_id}_{uuid.uuid4().hex}",
    )
    os.makedirs(download_dir, exist_ok=True)

    status_message = await message.reply_text(tr(context, "downloading"))
    progress = {"status": "Downloading"}
    finished = asyncio.Event()

    def progress_hook(data):
        if data.get("status") == "downloading":
            percent = format_progress_percent(data)
            progress["status"] = f"Downloading{f' {percent}' if percent else ''}"
        elif data.get("status") == "finished":
            progress["status"] = "Preparing media"

    opts = {
        "outtmpl": os.path.join(download_dir, "%(playlist_index)s-%(id)s.%(ext)s"),
        "noplaylist": True,
        "socket_timeout": 30,
        "retries": 3,
        "fragment_retries": 3,
        "max_filesize": 50 * 1024 * 1024,
        "progress_hooks": [progress_hook],
        "quiet": True,
        "no_warnings": False,
    }
    opts.update(social_download_format_options(max_height))
    opts.update(instagram_cookie_options(url))
    opts.update(javascript_runtime_option())

    def run():
        with yt_dlp.YoutubeDL(opts) as ydl:
            ydl.extract_info(url, download=True)

        media_extensions = {
            ".jpg", ".jpeg", ".png", ".webp", ".gif",
            ".mp4", ".mov", ".mkv", ".webm",
        }
        files = []
        for name in sorted(os.listdir(download_dir)):
            path = os.path.join(download_dir, name)
            if os.path.isfile(path):
                extension = os.path.splitext(name)[1].lower()
                if extension in media_extensions:
                    if extension in {".mp4", ".mov", ".mkv", ".webm"}:
                        converted_path = convert_video_to_telegram_mp4(path)
                        if converted_path != path:
                            os.remove(path)
                        files.append(converted_path)
                    else:
                        files.append(path)
        return files

    async def update_status():
        while not finished.is_set():
            await asyncio.sleep(5)
            if finished.is_set():
                break
            try:
                await status_message.edit_text(
                    f"{tr(context, 'downloading').split('...')[0]}...\n"
                    f"{progress['status']} ⏳"
                )
            except Exception:
                pass

    status_task = None
    try:
        status_task = asyncio.create_task(update_status())
        paths = await asyncio.to_thread(run)
        finished.set()
        await status_task
        try:
            await status_message.delete()
        except Exception:
            pass

        if not paths:
            await message.reply_text(
                tr(context, "error", e="No downloadable public media found")
            )
            return

        for index, path in enumerate(paths, start=1):
            if os.path.getsize(path) > 50 * 1024 * 1024:
                await message.reply_text(tr(context, "too_big"))
                continue

            extension = os.path.splitext(path)[1].lower()
            with open(path, "rb") as media:
                if extension in {".jpg", ".jpeg", ".png", ".webp"}:
                    await message.reply_photo(media)
                elif extension in {".mp4", ".mov", ".mkv", ".webm"}:
                    await message.reply_video(media)
                else:
                    await message.reply_document(media)
    except Exception as e:
        finished.set()
        try:
            await status_message.delete()
        except Exception:
            pass
        await message.reply_text(
            tr(context, "error", e=e)
        )
    finally:
        finished.set()
        if status_task is not None:
            status_task.cancel()
        shutil.rmtree(download_dir, ignore_errors=True)


async def social_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    url = " ".join(context.args).strip()
    if not url:
        context.user_data["mode"] = "social"
        await update.message.reply_text(tr(context, "social_ask"))
        return

    await do_social_download(update.message, context, url)


async def storage_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await clean_old_storage(context.application)
    await update.message.reply_text(
        "Storage policy: temporary files are kept for 3 days, then automatically deleted. "
        "You will receive a notice before and after cleanup."
    )


# ---------- TEXT / MENU BUTTON HANDLING ----------

async def handle_text(update: Update, context: ContextTypes.DEFAULT_TYPE):

    text = update.message.text.strip()

    # Check all menu buttons in both languages.

    for t in TEXTS.values():

        # PDF BUTTON
        if text == t["btn_pdf"]:

            context.user_data["mode"] = "pdf"

            await update.message.reply_text(
                tr(context, "pdf_ask"),
                reply_markup=menu_keyboard(context),
            )

            return

        # QR BUTTON
        if text == t["btn_qr"]:

            context.user_data["mode"] = "qr"

            await update.message.reply_text(
                tr(context, "qr_ask"),
                reply_markup=menu_keyboard(context),
            )

            return

        # MP3 BUTTON
        if text == t["btn_mp3"]:

            context.user_data["mode"] = "mp3"

            await update.message.reply_text(
                tr(context, "mp3_ask"),
                reply_markup=menu_keyboard(context),
            )

            return

        # SOCIAL DOWNLOAD BUTTON
        if text == t["btn_social"]:

            context.user_data["mode"] = "social"

            await update.message.reply_text(
                tr(context, "social_ask"),
                reply_markup=menu_keyboard(context),
            )

            return

        # LANGUAGE BUTTON
        if text == t["btn_lang"]:

            context.user_data["mode"] = None

            await ask_language(
                update,
                context,
            )

            return

    mode = context.user_data.get("mode")

    # Keep explicit tool modes ahead of automatic link handling.
    url = extract_supported_url(text)
    if url and mode in (None, "social"):
        context.user_data["mode"] = None
        await show_link_preview(update.message, context, url)
        return

    # Normal text input based on selected mode.

    if mode == "qr":

        context.user_data["mode"] = None

        await do_qr(
            update.message,
            context,
            text,
        )

    elif mode == "mp3":

        context.user_data["mode"] = None

        await do_mp3(
            update.message,
            context,
            text,
        )

    elif mode == "pdf":

        await update.message.reply_text(
            tr(context, "pdf_ask"),
            reply_markup=menu_keyboard(context),
        )

    elif mode == "social":

        context.user_data["mode"] = None

        await do_social_download(
            update.message,
            context,
            text,
        )

    else:

        context.user_data["mode"] = None

        await update.message.reply_text(
            tr(context, "unknown"),
            reply_markup=menu_keyboard(context),
        )


# ---------- RUN ----------

persistence = PicklePersistence(
    filepath=os.path.join(DATA_DIR, "botdata.pkl")
)

app = (
    ApplicationBuilder()
    .token(BOT_TOKEN)
    .request(HTTPXRequest(
        read_timeout=300,
        write_timeout=300,
        connect_timeout=30,
        pool_timeout=30,
        media_write_timeout=300,
        http_version="1.1",
    ))
    .persistence(persistence)
    .post_init(post_init)
    .post_shutdown(post_shutdown)
    .build()
)


# Commands

app.add_handler(
    CommandHandler("start", ask_language)
)

app.add_handler(
    CommandHandler("language", ask_language)
)

app.add_handler(
    CommandHandler("settings", ask_language)
)

app.add_handler(
    CommandHandler("help", help_cmd)
)

app.add_handler(
    CommandHandler("pdf", pdf_cmd)
)

app.add_handler(
    CommandHandler("clear", clear_cmd)
)

app.add_handler(
    CommandHandler("qr", qr_cmd)
)

app.add_handler(
    CommandHandler("mp3", mp3_cmd)
)

app.add_handler(
    CommandHandler("social", social_cmd)
)

app.add_handler(
    CommandHandler("storage", storage_cmd)
)


# Language selection callback

app.add_handler(
    CallbackQueryHandler(
        language_chosen,
        pattern="^lang_",
    )
)


# PDF buttons callback

app.add_handler(
    CallbackQueryHandler(
        pdf_buttons,
        pattern="^(makepdf|clearimg)$",
    )
)

app.add_handler(
    CallbackQueryHandler(
        preview_buttons,
        pattern="^preview_",
    )
)


# Image handler

app.add_handler(
    MessageHandler(
        filters.PHOTO | filters.Document.IMAGE,
        handle_image,
    )
)


# Normal text handler

app.add_handler(
    MessageHandler(
        filters.TEXT & ~filters.COMMAND,
        handle_text,
    )
)


# Start bot

print("Telegram Utility Bot is running...")

start_health_server()
app.run_polling()
