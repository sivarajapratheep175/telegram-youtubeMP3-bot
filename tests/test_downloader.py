import json
import os
import tempfile
import unittest
from unittest.mock import patch

from services.downloader import (
    convert_video_to_telegram_mp4,
    extract_link_metadata,
    instagram_cookie_options,
    is_spotify_url,
    social_download_format_options,
)


class FakeResponse:
    def __init__(self, payload):
        self.payload = payload

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc_value, traceback):
        return False

    def read(self, size):
        return self.payload


class ExtractLinkMetadataTests(unittest.TestCase):
    @patch("services.downloader._extract_info")
    def test_normalizes_youtube_metadata(self, extract_info):
        extract_info.return_value = {
            "title": "A song",
            "channel": "An artist",
            "duration": 125,
            "thumbnail": "https://images.example/thumbnail.jpg",
            "webpage_url": "https://www.youtube.com/watch?v=abc",
        }

        result = extract_link_metadata("https://youtu.be/abc")

        self.assertEqual(result["title"], "A song")
        self.assertEqual(result["uploader"], "An artist")
        self.assertEqual(result["download_url"], "https://www.youtube.com/watch?v=abc")
        self.assertFalse(result["is_spotify"])

    @patch("services.downloader._extract_info")
    @patch("services.downloader.urlopen")
    def test_searches_youtube_for_a_spotify_track(self, urlopen, extract_info):
        spotify_payload = {
            "title": "A song - An artist",
            "thumbnail_url": "https://images.example/spotify.jpg",
            "author_name": "Spotify",
        }
        urlopen.return_value = FakeResponse(
            json.dumps(spotify_payload).encode("utf-8")
        )
        extract_info.return_value = {
            "title": "A song - An artist",
            "uploader": "An artist",
            "duration": 125,
            "webpage_url": "https://www.youtube.com/watch?v=abc",
        }

        result = extract_link_metadata("https://open.spotify.com/track/123")

        extract_info.assert_called_once_with("ytsearch1:A song - An artist")
        self.assertEqual(result["title"], "A song - An artist")
        self.assertEqual(result["uploader"], "An artist")
        self.assertEqual(result["download_url"], "https://www.youtube.com/watch?v=abc")
        self.assertTrue(result["is_spotify"])

    def test_recognizes_spotify_short_links(self):
        self.assertTrue(is_spotify_url("https://spotify.link/abc"))


class SocialDownloadFormatOptionsTests(unittest.TestCase):
    def test_selects_and_merges_video_and_audio_as_mp4(self):
        options = social_download_format_options()

        self.assertEqual(options["format"], "bv*+ba/b")
        self.assertEqual(options["merge_output_format"], "mp4")

    def test_applies_quality_cap_with_audio_and_fallbacks(self):
        options = social_download_format_options(max_height=720)

        self.assertEqual(
            options["format"],
            "bv*[height<=720]+ba/b[height<=720]/bv*+ba/b",
        )


class TelegramVideoConversionTests(unittest.TestCase):
    @patch("services.downloader.subprocess.run")
    def test_outputs_mp4_with_aac_audio(self, run_ffmpeg):
        with tempfile.TemporaryDirectory() as directory:
            source_path = os.path.join(directory, "reel.mp4")
            with open(source_path, "wb") as source:
                source.write(b"source")

            def create_output(command, **kwargs):
                with open(command[-1], "wb") as output:
                    output.write(b"converted")

            run_ffmpeg.side_effect = create_output
            output_path = convert_video_to_telegram_mp4(source_path)

            command = run_ffmpeg.call_args[0][0]
            self.assertEqual(output_path, os.path.join(directory, "reel.telegram.mp4"))
            self.assertEqual(command[command.index("-c:a") + 1], "aac")
            self.assertEqual(command[command.index("-c:v") + 1], "copy")
            self.assertEqual(command[-1], output_path)


class InstagramCookieOptionsTests(unittest.TestCase):
    def test_passes_configured_cookies_only_to_instagram_hosts(self):
        with tempfile.NamedTemporaryFile() as cookie_file:
            with patch.dict(
                os.environ,
                {"INSTAGRAM_COOKIES_FILE": cookie_file.name},
            ):
                self.assertEqual(
                    instagram_cookie_options("https://www.instagram.com/reel/123"),
                    {"cookiefile": cookie_file.name},
                )
                self.assertEqual(
                    instagram_cookie_options("https://instagram.com.evil.example/reel/123"),
                    {},
                )
                self.assertEqual(
                    instagram_cookie_options("https://www.tiktok.com/video/123"),
                    {},
                )

    def test_missing_cookie_file_is_reported(self):
        with patch.dict(
            os.environ,
            {"INSTAGRAM_COOKIES_FILE": "missing-instagram-cookies.txt"},
        ):
            with patch("services.downloader.os.path.isfile", return_value=False):
                with self.assertRaisesRegex(
                    FileNotFoundError,
                    "Configured Instagram cookies file does not exist",
                ):
                    instagram_cookie_options("https://www.instagram.com/reel/123")


if __name__ == "__main__":
    unittest.main()
