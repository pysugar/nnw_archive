"""Reader regression scenarios. Only an explicitly selected CLI may write to the disposable Vault."""

import json
import os
import sqlite3
import sys
import threading
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from dataclasses import replace
from hashlib import sha256
from unittest.mock import patch

from playwright.sync_api import expect
from werkzeug.serving import make_server

from nnw_archive import core
from nnw_archive.pkm_cli import ArticleCLI
from nnw_archive.webapp import create_app
from tests.nnw_archive_browser_check import QuietHandler
from tests.test_pkm import HEADERS, PREFIX
from tests.test_pkm_cli import EXCERPT, FULL, SHORTENED, failure, saved


def simulated_cli(root):
    """No network or storage. Simulate v1 stdout, including identical old/new failure receipts."""
    stub = root / "offline-receipts"
    stub.write_text(f"#!{sys.executable}\n" + f"""
import json, sys
from pathlib import Path
body = json.load(sys.stdin.buffer)
url = body.get('url', '')
result = {saved(images=0)!r}
rc = 0
if body['type'] == 'markdown':
    result.update(provider='markdown', fetched=False)
elif url.endswith('/center.en.html'):
    flag = Path(__file__).with_name("cached")
    result.update(fetched=not flag.exists(), duplicate=flag.exists())
    flag.touch()
else:
    rc = 1
    result = {failure()!r}
    if url.endswith('/timeout'):
        result.update(code='timeout')
result["request_id"] = body["request_id"]
print(json.dumps(result))
sys.exit(rc)
""")
    stub.chmod(0o700)
    return stub


