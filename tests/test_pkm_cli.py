"""Exercise the CLI path without using any installed command, user state or real Vault."""

from __future__ import annotations

import json
import os
import sqlite3
import sys
import tempfile
import threading
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
from unittest.mock import Mock, patch

from tests.test_pkm import HEADERS, PREFIX, core, create_app, create_source_db

# isort: split

from nnw_archive.pkm_cli import (
    FAILURES,
    RECEIPT,
    REQUEST,
    USAGE,
    ArticleCLI,
    parse_receipt,
)
from nnw_archive.pkm_contract import CaptureError, article_content, original_url
from nnw_archive.pkm_jobs import ACTIVE, MAX_ACTIVE
from nnw_archive.pkm_quality import quality

URL = "https://news.example.org/articles/42"
FULL = """When we opened the old notebooks, the dates in the margins looked like a second table of contents. Each date
pointed to a question that had seemed unimportant at the time. Reading those questions together made the argument clear.

We put the original pages in order, leaving room between the entries for observations. The first week appeared
uneventful, but the weather records showed a gradual change in the direction of the morning wind.

A later entry described the moment the river began to rise. The volunteers had checked the gauge at noon and again
before sunset. Their two careful measurements made it possible to compare the flood with the previous spring.

Today the notebooks are available to readers in the town library. The new catalogue keeps the original page numbers
so every observation can be traced back to the handwritten record. That small detail preserves the meaning of the collection."""
FULL = FULL.replace("\n\n", "\0").replace("\n", " ").replace("\0", "\n\n")
EXCERPT = "本文共 3500 字，此处仅摘录部分内容。"
SHORTENED = "This article has been shortened for RSS."


def saved(**changes):
    item, version = "1" * 32, "2" * 32
    return {"contract": RECEIPT, "request_id": "reader.42", "status": "saved", "duplicate": False,
            "id": item, "version": version, "path": f"Articles/{item}/{version}/source.md", "sha256": "a" * 64,
            "images": 1, "missing_images": 0, "provider": "web", "fetched": True, **changes}


def failure(code="capture_failed", **changes):
    return {"contract": RECEIPT, "request_id": "reader.42", "status": "error", "code": code,
            "retryable": code in ("capture_failed", "timeout", "interrupted"), "error": "private", **changes}


def line(data):
    return (json.dumps(data) + "\n").encode()


def verified(**changes):
    return parse_receipt(line(saved(**changes)), 0, "reader.42", "url")


class MaterialTests(unittest.TestCase):
    def test_url_priority_and_not_a_feed_archive_or_credential(self):
        self.assertEqual(original_url({"url": URL, "externalURL": "https://other.com/"}), URL)
        for value in ("https://reader.example.org/#article=42", "https://news.example.org/#access_token=test",
                      "https://news.example.org/subscribe?lang=zh&utm_source=rss",
                      None, "", "not-a-url", "file:///nonexistent", "https://n.example/feed/",
                      "https://news.example.org/subscribe?lang=zh#x", "https://news.example.org/rss/by-id",
                      "https://web.archive.org/web/0000/https://news.example.org/post",
                      "https://archive.is/abc", "http://localhost:8765/#article=1", "http://[::1]/",
                      "http://127.0.0.1:8765/", "http://10.1.0.2/reading", "http://2130706433/",
                      "http://localhost./", "https://foo.local/post", "http://x.test/p?signature=y",
                      "https://user:secret@example.org/", "https://example.org/" + "x" * 2048):
            row = {"url": value, "feedURL": "https://news.example.org/subscribe?lang=zh",
                   "feedID": "https://news.example.org/rss/by-id"}
            self.assertIsNone(original_url(row), value)
            self.assertEqual(original_url({**row, "externalURL": URL}), URL)

    def test_classification_depends_on_actual_prose(self):
        def classify(text, source="markdown", summary=None):
            return quality(article_content({source: text}, URL), summary)

        self.assertEqual(classify(""), "empty")
        chinese = "\n\n".join(f"第{i}天。" + "图书馆的工作人员将原始工作记录按日期排列，保留每个日期的读数。" * 4 for i in range(6))
        self.assertEqual(classify(chinese), "full")
        self.assertEqual(classify(FULL, "summary"), "summary")
        html = "".join(f"<p>{para}</p>" for para in FULL.split("\n\n"))
        for source, text in [("markdown", FULL), ("contentHTML", html), ("contentText", FULL)]:
            self.assertEqual(classify(text, source), "full")
            self.assertEqual(classify(text, source, html), "summary")
            self.assertEqual(classify(text, source, "A different summary"), "full")
        self.assertEqual(classify("Title.\n\n" + FULL, summary=FULL), "summary")
        self.assertEqual(classify(FULL + "\n\nSubscribe for updates."), "uncertain")
        for suffix in ("<button>Subscribe to read</button>", '<div class="paywall"></div>',
                       "<form>登录后查看全文。</form>", "<p>Read on Substack</p>"):
            raw = html + suffix
            self.assertEqual(quality(article_content({"contentHTML": raw}, URL), None, raw), "partial")
        for cutoff in ("Click here to continue.", "To see the rest, please log in.", "请购买会员。",
                       "This post is for our premium subscribers.", "……", "...", "[…]", "[Continue reading](https://example.com)",
                       "Subscribe to read the full article.", "For paid subscribers only.", "Read more →",
                       "Sign in to unlock.", "登录后可阅读全文。", "本文为会员专享。", "点击查看原文。", "繼續閱讀"):
            self.assertEqual(classify(FULL + "\n\n" + cutoff), "partial", cutoff)
        for uncertain in ("A short complete note.", FULL[:-1], FULL.replace("\n", " "), FULL.split("\n\n")[0] * 10,
                          "\n".join([FULL.split("\n\n")[0]] * 30), "```\n" + FULL + "\n```", "# Header\n" + URL):
            self.assertNotEqual(classify(uncertain), "full")
        self.assertEqual(classify("<script>secret</script>", "contentHTML"), "empty")


