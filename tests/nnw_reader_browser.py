"""Reader navigation and PKM handoff tests. All files and services are disposable."""

from __future__ import annotations

import re
import sys
import tempfile
import threading
from pathlib import Path

from playwright.sync_api import expect


def check_reader_flows(context, base_url, output, checks, errors, pkm_root, receiver_path):
    page = context.new_page()
    page.set_default_timeout(6000)
    page.on("pageerror", lambda error: errors.append(str(error)))
    # Use real FileSystemWritableFileStream objects in the temporary browser profile.
    # No native file dialog, system clipboard, or previously granted directory is used.
    page.add_init_script("""
      Object.defineProperty(navigator, 'clipboard', {configurable: true, value: {
        writeText: async text => { window.copied = text; },
      }});
      window.showSaveFilePicker = async ({suggestedName}) => {
        const directory = await navigator.storage.getDirectory();
        const handle = await directory.getFileHandle(suggestedName, {create: true});
        window.testFile = handle;
        return handle;
      };
    """)
    page.goto(base_url)
    loc = page.locator
    body = page.frame_locator("#article-frame")
    expect(loc("#highlights .highlight")).to_have_count(4)
    loc("#highlights .highlight").nth(1).click()
    expect(loc("#starred")).to_have_attribute("aria-pressed", "true")
    expect(loc("#article-index")).to_have_text("2 / 17")
    expect(loc(".item.active")).to_have_attribute("data-article-id", "story-080")
    page.keyboard.press("j")
    expect(loc("#article-index")).to_have_text("3 / 17")
    body.locator(".article-title").press("k")
    expect(loc("#article-index")).to_have_text("2 / 17")
    page.reload()
    expect(loc("#article-index")).to_have_text("2 / 17")
    expect(loc(".item.active")).to_have_attribute("data-article-id", "story-080")
    body.locator("h1").press("/")
    expect(loc("#q")).to_be_focused()
    loc("#reset").click()
    expect(loc(".item")).to_have_count(50)
    loc("#retained").click()
    expect(loc("#result-count")).to_have_text("2 篇文章")
    loc("#unread").click()
    expect(loc(".item")).to_have_count(1)
    expect(loc(".item")).to_have_attribute("data-article-id", "story-082")
    loc("#reset").click()
    expect(loc(".item")).to_have_count(50)
    checks.append("starred overview, combined retained filter, iframe shortcuts and refresh with selection")

    loc("#q").fill("寻找")
    loc("#q").press("Enter")
    expect(loc(".item .item-excerpt mark").first).to_have_text("寻找")
    loc(".item").first.click()
    expect(loc("#match-count")).to_have_text("1 处")
    loc("#match-next").click()
    expect(loc("#match-count")).to_have_text("1 / 1")
    page.screenshot(path=str(output / "search.png"))
    for width in [320, 366, 390, 451, 761, 901, 1101]:
        page.set_viewport_size({"width": width, "height": 760})
        assert page.evaluate("""() => ['.reader-toolbar', '.app-header', 'html'].every(s => {
          const e = document.querySelector(s);
          return e.scrollWidth <= e.clientWidth + 1 && e.getBoundingClientRect().right <= innerWidth + 1;
        })"""), width
    page.set_viewport_size({"width": 1440, "height": 900})
    loc("#q").fill("生长")
    loc("#q").press("Enter")
    expect(loc(".item .item-excerpt mark").first).to_have_text("生长")
    loc(".item").first.click()
    expect(loc("#match-count")).to_have_text("66 处")
    body.locator("h1").press("Shift+n")
    expect(loc("#match-count")).to_have_text("66 / 66")
    page.keyboard.press("n")
    expect(loc("#match-count")).to_have_text("1 / 66")
    loc("#match-next").press("Shift+n")
    expect(loc("#match-count")).to_have_text("66 / 66")
    loc("#match-next").click()
    expect(loc("#match-count")).to_have_text("1 / 66")
    loc("#q").fill("寻找")
    loc("#q").press("Enter")
    loc("#filter-toggle").click()
    loc("#title-only").check()
    expect(loc(".item")).to_have_count(0)
    expect(page.get_by_text("这里还没有文章")).to_be_visible()
    loc("#q").fill("长期阅读")
    loc("#q").press("Enter")
    expect(loc(".item-title mark").first).to_have_text("长期阅读")
    loc("#date-from").fill("2026-01-02")
    loc("#date-to").fill("2026-01-01")
    expect(loc("#date-hint")).to_contain_text("开始日期不能晚于结束日期")
    loc("#date-to").fill("2026-01-02")
    expect(loc(".item")).to_have_count(1)
    loc("#filter-toggle").click()
    expect(loc("#chips button")).to_have_count(3)
    loc("#chips button").first.click()
    expect(loc("#chips button")).to_have_count(2)
    loc("#reset").click()
    expect(loc(".item")).to_have_count(50)
    loc("#order").select_option("oldest")
    expect(loc(".item").first).to_have_attribute("data-article-id", "article-1")
    loc("#density").click()
    expect(loc(".item-excerpt").first).to_be_hidden()
    loc("#page-size").select_option("25")
    expect(loc(".item")).to_have_count(25)
    loc("#page-number").fill("9000")
    loc("#page-number").press("Enter")
    expect(loc("#page-number")).to_have_value("4")
    expect(loc(".item")).to_have_count(11)
    page.reload()
    expect(loc(".item")).to_have_count(11)
    expect(loc(".item-excerpt").first).to_be_hidden()
    expect(loc("#order")).to_have_value("oldest")
    expect(loc("#page-size")).to_have_value("25")
    loc("#density").click()
    loc("#page-size").select_option("50")
    expect(loc(".item")).to_have_count(50)
    loc("#order").select_option("newest")
    expect(loc(".item").first).to_have_attribute("data-article-id", "story-085")
    checks.append("CJK search highlights, title scope, date validation, removable filters, sort, density and direct page jump")

    loc(".item").last.click()
    expect(loc("#article-index")).to_have_text("50 / 86")
    loc("#next-article").click()
    expect(loc("#article-index")).to_have_text("51 / 86")
    expect(loc("#page-number")).to_have_value("2")
    expect(loc(".item.active")).to_have_attribute("data-article-id", "story-035")
    loc("#previous-article").click()
    expect(loc("#article-index")).to_have_text("50 / 86")
    expect(loc(".item.active")).to_be_in_viewport()
    loc(".item").first.click()
    expect(loc("#article-index")).to_have_text("1 / 86")
    expect(loc("#previous-article")).to_be_disabled()
    expect(body.locator(".attachments a")).to_have_count(1)
    expect(body.locator(".attachments a")).to_have_attribute("href", "https://example.com/podcast/reading.mp3")
    expect(body.locator(".attachments")).to_contain_text("1.5 MB")
    body.locator("blockquote").evaluate("e => window.scrollTo(0, 420)")
    page.wait_for_function("parseFloat(document.querySelector('#progress').style.transform.slice(7)) > 0.01")
    loc("#permalink").click()
    expect(loc("#toast")).to_contain_text("已复制")
    permalink = page.evaluate("window.copied")
    assert permalink == base_url + "/#article=story-085", permalink
    checks.append("cross-page reading in both directions, progress, safe attachment links and stable permalink")

    body.locator("blockquote p").evaluate("p => getSelection().selectAllChildren(p)")
    loc("#capture").click()
    expect(loc("#pkm-dialog")).to_be_visible()
    expect(loc("#capture-notice")).to_contain_text("尚未连接")
    expect(loc("#bookmark-info")).to_contain_text("选中的文字")
    expect(loc("#bookmark-preview")).to_contain_text("保存不是终点")
    loc("#copy-bookmark").click()
    expect(loc("#capture-status")).to_contain_text("已复制")
    bookmark = page.evaluate("window.copied")
    assert bookmark.startswith("https://example.com/posts/85 为长期阅读"), bookmark[:140]
    assert "保存不是终点" in bookmark and "让阅读回到内容本身" not in bookmark and permalink in bookmark
    page.screenshot(path=str(output / "pkm-selected.png"))
    loc("#save-note").click()
    expect(loc("#capture-status")).to_contain_text("已保存")
    note = page.evaluate("async () => (await window.testFile.getFile()).text()")
    assert re.search(r"^id: [0-7][A-Z0-9]{25}$", note, re.MULTILINE) and "type: note" in note
    assert "让阅读回到内容本身" in note and "保存不是终点" in note and "安全正文" in note
    assert "https://example.com/notes" in note and "https://example.com/podcast/reading.mp3" in note
    assert "阅读记录" in note and "| 习惯 | 价值 |" in note
    assert 'archive.search(query="ideas", page=1)\n\n\n# End of example' in note
    assert all(value not in note for value in ["javascript:", "onClick=", "alert(1)", "top.__feedScriptRan", "hidden:password", "<iframe", "<script"])
    loc("#save-note").click()
    expect(loc("#capture-status")).to_contain_text("未覆盖")
    assert page.evaluate("async () => (await window.testFile.getFile()).text()") == note
    page.evaluate("""() => {
        const save = window.showSaveFilePicker;
        window.showSaveFilePicker = () => save({suggestedName: 'second-copy.md'});
    }""")
    loc("#save-note").click()
    expect(loc("#capture-status")).to_contain_text("已保存 second-copy.md")
    second_note = page.evaluate("async () => (await window.testFile.getFile()).text()")
    assert second_note.splitlines()[1] != note.splitlines()[1]
    assert second_note.splitlines()[4:] == note.splitlines()[4:]
    page.keyboard.press("Escape")
    expect(loc("#pkm-dialog")).to_be_hidden()
    checks.append("PKM selection capture, full note in the browser filesystem and existing-file protection")

    loc('.item[data-article-id="story-082"]').click()
    expect(loc("#article-index")).to_have_text("4 / 86")
    loc("#capture").click()
    expect(loc("#pkm-dialog")).to_be_visible()
    expect(loc("#bookmark-info")).to_contain_text("超过收藏上限")
    assert len(loc("#bookmark-text").input_value().split("\n", 1)[1]) <= 12000
    page.evaluate("window.showSaveFilePicker = undefined")
    with page.expect_download() as downloaded:
        loc("#save-note").click()
    long_note = downloaded.value.path().read_text(encoding="utf-8")
    assert "长文最后一段，完整收录" in long_note and len(long_note) > 12000
    page.keyboard.press("Escape")
    loc('.item[data-article-id="story-081"]').click()
    expect(loc("#article-index")).to_have_text("5 / 86")
    expect(loc("#original")).to_be_hidden()
    loc("#capture").click()
    expect(loc("#pkm-dialog")).to_be_visible()
    assert loc("#bookmark-text").input_value().startswith(base_url + "/#article=story-081 ")
    expect(loc("#save-note")).to_have_text("下载 Markdown")
    page.evaluate("Object.defineProperty(navigator, 'clipboard', {value: undefined})")
    loc("#copy-bookmark").click()
    expect(loc("#capture-status")).to_contain_text("手动复制")
    expect(loc("#bookmark-text")).to_be_focused()
    page.keyboard.press("Escape")
    loc("#permalink").click()
    expect(loc("#link-text")).to_be_focused()
    page.keyboard.press("Escape")
    checks.append("long-note download, local-only article, malformed attachments and manual clipboard fallback")

    page.goto(base_url + "/#article=story-002")
    expect(loc(".item.active")).to_have_attribute("data-article-id", "story-002")
    expect(loc(".item.active")).to_be_in_viewport()
    expect(loc("#page-number")).to_have_value("2")
    expect(loc("#article-index")).to_have_text("84 / 86")
    page.goto(permalink)
    expect(loc("#original")).to_have_attribute("href", "https://example.com/posts/85")
    page.set_viewport_size({"width": 320, "height": 568})
    for width in [320, 366, 390, 451, 761, 901, 1101, 1440]:
        page.set_viewport_size({"width": width, "height": 720 if width > 390 else 568})
        assert page.evaluate("""() => ['.reader-toolbar', '.app-header', 'html'].every(s => {
          const e = document.querySelector(s);
          return e.scrollWidth <= e.clientWidth + 1 && e.getBoundingClientRect().right <= innerWidth + 1;
        })"""), width
    page.set_viewport_size({"width": 390, "height": 844})
    loc("#capture").click()
    expect(loc("#pkm-dialog")).to_be_visible()
    page.screenshot(path=str(output / "mobile-pkm.png"))
    page.keyboard.press("Escape")
    body.locator("h1").press("Escape")
    expect(loc(".library")).to_be_visible()
    loc(".item").nth(1).click()
    expect(loc("#article-index")).to_have_text("2 / 86")
    page.go_back()
    expect(loc(".library")).to_be_visible()
    page.go_forward()
    expect(loc("#article-index")).to_have_text("2 / 86")
    page.close()
    checks.append("deep link, toolbar fit from 320px to desktop, in-frame Escape and browser back/forward")

    if pkm_root:
        check_pkm(context, pkm_root, output, bookmark, note, permalink, errors, receiver_path, checks)
        checks.append("real PKM Today record, duplicate bookmark, Markdown note and archive backlink in a disposable Vault")