def quality_checks(context, root, archive, output, checks, running, hold, candidate=None):
    """Use a separate synthetic feed so a real sync can change it during a pending fetch."""
    page = context.new_page()
    loc = page.locator
    calls, evidence = [], {}
    entered, release = threading.Event(), threading.Event()
    release.set()
    source = root / "source.sqlite3"
    vault = root / "vault"
    vault.mkdir()
    stub = simulated_cli(root)

    class ObservedCLI(ArticleCLI):
        def _invoke(self, body):
            calls.append(body["type"])
            entered.set()
            assert release.wait(15)
            return super()._invoke(body)

    def reader(binary, *, verified, timeout=20):
        env = {"NNW_PKM_CLI": str(binary), "NNW_PKM_ALLOW_FALLBACK": "1" if verified else "0",
               "NNW_PKM_VAULT": str(vault), "NNW_PKM_STATE_DIR": str(root / "state")}
        with patch.dict(os.environ, env):
            cli = replace(ObservedCLI.from_environment(), timeout=timeout)
        assert cli.allow_fallback == verified and not cli.problem()
        app = create_app(archive, pkm_cli=cli, pkm_transport="cli")
        return app, make_server("127.0.0.1", 0, app, threaded=True, request_handler=QuietHandler)

    def sync(key, text):
        with closing(sqlite3.connect(source)) as db, db:
            db.execute("UPDATE articles SET markdown=? WHERE articleID=?", (text, key))
        core.sync_archive(source_db=source, archive_db=archive, feed_metadata_path=root / "missing.plist")

    def snapshot():
        return {p.relative_to(vault): sha256(p.read_bytes()).digest()
                for p in (vault / "Articles").rglob("*") if p.is_file()}

    def visit(key, mobile=False):
        page.set_viewport_size({"width": 390 if mobile else 1366, "height": 844})
        page.goto(base + "/#article=" + key)
        expect(loc(".item.active")).to_have_attribute("data-article-id", key)
        expect(loc("#capture-more")).to_be_visible()
        expect(loc("#capture")).to_be_enabled()

    def submit(manual=False):
        calls.clear()
        path = "/capture/archive" if manual else "/capture"
        with page.expect_response(base + PREFIX + path) as submit_response:
            loc("#capture-archive" if manual else "#capture").click()
        response = submit_response.value
        assert response.status == 202 and set(response.request.post_data_json) == {"article_id", "revision"}
        return response.json()["job_id"], response.request.post_data_json

    def result(label, receipt, text, status, expected, quality=None):
        job_id, body = receipt
        expect(loc("#capture-message")).to_contain_text(text, timeout=30000)
        expect(loc("#capture-feedback")).to_be_visible()
        expect(loc("#capture")).to_be_enabled()
        assert loc("#capture-archive").is_visible() == (status == "review")
        jobs = page.request.get(base + PREFIX + "/captures").json()["jobs"]
        job = next(j for j in jobs if j["job_id"] == job_id)
        assert job["revision"] == body["revision"] and job["article_id"] == body["article_id"]
        assert (job["status"], job.get("quality"), calls) == (status, quality, expected), (label, job, calls)
        if status != "saved":
            assert "已收录" not in loc("#capture-message").inner_text() and "version" not in job
        page.evaluate("() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)))")
        page.screenshot(path=str(output / (label + ".png")))
        original = page.viewport_size
        for width in (320, 390, 760, 1024, 1366):
            page.set_viewport_size({"width": width, "height": 844})
            assert loc("#capture-feedback").evaluate("""el => el.scrollWidth <= el.clientWidth + 1 &&
              el.getBoundingClientRect().right <= innerWidth + 1 && el.getBoundingClientRect().bottom < innerHeight""")
        page.set_viewport_size(original)
        files = list(vault.glob("Articles/*/*/source.md"))
        evidence[label] = {"calls": list(calls), "status": status, "quality": quality, "mode": job["mode"],
                           "message": loc("#capture-message").inner_text(),
                           "articles": len({f.parent.parent for f in files}), "versions": len(files)}
        if candidate and status == "saved" and job["mode"] != "url":
            stored = vault / "Articles" / job["id"] / job["version"] / "source.md"
            assert stored in files
            content = stored.read_text()
            assert EXCERPT not in content and SHORTENED not in content
            article = core.get_article(archive, body["article_id"])
            assert content == article["markdown"]
            record = json.loads(stored.with_name("record.json").read_text())
            assert record["original_url"] == article["url"]
            assert ("完整性未确认" in record["title"]) == (job["mode"] == "manual")
        return job

    def reject_manual(body):
        with app.test_client() as client:
            response = client.post(PREFIX + "/capture/archive", headers=HEADERS, json=body)
        assert response.status_code == 409 and response.json["error"] == "review_required"

    # The older CLI cannot attest to the source of a failure. Model it with exactly the same v1 fields.
    app, server = reader(stub, verified=False)
    with running(server) as base:
        visit("fallback", mobile=True)
        posted = submit()
        result("legacy", posted, "请核对 PKM CLI", "failed", ["url"])
        reject_manual(posted[1])
        visit("web")
        entered.clear()
        release.clear()
        try:
            posted = submit()
            assert entered.wait(3)
            expect(loc("#capture")).to_be_disabled()

            def repeat(_):
                with app.test_client() as client:
                    return client.post(PREFIX + "/capture", headers=HEADERS, json=posted[1]).json["job_id"]

            with ThreadPoolExecutor(max_workers=4) as pool:
                assert set(pool.map(repeat, range(12))) == {posted[0]}
            page.reload()
            expect(loc("#capture-message")).to_contain_text("正在获取原站正文")
        finally:
            release.set()
        web = result("url", posted, "已收录到 PKM", "saved", ["url"])
        cached = result("cache", submit(), "PKM 已有这篇原文", "saved", ["url"])
        assert web["fetched"] and not cached["fetched"] and cached["duplicate"]
        assert (web["id"], web["version"]) == (cached["id"], cached["version"])
        # Simulate opening a second tab before it has learned of the last success.
        page.close()
        page = context.new_page()
        loc = page.locator
        page.route(base + PREFIX + "/captures", lambda route: route.fulfill(json={"jobs": []}), times=1)
        visit("web")
        expect(loc("#capture-feedback")).to_be_hidden()
        page.route(base + PREFIX + "/capture", lambda route: route.abort(), times=1)
        loc("#capture").click()
        expect(loc("#capture-message")).to_contain_text("收录结果未确认")
        page.reload()
        expect(loc("#capture-message")).to_contain_text("收录结果未确认")
        assert calls == ["url"] and not snapshot()
        checks.append("simulated legacy v1: failure stops; 13 requests coalesce, cache hit, lost retry stays unknown")

    app, server = reader(candidate or stub, verified=True)
    with running(server) as base:
        # Seed real versions before replaying the two regressions against the same RSS IDs.
        visit("fallback")
        result("fallback", submit(), "原站获取失败，已收录归档正文", "saved", ["url", "markdown"], "full")
        visit("local")
        result("local", submit(), "无原文链接，已收录归档正文", "saved", ["markdown"], "full")
        if candidate:
            assert evidence["local"]["articles"] == evidence["local"]["versions"] == 2
        prior = snapshot()
        original_jobs = app.extensions["pkm_jobs"].recent()
        for key, label, notice, expected in (("fallback", "excerpt", EXCERPT, ["url"]),
                                             ("local", "shortened", SHORTENED, [])):
            sync(key, FULL + "\n\n" + notice)
            visit(key, mobile=key == "local")
            posted = submit()
            result(label, posted, "归档为节选或受限内容，未收录", "failed", expected, "partial")
            reject_manual(posted[1])
            page.reload()
            expect(loc("#capture-message")).to_contain_text("未收录")
            expect(loc("#capture-archive")).to_be_hidden()
            assert calls == expected and snapshot() == prior
            assert app.extensions["pkm_jobs"].recent()[-2:] == original_jobs
        visit("summary")
        posted = submit()
        result("summary", posted, "归档仅有摘要", "failed", ["url"], "summary")
        reject_manual(posted[1])
        assert snapshot() == prior
        checks.append("full URL fallback and URL-less originals; both partial regressions and summary deny manual writes")

        visit("short", mobile=True)
        result("manual-review", submit(), "无法确认归档正文是否完整", "review", ["url"], "uncertain")
        assert snapshot() == prior
        confirmed = submit(manual=True)
        result("manual", confirmed, "标题已标注完整性未确认", "saved", ["markdown"], "uncertain")
        reject_manual(confirmed[1])
        if candidate:
            assert evidence["manual"]["articles"] == evidence["manual"]["versions"] == 3
        prior = snapshot()
        visit("privacy")
        entered.clear()
        release.clear()
        try:
            posted = submit()
            assert entered.wait(3)
            expect(loc("#capture-message")).to_contain_text("正在获取原站正文")
            sync("privacy", FULL + "\n\n" + EXCERPT)
        finally:
            release.set()
        result("changed", posted, "归档文章已更新", "failed", ["url"])
        assert snapshot() == prior
        checks.append("manual consent used once, sync during fetch blocks stale fallback, feedback at five widths")

    app, server = reader(candidate or stub, verified=True, timeout=1)
    with running(server) as base, hold(vault):
        visit("timeout", mobile=True)
        result("timeout", submit(), "收录结果未确认（等待超时）", "unconfirmed", ["url"])
        page.reload()
        expect(loc("#capture-message")).to_contain_text("收录结果未确认")
        assert calls == ["url"] and snapshot() == prior
        checks.append("timeout remains unconfirmed on reload; no replacement or replay")
    page.close()
    return {"archive_cli": "explicit candidate" if candidate else "simulated",
            "url_success_and_legacy": "simulated", "scenarios": evidence}
