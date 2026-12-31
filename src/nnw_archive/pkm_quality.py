"""Conservatively classify RSS material before offering it as an original."""

from __future__ import annotations

import re
import unicodedata
from html import unescape

from bs4 import BeautifulSoup

from . import core

# Normalize a diagnostic copy only. Match complete publisher statements at clause
# boundaries, not keywords such as "subscription", "paywall" or an arbitrary %.
FOLD = str.maketrans(
    "閱讀節選試僅顯錄為這裡還餘後訂註冊費斷開繼續點擊會員購買鎖網頁處數刪縮減見專內覽戶該當",
    "阅读节选试仅显录为这里还余后订注册费断开继续点击会员购买锁网页处数删缩减见专内览户该当",
    "\u200b\u200c\u200d\ufeff\u00ad\u2060*_",
)
NOTICE = re.compile(r"""
    (?:^|[。.!?，,、;:（(【\[|—]) (?:提示:|注意:|注:|note:|please)?
    (?:
        # Explicit extracts, truncation and reading limits.
        (?:[本该此](?:文|篇(?:文章)?|文章)|这是|此处|以上|以下|这里|本页|文章|原文|正文|内容|本条|rss(?:中|源|订阅)?)?
        (?:内容|正文)? (?:仅|只)? (?:为|是|系|提供|保留|供|展示|显示|开放|可)?
        (?:(?:本文|原文|文章|全文) 的?)?
        (?:试[读阅](?:版|片段|内容|部分)?|(?:部分)?节选(?:版|片段|内容)?|(?:摘|节)录了?(?:部分(?:内容|正文)?)?|
           片段|部分(?:内容|正文|文章)|预览(?:版|内容|部分)?)
      | (?:本文|本篇文章|此处|以下|这里) (?:仅|只)? (?:为|是|展示|显示|提供) (?:文章|原文)? 摘要
      | (?:本文|本篇(?:文章)?|此文|内容|正文|文章|原文|内文|rss(?:内容)?)
        (?:在rss中|为rss|由rss阅读器|因篇幅限制)? (?:已|被|已经|已被|有)? (?:截断|截短|删减|删节|缩短|省略)
      | 已? 为rss (?:缩短|截断|删减) (?:本文|正文|文章)
      | (?:本文|本篇文章|此处|这里|当前|rss)? (?:仅|只) 可? (?:展示|显示|开放|提供|保留|阅读|试读)
        了? (?:正文|全文|文章|本文)? 的? 前? \d{1,6}(?:\.\d+)? (?:%|字|段|页) (?:的?(?:内容|正文))?
      | (?:您|你)? 已 (?:阅读|读完|读) (?:了)? (?:本文|文章|全文)? 的? \d{1,3}(?:\.\d+)? %
      | (?:阅读|查看|解锁|全文)? (?:剩余|余下|还剩|还有|尚有) \d{1,6}(?:\.\d+)? (?:%|字|段|页)
        (?:的?(?:内容|正文|文章|全文)
          |(?:的?(?:内容|正文|文章|全文))? (?:[未待]阅?读|未展示|需(?:要)?(?:订阅|付费|登录)后?(?:阅读|查看|解锁|可见)?))
      | (?:剩余|余下) (?:内容|正文|全文) \d{1,3}(?:\.\d+)? %
      | (?:本文|本篇文章|这是|此文) (?:为|是)? 付费(?:内容|文章)
      | (?:本文|本篇(?:文章)?|此文|本内容)? (?:为|是|仅供|仅限|只供)? (?:付费|付费会员|会员|订阅者|订阅用户|订户|成员)
        (?:专享|可见|阅读|可读|可阅读|可查看)
      | (?:剩余内容|后续内容|全文)? (?:请先|请您|请|需要|需)?
        (?:登录|登入|注册|订阅|付费|解锁|购买|开通会员|购买会员|成为会员|扫码)
        (?:后|后才|后即|以|才|即)? 可? (?:继续)? (?:阅读|查看|解锁|访问|获取)?
        (?:完整(?:文章|正文|内容)|(?:剩余|余下|全部)(?:内容|正文|全文)|全文|原文|更多|可见|阅读|继续)
      | (?:请)? (?:点击|点此|点击这里|前往)? (?:阅读|查看|继续阅读|解锁|访问)
        (?:原文|全文|更多|完整(?:文章|正文|内容)|剩余内容)
      | (?:请购买会员|继续阅读|余下全文|未完待续|阅读全文|仅展示|続きを読む)
      | (?:文章)? (?:摘要|节选|摘录|试读) (?=:)

        # English notices may be split by inline formatting or an RSS line wrap.
      | (?:(?:this|the)? (?:article|post|story|text|content|message|entry)
          (?:has been|was|is)? (?:shortened|truncated|abridged|cut short|trimmed|excerpted)
          (?:(?:for|in|to fit) (?:the|our|your|this)? (?:rss (?:feeds?|readers?)?|feed|newsletter))?
        | (?:shortened|truncated|abridged) for (?:the|our|this)? rss (?:feed)?)
      | (?:this (?:is|(?:article|post|story) is)|you are reading) (?:only|just)? (?:an?)? (?:free|paid)?
        (?:excerpt|extract|preview|summary|sample|(?:abridged|shortened|truncated) version)
        (?:(?:of|from) (?:this|the) (?:full|original)? (?:article|post|story))?
      | (?:free|paid|subscriber) preview
      | only (?:an?)? (?:excerpt|preview) is available in (?:the|this) (?:rss)? feed
      | (?:the)? full (?:article|story|post|version|text) is (?:only)?
        available (?:on (?:our|the) (?:site|website)|to (?:paid)? (?:subscribers|members))
      | (?:you(?:['’]ve|have) read|showing (?:only)? (?:the)? first)
        \d{1,3}(?:\.\d+)? % of (?:this|the) (?:article|post|story)
      | (?:there is|you have)? \d{1,3}(?:\.\d+)? % (?:is)? (?:left to read|unread)
      | (?:(?:the)? remaining)? \d{1,3}(?:\.\d+)? % of (?:this|the) (?:article|post|story)
        (?:remains|(?:is)? (?:left to read|unread|available for free|for subscribers only))
      | (?:(?:the rest of)? this (?:post|article|story|content) is)? (?:behind a paywall|
        (?:only)? (?:for|available to) (?:our)? (?:premium|paying|paid)? (?:subscribers|members) (?:only)?)
      | (?:this is a)? (?:paid)? (?:subscribers?|members?) -? only (?:article|post|story|content)?
      | (?:subscribe|sign in|sign up|log in|register|upgrade|join) (?:now)? to (?:(?:continue|keep) (?:reading)?|
        (?:read|unlock|view|access) (?:the|this)? (?:full|entire)?
          (?:story|post|article|text|content|rest (?:of (?:the|this) (?:article|post|story))?)?)
      | (?:click (?:here)? to)? (?:read|view|see) (?:the)? (?:full (?:story|post|article|text|version)|
        rest (?:of (?:the|this) (?:story|post|article))?|entire message|more)
        (?:here|on (?:our|the) (?:website|site|blog))?
      | (?:read|continue (?:reading)?) (?:this (?:post|article))? on (?:substack|medium|(?:our|the) (?:web|site|website|blog))
      | (?:to (?:read|see|view) the rest,?|to continue (?:reading)?,?) (?:please)? (?:sign in|log in|subscribe)
      | (?:unlock|purchase) (?:this|the) (?:post|article|story)
      | click (?:here)? to (?:continue|unlock|view|access|read)
      | continue reading (?:this (?:article|story|post))? | subscribe for (?:full|unlimited) access
    )
    (?=$|[。.!?，,、;:…)】\]→»|—])
""", re.VERBOSE | re.MULTILINE)
QUOTE = re.compile(r"""“[^“”\n]*”|‘[^‘’\n]*’|「[^「」\n]*」|『[^『』\n]*』|"[^"\n]*"|'[^'\n]*'""")
FENCE = re.compile(r"^(`{3,}|~{3,})")
INLINE = re.compile(r"(?<!`)(`++)[^`\n]+\1(?!`)")
LINK = re.compile(r"!?\[([^\[\]\n]*)\]\([^\n)]*\)|<?https?://[^\s。！？]+", re.IGNORECASE)
NON_TEXT = re.compile(r"[\W_]+", re.UNICODE)
END = re.compile(r"""[.!?。！？][”’'"）)」』》\]]*$""")
GATE = {"paywall", "paywall-overlay", "subscriber-only", "subscribers-only", "members-only", "more-link", "read-more"}
HTML_TAG = re.compile(r"</?[a-zA-Z][\w-]*(?:\s|/?>)")
FOOTER = re.compile(
    r"^(?:subscribe to (?:our|the) newsletter|read more (?:articles|stories)|更多文章|订阅周报)\b", re.IGNORECASE
)


