"""YouTube-only Telegram downloader. Only download content you may download."""
import asyncio, logging, os, shutil, tempfile, threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from urllib.parse import urlsplit
from urllib.request import urlopen
import yt_dlp
from dotenv import load_dotenv
from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.ext import ApplicationBuilder, CallbackQueryHandler, CommandHandler, ContextTypes, MessageHandler, filters
from telegram.request import HTTPXRequest

load_dotenv(); logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
LOGGER = logging.getLogger(__name__); MAX_BYTES = 49 * 1024 * 1024; DOWNLOADS = asyncio.Semaphore(2)
UPDATE_WORKERS = 8
SELF_PING_SECONDS = 10 * 60
self_ping_task = None

class HealthHandler(BaseHTTPRequestHandler):
    def respond(self, body=True):
        data=b"Bot is running"; self.send_response(200); self.send_header("Content-Type", "text/plain"); self.send_header("Content-Length", str(len(data))); self.end_headers()
        if body: self.wfile.write(data)
    def do_GET(self):
        self.respond() if self.path == "/health" else self.send_error(404)
    def do_HEAD(self):
        self.respond(False) if self.path == "/health" else self.send_error(404)
    def log_message(self, *_): pass

def start_health_server():
    server=HTTPServer(("0.0.0.0", int(os.getenv("PORT", "10000"))), HealthHandler)
    threading.Thread(target=server.serve_forever, daemon=True).start()

def self_ping_url():
    """Use Render's public URL, or SELF_PING_URL when it is set explicitly."""
    base = os.getenv("SELF_PING_URL") or os.getenv("RENDER_EXTERNAL_URL")
    if not base:
        return None
    return base.rstrip("/") + "/health"

def ping(url):
    with urlopen(url, timeout=20) as response:
        response.read(1)

async def self_ping_loop():
    url = self_ping_url()
    if not url:
        LOGGER.info("Self-ping is disabled: no public service URL is configured")
        return
    while True:
        try:
            await asyncio.to_thread(ping, url)
            LOGGER.debug("Self-ping succeeded")
        except Exception:
            LOGGER.warning("Self-ping failed; the bot will keep running", exc_info=True)
        await asyncio.sleep(SELF_PING_SECONDS)

async def post_init(application):
    global self_ping_task
    self_ping_task = asyncio.create_task(self_ping_loop())

async def post_shutdown(application):
    global self_ping_task
    if self_ping_task:
        self_ping_task.cancel()

def youtube_url(text):
    try:
        text=text.strip(); url=text if text.startswith(("http://", "https://")) else "https://"+text; parsed=urlsplit(url); host=(parsed.hostname or "").lower().rstrip(".")
        if parsed.scheme in {"http","https"} and not parsed.username and not parsed.password and (host in {"youtube.com","youtu.be"} or host.endswith(".youtube.com")): return url
    except ValueError: pass
    return None

def cookie_options(directory):
    source=Path(os.getenv("COOKIES_FILE", "/etc/secrets/cookies.txt"))
    if not source.is_file():
        LOGGER.warning("Cookie file is not available at %s; continuing without cookies", source)
        return {}
    target=Path(directory)/"cookies.txt"; shutil.copyfile(source,target) # yt-dlp needs a writable cookie jar
    return {"cookiefile":str(target)}

def options(directory):
    result={"noplaylist":True,"socket_timeout":20,"retries":2,"fragment_retries":2,"cachedir":False,"quiet":True,"no_warnings":True,**cookie_options(directory)}
    if shutil.which("deno"): result["js_runtimes"]={"deno":{"path":"deno"}}
    return result

def get_info(url):
    with tempfile.TemporaryDirectory() as folder:
        with yt_dlp.YoutubeDL(options(folder)|{"skip_download":True}) as ydl: return ydl.extract_info(url,download=False)

def estimated_size(fmt,duration): return fmt.get("filesize") or fmt.get("filesize_approx") or fmt.get("tbr",0)*1000/8*(duration or 0)
def available_videos(info):
    result={}; duration=info.get("duration")
    for height in (360,480,720,1080):
        video=[f for f in info.get("formats",[]) if f.get("height")==height and f.get("ext")=="mp4" and f.get("vcodec")!="none"]
        audio=[f for f in info.get("formats",[]) if f.get("vcodec")=="none" and f.get("acodec")!="none" and f.get("ext") in {"m4a","mp4"}]
        candidates=[(estimated_size(v,duration)+estimated_size(a,duration),f"{v['format_id']}+{a['format_id']}") for v in video for a in audio if v.get("acodec")=="none"]
        candidates += [(estimated_size(v,duration),v["format_id"]) for v in video if v.get("acodec")!="none"]
        if candidates: result[height]=dict(zip(("size","format"),min(candidates)))
    return result

def friendly_error(error):
    text=str(error).lower()
    if "private" in text:return "This video is private."
    if "age" in text or "sign in" in text:return "YouTube needs sign-in or age confirmation. Add valid cookies on Render and try again."
    if "live" in text:return "Live streams cannot be downloaded. Please use a finished replay."
    if "unavailable" in text or "not available" in text:return "This video is unavailable."
    if "bot" in text or "captcha" in text:return "YouTube is blocking this server. Try again later or add valid cookies on Render."
    return "I couldn't download this video. Please try again later."

