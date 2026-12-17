"""Optional browser regression. Requires an existing Playwright and Chromium installation.

Run from the repository with python3 -B tests/browser_offline.py [path-to-Chromium].
The browser is offline. Requests are fulfilled through a temporary loopback test server.
"""
import json
import sys
import unittest
from http.client import HTTPConnection
from pathlib import Path

from playwright.sync_api import expect, sync_playwright

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import test_retrieval as fixtures
import hardguards as hg


class BrowserWorkflow(unittest.TestCase):
    def test_manual_review_and_export(self):
        fixture = fixtures.RetrievalTest()
        self.addCleanup(fixture.doCleanups)
        fixture.setUp()
        address = fixture.http.server_address
        origin = "http://%s:%s" % address
        errors = []
        hg.fetch_pubmed_safe.return_value = hg.parse_pubmed(
            "<PubmedArticle><PMID>00000001</PMID><ArticleTitle>A &amp; B</ArticleTitle>"
            "<AbstractText>&lt;img src=x&gt; a &amp;lt; b &lt;/textarea&gt;&lt;svg onload=window.bad=1&gt;"
            "</AbstractText></PubmedArticle>", "sample")

        def route(request_route):
            req = request_route.request
            if not req.url.startswith(origin + "/"):
                errors.append("Unexpected URL: " + req.url)
                request_route.abort()
                return
            conn = HTTPConnection(*address, timeout=4)
            try:
                conn.request(req.method, req.url[len(origin):], req.post_data_buffer)
                res = conn.getresponse()
                request_route.fulfill(status=res.status, headers=dict(res.getheaders()), body=res.read())
            finally:
                conn.close()

        with sync_playwright() as pw:
            browser = pw.chromium.launch(executable_path=CHROMIUM, headless=True,
                                         args=["--disable-background-networking", "--disable-sync"])
            ctx = browser.new_context(offline=True, service_workers="block")
            ctx.route("**/*", route)
            page = ctx.new_page()
            page.on("pageerror", lambda e: errors.append(str(e)))
            page.set_default_timeout(4000)
            page.goto(origin)
            loc = page.locator

            def button(name):
                return page.get_by_role("button", name=name, exact=True)

            def tab(name):
                loc(f'[data-tab="{name}"]').press("Enter")
                expect(loc("#tab-" + name)).to_be_visible()

            expect(loc("#m-rules")).to_contain_text("v")
            tab("export")
            expect(loc("#download-ntp")).to_be_disabled()
            expect(loc("#export-checklist")).to_contain_text("暂无可导出")
            fixture.api("export/ntp", status=409)
            tab("gaps")
            page.fill("#g-title", fixtures.TITLE)
            page.fill("#g-domain", "模拟分类")
            page.fill("#g-pubmed", fixtures.QUERY)
            button("+ 添加到缺陷队列").press("Enter")
            expect(loc("#gap-count-inline")).to_have_text("1")
            tab("retrieve")
            loc("#btn-retrieve-all").press("Enter")
            expect(loc(".ev-box")).to_contain_text("A & B")
            expect(loc(".ev-box")).to_contain_text("<img src=x> a < b")
            expect(loc(".ev-box img")).to_have_count(0)
            expect(loc(".ev-box svg")).to_have_count(0)
            self.assertEqual(page.evaluate("sourceLink({url:'javascript:alert(1)'})"), "")
            button("排除").press("Enter")
            expect(loc(".ev-box")).to_contain_text("已排除")
            button("＋ 添加人工材料").press("Enter")
            for field, value in [("title", "Sample"), ("url", "https://example.invalid/a"),
                                 ("section", "A"), ("version", "v1"),
                                 ("text", "Synthetic excerpt </textarea><img src=x onerror=window.bad=1>")]:
                control = loc("#manual-" + field)
                expect(control).to_be_focused()
                control.fill(value)
                control.press("Tab")
            expect(button("保存为待核对")).to_be_focused()
            page.keyboard.press("Enter")
            expect(loc(".ev-box").last).to_contain_text("待人工核对")
            expect(loc("#btn-synth-draft")).to_be_disabled()
            loc(".ev-box").last.get_by_text("确认相关并选用").press("Enter")
            expect(loc(".ev-box").last).to_contain_text("已选用")
            tab("synthesize")
            loc("#fmt-vignette").press("Space")
            loc("#fmt-reversal").press("Space")
            target = "https://engine.invalid:9443/mock/chat"
            expect(loc("#synth-engine-badge")).to_contain_text(target)
            expect(loc("#synth-engine-badge")).to_contain_text("mock-model")
            expect(loc("#synth-engine-badge")).not_to_contain_text("option=")
            confirmations = []

            def confirm(dialog):
                confirmations.append(dialog.message)
                if len(confirmations) == 1:
                    dialog.dismiss()
                else:
                    dialog.accept()

            page.on("dialog", confirm)
            loc("#btn-synth-llm").press("Enter")
            expect(loc("#synth-status")).to_contain_text("已取消")
            fixture.app.call_llm.assert_not_called()
            self.assertIn(target, confirmations[0])
            self.assertIn("mock-model", confirmations[0])
            self.assertIn("1 个单元", confirmations[0])
            self.assertNotIn("option=", confirmations[0])
            prompt = '{"prompts":[{"prompt":"Mock question?"}]}'
            for answers, reason in [([TimeoutError()], "超时"), ([ConnectionError()], "无法连接"),
                                    (["not JSON"], "不兼容"), ([prompt, " "], "空内容")]:
                fixture.app.call_llm.side_effect = answers
                with page.expect_response("**/api/synthesize") as attempt:
                    loc("#btn-synth-llm").press("Enter")
                self.assertIn(attempt.value.status, [502, 504])
                expect(loc("#synth-status")).to_contain_text(reason)
                expect(loc("#synth-status")).to_contain_text("本批未保存")
                expect(loc("#synth-status")).to_contain_text("离线生成草稿")
                expect(loc("#synth-count")).to_have_text("0")
                expect(loc("#btn-synth-draft")).to_be_enabled()
                expect(loc("#btn-synth-llm")).to_be_enabled()
            calls = fixture.app.call_llm.call_count
            loc("#btn-synth-draft").press("Enter")
            expect(loc("#synth-count")).to_have_text("1")
            expect(loc("#synth-status")).to_contain_text("未调用模型")
            expect(loc("#synth-status")).to_contain_text("步骤 4")
            expect(loc("#synth-preview-list")).to_contain_text("离线模板草稿")
            self.assertEqual(fixture.app.call_llm.call_count, calls)
            tab("audit")
            loc(".q-item").press("Enter")
            expect(loc("#review-inspector")).to_contain_text("模拟分类")
            expect(loc("#review-inspector")).to_contain_text("离线模板草稿")
            expect(loc(".pane-read")).to_contain_text("Synthetic excerpt")
            expect(loc("#review-inspector img")).to_have_count(0)
            self.assertTrue(page.evaluate("!window.bad"))
            self.assertIn("</textarea><img", loc("#ed-answer").input_value())
            button("运行规则检查").press("Enter")
            expect(loc("#toast")).to_contain_text("已检查 1 条样本")
            page.fill("#ed-answer", "Synthetic answer. " * 24)
            page.fill("#ed-think", "Sample. " * 12)
            button("确认已完成医学复核并放行").press("Enter")
            expect(loc("#m-approved")).to_have_text("1")
            tab("export")
            with page.expect_download() as saved:
                loc("#download-ntp").press("Enter")
            package = json.loads(saved.value.path().read_text())
            self.assertEqual(package["meta"]["n_total"], 1)
            self.assertEqual(package["ntp_items"][0]["evidence_sources"], ["Sample"])
            for width in (1440, 1280, 1024, 768, 630, 584, 390, 320):
                page.set_viewport_size({"width": width, "height": 860})
                for step in ("gaps", "retrieve", "synthesize", "audit", "export", "rules"):
                    tab(step)
                    issues = page.evaluate("""() => Array.from(document.querySelectorAll(
                        'html, header, main, .sidebar, .nav-item, .page.active, .page.active *'))
                        .filter(e => e.clientWidth && !e.matches('input, textarea, select')
                            && e.scrollWidth > e.clientWidth + 2).map(e => e.className || e.tagName)""")
                    self.assertEqual(issues, [], (width, step, issues))
                if width in (630, 584):
                    tab("export")
                    offsets = loc(".export-options .card").evaluate_all("""els => els.map(e =>
                        e.querySelector('.btn').getBoundingClientRect().top - e.getBoundingClientRect().top)""")
                    self.assertLessEqual(max(offsets) - min(offsets), 1)
            tab("retrieve")
            button("编辑摘录").press("Enter")
            page.fill("#manual-version", "v2")
            button("保存为待核对").press("Enter")
            expect(loc(".ev-box").last).to_contain_text("待人工核对")
            expect(loc("#m-approved")).to_have_text("0")
            loc(".ev-box").last.get_by_text("确认相关并选用").press("Enter")
            expect(loc(".ev-box").last).to_contain_text("已选用")
            tab("audit")
            expect(loc(".pane-read")).to_contain_text("v1")
            expect(button("确认已完成医学复核并放行")).to_have_count(0)
            tab("retrieve")
            loc(".ev-box").last.get_by_text("撤回至待核对").press("Enter")
            expect(loc(".ev-box").last).to_contain_text("待人工核对")
            tab("export")
            expect(loc("#download-ntp")).to_be_disabled()
            expect(loc("#export-checklist")).to_contain_text("来源已失效")
            fixture.api("export/ntp", status=409)
            tab("retrieve")
            loc(".ev-box").last.get_by_text("确认相关并选用").press("Enter")
            expect(loc(".ev-box").last).to_contain_text("已选用")
            tab("synthesize")
            fixture.app.call_llm.side_effect = [prompt, "Sample answer."]
            loc("#btn-synth-llm").press("Enter")
            expect(loc("#synth-status")).to_contain_text("模型生成 1 条")
            expect(loc("#synth-count")).to_have_text("2")
            expect(loc("#synth-preview-list")).to_contain_text("模型生成 · mock-model")
            expect(loc("#synth-preview-list")).to_contain_text("离线模板草稿")
            loc("#synth-preview-list button").first.press("Enter")
            expect(loc("#review-inspector")).to_contain_text("模型生成 · mock-model")
            self.assertEqual(errors, [])
            browser.close()


if __name__ == "__main__":
    CHROMIUM = sys.argv.pop(1) if len(sys.argv) > 1 else None
    unittest.main()
