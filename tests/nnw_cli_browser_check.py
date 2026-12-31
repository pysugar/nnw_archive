"""Disposable reader checks with simulated receipts and optional, explicitly selected PKM CLI runs."""

from __future__ import annotations

import argparse
import fcntl
import json
import os
import plistlib
import re
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, contextmanager
from hashlib import sha256
from pathlib import Path
from unittest.mock import patch
from urllib.parse import urlparse

from playwright.sync_api import expect, sync_playwright
from werkzeug.serving import make_server

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "src")]

from nnw_archive import core
from nnw_archive.pkm_cli import ArticleCLI
from nnw_archive.webapp import create_app
from tests.nnw_archive_browser_check import QuietHandler
from tests.nnw_quality_browser import quality_checks
from tests.test_nnw_archive import create_source_db
from tests.test_pkm import HEADERS, PREFIX
from tests.test_pkm_cli import FULL

PUBLIC = "https://www.w3.org/Style/Examples/007/center.en.html"
DEAD = "https://nnw-unavailable.invalid/"
SUMMARY = "RSS excerpt only, not the full text."


def fixture(root):
    source = root / "source.sqlite3"
    archive = root / "archive.sqlite3"
    create_source_db(source)
    with closing(sqlite3.connect(source)) as db, db:
        for index, (key, title, url, markdown) in enumerate([
            ("web", "Centering a block with CSS", PUBLIC, None),
            ("local", "The town library · 离线原文", None, FULL),
            ("fallback", "Observations from the river", DEAD + "flood", FULL),
            ("summary", "仅有订阅摘要", DEAD + "summary", None),
            ("short", "一封来自图书馆的短笺", DEAD + "short", "笔记已经按日期排好，可以在图书馆的二楼阅览。"),
            ("privacy", "应遵循仅本机设置", DEAD + "private", FULL),
            ("timeout", "测试等待超时", DEAD + "timeout", FULL),
        ]):
            db.execute("""INSERT INTO articles(articleID, feedID, uniqueID, title, markdown, summary, url, datePublished)
                          VALUES(?, 'feed-1', ?, ?, ?, ?, ?, ?)""",
                       (key, key, title, markdown, SUMMARY, url, 1_790_000_000 - index))
            db.execute("INSERT INTO statuses VALUES(?,0,0,?)", (key, 1_790_000_000 - index))
    core.sync_archive(source_db=source, archive_db=archive, feed_metadata_path=root / "missing.plist")
    return archive


@contextmanager
def running(server):
    with server:
        thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
        thread.start()
        try:
            yield f"http://127.0.0.1:{server.server_port}"
        finally:
            server.shutdown()
            thread.join(5)


@contextmanager
def hold(directory):
    # Force the actual PKM CLI to wait on its normal interprocess lock, without changing any file.
    fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield
    finally:
        os.close(fd)


def desktop_absent():
    names = subprocess.check_output(["ps", "-axo", "comm"], text=True)
    if any(name.endswith("/PKM.app/Contents/MacOS/PKM") for name in names.splitlines()):
        raise RuntimeError("PKM.app is running. No application was stopped.")


@contextmanager
def validate_contract(directory, command, metrics):
    """Optionally validate real subprocess traffic, without saving the raw inputs or outputs."""
    if not directory:
        yield
        return
    from jsonschema import Draft202012Validator

    def schema(kind):
        spec = json.loads((directory / f"article-{kind}-v1.schema.json").read_text())
        Draft202012Validator.check_schema(spec)
        return Draft202012Validator(spec)

    capture, receipt = schema("capture"), schema("receipt")
    seen, counts = set(), Counter()
    communicate = subprocess.Popen.communicate

    def checked(process, data=None, **kwargs):
        out, err = communicate(process, data, **kwargs)
        if process.args[:4] == [str(command), "articles", "add", "--stdin"]:
            request = json.loads(data.decode("utf-8"))
            reply = json.loads(out.decode("utf-8"))
            assert capture.is_valid(request) and receipt.is_valid(reply)
            assert request["request_id"] == reply["request_id"] and request["request_id"] not in seen
            seen.add(request["request_id"])
            counts[request["type"] + "/" + reply.get("code", reply["status"])] += 1
        return out, err

    with patch.object(subprocess.Popen, "communicate", checked):
        yield
    assert seen
    metrics["schema_checked"] = dict(counts)


