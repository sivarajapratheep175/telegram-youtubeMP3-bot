"""Format yt-dlp progress values for plain-text Telegram messages."""

import re


_ANSI_ESCAPE = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]")


def format_progress_percent(progress_data):
    percent = progress_data.get("_percent")
    if isinstance(percent, (int, float)):
        return f"{percent:.1f}%"

    percent_text = str(progress_data.get("_percent_str") or "")
    return _ANSI_ESCAPE.sub("", percent_text).strip()