class ProtocolTests(unittest.TestCase):
    def test_fallback_requires_an_explicit_cli_and_local_opt_in(self):
        with patch.dict(os.environ, {}, clear=True):
            self.assertFalse(ArticleCLI.from_environment().allow_fallback)
            os.environ["NNW_PKM_ALLOW_FALLBACK"] = "1"
            self.assertFalse(ArticleCLI.from_environment().allow_fallback)
            os.environ["NNW_PKM_CLI"] = "/isolated/0.1.2rc1/pkm"
            for value in ("", "0", "yes", "true", "auto", "1 ", "0.1.2rc1", "1"):
                with patch.dict(os.environ, {"NNW_PKM_ALLOW_FALLBACK": value}):
                    self.assertIs(ArticleCLI.from_environment().allow_fallback, value == "1")

    def test_configuration_is_local_and_fails_closed(self):
        with patch.dict(os.environ, {}, clear=True):
            cli = ArticleCLI.from_environment()
            self.assertEqual(cli.executable, Path.home() / ".local/bin/pkm")
            self.assertEqual(cli.vault, Path("/opt/pkm/vault"))
            self.assertIsNone(cli.state_dir)
            self.assertEqual(cli.timeout, 180)
            for key, invalid in (("NNW_PKM_CLI", "pkm"), ("NNW_PKM_TIMEOUT", "0"), ("NNW_PKM_VAULT", ""),
                                 ("NNW_PKM_STATE_DIR", "relative"), ("NNW_PKM_TIMEOUT", "241"),
                                 ("PKM_STATE_DIR", ""), ("NNW_PKM_TIMEOUT", "1; rm")):
                with patch.dict(os.environ, {key: invalid}):
                    self.assertEqual(ArticleCLI.from_environment().problem(), "cli_config")
            with patch.dict(os.environ, {"PKM_STATE_DIR": "/explicit/privacy", "PKM_VAULT": "/explicit/vault"}):
                self.assertEqual(ArticleCLI.from_environment().state_dir, Path("/explicit/privacy"))
                self.assertEqual(ArticleCLI.from_environment().vault, Path("/explicit/vault"))

    def test_receipt_is_strict_and_does_not_leak_paths(self):
        self.assertEqual(verified()["id"], "1" * 32)
        self.assertNotIn("path", verified())
        self.assertNotIn("sha256", verified())
        self.assertTrue(verified(duplicate=True, fetched=False)["duplicate"])
        for key, value in [("contract", "wrong"), ("request_id", "wrong"), ("status", "success"),
                           ("duplicate", 1), ("duplicate", "false"), ("id", "bad"), ("id", 1), ("version", []),
                           ("version", "0" * 32), ("path", "/tmp/test"), ("sha256", "X" * 64), ("images", True),
                           ("images", 201), ("missing_images", -1), ("missing_images", 0.5), ("provider", "markdown"),
                           ("unknown", "ignored"), ("fetched", False), ("fetched", 1)]:
            with self.subTest(key=key, value=value), self.assertRaisesRegex(CaptureError, "unconfirmed"):
                verified(**{key: value})
        for key in saved():
            data = saved()
            del data[key]
            with self.subTest(missing=key), self.assertRaisesRegex(CaptureError, "unconfirmed"):
                parse_receipt(line(data), 0, "reader.42", "url")
        for raw, code in ((b"", 0), (b"null\n", 0), (line(saved()) * 2, 0), (b"error\n" + line(saved()), 0),
                          (b"\xff\n", 1), (line(saved())[:-1], 0), (line(saved()), -15), (line(saved()), 1),
                          (line(failure()), 2), (line(failure()), 0), (line(failure()), -9),
                          (line(failure(request_id=None)), 1), (line(failure(retryable=False)), 1),
                          (line(failure(error="")), 1), (line(failure(code="fake")), 1),
                          (line(failure(extra="ignored")), 1), (line(failure(error="a"*20000)), 1),
                          (line(failure()).replace(b"{", b'{"code":"other",'), 1)):
            with self.subTest(code=code), self.assertRaisesRegex(CaptureError, "unconfirmed"):
                parse_receipt(raw, code, "reader.42", "url")
        for code in FAILURES | USAGE:
            with self.assertRaisesRegex(CaptureError, "^" + code + "$"):
                parse_receipt(line(failure(code)), 2 if code in USAGE else 1, "reader.42", "url")
        for payload, code in [(saved(), 0), (failure(), 1)]:
            with self.assertRaisesRegex(CaptureError, "unconfirmed"):
                parse_receipt(line(payload), code, "reader.42", "markdown")

    def test_capture_failure_must_be_a_correlated_url_receipt_not_socket_or_diagnostics(self):
        for field, value in (
            ("request_id", "old"), ("retryable", 1), ("retryable", "true"), ("retryable", None),
            ("status", "failed"), ("contract", "nnw.receipt.v1"), ("contract", "pkm.article.receipt.v2"),
            ("error", "  "), ("error", []), ("code", ["capture_failed"]), ("version", "0.1.2rc1"),
        ):
            with self.subTest(field=field, value=value), self.assertRaisesRegex(CaptureError, "^unconfirmed$"):
                parse_receipt(line(failure(**{field: value})), 1, "reader.42", "url")
        for token in (None, "", "a" * 129, "invalid id", "a\n", 123):
            with self.subTest(token=token), self.assertRaisesRegex(CaptureError, "^unconfirmed$"):
                parse_receipt(line(failure(request_id=token)), 1, token, "url")
        for rc, kind in ((True, "url"), (1.0, "url"), (1, "socket"), (1, "markdown")):
            with self.subTest(rc=rc, kind=kind), self.assertRaisesRegex(CaptureError, "^unconfirmed$"):
                parse_receipt(line(failure()), rc, "reader.42", kind)
        for key in failure():
            payload = failure()
            del payload[key]
            with self.subTest(missing=key), self.assertRaisesRegex(CaptureError, "^unconfirmed$"):
                parse_receipt(line(payload), 1, "reader.42", "url")
        for raw in (line(failure()) * 2, line(failure())[:-1], b"\xff\n", b"",
                    line(failure()).replace(b"{", b'{"request_id":"reader.42",')):
            with self.assertRaisesRegex(CaptureError, "^unconfirmed$"):
                parse_receipt(raw, 1, "reader.42", "url")
        with self.assertRaisesRegex(CaptureError, "^capture_failed$"):
            parse_receipt(line(failure(error="Opaque diagnostic")), 1, "reader.42", "url")

    def test_command_uses_fixed_arguments_stdin_and_real_timeout_cleanup(self):
        with tempfile.TemporaryDirectory(prefix="cli arguments ") as tmp:
            root = Path(tmp)
            executable = root / "test ; offline"
            audit = root / "audit.jsonl"
            executable.write_text(f"#!{sys.executable}\n" + '''
import json, os, sys, time
from pathlib import Path
body = json.load(sys.stdin.buffer)
with Path(__file__).with_name("audit.jsonl").open("a") as output:
    print(json.dumps([sys.argv[1:], body, "SECRET" in os.environ]), file=output)
if body.get("url") == "https://slow.example/":
    time.sleep(60)
answer = ''' + repr(saved()) + '''
answer["request_id"] = body["request_id"]
if body["type"] == "markdown":
    answer.update(provider="markdown", fetched=False)
print(json.dumps(answer))
''')
            executable.chmod(0o700)
            cli = ArticleCLI(executable, root / "Vault ; name", root / "test state", 1)
            url = URL + "?x=$(false)"
            with patch.dict(os.environ, {"SECRET": "private"}):
                self.assertTrue(cli.fetch(url)["fetched"])
                self.assertFalse(cli.archive("Title", "A story.", url)["fetched"])
                with patch("nnw_archive.pkm_cli.EXTRA_SECONDS", 0), self.assertRaisesRegex(CaptureError, "timeout"):
                    cli.fetch("https://slow.example/")
            calls = [json.loads(s) for s in audit.read_text().splitlines()]
            self.assertEqual(len(calls), 3)
            self.assertEqual(len({b["request_id"] for _, b, _ in calls}), 3)
            for args, body, leaked in calls:
                self.assertEqual(args, ["articles", "add", "--stdin", "--vault", str(cli.vault),
                                        "--timeout", "1", "--state-dir", str(cli.state_dir)])
                self.assertFalse(leaked)
                self.assertEqual(body.pop("contract"), REQUEST)
                self.assertRegex(body.pop("request_id"), "^[a-f0-9]{32}$")
            self.assertEqual(calls[0][1], {"type": "url", "url": url})
            self.assertEqual(calls[1][1], {"type": "markdown", "url": url, "title": "Title", "markdown": "A story."})
            with self.assertRaisesRegex(CaptureError, "too_large"):
                cli.archive("Title", "文" * 1_500_000, None)
            for title, markdown in ((" ", FULL), ("A\nB", FULL), ("\0", FULL), ("Title", " \n"), ("T", "\0")):
                with self.assertRaisesRegex(CaptureError, "^invalid_request$"):
                    cli.archive(title, markdown, None)
            self.assertEqual(len(audit.read_text().splitlines()), 3)
            with patch("subprocess.Popen", side_effect=FileNotFoundError), self.assertRaisesRegex(CaptureError, "cli_unavailable"):
                cli.fetch(url)