def accept(page, root, archive, output, checks, verify_absence):
    loc = page.locator
    page.set_default_timeout(10000)
    requests = []
    page.on("request", lambda req: requests.append(req) if req.method == "POST" else None)
    page.add_init_script("""
      window.unexpected = [];
      Object.defineProperty(navigator, 'clipboard', {value: {writeText: () => window.unexpected.push('copy')}});
      window.showSaveFilePicker = () => window.unexpected.push('save');
    """)

    def start(port=0):
        app = create_app(archive)
        cli = app.extensions["pkm_jobs"].cli
        assert cli.vault == root / "vault" and cli.state_dir == root / "state" and cli.executable.is_absolute()
        return app, make_server("127.0.0.1", port, app, threaded=True, request_handler=QuietHandler)

    def jobs():
        return page.request.get(base + PREFIX + "/captures").json()["jobs"]

    def job(key):
        return next(item for item in jobs() if item["article_id"] == key)

    def visit(key):
        page.goto(base + "/#article=" + key)
        expect(loc(".item.active")).to_have_attribute("data-article-id", key)
        expect(loc("#capture-more")).to_be_visible()
        expect(page.frame_locator("#article-frame").locator("h1")).to_be_visible()

    def submit(manual=False):
        path = "/capture/archive" if manual else "/capture"
        with page.expect_response(base + PREFIX + path) as hit:
            loc("#capture-archive" if manual else "#capture").click()
        assert hit.value.status == 202, hit.value.text()
        assert set(hit.value.request.post_data_json) == {"article_id", "revision"}
        expect(loc("#pkm-dialog")).to_be_hidden()
        return hit.value.json()

    def feedback(text, timeout=30000):
        expect(loc("#capture-feedback")).to_be_visible()
        expect(loc("#capture-message")).to_contain_text(text, timeout=timeout)

    app, server = start()
    port = server.server_port
    if verify_absence:
        desktop_absent()
    with running(server) as base:
        visit("web")
        assert not jobs()
        assert page.request.get(base + PREFIX).json()["transport"] == "cli"
        before = time.monotonic()
        with hold(root / "vault"):
            accepted = submit()
            feedback("正在获取原站正文")
            expect(loc("#capture")).to_be_disabled()
            page.screenshot(path=str(output / "web-pending.png"))
            body = requests[-1].post_data_json

            def again(_):
                with app.test_client() as client:
                    response = client.post(PREFIX + "/capture", headers=HEADERS, json=body)
                    assert response.status_code == 202
                    return response.json["job_id"]

            with ThreadPoolExecutor(max_workers=6) as pool:
                assert set(pool.map(again, range(12))) == {accepted["job_id"]}
            page.reload()
            feedback("正在获取原站正文")
            expect(loc("#capture")).to_be_disabled()
            loc("#next-article").click()
            expect(loc(".item.active")).to_have_attribute("data-article-id", "local")
            expect(loc("#capture")).to_be_enabled()
            expect(loc("#capture-feedback")).to_be_hidden()
            submit()
            feedback("等待 PKM")
            loc("#capture-history").click()
            expect(loc("#capture-list li")).to_have_count(2)
            page.screenshot(path=str(output / "queued.png"))
            page.keyboard.press("Escape")
            # Exceed the old 15 second deadline with the real CLI, including a live, responsive reader.
            page.wait_for_function("() => performance.now() > 15500", timeout=20000)
            assert time.monotonic() - before > 15
            assert len(requests) == 2 and len(jobs()) == 2 and job("web")["status"] == "fetching"
            assert job("local")["status"] == "queued"
            feedback("等待 PKM")
        feedback("无原文链接，已收录归档正文", 110000)
        expect(loc("#toast")).to_contain_text("Centering a block")
        checks.append("15s+ real lock, one in-flight job for 13 requests, refresh, navigation, queue and titled result")
        web = job("web")
        assert web["status"] == "saved" and web["provider"] == "web" and web["fetched"] and not web["duplicate"]
        assert web["images"] and not web["missing_images"]
        local = job("local")
        assert local["status"] == "saved" and local["provider"] == "markdown"
        loc("#capture-history").click()
        loc("#capture-list").get_by_role("button", name="Centering a block").click()
        feedback("已收录到 PKM")
        page.screenshot(path=str(output / "web-saved.png"))
        submit()
        feedback("PKM 已有这篇原文")
        cached = job("web")
        assert cached["duplicate"] and not cached["fetched"]
        assert all(cached[k] == web[k] for k in ("id", "version"))
        checks.append("W3C original + local image from RSS summary, cache hit with the same id and version")

        visit("fallback")
        submit()
        if not app.extensions["pkm_jobs"].cli.allow_fallback:
            feedback("请核对 PKM CLI")
            expect(loc("#capture-archive")).to_be_hidden()
            assert job("fallback")["error"] == "fallback_disabled"
            assert len(requests) == 4 and not page.evaluate("window.unexpected")
            checks.append("unverified CLI: no automatic fallback or manual override")
            if verify_absence:
                desktop_absent()
            return [web, local]
        feedback("原站获取失败，已收录归档正文")
        fallback = job("fallback")
        assert fallback["provider"] == "markdown" and fallback["mode"] == "fallback"
        page.screenshot(path=str(output / "archive-saved.png"))
        visit("summary")
        submit()
        feedback("原站获取失败，归档仅有摘要")
        expect(loc("#capture-archive")).to_be_hidden()
        assert job("summary")["status"] == "failed"
        visit("short")
        submit()
        feedback("无法确认归档正文是否完整")
        assert job("short")["status"] == "review"
        page.set_viewport_size({"width": 390, "height": 844})
        page.screenshot(path=str(output / "archive-review.png"))
        for width in (320, 365, 366, 375, 390, 451, 480, 501, 590, 760, 761, 820, 901, 1024, 1101, 1366):
            page.set_viewport_size({"width": width, "height": 800})
            assert page.evaluate("""() => ['.app-header', '.reader-toolbar', '#capture-feedback'].every(s => {
              const el = document.querySelector(s);
              return el.scrollWidth <= el.clientWidth + 1 && el.getBoundingClientRect().right <= innerWidth + 1;
            })"""), width
        page.set_viewport_size({"width": 390, "height": 844})
        submit(manual=True)
        feedback("标题已标注完整性未确认")
        short = job("short")
        assert short["status"] == "saved" and short["mode"] == "manual"
        loc("#theme").click()
        loc("#capture-history").click()
        page.screenshot(path=str(output / "history-mobile.png"))
        page.keyboard.press("Escape")
        loc("#theme").click()
        page.set_viewport_size({"width": 1440, "height": 900})
        assert not page.evaluate("window.unexpected")
        assert len(requests) == 7 and not any("translate" in r.url for r in requests)
        checks.append("actual capture_failed, complete Markdown fallback, summary refusal, manual review, 16 widths")
        if verify_absence:
            desktop_absent()
            checks.append("PKM.app absent before and after all initial CLI captures")
    app, server = start(port)
    with running(server) as base:
        page.reload()
        expect(loc("#capture-more")).to_be_visible()
        assert not jobs()
        visit("web")
        submit()
        feedback("PKM 已有这篇原文")
        assert job("web")["version"] == web["version"] and not job("web")["fetched"]
        checks.append("reader restart on same port, no automatic replay, deliberate duplicate reuses original")
        page.route(base + PREFIX + "/capture", lambda route: route.abort(), times=1)
        loc("#capture").click()
        feedback("收录结果未确认")
        page.reload()
        feedback("收录结果未确认")
        expect(loc("#capture")).to_be_enabled()
        assert job("web")["version"] == web["version"]
        checks.append("a lost POST cannot reuse the previous successful receipt")
    return [web, local, fallback, short]


