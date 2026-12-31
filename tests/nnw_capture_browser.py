"""One-click acceptance against a disposable receiver and a real, isolated PKM engine."""

from __future__ import annotations

import json
import socketserver
import threading
from http.client import HTTPConnection

from playwright.sync_api import expect

from nnw_archive.pkm_contract import CAPTURE, RECEIPT
from nnw_archive.pkm_receiver import MAX_REQUEST


class TestReceiver(socketserver.StreamRequestHandler):
    """Test bridge only. Map short articles to bookmarks and long ones to notes in a temporary Vault."""

    def handle(self):
        data = json.loads(self.rfile.readline(MAX_REQUEST + 1))
        assert data["contract"] == CAPTURE and data["intent"] == "collect"
        article = data["article"]
        self.server.inputs.append(article)
        receipt = {"contract": RECEIPT, "request_id": data["request_id"]}
        if self.server.mode == "refuse":
            receipt.update(status="rejected", code="vault_unavailable")
        else:
            receipt.update(self.save(article))
        if self.server.mode == "wait":
            self.server.waiting.set()
            self.server.resume.wait(5)
        if self.server.mode != "lose":
            self.wfile.write(json.dumps(receipt).encode() + b"\n")

    def save(self, article):
        key = article["source_key"]
        if existing := self.server.saved.get(key):
            if existing["revision"] != article["revision"]:
                return {"status": "rejected", "code": "conflict"}
            return {**existing["receipt"], "status": "duplicate"}
        text = f"[打开本地归档]({article['archive_url']})\n\n{article['content']['markdown']}"
        if url := article["original_url"]:
            text = f"[阅读原文]({url}) · " + text
        for item in article["attachments"]:
            text += f"\n\n[文章附件]({item['url']})"
        spec = {"title": article["title"][:120], "text": text, "tags": ["NetNewsWire"]}
        if len(text) <= 12000:
            spec.update(kind="bookmark", source_url=url or article["archive_url"], source_title=article["title"][:160])
        else:
            spec.update(kind="note", source_title=article["title"][:160])
        # The fixture created this loopback server. No origin, path or port comes from the article.
        client = HTTPConnection("127.0.0.1", self.server.fixture_port, timeout=5)
        try:
            client.request("POST", "/api/items", json.dumps(spec, ensure_ascii=False).encode(),
                           {"Content-Type": "application/json"})
            response = client.getresponse()
            assert response.status == 200, response.status
            saved = json.loads(response.read())
        finally:
            client.close()
        receipt = {"status": "duplicate" if saved.get("duplicate") else "created",
                   "kind": saved["kind"], "item_id": saved["id"]}
        self.server.saved[key] = {"receipt": receipt, "revision": article["revision"]}
        return receipt