class AsyncAPITests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="nnw-pkm-queue-")
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        source = self.root / "source.sqlite3"
        self.db = self.root / "archive.sqlite3"
        create_source_db(source)
        core.sync_archive(source_db=source, archive_db=self.db, feed_metadata_path=self.root / "none")
        self.cli = Mock(spec=ArticleCLI)
        self.cli.problem.return_value = None
        self.cli.allow_fallback = True
        self.cli.fetch.return_value = verified()
        self.cli.archive.return_value = parse_receipt(line(saved(provider="markdown", fetched=False)),
                                                       0, "reader.42", "markdown")
        self.app = create_app(self.db, pkm_transport="cli", pkm_cli=self.cli)
        self.client = self.app.test_client()
        self.body = self.edit()

    def edit(self, text=FULL, url=URL, summary="A summary"):
        with closing(sqlite3.connect(self.db)) as db, db:
            db.execute("UPDATE articles SET markdown=?, url=?, summary=?, contentHTML=NULL", (text, url, summary))
        return {"article_id": "article-1", "revision": self.client.get("/api/articles/article-1").json["pkm_revision"]}

    def submit(self, body=None, manual=False, headers=HEADERS):
        return self.client.post(PREFIX + ("/capture/archive" if manual else "/capture"),
                                headers=headers, json=body or self.body)

    def finish(self, response):
        self.assertEqual(response.status_code, 202, response.json)
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            for job in self.client.get(PREFIX + "/captures").json["jobs"]:
                if job["job_id"] == response.json["job_id"] and job["status"] not in ACTIVE:
                    return job
            time.sleep(.005)
        self.fail("Reader job did not finish")

    def test_cli_default_and_readonly_guards(self):
        with patch.dict(os.environ, {"NNW_PKM_CLI": str(self.root / "absent")}, clear=True):
            app = create_app(self.db)
        with app.test_client() as client:
            self.assertEqual(client.get(PREFIX).json["transport"], "cli")
            self.assertNotIn("pkm_receiver", app.extensions)
            self.assertEqual(client.post(PREFIX + "/capture", headers=HEADERS, json=self.body).json["error"],
                             "cli_unavailable")
        self.assertEqual(self.client.get(PREFIX + "/captures").json, {"jobs": []})
        self.assertEqual(self.client.get(PREFIX + "/captures", headers={"Origin": "https://site"}).status_code, 403)
        self.assertEqual(self.client.get(PREFIX + "/captures").headers["Cache-Control"], "no-store")
        for manual in (False, True):
            self.assertEqual(self.submit(manual=manual, headers={}).status_code, 403)
            self.assertEqual(self.submit(manual=manual, headers={**HEADERS, "Origin": "null"}).status_code, 403)
            for key in ("url", "markdown", "command", "cli", "vault", "state_dir", "timeout", "refresh",
                        "args", "allow_fallback", "retryable", "quality", "mode"):
                self.assertEqual(self.submit({**self.body, key: "injected"}, manual).status_code, 400)
            self.assertEqual(self.submit({**self.body, "revision": "0"*64}, manual).json["error"], "article_changed")
        duplicate = json.dumps(self.body).replace("{", '{"article_id":"different",', 1)
        self.assertEqual(self.client.post(PREFIX + "/capture", headers=HEADERS, content_type="application/json",
                                          data=duplicate).status_code, 400)
        self.assertEqual(self.submit(manual=True).json["error"], "review_required")
        self.cli.fetch.assert_not_called()
        self.cli.archive.assert_not_called()

    def test_url_wins_even_for_summary_and_returns_only_verified_fields(self):
        before = self.edit(None)
        digest = self.db.read_bytes()
        job = self.finish(self.submit(before))
        self.assertEqual((job["status"], job["mode"]), ("saved", "url"))
        self.assertEqual(job["version"], "2"*32)
        self.assertNotIn(URL, json.dumps(job))
        self.assertNotIn("path", job)
        self.cli.fetch.assert_called_once_with(URL)
        self.cli.archive.assert_not_called()
        self.assertEqual(self.db.read_bytes(), digest)

    def test_inaccessible_archive_and_failed_thread_start_never_leak_or_replay(self):
        with patch("nnw_archive.pkm_jobs.core.get_article", side_effect=PermissionError("private path")):
            self.assertEqual(self.submit().json, {"error": "archive_unavailable"})
        with patch("nnw_archive.pkm_jobs.threading.Thread.start", side_effect=RuntimeError):
            self.assertEqual(self.submit().json, {"error": "busy"})
        self.assertFalse(self.client.get(PREFIX + "/captures").json["jobs"])
        self.assertEqual(self.finish(self.submit())["status"], "saved")
        self.cli.fetch.assert_called_once()

    def test_only_a_definitive_capture_failure_allows_full_markdown(self):
        self.cli.fetch.side_effect = CaptureError("capture_failed", 409)
        job = self.finish(self.submit())
        self.assertEqual((job["status"], job["mode"]), ("saved", "fallback"))
        self.cli.archive.assert_called_once_with("Deep Search", FULL, URL)
        self.cli.archive.reset_mock()
        self.cli.archive.side_effect = CaptureError("storage_error", 409)
        self.assertEqual(self.finish(self.submit())["error"], "storage_error")
        self.assertEqual(self.submit(manual=True).status_code, 409)
        self.cli.archive.assert_called_once()

    def test_legacy_or_unverified_cli_stops_before_evaluating_url_fallback(self):
        self.cli.allow_fallback = False
        self.assertFalse(self.client.get(PREFIX).json["allow_fallback"])
        self.cli.fetch.side_effect = CaptureError("capture_failed", 409)
        with patch("nnw_archive.pkm_jobs.article_content") as material:
            for text in (FULL, EXCERPT, "A short note."):
                body = self.edit(text)
                job = self.finish(self.submit(body))
                self.assertEqual((job["status"], job["mode"], job["error"]),
                                 ("failed", "url", "fallback_disabled"))
                self.assertNotIn("quality", job)
                self.assertEqual(self.submit(body, manual=True).json["error"], "review_required")
            material.assert_not_called()
        self.cli.archive.assert_not_called()
        self.cli.fetch.side_effect = None
        self.assertEqual(self.finish(self.submit(self.edit()))["mode"], "url")
        self.assertEqual(self.finish(self.submit(self.edit(FULL, None)))["mode"], "archive")
        self.cli.archive.assert_called_once_with("Deep Search", FULL, None)

    def test_exact_reader_regressions_never_allow_markdown_or_manual_override(self):
        self.assertTrue(self.client.get(PREFIX).json["allow_fallback"])
        self.cli.fetch.side_effect = CaptureError("capture_failed", 409)
        for url, notice, mode in ((URL, EXCERPT, "fallback"), (None, SHORTENED, "archive")):
            body = self.edit(FULL + "\n\n" + notice, url)
            job = self.finish(self.submit(body))
            self.assertEqual((job["status"], job["mode"], job["quality"]), ("failed", mode, "partial"))
            self.assertNotIn("id", job)
            self.assertNotIn("version", job)
            self.assertEqual(self.submit(body, manual=True).json["error"], "review_required")
        self.cli.fetch.assert_called_once_with(URL)
        self.cli.archive.assert_not_called()

    def test_even_retryable_non_source_errors_and_old_attempts_cannot_authorize_fallback(self):
        def reply(_):
            return parse_receipt(line(payload), rc, "current", "url")

        self.cli.fetch.side_effect = reply
        with patch("nnw_archive.pkm_jobs.article_content") as material:
            for code in sorted((FAILURES | USAGE) - {"capture_failed"}):
                rc = 2 if code in USAGE else 1
                payload = failure(code, request_id="current", retryable=True, error="capture_failed")
                job = self.finish(self.submit())
                self.assertEqual(job["error"], code)
                self.assertEqual(self.submit(manual=True).status_code, 409)
            rc = 0
            payload = saved(request_id="current", duplicate=True, fetched=False)
            self.assertTrue(self.finish(self.submit())["duplicate"])
            for rc, payload in ((0, saved(request_id="old")), (1, failure(request_id="old")),
                                (1, failure(request_id="current", retryable=False))):
                job = self.finish(self.submit())
                self.assertEqual(job["status"], "unconfirmed")
                self.assertNotIn("version", job)
                self.assertEqual(self.submit(manual=True).status_code, 409)
            material.assert_not_called()
        self.cli.archive.assert_not_called()

    def test_no_silent_fallback_for_rejected_or_malformed_addresses(self):
        for url in ("file:///bad", "  ", "https://private.example/?token=secret",
                    "https://example.org/rss.xml", "https://archive.is/abc", "http://localhost:8765/"):
            with self.subTest(url=url):
                job = self.finish(self.submit(self.edit(FULL, url)))
                self.assertEqual(job["error"], "invalid_url")
                self.assertEqual(self.submit(self.edit(FULL, url), manual=True).status_code, 409)
        self.cli.fetch.assert_not_called()
        self.cli.archive.assert_not_called()

    def test_external_url_is_a_source_not_a_missing_url(self):
        self.cli.allow_fallback = False
        for value, status in ((URL, "saved"), ("https://news.example.org/?token=secret", "failed")):
            with closing(sqlite3.connect(self.db)) as db, db:
                db.execute("UPDATE articles SET externalURL=?", (value,))
            job = self.finish(self.submit(self.edit(FULL, None)))
            self.assertEqual(job["status"], status)
            if status == "failed":
                self.assertEqual(job["error"], "invalid_url")
        self.cli.fetch.assert_called_once_with(URL)
        self.cli.archive.assert_not_called()

    def test_unverified_cli_can_still_confirm_a_short_local_article(self):
        self.cli.allow_fallback = False
        body = self.edit("Local note.", None)
        self.assertEqual(self.finish(self.submit(body))["status"], "review")
        self.cli.archive.assert_not_called()
        self.assertEqual(self.finish(self.submit(body, manual=True))["status"], "saved")
        self.cli.fetch.assert_not_called()
        self.cli.archive.assert_called_once_with("Deep Search（归档内容，完整性未确认）", "Local note.", None)

    def test_sync_during_markdown_assessment_invalidates_all_write_paths(self):
        self.cli.fetch.side_effect = CaptureError("capture_failed", 409)
        for url, manual in ((URL, False), (None, False), (URL, True)):
            body = self.edit("Short note." if manual else FULL, url)
            if manual:
                self.assertEqual(self.finish(self.submit(body))["status"], "review")

            def changed(*args):
                self.edit("Newer edition.")
                return quality(*args)

            with self.subTest(url=url, manual=manual), patch("nnw_archive.pkm_jobs.quality", side_effect=changed):
                self.assertEqual(self.finish(self.submit(body, manual))["error"], "article_changed")
        self.cli.archive.assert_not_called()

    def test_rejections_do_not_retry_or_enable_manual_bypass(self):
        for code in sorted((FAILURES | USAGE | {"unconfirmed", "cli_unavailable"}) - {"capture_failed"}):
            with self.subTest(code=code):
                self.cli.fetch.side_effect = CaptureError(code, 502)
                job = self.finish(self.submit())
                self.assertEqual(job["error"], code)
                expected = "unconfirmed" if code in ("unconfirmed", "timeout", "interrupted") else "failed"
                self.assertEqual(job["status"], expected)
                self.assertEqual(self.submit(manual=True).status_code, 409)
        self.cli.archive.assert_not_called()

    def test_review_is_explicit_single_use_and_bound_to_revision(self):
        self.cli.fetch.side_effect = CaptureError("capture_failed", 409)
        short = self.edit("Short note.")
        job = self.finish(self.submit(short))
        self.assertEqual((job["status"], job["quality"]), ("review", "uncertain"))
        self.cli.archive.assert_not_called()
        changed = self.edit("Updated short note.")
        self.assertEqual(self.submit(short, True).json["error"], "article_changed")
        self.assertEqual(self.submit(changed, True).json["error"], "review_required")
        self.assertEqual(self.finish(self.submit(changed))["status"], "review")
        task = self.finish(self.submit(changed, True))
        self.assertEqual((task["status"], task["mode"]), ("saved", "manual"))
        self.cli.archive.assert_called_once_with("Deep Search（归档内容，完整性未确认）", "Updated short note.", URL)
        self.assertEqual(self.submit(changed, True).status_code, 409)
        self.assertEqual(self.cli.fetch.call_count, 2)

    def test_weak_and_absent_sources(self):
        self.cli.fetch.side_effect = CaptureError("capture_failed", 409)
        for url in (None, URL):
            for body, summary, kind in ((None, None, "empty"), (None, FULL, "summary"),
                                        (FULL + "\n\nRead more", "", "partial"), (FULL, FULL, "summary")):
                request = self.edit(body, url, summary)
                result = self.finish(self.submit(request))
                self.assertEqual(result["status"], "failed")
                self.assertEqual(result["quality"], kind)
                self.assertEqual(self.submit(request, True).status_code, 409)
        self.cli.archive.assert_not_called()
        self.cli.fetch.reset_mock()
        rejected = self.finish(self.submit(self.edit(FULL, "https://site.test/?token=private")))
        self.assertEqual(rejected["error"], "invalid_url")
        self.cli.archive.assert_not_called()
        archived = self.finish(self.submit(self.edit(FULL, None)))
        self.assertEqual(archived["mode"], "archive")
        self.cli.fetch.assert_not_called()
        self.cli.archive.assert_called_once_with("Deep Search", FULL, None)

    def test_queued_or_fallback_cannot_save_changed_content(self):
        entered, release = threading.Event(), threading.Event()

        def delayed(_url):
            entered.set()
            release.wait(4)
            raise CaptureError("capture_failed", 409)

        self.cli.fetch.side_effect = delayed
        first = self.submit()
        try:
            self.assertTrue(entered.wait(2))
            second = self.submit(self.edit("New content"))
            self.edit("Updated again")
        finally:
            release.set()
        for response in (first, second):
            self.assertEqual(self.finish(response)["error"], "article_changed")
        self.cli.fetch.assert_called_once()
        self.cli.archive.assert_not_called()

    def test_queue_is_bounded_and_coalesces_repeats_without_blocking_reads(self):
        release = threading.Event()
        self.cli.fetch.side_effect = lambda _: release.wait(5) and verified()
        try:
            def run(_):
                with self.app.test_client() as client:
                    return client.post(PREFIX + "/capture", headers=HEADERS, json=self.body)
            with ThreadPoolExecutor(max_workers=6) as pool:
                accepted = list(pool.map(run, range(16)))
            self.assertEqual(len({result.json["job_id"] for result in accepted}), 1)
            self.assertEqual(self.client.get("/api/search").status_code, 200)
            tasks = [self.submit(self.edit(str(i))) for i in range(MAX_ACTIVE - 1)]
            self.assertEqual(self.submit(self.edit("overflow")).json["error"], "busy")
        finally:
            release.set()
        self.assertEqual(self.finish(accepted[0])["status"], "saved")
        for task in tasks:
            self.assertEqual(self.finish(task)["error"], "article_changed")
        self.cli.fetch.assert_called_once()
