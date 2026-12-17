import unittest
from types import SimpleNamespace

from handlers.media_groups import AlbumCollector, send_attachments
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


class FakeBot:
    def __init__(self):
        self.calls = []
    async def send_video(self, *args, **kwargs):
        self.calls.append(("send_video", args, kwargs))
        return SimpleNamespace(message_id=101)
    async def send_media_group(self, *args, **kwargs):
        self.calls.append(("send_media_group", args, kwargs))
        return [SimpleNamespace(message_id=101), SimpleNamespace(message_id=102)]


class VideoAttachmentTests(unittest.IsolatedAsyncioTestCase):
    async def test_single_video_is_sent_as_video(self):
        bot = FakeBot()
        msg = SimpleNamespace(photo=None, video=SimpleNamespace(file_id="video-1"), document=None)
        first_id, captioned = await send_attachments(bot, 123, [msg], "ticket caption")
        self.assertEqual(first_id, 101)
        self.assertTrue(captioned)
        self.assertEqual(bot.calls[0][0], "send_video")


    async def test_flush_chat_waits_for_album_processing(self):
        collector = AlbumCollector(quiet_period=0.01)
        processed = []
        async def processor(album):
            processed.extend(item.message_id for item in album)
        def fake_message(message_id):
            return SimpleNamespace(
                chat=SimpleNamespace(id=777),
                media_group_id="album-1",
                message_id=message_id,
            )
        await collector.add(fake_message(1), processor)
        await collector.add(fake_message(2), processor)
        await collector.flush_chat(777)
        self.assertEqual(processed, [1, 2])

    async def test_video_album_is_sent_as_media_group(self):
        bot = FakeBot()
        messages = [
            SimpleNamespace(photo=None, video=SimpleNamespace(file_id="video-1"), document=None),
            SimpleNamespace(photo=None, video=SimpleNamespace(file_id="video-2"), document=None),
        ]
        first_id, captioned = await send_attachments(bot, 123, messages, "ticket caption")
        self.assertEqual(first_id, 101)
        self.assertTrue(captioned)
        self.assertEqual(bot.calls[0][0], "send_media_group")


if __name__ == "__main__":
    unittest.main()