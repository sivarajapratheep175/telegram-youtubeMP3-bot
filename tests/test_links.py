import unittest

from utils.links import extract_supported_url


class ExtractSupportedUrlTests(unittest.TestCase):
    def test_accepts_supported_platform_hosts(self):
        urls = [
            "https://www.youtube.com/watch?v=abc",
            "https://youtu.be/abc",
            "https://www.instagram.com/reel/abc",
            "https://www.tiktok.com/@user/video/123",
            "https://vm.tiktok.com/abc",
            "https://x.com/user/status/123",
            "https://twitter.com/user/status/123",
            "https://www.threads.net/@user/post/123",
            "https://bsky.app/profile/user/post/123",
            "https://www.facebook.com/watch/?v=123",
            "https://fb.watch/abc",
            "https://www.linkedin.com/posts/user_123",
            "https://open.spotify.com/track/123",
            "https://spotify.link/abc",
        ]

        for url in urls:
            with self.subTest(url=url):
                self.assertEqual(extract_supported_url(url), url)

    def test_finds_a_supported_url_in_surrounding_text(self):
        self.assertEqual(
            extract_supported_url("Check this out: youtube.com/watch?v=abc!"),
            "https://youtube.com/watch?v=abc",
        )

    def test_ignores_unsupported_or_spoofed_hosts(self):
        unsupported = [
            "https://example.com/watch?v=abc",
            "https://youtube.com.example.org/watch?v=abc",
            "youtube.com.example.org/watch?v=abc",
            "https://notyoutube.com/watch?v=abc",
            "ftp://youtube.com/watch?v=abc",
        ]

        for url in unsupported:
            with self.subTest(url=url):
                self.assertIsNone(extract_supported_url(url))

    def test_ignores_links_with_embedded_credentials(self):
        self.assertIsNone(
            extract_supported_url("https://user:password@youtube.com/watch?v=abc")
        )


if __name__ == "__main__":
    unittest.main()
