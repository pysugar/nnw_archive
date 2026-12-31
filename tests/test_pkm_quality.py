"""Synthetic publisher notices and controls, independent of any PKM installation."""

import unittest

from tests.test_pkm_cli import EXCERPT, FULL, SHORTENED, URL, article_content, quality

HTML = "".join(f"<p>{p}</p>" for p in FULL.split("\n\n"))
NOTICES = (
    EXCERPT,
    SHORTENED,
    "此處僅摘錄部分內容。",
    "此處僅節錄部分內容。",
    "本文為試閱內容。",
    "本文仅为原文节选。",
    "本文为摘要，完整内容请点击原文阅读。",
    "本文仅展示了前 10% 的内容。",
    "文章有删节。",
    "RSS 仅显示部分内容。",
    "已为 RSS 缩短本文。",
    "該文系節選。",
    "当前仅显示前 300 字。",
    "以下为本文试读部分。",
    "以下僅為試讀片段。",
    "本文仅为节选，访问网站阅读全文。",
    "本篇文章只提供部分正文。",
    "本文为试读片段，仅展示前 10%，订阅后查看完整文章。",
    "僅顯示前 ３５％。",
    "您已閱讀本文的 ２０％。",
    "还有 60% 的内容未读。",
    "剩余内容 70%，需登录后查看。",
    "还剩 80% 的内容需要付费解锁。",
    "剩余 78% 待读。",
    "订阅后可继续阅读余下内容。",
    "剩餘 ８０ ％ 需訂閱後閱讀。",
    "本篇文章已被截断。",
    "本文在 RSS 中已缩短。",
    "本文仅供付费会员阅读。",
    "本文仅限订阅用户阅读。",
    "本文为付费内容，付费后可查看。",
    "登入後繼續閱讀。",
    "购买后解锁剩余内容。",
    "【订\u200b阅后查看完整正文】",
    "This is just a preview of the post.",
    "This story is an excerpt.",
    "This post was abridged for the RSS feed.",
    "This post has been truncated in the RSS feed.",
    "This article has been truncated to fit your feed.",
    "This is a preview of the full article.",
    "Only an excerpt is available in this feed.",
    "You are reading a free preview.",
    "This is only an extract from the article.",
    "This is a shortened version of the original article.",
    "The rest of this article is for paid subscribers.",
    "Free preview.",
    "Read the full article here.",
    "Ｔｈｉｓ article has been short\u00adened for ＲＳＳ．",
    "Article truncated.",
    "Shortened for RSS.",
    "The full article is available on our website.",
    "You’ve read 25% of this article.",
    "Showing only the first 15% of the story.",
    "75% of this article remains.",
    "75% of this article is left to read.",
    "There is 60% left to read.",
    "The remaining 75% of this article is for subscribers only.",
    "This article is only available to subscribers.",
    "This is a members-only article.",
    "Read the rest of the article on our website.",
    "Subscribe now to keep reading.",
    "This story is behind a paywall.",
    "Subscribe to continue reading.",
    "This post is for paying subscribers only.",
    "[Read the full article](https://example.org/full).",
    "This **article** has been short*ened* for RSS.",
    "This article has been\nshortened for RSS.",
)


def classify(body, source="markdown", summary=None):
    content = article_content({source: body}, URL)
    return quality(content, summary, body if source == "contentHTML" else None)


