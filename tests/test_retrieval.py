"""Offline API regressions. No application data, network services or models required."""
import hashlib
import importlib.util
import io
import json
import os
import tempfile
import threading
import unittest
import urllib.error
from http.client import HTTPConnection
from pathlib import Path
from unittest.mock import patch

import hardguards as hg


TITLE = "合成样例甲的字段与版本核对"
QUERY = "synthetic record AND example"
RESULTS = [
    {"source_type": "PubMed", "title": "模拟记录甲", "text": "PMID:00000001 abstract-A"},
    {"source_type": "PubMed", "title": "模拟记录乙", "text": "PMID:00000002 abstract-B"},
]


class RetrievalTest(unittest.TestCase):
    def setUp(self):
        # server.py initializes its data directory at import time.
        offline = patch('urllib.request.urlopen', side_effect=AssertionError('offline test'))
        offline.start()
        self.addCleanup(offline.stop)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        spec = importlib.util.spec_from_file_location("test_server", Path(hg.__file__).with_name("server.py"))
        self.app = importlib.util.module_from_spec(spec)
        with patch.dict(os.environ, MEDCURATOR_DATA_DIR=tmp.name):
            spec.loader.exec_module(self.app)
        self.app.DEFAULT_SETTINGS.update(llm_url="https://engine.invalid:9443/mock/chat?option=synthetic",
                                         llm_model="mock-model")
        self.real_call_llm = self.app.call_llm
        for obj, name, result in [(hg, "fetch_pubmed_safe", RESULTS), (hg, "fetch_openfda_safe", None),
                                  (self.app, "call_llm", "")]:
            mock = patch.object(obj, name, return_value=result)
            self.addCleanup(mock.stop)
            mock.start()
        self.http = self.app.ThreadingHTTPServer(("127.0.0.1", 0), self.app.CuratorHandler)
        self.addCleanup(self.http.server_close)
        threading.Thread(target=self.http.serve_forever, args=(0.01,), daemon=True).start()
        self.addCleanup(self.http.shutdown)

    def api(self, path, body=None, status=200):
        conn = HTTPConnection(*self.http.server_address, timeout=3)
        try:
            conn.request("GET" if body is None else "POST", "/api/" + path,
                         None if body is None else json.dumps(body))
            response = conn.getresponse()
            result = json.loads(response.read())
            self.assertEqual(response.status, status, result)
            return result
        finally:
            conn.close()

    def paste(self, count=1):
        gaps = self.api("gaps/import", {"filename": "pasted.txt", "content": "\n".join([TITLE] * count)})
        return gaps["workspace"]["gaps"][0]["id"]

    def choose(self, gid, index, selection, status=200):
        choice = {"index": index, "text": RESULTS[index]["text"], "selection": selection}
        return self.api("gaps/update", {"id": gid, "evidence_choice": choice}, status)

    def approve(self, item, status=200):
        return self.api("items/review", {
            "id": item["id"], "review_status": "approved", "medical_reviewed": True,
            "answer": "Synthetic answer. " * 24, "think": "Sample. " * 12,
        }, status)

    def assert_blocked(self, item):
        self.approve(item, 409)
        self.assertEqual(self.api("items/batch_approve_clean", {})["approved"], 0)
        self.api("export/ntp", status=409)
        after = self.api("state")["workspace"]["items"][0]
        self.assertFalse(after["exportable"])
        self.assertEqual(after["review_status"], "needs_review")
        self.assertEqual(after.get("evidence_refs"), item.get("evidence_refs"))

    def manual(self, gid, status=200, **kwargs):
        data = dict(gap_id=gid, title="Source A", url="https://example.invalid/a",
                    section="A", version="v1", text="Sample excerpt.")
        return self.api("evidence/manual", {**data, **kwargs}, status)

    def select_manual(self, gid, record, selection="selected", status=200):
        return self.api("gaps/update", {"id": gid, "evidence_choice": {
            "index": 0, "text": record["text"], "manual_id": record["manual_id"],
            "selection": selection}}, status)

    def generate_manual(self):
        gid = self.paste()
        record = self.manual(gid)["workspace"]["gaps"][0]["evidence_items"][0]
        selected = self.select_manual(gid, record)
        record = selected["workspace"]["gaps"][0]["evidence_items"][0]
        self.assertEqual(record["selection"], "selected")
        result = self.api("synthesize", {"use_llm": False, "formats": ["direct_qa"]})
        return gid, record, result["workspace"]["items"][0]

    def test_empty_download_is_not_a_package(self):
        rejected = self.api("export/ntp", status=409)
        self.assertIn("error", rejected)
        self.assertNotIn("meta", rejected)

    def test_manual_validation_and_default(self):
        gid = self.paste()
        for url in ("", "javascript:alert(1)", "data:text/html,x", "//host", "https://",
                    "https://a b", "https://x:123456", "https://a@b", "http://[",
                    "https://%zz.invalid", "http://.example.invalid", "https://example.invalid:/a",
                    "https://example.invalid/%xx", "https://example.invalid/%0A", "http://[::1]x",
                    "https://a..b", "https://a.invalid:0", "https://a.invalid\\evil", "http://999.999.0.1"):
            with self.subTest(url=url):
                self.manual(gid, 400, url=url)
        for invalid in (dict(text="  "), dict(text="a"*2001), dict(section="", version=""),
                        dict(title=None), dict(title=" "), dict(title="x"*241), dict(section=[])):
            self.manual(gid, 400, **invalid)
        self.assertEqual(self.api("state")["workspace"]["gaps"][0]["evidence_items"], [])
        data = self.manual(gid, selection="selected", medical_reviewed=True, section="", text="x"*2000)
        record = data["workspace"]["gaps"][0]["evidence_items"][0]
        self.assertEqual(record["selection"], "pending")
        self.assertNotIn("medical_reviewed", record)
        self.api("synthesize", {"use_llm": False}, 400)
        self.api("gaps/update", {"id": gid, "evidence_items": [dict(record, selection="selected")]}, 400)

    def test_valid_links_are_stored_without_network_access(self):
        gid = self.paste()
        for url in ("https://example.invalid/A%20B?a=1&b=2#C", "http://[::1]:9090/alpha",
                    "https://示例.invalid/甲", "http://127.0.0.1:8080/demo"):
            with self.subTest(url=url):
                record = self.manual(gid, url=url)["workspace"]["gaps"][0]["evidence_items"][-1]
                self.assertEqual(record["url"], url)
                self.assertEqual(record["selection"], "pending")

    def test_manual_edit_reverts_and_cannot_rebind(self):
        gid, record, item = self.generate_manual()
        snap = item["evidence_refs"][0]
        for key in ("text", "url", "title", "version", "section", "source_type", "recorded_at"):
            self.assertEqual(snap[key], record[key])
        self.assertEqual(snap["sha256"], hashlib.sha256(record["text"].encode()).hexdigest())
        self.assertNotIn("medical_review", item)
        self.assertEqual(self.api("items/batch_approve_clean", {})["approved"], 0)
        self.approve(item)
        edit = self.manual(gid, manual_id=record["manual_id"], version="v2")
        updated = edit["workspace"]["gaps"][0]["evidence_items"][0]
        self.assertEqual(updated["selection"], "pending")
        self.manual(gid, 409, manual_id=record["manual_id"])
        self.select_manual(gid, record, status=409)
        self.api("synthesize", {"use_llm": False}, 400)
        self.assert_blocked(item)
        self.select_manual(gid, updated)
        self.assert_blocked(item)
        self.assertEqual(self.api("audit/run", {"run_llm": True})["skipped"], 1)
        self.app.call_llm.assert_not_called()

    def test_withdrawal_and_reselection_do_not_restore_approval(self):
        gid, record, item = self.generate_manual()
        self.approve(item)
        result = self.api("retrieve", {})
        entries = result["workspace"]["gaps"][0]["evidence_items"]
        self.assertEqual(entries[-1], record)
        self.assertEqual(result["pending_results"], len(RESULTS))
        self.assertEqual(self.api("export/ntp")["meta"]["n_total"], 1)
        hg.fetch_pubmed_safe.return_value = []
        self.api("retrieve", {})
        self.select_manual(gid, record, "pending")
        self.assert_blocked(item)
        self.select_manual(gid, record)
        self.assert_blocked(item)
        self.assertIn("Approved: 0", hg.build_audit_markdown(self.app.load_state()["items"],
                      {gid: self.app.load_state()["gaps"][0]}))

    def test_review_bound_to_answer_and_live_snapshot(self):
        gid, record, item = self.generate_manual()
        self.api("export/ntp", status=409)
        self.api("items/review", {"id": item["id"], "review_status": "approved",
                                  "medical_reviewed": True, "answer": "AUDIT REPORT"}, 400)
        self.api("export/ntp", status=409)
        self.approve(item)
        pkg = self.api("export/ntp")
        self.assertEqual(pkg["meta"]["n_units"], 1)
        raw = json.dumps(pkg["ntp_items"], ensure_ascii=False, sort_keys=True).encode()
        self.assertEqual(pkg["meta"]["corpus_content_sha256"], hashlib.sha256(raw).hexdigest())
        self.api("items/review", {"id": item["id"], "answer": "New answer"})
        self.api("export/ntp", status=409)
        self.approve(item)
        state = self.app.load_state()
        for field in ("title", "url", "section", "version", "text"):
            gap = dict(state["gaps"][0], evidence_items=[dict(record, **{field: "different"})])
            self.assertFalse(hg.exportable(state["items"][0], gap), field)
        self.api("items/review", {"id": item["id"], "review_status": "quarantined"})
        self.api("export/ntp", status=409)

    def test_mixed_export_keeps_only_current_reviews(self):
        gid, record, first = self.generate_manual()
        self.approve(first)
        self.select_manual(gid, record, "excluded")
        self.select_manual(gid, record)
        next_item = self.api("synthesize", {"use_llm": False})["workspace"]["items"][0]
        self.approve(next_item)
        pkg = self.api("export/ntp")
        self.assertEqual([it["id"] for it in pkg["ntp_items"]], [next_item["id"]])

    def test_paste_edit_and_counts(self):
        gid = self.paste(5)
        self.assertEqual(self.api("state")["workspace"]["gaps"][0]["pubmed_query"], TITLE)
        self.api("gaps/update", {"id": gid, "pubmed_query": QUERY})
        result = self.api("retrieve", {})
        hg.fetch_pubmed_safe.assert_any_call(QUERY, retmax=2)
        self.assertEqual(result["retrieved_units"], 5)
        self.assertEqual(result["units_with_results"], 5)
        self.assertEqual(result["grounded_units"], 5)  # legacy hit count
        self.assertEqual(result["pending_results"], 10)
        for gap in result["workspace"]["gaps"]:
            self.assertEqual([e["selection"] for e in gap["evidence_items"]], ["pending"] * 2)
        for use_llm in (True, False):
            self.api("synthesize", {"use_llm": use_llm}, 400)
        self.app.call_llm.assert_not_called()
        self.assertFalse(self.api("state")["workspace"]["items"])

    def test_no_results_and_explicit_query(self):
        content = json.dumps({"title": TITLE, "pubmed_query": QUERY})
        self.api("gaps/import", {"filename": "gaps.jsonl", "content": content})
        hg.fetch_pubmed_safe.return_value = []
        result = self.api("retrieve", {})
        hg.fetch_pubmed_safe.assert_called_once_with(QUERY, retmax=2)
        self.assertEqual(result["units_with_results"], 0)
        self.assertEqual(result["pending_results"], 0)
        self.assertEqual(result["workspace"]["gaps"][0]["status"], "no_evidence")

    def test_offline_mixed_batch_review_and_export(self):
        gid = self.paste(2)
        self.api("retrieve", {})
        self.choose(gid, 0, "selected")
        self.choose(gid, 1, "excluded")
        result = self.api("synthesize", {"use_llm": False, "formats": ["direct_qa"]})
        self.assertEqual((result["created"], result["skipped_units"]), (1, 1))
        item = result["workspace"]["items"][0]
        self.assertEqual(item["review_status"], "pending")
        self.assertFalse(item["llm_audit"]["ran"])
        self.assertFalse(item["llm_audit"]["pass_all"])
        self.assertIn("abstract-A", item["answer"])
        self.assertNotIn("abstract-B", item["answer"])
        self.api("items/review", {"id": item["id"], "review_status": "approved"}, 400)
        self.approve(item)
        exported = self.api("export/ntp")
        self.assertEqual(exported["ntp_items"][0]["evidence_sources"], [RESULTS[0]["title"]])
        self.api("retrieve", {"gap_ids": [gid]})
        self.api("synthesize", {"gap_ids": [gid], "use_llm": False}, 400)
        self.choose(gid, 1, "selected")
        self.assert_blocked(item)

    def test_model_error_is_not_an_offline_success(self):
        self.generate_manual()  # Existing offline sample must remain untouched.
        self.app.call_llm.side_effect = self.real_call_llm
        original = self.app.STATE_PATH.read_bytes()
        for failure, status, msg in [
            (TimeoutError(), 504, "超时"),
            (urllib.error.URLError(TimeoutError()), 504, "超时"),
            (ConnectionRefusedError(), 502, "无法连接"),
            (urllib.error.HTTPError("https://engine.invalid/", 404, "mock-error", {}, None), 502, "HTTP 404"),
            (b"", 502, "空内容"), (b"not JSON", 502, "格式不兼容"),
            (b'{"choices":[]}', 502, "格式不兼容"),
            (b'{"error":"mock-error"}', 502, "格式不兼容"),
            (b'{"choices":[{"message":{"content":null}}]}', 502, "空内容"),
            (b'{"choices":[{"message":{"content":[]}}]}', 502, "格式不兼容"),
        ]:
            with self.subTest(response=failure), patch("urllib.request.urlopen") as fake:
                if isinstance(failure, bytes):
                    fake.return_value = io.BytesIO(failure)
                else:
                    fake.side_effect = failure
                result = self.api("synthesize", {"use_llm": True}, status)
                self.assertEqual(fake.call_count, 1)
                self.assertEqual(fake.call_args.args[0].host, "engine.invalid:9443")
                self.assertFalse(result["ok"])
                self.assertEqual(result["created"], 0)
                self.assertIn(msg, result["error"])
                self.assertIn("离线生成草稿", result["error"])
                self.assertNotIn("mock-error", result["error"])
                self.assertNotIn("option=", result["error"])
                self.assertEqual(original, self.app.STATE_PATH.read_bytes())

    def test_model_partial_and_empty_responses_are_not_saved(self):
        self.generate_manual()
        before = self.app.STATE_PATH.read_bytes()
        one = '{"prompts":[{"format":"direct_qa","prompt":"Sample?"}]}'
        two = '{"prompts":[{"prompt":"A?"},{"format":"reversal_boundary","prompt":"B?"}]}'
        for responses, status in [
            ([""], 502), (['{"prompts":[{}]}'], 502), (['{"prompts":[]}'], 502),
            (['{"prompts":[{"prompt":"Sample?","format":"other"}]}'], 502),
            ([one, "   "], 502), ([one, "<think>sample</think>  "], 502),
            ([one, "<think>unfinished"], 502), ([two, "First answer", TimeoutError()], 504),
        ]:
            with self.subTest(responses=responses):
                self.app.call_llm.side_effect = responses
                result = self.api("synthesize", {"use_llm": True}, status)
                self.assertEqual(result["created"], 0)
                self.assertEqual(before, self.app.STATE_PATH.read_bytes())

    def test_empty_connection_probe_fails(self):
        self.app.call_llm.return_value = " "
        self.assertIn("空内容", self.api("settings/test", {}, 502)["error"])

    def test_generation_target_and_provenance(self):
        _, _, draft = self.generate_manual()
        self.app.call_llm.assert_not_called()
        self.assertEqual(draft["generation_mode"], "offline")
        target = self.api("state")["workspace"]["generation_target"]
        self.assertEqual(target["endpoint"], "https://engine.invalid:9443/mock/chat?…")
        self.assertEqual(target["model"], "mock-model")
        self.api("synthesize", {"use_llm": True, "target_id": "outdated"}, 409)
        self.app.call_llm.assert_not_called()
        self.app.call_llm.side_effect = ['{"prompts":[{"prompt":"Sample?"}]}', "Sample answer"]
        res = self.api("synthesize", {"use_llm": True, "target_id": target["id"]})
        self.assertEqual(res["created"], 1)
        self.assertIn("1/3", res["warnings"][0])
        model, saved_draft = self.api("state")["workspace"]["items"]
        self.assertEqual(model["generation_mode"], "model")
        self.assertEqual(model["generation_model"], "mock-model")
        self.assertEqual(saved_draft, draft)
        self.assertNotIn("option=", json.dumps(model))
        self.assertEqual(model["review_status"], "pending")

    def test_model_and_audit_only_see_selected_material(self):
        gid = self.paste()
        self.api("retrieve", {})
        self.choose(gid, 0, "selected")
        self.app.call_llm.side_effect = [
            '{"prompts":[{"prompt":"test question"}]}', 'answer',
            '{"pass_all":true,"defects":[],"severity":"clean"}',
        ]
        self.api("synthesize", {"use_llm": True})
        result = self.api("audit/run", {"run_llm": True})
        self.assertEqual(self.app.call_llm.call_count, 3)
        for call in self.app.call_llm.call_args_list:
            prompt = "\n".join(call.args[1:3])
            self.assertIn("abstract-A", prompt)
            self.assertNotIn("abstract-B", prompt)
        item = result["workspace"]["items"][0]
        self.assertNotEqual(item["review_status"], "approved")
        saved = self.api("items/review", {"id": item["id"], "answer": "PMID:00000002"})
        self.assertIn("R03", str(saved["workspace"]["items"][0]["prog_audit"]["hit_rule_ids"]))
        self.choose(gid, 0, "pending")
        self.assert_blocked(item)
        self.api("audit/run", {"run_llm": True})
        self.assertEqual(self.app.call_llm.call_count, 3)

    def test_batch_approval_skips_changed_sources_and_model_warnings(self):
        gid = self.paste()
        self.api("retrieve", {})
        self.choose(gid, 0, "selected")
        result = self.api("synthesize", {"use_llm": False})
        state = result["workspace"]
        for item in state["items"]:
            item["prog_audit"] = {"pass": True, "errors": []}
        state["items"][0]["llm_audit"] = {"ran": False, "severity": "warn"}
        self.app.save_state(state)
        self.choose(gid, 1, "selected")
        self.assertEqual(self.api("items/batch_approve_clean", {})["approved"], 0)
        self.choose(gid, 1, "excluded")
        self.assertEqual(self.api("items/batch_approve_clean", {})["approved"], 0)
        self.api("export/ntp", status=409)

    def test_old_approval_kept_without_inventing_sources(self):
        gid = self.paste()
        state = self.app.load_state()
        state["gaps"][0]["evidence_items"] = RESULTS
        state["items"] = [{"id": "old", "gap_id": gid, "review_status": "approved", "answer": "old answer"}]
        self.app.save_state(state)
        before = self.app.STATE_PATH.read_bytes()
        self.api("export/ntp", status=409)
        old = self.api("state")["workspace"]["items"][0]
        self.assertEqual(old["answer"], "old answer")
        self.assertTrue(old["source_issue"])
        self.assertFalse(old["exportable"])
        self.assertNotIn("evidence_refs", old)
        self.assert_blocked(old)
        self.assertEqual(before, self.app.STATE_PATH.read_bytes())

    def test_legacy_and_stale_choices(self):
        gid = self.paste()
        state = self.app.load_state()
        state["gaps"][0]["evidence_items"] = RESULTS
        state["items"] = [{"id": "old", "gap_id": gid, "review_status": "pending", "prog_audit": {"pass": True}}]
        self.app.save_state(state)
        before = self.app.STATE_PATH.read_bytes()
        self.api("state")
        self.api("synthesize", {"use_llm": False}, 400)
        self.choose(gid, 0, "approved", 400)
        self.api("gaps/update", {"id": gid, "evidence_choice": {
            "index": 1, "text": "stale", "selection": "selected"}}, 409)
        self.assertEqual(before, self.app.STATE_PATH.read_bytes())
        self.assertEqual(self.api("items/batch_approve_clean", {})["approved"], 0)
        self.choose(gid, 0, "selected")
        self.choose(gid, 0, "excluded")
        self.api("synthesize", {"use_llm": True}, 400)
        self.assertEqual(len(self.api("state")["workspace"]["gaps"][0]["evidence_items"]), 2)