def check_direct(context, permalink, socket_path, port, vault, output, checks, errors, prepare_url, inspect_source):
    socket_path.parent.mkdir(mode=0o700)
    with socketserver.UnixStreamServer(str(socket_path), TestReceiver) as bridge:
        bridge.fixture_port, bridge.mode, bridge.saved, bridge.inputs = port, "accept", {}, []
        bridge.waiting, bridge.resume = threading.Event(), threading.Event()
        thread = threading.Thread(target=bridge.serve_forever, kwargs={"poll_interval": .05}, daemon=True)
        thread.start()
        page = context.new_page()
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.add_init_script("""
          window.manual = [];
          Object.defineProperty(navigator, 'clipboard', {value: {writeText: () => window.manual.push('clipboard')}});
          window.showSaveFilePicker = () => window.manual.push('picker');
        """)
        page.on("download", lambda _: errors.append("Unexpected download during direct capture"))
        loc = page.locator
        page.set_default_timeout(6000)
        url = permalink.partition("/#")[0]

        def open_story(story):
            page.goto(f"{url}/#article=story-{story}")
            expect(loc("#capture-more")).to_be_visible()
            expect(loc(".item.active")).to_have_attribute("data-article-id", f"story-{story}")
            expect(loc("#capture")).to_have_attribute("aria-label", "一键收录整篇到 PKM")
            expect(page.frame_locator("#article-frame").locator("h1")).to_be_visible()

        def click_collect(status):
            with page.expect_response(url + "/api/integrations/pkm/v1/capture") as hit:
                loc("#capture").click()
            assert set(hit.value.request.post_data_json) == {"article_id", "revision"}
            if status in {"created", "duplicate"}:
                assert hit.value.json()["status"] == status
                expect(loc("#pkm-dialog")).to_be_hidden()
                expect(loc("#toast")).to_contain_text("已收录到 PKM" if status == "created" else "未重复收录")
            else:
                assert hit.value.json()["error"] == status, (hit.value.status, hit.value.json(), status)
                expect(loc("#pkm-dialog")).to_be_visible()

        try:
            open_story("085")
            assert not bridge.inputs
            # The URL already exists because of the manual round trip.
            click_collect("duplicate")
            assert len(list((vault / "Bookmarks").glob("*.md"))) == 1
            assert "保存不是终点" in bridge.inputs[0]["content"]["markdown"]
            assert bridge.inputs[0]["attachments"][0]["url"] == "https://example.com/podcast/reading.mp3"
            open_story("080")
            click_collect("created")
            page.screenshot(path=str(output / "pkm-direct.png"))
            click_collect("duplicate")
            assert len(list((vault / "Bookmarks").glob("*.md"))) == 2
            item = bridge.inputs[-1]
            raw = page.request.get(url + "/api/integrations/pkm/v1/article?article_id=story-080").json()
            assert raw == item
            assert any(item["archive_url"] in p.read_text() for p in (vault / "Bookmarks").glob("*.md"))
            checks.append("one-click bookmark via an opt-in test receiver, URL deduplication, pull/push parity")
            # Exercise PKM's local input validation, never the model or the capture runner.
            _, parsed = prepare_url({"url": item["original_url"]})
            assert parsed["url"] == item["original_url"] and not parsed["use_profile"]
            info = inspect_source(f"# {item['title']}\n\n{item['content']['markdown']}")
            assert info["total"] > 0 and info["remote"] == 0
            checks.append("installed PKM URL and Markdown translation preflight only, without starting a task")

            open_story("082")
            click_collect("created")
            assert any("长文最后一段，完整收录" in p.read_text() for p in (vault / "Notes").glob("*.md"))
            click_collect("duplicate")
            assert len(list((vault / "Notes").glob("*.md"))) == 2
            open_story("081")
            bridge.mode = "refuse"
            click_collect("vault_unavailable")
            expect(loc("#capture-notice")).to_contain_text("笔记库")
            page.keyboard.press("Escape")
            bridge.mode = "lose"
            before = len(bridge.inputs)
            click_collect("unconfirmed")
            expect(loc("#capture-notice")).to_contain_text("没有收到入库确认")
            assert len(bridge.inputs) == before + 1 and bridge.inputs[-1]["original_url"] is None
            page.keyboard.press("Escape")
            bridge.mode = "accept"
            click_collect("duplicate")
            assert len(list((vault / "Bookmarks").glob("*.md"))) == 3
            assert not page.evaluate("window.manual")
            checks.append("full long note, no original URL, Vault refusal, lost receipt, deliberate retry and no manual APIs")

            open_story("080")
            bridge.mode = "wait"
            with page.expect_response(url + "/api/integrations/pkm/v1/capture") as pending:
                loc("#capture").click()
                assert bridge.waiting.wait(3)
                expect(loc("#capture")).to_be_disabled()
                loc("#next-article").click()
                expect(loc(".item.active")).to_have_attribute("data-article-id", "story-079")
                expect(loc("#capture")).to_be_visible()
                bridge.resume.set()
            assert pending.value.json()["status"] == "duplicate"
            expect(loc("#toast")).to_contain_text("Small tools")
            expect(loc("#capture")).to_be_enabled()
            expect(loc("#pkm-dialog")).to_be_hidden()
            bridge.mode = "accept"
            checks.append("in-flight capture locks repeated clicks and identifies the previous article after navigation")

            page.goto(url + "/#q=生长&article=story-085")
            expect(loc("#match-count")).to_have_text("66 处")
            loc("#match-next").press("Shift+n")
            expect(loc("#match-count")).to_have_text("66 / 66")
            for width in (320, 365, 366, 375, 390, 420, 451, 480, 501, 590, 760, 761, 820, 901, 950, 1024, 1101, 1366):
                page.set_viewport_size({"width": width, "height": 800})
                bounds = page.evaluate("""() => {
                  const t = document.querySelector('.reader-toolbar');
                  return [t.scrollWidth, t.clientWidth, t.parentElement.clientWidth,
                          document.querySelector('#capture-more').getBoundingClientRect().right];
                }""")
                assert bounds[0] <= bounds[1] + 1 and bounds[1] <= bounds[2] + 1 and bounds[3] <= width, (width, bounds)
            page.set_viewport_size({"width": 390, "height": 844})
            click_collect("duplicate")
            page.screenshot(path=str(output / "pkm-direct-mobile.png"))
            loc("#capture-more").click()
            expect(loc("#copy-bookmark")).to_be_visible()
            expect(loc("#save-note")).to_be_visible()
            expect(loc("#capture-notice")).to_be_hidden()
            checks.append("direct and manual actions coexist, including 18 toolbar widths and mobile")
        finally:
            bridge.resume.set()
            page.close()
            bridge.shutdown()
            thread.join(timeout=5)
