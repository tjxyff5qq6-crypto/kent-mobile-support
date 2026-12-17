import unittest

from handlers.text_format import format_html_links


class FormatHtmlLinksTests(unittest.TestCase):
    def test_http_links_are_clickable_and_html_is_escaped(self):
        result = format_html_links(
            'Open https://example.com/path?a=1&b=2 and <script>alert(1)</script>'
        )
        self.assertIn(
            '<a href="https://example.com/path?a=1&amp;b=2">'
            'https://example.com/path?a=1&amp;b=2</a>',
            result,
        )
        self.assertIn("&lt;script&gt;", result)
        self.assertNotIn("<script>", result)

    def test_trailing_punctuation_is_not_part_of_link(self):
        result = format_html_links("See https://example.com/test.")
        self.assertTrue(result.endswith('</a>.'))
        self.assertNotIn('test.</a>', result)

    def test_non_http_text_is_not_made_clickable(self):
        result = format_html_links("javascript:alert(1) www.example.com")
        self.assertNotIn("<a ", result)
        self.assertIn("javascript:alert(1)", result)


if __name__ == "__main__":
    unittest.main()