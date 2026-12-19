# Telegram Utility Bot

Features:
- Tamil / English language selection
- Multiple images to PDF
- QR code generation
- YouTube audio to MP3
- Instagram Reels, Posts, Carousels, and publicly accessible Stories / Highlights
- TikTok video downloads
- Social media carousels are sent to Telegram one media file at a time
- Download progress messages are removed when delivery starts

## Requirements

- Python 3.11 or newer
- FFmpeg installed and available on PATH (required for MP3 extraction and
  merging social streams and preparing Telegram-compatible MP4/AAC video)
- Internet access to Telegram and supported media platforms
- A Telegram bot token from @BotFather

## Install

```bash
python -m pip install --upgrade pip
python -m pip install -r requirements.txt
```

## Set the token on Windows

Copy `.env.example` to `.env`, replace the placeholder with your bot token,
then run the bot from PowerShell:

```powershell
Copy-Item .env.example .env
notepad .env
python bot.py
```

The bot also accepts `BOT_TOKEN` as an environment variable, which is useful
for deployment. When both are set, the environment variable takes precedence.
For deployment, do not include `.env`; set `BOT_TOKEN` in the hosting
provider's environment settings. The local `.env` file is ignored by Git and
Docker.

## Use

- Send `/start` and choose Tamil or English. Use `/settings` to change the language later.
- Use the menu for PDF creation, QR generation, MP3 downloads, and **Social Download**.
- For social media, paste a supported link to see its preview and available actions, or choose **Social Download**. You can also use `/social <link>`.
- For MP3, choose **Download MP3**, then send a song name or YouTube link. You can also use `/mp3 <song name or link>`.
- Social downloads may contain several files; the bot sends each file separately. Files larger than 50 MB cannot be sent.
- Temporary bot files are retained for 3 days and cleaned every 6 hours.
- Users receive a storage warning when files become at least 2 days old and a cleanup notice after deletion.
- Use `/storage` to view the storage policy and trigger cleanup.

Downloads depend on yt-dlp and the platform's current availability and access rules. Private, login-restricted, expired, or otherwise unavailable content cannot be downloaded. Use downloaded content only when you have the right to do so and in accordance with applicable terms.

## YouTube cookies on Render

For YouTube downloads using your own signed-in session, add the cookie export as a **Secret File** in the Render service, named `www.youtube.com_cookies.txt`. Set the `YOUTUBE_COOKIES_FILE` environment variable to:

```text
/etc/secrets/www.youtube.com_cookies.txt
```

Save the changes and redeploy. Locally, the bot can use `www.youtube.com_cookies.txt` from the project directory, or use `YOUTUBE_COOKIES_FILE` to point to a different file. Cookies are only passed to YouTube downloads. Never commit or share the cookie file; it grants access to your account. The local filename is excluded from Git and Docker build contexts.

## Instagram cookies on Render

If Instagram requires an authenticated session to provide the complete media,
add a valid Netscape-format Instagram cookie export as a **Secret File** in the
Render service, named `instagram_cookies.txt`. Set `INSTAGRAM_COOKIES_FILE` to:

```text
/etc/secrets/instagram_cookies.txt
```

Cookies are only passed to Instagram URLs and are used for both media preview
and download requests. Keep the cookie file private, never commit it, and
refresh it when the Instagram session expires. Authentication does not bypass
Instagram access restrictions; only download content you are permitted to use.

## Deploy on Render

This project includes a `render.yaml` Blueprint for a Docker-based background
worker. The worker uses Telegram long polling, so it does not need a public web
port. The Blueprint also mounts a persistent disk at `/data`; bot settings and
temporary files are stored there so they survive service restarts. Render
charges for background workers and persistent disks.

1. Push this project to a Git repository and connect it to Render.
2. In Render, create a new **Blueprint Instance** from that repository and
   select this project's `render.yaml` if it is not at the repository root.
3. If this project is in a subdirectory, set the service root directory to
   `TelegramBot`.
4. Set the required `BOT_TOKEN` environment variable when prompted, then
   deploy the worker.

Do not run a second copy of this polling bot with the same token; Telegram
only allows one active polling consumer for a bot token.

## Important

- Revoke any bot token that has been shared or exposed.
- Do not commit tokens, cookies, `.pkl` files, or `bot_files/` to GitHub.
- MP3 downloading depends on YouTube availability, yt-dlp compatibility, FFmpeg, and applicable platform terms and permissions.
