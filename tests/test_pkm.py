"""Verify the PKM contract with synthetic archives and a non-writing receiver."""

from __future__ import annotations

import errno
import hashlib
import json
import os
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import MagicMock, Mock, patch

from tests.test_nnw_archive import ROOT, create_app, create_source_db
from tests.test_nnw_archive import nnw_archive as core

# isort: split

from nnw_archive.pkm_contract import ARTICLE, CAPTURE, RECEIPT, project, web_url
from nnw_archive.pkm_receiver import CaptureError, LocalReceiver, read_receipt

PREFIX = "/api/integrations/pkm/v1"
HEADERS = {"Origin": "http://localhost", "X-NNW-Capture": "1", "Sec-Fetch-Site": "same-origin"}
SAMPLE = ROOT / "docs" / "integrations" / "nnw-pkm-v1.example.json"


def receipt(**fields):
    return {"contract": RECEIPT, "request_id": "a" * 32, "status": "created", "kind": "note",
            "item_id": "pkm-1", **fields}


class ArticleTests(unittest.TestCase):
    def test_html_to_markdown_preserves_structure_without_active_content(self):
        raw = """<![CDATA[<script>leak()</script><form><input value="secret"></form><style>bad</style>
          <h2>A heading</h2><p>Use <a href="../book(a)" onclick="bad()">this</a>.</p>
          <blockquote><p>quote</p></blockquote><pre><code>```py\nprint(123)\n```</code></pre>
          <img src="data:image/png;test" data-src="../media.jpg" alt="图">
          <picture><source srcset="small.jpg 1x, /cdn/w_900,c_fit/large.jpg 2x"><img alt="全图"></picture>
          <a href="javascript:bad()">unsafe</a><iframe src="https://example.org/hidden"></iframe>
          <table><tr><th>Key</th><th>Value</th></tr><tr><td>name</td><td>read</td></tr></table>]]>"""
        item = project({"articleID": "a #b/c+中文", "contentHTML": raw, "url": "https://example.org/pages/test",
                        "authors": [{"name": "Ada\n Writer", "emailAddress": "private"}, {"name": ""}],
                        "datePublished": 0, "dateArrived": "bad", "source_deleted_at": "2026-01-01",
                        "attachments": '[{"url":"./asset.pdf"},{"url":"javascript:none"},false]'}, "http://localhost")
        self.assertEqual(item["authors"], ["Ada Writer"])
        self.assertEqual(item["published_at"], "1970-01-01T00:00:00Z")
        self.assertIsNone(item["arrived_at"])
        self.assertTrue(item["retained"])
        self.assertEqual(item["archive_url"], "http://localhost/#article=a+%23b%2Fc%2B%E4%B8%AD%E6%96%87")
        self.assertEqual(item["attachments"], [{"url": "https://example.org/pages/asset.pdf", "title": None}])
        md = item["content"]["markdown"]
        for expected in ("## A heading", "[this](https://example.org/book%28a%29)", "> quote", "````\n```py",
                         "[图](https://example.org/media.jpg)", "[全图](https://example.org/cdn/w_900,c_fit/large.jpg)",
                         "| Key | Value |"):
            self.assertIn(expected, md)
        for excluded in ("javascript:", "onclick", "secret", "bad()", "leak()", "/hidden", "data:image", "!["):
            self.assertNotIn(excluded, md)
        self.assertEqual(item["content"]["sha256"], hashlib.sha256(md.encode()).hexdigest())

    def test_fallback_sources_and_private_links(self):
        row = {"articleID": "empty", "contentHTML": "<style>ignored</style>", "url": "file:///tmp/secret"}
        for field, value, body in [("none", None, ""), ("summary", "<p>Only summary</p>", "Only summary"),
                                   ("markdown", "# Native\r\n\r\n_italic_", "# Native\n\n_italic_"),
                                   ("contentText", "Literal [text]", r"Literal \[text\]")]:
            row[field] = value
            result = project(row, "http://localhost")
            self.assertEqual((result["content"]["source"], result["content"]["markdown"]), (field, body))
            self.assertIsNone(result["original_url"])
        for url in ("javascript:alert(1)", "https://x:pass@host", "https://host/?%74oken=abc", "data:text/plain,abc",
                    "https://[malformed", "https://site.test:67890", "https://site.test/?X-Amz-Signature=a",
                    "https://example.org/ok\nfoo", "https://a.test\\@b.test", None):
            self.assertIsNone(web_url(url), url)
        self.assertEqual(web_url("HTTPS://EXAMPLE.ORG/post"), "https://EXAMPLE.ORG/post")

    def test_sample_is_an_exact_protocol_example(self):
        sample = json.loads(SAMPLE.read_text())
        demo = {"articleID": "demo-001", "url": "https://example.com/articles/reading", "title": "A reading archive",
                "contentHTML": "<p>A good notebook helps you revisit an idea long after the original page is gone.</p>"
                               '<h2>Returning to the source</h2><p>See the <a href="/notes">notebook</a>.</p>',
                "authors": [{"name": "Alex"}], "datePublished": 1798333200, "dateArrived": 1798333260,
                "feedTitle": "Sample Feed", "attachments": json.dumps([{"title": "Audio", "url": "/sample.mp3"}])}
        self.assertEqual(sample["contract"], CAPTURE)
        self.assertEqual(sample["article"], project(demo, "http://127.0.0.1:8765"))


class HandoffTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory(prefix="nnw-pkm-contract-")
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        source = self.root / "source.sqlite3"
        create_source_db(source)
        self.db = self.root / "archive.sqlite3"
        core.sync_archive(source_db=source, archive_db=self.db, feed_metadata_path=self.root / "none")
        self.app = create_app(self.db, pkm_transport="socket")
        self.client = self.app.test_client()
        self.value = self.export()
        self.post = {"article_id": "article-1", "revision": self.value["revision"]}
        self.receiver = Mock()
        self.receiver.available.return_value = True
        self.receiver.submit.return_value = receipt()

    def export(self):
        response = self.client.get(PREFIX + "/article", query_string={"article_id": "article-1"})
        self.assertEqual(response.status_code, 200)
        return response.get_json()

    def send(self, **kw):
        return self.client.post(PREFIX + "/capture", headers=kw.pop("headers", HEADERS),
                                json=kw.pop("json", self.post), **kw)

    def test_disconnected_mode_has_no_side_effects(self):
        before = self.db.read_bytes()
        response = self.client.get(PREFIX)
        self.assertFalse(response.json["connected"])
        self.assertEqual(response.headers.get("Cache-Control"), "no-store")
        self.assertNotIn("Access-Control-Allow-Origin", response.headers)
        self.assertEqual(self.value["contract"], ARTICLE)
        self.assertEqual(self.value["source_key"], "nnw_archive:article-1")
        self.assertEqual(self.value["content"]["markdown"], "Hello archive history")
        self.assertEqual(self.value["revision"], self.client.get("/api/articles/article-1").json["pkm_revision"])
        self.assertNotIn("ada@example", json.dumps(self.value))
        self.assertEqual(self.send().json["error"], "not_connected")
        self.assertEqual(self.client.get(PREFIX + "/capture").status_code, 405)
        self.assertEqual(self.client.post(PREFIX + "/article").status_code, 405)
        self.assertFalse((self.root / "pkm").exists())
        self.assertEqual(self.db.read_bytes(), before)

    def test_source_identity_and_optimistic_revision(self):
        self.app.extensions["pkm_receiver"] = self.receiver
        self.assertTrue(self.client.get(PREFIX).json["connected"])
        self.assertEqual(self.export(), self.value)
        self.receiver.submit.assert_not_called()
        with closing(sqlite3.connect(self.db)) as conn, conn:
            conn.execute("UPDATE statuses SET read=1, starred=1")
            conn.execute("UPDATE archive_article_meta SET last_seen_at='2026-12-27'")
        before = self.db.read_bytes()
        self.assertEqual(self.send().json, receipt())
        self.receiver.submit.assert_called_once_with(self.value)
        self.assertEqual(self.db.read_bytes(), before)
        with closing(sqlite3.connect(self.db)) as conn, conn:
            conn.execute("UPDATE articles SET contentHTML='<p>Updated</p>'")
        new = self.export()
        self.assertEqual(new["source_key"], self.value["source_key"])
        self.assertNotEqual(new["revision"], self.value["revision"])
        self.assertEqual(self.send().json["error"], "article_changed")
        self.assertEqual(self.send(json={**self.post, "article_id": "gone"}).status_code, 404)
        self.assertEqual(self.receiver.submit.call_count, 1)

    def test_invalid_or_cross_origin_requests_do_not_reach_receiver(self):
        self.app.extensions["pkm_receiver"] = self.receiver
        for header in [{}, {"Origin": "http://localhost"}, {**HEADERS, "Origin": "null"},
                       {**HEADERS, "Origin": "http://localhost:9999"}, {**HEADERS, "Sec-Fetch-Site": "cross-site"}]:
            self.assertEqual(self.send(headers=header).status_code, 403)
        for host in ("localhost.example", "127.0.0.1.evil.test", "localhost@evil.test"):
            self.assertEqual(self.client.get(PREFIX, headers={"Host": host}).status_code, 403)
        # The cookie-aware Werkzeug test client rejects this URL before the application sees it.
        with self.app.test_request_context(PREFIX, headers={"Host": "127.0.0.1:90000"},
                                           environ_base={"REMOTE_ADDR": "127.0.0.1"}):
            self.assertEqual(self.app.full_dispatch_request().status_code, 403)
        self.assertEqual(self.client.get(PREFIX, headers={"Host": "localhost:8080"},
                                         environ_overrides={"SERVER_PORT": "8081"}).status_code, 403)
        self.assertEqual(self.client.get(PREFIX, environ_overrides={"REMOTE_ADDR": "192.0.2.2"}).status_code, 403)
        self.assertEqual(self.client.get(PREFIX + "/article?article_id=article-1",
                                         headers={"Origin": "https://other.test"}).status_code, 403)
        for query in ("", "?article_id=", "?article_id=x&article_id=y", "?article_id=%00", "?article_id=z&url=x"):
            self.assertEqual(self.client.get(PREFIX + "/article" + query).status_code, 400)
        self.assertEqual(self.client.get(PREFIX + "/article?article_id=missing").status_code, 404)
        self.assertEqual(self.client.post(PREFIX + "/capture", data="x", headers=HEADERS).status_code, 415)
        for body in [{}, [], {**self.post, "target": "http://localhost"}, {**self.post, "path": "/tmp/never"},
                     {**self.post, "revision": "wrong"}, {**self.post, "article_id": "x" * 4097}]:
            self.assertEqual(self.send(json=body).status_code, 400)
        self.assertEqual(self.send(json={"x": "a" * 40000}).status_code, 413)
        self.receiver.submit.assert_not_called()

    def test_busy_and_failure_never_report_success(self):
        self.app.extensions["pkm_receiver"] = self.receiver
        with self.app.extensions["pkm_capture_lock"]:
            self.assertEqual(self.send().json["error"], "busy")
        self.receiver.submit.assert_not_called()
        self.receiver.submit.side_effect = CaptureError("unconfirmed", 502)
        self.assertEqual(self.send().json, {"error": "unconfirmed"})
        self.receiver.submit.assert_called_once()
        self.assertFalse(self.app.extensions["pkm_capture_lock"].locked())

    def test_receipt_fields_must_match_and_private_details_are_filtered(self):
        def parse(**updates):
            raw = (json.dumps(receipt(**updates)) + "\n").encode()
            return read_receipt(raw, "a" * 32)

        self.assertEqual(parse(path="/private/vault/note", info="internal"), receipt())
        self.assertEqual(parse(status="duplicate")["status"], "duplicate")
        for update in ({"request_id": "b" * 32}, {"status": "pending"}, {"kind": "prompt"},
                       {"contract": "other"}, {"item_id": "../../wrong"}, {"item_id": ""}, {"info": "x" * 4200},
                       {"status": "rejected", "code": "not-a-known-error"}):
            with self.assertRaisesRegex(CaptureError, "unconfirmed"):
                parse(**update)
        for bad in (b"\xff\n", b'{"ok":true}\n', b"{}\n{}\n", b"0", b"null\n", b""):
            with self.assertRaisesRegex(CaptureError, "unconfirmed"):
                read_receipt(bad, "a" * 32)
        with self.assertRaisesRegex(CaptureError, "vault_unavailable"):
            parse(status="rejected", code="vault_unavailable")

    def test_fast_socket_reply_can_precede_our_half_close(self):
        bridge = LocalReceiver(self.root)
        pipe = MagicMock()
        pipe.shutdown.side_effect = OSError(errno.ENOTCONN, "Peer already closed")
        pipe.recv.return_value = (json.dumps(receipt()) + "\n").encode()
        with (patch.object(bridge, "available", return_value=True),
              patch("nnw_archive.pkm_receiver.uuid4", return_value=Mock(hex="a" * 32)),
              patch("nnw_archive.pkm_receiver.socket.socket") as connect):
            connect.return_value.__enter__.return_value = pipe
            self.assertEqual(bridge.submit(self.value), receipt())
            pipe.recv.return_value = b""
            with self.assertRaisesRegex(CaptureError, "unconfirmed"):
                bridge.submit(self.value)

    @unittest.skipUnless(hasattr(os, "getuid"), "requires Unix file ownership")
    def test_no_connection_to_symlinks_normal_files_or_nonprivate_directories(self):
        bridge = LocalReceiver(self.root)
        parent = bridge.path.parent
        parent.mkdir(mode=0o700)
        bridge.path.write_text("not a socket")
        self.assertFalse(bridge.available())
        alternate = self.root / "other"
        alternate.mkdir()
        (alternate / "pkm").symlink_to(parent)
        self.assertFalse(LocalReceiver(alternate).available())
        parent.chmod(0o755)
        with patch("nnw_archive.pkm_receiver.stat.S_ISSOCK", return_value=True):
            self.assertFalse(bridge.available())
        with patch("nnw_archive.pkm_receiver.socket.socket") as connect:
            with self.assertRaisesRegex(CaptureError, "not_connected"):
                bridge.submit(self.value)
            with self.assertRaisesRegex(CaptureError, "too_large"):
                bridge.submit({"title": "文" * 1_500_000})
            connect.assert_not_called()