class PublisherNoticeTests(unittest.TestCase):
    def test_declarations_override_long_well_punctuated_prose_at_either_end(self):
        for notice in NOTICES:
            for body in (notice + "\n\n" + FULL, FULL + "\n\n" + notice):
                with self.subTest(notice=notice, at_start=body.startswith(notice)):
                    self.assertEqual(classify(body), "partial")

    def test_notices_in_plain_text_inline_html_and_discarded_controls(self):
        for notice in (EXCERPT, SHORTENED, "本文僅為節選。"):
            with self.subTest(text=notice):
                self.assertEqual(classify(FULL + "\n\n" + notice, "contentText"), "partial")
        for banner in (
            "<p>本文共 ３５００ 字，此<span>處</span>僅摘<strong>錄</strong>部&nbsp;分內 容。</p>",
            "<p>Th<i>is</i> arti<span>cle</span> has been short<b>ened</b> for RSS.</p>",
            "<form><button>本文仅供试<em>读</em>。</button></form>",
            "<form>本篇文章僅為節選。</form>",
            "<button>Sub<span>scr</span>ibe to con<strong>tinue</strong> reading</button>",
            '<button aria-label="Sign in to read the full article"></button>',
            '<form><input type="submit" value="付费后阅读全文"></form>',
            "<div class='subscriber-only'></div>",
            "<div id=paywall></div>",
        ):
            with self.subTest(banner=banner):
                raw = f"<![CDATA[{HTML}{banner}]]>"
                self.assertEqual(classify(raw, "contentHTML"), "partial")
                self.assertEqual(classify(FULL + "\n\n" + banner), "partial")
        # A removed form can live in a different field from the selected body.
        content = article_content({"markdown": FULL}, None)
        self.assertEqual(quality(content, None, "<form>" + EXCERPT + "</form>"), "partial")

    def test_discussion_percentages_quotes_code_and_footers_are_not_notices(self):
        for extra in (
            "We studied how a paywall changes the subscription business for paid subscribers.",
            "This article examines whether to subscribe to read the news.",
            "The number of subscribers grew by 20% in the spring.",
            "This article has been shortened for RSS in examples of bad user interface copy.",
            "Read more about our subscription research in the appendix.",
            "本研究讨论订阅业务、付费墙和会员专享政策。",
            "剩余 80% 的预算将用于新设备。",
            "会员增长了 20%，还剩 80%。",
            "The remaining 75% of revenue came from subscriptions.",
            "Subscriber.",
            "我们讨论登录后阅读的体验，会员增长了 30%。",
            "研究中提到“" + EXCERPT + "”这一句提示。",
            "The label said “" + SHORTENED + "”",
            "> " + SHORTENED,
            "`" + SHORTENED + "`",
            "    " + SHORTENED,
            "````text\n```\n" + EXCERPT + "\n````",
            "~~~text\nSubscribe to read the full article.\n~~~",
            "[An unrelated link.](https://example.org/paywall)",
            "Subscribe to our newsletter for updates.",
        ):
            with self.subTest(extra=extra):
                self.assertEqual(classify(FULL + "\n\n" + extra), "full")
        for extra in (
            "<blockquote><p>" + EXCERPT + "</p></blockquote>",
            "<q>" + SHORTENED + "</q>",
            "<pre><code>" + SHORTENED + "</code></pre>",
            "<code>订阅后阅读全文。</code>",
            "<script>" + EXCERPT + "</script><style>.paywall{}</style>",
            "<footer>Subscribe to our newsletter.</footer>",
            "<footer><a class='read-more' href='/related'>Read more stories</a></footer>",
            "<p class='paywall-analysis'>The subscription business is changing.</p>",
        ):
            with self.subTest(html=extra):
                self.assertEqual(classify(HTML + extra, "contentHTML"), "full")
                self.assertEqual(classify(FULL + "\n\n" + extra), "full")

    def test_control_material(self):
        for body, expected in (
            ("", "empty"), (URL, "empty"), (URL.upper(), "empty"), (f"[Go here]({URL})", "empty"),
            (FULL + "\n\n" + URL + "。本文仅供试读。", "partial"),
            ("# Title\n\n" + URL, "empty"), ("[Read more](" + URL + ")", "partial"),
            ("A short original.", "uncertain"), (FULL[:-1], "uncertain"), (FULL, "full"),
        ):
            with self.subTest(expected=expected, size=len(body)):
                self.assertEqual(classify(body), expected)
        self.assertEqual(classify(FULL, summary=HTML), "summary")
        self.assertEqual(classify(FULL, source="summary"), "summary")
