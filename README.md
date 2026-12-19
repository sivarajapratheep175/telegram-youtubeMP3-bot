# YouTube MP3 / MP4 Telegram bot

This bot accepts YouTube links only. It sends MP3 audio at 128, 192, or 320 kbps, or an MP4 at an available 360p, 480p, 720p, or 1080p quality. It does not upload files above Telegram's 50 MB limit.

Only download content that you are allowed to download.

## Run locally (Windows PowerShell)

1. Install Python 3.12, FFmpeg, and Deno. Restart PowerShell.
2. Create and activate a virtual environment:

   ```powershell
   py -3.12 -m venv .venv
   .\.venv\Scripts\Activate.ps1
   pip install -r requirements.txt
   ```

3. Copy `.env.example` to `.env`, then put your Telegram bot token in `BOT_TOKEN`.
4. Start it with `python bot.py`.

## Deploy on Render

1. Create a new **Web Service** from this GitHub repository. Render uses the included Dockerfile and `render.yaml`.
2. Add `BOT_TOKEN` in Render's environment settings. Do not put this token in Git.
3. Optional but recommended: create a Render **Secret File** named `cookies.txt` containing exported YouTube Netscape-format cookies. Render makes it available at `/etc/secrets/cookies.txt`. Set the Render environment variable `COOKIES_FILE` to `/etc/secrets/cookies.txt`, as shown in your Render settings. This helps when YouTube blocks cloud servers. Never commit or share the file.
4. Deploy. Use **Manual Deploy → Clear build cache & deploy** after changing code or cookies.

The bot copies Render's read-only cookie file to a temporary writable location for yt-dlp. Every download uses `TemporaryDirectory`, so temporary media is deleted after each download. This matters because Render disk space is small.