def check_pkm(context, pkm_root, output, bookmark, note, permalink, errors, receiver_path, checks):
    """Only a caller-specified engine is loaded. The user's running app is never contacted."""
    previous = sys.dont_write_bytecode
    sys.dont_write_bytecode = True
    sys.path.insert(0, str(pkm_root.resolve()))
    try:
        from pkm_app.gateway import Gateway
        from pkm_app.state import State
        from pkm_app.translation_assets import inspect_source
        from pkm_app.translation_url import request as prepare_url
        from pkm_app.vault import Vault
        from pkm_app.web import make_server

        from tests.nnw_capture_browser import check_direct
    finally:
        sys.path.pop(0)
        sys.dont_write_bytecode = previous
    with tempfile.TemporaryDirectory(prefix="nnw-pkm-") as temp:
        root = Path(temp).resolve()
        workspace, vault = root / "sample", root / "vault"
        workspace.mkdir()
        (vault / "Notes").mkdir(parents=True)
        (vault / "Notes" / "example.md").write_text(note, encoding="utf-8")
        state = State(root / "state", workspace)
        with make_server(workspace, Gateway(""), 0, state=state, vault=Vault(vault, state)) as server:
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            page = context.new_page()
            page.on("pageerror", lambda error: errors.append(str(error)))
            page.set_default_timeout(8000)
            url = f"http://127.0.0.1:{server.server_port}"
            try:
                page.goto(url + "/#/today")
                for duplicate in (False, True):
                    page.locator("#capture-input").fill(bookmark)
                    expect(page.locator("#capture-kind [aria-pressed=true]")).to_have_text("收藏")
                    with page.expect_response(url + "/api/items") as response:
                        page.locator("#capture-input").press("Enter")
                    data = response.value.json()
                    assert data["kind"] == "bookmark" and bool(data.get("duplicate")) == duplicate
                    expect(page.locator("#capture-input")).to_have_value("")
                assert len(list((vault / "Bookmarks").glob("*.md"))) == 1
                page.goto(url + "/#/library/bookmarks")
                page.locator("#article-list a").click()
                expect(page.locator("#bookmark-detail h2")).to_contain_text("为长期阅读")
                expect(page.locator("#bookmark-detail .md-prose")).to_contain_text("保存不是终点")
                expect(page.locator("#bookmark-detail a.primary")).to_have_attribute("href", "https://example.com/posts/85")
                page.screenshot(path=str(output / "pkm-bookmark.png"))
                page.goto(url + "/#/library/notes")
                expect(page.locator("#markdown-view")).to_contain_text("让阅读回到内容本身")
                expect(page.locator("#markdown-view td").first).to_contain_text("持续阅读")
                link = page.locator("#markdown-view").get_by_role("link", name="打开本地归档")
                expect(link).to_have_attribute("href", permalink)
                page.screenshot(path=str(output / "pkm-note.png"))
                with page.expect_popup() as returning:
                    link.click()
                archived = returning.value
                expect(archived.locator("#original")).to_have_attribute("href", "https://example.com/posts/85")
                archived.close()
                check_direct(context, permalink, receiver_path, server.server_port, vault, output, checks, errors,
                             prepare_url, inspect_source)
            finally:
                page.close()
                server.shutdown()
                thread.join(timeout=5)
