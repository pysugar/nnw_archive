"""Verify reader queries against disposable archive databases."""

import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path

from tests.test_nnw_archive import create_app, create_source_db
from tests.test_nnw_archive import nnw_archive as core


class ReaderSearchTests(unittest.TestCase):
    def setUp(self):
        root = tempfile.TemporaryDirectory(prefix="nnw-reader-")
        self.addCleanup(root.cleanup)
        directory = Path(root.name)
        self.archive = directory / "archive.sqlite3"
        source = directory / "DB.sqlite3"
        create_source_db(source)
        with closing(sqlite3.connect(source)) as db, db:
            for i in range(21):
                db.execute(
                    """INSERT INTO articles
                    (articleID, uniqueID, feedID, title, contentHTML, summary, datePublished)
                    VALUES(?, ?, ?, ?, ?, ?, ?)""",
                    (f"c{i:02}", f"c{i:02}", "test/1", f"文章{i}的知识管理与阅读",
                     "<p>" + "引言。" * 300 + f"为什么保存语言模型的资料？</p><p>例子 {i}</p>",
                     "另一段摘要", 1000 + i if i < 20 else None),
                )
                db.execute("INSERT INTO statuses VALUES(?,?,?,?)", (f"c{i:02}", i % 2, int(i in (4, 5)), 1000 + i))
            db.execute("""UPDATE articles SET contentHTML = ?
                          WHERE articleID = 'article-1'""",
                       ("<![CDATA[<style>secret</style><p>archive history 看见中文测试</p><script>hidden()</script>]]>",))
        core.sync_archive(source_db=source, archive_db=self.archive, feed_metadata_path=directory / "absent.plist")
        with closing(sqlite3.connect(self.archive)) as db, db:
            db.execute("UPDATE archive_article_meta SET source_deleted_at = '2026-12-27' WHERE articleID IN ('c04', 'c05')")
        self.client = create_app(self.archive).test_client()

    def search(self, **args):
        response = self.client.get("/api/search", query_string=args)
        self.assertEqual(response.status_code, 200, response.get_data(as_text=True))
        return response.get_json()

    def test_cjk_fragments_and_snippets_do_not_depend_on_word_boundaries(self):
        payload = self.search(q="管理 模型")
        self.assertEqual(payload["total"], 21)
        first = payload["items"][0]
        self.assertIn("语言模型", first["excerpt"])
        self.assertNotIn("另一段摘要", first["excerpt"])
        self.assertFalse(set(first) & {"total", "preview_source", "contentHTML", "contentText", "markdown"})
        self.assertEqual(self.search(q="模型", title_only=1)["total"], 0)
        self.assertEqual(self.search(q="管理", title_only=1)["total"], 21)
        self.assertEqual(self.search(q="search", title_only=1)["total"], 1)
        self.assertEqual(self.search(q="模型%")["total"], 0)
        self.assertEqual(self.search(q="模型_")["total"], 0)

    def test_cdata_and_legacy_empty_index_body_are_read_without_rewriting(self):
        self.assertEqual(self.search(q="archive history")["total"], 1)
        self.assertEqual(self.search(q="中文 HISTORY")["total"], 1)
        self.assertEqual(self.search(q="hidden")["total"], 0)
        self.assertEqual(self.search(q="secret")["total"], 0)
        with closing(sqlite3.connect(self.archive)) as db, db:
            db.execute("UPDATE archive_search SET body='' WHERE articleID='article-1'")
        before = self.archive.read_bytes()
        self.assertEqual(self.search(q="中文")["total"], 1)
        self.assertEqual(before, self.archive.read_bytes())
        self.assertEqual(core.html_to_text("  <![CDATA[<p>未截完的预览</p>  "), "未截完的预览")

    def test_fallback_if_fts_table_is_missing(self):
        with closing(sqlite3.connect(self.archive)) as db, db:
            db.execute("DROP TABLE archive_search")
        self.assertEqual(self.search(q="history 中文", feed_id="feed-1")["total"], 1)
        self.assertEqual(self.search(q="模型", unread=1, starred=1)["total"], 1)
        self.assertEqual(self.search(q="%")["total"], 0)

    def test_retained_state_is_composable_and_read_only(self):
        before = self.archive.read_bytes()
        self.assertEqual(self.search(retained=1)["total"], 2)
        self.assertEqual(self.search(retained=0)["total"], 20)
        args = {"q": "阅读", "retained": 1, "starred": 1, "unread": 1, "feed_id": "test/1", "order": "oldest"}
        self.assertEqual([row["articleID"] for row in self.search(**args)["items"]], ["c04"])
        self.assertEqual(self.search(**args, to="1003")["total"], 0)
        self.assertEqual(self.client.post("/api/articles/c04").status_code, 405)
        self.assertEqual(before, self.archive.read_bytes())

    def test_pages_are_stable_for_ties_arrival_dates_and_out_of_range_requests(self):
        with closing(sqlite3.connect(self.archive)) as db, db:
            db.execute("UPDATE articles SET datePublished=1000 WHERE articleID='c01'")
        expected = [f"c{i:02}" for i in range(21)]
        for order, ids in [("oldest", expected), ("newest", expected[::-1])]:
            with self.subTest(order=order):
                found = []
                for page in [1, 2, 999]:
                    result = self.search(q="阅读", order=order, page_size=10, page=page)
                    self.assertEqual((result["total"], result["pages"], result["page"]), (21, 3, min(page, 3)))
                    found += [row["articleID"] for row in result["items"]]
                self.assertEqual(found, ids)
        self.assertEqual(self.search(q="阅读", **{"from": "1020"})["total"], 1)
        self.assertEqual(core.search_articles(self.archive, limit=1, offset=500), [])
        self.assertEqual(core.count_articles(self.archive, starred=False), 20)
        self.assertEqual(self.client.get("/api/search?order=bad").status_code, 400)

    def test_excessive_search_terms_fail_as_a_client_error(self):
        self.assertEqual(self.client.get("/api/search", query_string={"q": " ".join(map(str, range(80)))}).status_code, 400)

    def test_locate_uses_the_same_sort_and_filters_as_the_result_list(self):
        for target, order, page in [("c00", "newest", 3), ("c20", "oldest", 3), ("c10", "newest", 2)]:
            with self.subTest(target=target, order=order):
                found = self.search(q="管理", page_size=10, order=order, locate=target)
                self.assertEqual(found["page"], page)
                self.assertIn(target, [row["articleID"] for row in found["items"]])
                self.assertNotIn("first_row", found["items"][0])
        self.assertEqual(self.search(locate="absent", page_size=10)["page"], 1)
        self.assertEqual(self.search(locate="article-1", page_size=10, order="oldest")["page"], 3)
