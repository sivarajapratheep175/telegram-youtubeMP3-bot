"""yt-dlp metadata helpers shared by media download flows."""

import json
import logging
import os
import shutil
import subprocess
from urllib.error import URLError
from urllib.parse import urlencode, urlparse
from urllib.request import urlopen

import yt_dlp


LOGGER = logging.getLogger(__name__)


def social_download_format_options(max_height=None):
    if max_height is None:
        format_selector = "bv*+ba/b"
    else:
        format_selector = (
            f"bv*[height<={max_height}]+ba/"
            f"b[height<={max_height}]/bv*+ba/b"
        )

    return {
        "format": format_selector,
        "merge_output_format": "mp4",
    }


def convert_video_to_telegram_mp4(path):
    output_path = f"{os.path.splitext(path)[0]}.telegram.mp4"
    command = [
        "ffmpeg",
        "-nostdin",
        "-hide_banner",
        "-loglevel",
        "error",
        "-y",
        "-i",
        path,
        "-map",
        "0:v:0",
        "-map",
        "0:a:0?",
        "-c:v",
        "copy",
        "-c:a",
        "aac",
        "-movflags",
        "+faststart",
        output_path,
    ]

    try:
        subprocess.run(
            command,
            check=True,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
            text=True,
        )
    except subprocess.CalledProcessError as error:
        details = (error.stderr or "").strip()
        message = "FFmpeg could not prepare the video for Telegram"
        if details:
            message = f"{message}: {details[-1000:]}"
        raise RuntimeError(message) from error

    if not os.path.isfile(output_path):
        raise FileNotFoundError("FFmpeg did not create the Telegram-compatible video")

    return output_path


def instagram_cookie_options(query):
    hostname = (urlparse(query).hostname or "").lower()
    if not (hostname == "instagram.com" or hostname.endswith(".instagram.com")):
        return {}

    cookie_file = os.environ.get("INSTAGRAM_COOKIES_FILE")
    if not cookie_file:
        return {}

    if not os.path.isfile(cookie_file):
        raise FileNotFoundError("Configured Instagram cookies file does not exist")

    return {"cookiefile": cookie_file}


def youtube_cookie_options(query):
    if query.startswith("ytsearch"):
        is_youtube = True
    else:
        hostname = (urlparse(query).hostname or "").lower()
        is_youtube = (
            hostname == "youtube.com"
            or hostname.endswith(".youtube.com")
            or hostname == "youtu.be"
        )

    if not is_youtube:
        return {}

    cookie_file = os.environ.get("YOUTUBE_COOKIES_FILE")
    if not cookie_file:
        cookie_file = os.path.join(
            os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
            "www.youtube.com_cookies.txt",
        )
        if not os.path.isfile(cookie_file):
            return {}

    if not os.path.isfile(cookie_file):
        raise FileNotFoundError("Configured YouTube cookies file does not exist")

    return {"cookiefile": cookie_file}


def find_javascript_runtime():
    candidates = [
        shutil.which("node"),
        shutil.which("nodejs"),
        shutil.which("deno"),
        os.environ.get("NODE_BINARY"),
    ]

    for candidate in candidates:
        if candidate and os.path.isfile(candidate):
            name = "node" if "node" in os.path.basename(candidate).lower() else "deno"
            return name, candidate

    return None


def javascript_runtime_option():
    runtime = find_javascript_runtime()
    if runtime is None:
        return {}

    name, path = runtime
    return {"js_runtimes": {name: {"path": path}}}


def _extract_info(query):
    options = {
        "quiet": True,
        "no_warnings": True,
        "skip_download": True,
        "noplaylist": True,
        "socket_timeout": 30,
        "retries": 2,
        "remote_components": ["ejs:github"],
    }
    options.update(javascript_runtime_option())
    options.update(youtube_cookie_options(query))
    options.update(instagram_cookie_options(query))

    try:
        with yt_dlp.YoutubeDL(options) as downloader:
            info = downloader.extract_info(query, download=False)
    except Exception:
        LOGGER.exception("yt-dlp could not read media metadata")
        raise

    if info and "entries" in info:
        entries = [entry for entry in info["entries"] if entry]
        if not entries:
            raise ValueError("No matching media was found")
        info = entries[0]

    if not info:
        raise ValueError("No media metadata was returned")

    return info


def is_spotify_url(url):
    hostname = (urlparse(url).hostname or "").lower()
    return (
        hostname == "spotify.com"
        or hostname.endswith(".spotify.com")
        or hostname == "spotify.link"
    )


def _get_spotify_metadata(url):
    query = urlencode({"url": url})
    request_url = f"https://open.spotify.com/oembed?{query}"

    try:
        with urlopen(request_url, timeout=20) as response:
            payload = response.read(1_000_001)
        if len(payload) > 1_000_000:
            raise ValueError("Spotify metadata response was too large")
        spotify_info = json.loads(payload.decode("utf-8"))
    except (OSError, URLError, TimeoutError, json.JSONDecodeError):
        LOGGER.exception("Spotify metadata request failed")
        raise

    track_title = spotify_info.get("title")
    if not track_title:
        raise ValueError("Spotify did not return track metadata")

    youtube_info = _extract_info(f"ytsearch1:{track_title}")
    return {
        "title": track_title,
        "uploader": youtube_info.get("uploader")
        or youtube_info.get("channel")
        or spotify_info.get("author_name")
        or "Spotify",
        "duration": youtube_info.get("duration"),
        "thumbnail": spotify_info.get("thumbnail_url")
        or youtube_info.get("thumbnail"),
        "download_url": youtube_info.get("webpage_url") or youtube_info.get("url"),
        "is_spotify": True,
    }


def extract_link_metadata(url):
    """Return display and download metadata for a supported link."""
    if is_spotify_url(url):
        metadata = _get_spotify_metadata(url)
        if not metadata["download_url"]:
            raise ValueError("No YouTube match was found for this Spotify track")
        return metadata

    info = _extract_info(url)
    return {
        "title": info.get("title") or "Unknown title",
        "uploader": info.get("uploader") or info.get("channel") or "Unknown",
        "duration": info.get("duration"),
        "thumbnail": info.get("thumbnail"),
        "download_url": info.get("webpage_url") or url,
        "is_spotify": False,
    }
