import unittest

from utils.progress import format_progress_percent


class FormatProgressPercentTests(unittest.TestCase):
    def test_formats_numeric_percent_without_terminal_colors(self):
        self.assertEqual(
            format_progress_percent({
                "_percent": 7.2,
                "_percent_str": "\x1b[0;94m7.2%\x1b[0m",
            }),
            "7.2%",
        )

    def test_removes_ansi_codes_when_numeric_percent_is_missing(self):
        self.assertEqual(
            format_progress_percent({
                "_percent_str": "\x1b[0;94m 7.2% \x1b[0m",
            }),
            "7.2%",
        )

    def test_returns_empty_text_when_percent_is_unavailable(self):
        self.assertEqual(format_progress_percent({}), "")


if __name__ == "__main__":
    unittest.main()