def desktop_readback(context, engine, root, output, checks, rows):
    # Only after the capture run, start an isolated engine on our own loopback port.
    sys.path.insert(0, str(engine))
    try:
        from pkm_app.gateway import Gateway
        from pkm_app.state import State
        from pkm_app.vault import Vault
        from pkm_app.web import make_server as desktop_server
    finally:
        sys.path.pop(0)

    workspace = root / "notes"
    state = State(root / "state", workspace)
    vault = Vault(root / "vault", state)
    server = desktop_server(workspace, Gateway(""), 0, state=state, vault=vault, nnw_directory=root / "receiver")
    with running(server) as base:
        page = context.new_page()
        page.set_default_timeout(10000)
        api = page.request

        def get(path, **params):
            response = api.get(base + path, params=params)
            assert response.ok, (response.status, path)
            return response.json()

        catalog = get("/api/articles")
        assert not catalog["tasks"] and not catalog["receiver"]["enabled"]
        assert len(catalog["items"]) == len(rows)
        metrics = {}
        for entry in rows:
            key = entry["article_id"]
            item, revision = entry["id"], entry["version"]
            data = get("/api/articles", id=item, version=revision)
            current, = data["versions"]
            assert data["preferred"] == current["version"] == revision
            md = data["markdown"]
            assert not data["translations"]
            assert sha256(md.encode()).hexdigest() == current["sha256"]
            if key == "web":
                assert len(md.encode()) > 2000 and SUMMARY not in md and "assets/" in md
                assert current["original_url"] == PUBLIC
                for name in current["images"]:
                    image = api.get(base + "/api/articles/image", params={"id": item, "version": revision, "name": name})
                    assert image.ok and name in md and sha256(image.body()).hexdigest() in name
                page.goto(f"{base}/#/library/articles/{item}/{revision}")
                body = page.locator("#article-body")
                expect(body).to_contain_text("centering", ignore_case=True)
                picture = body.locator("img").first
                picture.scroll_into_view_if_needed()
                expect(picture).to_have_attribute("src", re.compile(r"^/api/articles/image\?"))
                page.wait_for_function("() => [...document.querySelectorAll('#article-body img')].every(i => i.complete && i.naturalWidth > 0)")
                page.screenshot(path=str(output / "pkm-local-image.png"))
                expect(page.locator("#ar-translate")).to_have_attribute("href", f"#/translations/new/{item}/{revision}")
                page.locator("#article-detail").get_by_role("button", name="Markdown", exact=True).click()
                expect(page.locator(".ar-source")).to_contain_text("assets/")
                page.screenshot(path=str(output / "pkm-markdown.png"))
                metrics = {"markdown_bytes": len(md.encode()), "local_images": len(current["images"]),
                           "missing_images": current["missing_images"]}
            if key in ("fallback", "local"):
                assert md == FULL and current["original_url"] == (DEAD + "flood" if key == "fallback" else None)
            if key == "short":
                assert "完整性未确认" in current["title"] and current["original_url"] == DEAD + "short"
        assert get("/api/jobs")["total"] == 0
        set_local = api.post(base + "/api/preferences", data={"privacy_tier": "local"}, headers={"Origin": base})
        assert set_local.ok
        page.close()
    checks.append(f"isolated engine: {len(rows)} originals, 1 version each, Markdown digest, offline image bytes/rendering, zero jobs")
    return metrics