async def start(update, context): await update.effective_message.reply_text("Hi! Send a YouTube link and choose MP3 or MP4.")
async def help_command(update, context): await update.effective_message.reply_text("Send a YouTube link. I can make MP3 audio or MP4 video up to Telegram's 50 MB limit.")

async def link_received(update:Update,context:ContextTypes.DEFAULT_TYPE):
    url=youtube_url(update.effective_message.text or "")
    if not url: await update.effective_message.reply_text("This bot supports YouTube links only."); return
    status=await update.effective_message.reply_text("Waiting…")
    try:
        info=await asyncio.to_thread(get_info,url)
        if info.get("is_live"): await status.edit_text("Live streams cannot be downloaded. Please use a finished replay."); return
        # Keep only what the next button click needs. yt-dlp's full info object can be large.
        context.user_data["selection"]={"url":url,"videos":available_videos(info)}
        buttons=[[InlineKeyboardButton("🎵 MP3",callback_data="type:mp3"),InlineKeyboardButton("🎬 MP4",callback_data="type:mp4")]]
        await status.edit_text("Choose a format:",reply_markup=InlineKeyboardMarkup(buttons))
    except Exception as error:
        LOGGER.exception("yt-dlp metadata error"); message=friendly_error(error)
        if os.getenv("DEBUG")=="1":message+=f"\n\nReason: {str(error)[:220]}"
        await status.edit_text(message)

def menu(kind,videos={}):
    rows=[[InlineKeyboardButton(f"{x} kbps",callback_data=f"audio:{x}")] for x in (128,192,320)] if kind=="mp3" else [[InlineKeyboardButton(f"{x}p",callback_data=f"video:{x}")] for x in sorted(videos)]
    return InlineKeyboardMarkup(rows+[[InlineKeyboardButton("Cancel",callback_data="cancel")]])

async def button(update,context):
    q=update.callback_query; await q.answer(); selected=context.user_data.get("selection")
    if q.data=="cancel": await q.edit_message_text("Cancelled."); context.user_data.pop("selection",None); return
    if not selected: await q.edit_message_text("Please send the link again."); return
    if q.data.startswith("type:"): await q.edit_message_text("Choose quality:",reply_markup=menu(q.data[-3:],selected["videos"])); return
    if context.user_data.get("busy"): await q.edit_message_text("You already have a download running."); return
    context.user_data["busy"]=True
    try: await download_and_send(q,context,selected)
    finally: context.user_data["busy"]=False; context.user_data.pop("selection",None)

async def set_status(message,text):
    try: await message.edit_text(text)
    except Exception: pass

def download(selected,kind,value,folder):
    opts=options(folder)|{"outtmpl":str(Path(folder)/"%(id)s.%(ext)s"),"merge_output_format":"mp4"}
    if kind=="audio": opts|={"format":"bestaudio/best","postprocessors":[{"key":"FFmpegExtractAudio","preferredcodec":"mp3","preferredquality":value}]}
    else: opts["format"]=selected["videos"][int(value)]["format"]
    with yt_dlp.YoutubeDL(opts) as ydl: info=ydl.extract_info(selected["url"],download=True)
    files=list(Path(folder).glob("*.mp3" if kind=="audio" else "*.mp4"))
    if not files: raise RuntimeError("yt-dlp did not create the requested file")
    return str(files[0]),info

async def download_and_send(q,context,selected):
    kind,value=q.data.split(":")
    if kind=="video":
        choice=selected["videos"].get(int(value))
        if not choice: await q.edit_message_text("Please send the link again."); return
        if choice["size"]>MAX_BYTES: await q.edit_message_text(f"{value}p is too big for Telegram. Please choose a lower quality or MP3."); return
    await set_status(q.message,"Waiting…")
    async with DOWNLOADS:
      with tempfile.TemporaryDirectory() as folder:
       try:
        await set_status(q.message,"Downloading…"); path,info=await asyncio.to_thread(download,selected,kind,value,folder)
        await set_status(q.message,"Converting…")
        if Path(path).stat().st_size>MAX_BYTES: await q.edit_message_text("This file is too big for Telegram. Please choose a lower quality or MP3."); return
        await set_status(q.message,"Uploading…")
        with open(path,"rb") as media:
            if kind=="audio": await context.bot.send_audio(q.message.chat_id,media,title=info.get("title"),performer=info.get("uploader") or info.get("channel"),duration=info.get("duration"))
            else: await context.bot.send_video(q.message.chat_id,media,supports_streaming=True,duration=info.get("duration"),width=info.get("width"),height=info.get("height"))
        await q.message.delete()
       except Exception as error:
        LOGGER.exception("yt-dlp download error"); message=friendly_error(error)
        if os.getenv("DEBUG")=="1":message+=f"\n\nReason: {str(error)[:220]}"
        await q.edit_message_text(message)

def main():
    token=os.getenv("BOT_TOKEN")
    if not token: raise RuntimeError("BOT_TOKEN is not set")
    start_health_server(); request=HTTPXRequest(connect_timeout=30,read_timeout=300,write_timeout=300,pool_timeout=300)
    app=ApplicationBuilder().token(token).request(request).connection_pool_size(UPDATE_WORKERS).post_init(post_init).post_shutdown(post_shutdown).concurrent_updates(UPDATE_WORKERS).build()
    app.add_handler(CommandHandler("start",start)); app.add_handler(CommandHandler("help",help_command)); app.add_handler(CallbackQueryHandler(button)); app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND,link_received)); app.run_polling()
if __name__=="__main__": main()
