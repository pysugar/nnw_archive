"""Transport-independent projection of one archived article. No Vault, network or model access."""

from __future__ import annotations

import hashlib
import ipaddress
import json
import re
from datetime import UTC, datetime
from typing import Any
from urllib.parse import unquote_plus, urlencode, urljoin, urlsplit

from bs4 import BeautifulSoup
from markdownify import MarkdownConverter

from . import core

ARTICLE = "nnw.article.v1"
CAPTURE = "nnw.capture.v1"
RECEIPT = "nnw.receipt.v1"
MAX_ID = 4096
MAX_MARKDOWN = 4 * 1024 * 1024
PRIVATE_KEYS = re.compile(
    r"(?i)(?:(?:access_|auth_|refresh_)?token|auth|session(?:id)?|password|api[_-]?key|key-pair-id|"
    r"x-(?:amz|goog)-(?:credential|signature|security-token)|signature|sig|jwt|bearer)"
)


class CaptureError(Exception):
    def __init__(self, code: str, status: int):
        super().__init__(code)
        self.code = code
        self.status = status


def unique_object(pairs):
    """Fail closed on duplicate JSON keys, including duplicate status and request IDs."""
    value = dict(pairs)
    if len(value) != len(pairs):
        raise ValueError
    return value


def single_line(value: Any) -> str:
    return " ".join(value.split()) if isinstance(value, str) else ""


def web_url(value: Any, base: str | None = None) -> str | None:
    """Return a passive link. This is not authorization to make a network request."""
    if not isinstance(value, str) or not (value := value.strip()) or value.startswith("#"):
        return None
    if re.search(r'[\s\x00-\x1f\x7f<>"\\]', value):
        return None
    try:
        url = urljoin(base, value) if base else value
        parts = urlsplit(url)
        if parts.scheme not in {"http", "https"} or not parts.hostname or parts.username is not None:
            return None
        keys = (unquote_plus(pair.partition("=")[0]).strip()
                for group in (parts.query, parts.fragment) for pair in re.split("[&?;]", group))
        if parts.port == 0 or any(PRIVATE_KEYS.fullmatch(key) for key in keys):
            return None
        return parts.geturl()
    except ValueError:
        return None


def original_url(row: dict[str, Any]) -> str | None:
    """Filter known non-article links locally. PKM still enforces its own public network policy."""
    def address(url):
        parts = urlsplit(url)
        query = "&".join(part for part in parts.query.split("&") if not part.lower().startswith("utm_"))
        return (parts.hostname.rstrip(".").lower(), parts.path.rstrip("/"), query)

    feeds = {address(url) for key in ("feedURL", "feedID") if (url := web_url(row.get(key)))}
    for key in ("url", "externalURL"):
        url = web_url(row.get(key))
        if not url or len(url) > 2048:
            continue
        target = address(url)
        host, path, query = target
        if target in feeds or host.removeprefix("www.") in {
            "web.archive.org", "web.archive.org.uk", "archive.is", "archive.today", "archive.ph",
            "archive.vn", "archive.md", "archive.fo", "archive.li",
        }:
            continue
        if (host.endswith((".localhost", ".local", ".internal", ".home.arpa", ".lan", ".onion"))
                or re.search(r"/(?:(?:feed|rss|atom)(?:\.xml)?|index\.xml)$", path, re.IGNORECASE)
                or re.search(r"(?:^|&)feed=(?:rss2?|atom)(?:&|$)", query, re.IGNORECASE)
                or (not path and re.search(r"(?:^|&)article=", urlsplit(url).fragment))
                or re.search(r"%(?:00|0a|0d)", url, re.IGNORECASE)):
            continue
        try:
            ip = ipaddress.ip_address(host)
        except ValueError:
            if "." not in host or re.fullmatch(r"(?:0x[0-9a-f]+|\d+)(?:\.(?:0x[0-9a-f]+|\d+))*", host):
                continue
        else:
            if not ip.is_global or ip.is_multicast or ip.is_reserved:
                continue
        return url
    return None


def timestamp(value: Any) -> str | None:
    try:
        return datetime.fromtimestamp(float(value), UTC).isoformat().replace("+00:00", "Z")
    except (TypeError, ValueError, OSError, OverflowError):
        return None


class ArticleMarkdown(MarkdownConverter):
    def convert_pre(self, el, text, parent_tags):
        # A fenced code sample may contain its own triple backticks.
        longest = max((len(run) for run in re.findall(r"`+", text)), default=0)
        fence = "`" * max(3, longest + 1)
        code = text.rstrip("\n")
        return f"\n\n{fence}\n{code}\n{fence}\n\n"