def error_checks(page, root, archive, output, checks):
    cli = ArticleCLI(Path(os.environ["NNW_PKM_CLI"]), root / "vault", root / "state", 1)
    app = create_app(archive, pkm_cli=cli)
    with running(make_server("127.0.0.1", 0, app, threaded=True, request_handler=QuietHandler)) as base:
        page.goto(base + "/#article=privacy")
        page.locator("#capture").click()
        expect(page.locator("#capture-message")).to_contain_text("仅本机")
        expect(page.locator("#capture-archive")).to_be_hidden()
        page.screenshot(path=str(output / "privacy.png"))
        with hold(cli.vault):
            page.goto(base + "/#article=timeout")
            expect(page.locator(".item.active")).to_have_attribute("data-article-id", "timeout")
            page.locator("#capture").click()
            expect(page.locator("#capture-message")).to_contain_text("收录结果未确认（等待超时）")
            expect(page.locator("#capture-archive")).to_be_hidden()
        page.goto(base + "/#article=web")
        expect(page.locator(".item.active")).to_have_attribute("data-article-id", "web")
        page.locator("#capture").click()
        expect(page.locator("#capture-message")).to_contain_text("PKM 已有这篇原文")
        jobs = page.request.get(base + PREFIX + "/captures").json()["jobs"]
        assert [item.get("error") for item in jobs] == [None, "timeout", "privacy_blocked"]
        assert jobs[0]["duplicate"] and not jobs[0]["fetched"]
        checks.append("real local-only privacy refusal, CLI lock timeout, valid cached reuse without network")