def _plain(text: str) -> str:
    return LINK.sub(r"\1", text.replace("\\", "")).strip()


def _notice(text: str) -> bool:
    text = unicodedata.normalize("NFKC", unescape(text)).casefold().translate(FOLD)
    text = re.sub(r"[^\S\n]+", "", QUOTE.sub("", text))
    # Check both natural line boundaries and soft wraps inside one statement.
    return bool(re.search(r"(?:\.{3}|⋯)[\s\]）)】>。]*$", text) or NOTICE.search(text)
                or ("\n" in text and NOTICE.search(text.replace("\n", ""))))


def _html_evidence(html: str) -> str | None:
    """Keep text and discarded controls for matching. None means a structural reading gate."""
    markup = html.strip().removeprefix("<![CDATA[").removesuffix("]]>")
    if not HTML_TAG.search(markup):
        return markup
    soup = BeautifulSoup(markup, "html.parser")
    for node in soup.find_all(["head", "style", "script", "template", "svg", "pre", "code", "blockquote", "q"]):
        node.decompose()
    for node in soup.find_all(True):
        tokens = {value.casefold() for value in (node.get("id", ""), *node.get("class", []))}
        if tokens & GATE and not node.find_parent(["footer", "nav"]):
            return None
        if node.name in {"button", "input", "a"}:
            labels = [node.get("aria-label"), node.get("title")]
            if node.name == "input" and node.get("type", "").lower() in {"button", "submit"}:
                labels.append(node.get("value"))
            if any(label and _notice(label) for label in labels):
                return None
        if node.name in {"p", "div", "section", "form", "button", "br", "li", "footer", "aside"}:
            # Preserve block boundaries without separating words split across inline tags.
            node.insert(0, "\n")
            node.append("\n")
    return soup.get_text()