def _media_url(node, base: str | None) -> str | None:
    keys = ("data-canonical-src", "data-src", "data-original", "data-lazy-src", "data-original-src", "src")
    for key in keys:
        if url := web_url(node.get(key), base):
            return url
    container = node.find_parent("picture") or node
    for candidate in (node, *container.find_all("source")):
        if url := web_url(candidate.get("src"), base):
            return url
        # Keep embedded commas in CDN paths. Responsive descriptors delimit the URLs.
        srcset = candidate.get("srcset") or candidate.get("data-srcset") or ""
        entries = re.findall(r"(?:^|,)\s*(\S+?)\s+\d+(?:\.\d+)?[wx](?=\s*,|\s*$)", srcset)
        for value in reversed(entries or [srcset]):
            if url := web_url(value, base):
                return url
    return None


def _markdown(html: str, base: str | None) -> str:
    markup = html.strip()
    if markup.startswith("<![CDATA["):
        markup = markup[9:].removesuffix("]]>")
    if not markup:
        return ""
    converter = ArticleMarkdown(heading_style="ATX", bullets="-", autolinks=False, escape_misc=True)
    if "<" not in markup:
        return converter.escape(markup, set())
    soup = BeautifulSoup(markup, "html.parser")
    for node in soup.find_all(["head", "style", "script", "noscript", "iframe", "svg", "math", "template",
                               "form", "button", "input", "textarea", "object", "embed", "meta", "base", "link"]):
        node.decompose()
    for node in soup.find_all(True):
        if not node.parent:
            continue
        if node.name in ("img", "audio", "video"):
            # Use ordinary links so rendering a saved note does not contact a tracking pixel.
            href = _media_url(node, base)
            alt = single_line(node.get("alt"))
            label = alt or {"img": "查看图片", "audio": "收听音频", "video": "观看视频"}[node.name]
            node.name = "a"
            node.string = label if href else alt
        elif node.name == "a":
            href = None if node.find(["img", "audio", "video"]) else web_url(node.get("href"), base)
        else:
            if node.name != "source":
                node.attrs = {}
            continue
        node.attrs = {}
        if href:
            node["href"] = href.replace("(", "%28").replace(")", "%29")
    return converter.convert_soup(soup).strip()


def article_content(row: dict[str, Any], base: str | None) -> dict[str, str]:
    """Use the archived representation, even when the original URL has disappeared."""
    source, body = "none", ""
    for name in ("contentHTML", "contentText", "markdown", "summary"):
        value = row.get(name)
        if not isinstance(value, str) or not value.strip():
            continue
        if name in ("contentHTML", "summary"):
            try:
                value = _markdown(value, base)
            except (AssertionError, RecursionError, ValueError):
                value = core.html_to_text(value)
        elif name == "contentText":
            value = ArticleMarkdown(escape_misc=True).escape(value, set())
        # An existing Markdown source is already authored text. Treat it as untrusted at rendering time.
        if value.strip():
            source, body = name, value.strip().replace("\r\n", "\n").replace("\r", "\n")
            break
    return {"source": source, "markdown": body, "sha256": hashlib.sha256(body.encode()).hexdigest()}


def revision(row: dict[str, Any]) -> str:
    # A new sync, read flag or local port alone must not invalidate a pending capture.
    fields = ("articleID", "title", "url", "externalURL", "feedTitle", "datePublished", "dateArrived",
              "contentHTML", "contentText", "markdown", "summary", "attachments")
    return core.stable_hash({
        **{field: row.get(field) for field in fields},
        **{key: row[key] for key in ("feedID", "feedURL") if key in row},
        "authors": [author.get("name") for author in row.get("authors", [])],
        "retained": bool(row.get("source_deleted_at")),
    })


def project(row: dict[str, Any], origin: str) -> dict[str, Any]:
    article_id = row["articleID"]
    original = original_url(row)
    try:
        files = json.loads(row.get("attachments") or "[]")
    except (ValueError, TypeError):
        files = []
    attachments = []
    if isinstance(files, list):
        for item in files:
            if isinstance(item, dict) and (url := web_url(item.get("url"), original)):
                attachments.append({"title": single_line(item.get("title")) or None, "url": url})
    return {
        "contract": ARTICLE,
        "article_id": article_id,
        "source_key": "nnw_archive:" + article_id,
        "revision": revision(row),
        "title": single_line(row.get("title")) or "无标题文章",
        "original_url": original,
        "archive_url": origin + "/#" + urlencode({"article": article_id}),
        "feed_title": single_line(row.get("feedTitle")) or None,
        "authors": [name for author in row.get("authors", []) if (name := single_line(author.get("name")))],
        "published_at": timestamp(row.get("datePublished")),
        "arrived_at": timestamp(row.get("dateArrived")),
        "retained": bool(row.get("source_deleted_at")),
        "content": article_content(row, original),
        "attachments": attachments,
    }