def failure_checks(context, root, archive, output, checks):
    """Simulate broken executables without network or a writable PKM instance."""
    page = context.new_page()
    loc = page.locator
    stub = root / "invalid-cli"
    stub.write_text(f"#!{sys.executable}\n" + """
import json, sys, time
from pathlib import Path
folder = Path(__file__).parent
body = json.load(sys.stdin.buffer)
with (folder / "attempts").open("a") as log:
    print(body["type"], file=log)
request_id = body["request_id"]
result = {"contract":"pkm.article.receipt.v1", "request_id":request_id, "status":"error",
          "error":"unused", "code":"capture_failed", "retryable":True}
url = body.get("url", "")
code = 1
if url.endswith("flood"):
    result["request_id"] = "other"
elif url.endswith("private"):
    code = 2
    result.update(code="unsupported_contract", retryable=False)
elif url.endswith("short"):
    code = 0
elif url.endswith("timeout"):
    deadline = time.monotonic() + 10
    while not (folder / "release").exists() and time.monotonic() < deadline:
        time.sleep(.05)
    result["code"] = "interrupted"
print(json.dumps(result))
sys.exit(code)
""")
    stub.chmod(0o700)

    def reader(binary, port=0):
        cli = ArticleCLI(binary, root / "vault", root / "state", allow_fallback=True)
        app = create_app(archive, pkm_transport="cli", pkm_cli=cli)
        return make_server("127.0.0.1", port, app, threaded=True, request_handler=QuietHandler)

    def capture(key, text):
        page.goto(base + "/#article=" + key)
        expect(loc(".item.active")).to_have_attribute("data-article-id", key)
        expect(loc("#capture-more")).to_be_visible()
        loc("#capture").click()
        expect(loc("#capture-message")).to_contain_text(text)
        expect(loc("#capture-archive")).to_be_hidden()

    with running(reader(root / "missing")) as base:
        capture("fallback", "找不到可执行的 PKM CLI")
        loc("#capture-dismiss").click()
        expect(loc("#capture-feedback")).to_be_hidden()
        capture("short", "找不到可执行的 PKM CLI")
        loc("#capture-more").click()
        expect(loc("#save-note")).to_be_visible()
        expect(loc("#copy-bookmark")).to_be_visible()
        page.keyboard.press("Escape")
        checks.append("missing CLI reported; dismiss and manual tools remain usable")

    server = reader(stub)
    port = server.server_port
    audit = root / "attempts"
    with running(server) as base:
        capture("fallback", "收录结果未确认")
        page.once("dialog", lambda prompt: prompt.dismiss())
        loc("#capture").click()
        capture("short", "收录结果未确认")
        capture("privacy", "0.1.1")
        assert audit.read_text().splitlines() == ["url"] * 3
        checks.append("mismatched request ID, inconsistent exit code, unsupported contract, deliberate retry cancelled")
        capture("timeout", "正在获取原站正文")
        expect(loc("#capture")).to_be_disabled()
    # The old CLI cannot write anything. The new service has no record of that in-flight operation.
    (root / "release").touch()
    with running(reader(stub, port)) as base:
        for _ in range(2):
            page.reload()
            expect(loc("#capture-message")).to_contain_text("收录结果未确认（服务重启")
            expect(loc("#capture-archive")).to_be_hidden()
        page.screenshot(path=str(output / "restart-unconfirmed.png"))
        assert not page.request.get(base + PREFIX + "/captures").json()["jobs"]
        assert audit.read_text().splitlines() == ["url"] * 4
        checks.append("restarting the reader mid-request and repeated reload keep uncertainty without replay")
    page.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output-dir", type=Path, required=True)
    parser.add_argument("--public-article", action="store_true", help="Allow PKM to fetch the W3C sample.")
    parser.add_argument("--require-app-closed", action="store_true")
    parser.add_argument("--cli", type=Path, help="Absolute executable for opt-in CLI checks.")
    parser.add_argument("--verified-fallback", action="store_true",
                        help="Use a verified --cli for .invalid fallback and Markdown in a temporary Vault.")
    parser.add_argument("--schema-dir", type=Path, help="Optional PKM v1 integration schemas. Requires jsonschema.")
    parser.add_argument("--pkm-root", type=Path, help="Read back public checks with a disposable engine instead of an app.")
    parser.add_argument("--app", type=Path, default=Path("/Applications/PKM.app"))
    parser.add_argument("--channel", default="chrome")
    args = parser.parse_args()
    if not __debug__:
        parser.error("Run without -O.")
    if args.verified_fallback and not args.cli:
        parser.error("--verified-fallback requires explicit --cli")
    if args.schema_dir and not (args.verified_fallback or args.public_article):
        parser.error("--schema-dir requires real CLI checks")
    if args.cli and not args.cli.is_absolute():
        parser.error("--cli must be absolute")
    if not args.cli:
        args.cli = Path.home() / ".local/bin/pkm"
    output = args.output_dir.resolve()
    output.mkdir(exist_ok=True, parents=True)
    metrics = {}
    if args.public_article and args.pkm_root:
        engine = args.pkm_root.resolve()
        metrics["engine"] = "explicit engine directory"
    elif args.public_article:
        info = plistlib.loads((args.app / "Contents/Info.plist").read_bytes())
        metrics["desktop_build"] = info["CFBundleVersion"]
        engine = (args.app / "Contents/Resources/engine").resolve()
    sys.dont_write_bytecode = True
    checks, errors = [], []
    with tempfile.TemporaryDirectory(prefix="nnw-cli-browser-") as tmp:
        root = Path(tmp).resolve()
        for name in ("notes", "home", "vault", "tmp"):
            (root / name).mkdir()
        settings = {"NNW_PKM_CLI": str(args.cli.absolute()), "NNW_PKM_TRANSPORT": "cli",
                    "NNW_PKM_ALLOW_FALLBACK": "1" if args.verified_fallback else "0",
                    "NNW_PKM_VAULT": str(root / "vault"), "NNW_PKM_STATE_DIR": str(root / "state"),
                    "NNW_PKM_TIMEOUT": "90", "HOME": str(root / "home"), "TMPDIR": str(root / "tmp"),
                    "PKM_VAULT": str(root / "vault"), "PKM_STATE_DIR": str(root / "state"),
                    "PATH": os.environ["PATH"], "LANG": "en_US.UTF-8", "PYTHONDONTWRITEBYTECODE": "1"}
        with patch.dict(os.environ, settings, clear=True), sync_playwright() as playwright:
            archive = fixture(root)
            before = sha256(archive.read_bytes()).digest()
            browser = playwright.chromium.launch(headless=True, channel=args.channel or None, chromium_sandbox=True)
            context = browser.new_context(viewport={"width": 1440, "height": 900})
            context.on("weberror", lambda err: errors.append(str(err.error)))
            context.route("**/*", lambda route: route.continue_() if urlparse(route.request.url).hostname == "127.0.0.1"
                          else route.abort())
            page = context.new_page()
            page.on("download", lambda _: errors.append("Unexpected download"))
            try:
                with validate_contract(args.schema_dir, args.cli, metrics):
                    if args.public_article:
                        rows = accept(page, root, archive, output, checks, args.require_app_closed)
                        metrics.update(desktop_readback(context, engine, root, output, checks, rows))
                        error_checks(page, root, archive, output, checks)
                    scenario = root / "quality"
                    scenario.mkdir()
                    metrics["quality"] = quality_checks(context, scenario, fixture(scenario), output, checks,
                                                        running, hold, args.cli if args.verified_fallback else None)
                failure_checks(context, root, archive, output, checks)
                assert not errors, errors
                assert sha256(archive.read_bytes()).digest() == before
                checks.append("unchanged disposable archive and no uncaught browser errors")
            except Exception:
                for index, tab in enumerate(context.pages):
                    tab.screenshot(path=str(output / f"failure-{index}.png"))
                raise
            finally:
                browser.close()
    results = dict(status="PASS", checks=checks, **metrics)
    (output / "results.json").write_text(json.dumps(results, ensure_ascii=False, indent=2) + "\n")
    print(json.dumps(results, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