def _lines(body: str):
    fence = None
    for raw in body.splitlines():
        line = raw.strip()
        if fence:
            if line.startswith(fence) and not line.strip(fence[0]):
                fence = None
        elif raw.startswith(("    ", "\t")) or line.startswith((">", "\\>")):
            continue
        elif match := FENCE.match(line):
            fence = match[0]
        elif line:
            yield INLINE.sub("", line).strip()


def quality(content: dict[str, str], summary: str | None, html: str | None = None) -> str:
    """Never infer completeness from a field name or a byte count alone."""
    if content["source"] == "summary":
        return "summary"
    body = content["markdown"]
    if not body.strip() or "\0" in body:
        return "empty"
    if html:
        visible = _html_evidence(html)
        if visible is None or _notice(visible):
            return "partial"
    prose = _lines(body)
    if content["source"] == "markdown" and HTML_TAG.search(body):
        visible = _html_evidence("\n".join(prose))
        if visible is None:
            return "partial"
        prose = visible.splitlines()
    # Keep link labels for notices but never count navigation, code or URLs as prose.
    lines, markers = [], []
    for raw in prose:
        plain = _plain(raw)
        markers.append(plain.lstrip("#-* "))
        if raw.startswith(("#", "|", "- ", "* ")) or FOOTER.match(plain):
            continue
        if NON_TEXT.sub("", LINK.sub("", raw)):
            lines.append(plain)
    if _notice("\n".join(markers)):
        return "partial"
    text = " ".join(lines)
    words = NON_TEXT.sub("", text).casefold()
    if not words:
        return "empty"
    if summary:
        excerpt = NON_TEXT.sub("", _plain(core.html_to_text(summary))).casefold()
        if words in excerpt or (excerpt and excerpt in words and len(words) <= len(excerpt) * 1.15):
            return "summary"
    if re.fullmatch(r"subscribe(?: for updates)?[.!]?|请?(?:登录|订阅|注册)[。！]?", lines[-1], re.IGNORECASE):
        return "uncertain"
    paragraphs = {NON_TEXT.sub("", line).casefold() for line in lines}
    substantive = [p for p in paragraphs if len(p) >= 40]
    complete = sum(bool(END.search(line)) for line in set(lines) if len(line) >= 40)
    sentences = re.findall(r"[。！？]|[.!?](?=\s|$)", text)
    if (len(substantive) >= 3 and sum(map(len, substantive)) >= 550
            and complete >= 3 and len(sentences) >= 5 and END.search(text)):
        return "full"
    return "uncertain"
