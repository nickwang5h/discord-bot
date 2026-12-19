import unittest
from unittest.mock import AsyncMock, patch

from cogs.link_summary import fetch_and_summarize
from core.x_posts import XPost, canonical_status_url, parse_oembed

# publish.x.com/oembed answer for a real post on 2026-12-18 (text shortened).
OEMBED = {
    "url": "https://x.com/ruutaq/status/2133792507314188609",
    "author_name": "エリュシオン",
    "author_url": "https://x.com/ruutaq",
    "html": (
        '<blockquote class="twitter-tweet" data-dnt="true"><p lang="ja" dir="ltr">'
        "話題のGPT-6.3 Astraで3Dモデルが作れるのかの続きの検証、元の絵、Tripo初回&amp;601回。<br>試しています。 "
        '<a href="https://t.co/7w3Z2CGoEy">pic.twitter.com/7w3Z2CGoEy</a></p>&mdash; エリュシオン (@ruutaq) '
        '<a href="https://x.com/ruutaq/status/2133792507314188609?ref_src=twsrc%5Etfw">December 18, 2026</a>'
        "</blockquote>\n\n"
    ),
    "type": "rich",
    "provider_name": "X",
}


class XPostTests(unittest.TestCase):
    def test_status_links_are_canonical_and_others_are_not_posts(self):
        expected = "https://x.com/ruutaq/status/2133792507314188609"
        for url in (
            "https://x.com/ruutaq/status/2133792507314188609?a=4QvbEpZV8TJWCV23o4U&s=19",
            "https://twitter.com/ruutaq/status/2133792507314188609",
            "https://mobile.x.com/ruutaq/status/2133792507314188609/photo/1",
        ):
            with self.subTest(url=url):
                self.assertEqual(canonical_status_url(url), expected)
        for url in ("https://x.com/ruutaq", "https://example.com/ruutaq/status/1", "ftp://x.com/a/status/1",
                    "https://x.com.evil.example/ruutaq/status/1"):
            with self.subTest(url=url):
                self.assertIsNone(canonical_status_url(url))

    def test_oembed_html_becomes_plain_text_author_and_date(self):
        post = parse_oembed(OEMBED, OEMBED["url"])
        self.assertEqual((post.author, post.handle, post.date), ("エリュシオン", "ruutaq", "December 18, 2026"))
        self.assertTrue(post.has_media)
        self.assertIn("Tripo初回&601回。\n試しています。", post.text)
        self.assertNotIn("pic.twitter.com", post.text)
        self.assertNotIn("<", post.text)


class XLinkSummaryTests(unittest.IsolatedAsyncioTestCase):
    async def test_x_links_use_oembed_not_the_javascript_page(self):
        post = parse_oembed(OEMBED, OEMBED["url"])
        summarize = AsyncMock(return_value="译文与要点")
        with (
            patch.dict(fetch_and_summarize.__globals__, {
                "fetch_x_post": AsyncMock(return_value=post),
                "fetch_public_html": AsyncMock(side_effect=AssertionError("x.com page must not be fetched")),
            }),
            patch.object(fetch_and_summarize.__globals__["ai_client"], "ask_ai", summarize),
        ):
            success, embed = await fetch_and_summarize("https://x.com/ruutaq/status/2133792507314188609?s=19")
        self.assertTrue(success)
        self.assertIn("エリュシオン", embed.title)
        sent = summarize.await_args.args[0]
        self.assertIn("@ruutaq", sent)
        self.assertIn("未读取", sent)

    async def test_unreadable_or_media_only_posts_stay_silent(self):
        empty = XPost("https://x.com/a/status/1", "A", "a", "", "", True)
        for reader in (AsyncMock(side_effect=RuntimeError("404")), AsyncMock(return_value=empty)):
            summarize = AsyncMock(side_effect=AssertionError("no AI call"))
            with (
                self.subTest(reader=reader),
                patch.dict(fetch_and_summarize.__globals__, {"fetch_x_post": reader}),
                patch.object(fetch_and_summarize.__globals__["ai_client"], "ask_ai", summarize),
            ):
                success, _ = await fetch_and_summarize("https://x.com/a/status/1")
            self.assertFalse(success)