class SourceTypeTest(unittest.TestCase):
    def test_mixed_xml_entities_and_literal_markup(self):
        xml = """<PubmedArticleSet><PubmedArticle><PMID>00000001</PMID>
        <ArticleTitle>One &amp; <i>two</i> &#x2265; 1 &amp;lt; 3</ArticleTitle>
        <Journal><Title>A &amp; B</Title></Journal>
        <AbstractText Label="A &amp; B">x &#60; y &amp;#62; 2 &nbsp; &alpha;</AbstractText>
        <AbstractText>&lt;img src=x onerror=TEST&gt; &amp;unknown;</AbstractText>
        </PubmedArticle></PubmedArticleSet>"""
        result = hg.parse_pubmed(xml, QUERY)[0]
        self.assertEqual(result["title"], "One & two ≥ 1 < 3")
        self.assertEqual(result["journal"], "A & B")
        self.assertIn("A & B: x < y > 2 α", result["text"])
        self.assertIn("<img src=x onerror=TEST> &unknown;", result["text"])

    def test_incomplete_xml_and_short_abstract(self):
        xml = "<PubmedArticle><PMID>01</PMID><ArticleTitle>A</ArticleTitle>{}</PubmedArticle>"
        self.assertEqual(hg.parse_pubmed(xml.format(""), QUERY), [])
        self.assertIn("Short.", hg.parse_pubmed(xml.format("<AbstractText>Short.</AbstractText>"), QUERY)[0]["text"])
        with self.assertRaises(ValueError):
            hg.parse_pubmed('<!DOCTYPE x [<!ENTITY x "test">]><x/>', QUERY)

    def test_label_coverage_version_and_clipping(self):
        data = {"id": "alpha", "version": "4", "effective_time": "20000101", "set_id": "s",
                "indications_and_usage": ["A", "B"], "warnings": [" "], "other": "test",
                "dosage_and_administration_table": ["table"], "boxed_warning": ["Sample. " * 250],
                "adverse_reactions": ["X" * 1601], "precautions": ["Y" * 1400]}
        e = hg.label_excerpt(data, "sample")
        self.assertEqual(e["sections"], ["indications_and_usage", "boxed_warning", "precautions", "adverse_reactions"])
        self.assertEqual(e["truncated_sections"], ["boxed_warning", "adverse_reactions"])
        self.assertIn("warnings", e["missing_sections"])
        self.assertEqual(e["omitted_fields"], ["dosage_and_administration_table", "other"])
        self.assertIn("indications_and_usage: A B", e["text"])
        self.assertEqual(e["section_lengths"]["precautions"], {"original": 1400, "shown": 1400})
        self.assertEqual(e["section_lengths"]["adverse_reactions"], {"original": 1601, "shown": 1600})
        self.assertEqual(len(e["truncation_flags"]), 2)
        self.assertEqual((e["version"], e["set_id"], e["label_id"], e["effective_time"]),
                         ("4", "s", "alpha", "20000101"))

    def test_label_without_supported_text_is_not_selectable(self):
        record = hg.label_excerpt({"other": ["A"], "boxed_warning": [None]}, "example")
        self.assertEqual(record["text"], "")
        self.assertFalse(hg.selected_evidence({"evidence_items": [dict(record, selection="selected")]}))
        self.assertEqual(set(record["missing_sections"]), set(hg.LABEL_LIMITS))
        self.assertFalse(record["version"])

    @patch("hardguards.time.sleep")
    @patch("hardguards.urllib.request.urlopen")
    def test_abstract_and_label_excerpt(self, urlopen, sleep):
        xml = b"<PubmedArticle><PMID>00000001</PMID><ArticleTitle>Test</ArticleTitle><AbstractText>"
        xml += b"Mock abstract. " * 10 + b"</AbstractText></PubmedArticle>"
        urlopen.side_effect = [
            io.BytesIO(b'{"esearchresult":{"idlist":["00000001"]}}'), io.BytesIO(xml),
            io.BytesIO(b'{"results":[{"boxed_warning":["Mock label."]}]}'),
        ]
        self.assertEqual(hg.fetch_pubmed_safe(QUERY)[0]["content_type"], "abstract")
        self.assertEqual(hg.fetch_openfda_safe("mock")["content_type"], "label_excerpt")
